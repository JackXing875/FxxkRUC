from __future__ import annotations

from dataclasses import replace

import pytest

from fake_ruc import course, summary
from ruc_score.grading import letter, point
from ruc_score.models import Course, Snapshot, in_order, parse_grades, parse_items, short_name


@pytest.mark.parametrize(
    ("score", "name", "value"),
    [
        ("100", "A", 4.0),
        ("90", "A", 4.0),
        ("89", "A-", 3.7),
        ("85.5", "B+", 3.3),
        ("60", "D", 1.0),
        ("59", "F", 0.0),
        (0, "F", 0.0),
        ("P", "", None),
        ("", "", None),
        (None, "", None),
    ],
)
def test_grading_scale(score: object, name: str, value: float | None) -> None:
    assert letter(score) == name
    assert point(score) == value


def test_course_fields() -> None:
    rows = [course("数据结构", "92", cjxm1="95", cjxm3=90, jd=4.0, cjbzname="正常"), summary()]
    (parsed,), (semester,) = parse_grades(rows, {"1": "平时", "3": "期末"})
    assert parsed == Course(
        id="id-数据结构",
        name="数据结构",
        semester="2025-2026学年秋季学期",
        teacher="张老师",
        category="专业核心课",
        module="部类核心",
        credit=3,
        score="92",
        point=4.0,
        flag="正常",
        items={"平时": "95", "期末": "90"},
    )
    assert (semester.gpa, semester.gpa_credits, semester.points) == (3.7, 6, 22.2)


def test_exempt_and_absent_courses() -> None:
    rows = [course("体育", "", cjgl037id="2", cjxm1="1"), course("英语", "0", cjgl037id="4")]
    exempt, absent = parse_grades(rows)[0]
    assert (exempt.score, exempt.point, exempt.items) == ("免修", None, {})
    assert (absent.score, absent.point) == ("0", 0.0)


@pytest.mark.parametrize("column", ["绩点", "学分绩点"])
def test_point_column_may_or_may_not_be_multiplied_by_credit(column: str) -> None:
    """页面把 jd 叫"学分绩点"，两种含义都得解析成 0–4 的绩点。"""
    times = 3 if column == "学分绩点" else 1
    rows = [course("甲", "92", jd=4.0 * times), course("乙", "87", jd=3.7 * times)]
    assert [c.point for c in parse_grades(rows)[0]] == [4.0, 3.7]


@pytest.mark.parametrize("summary_first", [True, False])
def test_semester_is_inferred_from_summary_rows(summary_first: bool) -> None:
    autumn, spring = summary("秋"), summary("春")
    a, b = course("甲", xnxq=None), course("乙", xnxq=None)
    rows = [autumn, a, spring, b] if summary_first else [a, autumn, b, spring]
    assert [c.semester for c in parse_grades(rows)[0]] == ["秋", "春"]


def test_courses_without_id_still_get_distinct_ids() -> None:
    twins = [course("劳动教育", cjgl016id=None), course("劳动教育", cjgl016id=None)]
    first, second = parse_grades(twins)[0]
    assert first.id != second.id


@pytest.mark.parametrize("rows", [None, [], [None, "x", {}]])
def test_garbage_rows_are_ignored(rows: object) -> None:
    assert parse_grades(rows) == ([], [])


def test_item_names() -> None:
    raw = [{"cjxmbh": 1, "cjxm_name": "平时成绩"}, {"cjxmbh": 4, "cjxm_name": "实验"}, {}, None]
    assert parse_items(raw) == {"1": "平时", "4": "实验"}
    assert parse_items(None) == {}


def test_gpa_prefers_official_totals() -> None:
    rows = [
        course("甲", "92", jd=4.0),
        summary("秋", sumxf=10, sumxfjd=38),
        summary("春", sumxf=30, sumxfjd=90),
    ]
    courses, semesters = parse_grades(rows)
    assert Snapshot(0, courses=tuple(courses), semesters=tuple(semesters)).gpa == pytest.approx(3.2)
    assert Snapshot(0, courses=tuple(courses)).gpa == 4.0
    assert Snapshot(0).gpa is None


def test_gpa_when_this_semester_has_no_totals_yet() -> None:
    """本学期还没出分，汇总是空的。以前学期的官方汇总仍然要用，因为只有它知道哪门是重修前的。"""
    rows = [
        course("甲", "92", jd=4.0, xnxq="秋"),
        course("乙", "60", jd=1.0, xnxq="秋", cjbzname="重修前"),
        summary("秋", sumxf=3, sumxfjd=12),
        course("丙", xnxq="春"),
        summary("春", sumxf=None, sumxfjd=None),
    ]
    courses, semesters = parse_grades(rows)
    waiting = Snapshot(0, courses=tuple(courses), semesters=tuple(semesters))
    assert waiting.gpa == 4.0
    rows[3] = course("丙", "87", jd=3.7, xnxq="春")
    courses, semesters = parse_grades(rows)
    released = Snapshot(0, courses=tuple(courses), semesters=tuple(semesters))
    assert released.gpa == pytest.approx(3.85)
    assert [term.name for term in released.terms()] == ["秋", "春"]


def test_gpa_does_not_count_a_semester_twice() -> None:
    """课程行和汇总行对学期的叫法不同时，只看汇总。"""
    rows = [
        course("甲", "60", jd=1.0, xnxq="2025秋"),
        summary("2025-2026学年秋季学期", sumxf=3, sumxfjd=12),
        course("乙", xnxq="春"),
        summary("春", sumxf=None, sumxfjd=None),
    ]
    courses, semesters = parse_grades(rows)
    assert Snapshot(0, courses=tuple(courses), semesters=tuple(semesters)).gpa == 4.0


def test_gpa_covers_the_main_program_only() -> None:
    main = Course("1", "甲", "秋", credit=3, score="92", point=4.0)
    minor = Course("2", "乙", "秋", credit=3, score="60", point=1.0, program="辅修")
    assert Snapshot(0, courses=(main, minor)).gpa == 4.0
    assert Snapshot(0, courses=(replace(minor, program="研究生课程"),)).gpa == 1.0


def test_snapshot_survives_serialisation() -> None:
    courses, semesters = parse_grades([course("甲", "92", cjxm1="95"), summary()])
    before = Snapshot(1.5, courses=tuple(courses), semesters=tuple(semesters))
    assert Snapshot.from_dict(before.to_dict()) == before


@pytest.mark.parametrize(
    ("name", "short"),
    [
        ("2025-2026学年秋季学期", "25 秋"),
        ("2025-2026学年春季学期", "26 春"),
        ("2025-2026学年夏季学期", "26 夏"),
        ("2025-2026学年国际小学期", "2025-2026学年国际小学期"),
        ("国际小学期", "国际小学期"),
    ],
)
def test_short_name(name: str, short: str) -> None:
    assert short_name(name) == short


def test_semesters_are_put_in_order_of_time() -> None:
    names = ["2025-2026学年秋季学期", "2024-2025学年夏季学期", "2024-2025学年春季学期"]
    assert in_order([*names, names[0]]) == names[::-1]
    unfamiliar = [*names, "国际小学期"]
    assert in_order(unfamiliar) == unfamiliar


@pytest.mark.parametrize(
    ("score", "point", "failed"),
    [
        ("52", 0.0, True),
        ("不合格", None, True),
        ("60", 1.0, False),
        ("P", None, False),
        ("免修", None, False),
        ("", None, False),
    ],
)
def test_failed(score: str, point: float | None, failed: bool) -> None:
    assert Course("1", "甲", score=score, point=point).failed is failed
