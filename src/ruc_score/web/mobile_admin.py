"""手机访问管理。只在运行面板的机器上改配置，设备授权只保存在这台机器。"""

from __future__ import annotations

import logging
from threading import Lock, Timer
from typing import TYPE_CHECKING, Any

from ruc_score.errors import ConfigError
from ruc_score.mobile import DEFAULT_PORT, Mobile, check_site, digest, disable, forget_devices
from ruc_score.notify.webpush import PhoneChannel
from ruc_score.storage import file_lock
from ruc_score.web.mobile import MobileGate

if TYPE_CHECKING:
    from ruc_score.web.panel import Panel

log = logging.getLogger(__name__)


class MobileAdmin:
    def __init__(self, panel: Panel) -> None:
        self.panel = panel
        self.home = panel.config.home
        self._lock = Lock()
        self._gate: MobileGate | None = None
        self._server: Any = None
        self._closed = False
        self._certificate: dict[str, Any] | None = None
        self._pending: Timer | None = None

    def origin(self) -> str:
        gate = self._gate
        return gate.origin() if gate else ""

    def start(self) -> Any:
        """随面板启动。手机端口被占用时，原有面板和监控仍应正常运行。"""
        with self._lock:
            try:
                item = Mobile.load(self.home)
                if item and not self._closed:
                    self._listen(item)
                    return self._server
            except ConfigError as exc:
                log.error("无法开启手机入口：%s", exc)
            return None

    def _listen(self, item: Mobile) -> None:
        from ruc_score.web import _start_phone

        if self._gate and self._gate.origin():
            return
        self._stop()
        gate = MobileGate(self.panel.config, item)
        try:
            self._server = _start_phone(self.panel, gate)
        except OSError:
            raise ConfigError(f"无法监听本机端口 {item.port}，请检查是否已被占用") from None
        self._gate = gate

    def active_topics(self) -> list[str]:
        gate = self._gate
        return gate.active_topics() if gate else []

    def channels(self, topic: str) -> dict[str, PhoneChannel]:
        gate = self._gate
        return gate.channels(topic) if gate else {}

    def _finish(self) -> None:
        if self._pending:
            self._pending.cancel()
            self._pending = None

    def _expire(self, target: str) -> None:
        # 电脑和服务器同时掉线时，也收回本次临时开启的手机入口。
        with self._lock, file_lock(self.home / "mobile.lock"):
            if self._pending and self._target(Mobile.load(self.home)) == target:
                self._apply("disable", {"target": target})

    def _stop(self) -> None:
        self._finish()
        self._certificate = None
        if self._gate:
            self._gate.close()
        if self._server:
            from ruc_score.web import _stop_phone

            _stop_phone(self._server)
        self._server = self._gate = None

    def pause(self) -> None:
        """搬走时结束本地登录。保留机器上的配置，搬回来后可再启动。"""
        with self._lock:
            self._stop()
            forget_devices(self.home)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._stop()

    def _target(self, item: Mobile | None) -> str:
        # 搬到服务器、重启或重新配置后，不让旧页面误操作另一份入口。
        return digest(self.panel.id + (item.gateway if item else ""))[:24]

    def manage(self, body: dict[str, Any]) -> dict[str, Any]:
        action = body.get("action")
        if not isinstance(action, str):
            raise ConfigError("请选择手机管理操作")
        try:
            if action in {"pair", "check", "push_test"}:
                # 网络慢时仍然可以退出设备、关闭入口。往返后再次核对目标。
                with self._lock:
                    item = Mobile.load(self.home)
                    gate = self._gate
                    if not item or not gate or not gate.origin() or self._closed:
                        raise ConfigError("请先启动手机入口")
                    if body.get("target") != self._target(item):
                        raise ConfigError("手机入口已变更，请刷新")
                    if action != "push_test":
                        self._certificate = None
                if action == "push_test":
                    if self.panel.away:
                        raise ConfigError("面板正在搬迁，请刷新")
                    gate.test_push(str(body.get("id", "")))
                    return self.manage({"action": "status"})
                info = check_site(item, gate.entrance)
                with self._lock, file_lock(self.home / "mobile.lock"):
                    if gate is not self._gate or item != Mobile.load(self.home):
                        raise ConfigError("手机入口已变更，请刷新")
                    self._certificate = info
                    result = self._apply(action, body)
                    if action == "pair":
                        self._finish()
                    return result
            with self._lock, file_lock(self.home / "mobile.lock"):
                return self._apply(action, body)
        except OSError:
            raise ConfigError("无法读写手机访问配置，请检查数据目录的权限") from None

    def _apply(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        if self._closed or self.panel.away:
            raise ConfigError("面板正在退出或已搬走，请刷新")
        try:
            item = Mobile.load(self.home)
        except ConfigError:
            if action == "status":
                return {"target": self._target(None), "broken": True}
            if action != "disable":
                raise
            item = None
        if action != "status" and self._target(item) != body.get("target"):
            raise ConfigError("手机入口已变更，请刷新后重试")
        extra: dict[str, Any] = {}
        if action == "disable":
            disable(self.home)
            self._stop()
            item = None
        elif action in {"enable", "provision"}:
            if action == "provision" and not self.panel.outbox:
                raise ConfigError("临时入口只用于服务器部署")
            if item:
                raise ConfigError("已有手机入口，更换地址或端口请先关闭")
            # 桌面默认只扫码，确实要手动登录时才另外生成并显示口令。
            item, _ = Mobile.new(str(body.get("origin", "")), body.get("port", DEFAULT_PORT))
            self._listen(item)
            try:
                item.save(self.home)
            except Exception:
                self._stop()
                raise
            if action == "provision":
                self._pending = Timer(420, self._expire, (self._target(item),))
                self._pending.daemon = True
                self._pending.start()
        elif item and action == "start":
            self._listen(item)
        elif item and action == "config":
            extra["caddyfile"] = item.caddyfile()
            if self._gate:
                extra["entrance"] = self._gate.entrance
        elif item and action == "rotate":
            item, extra["code"] = item.rotate()
            item.save(self.home)
        elif action != "status" and not (item and self.origin()):
            raise ConfigError("请先启动手机入口")
        result = {"target": self._target(item), "port": DEFAULT_PORT, **extra}
        if not item:
            return result
        live = bool(self.origin())
        if self._gate and live:
            if self._certificate:
                result["certificate"] = self._certificate
            if action in {"enable", "provision", "start", "config", "rotate", "check"}:
                action = "status"
            result.update(self._gate.manage(action, body))
        return dict(result, origin=item.origin, port=item.port, listening=live)
