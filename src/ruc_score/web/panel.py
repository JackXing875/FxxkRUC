"""面板的后台：查分和选课的线程，以及进行中的登录。"""

from __future__ import annotations

import base64
import secrets
import time
from threading import Event, Lock, Thread
from typing import Any, Protocol

from ruc_score import autostart, doctor, messages, settings, update
from ruc_score.client import Session
from ruc_score.errors import ApiError, ConfigError, LoginFailed, NetworkError, NotifyError
from ruc_score.login import PendingPassword, PendingWeChat
from ruc_score.monitor import Monitor, Result
from ruc_score.notify import Notifier
from ruc_score.picker import Picker
from ruc_score.web import view


class Shell(Protocol):
    """桌面版的窗口和图标。网页版没有。"""

    def show(self) -> None:
        """打开窗口，已经开着就放到最前面。"""

    def refresh(self, result: Result | None = None) -> None:
        """查过一次、登录变了，或者新成绩看过了，图标要跟着变。"""


class Panel:
    def __init__(
        self,
        monitor: Monitor,
        *,
        token: str = "",
        demo: bool = False,
        shell: Shell | None = None,
    ) -> None:
        self.monitor = monitor
        self.picker = Picker(monitor)
        self.token = token
        self.demo = demo
        self.shell = shell
        self.id = secrets.token_hex(8)
        """同一台机器上可能有几个人的面板，靠它认出自己的。"""
        self.leaving = Event()
        """有人让面板退出。"""
        self._pending: PendingWeChat | PendingPassword | None = None
        self._login = Lock()
        """学校的登录流程是有状态的，页面上的重复点击要排队。"""
        self._threads = [
            Thread(target=monitor.watch, args=(self._changed,), name="monitor", daemon=True),
            Thread(target=self.picker.run, name="picker", daemon=True),
        ]

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self.monitor.stop()
        self.picker.stop()
        for thread in self._threads:
            thread.join(timeout=3)

    def _changed(self, result: Result | None = None) -> None:
        if self.shell:
            self.shell.refresh(result)

    # ---- 查看 ----

    def view(self) -> dict[str, Any]:
        startup = autostart.enabled() if self.shell else None
        return view.build(self.monitor, self.picker, demo=self.demo, autostart=startup)

    def mark_seen(self, until: float | None = None) -> None:
        """``until`` 是页面上最晚一条的时间，在它之后的还没显示出来，不算看过。"""
        now = self.monitor.now()
        with self.monitor.store.update() as state:
            # 钟快的时候记下的，会比现在还晚；照着它记，接下来几小时新出的就都算看过了
            state.seen_at = max(state.seen_at, min(until or now, now))
        self._changed()

    def unseen(self) -> int:
        """有几门课的变动还没看过。"""
        state = self.monitor.store.load()
        fresh = [entry for entry in state.history if entry.at > state.seen_at]
        return len({change.course.identity for entry in fresh for change in entry.changes})

    # ---- 登录 ----

    def start_wechat(self, switch: bool) -> dict[str, Any]:
        with self._login:
            pending = self.monitor.login.start_wechat(switch=switch)
            self._pending = pending
            return {"image": _data_url(pending.image, "png"), "link": pending.link}

    def poll_wechat(self) -> dict[str, Any]:
        with self._login:
            pending = self._pending
            if not isinstance(pending, PendingWeChat):
                raise LoginFailed("这个二维码已经失效，请重新获取")
            try:
                session = pending.poll()
            except (ApiError, NetworkError) as exc:  # 一时出错，页面会接着问
                return {"done": False, "problem": str(exc)}
            return self._logged_in(session) if session else {"done": False}

    def start_password(self, switch: bool) -> dict[str, Any]:
        with self._login:
            pending = self.monitor.login.start_password(switch=switch)
            self._pending = pending
            saved = pending.saved.username if pending.saved else ""
            return {"captcha": _captcha(pending), "saved": saved}

    def refresh_captcha(self) -> dict[str, Any]:
        with self._login:
            return {"captcha": _captcha(self._password_login())}

    def submit_password(
        self, username: str, password: str, captcha: str, *, remember: bool
    ) -> dict[str, Any]:
        with self._login:
            pending = self._password_login()
            return self._logged_in(pending.submit(username, password, captcha, remember=remember))

    def submit_saved(self, captcha: str) -> dict[str, Any]:
        with self._login:
            return self._logged_in(self._password_login().submit_saved(captcha))

    def logout(self) -> None:
        self.monitor.login.logout()
        self.monitor.cancel_prompt.set()
        self._changed()

    def _password_login(self) -> PendingPassword:
        if not isinstance(self._pending, PendingPassword):
            raise LoginFailed("登录页已经失效，请重新打开登录窗口")
        return self._pending

    def _logged_in(self, session: Session) -> dict[str, Any]:
        self._pending = None
        self.monitor.cancel_prompt.set()
        self.monitor.check_soon()
        self.picker.hurry()
        return {"done": True, "name": session.name}

    # ---- 设置 ----

    def settings(self) -> dict[str, Any]:
        return settings.describe(self.monitor.config)

    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        self.monitor.reconfigure(settings.save(self.monitor.config, data))
        return self.settings()

    def test_channel(self, channel: dict[str, Any]) -> None:
        """用页面上填的参数（可能还没保存）发一条测试通知。"""
        config = self.monitor.config
        if config.read_only:
            raise ConfigError("请用 `ruc-score test-notify` 测试环境变量里的渠道")
        values = settings.restore(channel, settings.stored_channels(config))
        (result,) = Notifier([values]).send(messages.test_message()).values()
        if not result.ok:
            raise NotifyError(result.error)
        self.monitor.undelivered = ""

    # ---- 程序本身 ----

    def start_with_system(self, on: bool) -> None:
        if not self.shell:
            raise ConfigError("请用 `ruc-score autostart` 设置开机自启")
        autostart.register() if on else autostart.disable()

    def newer_version(self) -> dict[str, str]:
        return {"version": update.newer_version(), "page": update.RELEASES}

    def diagnose(self) -> list[dict[str, str]]:
        if self.demo:
            raise ConfigError("演示没有连学校，不用诊断")
        kind = "桌面版" if self.shell else "网页版"
        found = [{"level": "", "name": "版本", "detail": doctor.about(kind)}]
        for name, outcome in doctor.run(self.monitor.config, self.monitor):
            found.append({"level": outcome.level, "name": name, "detail": outcome.detail})
        return found


def _captcha(pending: PendingPassword) -> str:
    return _data_url(pending.captcha(), "jpeg") if pending.needs_captcha else ""


def _data_url(data: bytes, kind: str) -> str:
    return f"data:image/{kind};base64,{base64.b64encode(data).decode()}"


def wait_a_moment() -> None:
    """拖慢对访问口令的猜测。"""
    time.sleep(0.5)
