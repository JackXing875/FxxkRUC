"""选课中心的接口：读到的要和官网页面上显示的一样，提交的要和官网点「选课」时一样。"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from conftest import sign_in
from fake_center import FakeCenter, Refused, section
from fake_ruc import FakeRuc
from ruc_score.client import CourseCenter
from ruc_score.client.courses import Category, Listing, verdict
from ruc_score.errors import ApiError, EnrollError, NetworkError
from ruc_score.monitor import Monitor


@pytest.fixture
def center(ruc: FakeRuc, monitor: Monitor) -> CourseCenter:
    sign_in(ruc, monitor.login)
    return monitor.login.client(monitor.store.load()).courses


@pytest.fixture
def school(ruc: FakeRuc) -> FakeCenter:
    return ruc.center


def listing(center: CourseCenter, code: str = "12") -> Listing:
    (round,) = center.rounds()
    door = center.enter(round)
    category = next(c for c in center.categories(round) if c.code == code)
    return center.sections(door, category)


# ---- 看 ----


def test_round(center: CourseCenter, school: FakeCenter) -> None:
    school.opens, school.closes = 1_798_000_000, 1_798_100_000
    school.hours = ("8:00:00", "22:00:00")
    (round,) = center.rounds()
    assert (round.id, round.scheme, round.term) == ("R1", "P1", "2026-2027-2")
    assert (round.name, round.stage) == ("本科生选课", "先到先得")
    assert (round.opens, round.closes) == (1_798_000_000, 1_798_100_000)
    assert (round.hours, round.enterable) == ("08:00-22:00", True)


@pytest.mark.parametrize("hours", [("", ""), ("08:00", ""), ("上午", "下午"), ("08:00", "29:00")])
def test_round_open_all_day(
    hours: tuple[str, str], center: CourseCenter, school: FakeCenter
) -> None:
    school.hours = hours
    assert center.rounds()[0].hours == ""


def test_door_tells_how_selection_works(center: CourseCenter, school: FakeCenter) -> None:
    (round,) = center.rounds()
    assert center.enter(round).immediate
    school.rules = {"xkcscode12": "1"}
    assert not center.enter(round).immediate
    school.rules = {"xkcscode10": "3"}
    assert center.enter(round).drop_only
    school.kinds = ["17"]
    with pytest.raises(EnrollError, match="没有常规选课"):
        center.enter(round)


def test_categories(center: CourseCenter, school: FakeCenter) -> None:
    def kind(code: str, name: str, **extra: str) -> dict[str, str]:
        return {"kclbcode": code, "kclb_name": name, "ms": "2", "sfxkcode": "1", **extra}

    rows = [
        kind("12", "专业选修课"),
        kind("20", "公共体育"),
        kind("30", "不能选", ms="0"),
        kind("31", "没开放", sfxkcode="0"),
        kind("154", "只给一部分人看"),
        kind("40", "跨学科专业选修"),
    ]
    school.menu = {
        "xfyqNoXnxq": {
            "xkgl011011List": [
                {"xklbbh": "17", "xkgl011021List": [kind("99", "重修")]},
                {"xklbbh": "16", "xkgl011021List": rows},
            ]
        },
        "kclbMap": {"20": [{"xxklbcode": "201", "xxklb_name": "羽毛球"}]},
        "sx_kkwdList": ["5,哲学院"],
        "fsx_xxklbList": ["7,经济学"],
    }
    (round,) = center.rounds()
    center.enter(round)
    assert center.categories(round) == [
        Category("专业选修课", "12"),
        Category("公共体育：羽毛球", "20", sub="201"),
        Category("跨学科专业选修：双选认证，哲学院", "40", unit="5", mutual="0"),
        Category("跨学科专业选修：非双选认证，经济学", "40", sub="7", mutual="1"),
    ]


def test_sections_show_what_the_page_shows(center: CourseCenter, school: FakeCenter) -> None:
    school.rows["12"] = [
        section("史学概论", rdxbyq_name="荣誉", xkrs=57),
        section(
            "排得很散", kbinfo="1-8@1,2@10102@@@800@930@@~9-16@9@50304050@@教一1203@@", zxf=None
        ),
        section("没排时间", kbinfo=None, skls_name=None, xkrs=61, isyxqtkc="1", ctkc="1"),
    ]
    first, second, third = listing(center).sections
    assert (first.id, first.course) == ("K-史学概论", "C-史学概论")
    assert (first.name, first.title, first.teacher) == (
        "史学概论（荣誉）",
        "史学概论01班",
        "沈怀瑾、陆鸣",
    )
    assert (first.capacity, first.taken, first.free, first.credit) == (60, 57, 3, 2.0)
    assert (first.times, first.place) == (("星期二 3-4 节，1-16 周",), "教二2304")
    assert (first.chosen, first.clashing) == (False, False)
    assert second.times == ("星期一 1-2 节，1-8 周", "星期五 3-50 节，9-16 周")
    assert (second.place, second.credit) == ("教一1203", None)
    assert (third.times, third.teacher, third.free) == ((), "", 0)
    assert (third.chosen, third.clashing) == (True, True)


def test_refreshing_the_head_count(center: CourseCenter, ruc: FakeRuc) -> None:
    """和官网的「刷新已选人数」是同一个请求。"""
    ruc.center.rows["12"] = [section("史学概论")]
    found = listing(center)
    assert "isFresh" not in ruc.bodies["findKcInfoByflByRmdx"]
    chosen = Category("公共体育：羽毛球", "12", sub="201", unit="5", mutual="0")
    center.sections(found.door, chosen, fresh=True)
    body = ruc.bodies["findKcInfoByflByRmdx"]
    assert {**body, "page": None} == {
        "jczy013id": "2026-2027-2",
        "xkfl": [],
        "xklbbh": "16",
        "xkgl017id": "P1",
        "xkgl019id": "R1",
        "bllsZyId": "Z1",
        "kclbCodeMapper": "12",
        "xxklbcode": "201",
        "kkdwid": "5",
        "isSxrz": "0",
        "isFresh": "1",
        "page": None,
    }
    assert (body["page"]["pageIndex"], body["page"]["pageSize"]) == (0, 0)


def test_strange_data_is_explained_and_logged_without_its_content(
    center: CourseCenter, school: FakeCenter, caplog: pytest.LogCaptureFixture
) -> None:
    row = section("史学概论")
    del row["xxrs"]
    school.rows["12"] = [row]
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(NetworkError, match="看不懂学校返回的教学班"),
    ):
        listing(center)
    (record,) = caplog.records
    text = record.getMessage()
    assert "KeyError" in text
    assert "'kcmc_name': 'str'" in text
    assert "史学概论" not in text


# ---- 选 ----


def test_order_is_what_the_official_page_sends(center: CourseCenter, school: FakeCenter) -> None:
    school.rows["12"] = [section("史学概论", xkrs=59, yyBfb=None, kclbMapper="12")]
    found = listing(center)
    center.select(found, found.sections[0])
    (order,) = school.orders
    assert order == {
        "xkcscode7": "0",
        "kkdwbh": "08",
        "xkfl": [],
        "tzdlb_name": None,
        "xkfs_name": "先到先得",
        "kkdw_name": "历史学院",
        "skls_name": {
            "jczy010id": "C-史学概论",
            "jczy013id": "2026-2027-2",
            "queryFlag": "2",
            "kkgl004id": "K-史学概论",
            "name": ["沈怀瑾", "陆鸣"],
        },
        "jczy003id": "U8",
        "kcbh": "NO-史学概论",
        "ktmc_name": "史学概论01班",
        "kcxz_name": "必修",
        "kcmc_name": "史学概论",
        "kcxz": "1",
        "xq_name": "中关村校区",
        "id": "K-史学概论",
        "jczy013id": "2026-2027-2",
        "zxs": "32",
        "zxf": "2",
        "kclb": "12",
        "falb": "1",
        "xkfsid": "3",
        "xkgl017id": "P1",
        "xkgl019id": "R1",
        "isTqxd": "0",
        "xkzy": "",
        "trz": "",
        "yyBfb": None,
        "jczy010id": "C-史学概论",
        "sksj": [
            {
                "zc": "1-16",
                "zcmx": "1,2,3",
                "kssj": 1000,
                "jssj": 1130,
                "xq": "2",
                "jc": "0304",
                "name": "星期二 03-04节 1-16周",
            }
        ],
        "xkcscode1": "1",
        "xkcscode23": "0",
        "sfglymkccode": False,
        "sfglctkccode": False,
        "kclbMapper": "12",
        "xklbbh": "16",
        "bllsZyId": "Z1",
        "isSxrz": "",
        "language": "zh",
        "xxklbcode": "",
    }


def test_selecting_and_looking_it_up(center: CourseCenter, school: FakeCenter) -> None:
    school.rows["12"] = [section("史学概论", xkrs=59), section("目录学")]
    found = listing(center)
    first, second = found.sections
    assert not center.has(found.door.round, first)
    center.select(found, first)
    assert center.has(found.door.round, first)
    assert not center.has(found.door.round, second)
    with pytest.raises(ApiError) as full:
        center.select(found, second)
    assert (full.value.reason, verdict(full.value)) == ("该课程限选人数已满", "full")


def test_a_submission_is_never_repeated(center: CourseCenter, ruc: FakeRuc) -> None:
    """没有等到回复，不等于学校没有收到。"""
    ruc.center.rows["12"] = [section("史学概论", xkrs=50)]
    ruc.center.swallow = ["done"]
    found = listing(center)
    with pytest.raises(NetworkError):
        center.select(found, found.sections[0])
    assert ruc.center.submitted == ["史学概论"]


def test_remark(center: CourseCenter, school: FakeCenter) -> None:
    school.rows["12"] = [section("史学概论")]
    found = listing(center)
    assert center.remark(found, found.sections[0]) == ""
    school.remark = "这门课已经修过"
    assert center.remark(found, found.sections[0]) == "这门课已经修过"


def test_bound_classes_are_left_to_the_official_page(
    center: CourseCenter, school: FakeCenter
) -> None:
    school.rows["12"] = [section("普通物理", llsjbdh="B1")]
    found = listing(center)
    assert center.remark(found, found.sections[0]) == ""
    assert (center.order(found, found.sections[0])["applytime"]) == "1"
    school.companions = [{"id": "K-物理实验"}]
    with pytest.raises(EnrollError, match="一起选"):
        center.remark(found, found.sections[0])


def busy_at(name: str = "目录学", **extra: Any) -> dict[str, Any]:
    slot = {"pksj": "20304", "pkzcmx": "3,4", "idjkssj": 1000, "idjjssj": 1130}
    return {"kkgl004id": f"K-{name}", "kc_name": name, **slot, **extra}


@pytest.mark.parametrize(
    ("other", "clashes"),
    [
        (busy_at(), True),
        (busy_at(idjkssj="1100", idjjssj="1200"), True),
        (busy_at(idjkssj=900, idjjssj=1001), True),
        (busy_at(idjkssj=900, idjjssj=1200), True),
        (busy_at(idjkssj=1030, idjjssj=1100), True),
        (busy_at(idjkssj=1130, idjjssj=1300), False),
        (busy_at(idjkssj=800, idjjssj=1000), False),
        (busy_at(pksj="30304"), False),
        (busy_at(pkzcmx="4,5"), False),
        (busy_at(pkzcmx=None), False),
        (busy_at(idjkssj=None), False),
    ],
)
def test_clash(
    other: dict[str, Any], clashes: bool, center: CourseCenter, school: FakeCenter
) -> None:
    school.rows["12"] = [section("史学概论")]
    school.timetable = [other]
    found = listing(center)
    assert center.clash(found, found.sections[0]) == ("目录学" if clashes else "")


def test_clash_does_not_always_matter(center: CourseCenter, school: FakeCenter) -> None:
    school.rows["12"] = [section("史学概论")]
    school.timetable = [busy_at()]
    school.families = {"大班": ["K-目录学", "K-史学概论"]}
    found = listing(center)
    assert center.clash(found, found.sections[0]) == ""  # 大班课和它的小班课
    school.families = {}
    school.rules = {"xkcscode23": "1"}
    found = listing(center)
    assert center.clash(found, found.sections[0]) == ""  # 这一轮允许冲突


@pytest.mark.parametrize(
    ("no", "reason", "kind"),
    [
        (Refused("eywxt.save.stuLimit.error"), "选课人数已经到达上限", "full"),
        (Refused("eywxt.query.xkCacheCreate.error"), "选课数据初始化中", "busy"),
        (Refused("eywxt.save.kbCt.error", "目录学"), "上课时间和课程「目录学」冲突", "final"),
        (Refused("eywxt.save.kbCt.error"), "上课时间和课程冲突", "final"),
        (Refused("eywxt.save.msLimit.error"), "选课门数已经超过要求控制", "final"),
        (Refused("x", message="该课程已选人数已满"), "该课程已选人数已满", "full"),
        (Refused("x", message="不在选课时间范围内"), "不在选课时间范围内", "busy"),
        (Refused("x", message="本轮选课已经结束"), "本轮选课已经结束", "final"),
        (Refused("x", message="课堂已满"), "课堂已满", "full"),
        (Refused("x", message="系统繁忙，请稍后再试"), "系统繁忙，请稍后再试", "busy"),
        (Refused("x", message="操作过于频繁，请稍后再试"), "操作过于频繁，请稍后再试", "slow"),
        (Refused("x", message="请输入验证码"), "请输入验证码", "final"),
        (Refused("x", message="保存失败"), "保存失败", "unknown"),
    ],
)
def test_why_it_was_refused(
    no: Refused, reason: str, kind: str, center: CourseCenter, school: FakeCenter
) -> None:
    school.rows["12"] = [section("史学概论", xkrs=59)]
    school.refusals = [no]
    found = listing(center)
    with pytest.raises(ApiError) as error:
        center.select(found, found.sections[0])
    assert (error.value.reason, verdict(error.value)) == (reason, kind)
