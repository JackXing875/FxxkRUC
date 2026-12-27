"""仅供本机 HTTPS 代理使用的面板入口。和桌面面板共用业务对象，认证互不相通。"""

from __future__ import annotations

import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass
from functools import partial
from math import ceil
from threading import Lock
from time import time as wall_clock
from typing import Any

import segno
from flask import Response, jsonify, request

from ruc_score.config import Config
from ruc_score.errors import ConfigError, NotifyError
from ruc_score.mobile import Mobile, digest
from ruc_score.notify.webpush import TOPICS, PhoneChannel, PushCheck, Sender, Subscription, topics
from ruc_score.web.devices import IDLE, LIFETIME, LIMIT, Device, DeviceStore

log = logging.getLogger(__name__)

COOKIE = "__Host-ruc-mobile"
TOUCH_INTERVAL = 60
WINDOW = 300
PAIR_LIFE = 120
PAIR_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 避开 I、O、0、1
# 专门列出开放的视图。后续新增的桌面管理功能默认不对外提供。
ALLOWED = {
    "state",
    "check",
    "seen",
    "export",
    "timetable",
    "refresh_timetable",
    "add_homework",
    "change_homework",
    "remove_homework",
    "rounds",
    "categories",
    "sections",
    "add_pick",
    "remove_pick",
    "wait_again",
    "look_now",
    "change_picks",
    "start_wechat",
    "poll_wechat",
    "start_password",
    "captcha",
    "submit_password",
    "submit_saved",
    "end_mobile",
    "phone_push",
    "phone_receipt",
}


def _error(text: str, status: int, code: str = "") -> tuple[Response, int]:
    return jsonify(error=text, code=code), status


def _cookie_digest() -> str:
    return digest(request.cookies.get(COOKIE, ""))


@dataclass
class Ticket:
    id: str
    verifier: str
    manual: str
    expires: float
    failures: int = 0


def _device_name() -> str:
    # 只取大类，既不保存原始请求头也不做设备指纹。
    ua = request.headers.get("User-Agent", "")
    for marker, label in (
        ("iPhone", "iPhone"),
        ("iPad", "iPad"),
        ("Android", "安卓设备"),
        ("Windows", "Windows"),
        ("Macintosh", "Mac"),
        ("Linux", "Linux"),
    ):
        if marker in ua:
            return label
    return "浏览器"


class MobileGate:
    def __init__(self, config: Config, settings: Mobile) -> None:
        self.home = config.home
        self.config = config
        self.settings = settings
        self._lock = Lock()
        self._closed = False
        self._epoch = wall_clock() - time.monotonic()
        self.entrance = secrets.token_hex(16)  # 公开标识，只用来核对 HTTPS 代理指向
        self._store = DeviceStore(config, self._epoch)
        self._saved_at = time.monotonic()
        self._dirty = False
        self._sessions, public = self._store.load(settings, self._saved_at)
        self._sender: Sender | None = None
        self._ticket: Ticket | None = None
        self._failed: deque[tuple[float, str]] = deque()

        if public:
            self._restore_sender(public)
        if self._store.pruned or self._dirty:
            self._save()

    def _restore_sender(self, public: str) -> None:
        # 必须能在手机下次打开页面前投递。原签名密钥丢失时，旧订阅不能换新密钥使用。
        try:
            sender = Sender(self.config, self.settings.origin, create=False)
        except ConfigError:
            sender = None
        if sender and sender.public == public:
            self._sender = sender
            return
        for device in self._sessions.values():
            if device.push.subscription:
                device.push.replace(None, "手机通知密钥已变更或不可用，请检查密钥后重新开启通知")
        self._dirty = True

    def _save(self) -> None:
        try:
            self._store.save(self.settings, self._sessions, self._sender)
        except ConfigError:
            # 不确认未落盘的登录、撤销或权限变更。停用当前入口，避免内存和磁盘各用一套授权。
            self._closed = True
            self._clear()
            raise
        self._dirty = False
        self._saved_at = time.monotonic()

    def close(self) -> None:
        with self._lock:
            if self._dirty and self._active():
                try:
                    self._save()
                except ConfigError as exc:
                    log.warning("未保存手机最近使用时间：%s", exc)
            self._closed = True
            self._clear()

    def _active(self) -> bool:
        if self._closed:
            return False
        # 每个请求核对机器本地的开关，更换口令或关闭无需重启。换站点必须重启。
        try:
            current = Mobile.load(self.home)
        except ConfigError:
            current = None
        if current != self.settings:
            self._clear()
            self._failed.clear()
            self._store.previous = None
            self._dirty = False
            if not current or (
                current.gateway != self.settings.gateway
                or current.origin != self.settings.origin
                or current.port != self.settings.port
            ):
                return False
            self.settings = current
        return True

    def origin(self) -> str:
        with self._lock:
            return self.settings.origin if self._active() else ""

    def _clear(self) -> None:
        self._sessions.clear()
        self._ticket = None

    def manage(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """桌面管理使用独立的公开编号，永远不返回会话 Cookie 或已签发的配对码。"""
        with self._lock:
            if not self._active():
                raise ConfigError("手机入口已变更，请刷新")
            now = time.monotonic()
            self._prune(now)
            extra: dict[str, Any] = {}
            if action == "pair":
                token = secrets.token_urlsafe(32)
                url = f"{self.settings.origin}/#/pair/{token}"
                qr = segno.make(url, error="m", micro=False)
                extra["qr"] = qr.png_data_uri(scale=6, border=4)
                # 主屏幕应用可能与扫码浏览器不共享登录。两种凭据只在本次响应给出，
                # 共用一个限时名额，任一成功即同时作废。
                manual = "".join(secrets.choice(PAIR_ALPHABET) for _ in range(16))
                extra["pair_code"] = "-".join(manual[i : i + 4] for i in range(0, 16, 4))
                self._ticket = Ticket(
                    secrets.token_hex(12), digest(token), digest(manual), now + PAIR_LIFE
                )
            elif action == "cancel":
                if self._ticket and self._ticket.id == body.get("id"):
                    self._ticket = None
            elif action == "revoke_all":
                self._clear()
                self._save()
            elif action in {"revoke", "rename", "push_rules", "push_remove"}:
                key = next((k for k, v in self._sessions.items() if v.id == body.get("id")), None)
                if not key:
                    raise ConfigError("该设备已退出，请刷新列表")
                if action == "revoke":
                    del self._sessions[key]
                elif action == "push_rules":
                    self._sessions[key].push.allowed = topics(body.get("topics"))
                elif action == "push_remove":
                    self._sessions[key].push.replace(None)
                else:
                    name = body.get("name")
                    if (
                        not isinstance(name, str)
                        or not 1 <= len(name.strip()) <= 32
                        or not name.isprintable()
                    ):
                        raise ConfigError("设备名称请填 1 到 32 个可见字符")
                    self._sessions[key].name = name.strip()
                self._save()
            elif action != "status":
                raise ConfigError("没有这项手机管理操作")
            if self._ticket:
                extra["pending"] = self._ticket.id
                extra["seconds"] = min(PAIR_LIFE, ceil(self._ticket.expires - now))
            extra["devices"] = [
                {
                    "id": d.id,
                    "name": d.name,
                    "login": int(self._epoch + d.start),
                    "last": int(self._epoch + d.last),
                    "expires": int(self._epoch + min(d.last + IDLE, d.start + LIFETIME)),
                    "paired": d.paired,
                    "manual": d.manual,
                    "push": d.push.view(),
                }
                for d in reversed(self._sessions.values())
            ]
            return extra

    def _device(self, device: Device) -> bool:
        if not self._active():
            return False
        self._prune(time.monotonic())
        return any(current is device for current in self._sessions.values())

    def _push_ready(self) -> bool:
        if not self._sessions or not self._active():
            return False
        try:
            self._prune(time.monotonic())
        except ConfigError as exc:
            # 设备文件的故障不能打断查分、作业检查或其他渠道的通知。
            log.warning("无法清理过期手机设备：%s", exc)
            return False
        return self._sender is not None

    def active_topics(self) -> list[str]:
        with self._lock:
            if not self._push_ready():
                return []
            return [t for t in TOPICS if any(d.push.accepts(t) for d in self._sessions.values())]

    def test_push(self, device_id: str) -> None:
        with self._lock:
            device = next((d for d in self._sessions.values() if d.id == device_id), None)
            if not device:
                raise ConfigError("该设备已退出，请刷新列表")
            sub = device.push.subscription
        self._deliver(device, sub, "test", 60)

    def channels(self, topic: str) -> dict[str, PhoneChannel]:
        with self._lock:
            if not self._push_ready():
                return {}
            return {
                f"phone-{topic}-{device.id}": PhoneChannel(
                    partial(self._deliver, device, device.push.subscription, topic)
                )
                for device in self._sessions.values()
                if device.push.accepts(topic)
            }

    def push(self, body: dict[str, Any]) -> dict[str, Any]:
        """手机只操作当前 Cookie 对应的设备。两端各自保存选择，发送时取交集。"""
        with self._lock:
            device = self._sessions.get(_cookie_digest())
            if not device or not self._device(device):
                raise ConfigError("手机登录已失效，请重新配对")
            pref = device.push
            action = body.get("action")
            if action == "unsubscribe":
                pref.replace(None)
                self._save()
                return pref.view()
            if action == "status":
                if not self._sender:
                    self._sender = Sender(self.config, self.settings.origin)
                return {**pref.view(), "key": self._sender.public}
            if action == "subscribe":
                if not self._sender or body.get("key") != self._sender.public:
                    raise ConfigError("手机通知密钥已变更，请刷新后重试")
                if not pref.allowed:
                    raise ConfigError("电脑端已暂停这台设备的通知")
                sub = Subscription.read(body.get("subscription"))
                if any(
                    d is not device
                    and d.push.subscription
                    and d.push.subscription.endpoint == sub.endpoint
                    for d in self._sessions.values()
                ):
                    raise ConfigError("该订阅已绑定其他登录，请在电脑上退出旧设备")
                if sub != pref.subscription:
                    pref.replace(sub)
            elif action == "topics":
                pref.wanted = topics(body.get("topics"))
            elif action != "test":
                raise ConfigError("没有这项通知操作")
            if action != "test":
                self._save()
                return pref.view()
            subscription = pref.subscription
        self._deliver(device, subscription, "test", 60)
        with self._lock:
            return pref.view()

    def receipt(self, code: Any) -> None:
        with self._lock:
            device = self._sessions.get(_cookie_digest())
            if not device or not self._device(device):
                raise ConfigError("本次测试已失效")
            pref = device.push
            if not pref.subscription or not pref.check or not pref.check.confirm(code):
                raise ConfigError("本次测试已失效")
            self._save()

    def _deliver(self, device: Device, sub: Subscription | None, topic: str, ttl: int) -> None:
        receipt = ""
        with self._lock:
            pref, sender = device.push, self._sender
            now = time.monotonic()
            if not sub or not sender or not self._device(device) or pref.subscription is not sub:
                raise NotifyError("这台设备已退出或取消手机通知")
            if now < pref.retry_at:
                raise NotifyError("手机推送服务正在限流，请稍后重试")
            if topic == "test":
                if not any(pref.accepts(t) for t in pref.allowed):
                    raise ConfigError("请先启用至少一种通知")
                if now < pref.next_test:
                    raise ConfigError("刚发过测试通知，请稍等 30 秒")
                pref.next_test = now + 30
                receipt = secrets.token_hex(16)
                pref.check = PushCheck(int(wall_clock()), digest(receipt))
                self._save()
            elif not pref.accepts(topic):
                return
            ttl = min(ttl, int(device.start + LIFETIME - now), int(device.last + IDLE - now))
        # 慢网络不占用设备锁。若中途已重新订阅，旧请求不能清除新订阅。
        try:
            if receipt:
                status = sender.deliver(sub, topic, max(0, ttl), receipt)
            else:
                status = sender.deliver(sub, topic, max(0, ttl))
            problem = "" if 200 <= status < 300 else f"手机推送服务返回 HTTP {status}"
        except NotifyError as exc:
            status, problem = 0, str(exc)
        with self._lock:
            if pref.subscription is sub and self._device(device):
                if status in (404, 410):
                    pref.replace(None)
                    problem = "订阅已失效，请在手机上重新开启通知"
                if status == 429:
                    pref.retry_at = time.monotonic() + 300
                if (
                    problem
                    and receipt
                    and pref.check
                    and not pref.check.confirmed
                    and pref.check.verifier == digest(receipt)
                ):
                    pref.check = None
                pref.problem = problem
                if not problem:
                    pref.sent = int(wall_clock())
                self._save()
        if problem:
            raise NotifyError(problem)

    def _proxy(self) -> bool:
        headers = request.headers
        authority = self.settings.origin.removeprefix("https://")
        host = request.environ.get("HTTP_HOST", "").lower()
        return (
            request.remote_addr == "127.0.0.1"
            and secrets.compare_digest(
                headers.get("X-RUC-Gateway", "").encode(), self.settings.gateway.encode()
            )
            and headers.get("X-RUC-Scheme") == "https"
            and (host == authority or (":" not in authority and host == authority + ":443"))
        )

    def guard(self) -> tuple[Response, int] | None:
        with self._lock:
            if not self._proxy() or not self._active():
                return _error("手机入口未启用或代理配置不匹配", 403, "mobile_closed")
            if (
                request.method not in {"GET", "HEAD"}
                and request.headers.get("Origin") != self.settings.origin
            ):
                return _error("请从手机入口的原页面操作", 403)
            if request.endpoint in {"index", "static", "auth", "push_worker"}:
                return None
            now = time.monotonic()
            self._prune(now)
            key = _cookie_digest()
            if key not in self._sessions:
                response, status = _error("请扫码配对或输入手机访问口令", 401, "mobile_auth")
                response.headers["X-RUC-Entrance"] = self.entrance
                return response, status
            if request.endpoint not in ALLOWED:
                return _error("请在电脑端管理这项设置", 403)
            if request.endpoint == "phone_receipt":
                return None  # 后台回执不延长闲置时间。
            self._sessions[key].last = now
            # 页面会频繁轮询。仅合并最近使用时间，登录和权限变化总是立即保存。
            self._dirty = True
            if now - self._saved_at >= TOUCH_INTERVAL:
                self._save()
        return None

    def _prune(self, now: float) -> None:
        expired = [key for key, device in self._sessions.items() if not device.live(now)]
        for key in expired:
            del self._sessions[key]
        if expired:
            self._save()
        if self._ticket and self._ticket.expires <= now:
            self._ticket = None

    def login(
        self, code: str, *, pair: bool = False, manual: bool = False
    ) -> Response | tuple[Response, int]:
        pair = pair or manual
        client = request.headers.get("X-RUC-Client", "")[:64]
        with self._lock:
            if not self._active():
                return _error("手机入口已停用", 403, "mobile_closed")
            now = time.monotonic()
            while self._failed and now - self._failed[0][0] >= WINDOW:
                self._failed.popleft()
            if len(self._failed) >= 60 or sum(ip == client for _, ip in self._failed) >= 5:
                response, status = _error("尝试次数过多，请 5 分钟后再试", 429)
                response.headers["Retry-After"] = str(WINDOW)
                return response, status
            self._prune(now)
            ticket = self._ticket if pair else None
            expected = ticket.verifier if ticket else self.settings.verifier
            if manual and ticket:
                expected = ticket.manual
                if code.isascii():
                    code = code.replace("-", "").replace(" ", "").upper()
            if (
                (pair and not ticket)
                or (manual and ticket and ticket.failures >= 5)
                or not code.isascii()
                or not secrets.compare_digest(digest(code), expected)
            ):
                self._failed.append((now, client))
                if manual:
                    if ticket:
                        ticket.failures += 1
                    return _error(
                        "配对码不正确、已使用或已失效，请核对或在电脑上重新生成",
                        401,
                        "pair_expired",
                    )
                if pair:
                    return _error("二维码已失效或已使用，请在电脑上重新生成", 401, "pair_expired")
                return _error("手机访问口令不对", 401)
            if ticket:
                self._ticket = None  # 在同一把锁内核销、创建会话，两台手机同时扫码也只成功一次。
            self._sessions.pop(_cookie_digest(), None)
            if len(self._sessions) >= LIMIT:
                del self._sessions[min(self._sessions, key=lambda key: self._sessions[key].last)]
            key = secrets.token_urlsafe(32)
            number = ticket.id if ticket else secrets.token_hex(12)
            self._sessions[digest(key)] = Device(
                number, _device_name(), now, now, pair, manual=manual
            )
            self._save()
        response = jsonify(ok=True)
        response.set_cookie(
            COOKIE, key, max_age=LIFETIME, path="/", secure=True, httponly=True, samesite="Strict"
        )
        return response

    def logout(self) -> Response:
        with self._lock:
            if self._active() and self._sessions.pop(_cookie_digest(), None) is not None:
                self._save()
        response = jsonify(ok=True)
        response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="Strict")
        return response

    def view(self, data: dict[str, Any], *, managed: bool) -> dict[str, Any]:
        # 不带桌面凭据状态、SSH 安装进度、搬迁标记和桌面通知队列。
        result: dict[str, Any] = {
            key: data[key]
            for key in (
                "account",
                "demo",
                "grades",
                "history",
                "homework",
                "monitor",
                "picks",
                "scale",
                "traffic",
                "version",
            )
            if key in data
        }
        with self._lock:
            device = self._sessions.get(_cookie_digest())
            if "monitor" in result:
                enabled = (
                    [t for t in device.push.allowed if device.push.accepts(t)] if device else []
                )
                result["monitor"] = {**result["monitor"], "phone_topics": enabled}
            result["mobile"] = {
                "origin": self.settings.origin,
                "until": int(self._epoch + device.start + LIFETIME) if device else None,
                "push": device.push.view() if device else None,
            }
        server = data.get("server")
        if managed:
            result["server"] = {"phase": "there", "link": "ok"}
        elif server:
            result["server"] = {key: server.get(key) for key in ("phase", "link")}
        return result
