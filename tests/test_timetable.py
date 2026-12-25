"""本人课表接口、周次解析和离线缓存。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from conftest import Clock, sign_in
from fake_ruc import FakeRuc
from ruc_score.client.fields import date
from ruc_score.errors import NetworkError, NotOpen
from ruc_score.monitor import Monitor
from ruc_score.remote import carry
from ruc_score.schedule import MAKING_WAY, Schedule, Shelf
from ruc_score.web.app import create_app
from ruc_score.web.demo import demo_monitor
from ruc_score.web.panel import Panel

HEADERS = {"X-RUC-Score": "1"}


@pytest.fixture
def schedule(monitor: Monitor, ruc: FakeRuc) -> Schedule:
    sign_in(ruc, monitor.login)
    return Schedule(monitor)


def test_read_school_and_reopen(ruc: FakeRuc, schedule: Schedule, clock: Clock) -> None:
    ruc.modes.insert(0, {**ruc.modes[0], "id": "unused", "sfxscxdycode": "0"})
    ruc.lessons = [
        {
            "kc_name": "科学史",
            "ktmc_name": "二班",
            "pksj": "10102",
            "pkzc": "1-8,10-16",
            "pkzcmx": "null",
            "sjbzcode": 2,
            "sjbz_name": "单周",
            "teachernames": "甲,乙",
            "jszc": "1-8,10-16",
            "zjls_name": "丙,丁",
            "js_name": "教二2304",
            "xq_name": "中关村校区",
            "bz": "自带讲义",
        }
    ] * 2
    ruc.calendar = [
        {"rq": "2026/9/8", "zc": "1", "zlbzlb_name": "节日", "remark": "放假"},
        {"rq": "2026-09-06T16:00:00.000Z", "zc": 1, "remark": "null"},
        {"rq": "20260909", "zc": "暑假"},
        {"rq": "待定", "zc": 2},
    ]
    assert not schedule.view()["read_at"] and not ruc.count("searchOneXskbList")
    result = schedule.refresh()
    assert ruc.bodies["findPublicDic"] == {"JwPublicXnxq": {}}
    assert ruc.bodies["searchPkgl002List"] == {"jczy013id": "T1", "dwcheck": "1"}
    assert ruc.bodies["searchOneXskbList"] == {"jczy013id": "T1", "pkgl002id": "M1"}
    assert ruc.bodies["findWeekCalendarList"] == {"xnxq": "T1"}
    assert result["semester"] == "T1" and result["read_at"] == clock.now
    (lesson,) = result["lessons"]
    assert lesson["weeks"] == (1, 3, 5, 7, 11, 13, 15)
    assert (lesson["day"], lesson["starts"], lesson["ends"]) == (1, "08:00", "09:30")
    assert lesson["teacher"] == "甲（1-8 周）、乙（10-16 周）"
    assert lesson["assistant"] == "丙、丁" and lesson["place"] == "教二2304"
    assert result["days"] == (
        {"date": "2026-09-07", "week": 1, "note": ""},
        {"date": "2026-09-08", "week": 1, "note": "节日：放假"},
    )
    assert "科学史".encode() not in schedule.store.path.read_bytes()
    schedule.monitor.login.logout()
    assert Schedule(schedule.monitor).view() == result
    assert ruc.count("searchOneXskbList") == 1


def test_other_periods_and_unplaced_lessons(ruc: FakeRuc, schedule: Schedule) -> None:
    ruc.lessons = [
        {
            "kc_name": "化学",
            "pksj": "6030405",
            "pkzc": "1-5",
            "pkzcmx": "2,4",
            "idjkssj": "10:05",
            "idjjssj": 1200,
            "js_name": "null",
            "sftkcode": "1",
        },
        {"pkztcode": 8, "pksj": 70102},
        {"ktmc_name": "实践", "pksj": "未排"},
    ]
    result = schedule.refresh()
    project, lesson, meeting = result["lessons"]
    assert project["day"] == 0 and project["name"] == "实践"
    assert lesson["weeks"] == (2, 4) and lesson["suspended"] and not lesson["place"]
    assert (lesson["first"], lesson["last"], lesson["day"]) == (3, 5, 6)
    assert result["periods"][1] == {"first": 3, "last": 5, "starts": "10:05", "ends": "12:00"}
    assert meeting["day"] == 7 and meeting["meeting"]


def test_school_closed_and_no_default(ruc: FakeRuc, schedule: Schedule) -> None:
    ruc.semesters[0]["sfdqxqcode"] = "0"
    with pytest.raises(NotOpen, match="自己选"):
        schedule.refresh()
    assert schedule.view()["semesters"][0]["id"] == "T1"
    ruc.modes[0]["sfxscxdycode"] = "0"
    with pytest.raises(NotOpen, match="没有开放"):
        schedule.refresh("T1")
    assert ruc.count("searchOneXskbList") == 0
    ruc.modes[0]["sfxscxdycode"] = "1"
    first = schedule.refresh("T1")
    assert first["read_at"] and first["lessons"] == ()
    assert not schedule.view("T2")["read_at"]


def test_calendar_failure_does_not_hide_classes(ruc: FakeRuc, schedule: Schedule) -> None:
    ruc.lessons = [{"kc_name": "历史", "pksj": "10102"}]
    ruc.broken.add("findWeekCalendarList")
    result = schedule.refresh()
    assert result["lessons"][0]["name"] == "历史" and result["days"] == ()
    ruc.broken.clear()
    ruc.calendar = [{"rq": "未知", "zc": 1}]
    assert not schedule.refresh()["days"]


def test_cannot_replace_a_good_copy_on_error(ruc: FakeRuc, schedule: Schedule, caplog) -> None:
    first = schedule.refresh()
    del ruc.modes[0]["id"]
    ruc.modes[0]["private"] = "敏感内容"
    with pytest.raises(NetworkError, match="时间模式"):
        schedule.refresh()
    assert "敏感内容" not in caplog.text
    assert schedule.view() == first


def test_other_session_and_owner(ruc: FakeRuc, schedule: Schedule, clock: Clock) -> None:
    with schedule.monitor.store.update() as state:
        state.busy_until = clock.now + 600
    with pytest.raises(NetworkError, match=MAKING_WAY):
        schedule.refresh()
    assert not ruc.count("searchPkgl002List")
    first = schedule.refresh(insist=True)
    assert first["read_at"]
    with schedule.monitor.store.update() as state:
        state.owner = "other"
        state.session = None
    assert not schedule.view()["read_at"] and not schedule.view()["semesters"]
    packed = carry.pack(schedule.monitor.config, login=False)
    assert packed["timetable"] == Shelf().to_dict()


def test_migration_and_older_server(schedule: Schedule, tmp_path) -> None:
    first = schedule.refresh()
    packed = carry.pack(schedule.monitor.config, login=False)
    moved = replace(
        schedule.monitor.config, home=tmp_path / "other", key="other-test-key-0123456789"
    )
    moved = carry.unpack(moved, packed)
    remote = Schedule(Monitor(moved))
    assert remote.view() == first
    del packed["timetable"]
    carry.unpack(moved, packed)
    assert remote.view() == first


def test_recent_semesters_and_bad_cache(schedule: Schedule, ruc: FakeRuc) -> None:
    ruc.semesters = [
        {"id": str(n), "name": f"第{n}学期", "sfdqxqcode": int(n == 15)} for n in range(10, 20)
    ]
    ruc.modes[0]["jczy013id"] = "15"
    result = schedule.refresh()
    assert [row["id"] for row in result["semesters"]] == list(map(str, range(18, 11, -1)))
    schedule.store.path.write_bytes(b"broken")
    assert not schedule.view()["read_at"]
    assert schedule.refresh()["semester"] == "15"


def test_demo_routes() -> None:
    with demo_monitor() as monitor:
        client = create_app(Panel(monitor, demo=True)).test_client()
        path = "/api/timetable"
        assert client.post(path).status_code == 403
        assert not client.get(path).json["lessons"]
        first = client.post(path, json={}, headers=HEADERS).json
        assert first["lessons"] and first["days"] and len(first["semesters"]) == 2
        assert client.get(path).json == first
        semester = next(one["id"] for one in first["semesters"] if not one["current"])
        second = client.post(path, json={"semester": semester}, headers=HEADERS).json
        assert second["semester"] == semester and not second["lessons"]
        assert client.get(path, query_string={"semester": semester}).json == second
        assert client.get(path).json == first


@pytest.mark.parametrize(
    "value",
    ["20260907", "2026/9/7", "2026-09-07 00:00", "2026-09-06T16:00:00Z", 1788710400, 1788710400000],
)
def test_calendar_date(value: object) -> None:
    assert date(value) == "2026-09-07"
