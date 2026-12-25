from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace

import pytest

from conftest import Clock, Inbox, sign_in
from fake_ruc import FakeRuc, course, summary
from ruc_score import storage
from ruc_score.client import RucClient, jw
from ruc_score.errors import LoginFailed, LoginRequired, NetworkError, StateError
from ruc_score.login import LoginService, PendingWeChat
from ruc_score.models import Snapshot
from ruc_score.monitor import OUTAGE_SECONDS, YIELD_SECONDS, Monitor, Result, Status, patrol
from ruc_score.notify import Compose, Delivery
from ruc_score.notify.desktop import Desktop
from ruc_score.storage import State


@pytest.fixture(autouse=True)
def _grades(ruc: FakeRuc) -> None:
    ruc.rows = [course("数据结构", "92", jd=4.0, cjxm1="95"), course("微观经济学"), summary()]


@pytest.fixture
def ready(ruc: FakeRuc, monitor: Monitor, inbox: Inbox, clock: Clock) -> Monitor:
    """已经登录，也已经记录了第一份成绩。"""
    sign_in(ruc, monitor.login)
    with monitor.store.update() as state:
        assert state.session is not None
        state.session.login_at = state.session.renewed_at = clock.now
    assert monitor.check().status is Status.STARTED
    inbox.clear()
    return monitor


# ---- 主流程 ----


def test_first_check_records_a_baseline(ruc: FakeRuc, monitor: Monitor, inbox: Inbox) -> None:
    sign_in(ruc, monitor.login)
    assert monitor.check().status is Status.STARTED
    assert inbox.titles == ["成绩监控已开始运行"]
    state = monitor.store.load()
    assert state.snapshot is not None
    assert [c.name for c in state.snapshot.courses] == ["数据结构", "微观经济学"]
    assert state.snapshot.student.major == "哲学"
    assert state.snapshot.rank is not None
    assert state.snapshot.rank.major == "12"
    assert state.history == []


def test_new_grade_is_announced_once(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    assert ready.check().status is Status.UNCHANGED
    ruc.rows[1] = course("微观经济学", "87", jd=3.7, cjxm3="85")
    ruc.rows[2] = summary(sumxf=6, sumxfjd=23.1)
    result = ready.check()
    assert (result.status, len(result.changes)) == (Status.UPDATED, 1)
    (message,) = inbox
    assert message.title == "出分了：微观经济学 87"
    assert "A-，绩点 3.7，3 学分" in message.text
    assert "期末 85" in message.text
    assert "总绩点：3.700 → 3.850" in message.text
    (entry,) = ready.store.load().history
    assert (entry.gpa_before, entry.gpa_after) == (pytest.approx(3.7), pytest.approx(3.85))
    assert ready.check().status is Status.UNCHANGED
    assert len(inbox) == 1


def test_unsent_news_is_retried(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    ruc.rows[1] = course("微观经济学", "87")
    inbox.broken = True
    ready.check()
    inbox.broken = False
    assert ready.check().status is Status.UNCHANGED
    assert inbox.titles == ["出分了：微观经济学 87"]
    assert ready.store.load().unsent == {}
    assert len(ready.store.load().history) == 1


def test_every_channel_gets_the_news_exactly_once(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """电脑上弹出了通知，不代表手机也收到了：没收到的补发，收到了的不再打扰。"""
    popups: list[str] = []
    monkeypatch.setattr(Desktop, "send", lambda _, message: popups.append(message.title))
    ready.reconfigure(replace(ready.config, notify=[*ready.config.notify, {"type": "desktop"}]))
    ruc.rows[1] = course("微观经济学", "87")
    inbox.broken = True
    assert ready.check().status is Status.UPDATED
    assert ready.check().status is Status.UNCHANGED
    assert ready.undelivered == "自定义 Webhook：HTTP 500"
    inbox.broken = False
    ready.check()
    ready.check()
    assert inbox.titles == popups == ["出分了：微观经济学 87"]
    assert ready.undelivered == ""


def test_removed_channel_takes_its_backlog_along(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox
) -> None:
    ruc.rows[1] = course("微观经济学", "87")
    inbox.broken = True
    ready.check()
    ready.reconfigure(replace(ready.config, notify=[]))
    assert ready.undelivered == ""
    ready.check()
    assert ready.store.load().unsent == {}


@pytest.mark.parametrize("minor", [False, True])
def test_empty_list_is_treated_as_a_glitch(
    minor: bool, ruc: FakeRuc, ready: Monitor, inbox: Inbox
) -> None:
    ruc.minor_rows = [course("经济学原理", "88")]
    ready.config.monitor.include_minor = minor
    ready.check()
    ruc.rows, rows = [], ruc.rows
    assert ready.check().status is Status.UNREACHABLE
    ruc.rows = rows
    assert ready.check().status is Status.UNCHANGED
    assert inbox == []


def test_pending_evaluation_is_explained_once(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    ruc.can_view = False
    ready.check()
    ready.check()
    assert inbox.titles == ["有课程还没有评教"]
    assert ruc.bodies["findKccjList"]["kthList"] == ["KT001"]


def test_item_names_stay_put_when_the_lookup_fails(ruc: FakeRuc, ready: Monitor) -> None:
    ruc.broken.add("findCjxmInfo")
    assert ready.check().status is Status.UNCHANGED


def test_minor_and_graduate_courses(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    ruc.minor_rows = [course("经济学原理", "88")]
    ruc.graduate_rows = [course("高级算法", "91")]
    ready.config.monitor.include_minor = ready.config.monitor.include_graduate = True
    assert ready.check().status is Status.UNCHANGED  # 刚开启时，已有的成绩不算新闻
    ruc.minor_rows.append(course("会计学", "93"))
    assert [c.course.program for c in ready.check().changes] == ["辅修"]
    assert inbox.titles == ["出分了：会计学 93"]


def test_minor_grade_released_during_a_glitch_is_not_lost(ruc: FakeRuc, ready: Monitor) -> None:
    """这次没查到有哪些辅修方案，不等于没有辅修。"""
    ready.config.monitor.include_minor = True
    ready.check()
    ruc.minor_rows = [course("会计学", "93")]
    ruc.programs, programs = [], ruc.programs
    assert ready.check().status is Status.UNREACHABLE
    ruc.programs = programs
    assert [c.course.name for c in ready.check().changes] == ["会计学"]


def test_optional_information_may_be_missing(ruc: FakeRuc, ready: Monitor) -> None:
    ruc.broken |= {"findUserDetailNew", "professionalRankingQuery", "getStudentJczy013"}
    assert ready.check().status is Status.UNCHANGED
    snapshot = ready.store.load().snapshot
    assert snapshot is not None
    assert (snapshot.rank, snapshot.student.name) == (None, ruc.name)


# ---- 学校那边出状况 ----


def test_moved_api_is_found_again(ruc: FakeRuc, ready: Monitor) -> None:
    ruc.relocated = {jw.GRADES: "/jwxtpt/v2/score/findKccjListV2"}
    ruc.rows[1] = course("微观经济学", "87")
    assert ready.check().status is Status.UPDATED
    downloads = ruc.count("api.json")
    assert ready.check().status is Status.UNCHANGED
    assert ruc.count("api.json") == downloads == 1  # 新地址记住了，不用每次都下载接口表


def test_gateway_errors_are_retried(ruc: FakeRuc, ready: Monitor) -> None:
    ruc.failures = [502, 503]
    assert ready.check().status is Status.UNCHANGED


def test_long_outage_is_reported_once(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    ruc.broken.add("findKccjList")
    for _ in range(12):
        clock.forward(OUTAGE_SECONDS / 6)
        assert ready.check().status is Status.UNREACHABLE
    assert inbox.titles == ["暂时查不了成绩"]
    ruc.broken.clear()
    assert ready.check().ok
    state = ready.store.load()
    assert (state.failures, state.outage_notified, state.last_error) == (0, False, "")


def test_reminders_are_repeated_until_delivered(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    """断网的时候，学校的网站打不开，通知也发不出去。"""
    ruc.can_view = False
    inbox.broken = True
    ready.check()
    ruc.broken.add("findKccjList")
    for _ in range(7):
        clock.forward(OUTAGE_SECONDS / 6)
        ready.check()
    inbox.broken = False
    ready.check()
    ready.check()
    assert inbox.titles == ["暂时查不了成绩"]
    ruc.broken.clear()
    ready.check()
    ready.check()
    assert inbox.titles == ["暂时查不了成绩", "有课程还没有评教"]


def test_steps_aside_while_the_student_is_online(
    ruc: FakeRuc, ready: Monitor, clock: Clock
) -> None:
    ruc.kicked = True
    assert ready.check(force=False).status is Status.BUSY
    calls = len(ruc.calls)
    clock.forward(YIELD_SECONDS - 60)
    assert ready.check(force=False).status is Status.BUSY
    assert len(ruc.calls) == calls  # 让路期间一个请求都不发
    clock.forward(120)
    assert ready.check(force=False).status is Status.UNCHANGED


# ---- 登录失效 ----


def test_login_link_is_pushed_and_monitoring_resumes(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    clock.forward(26 * 3600)
    assert ready.check().ok
    ruc.expire_everything()
    ruc.rows[1] = course("微观经济学", "87")

    ready._on_login_prompt = lambda pending: ruc.confirm(pending.link)
    assert ready.check(prompt=True).status is Status.UPDATED
    assert inbox.titles == ["需要重新登录教务系统", "出分了：微观经济学 87"]
    prompt = inbox[0]
    assert prompt.url in prompt.text
    assert prompt.url in prompt.markdown
    assert prompt.image.startswith(b"\x89PNG")


def test_logging_in_while_the_link_is_being_pushed(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """推送的同时本人已经登录好了：不该再傻等那条没人点的链接。"""
    send = ready.notifier.send

    def busy_send(compose: Compose) -> dict[str, Delivery]:
        sign_in(ruc, ready.login)
        return send(compose)

    monkeypatch.setattr(ready.notifier, "send", busy_send)
    ruc.expire_everything()
    started = time.monotonic()
    assert ready.check(prompt=True).status is Status.UNCHANGED
    assert time.monotonic() - started < 5
    assert ready.store.load().login_prompted_at is None


def test_waiting_notices_a_login_from_another_terminal(ruc: FakeRuc, ready: Monitor) -> None:
    other = LoginService(ready.config, ready.config.store())
    ready._on_login_prompt = lambda _: sign_in(ruc, other)
    ruc.expire_everything()
    started = time.monotonic()
    assert ready.check(prompt=True).status is Status.UNCHANGED
    assert time.monotonic() - started < 5


def test_logging_out_during_a_check_stays_logged_out(ruc: FakeRuc, ready: Monitor) -> None:
    def log_out() -> None:
        with ready.store.update() as state:
            state.session = None

    during_check(ready, log_out)
    assert ready.store.load().session is None


def test_overlapping_checks_announce_once(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    """面板正在查的时候，又在终端里手动查了一次。"""
    ruc.rows[1] = course("微观经济学", "87")
    other = Monitor(ready.config, clock=ready._clock)
    during_check(ready, lambda: other.check())
    assert inbox.titles == ["出分了：微观经济学 87"]
    assert len(ready.store.load().history) == 1


def test_switching_accounts_during_a_check_discards_its_result(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox
) -> None:
    ruc.rows[1] = course("微观经济学", "87")

    def switch() -> None:
        pending = ready.login.start_wechat(switch=True)
        ruc.confirm(pending.link, "2023200002")
        assert pending.poll()

    during_check(ready, switch)
    state = ready.store.load()
    assert (state.owner, state.snapshot) == ("2023200002", None)
    assert inbox == []


def during_check(monitor: Monitor, action: Callable[[], None]) -> None:
    """成绩已经取回、还没存下来的时候，发生了别的事情。"""
    fetch = monitor._fetch

    def slow_fetch(client: RucClient, state: State) -> Snapshot:
        snapshot = fetch(client, state)
        action()
        return snapshot

    monitor._fetch = slow_fetch  # type: ignore[method-assign]
    monitor.check()


def test_login_link_is_not_repeated_during_cooldown(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    ready.config.login.wait_minutes = 0
    clock.forward(26 * 3600)
    ready.check()
    ruc.expire_everything()
    result = ready.check(prompt=True)
    assert result.status is Status.LOGIN_REQUIRED
    assert "维持了 26 小时" in result.message
    ready.check(prompt=True)
    assert len(inbox) == 1
    clock.forward(ready.config.login.cooldown_hours * 3600 + 1)
    ready.check(prompt=True)
    assert len(inbox) == 2


def test_first_login_is_left_to_the_panel(monitor: Monitor, inbox: Inbox) -> None:
    monitor.attended = True
    assert monitor.check(prompt=True).status is Status.LOGIN_REQUIRED
    assert inbox == []


def test_no_login_link_after_logging_out(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    """在面板里主动退出之后，就不要再往手机上推送登录链接了。"""
    ready.attended = True
    with ready.store.update() as state:
        state.session = None
    assert ready.check(prompt=True).status is Status.LOGIN_REQUIRED
    assert inbox == []


def test_lost_confirmation_is_asked_for_again(ruc: FakeRuc, ready: Monitor, inbox: Inbox) -> None:
    """本人点了确认，学校的网站却没接住。恢复后马上再发一个链接，不等冷却时间过去。"""

    def confirm_in_vain(pending: PendingWeChat) -> None:
        ruc.confirm(pending.link)
        ruc.broken.add("assert.json")

    ready.config.login.wait_minutes = 0.01
    ready._on_login_prompt = confirm_in_vain
    ruc.expire_everything()
    assert ready.check(prompt=True).status is Status.LOGIN_REQUIRED
    ruc.broken.clear()
    ready._on_login_prompt = lambda pending: ruc.confirm(pending.link)
    assert ready.check(prompt=True).status is Status.UNCHANGED
    assert inbox.titles == ["需要重新登录教务系统"] * 2


def test_login_link_is_not_pushed_at_night(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    ready.config.monitor.active_hours = "07:00-24:00"
    ready.config.monitor.__post_init__()
    clock.now = 1_790_010_000 - 1_790_010_000 % 86400 + 19 * 3600  # 北京时间 03:00
    ruc.expire_everything()
    assert ready.check(prompt=True).status is Status.LOGIN_REQUIRED
    assert inbox == []


@contextlib.contextmanager
def staying(monitor: Monitor, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Status]]:
    """在后台一直运行，直到 with 结束。"""
    monkeypatch.setattr("ruc_score.monitor.ASK_SECONDS", (0.02, 0.02))
    monkeypatch.setattr("ruc_score.monitor.NAP_SECONDS", 0.02)
    seen: list[Status] = []
    thread = threading.Thread(target=monitor.watch, args=(lambda r: seen.append(r.status),))
    thread.start()
    try:
        yield seen
    finally:
        monitor.stop()
        thread.join(timeout=10)
        assert not thread.is_alive()


def until(condition: Callable[[], object], timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "没有等到"
        time.sleep(0.01)


def test_login_link_can_be_opened_hours_later(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruc.expire_everything()
    ruc.rows[1] = course("微观经济学", "87")
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen == [Status.LOGIN_REQUIRED])
        assert ready.activity == "awaiting_login"
        assert ready.last_result and ready.last_result.status is Status.LOGIN_REQUIRED
        assert "6 小时内都有效" in inbox[0].text
        with pytest.raises(LoginRequired), ready.borrow() as client:  # 等的时候不占着登录态
            client.ensure()

        clock.forward(5 * 3600)
        until(lambda: seen.count(Status.LOGIN_REQUIRED) > 1)
        ruc.confirm(inbox[0].url)
        until(lambda: Status.UPDATED in seen)
    assert ready.invitation is None
    assert inbox.titles == ["需要重新登录教务系统", "出分了：微观经济学 87"]


def test_another_link_is_sent_if_nobody_opens_the_first(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        clock.forward(6 * 3600 + 1)
        until(lambda: len(inbox) == 2)
        assert inbox[0].url != inbox[1].url
        ruc.confirm(inbox[1].url)
        until(lambda: Status.UNCHANGED in seen)


def test_expired_link_is_replaced_but_not_at_once(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """电脑睡眠太久，链接续不回来了。早点换新的，但不能一直发。"""
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        ruc.neglect_links(too_long=True)
        until(lambda: ready.invitation is None)
        for _ in range(2):
            before = len(seen)
            clock.forward(20 * 60)
            until(lambda before=before: len(seen) > before)  # type: ignore[misc]
        assert len(inbox) == 1
        clock.forward(25 * 60)
        until(lambda: len(inbox) == 2)
        ruc.confirm(inbox[1].url)
        until(lambda: Status.UNCHANGED in seen)


def test_new_link_after_a_restart(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """程序重启以后，之前发的链接就没用了。"""
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
    clock.forward(1800)
    with staying(Monitor(ready.config, clock=clock), monkeypatch) as seen:
        until(lambda: seen)
        assert len(inbox) == 1  # 才过半小时
        clock.forward(1801)
        until(lambda: len(inbox) == 2)


@pytest.mark.parametrize(
    ("limited", "hint"),
    [
        (False, "刚才没能登录：刚才登录的不是这里绑定的账号。"),
        (True, "刚才没能登录：该微信对应多个账号或账号受限。请打开面板，用密码登录。"),
    ],
)
def test_explains_why_the_confirmation_did_not_work(
    limited: bool,
    hint: str,
    ruc: FakeRuc,
    ready: Monitor,
    inbox: Inbox,
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """本人还拿着手机，马上说明原因，不等下一次查分。"""
    ready.attended = True
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: len(inbox) == 1)
        if limited:
            ruc.limited = True
        else:
            ruc.confirm(inbox[0].url, "2023200002")
        until(lambda: len(inbox) == 2)
        assert hint in inbox[1].text
        assert "ruc-score" not in inbox[1].text
        until(lambda: len(seen) == 2)
        assert bool(ready.invitation) is not limited  # 换个微信还能再点，受限的就只能用密码
        assert len(inbox) == 2


def test_no_link_where_it_cannot_be_opened(
    ruc: FakeRuc, ready: Monitor, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """只在电脑上弹通知的，手机上点不到链接，就直接请本人打开面板。"""
    popups: list[str] = []
    monkeypatch.setattr(Desktop, "send", lambda _, message: popups.append(message.text))
    ready.reconfigure(replace(ready.config, notify=[{"type": "desktop"}]))
    ready.attended = True
    drawn = ruc.count("generateQRCode")
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        clock.forward(2 * 3600)
        until(lambda: len(seen) >= 2)
    assert popups == ["教务系统的登录已过期，暂时不能查分和选课。\n请打开面板重新登录。"]
    assert ruc.count("generateQRCode") == drawn


def later(monitor_seen: list[Status], clock: Clock, seconds: float) -> None:
    """过了这么久，又查了一次。"""
    before = len(monitor_seen)
    clock.forward(seconds)
    until(lambda: len(monitor_seen) > before)


def test_channel_that_missed_the_link_gets_it_later(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """电脑上弹出来了、手机没收到：下次检查时把同一个链接补发给手机，电脑上不再弹。"""
    popups: list[str] = []
    monkeypatch.setattr(Desktop, "send", lambda _, message: popups.append(message.title))
    ready.reconfigure(replace(ready.config, notify=[*ready.config.notify, {"type": "desktop"}]))
    ruc.expire_everything()
    inbox.broken = True
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        invitation = ready.invitation
        assert (len(popups), len(inbox)) == (1, 0)
        inbox.broken = False
        for _ in range(3):
            later(seen, clock, 700)
        assert (len(popups), len(inbox), ready.undelivered) == (1, 1, "")
        assert ready.invitation is invitation
        ruc.confirm(inbox[0].url)
        until(lambda: Status.UNCHANGED in seen)


def test_says_it_once_while_no_link_can_be_made(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """学校的二维码出不来：按设定的间隔提醒就行。什么时候出得来了，就把链接发过去。"""

    def broken() -> None:
        raise LoginFailed("登录页里没有二维码")

    ruc.expire_everything()
    with monkeypatch.context() as patch, staying(ready, monkeypatch) as seen:
        patch.setattr(ready.login, "start_wechat", broken)
        until(lambda: seen)
        for _ in range(5):
            later(seen, clock, 3700)
        assert [message.url for message in inbox] == [""]
        later(seen, clock, 3700)
        assert len(inbox) == 2
        patch.undo()
        later(seen, clock, 3700)
        assert len(inbox) == 3
        ruc.confirm(inbox[2].url)
        until(lambda: Status.UNCHANGED in seen)


def test_new_link_after_the_login_came_back_by_itself(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """学校一时不认登录，后来自己又好了，发出去的链接就没有人管了。真的过期时要另发一个。"""
    tokens, cookies = dict(ruc.tokens), dict(ruc.tgcs)
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        ruc.tokens.update(tokens)
        ruc.tgcs.update(cookies)
        later(seen, clock, 700)
        assert seen[-1] is Status.UNCHANGED
        ruc.expire_everything()
        later(seen, clock, 3700)
        assert len(inbox) == 2
        ruc.confirm(inbox[1].url)
        until(lambda: seen[-1] is Status.UNCHANGED)


def test_old_refusal_is_not_brought_up_again(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """夜里点错了微信，没有告诉他；他自己登录好了，几天以后再过期，就别提那件事了。"""
    ready.config.monitor.active_hours = "07:00-24:00"
    ready.config.monitor.__post_init__()
    midnight = clock.now - clock.now % 86400 + 16 * 3600  # 北京时间
    clock.now = midnight - 1800
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        later(seen, clock, 3600)
        before = len(seen)
        ruc.confirm(inbox[0].url, "2023200002")
        # 拒绝会立刻唤醒一次保活。等它报告结果再拨钟，否则那一轮也会用上新时间。
        until(lambda: ready.invitation is None and len(seen) > before)
        assert seen[-1] is Status.LOGIN_REQUIRED
        sign_in(ruc, ready.login)
        later(seen, clock, 1500)
        until(lambda: seen[-1] is Status.IDLE)
        ruc.expire_everything()
        clock.now = midnight + 3 * 86400 + 10 * 3600
        until(lambda: len(inbox) == 2)
        assert "刚才没能登录" not in inbox[1].text


def test_link_is_dropped_after_logging_out_elsewhere(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """在终端里退出了登录，手机上那个链接就不能再登录回来。"""
    ready.attended = True
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        LoginService(ready.config, ready.config.store()).logout()
        until(lambda: ready.invitation is None)
        ruc.confirm(inbox[0].url)
        asked = ruc.count("analogLogin")
        later(seen, clock, 700)
        assert ruc.count("analogLogin") == asked
    assert ready.store.load().session is None


def test_background_work_goes_on_after_an_accident(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("ruc_score.monitor.STUMBLE_SECONDS", 0)
    looks: list[int] = []
    stopping = threading.Event()

    def look() -> float:
        looks.append(1)
        if len(looks) == 1:
            raise PermissionError(13, "文件正在使用")
        stopping.set()
        return 0

    patrol(look, threading.Event(), stopping, time.time)
    assert len(looks) == 2
    assert "文件正在使用" in caplog.text


def test_waiting_survives_a_locked_file(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本人确认了，正好存不下来：接着试，不能停掉，也不用再确认一次。"""
    finish, attempts = LoginService.finish, []

    def locked(self: LoginService, *args: object) -> object:
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError(13, "文件正在使用")
        return finish(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(LoginService, "finish", locked)
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: len(inbox) == 1)
        ruc.confirm(inbox[0].url)
        until(lambda: Status.UNCHANGED in seen)
    assert len(inbox) == 1


def test_link_is_left_alone_while_moving(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正在搬到服务器上，这时在电脑上登录会把服务器上的挤掉。"""
    ruc.expire_everything()
    with staying(ready, monkeypatch) as seen:
        until(lambda: seen)
        assert ready.retire(10)
        ruc.confirm(inbox[0].url)
        asked = ruc.count("analogLogin")
        time.sleep(0.2)
        assert ruc.count("analogLogin") == asked
        assert seen == [Status.LOGIN_REQUIRED]


def test_checking_does_not_overwrite_a_newer_login(ruc: FakeRuc, ready: Monitor) -> None:
    """检查进行到一半时，本人在网页上重新登录了。"""
    stale = ready.store.load()
    with ready.store.update() as state:
        assert state.session is not None
        state.session.login_at += 10
        state.session.method = "password"
    ready._attempt(stale)
    session = ready.store.load().session
    assert session is not None
    assert session.method == "password"


# ---- 7 天快到了 ----


def six_days_later(ruc: FakeRuc, monitor: Monitor, clock: Clock, *, remember: bool = True) -> None:
    """用密码登录，然后时间来到到期前一小时。"""
    pending = monitor.login.start_password()
    pending.captcha()
    session = pending.submit(ruc.username, ruc.password, "8333", remember=remember)
    assert session.cas_expires_at
    clock.now = session.cas_expires_at - 3600


def watch(monitor: Monitor, turns: int) -> None:
    """让常驻的循环转几圈。"""
    seen: list[Result] = []

    def on_result(result: Result) -> None:
        seen.append(result)
        if len(seen) == turns:
            monitor.stop()
        else:
            monitor.check_soon()

    monitor._stopping.clear()
    monitor.watch(on_result)
    assert all(result.ok for result in seen)


@pytest.mark.parametrize(
    ("attended", "remember", "hint"),
    [
        (True, True, "打开面板，点「续期」，填一次验证码"),
        (False, False, "运行 ruc-score login --password，用密码登录一次"),
    ],
)
def test_renewal_is_suggested_once_per_login(
    ruc: FakeRuc,
    ready: Monitor,
    inbox: Inbox,
    clock: Clock,
    attended: bool,
    remember: bool,
    hint: str,
) -> None:
    ready.attended = attended
    six_days_later(ruc, ready, clock, remember=remember)
    ruc.expire_tokens()  # 电脑睡眠过，靠自动登录才恢复
    inbox.broken = True
    watch(ready, turns=2)
    inbox.broken = False  # 没送达的要再发
    watch(ready, turns=3)
    assert inbox.titles == ["教务系统的登录快到期了"]
    assert hint in inbox[0].text

    six_days_later(ruc, ready, clock)
    ruc.expire_tokens()
    watch(ready, turns=1)
    assert len(inbox) == 2


def test_no_renewal_needed_while_the_token_keeps_going(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    """程序一直开着，教务 token 一直续得上，就用不着自动登录，不必打扰本人。"""
    six_days_later(ruc, ready, clock)
    watch(ready, turns=2)
    assert inbox == []


def test_renewal_is_not_suggested_at_night(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    six_days_later(ruc, ready, clock)
    ruc.expire_tokens()
    monkeypatch.setattr(type(ready.config.monitor), "is_active", lambda *_: False)
    watch(ready, turns=1)
    assert inbox == []


def test_saved_password_is_not_used_behind_the_students_back(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, clock: Clock
) -> None:
    """登录过期后照样推送链接：验证码要本人填，不拿保存的密码去试。"""
    six_days_later(ruc, ready, clock)
    ruc.expire_everything()
    ready.config.login.wait_minutes = 0
    submitted = len(ruc.logins)
    assert ready.check(prompt=True).status is Status.LOGIN_REQUIRED
    assert len(ruc.logins) == submitted
    assert inbox.titles == ["需要重新登录教务系统"]


# ---- 循环与节奏 ----


def test_watch_loop(ruc: FakeRuc, ready: Monitor) -> None:
    ruc.rows[1] = course("微观经济学", "87")
    seen: list[Result] = []

    def on_result(result: Result) -> None:
        seen.append(result)
        assert ready.next_at > ready._clock()
        if len(seen) == 2:
            ready.stop()
        else:
            ready.check_soon()

    ready.watch(on_result)
    assert [r.status for r in seen] == [Status.UPDATED, Status.UNCHANGED]


def test_watch_catches_up_after_the_laptop_wakes(ready: Monitor, clock: Clock) -> None:
    seen: list[Result] = []

    def on_result(result: Result) -> None:
        seen.append(result)
        clock.forward(8 * 3600)  # 合盖睡了一觉
        if len(seen) == 2:
            ready.stop()

    started = time.monotonic()
    ready.watch(on_result)
    assert len(seen) == 2
    assert time.monotonic() - started < 20


def test_watch_does_not_oversleep_when_the_clock_is_corrected(ready: Monitor, clock: Clock) -> None:
    """装了双系统的电脑，开机时钟可能快 8 小时，联网后才校正。"""
    seen: list[Result] = []

    def on_result(result: Result) -> None:
        seen.append(result)
        if len(seen) == 2:
            ready.stop()
        threading.Timer(0.2, clock.forward, [-8 * 3600]).start()

    real_wait = ready._hurry.wait
    ready._hurry.wait = lambda timeout=None: real_wait(min(timeout or 0, 0.5))  # type: ignore[method-assign]
    ready.watch(on_result)
    assert len(seen) == 2


def test_watch_survives_surprises(
    ruc: FakeRuc,
    ready: Monitor,
    clock: Clock,
    inbox: Inbox,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """没有人会一直盯着后台程序，出了意外也要自己恢复，恢复不了要说一声。"""
    real_check, waits, troubles = ready._check, list[float](), list[str]()

    def flaky(prompt: bool, force: bool) -> Result:
        if len(waits) < 6:
            raise PermissionError(13, "文件正在使用") if len(waits) else StateError("解密失败")
        return real_check(prompt, force)

    def sleep(until: Callable[[], float]) -> None:
        troubles.append(ready.trouble)
        waits.append(until() - clock.now)
        clock.now = until()
        if len(waits) == 7:
            ready.stop()

    monkeypatch.setattr(ready, "_check", flaky)
    monkeypatch.setattr(ready, "_sleep", sleep)
    ruc.rows[1] = course("微观经济学", "87", jd=3.7)
    ready.watch()
    assert waits[:6] == [60, 120, 240, 480, 960, 1800]
    assert troubles[0] == "解密失败"
    assert "PermissionError" in troubles[1] and "文件正在使用" not in troubles[1]
    assert troubles[6] == ""
    assert inbox.titles == ["成绩监控出错了", "出分了：微观经济学 87"]
    assert "检查时发生意外" in caplog.text


def test_full_disk_does_not_cause_repeated_alerts(
    ruc: FakeRuc, ready: Monitor, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    ruc.rows[1] = course("微观经济学", "87", jd=3.7)
    with monkeypatch.context() as patch:
        patch.setattr(storage, "write_private", full)
        for _ in range(3):
            with pytest.raises(OSError, match="No space"):
                ready.check()
    assert inbox.titles == ["出分了：微观经济学 87"]
    assert ready.check().status is Status.UPDATED  # 有空间之后照常记下来
    assert ready.check().status is Status.UNCHANGED
    assert len(inbox) == 1 and len(ready.store.load().history) == 1


def test_new_settings_reach_a_running_loop(ready: Monitor, clock: Clock) -> None:
    changed = replace(ready.config, monitor=replace(ready.config.monitor, interval_minutes=60))
    ready.reconfigure(changed)
    assert ready.next_check(Result(Status.UNCHANGED, ""), clock.now) == clock.now + 3600


def test_unknown_data_format_does_not_leak_or_crash(
    ready: Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:

    def fetch(*_: object) -> None:
        raise ValueError("成绩 92")

    monkeypatch.setattr(ready, "_fetch", fetch)
    result = ready.check()
    assert result.status is Status.UNREACHABLE
    assert "ValueError" in result.message
    assert "92" not in result.message


def due_for_renewal(monitor: Monitor) -> None:
    """上次续期是很久以前的事了，这次用登录态就会续期。"""
    with monitor.store.update() as state:
        assert state.session
        state.session.renewed_at = 0.0


def test_night_only_keeps_the_login_alive(ruc: FakeRuc, ready: Monitor) -> None:
    due_for_renewal(ready)
    before, renewed = ruc.count("findKccjList"), ruc.count("renew")
    assert ready.keep_alive().status is Status.IDLE
    assert ruc.count("renew") == renewed + 1
    assert ruc.count("findKccjList") == before


@pytest.mark.parametrize("silently", [False, True])
def test_new_token_is_kept_at_once(
    silently: bool, ruc: FakeRuc, ready: Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """换了新的，旧的马上就作废。查到一半程序被停掉的话，新的也不能丢。"""
    due_for_renewal(ready)
    before = ready.store.load().session
    kept: list[bool] = []

    def fetch(client: RucClient, _: State) -> None:
        client.ensure()
        session = ready.store.load().session
        assert before and client.jw.token != before.token
        kept.append(session is not None and session.token == client.jw.token)
        raise NetworkError("学校的网站没有回应")

    monkeypatch.setattr(ready, "_fetch", fetch)
    if silently:
        ruc.tokens.clear()
    ready.check()
    assert kept == [True]


def test_delays(ready: Monitor, clock: Clock) -> None:
    unchanged = Result(Status.UNCHANGED, "")
    with ready.store.update() as state:
        assert state.session is not None
        state.session.token_expires_at = None
    assert ready.next_check(unchanged, clock.now) == clock.now + 600

    with ready.store.update() as state:
        assert state.session is not None
        state.session.token_expires_at = clock.now + 300
    assert ready.next_check(unchanged, clock.now) == clock.now + 240  # 赶在 token 过期之前

    with ready.store.update() as state:
        state.failures = 10
    unreachable = Result(Status.UNREACHABLE, "")
    assert ready.next_check(unreachable, clock.now) == clock.now + 3600  # 越失败越慢，但有上限
