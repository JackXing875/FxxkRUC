"""监控主循环：检查 → 对比 → 通知 → 保存。"""

from __future__ import annotations

import contextlib
import logging
import random
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from threading import Event, Lock
from typing import Literal

from ruc_score import messages
from ruc_score.client import RucClient
from ruc_score.client.jw import PATHS
from ruc_score.config import Config
from ruc_score.diff import Change, compare
from ruc_score.errors import (
    AccountLimited,
    ApiError,
    Elsewhere,
    LoginFailed,
    LoginRequired,
    NetworkError,
    RucScoreError,
    SessionConflict,
)
from ruc_score.login import LoginService, PendingWeChat
from ruc_score.models import MAIN_PROGRAM, Snapshot
from ruc_score.notify import Compose, Delivery, Notifier
from ruc_score.notify.webpush import PhoneChannel
from ruc_score.storage import HistoryEntry, State, StateStore

log = logging.getLogger(__name__)

YIELD_SECONDS = 30 * 60
"""发现本人正在使用教务系统时，让路多久。"""
KEEP_ALIVE_SECONDS = 20 * 60
"""非查分时段多久续期一次。"""
BORROW_SECONDS = 30
"""登录态正在用着的时候，最多等多久。"""
STUMBLES_ALLOWED = 4
"""程序自身连续出错这么多次（约七分钟）之后，通知本人。"""
OUTAGE_FAILURES = 6
OUTAGE_SECONDS = 3 * 3600
NAP_SECONDS = 30
"""睡着的时候，最多隔这么久看一眼时间。"""
ASK_SECONDS = (3, 10)
"""登录链接发出去以后，隔几秒问一次本人点了没有。头十分钟问得勤，之后慢一点。"""
KEEN_SECONDS = 10 * 60
NEW_LINK_SECONDS = 3600
"""发出去的链接失效了，至少隔这么久才发新的，免得反复打扰。"""
STUMBLE_SECONDS = 5 * 60
"""后台出了意外，隔这么久再试。"""

Activity = Literal["idle", "checking", "awaiting_login"]


class Status(str, Enum):
    STARTED = "started"
    UNCHANGED = "unchanged"
    UPDATED = "updated"
    LOGIN_REQUIRED = "login_required"
    BUSY = "busy"
    UNREACHABLE = "unreachable"
    IDLE = "idle"


@dataclass(frozen=True)
class Result:
    status: Status
    message: str
    changes: list[Change] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in {Status.STARTED, Status.UNCHANGED, Status.UPDATED, Status.IDLE}


class Monitor:
    def __init__(
        self,
        config: Config,
        store: StateStore | None = None,
        *,
        clock: Callable[[], float] = time.time,
        on_login_prompt: Callable[[PendingWeChat], None] | None = None,
        attended: bool = False,
    ) -> None:
        self.config = config
        self.store = store or config.store()
        self.notifier = Notifier(config.notify, config.privacy.detail)
        self.login = LoginService(config, self.store)
        self.phones: Callable[[str], dict[str, PhoneChannel]] = lambda _: {}
        self._phone_login: dict[str, tuple[float, float]] = {}
        self.attended = attended
        """有界面可以登录：第一次登录由本人在界面上完成，不必推送链接。"""
        self.invitation: PendingWeChat | None = None
        """推送出去、本人还没有点的登录链接。没点之前一直替它续着，什么时候点都行。"""
        self.next_at = 0.0
        self.last_result: Result | None = None
        self.trouble = ""
        """循环里发生的意外，恢复之后清空。"""
        self.undelivered = ""
        """最近一次通知有哪些渠道没发出去，以及原因。"""
        self._clock = clock
        self._on_login_prompt = on_login_prompt
        self._resident = False
        """一直在后台运行，不是只查一次。"""
        self._link_lost = True
        """上次推送的链接已经不能用了：程序重启过，或者电脑睡眠太久，续不回来了。"""
        self._refusal: LoginFailed | None = None
        """本人在微信里确认了，但是没能登录。"""
        self._invited_at = 0.0
        self._missed: list[str] = []
        """登录链接发出去时，没有收到的渠道。"""
        self._checking = False
        self._running = Lock()
        self._stopping = Event()
        self._hurry = Event()
        self._manual = False
        self._stumbles = 0
        self._alarmed = False
        self._announced: dict[str, list[Change]] = {}
        """已经送达、但还没存进状态文件的变动。万一硬盘写满存不下来，下次也不重复通知。"""

    def reconfigure(self, config: Config) -> None:
        """换上新配置。循环会在半分钟内按新的间隔重新安排下次检查。"""
        self.notifier = Notifier(config.notify, config.privacy.detail)
        self.config = self.login.config = config
        self.undelivered = ""

    def now(self) -> float:
        return self._clock()

    @property
    def activity(self) -> Activity:
        if self._checking:
            return "checking"
        return "awaiting_login" if self.invitation else "idle"

    # ---- 单次检查 ----

    def check(self, *, prompt: bool = False, force: bool = True) -> Result:
        """查一次成绩。

        ``prompt``：登录失效时推送登录链接，用于无人值守的场景。
        ``force``：忽略"给本人让路"的等待期，用于手动触发。
        """
        return self._conclude(self._check(prompt, force))

    def keep_alive(self) -> Result:
        """只维持登录，不查成绩。"""
        return self._conclude(self._keep_alive())

    def _conclude(self, result: Result) -> Result:
        if result.ok:  # 已经登录好了
            self.uninvite()
        self.last_result = result
        return result

    def uninvite(self) -> None:
        """不再等推送出去的那个链接：本人用别的方式登录了，或者主动退出了。"""
        self.invitation, self._refusal, self._link_lost = None, None, True

    @contextlib.contextmanager
    def borrow(self) -> Iterator[RucClient]:
        """借用登录态做查分以外的事，例如选课。

        token 一续期，旧的就可能作废，所以大家轮流用同一份，不能各拿各的。
        """
        if not self._running.acquire(timeout=BORROW_SECONDS):
            raise NetworkError("正在查分，过一会儿再试")
        try:
            state = self.store.load()
            with self._client(state) as client:
                yield client
            if state.busy_until:
                with self.store.update() as latest:
                    latest.busy_until = 0.0
        except LoginRequired:
            self._hurry.set()  # 由查分的那边推送登录链接
            raise
        except SessionConflict:
            with self.store.update() as latest:
                _make_way(latest, self._clock())
            raise
        finally:
            self._running.release()

    @contextlib.contextmanager
    def _client(self, state: State) -> Iterator[RucClient]:
        """用保存的登录态访问教务系统，续期过就存回去，中途出错、被迫退出也不能丢。"""
        saved = state.session.to_dict() if state.session else None

        def keep() -> None:
            nonlocal saved
            if client.jw.token and client.export().to_dict() != saved:
                with self.store.update() as latest:
                    self._save_session(latest, state, client)
                saved = client.session.to_dict()

        client = self.login.client(state)
        client.on_renewal = keep
        try:
            yield client
        finally:
            keep()

    def _check(self, prompt: bool, force: bool) -> Result:
        with self._running:
            state = self.store.load()
            if not force and 0 < state.busy_until - self._clock() <= YIELD_SECONDS:
                return Result(Status.BUSY, "你正在使用教务系统，稍后再查")
            self._checking = True
            try:
                result = self._attempt(state)
                if result.status is Status.LOGIN_REQUIRED and prompt and self._prompt_login(state):
                    result = self._attempt(self.store.load())
            finally:
                self._checking = False
            return result

    def _keep_alive(self) -> Result:
        with self._running:
            try:
                with self._client(self.store.load()) as client:
                    client.ensure()
            except LoginRequired as exc:
                return Result(Status.LOGIN_REQUIRED, str(exc))
            except (ApiError, LoginFailed, NetworkError) as exc:
                return Result(Status.UNREACHABLE, str(exc))
            return Result(Status.IDLE, "不在查分时段，已维持登录")

    def _attempt(self, state: State) -> Result:
        try:
            with self._client(state) as client:
                snapshot = self._fetch(client, state)
        except LoginRequired as exc:
            return self._failed(Status.LOGIN_REQUIRED, str(exc) + self._lasted(state))
        except SessionConflict:
            return self._failed(Status.BUSY, "账号正在别处登录，先暂停半小时，免得把你挤下线")
        except (ApiError, LoginFailed, NetworkError) as exc:
            return self._failed(Status.UNREACHABLE, str(exc))
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            # 学校返回了没见过的格式。异常内容可能带着成绩，只写进调试日志
            log.debug("无法解析教务系统的数据", exc_info=True)
            message = f"看不懂教务系统返回的数据（{type(exc).__name__}），可能需要更新 RUC-Score"
            return self._failed(Status.UNREACHABLE, message)
        return self._accept(state, client, snapshot)

    def _fetch(self, client: RucClient, state: State) -> Snapshot:
        options = self.config.monitor
        snapshot = client.signed_in(
            lambda: client.fetch(
                rank=options.ranking,
                minor=options.include_minor,
                graduate=options.include_graduate,
            )
        )
        if state.snapshot and _suddenly_empty(state.snapshot, snapshot):
            raise NetworkError("成绩列表意外为空，忽略这次结果")
        return snapshot

    def _accept(self, used: State, client: RucClient, snapshot: Snapshot) -> Result:
        changed_hands = Result(Status.IDLE, "检查期间换了账号，这次结果作废")
        state = self.store.load()  # 查询花了几秒，别处可能也查过了，要和最新的记录比
        if state.owner != used.owner:
            return changed_hands
        previous = state.snapshot
        if previous is None:
            kept, changes, missing = snapshot, list[Change](), dict[str, int]()
            unsent = dict[str, list[Change]]()
            self.send(messages.monitoring_started(snapshot))
        else:
            kept, changes, missing = compare(previous, snapshot, state.missing)
            unsent = self._announce(changes, state.unsent, previous, kept)
        nudged = kept.evaluation_pending and (
            state.evaluation_notified or self.tell(messages.evaluation_pending())
        )

        now = self._clock()
        with self.store.update() as latest:
            if latest.owner != used.owner:
                return changed_hands
            latest.snapshot = kept
            latest.missing = missing
            latest.paths = {k: v for k, v in client.jw.paths.items() if v != PATHS.get(k)}
            latest.items = client.items
            latest.unsent = unsent
            latest.evaluation_notified = nudged
            latest.last_check_at = latest.last_success_at = now
            latest.last_error = ""
            latest.failures = 0
            latest.outage_notified = False
            latest.busy_until = 0.0
            if changes and previous is not None:
                latest.history.append(HistoryEntry(now, changes, previous.gpa, kept.gpa))
        self._announced = {}

        if previous is None:
            return Result(Status.STARTED, f"首次运行，已记录 {len(kept.courses)} 门课程")
        if changes:
            return Result(Status.UPDATED, f"发现 {len(changes)} 条成绩动态", changes)
        return Result(Status.UNCHANGED, "没有新成绩")

    def _failed(self, status: Status, message: str) -> Result:
        now = self._clock()
        outage = 0
        with self.store.update() as state:
            state.last_check_at = now
            state.last_error = message
            if status is Status.BUSY:
                _make_way(state, now)
            elif status is Status.UNREACHABLE:
                state.failures += 1
                down_for = now - (state.last_success_at or now)
                if (
                    state.failures >= OUTAGE_FAILURES
                    and down_for >= OUTAGE_SECONDS
                    and not state.outage_notified
                ):
                    outage = state.failures
        if outage and self.tell(messages.outage(message, outage)):
            with self.store.update() as state:
                state.outage_notified = True
        return Result(status, message)

    # ---- 通知 ----

    def send(
        self,
        compose: Compose | Mapping[str, Compose],
        *,
        phones: dict[str, PhoneChannel] | None = None,
    ) -> dict[str, Delivery]:
        """发通知，返回各个渠道收到没有。没发出去的原因，页面上也会写着。"""
        sent = self.notifier.send(compose, extra=phones) if phones else self.notifier.send(compose)
        if sent:
            self.undelivered = "；".join(item.error for item in sent.values() if not item.ok)
        return sent

    def tell(self, compose: Compose) -> bool:
        """发一条通知。是否至少有一个渠道送达；没有设置渠道也算，反正无处可发。"""
        sent = self.send(compose)
        return not sent or any(item.ok for item in sent.values())

    def _announce(
        self,
        changes: list[Change],
        unsent: dict[str, list[Change]],
        previous: Snapshot,
        kept: Snapshot,
    ) -> dict[str, list[Change]]:
        """把成绩变动发往各个渠道，连同以前没送达的一起。返回这次仍没送达的。

        每个渠道单独记账：电脑上弹出了通知，不代表手机也收到了。
        """
        phones = self.phones("grades")
        outboxes = {
            key: unsent.get(key, []) + changes for key in (*self.notifier.channels, *phones)
        }
        due = {k: v for k, v in outboxes.items() if v and v != self._announced.get(k)}
        letters = {
            k: messages.grades_changed(v, previous, kept) for k, v in due.items() if k not in phones
        }
        sent = self.send(letters, phones={k: v for k, v in phones.items() if k in due})
        delivered = {key for key, item in sent.items() if item.ok}
        self._announced |= {k: v for k, v in due.items() if k in delivered}
        return {k: v for k, v in due.items() if k not in delivered}

    def _lasted(self, state: State) -> str:
        """学校没有公布登录有效期，把实际维持了多久记下来，供本人参考。"""
        if not state.session or not state.last_success_at:
            return ""
        hours = (state.last_success_at - state.session.login_at) / 3600
        return f"（上次登录维持了 {hours:.0f} 小时）" if hours >= 1 else ""

    @staticmethod
    def _save_session(latest: State, used: State, client: RucClient) -> None:
        """保存续期后的登录态，除非检查期间本人已经重新登录或退出了。"""
        if latest.session and not _has_newer_login(latest, used):
            latest.session = client.export()

    # ---- 登录失效 ----

    def _remind_to_renew(self) -> None:
        """自动登录快到期了，提前说一声，本人可以挑方便的时候续期。"""
        state, now = self.store.load(), self._clock()
        session = state.session
        if not session or state.renewal_notified or not session.needs_renewal(now):
            return
        if not self.config.monitor.is_active(now):
            return
        where = "打开面板，点「续期」" if self.attended else "运行 `ruc-score login --password`"
        what = "填一次验证码" if state.credentials else "用密码登录一次"
        how = f"{where}，{what}，又能用 7 天。"
        if self.tell(messages.login_expiring(session.cas_expires_at or now, how)):
            with self.store.update() as latest:
                latest.renewal_notified = not _has_newer_login(latest, state)

    def _logged_in_elsewhere(self, used: State) -> bool:
        """检查期间，本人是否已经在面板或另一个终端里登录好了。"""
        return _has_newer_login(self.store.load(), used)

    def _prompt_login(self, state: State) -> bool:
        """把登录链接推送出去。已经登录好了，或者等到了本人确认，返回 ``True``。

        只有查一次就结束的才在这里等。一直运行的不等，发完就去做别的，见 :meth:`_glance`。
        """
        if self._logged_in_elsewhere(state):
            return True
        now, cooldown = self._clock(), self.config.login.cooldown_hours * 3600
        if not self.config.monitor.is_active(now):
            return False
        # 登录链接仍只走原有渠道。手机只收到提示，按设备和这次登录单独冷却。
        if state.session:
            started = state.session.login_at
            phones = self.phones("login")
            self._phone_login = {
                k: (stamp, sent_at)
                for k, (stamp, sent_at) in self._phone_login.items()
                if k in phones and stamp == started and 0 <= now - sent_at < cooldown
            }
            waiting = {k: v for k, v in phones.items() if k not in self._phone_login}
            if waiting:
                sent_push = self.send({}, phones=waiting)
                self._phone_login.update({k: (started, now) for k, r in sent_push.items() if r.ok})
        if not self.notifier:
            return False
        if self.attended and not state.session:  # 还没登录过，或者本人主动退出了
            return False
        ago, patience = now - (state.login_prompted_at or 0), cooldown
        if self._refusal:
            patience = 0
        elif self._resident and self._link_lost:
            patience = min(cooldown, NEW_LINK_SECONDS)
        if 0 <= ago < patience:
            if self.invitation:
                self._invite_missed(self.invitation)
            else:
                log.info("刚推送过登录链接，暂不重复打扰")
            return False
        useful = self._link_is_useful()
        pending = self._new_link() if useful else None
        if pending is None and not self._refusal and 0 <= ago < cooldown:
            return False  # 还是没能生成链接，没有新的可说
        sent = self.send(self._login_message(pending))
        if not any(item.ok for item in sent.values()):
            return False
        self._missed = [key for key, item in sent.items() if not item.ok]
        self._link_lost, self._refusal = useful and pending is None, None
        with self.store.update() as latest:
            if _has_newer_login(latest, state):
                return True
            latest.login_prompted_at = now
        if pending is None:
            return False
        if self._on_login_prompt:
            self._on_login_prompt(pending)
        if not self._resident:
            return self._await_confirmation(pending, state)
        log.info("登录链接已推送，等本人确认")
        self.invitation, self._invited_at = pending, now
        return False

    def _invite_missed(self, pending: PendingWeChat) -> None:
        """把同一个链接补发给上次没收到的渠道：电脑上弹出了通知，不代表手机也收到了。"""
        if self._missed:
            sent = self.send(dict.fromkeys(self._missed, self._login_message(pending)))
            self._missed = [key for key, item in sent.items() if not item.ok]

    def _link_is_useful(self) -> bool:
        if isinstance(self._refusal, AccountLimited):
            return False
        # 一直运行的，手机上收不到、终端里也不显示二维码，就没有地方点
        return not self._resident or self.notifier.reaches_phone or bool(self._on_login_prompt)

    def _new_link(self) -> PendingWeChat | None:
        try:
            return self.login.start_wechat()
        except (LoginFailed, NetworkError) as exc:
            log.warning("生成登录链接失败：%s", exc)
            return None

    def _login_message(self, pending: PendingWeChat | None) -> Compose:
        # 异常里后面的话是写给命令行的
        reason = str(self._refusal).partition("。")[0].partition("，请改用")[0]
        refused = f"刚才没能登录：{reason}。" if self._refusal else ""
        if pending is None:
            where = "打开面板" if self.attended else "运行 `ruc-score login`"
            how = "，用密码登录" if isinstance(self._refusal, AccountLimited) else "重新登录"
            return messages.login_expired_hint(f"{refused}请{where}{how}。")
        options = self.config.login
        limit = (
            f"RUC-Score 开着的时候，{options.cooldown_hours:g} 小时内都有效，不用马上点。"
            if self._resident
            else f"请在 {options.wait_minutes:g} 分钟内点。"
        )
        return messages.login_needed(pending.link, pending.image, limit, refused)

    def _glance(self) -> float:
        """推送出去的登录链接，看看本人点了没有。返回最多过多少秒再来看。"""
        pending = self.invitation
        if pending is None:
            return NAP_SECONDS
        # 选课那边正在用登录态，或者正在搬到服务器上，这次就不看了
        if self._running.acquire(blocking=False):
            try:
                self._ask(pending)
            finally:
                self._running.release()
        return ASK_SECONDS[self._clock() - self._invited_at > KEEN_SECONDS]

    def _ask(self, pending: PendingWeChat) -> None:
        try:
            if self.attended and not self.store.load().session:  # 发出去以后，本人退出了登录
                self.uninvite()
            elif pending.poll():
                log.info("登录成功")
                self.uninvite()
                self._hurry.set()
        except LoginFailed as exc:
            log.warning("推送出去的登录链接不能用了：%s", exc)
            self.uninvite()
            if pending.confirmed or isinstance(exc, AccountLimited):
                self._refusal = exc  # 本人还拿着手机，马上告诉他
                self._hurry.set()
        except (ApiError, NetworkError) as exc:
            # 一时出错，过一会儿接着问。尤其是本人已经点过了的时候，不能让那一次白费
            log.debug("还不知道本人点了没有：%s", exc)
        except Elsewhere:
            raise
        except Exception as exc:  # 例如硬盘写满了，登录存不下来。接着试，不能让循环停掉
            expected = isinstance(exc, RucScoreError)
            log.error("登录时出错：%s", exc, exc_info=None if expected else exc)

    def _await_confirmation(self, pending: PendingWeChat, state: State) -> bool:
        cancel, minutes = Event(), self.config.login.wait_minutes

        def look_around(_: float) -> None:
            if self._stopping.is_set() or self._logged_in_elsewhere(state):
                cancel.set()

        log.info("登录链接已推送，等待确认（最多 %g 分钟）", minutes)
        try:
            pending.wait(minutes * 60, cancel=cancel, on_tick=look_around)
        except (ApiError, LoginFailed, LoginRequired, NetworkError) as exc:
            if self._logged_in_elsewhere(state):
                return True
            log.warning("%s", exc)
            if pending.confirmed:  # 本人确认了，是学校那边没接住，下次检查时再发一个链接
                with self.store.update() as latest:
                    latest.login_prompted_at = None
            return False
        log.info("登录成功")
        return True

    # ---- 常驻 ----

    def watch(self, on_result: Callable[[Result], None] | None = None) -> None:
        """循环检查，直到 :meth:`stop`。

        没有人会一直盯着后台程序，所以出了意外也不能停：记下来，过一会儿再试。
        """
        self._resident = True
        while not self._stopping.is_set():
            self._hurry.clear()
            manual, self._manual = self._manual, False
            try:
                result = self._turn(manual)
                self.trouble = ""
                if result.ok:
                    self._remind_to_renew()
                self._rest(result, on_result)
                self._stumbles, self._alarmed = 0, False
            except Elsewhere:  # 搬到服务器上了，这里就到此为止
                raise
            except Exception as exc:
                self._stumble(exc)

    def _turn(self, manual: bool) -> Result:
        if manual or self.config.monitor.is_active(self._clock()):
            # 手动检查说明本人就在旁边，登录失效时直接提示即可
            return self.check(prompt=not manual, force=manual)
        return self.keep_alive()

    def _stumble(self, exc: Exception) -> None:
        self._stumbles += 1
        if isinstance(exc, RucScoreError):
            log.error("检查出错：%s", exc)
            self.trouble = str(exc)
        else:
            log.error("检查时发生意外", exc_info=exc)
            self.trouble = f"检查时发生意外（{type(exc).__name__}），详情见日志"
        now, enough = self._clock(), self._stumbles >= STUMBLES_ALLOWED
        if enough and not self._alarmed and self.config.monitor.is_active(now):
            how = "到面板的设置里诊断" if self.attended else "运行 `ruc-score doctor`"
            self._alarmed = self.tell(messages.monitoring_broken(self.trouble, how))
        delay = min(60 * 2 ** (self._stumbles - 1), 1800)
        self._sleep(lambda: now + delay)

    def check_soon(self) -> None:
        """不等了，立刻开始下一次检查。"""
        self._manual = True
        self._hurry.set()

    def stop(self) -> None:
        self._stopping.set()
        self._hurry.set()

    def retire(self, timeout: float) -> bool:
        """等正在用登录态的都用完，以后谁也不能再用。没等到就返回 ``False``。"""
        return self._running.acquire(timeout=timeout)

    def _rest(self, result: Result, on_result: Callable[[Result], None] | None) -> None:
        """等到下一次检查。改了配置能及时生效，因为每次睡醒都重新算一遍时间。"""
        finished, jitter = self._clock(), random.uniform(0.9, 1.1)  # noqa: S311
        self.next_at = self.next_check(result, finished, jitter)
        if on_result:
            on_result(result)
        self._sleep(lambda: self.next_check(result, finished, jitter))

    def _sleep(self, until: Callable[[], float]) -> None:
        def due() -> float:
            self.next_at = until()
            return self.next_at

        nap(due, self._hurry, self._clock, self._glance)

    def next_check(self, result: Result, finished: float, jitter: float = 1.0) -> float:
        """上一次检查在 ``finished`` 时结束，下一次应当在什么时候。"""
        state = self.store.load()
        until_active = self.config.monitor.seconds_until_active(finished)
        if until_active:
            delay = min(until_active, KEEP_ALIVE_SECONDS)
        else:
            delay = self.config.monitor.interval_minutes * 60 * jitter
        if result.status is Status.UNREACHABLE:
            delay *= min(2 ** max(state.failures - 1, 0), 6)
        elif result.status is Status.BUSY:
            delay = max(delay, state.busy_until - finished)
        expires = state.session.token_expires_at if state.session else None
        if result.ok and expires and expires > finished:  # 赶在 token 过期之前续上
            delay = min(delay, max(expires - finished - 60, 60))
        return finished + delay


def nap(
    until: Callable[[], float],
    hurry: Event,
    clock: Callable[[], float],
    glance: Callable[[], float] = lambda: NAP_SECONDS,
) -> None:
    """睡到 ``until()``，或者被 ``hurry`` 叫醒。

    每次最多睡半分钟再看一眼时间：笔记本合盖几小时后再打开，也会马上醒来，
    而不是接着数完剩下的几分钟。``glance`` 在每次躺下之前做一次，返回这次最多睡几秒。
    """
    latest = clock()
    while not hurry.is_set():
        at, now = until(), clock()
        # 开机校时可能把钟往回拨几个小时，那样算出来的时间不能当真
        if now >= at or now < latest - 60:
            break
        latest = now
        hurry.wait(min(at - now, glance()))


def patrol(
    look: Callable[[], float],
    wake: Event,
    stopping: Event,
    clock: Callable[[], float],
    first: float = 0,
) -> None:
    """隔一阵子看一次，直到 ``stopping``。``look`` 返回过多久再来，``wake`` 一响就不等了。

    没有人会一直盯着后台程序，所以出了意外也不能停：记下来，过一会儿再看。
    """
    due = clock() + first

    def until() -> float:
        return due

    while True:
        nap(until, wake, clock)
        wake.clear()
        if stopping.is_set():
            return
        try:
            again = look()
        except Exception as exc:
            expected = isinstance(exc, RucScoreError)
            log.error("后台出错，过一会儿再试：%s", exc, exc_info=None if expected else exc)
            again = STUMBLE_SECONDS
        due = clock() + again


def _make_way(state: State, now: float) -> None:
    """本人正在别处用这个账号，先让一让。"""
    state.busy_until = now + YIELD_SECONDS
    if state.session:
        state.session.token = ""  # 旧 token 已被顶掉，下次直接静默登录


def _suddenly_empty(before: Snapshot, now: Snapshot) -> bool:
    """成绩单一下子全空了，多半是教务系统出错。辅修还在也一样，主修不会整个消失。"""
    main_before, main_now = (
        any(course.program == MAIN_PROGRAM for course in snapshot.courses)
        for snapshot in (before, now)
    )
    return (main_before and not main_now) or bool(before.courses and not now.courses)


def _has_newer_login(latest: State, used: State) -> bool:
    before = used.session.login_at if used.session else 0.0
    return latest.session is not None and latest.session.login_at > before
