"""比较两次抓取的成绩，得出发生了什么。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from ruc_score.grading import format_point
from ruc_score.models import Course, Snapshot

Kind = Literal["new", "changed", "removed"]

GONE_AFTER = 3
"""课程连续缺席这么多次才认定为撤回。教务系统偶尔会漏返回，不能见风就是雨。"""


@dataclass(frozen=True)
class FieldChange:
    label: str
    old: str
    new: str


@dataclass(frozen=True)
class Change:
    kind: Kind
    course: Course
    fields: tuple[FieldChange, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Change:
        return cls(
            kind=data["kind"],
            course=Course(**data["course"]),
            fields=tuple(FieldChange(**f) for f in data["fields"]),
        )


def compare(
    old: Snapshot, new: Snapshot, missing: dict[str, int]
) -> tuple[Snapshot, list[Change], dict[str, int]]:
    """返回 ``(应当保存的快照, 变动, 新的缺席计数)``。

    暂时缺席的课程会保留在快照里，这样它下次重新出现时不会被误报成新成绩。
    开启或关闭辅修监控时，整类课程一起出现或消失，这不是成绩变动。
    """
    changes: list[Change] = []
    before = {course.id: course for course in old.courses if course.program in new.programs}
    after = {course.id: course for course in new.courses}
    pairs = {cid: before[cid] for cid in after if cid in before}
    # 记录编号可能因重新录入而改变，再按"学期 + 课程 + 教师"认一遍
    leftovers = [course for cid, course in before.items() if cid not in after]
    for cid, course in after.items():
        if cid not in pairs:
            twin = next((c for c in leftovers if _identity(c) == _identity(course)), None)
            if twin:
                leftovers.remove(twin)
                pairs[cid] = twin

    for cid, course in after.items():
        previous = pairs.get(cid)
        if previous is None:
            if course.program in old.programs and (course.released or course.items):
                changes.append(Change("new", course))
            continue
        fields = _changed_fields(previous, course)
        if not fields:
            continue
        first_release = course.released and not previous.released
        changes.append(Change("new" if first_release else "changed", course, fields))

    counts: dict[str, int] = {}
    kept: list[Course] = []
    for course in leftovers:
        # 没评教时教务系统会主动隐藏成绩，这种缺席不算数
        count = 0 if new.evaluation_pending else missing.get(course.id, 0) + 1
        if count < GONE_AFTER:
            counts[course.id] = count
            kept.append(course)
        elif course.released or course.items:  # 没出过分的课消失了，多半是退课
            changes.append(Change("removed", course))
    merged = replace(new, courses=new.courses + tuple(kept)) if kept else new
    return merged, changes, counts


def _identity(course: Course) -> tuple[str, str, str, str]:
    return course.program, course.semester, course.name, course.teacher


def _changed_fields(old: Course, new: Course) -> tuple[FieldChange, ...]:
    pairs = [
        ("最终成绩", old.score, new.score),
        ("绩点", format_point(old.point), format_point(new.point)),
        ("学分", _credit(old), _credit(new)),
        ("成绩标志", old.flag, new.flag),
    ]
    for name in dict.fromkeys((*old.items, *new.items)):
        pairs.append((name, old.items.get(name, ""), new.items.get(name, "")))
    return tuple(FieldChange(*pair) for pair in pairs if pair[1] != pair[2])


def _credit(course: Course) -> str:
    return "" if course.credit is None else f"{course.credit:g}"
