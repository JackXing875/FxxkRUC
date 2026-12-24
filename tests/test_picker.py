"""自动选课：有名额就选，选不了的说清楚，拿不准的不乱来。"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from datetime import datetime
from typing import Any

import pytest

from conftest import Clock, Inbox, sign_in
from fake_center import CLASH, FULL, FakeCenter, Refused, section
from fake_ruc import FakeRuc
from ruc_score import awake, storage
from ruc_score.client.courses import CourseCenter
from ruc_score.errors import ApiError, ConfigError, EnrollError, NetworkError
from ruc_score.models import CHINA
from ruc_score.monitor import Monitor, Status
from ruc_score.picker import ANOTHER_CLASS, ASIDE_SECONDS, MIN_INTERVAL, Picker
from ruc_score.picks import Picks, Target

NOON = datetime(2026, 12, 24, 12, tzinfo=CHINA).timestamp()
HOUR = 3600


def at(day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute, tzinfo=CHINA).timestamp()


@pytest.fixture
def school(ruc: FakeRuc) -> FakeCenter:
    center = ruc.center
    center.rows["12"] = [
        section("史学概论"),
        section("目录学", kbinfo="1-16@1,2,3@50304@@教二2305@1000@1130@1@中关村校区"),
    ]
    center.rows["15"] = [
        section("城市与文学", kbinfo="1-16@1,2,3@40708@@教一1101@1400@1530@1@中关村校区")
    ]
    return center


@pytest.fixture
def picker(ruc: FakeRuc, school: FakeCenter, monitor: Monitor, clock: Clock) -> Picker:
    sign_in(ruc, monitor.login)
    clock.now = NOON
    return Picker(monitor)


def want(picker: Picker, name: str) -> list[str]:
    """把一个班加进清单，问什么都同意。返回问了些什么。"""
    (round,) = picker.rounds()
    for category in picker.categories(round.id):
        place = (round.id, category.key)
        if any(found.id == f"K-{name}" for found in picker.sections(*place)):
            questions = picker.add(*place, f"K-{name}")
            if questions:
                assert picker.add(*place, f"K-{name}", [q.key for q in questions]) == []
            return [question.text for question in questions]
    raise AssertionError(name)


def target(picker: Picker, name: str = "史学概论") -> Target:
    return next(t for t in picker.store.load().targets if t.id == f"K-{name}")


def events(picker: Picker) -> list[str]:
    return [f"{event.name}：{event.text}" for event in picker.store.load().events]


# ---- 有名额就选 ----


def test_takes_a_seat_as_soon_as_there_is_one(
    picker: Picker, school: FakeCenter, inbox: Inbox, clock: Clock
) -> None:
    assert want(picker, "史学概论") == []
    for _ in range(3):
        assert 24 <= picker.step() <= 36
        assert (picker.phase, picker.looked_at) == ("watching", clock.now)
        clock.forward(30)
    assert school.orders == []
    assert inbox == []
    school.free("史学概论")
    picker.step()
    assert school.submitted == ["史学概论"]
    assert (target(picker).status, target(picker).note) == ("selected", "")
    assert events(picker) == ["史学概论：选上了"]
    (message,) = inbox
    assert message.title == "选上了：史学概论"
    assert message.text == "史学概论01班，沈怀瑾、陆鸣，星期二 3-4 节，1-16 周。"
    assert message.urgent
    picker.step()
    assert picker.phase == "empty"
    assert len(school.orders) == len(inbox) == 1


def test_head_count_is_kept_up_to_date(picker: Picker, school: FakeCenter) -> None:
    want(picker, "史学概论")
    school.find("K-史学概论").update(xxrs=80, xkrs=85)
    picker.step()
    seen = target(picker).section
    assert (seen.capacity, seen.taken, seen.free) == (80, 85, 0)


def test_picks_up_seats_that_are_free_right_now(picker: Picker, school: FakeCenter) -> None:
    school.free("史学概论", 3)
    assert want(picker, "史学概论") == ["现在就有 3 个名额，加入后马上替你选上。"]
    picker.step()
    assert target(picker).status == "selected"


def test_nothing_happens_at_once_while_paused_or_too_early(
    picker: Picker, school: FakeCenter
) -> None:
    school.free("史学概论")
    school.free("目录学")
    school.opens = at(24, 15)
    assert want(picker, "史学概论") == []
    school.opens = 0
    picker.rounds()
    picker.change(on=False)
    assert want(picker, "目录学") == []
    assert school.orders == []


def test_one_request_for_each_kind_of_course(picker: Picker, ruc: FakeRuc) -> None:
    for name in ("史学概论", "目录学", "城市与文学"):
        want(picker, name)
    picker.step()
    before = len(ruc.calls)
    picker.step()
    assert (
        ruc.calls[before:]
        == ["/resService/jwxtpt/v1/xsd/stuCourseCenterController/findKcInfoByflByRmdx"] * 2
    )


def test_the_first_in_the_list_goes_first(picker: Picker, school: FakeCenter) -> None:
    want(picker, "城市与文学")
    want(picker, "史学概论")
    picker.change(limit=1)
    school.free("史学概论")
    school.free("城市与文学")
    picker.step()
    assert school.submitted == ["城市与文学"]
    assert (target(picker).status, picker.store.load().on) == ("waiting", False)
    picker.step()
    assert picker.phase == "paused"


def test_enough_is_enough(picker: Picker, school: FakeCenter, inbox: Inbox) -> None:
    want(picker, "史学概论")
    want(picker, "目录学")
    picker.change(limit=1)
    school.free("史学概论")
    picker.step()
    assert inbox[0].text.endswith("已经选上 1 门，不再选别的了。")
    with pytest.raises(ConfigError, match="已经选上 1 门了"):
        picker.change(on=True)
    assert not picker.store.load().on
    picker.change(on=True, limit=2)
    school.free("目录学")
    picker.step()
    assert target(picker, "目录学").status == "selected"


def test_other_classes_of_the_same_course_are_let_go(picker: Picker, school: FakeCenter) -> None:
    school.rows["12"].append(section("史学概论", id="K-二班", kth="002", kbinfo=None))
    want(picker, "史学概论")
    want(picker, "二班")
    school.find("K-史学概论")["xkrs"] = school.find("K-二班")["xkrs"] = 59
    picker.step()
    assert len(school.orders) == 1
    assert target(picker).status == "selected"
    assert (target(picker, "二班").status, target(picker, "二班").note) == (
        "stopped",
        "同一门课已经选上了别的班",
    )


# ---- 不能选、不该选的 ----


def clash_with(name: str) -> dict[str, Any]:
    slot = {"pksj": "20304", "pkzcmx": "1", "idjkssj": 1000, "idjjssj": 1130}
    return {"kkgl004id": f"K-{name}", "kc_name": name, **slot}


def test_clash_is_reported_but_never_selected(
    picker: Picker, school: FakeCenter, inbox: Inbox, clock: Clock
) -> None:
    want(picker, "史学概论")
    school.timetable = [clash_with("古代汉语")]
    school.free("史学概论", 2)
    picker.step()
    picker.step()
    assert school.orders == []
    assert target(picker).note == "和《古代汉语》时间冲突，要先到官网退掉它"
    (message,) = inbox  # 一直有名额，也只说一次
    assert message.title == "有名额，但没有替你选：史学概论"
    assert "剩 2 个名额。和《古代汉语》时间冲突，要先到官网退掉它。" in message.text

    for wait, told in ((60, 1), (HOUR, 2)):  # 名额没了又有：刚说过的话先不重复
        school.free("史学概论", 0)
        picker.step()
        assert target(picker).note == ""
        clock.forward(wait)
        school.free("史学概论")
        picker.step()
        assert len(inbox) == told

    school.timetable = []  # 本人到官网退掉了冲突的那门
    picker.step()
    assert target(picker).status == "selected"


def test_clash_is_asked_about_first(picker: Picker, school: FakeCenter) -> None:
    school.timetable = [clash_with("古代汉语")]
    (question,) = want(picker, "史学概论")
    assert question == (
        "它和《古代汉语》时间冲突。除非你先到官网退掉，否则有名额时只提醒你，不会替你选。"
    )
    school.free("史学概论")
    picker.step()
    assert school.orders == []


def test_school_remarks_need_a_yes(picker: Picker, school: FakeCenter, inbox: Inbox) -> None:
    school.remark = "这门课和你修过的课内容相近"
    assert want(picker, "史学概论") == ["学校提示：这门课和你修过的课内容相近"]
    school.remark = "这门课只记合格与否"  # 换了说法，要重新问
    school.free("史学概论")
    picker.step()
    assert school.orders == []
    assert inbox.titles == ["有名额，但没有替你选：史学概论"]
    assert target(picker).note == "学校提示：这门课只记合格与否"
    school.remark = "这门课和你修过的课内容相近"  # 这句已经同意过
    picker.step()
    assert target(picker).status == "selected"


def test_chosen_on_the_official_page(picker: Picker, school: FakeCenter, inbox: Inbox) -> None:
    want(picker, "史学概论")
    school.enroll("K-史学概论")
    picker.step()
    assert target(picker).status == "selected"
    assert school.orders == []
    assert inbox.titles == ["选上了：史学概论"]


def test_never_drops_the_class_already_chosen(
    picker: Picker, school: FakeCenter, inbox: Inbox, ruc: FakeRuc
) -> None:
    school.rows["12"].append(section("史学概论", id="K-二班", kth="002", kbinfo=None))
    school.enroll("K-史学概论")
    (question,) = want(picker, "二班")
    assert question.startswith("这门课你已经选过了。")
    picker.step()
    looked_up = ruc.count("findXkResList")
    picker.step()
    assert ruc.count("findXkResList") == looked_up  # 核对过一次就够了
    school.find("K-二班")["xkrs"] = 59
    picker.step()
    assert target(picker, "二班").note == ANOTHER_CLASS
    assert inbox.titles == ["有名额，但没有替你选：史学概论"]
    assert school.orders == []


def test_pausing_works_at_the_last_moment(
    picker: Picker, school: FakeCenter, monkeypatch: pytest.MonkeyPatch
) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    check = CourseCenter.clash

    def pause_meanwhile(*args: Any) -> str:
        picker.change(on=False)
        return check(*args)

    monkeypatch.setattr(CourseCenter, "clash", pause_meanwhile)
    picker.step()
    assert school.orders == []
    picker.step()
    assert picker.phase == "paused"


# ---- 提交了，却没选上 ----


def test_someone_else_was_faster(picker: Picker, school: FakeCenter, inbox: Inbox) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    school.refusals = [Refused(FULL)]
    picker.step()
    assert target(picker).status == "waiting"
    assert events(picker) == ["史学概论：有名额，没有选上：该课程限选人数已满"]
    assert inbox == []
    picker.step()
    assert target(picker).status == "selected"


def test_rests_when_the_numbers_do_not_add_up(
    picker: Picker, school: FakeCenter, clock: Clock
) -> None:
    """列表上一直有名额，学校却一直说满了：不能每次都去撞。"""
    want(picker, "史学概论")
    school.free("史学概论")
    school.refusals = [Refused(FULL) for _ in range(9)]
    for _ in range(6):
        picker.step()
        clock.forward(30)
    assert len(school.orders) == 3
    assert len(events(picker)) == 1
    clock.forward(300)
    picker.step()
    assert len(school.orders) == 4
    school.free("史学概论", 0)
    picker.step()
    school.free("史学概论")
    picker.step()
    assert len(school.orders) == 5


def test_final_refusal(picker: Picker, school: FakeCenter, inbox: Inbox) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    school.refusals = [Refused(CLASH, "古代汉语")]
    picker.step()
    reason = "上课时间和课程「古代汉语」冲突"
    assert (target(picker).status, target(picker).note) == ("stopped", reason)
    (message,) = inbox
    assert message.title == "不再等名额了：史学概论"
    assert message.text.endswith(f"{reason}。")
    picker.step()
    assert len(school.orders) == 1
    picker.again("K-史学概论")
    assert target(picker).status == "waiting"
    picker.step()
    assert target(picker).status == "selected"


def test_unknown_refusal_is_not_repeated_forever(picker: Picker, school: FakeCenter) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    school.refusals = [Refused("x", message="保存失败") for _ in range(9)]
    for _ in range(5):
        picker.step()
    assert len(school.orders) == 3
    assert (target(picker).status, target(picker).note) == ("stopped", "保存失败")


def test_busy_school_is_asked_again_soon(picker: Picker, school: FakeCenter, clock: Clock) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    school.refusals = [Refused("eywxt.query.xkCacheCreate.error") for _ in range(14)]
    waits = [picker.step() for _ in range(14)]
    assert waits[:12] == [5] * 12
    assert min(waits[12:]) >= 24
    picker.step()
    assert target(picker).status == "selected"


def test_slows_down_when_told_to(picker: Picker, school: FakeCenter, clock: Clock) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    school.refusals = [Refused("x", message="操作过于频繁，请稍后再试") for _ in range(3)]
    assert [picker.step() for _ in range(3)] == [30, 60, 120]
    assert picker.phase == "trouble"
    assert "操作过于频繁" in picker.problem


@pytest.mark.parametrize(("fate", "submissions"), [("done", 1), ("lost", 2)])
def test_no_answer_to_the_submission(
    fate: str, submissions: int, picker: Picker, school: FakeCenter
) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    school.swallow = [fate]
    picker.step()
    assert target(picker).status == ("selected" if fate == "done" else "waiting")
    picker.step()
    assert target(picker).status == "selected"
    assert len(school.orders) == submissions


def test_result_that_cannot_be_confirmed(
    picker: Picker, school: FakeCenter, ruc: FakeRuc, inbox: Inbox
) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    ruc.broken.add("findXkResList")
    picker.step()
    assert target(picker).status == "selected"
    assert target(picker).note == "选课结果里还没有显示，请到官网核对一下"
    assert "请到官网核对一下。" in inbox[0].text


# ---- 时间 ----


def test_waits_for_the_round_to_open(picker: Picker, school: FakeCenter, clock: Clock) -> None:
    school.opens = at(24, 15)
    school.free("史学概论")
    want(picker, "史学概论")
    assert (picker.step(), picker.phase) == (3 * HOUR, "early")
    assert school.orders == []
    clock.now = at(24, 15)
    picker.step()
    assert target(picker).status == "selected"


def test_daily_hours(picker: Picker, school: FakeCenter, clock: Clock) -> None:
    school.hours = ("08:00:00", "11:30:00")
    want(picker, "史学概论")
    assert (picker.step(), picker.phase) == (20 * HOUR, "early")


def test_slows_down_at_night(picker: Picker, clock: Clock) -> None:
    want(picker, "史学概论")
    clock.now = at(25, 2)
    assert (picker.step(), picker.phase) == (600, "night")
    clock.now = at(25, 6, 55)
    assert picker.step() == pytest.approx(300)


def test_round_is_over(picker: Picker, school: FakeCenter, clock: Clock, inbox: Inbox) -> None:
    school.closes = at(25, 17)
    want(picker, "史学概论")
    want(picker, "目录学")
    school.free("目录学")
    picker.step()
    inbox.clear()
    clock.now = at(25, 17)
    school.closes = at(26, 17)  # 学校延长了
    picker.step()
    assert target(picker).status == "waiting"
    clock.now = at(26, 17)
    school.listed = False  # 结束以后可能连列表里都没有了
    picker.step()
    assert (target(picker).status, target(picker).note) == (
        "stopped",
        "这一轮选课结束了，没有等到名额",
    )
    (message,) = inbox
    assert (message.title, message.text) == (
        "这一轮选课结束了",
        "选上了：目录学。\n没等到：史学概论。",
    )


# ---- 登录 ----


def test_waits_for_a_new_login(
    picker: Picker, ruc: FakeRuc, school: FakeCenter, monitor: Monitor
) -> None:
    want(picker, "史学概论")
    ruc.expire_everything()
    assert (picker.step(), picker.phase) == (10, "login")
    asked = len(ruc.calls)
    picker.step()
    assert len(ruc.calls) == asked  # 没有新的登录，就不去打扰学校
    school.free("史学概论")
    sign_in(ruc, monitor.login)
    picker.step()
    assert target(picker).status == "selected"


def test_lost_login_wakes_the_monitor(
    picker: Picker, ruc: FakeRuc, monitor: Monitor, inbox: Inbox
) -> None:
    """登录链接由查分的那边推送，不用等到下一次查分。"""
    checked = threading.Event()
    want(picker, "史学概论")
    watcher = threading.Thread(target=monitor.watch, args=(lambda _: checked.set(),))
    watcher.start()
    try:
        assert checked.wait(10)
        inbox.clear()
        ruc.expire_everything()
        picker.step()
        wait_for(lambda: inbox.titles == ["需要重新登录教务系统"])
    finally:
        monitor.stop()
        watcher.join(timeout=5)


def test_not_logged_in(picker: Picker, monitor: Monitor, ruc: FakeRuc) -> None:
    want(picker, "史学概论")
    monitor.login.logout()
    before = len(ruc.calls)
    picker.step()
    assert (picker.phase, len(ruc.calls)) == ("login", before)


def test_steps_aside_when_used_elsewhere(
    picker: Picker, ruc: FakeRuc, school: FakeCenter, clock: Clock, monitor: Monitor
) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    ruc.kicked = True
    assert (picker.step(), picker.phase) == (ASIDE_SECONDS, "aside")
    assert monitor.check(force=False).status is Status.BUSY  # 查分也一起让
    clock.forward(200)
    assert (picker.step(), picker.phase) == (100, "aside")
    assert school.orders == []
    clock.forward(100)
    picker.step()
    assert target(picker).status == "selected"
    assert monitor.store.load().busy_until == 0


def test_carry_on_at_once(picker: Picker, ruc: FakeRuc, school: FakeCenter) -> None:
    want(picker, "史学概论")
    ruc.kicked = True
    picker.step()
    school.free("史学概论")
    picker.hurry()
    picker.step()
    assert target(picker).status == "selected"


def test_browsing_takes_the_login_back(picker: Picker, ruc: FakeRuc) -> None:
    """本人正在页面上找课，别处的登录就不用管了。"""
    ruc.kicked = True
    assert len(picker.rounds()) == 1


def test_another_account_does_not_inherit_the_list(
    picker: Picker, ruc: FakeRuc, school: FakeCenter, monitor: Monitor
) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    pending = monitor.login.start_wechat(switch=True)
    ruc.confirm(pending.link, "2023200002")
    pending.poll()
    picker.step()
    assert (picker.phase, picker.store.load().targets, school.orders) == ("empty", [], [])


def test_renewed_token_enters_again(
    picker: Picker, school: FakeCenter, monitor: Monitor, ruc: FakeRuc
) -> None:
    want(picker, "史学概论")
    picker.step()
    with monitor.store.update() as state:
        assert state.session is not None
        state.session.renewed_at = 0.0
        before = state.session.token
    school.free("史学概论")
    picker.step()
    state = monitor.store.load()
    assert state.session is not None
    assert state.session.token != before
    assert target(picker).status == "selected"


def test_grades_can_still_be_checked(picker: Picker, monitor: Monitor) -> None:
    """两边轮流用同一份登录，谁续期了，另一边都接得上。"""
    want(picker, "史学概论")
    for _ in range(3):
        with monitor.store.update() as state:
            assert state.session is not None
            state.session.renewed_at = 0.0
        assert monitor.check().ok
        with monitor.store.update() as state:
            assert state.session is not None
            state.session.renewed_at = 0.0
        picker.step()
        assert picker.phase == "watching"


# ---- 出错 ----


def test_school_is_down(
    picker: Picker, ruc: FakeRuc, school: FakeCenter, clock: Clock, inbox: Inbox
) -> None:
    want(picker, "史学概论")
    picker.step()
    waits, told = [], []
    for _ in range(9):
        ruc.failures = [502] * 3
        waits.append(picker.step())
        assert picker.phase == "trouble"
        assert "HTTP 502" in picker.problem
        told.append(len(inbox))
        clock.forward(waits[-1])
    assert waits == [30, 60, 120, 120, 120, 120, 120, 120, 120]
    assert told == [0, 0, 0, 0, 0, 0, 0, 1, 1]  # 过了十分钟才说，而且只说一次
    assert inbox.titles == ["自动选课暂时停了"]
    school.free("史学概论")
    picker.step()
    assert target(picker).status == "selected"


def test_enters_again_when_the_school_forgets(picker: Picker, school: FakeCenter) -> None:
    """进入选课时准备好的数据，过一阵子学校可能就不认了。"""
    want(picker, "史学概论")
    picker.step()
    school.entered.clear()
    school.free("史学概论")
    picker.step()
    assert picker.phase == "trouble"
    picker.step()
    assert target(picker).status == "selected"

    school.entered.clear()
    with pytest.raises(ApiError):
        picker.sections("R1", "15///")
    assert len(picker.sections("R1", "15///")) == 1  # 再点一次就好


def test_empty_list_is_a_glitch(picker: Picker, school: FakeCenter) -> None:
    want(picker, "史学概论")
    school.rows["12"], rows = [], school.rows["12"]
    for _ in range(4):
        picker.step()
    assert (picker.phase, target(picker).status) == ("trouble", "waiting")
    school.rows["12"] = rows
    picker.step()
    assert picker.phase == "watching"


def test_class_is_cancelled(picker: Picker, school: FakeCenter, inbox: Inbox) -> None:
    want(picker, "史学概论")
    row = school.rows["12"].pop(0)
    picker.step()
    school.rows["12"].append(row)
    picker.step()
    school.rows["12"].remove(row)
    for _ in range(2):
        picker.step()
        assert target(picker).status == "waiting"
    picker.step()
    assert target(picker).note == "教务系统里找不到这个班了"
    assert inbox.titles == ["不再等名额了：史学概论"]


def test_round_that_turns_into_a_lottery(
    picker: Picker, school: FakeCenter, monitor: Monitor
) -> None:
    want(picker, "史学概论")
    school.rules = {"xkcscode12": "1"}
    school.free("史学概论")
    picker._doors.clear()
    picker.step()
    assert school.orders == []
    assert "先报志愿" in target(picker).note


def test_survives_surprises(
    picker: Picker, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    want(picker, "史学概论")

    def explode(*_: object, **__: object) -> None:
        raise ZeroDivisionError

    with monkeypatch.context() as patch:
        patch.setattr(CourseCenter, "sections", explode)
        assert (picker.step(), picker.phase) == (60, "trouble")
    assert picker.problem == "发生意外（ZeroDivisionError）"
    picker.step()
    assert picker.phase == "watching"


# ---- 清单 ----


def test_add_and_remove(picker: Picker, school: FakeCenter) -> None:
    want(picker, "史学概论")
    with pytest.raises(EnrollError, match="已经在清单里了"):
        want(picker, "史学概论")
    picker.remove("K-史学概论")
    assert picker.store.load().targets == []
    with pytest.raises(EnrollError, match="找不到这个班"):
        picker.add("R1", "12///", "K-不存在")
    with pytest.raises(EnrollError, match="这一类课已经不在了"):
        picker.add("R1", "99///", "K-史学概论")
    with pytest.raises(EnrollError, match="这一轮选课已经不在了"):
        picker.add("R9", "12///", "K-史学概论")


def test_agreeing_to_one_thing_is_not_agreeing_to_another(
    picker: Picker, school: FakeCenter
) -> None:
    want(picker, "目录学")  # 顺便把轮次和类别都读进来
    school.free("史学概论")
    (free,) = picker.add("R1", "12///", "K-史学概论")
    school.timetable = [clash_with("古代汉语")]
    (clash,) = picker.add("R1", "12///", "K-史学概论", [free.key])
    assert "时间冲突" in clash.text
    assert len(picker.store.load().targets) == 1


@pytest.mark.parametrize(
    ("rules", "why"), [({"xkcscode12": "1"}, "先报志愿"), ({"xkcscode10": "3"}, "只能退课")]
)
def test_rounds_that_cannot_be_automated(
    rules: dict[str, str], why: str, picker: Picker, school: FakeCenter
) -> None:
    school.rules = rules
    (round,) = picker.rounds()
    with pytest.raises(EnrollError, match=why):
        picker.categories(round.id)


def test_settings(picker: Picker) -> None:
    with pytest.raises(ConfigError, match="最快 15 秒"):
        picker.change(interval=MIN_INTERVAL - 1)
    picker.change(interval=60, limit=2, on=False)
    picks = picker.store.load()
    assert (picks.interval, picks.limit, picks.on) == (60, 2, False)


def test_the_list_survives_a_restart(picker: Picker, school: FakeCenter, monitor: Monitor) -> None:
    want(picker, "史学概论")
    school.free("史学概论")
    again = Picker(monitor)
    assert target(again) == target(picker)
    again.step()
    assert target(again).status == "selected"


def test_the_list_is_encrypted_and_kept_apart(picker: Picker, monitor: Monitor) -> None:
    """旧版本不认识选课清单，所以不能写进 state.enc。"""
    before = monitor.store.load().to_dict()
    want(picker, "史学概论")
    assert "史学概论".encode() not in (monitor.config.home / "picks.enc").read_bytes()
    assert monitor.store.load().to_dict().keys() == before.keys()


def test_log_does_not_grow_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    picks = Picks()
    for i in range(300):
        picks.log(i, "史学概论", "有名额")
        picks.log(i, "目录学", "有名额")
    assert len(picks.events) == 100
    picks.log(999, "目录学", "有名额")
    assert (len(picks.events), picks.events[-1].at) == (100, 999)


def test_private_notifications(
    picker: Picker, school: FakeCenter, monitor: Monitor, inbox: Inbox
) -> None:
    monitor.config.privacy.detail = "minimal"
    monitor.reconfigure(monitor.config)
    want(picker, "史学概论")
    school.free("史学概论")
    picker.step()
    (message,) = inbox
    assert (message.title, message.text) == ("自动选课有新消息", "打开面板查看详情。")
    assert "史学概论" not in message.html + message.markdown


# ---- 常驻 ----


def wait_for(happened: Any, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not happened():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_runs_in_the_background(picker: Picker, school: FakeCenter) -> None:
    thread = threading.Thread(target=picker.run)
    thread.start()
    try:
        want(picker, "史学概论")
        wait_for(lambda: picker.phase == "watching")
        school.free("史学概论")
        picker.hurry()
        wait_for(lambda: target(picker).status == "selected")
    finally:
        picker.stop()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_keeps_the_computer_awake_only_when_needed(
    picker: Picker, monkeypatch: pytest.MonkeyPatch, clock: Clock, school: FakeCenter
) -> None:
    held: list[bool] = []
    monkeypatch.setattr("ruc_score.picker.awake.hold", held.append)

    def turn() -> bool:
        """转一圈就停。"""
        held.clear()
        picker._stopping.clear()
        monkeypatch.setattr("ruc_score.picker.nap", lambda *_: picker._stopping.set())
        picker.run()
        assert held[1:] == [False]  # 停下来就放开
        return held[0]

    assert not turn()  # 清单是空的
    want(picker, "史学概论")
    assert turn()
    picker.change(on=False)
    assert not turn()
    picker.change(on=True)
    school.opens = clock.now + 24 * HOUR
    picker.remove("K-史学概论")
    want(picker, "史学概论")
    assert not turn()  # 明天才开始
    clock.now += 13 * HOUR
    assert turn()


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 上有用")
def test_really_blocks_sleep() -> None:
    awake.hold(True)
    try:
        assert ctypes.windll.kernel32.SetThreadExecutionState(0x8000_0000) & 1
    finally:
        awake.hold(False)
    assert not ctypes.windll.kernel32.SetThreadExecutionState(0x8000_0000) & 1


def test_does_not_hang_while_the_login_is_in_use(
    picker: Picker, monitor: Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ruc_score.monitor.BORROW_SECONDS", 0.05)
    with monitor._running:
        with pytest.raises(NetworkError, match="正在查分"):
            picker.rounds()
        monitor.activity = "awaiting_login"
        with pytest.raises(NetworkError, match="等你确认登录"):
            picker.rounds()


def test_does_not_block_the_page(
    picker: Picker, school: FakeCenter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """正在和学校来回的时候，页面照样能读清单。"""
    want(picker, "史学概论")
    school.free("史学概论")
    entered, leave = threading.Event(), threading.Event()
    select = CourseCenter.select

    def slowly(*args: Any) -> None:
        entered.set()
        leave.wait(10)
        select(*args)

    monkeypatch.setattr(CourseCenter, "select", slowly)
    worker = threading.Thread(target=picker.step)
    worker.start()
    assert entered.wait(10)
    began = time.monotonic()
    assert target(picker).status == "waiting"
    assert time.monotonic() - began < storage.LOCK_SECONDS / 5
    leave.set()
    worker.join(timeout=10)
    assert target(picker).status == "selected"
