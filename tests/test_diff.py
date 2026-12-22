from __future__ import annotations

from dataclasses import replace

from ruc_score.diff import GONE_AFTER, compare
from ruc_score.models import Course, Snapshot

MATH = Course("1", "数学", "秋", "张老师", credit=4, score="90", point=4.0, items={"平时": "88"})
CODE = Course("2", "音乐鉴赏", "秋", "李老师", credit=3)


def kinds(old: Snapshot, new: Snapshot) -> list[tuple[str, str]]:
    return [(c.kind, c.course.name) for c in compare(old, new, {})[1]]


def snap(*courses: Course, **extra: object) -> Snapshot:
    return Snapshot(0, courses=courses, **extra)  # type: ignore[arg-type]


def test_nothing_changed() -> None:
    assert compare(snap(MATH, CODE), snap(CODE, MATH), {}) == (snap(CODE, MATH), [], {})


def test_new_course_and_first_release_are_both_new() -> None:
    assert kinds(snap(CODE), snap(CODE, MATH)) == [("new", "数学")]
    assert kinds(snap(CODE), snap(replace(CODE, score="95"))) == [("new", "音乐鉴赏")]


def test_course_listed_without_any_score_is_not_news() -> None:
    assert kinds(snap(MATH), snap(MATH, CODE)) == []


def test_partial_scores_count_as_changes() -> None:
    assert kinds(snap(CODE), snap(replace(CODE, items={"平时": "90"}))) == [("changed", "音乐鉴赏")]


def test_regrade_lists_every_changed_field() -> None:
    better = replace(MATH, score="86", point=3.7, items={"平时": "88", "期末": "85"})
    (change,) = compare(snap(MATH), snap(better), {})[1]
    assert [(f.label, f.old, f.new) for f in change.fields] == [
        ("最终成绩", "90", "86"),
        ("绩点", "4.0", "3.7"),
        ("期末", "", "85"),
    ]


def test_reentered_record_with_a_new_id_is_the_same_course() -> None:
    assert kinds(snap(MATH), snap(replace(MATH, id="99"))) == []


def test_missing_course_is_reported_only_after_several_rounds() -> None:
    known, missing = snap(MATH, CODE), dict[str, int]()
    for _ in range(GONE_AFTER - 1):
        known, changes, missing = compare(known, snap(CODE), missing)
        assert changes == []
    known, changes, missing = compare(known, snap(CODE), missing)
    assert [(c.kind, c.course.name) for c in changes] == [("removed", "数学")]
    assert (known.courses, missing) == ((CODE,), {})


def test_dropped_course_without_a_grade_is_not_a_withdrawal() -> None:
    """退课之后，还没出分的课会从列表里消失。"""
    known, missing = snap(MATH, replace(MATH, id="9", name="退掉的课", score="", items={})), {}
    for _ in range(3):
        known, changes, missing = compare(known, snap(MATH), missing)
        assert changes == []
    assert [c.name for c in known.courses] == [MATH.name]


def test_two_records_of_the_same_course_come_back_together() -> None:
    twins = (replace(MATH, id="a"), replace(MATH, id="b"))
    known, _, missing = compare(snap(*twins), snap(), {})
    assert {c.id for c in known.courses} == {"a", "b"}
    assert compare(known, snap(*twins), missing)[1] == []


def test_flickering_course_is_never_news() -> None:
    known, _, missing = compare(snap(MATH, CODE), snap(CODE), {})
    known, changes, missing = compare(known, snap(MATH, CODE), missing)
    assert (changes, missing) == ([], {})


def test_hidden_until_evaluated_does_not_mean_withdrawn() -> None:
    known, missing = snap(MATH, CODE), dict[str, int]()
    for _ in range(GONE_AFTER * 2):
        known, changes, missing = compare(known, snap(CODE, evaluation_pending=True), missing)
        assert changes == []


def test_switching_minor_programs_on_or_off_is_not_news() -> None:
    minor = replace(MATH, id="9", name="经济学", program="辅修")
    without, both = snap(CODE), snap(CODE, minor, programs=("主修", "辅修"))
    assert kinds(without, both) == []
    known, missing = both, dict[str, int]()
    for _ in range(GONE_AFTER):
        known, changes, missing = compare(known, without, missing)
        assert (changes, missing) == ([], {})
    released = replace(minor, id="10", name="会计学")
    assert kinds(both, snap(CODE, minor, released, programs=("主修", "辅修"))) == [
        ("new", "会计学")
    ]
