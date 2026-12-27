"""面板的后台：查分、选课和提醒作业的线程，以及进行中的登录。

它们可以放到服务器上运行，见 ``remote/server.py``。那时这里的线程都停着，
页面上的内容和操作经它转给那边。
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import time
from dataclasses import asdict
from threading import Event, Lock, Thread
from typing import TYPE_CHECKING, Any, Literal, Protocol

from ruc_score import __version__, autostart, doctor, messages, settings, update
from ruc_score.campus_auth import CampusAccess
from ruc_score.client import Session
from ruc_score.config import Config
from ruc_score.errors import (
    ApiError,
    ConfigError,
    LoginFailed,
    NetworkError,
    NotifyError,
    ServerError,
)
from ruc_score.login import PendingPassword, PendingWeChat
from ruc_score.monitor import Monitor, Result, Status
from ruc_score.notify import Notifier
from ruc_score.picker import DAYTIME, Picker
from ruc_score.reminder import Reminder
from ruc_score.remote.outbox import Outbox
from ruc_score.remote.place import Place
from ruc_score.schedule import Schedule
from ruc_score.traffic import Meter
from ruc_score.web import view
from ruc_score.web.mobile_admin import MobileAdmin

if TYPE_CHECKING:
    from ruc_score.desktop.updater import Updater
    from ruc_score.remote.server import Server

HALT_SECONDS = 150
"""停下查分和选课时最多等多久。学校的网站慢的时候，一次查询就要一两分钟。"""

Standing = Literal["ok", "signed_out", "expired", "unsure"]
"""图标上要不要提醒：没登录过，登录过期了，或者那台服务器上现在怎么样不清楚。"""


log = logging.getLogger(__name__)


class Shell(Protocol):
    """桌面版的窗口和图标。网页版没有。"""

    updater: Updater | None
    """用安装程序装的才能自己更新。"""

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
        outbox: Outbox | None = None,
    ) -> None:
        self.monitor = monitor
        # 演示在夜里也要看得到选上的过程
        self.picker = Picker(monitor, (0, 24 * 60) if demo else DAYTIME)
        self.reminder = Reminder(monitor)
        self.schedule = Schedule(monitor)
        self.token = token
        self.phones = MobileAdmin(self)
        self.monitor.phones = self.phones.channels
        self._traffic_lock = Lock()
        self._traffic_event = ""
        self._traffic_sent: set[str] = set()
        self.demo = demo
        self.shell = shell
        self.outbox = outbox
        """在服务器上运行时，要让本人的电脑弹出来的通知。"""
        self.id = secrets.token_hex(8)
        """同一台机器上可能有几个人的面板，靠它认出自己的。"""
        self.leaving = Event()
        """有人让面板退出。"""
        self._pending: PendingWeChat | PendingPassword | None = None
        self._login = Lock()
        """学校的登录流程是有状态的，页面上的重复点击要排队。"""
        self._threads: list[Thread] = []
        self.meter = None if outbox else self._campus_meter()
        """校园网的流量。服务器不在校园网里，查不到。"""
        self.server: Server | None = None
        """没有放到服务器上的话，连 SSH 的组件都不载入，多数人用不着。"""
        if Place.load(self.config.home):
            self.the_server()

    def start(self) -> None:
        if self.away:
            log.info("查分和选课在服务器上运行，这台电脑上不运行")
        else:
            self._launch()
        if self.server:
            self.server.start()
        if self.meter and not self.demo:
            Thread(target=self.meter.run, name="traffic", daemon=True).start()

    def stop(self, timeout: float = 3) -> None:
        """手上正在做的，最多等它 ``timeout`` 秒。"""
        self.phones.close()
        if self.server:
            self.server.stop()
        if self.meter:
            self.meter.stop()
        self._stop_threads(timeout)

    def _launch(self) -> None:
        self._threads = [
            Thread(target=self.monitor.watch, args=(self.changed,), name="monitor", daemon=True),
            Thread(target=self.picker.run, name="picker", daemon=True),
            Thread(target=self.reminder.run, name="reminder", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _campus_meter(self) -> Meter:
        return Meter(
            self.config.home / "traffic-reminded",
            limit=lambda: self.config.traffic.remind_below,
            tell=lambda compose: self.monitor.tell(compose),
            push=self.push_traffic,
            access=None if self.demo else CampusAccess(self.config),
            changed=self.changed,
        )

    def push_traffic(self, event: str) -> bool:
        """校园网在电脑上查询。托管时只转发一个随机事件编号，不上传账号、余额或用量。"""
        if not isinstance(event, str) or not re.fullmatch("[0-9a-f]{24}", event):
            raise ConfigError("低流量提醒编号无效")
        if self.server and self.away:
            try:
                reply = self.server.relay(
                    "POST", "/api/mobile/traffic", json.dumps({"event": event}).encode(), timeout=18
                )
                return reply.status == 200 and json.loads(reply.body) == {"ok": True}
            except (ServerError, ValueError):
                return False
        with self._traffic_lock:
            if event != self._traffic_event:
                self._traffic_event = event
                self._traffic_sent.clear()
            phones = self.monitor.phones("traffic")
            waiting = {k: v for k, v in phones.items() if k not in self._traffic_sent}
            sent = self.monitor.send({}, phones=waiting)
            self._traffic_sent.update(k for k, r in sent.items() if r.ok)
            return all(r.ok for r in sent.values())

    def _stop_threads(self, timeout: float) -> bool:
        """返回是不是都停下来了。"""
        for job in (self.monitor, self.picker, self.reminder):
            job.stop()
        deadline = time.monotonic() + timeout
        for thread in self._threads:
            thread.join(timeout=max(deadline - time.monotonic(), 0))
        return not any(thread.is_alive() for thread in self._threads)

    # ---- 换个地方运行，见 remote/server.py ----

    @property
    def config(self) -> Config:
        return self.monitor.config

    @property
    def away(self) -> bool:
        """查分和选课现在不在这台电脑上运行。"""
        return self.server is not None and self.server.away

    def the_server(self) -> Server:
        if self.server is None:
            from ruc_score.remote.server import Server

            self.server = Server(self)
        return self.server

    def halt(self) -> None:
        """停下查分和选课。登录到一半的也作废。"""
        stopped = self._stop_threads(HALT_SECONDS)
        if not stopped or not self.monitor.retire(HALT_SECONDS):
            raise ServerError("正在进行的查分一直没有停下来，过几分钟再试")
        self.phones.pause()
        self._pending = None

    def resume(self, config: Config | None = None) -> None:
        """用保存的内容，从头开始查分和选课。"""
        self.monitor = Monitor(config or self.config, attended=True)
        self.monitor.phones = self.phones.channels
        self.picker = Picker(self.monitor)
        self.reminder = Reminder(self.monitor)
        self.schedule = Schedule(self.monitor)
        self._launch()
        self.changed()

    def mirror(self, config: Config) -> None:
        """换成新的设置。"""
        before = self.config.traffic
        self.monitor.reconfigure(config)
        self.reminder.hurry()  # 刚设好通知渠道的，该提醒的现在就提醒
        if self.meter and config.traffic != before:
            self.meter.hurry()

    def changed(self, result: Result | None = None) -> None:
        if self.shell:
            self.shell.refresh(result)

    # ---- 查看 ----

    def view(self, *, collect: bool = True) -> dict[str, Any]:
        server, away = self.server, self.away
        found = server.latest() if server and away else None
        if found is None:
            found = view.build(self.monitor, self.picker, self.reminder, away=away)
            if collect and not away:
                found["monitor"]["phone_topics"] = self.phones.active_topics()
        setup = server.setup if server else None
        return {
            **found,
            "version": __version__,
            "demo": self.demo,
            "autostart": autostart.enabled() if self.shell else None,
            "update": asdict(self.updater.progress) if self.updater else None,
            "traffic": self.meter.view() if self.meter else None,
            "campus": self.meter.access.view() if self.meter and self.meter.access else None,
            "server": server.view() if server else None,
            "setup": setup.view() if setup else None,
            "move": self.outbox.move if self.outbox else "",
            "notes": self.outbox.collect() if self.outbox and collect else [],
        }

    def mark_seen(self, until: float | None = None) -> None:
        """``until`` 是页面上最晚一条的时间，在它之后的还没显示出来，不算看过。"""
        now = self.monitor.now()
        with self.monitor.store.update() as state:
            # 钟快的时候记下的，会比现在还晚；照着它记，接下来几小时新出的就都算看过了
            state.seen_at = max(state.seen_at, min(until or now, now))
        self.changed()

    # ---- 图标要知道的 ----

    def unseen(self) -> int:
        """有几门课的变动还没看过。"""
        there = self.server.unseen() if self.server and self.away else None
        if there is not None:
            return there
        state = self.monitor.store.load()
        fresh = [entry for entry in state.history if entry.at > state.seen_at]
        return len({change.course.identity for entry in fresh for change in entry.changes})

    def standing(self) -> Standing:
        server = self.server if self.away else None
        if server and server.plight:
            return "unsure"
        signed_in = server.signed_in() if server else None
        if signed_in is None:
            signed_in = self.monitor.store.load().session is not None
        result = server.last_result if server else self.monitor.last_result
        expired = result and result.status is Status.LOGIN_REQUIRED
        return "signed_out" if not signed_in else "expired" if expired else "ok"

    def check_soon(self) -> None:
        """在图标上点了「立即检查」。"""
        if self.server and self.away:
            self.server.check_soon()
        else:
            self.monitor.check_soon()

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
        self.monitor.uninvite()
        self.changed()

    def _password_login(self) -> PendingPassword:
        if not isinstance(self._pending, PendingPassword):
            raise LoginFailed("登录页已经失效，请重新打开登录窗口")
        return self._pending

    def _logged_in(self, session: Session) -> dict[str, Any]:
        self._pending = None
        self.monitor.uninvite()
        self.monitor.check_soon()
        self.picker.hurry()
        self.reminder.hurry()
        return {"done": True, "name": session.name}

    # ---- 放到服务器上 ----

    def look_at_server(self, address: str, port: str, user: str) -> dict[str, Any]:
        """连上看一眼它的指纹，还没有把密码交给它。"""
        from ruc_score.remote.ssh import Address, host_key, met

        found = Address.parse(address, port, user)
        key = host_key(found)
        return {
            "address": found.host,
            "port": str(found.port),
            "user": found.user,
            "fingerprint": key.fingerprint,
            "kind": key.kind,
            "met": met(found, key),
        }

    def set_up_server(
        self,
        address: str,
        port: str,
        user: str,
        fingerprint: str,
        password: str,
        key: str,
        passphrase: str,
        *,
        with_password: bool,
    ) -> None:
        from ruc_score.remote.ssh import Address, Key

        if not password and not key:
            raise ServerError("请填写密码，或者选一个私钥文件")
        private = Key.private(key, passphrase) if key else None
        found = Address.parse(address, port, user)
        self.the_server().set_up(found, fingerprint, password, private, with_password=with_password)

    # ---- 设置 ----

    def settings(self) -> dict[str, Any]:
        return settings.describe(self.monitor.config)

    def save_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        self.mirror(settings.save(self.monitor.config, data))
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

    @property
    def updater(self) -> Updater | None:
        return self.shell.updater if self.shell else None

    def newer_version(self) -> dict[str, str]:
        version = update.newer_version()
        if version and self.updater:
            self.updater.hurry(version)
        return {"version": version, "page": update.RELEASES}

    def install_update(self) -> None:
        if not self.updater:
            raise ConfigError("请到发布页下载新版本")
        if self.server and self.server.setup and self.server.setup.running:
            raise ConfigError("正在往服务器上安装，等它装好再更新")
        self.updater.install()

    def diagnose(self) -> list[dict[str, str]]:
        if self.demo:
            raise ConfigError("演示没有连学校，不用诊断")
        kind = "桌面版" if self.shell else "服务器上的" if self.outbox else "网页版"
        found = [{"level": "", "name": "版本", "detail": doctor.about(kind)}]
        if self.server and self.away:
            return found + self.server.diagnose()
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
