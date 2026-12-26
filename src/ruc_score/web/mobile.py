"""仅供本机 HTTPS 代理使用的面板入口。和桌面面板共用业务对象，认证互不相通。"""

from __future__ import annotations

import secrets
import time
from collections import deque
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from threading import Lock
from time import time as wall_clock
from typing import Any

import segno
from flask import Response, jsonify, request

from ruc_score.errors import ConfigError
from ruc_score.mobile import Mobile, digest

COOKIE = "__Host-ruc-mobile"
LIFETIME = 30 * 86400
IDLE = 7 * 86400
LIMIT = 16
WINDOW = 300
PAIR_LIFE = 120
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
}


def _error(text: str, status: int, code: str = "") -> tuple[Response, int]:
    return jsonify(error=text, code=code), status


@dataclass
class Device:
    id: str
    name: str
    start: float
    last: float
    paired: bool


@dataclass
class Ticket:
    id: str
    verifier: str
    expires: float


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
    def __init__(self, home: Path, settings: Mobile) -> None:
        self.home = home
        self.settings = settings
        self._lock = Lock()
        self._closed = False
        self._epoch = wall_clock() - time.monotonic()
        self.entrance = secrets.token_hex(16)  # 公开标识，只用来核对 HTTPS 代理指向
        self._sessions: dict[str, Device] = {}
        self._ticket: Ticket | None = None
        self._failed: deque[tuple[float, str]] = deque()

    def close(self) -> None:
        with self._lock:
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
                self._ticket = Ticket(secrets.token_hex(12), digest(token), now + PAIR_LIFE)
            elif action == "cancel":
                if self._ticket and self._ticket.id == body.get("id"):
                    self._ticket = None
            elif action == "revoke_all":
                self._clear()
            elif action in {"revoke", "rename"}:
                key = next((k for k, v in self._sessions.items() if v.id == body.get("id")), None)
                if not key:
                    raise ConfigError("该设备已退出，请刷新列表")
                if action == "revoke":
                    del self._sessions[key]
                else:
                    name = body.get("name")
                    if (
                        not isinstance(name, str)
                        or not 1 <= len(name.strip()) <= 32
                        or not name.isprintable()
                    ):
                        raise ConfigError("设备名称请填 1 到 32 个可见字符")
                    self._sessions[key].name = name.strip()
            elif action != "status":
                raise ConfigError("没有这项手机管理操作")
            if self._ticket:
                extra["pending"] = self._ticket.id
                extra["seconds"] = ceil(self._ticket.expires - now)
            extra["devices"] = [
                {
                    "id": d.id,
                    "name": d.name,
                    "login": int(self._epoch + d.start),
                    "last": int(self._epoch + d.last),
                    "paired": d.paired,
                }
                for d in reversed(self._sessions.values())
            ]
            return extra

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
            if request.endpoint in {"index", "static", "auth"}:
                return None
            now = time.monotonic()
            self._prune(now)
            key = request.cookies.get(COOKIE, "")
            if key not in self._sessions:
                response, status = _error("请扫码配对或输入手机访问口令", 401, "mobile_auth")
                response.headers["X-RUC-Entrance"] = self.entrance
                return response, status
            if request.endpoint not in ALLOWED:
                return _error("请在电脑端管理这项设置", 403)
            self._sessions[key].last = now
        return None

    def _prune(self, now: float) -> None:
        self._sessions = {
            key: device
            for key, device in self._sessions.items()
            if now - device.start < LIFETIME and now - device.last < IDLE
        }
        if self._ticket and self._ticket.expires <= now:
            self._ticket = None

    def login(self, code: str, *, pair: bool = False) -> Response | tuple[Response, int]:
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
            if (
                (pair and not ticket)
                or not code.isascii()
                or not secrets.compare_digest(digest(code), expected)
            ):
                self._failed.append((now, client))
                if pair:
                    return _error("二维码已失效或已使用，请在电脑上重新生成", 401, "pair_expired")
                return _error("手机访问口令不对", 401)
            if ticket:
                self._ticket = None  # 在同一把锁内核销、创建会话，两台手机同时扫码也只成功一次。
            self._sessions.pop(request.cookies.get(COOKIE, ""), None)
            if len(self._sessions) >= LIMIT:
                del self._sessions[min(self._sessions, key=lambda key: self._sessions[key].last)]
            key = secrets.token_urlsafe(32)
            number = ticket.id if ticket else secrets.token_hex(12)
            self._sessions[key] = Device(number, _device_name(), now, now, pair)
        response = jsonify(ok=True)
        response.set_cookie(
            COOKIE, key, max_age=LIFETIME, path="/", secure=True, httponly=True, samesite="Strict"
        )
        return response

    def logout(self) -> Response:
        with self._lock:
            self._sessions.pop(request.cookies.get(COOKIE, ""), None)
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
        result["mobile"] = {"origin": self.settings.origin}
        server = data.get("server")
        if managed:
            result["server"] = {"phase": "there", "link": "ok"}
        elif server:
            result["server"] = {key: server.get(key) for key in ("phase", "link")}
        return result
