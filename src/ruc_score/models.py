"""成绩数据模型，以及从教务系统原始字段到模型的转换。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import timedelta, timezone
from typing import Any

from ruc_score.grading import point as point_of
from ruc_score.grading import summarize, to_number

CHINA = timezone(timedelta(hours=8))
DEFAULT_ITEMS = {"1": "平时", "2": "期中", "3": "期末"}
MAIN_PROGRAM = "主修"
_SEMESTER = re.compile(r"\d\d(\d\d)-\d\d(\d\d)学年([秋春夏])")


@dataclass(frozen=True)
class Course:
    id: str
    name: str
    semester: str = ""
    teacher: str = ""
    category: str = ""
    module: str = ""
    credit: float | None = None
    score: str = ""
    """最终成绩，保留原样：可能是 ``92``、``P`` 或 ``免修``；空字符串表示还没公布。"""
    point: float | None = None
    """绩点（0–4），不是学分绩点。"""
    flag: str = ""
    """成绩标志，如"重修""缓考"。"""
    items: dict[str, str] = field(default_factory=dict)
    """分项成绩，如 ``{"平时": "95", "期末": "90"}``。"""
    program: str = MAIN_PROGRAM

    @property
    def identity(self) -> tuple[str, str, str, str]:
        """成绩重新录入以后编号可能会变，靠它认出是同一门课。"""
        return self.program, self.semester, self.name, self.teacher

    @property
    def released(self) -> bool:
        return bool(self.score)

    @property
    def failed(self) -> bool:
        """没及格。成绩不一定是数字，也可能就写着「不合格」。"""
        return self.point == 0 or self.score in {"F", "不及格", "不合格", "不通过", "未通过"}


@dataclass(frozen=True)
class Semester:
    name: str
    credits: float | None = None
    gpa_credits: float | None = None
    points: float | None = None
    gpa: float | None = None


@dataclass(frozen=True)
class Term:
    """一个学期里算进总绩点的课程，以及它们参与绩点计算的部分。"""

    name: str
    courses: tuple[Course, ...]
    gpa_credits: float
    points: float


@dataclass(frozen=True)
class Rank:
    major: str = ""
    """专业排名，原样保留（教务系统给出的可能是 ``12`` 或 ``12/80``）。"""
    group: str = ""
    """班级排名。"""
    gpa: float | None = None


@dataclass(frozen=True)
class Student:
    id: str = ""
    name: str = ""
    school: str = ""
    major: str = ""
    grade: str = ""


@dataclass(frozen=True)
class Snapshot:
    """某一时刻的全部成绩。"""

    fetched_at: float
    student: Student = field(default_factory=Student)
    courses: tuple[Course, ...] = ()
    semesters: tuple[Semester, ...] = ()
    rank: Rank | None = None
    programs: tuple[str, ...] = (MAIN_PROGRAM,)
    """这次查询覆盖了哪些培养方案。"""
    evaluation_pending: bool = False
    """有课程没完成评教，教务系统会因此隐藏部分成绩。"""

    @property
    def counted(self) -> tuple[Course, ...]:
        """算进总绩点的课：只有主修；一门主修都没有时（比如读研究生），就全都算。"""
        main = tuple(course for course in self.courses if course.program == MAIN_PROGRAM)
        return main or self.courses

    @property
    def gpa(self) -> float | None:
        """总平均学分绩点。"""
        terms = self.terms()
        credits = sum(term.gpa_credits for term in terms)
        return sum(term.points for term in terms) / credits if credits else None

    def terms(self) -> list[Term]:
        """按学期分组，顺序和教务系统一致。

        学分绩点优先用教务系统的学期汇总，它对重修、通过制课程的处理才是准的。
        还没出分的学期，汇总可能是空的，那一个学期就按课程自己算。
        """
        groups: dict[str, list[Course]] = {}
        for course in self.counted:
            groups.setdefault(course.semester, []).append(course)
        official = {semester.name: semester for semester in self.semesters}
        names = dict.fromkeys([*official, *groups])
        if groups.keys() - official.keys() and official.keys() - groups.keys():
            names = dict.fromkeys(official)  # 两边对学期的叫法不同，合在一起会重复计算
        terms = []
        for name in names:
            courses = tuple(groups.get(name, ()))
            totals, given = summarize(courses), official.get(name)
            credits, points = totals.gpa_credits, totals.points
            if given and given.gpa_credits is not None and given.points is not None:
                credits, points = given.gpa_credits, given.points
            terms.append(Term(name, courses, credits, points))
        return terms

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        rank = data.get("rank")
        return cls(
            fetched_at=data["fetched_at"],
            student=Student(**data["student"]),
            courses=tuple(Course(**c) for c in data["courses"]),
            semesters=tuple(Semester(**s) for s in data["semesters"]),
            rank=Rank(**rank) if rank else None,
            programs=tuple(data["programs"]),
            evaluation_pending=data["evaluation_pending"],
        )


def parse_items(raw: Any) -> dict[str, str]:
    """分项成绩的名称表：``[{"cjxmbh": 1, "cjxm_name": "平时成绩"}]`` → ``{"1": "平时"}``。"""
    return {
        str(item["cjxmbh"]): str(item["cjxm_name"]).removesuffix("成绩")
        for item in raw or []
        if isinstance(item, dict) and item.get("cjxmbh") and item.get("cjxm_name")
    }


def parse_grades(
    rows: Any, items: dict[str, str] | None = None, program: str = MAIN_PROGRAM
) -> tuple[list[Course], list[Semester]]:
    """解析成绩列表。

    列表里混着两种行：有 ``kcname`` 的是课程，没有的是学期汇总。
    """
    rows = [row for row in rows or [] if isinstance(row, dict)]
    items = items or DEFAULT_ITEMS
    names = _semester_names(rows)
    weighted = _points_are_weighted(rows)
    courses: list[Course] = []
    semesters: list[Semester] = []
    used: Counter[str] = Counter()
    for row, semester in zip(rows, names, strict=True):
        if row.get("kcname"):
            course = _parse_course(row, semester, items, program, weighted)
            used[course.id] += 1
            if used[course.id] > 1:  # 同一学期的同名课程又没有编号，加序号区分
                course = replace(course, id=f"{course.id}#{used[course.id]}")
            courses.append(course)
        elif row.get("xnxq"):
            semesters.append(
                Semester(
                    name=_text(row, "xnxq"),
                    credits=to_number(row.get("zxf")),
                    gpa_credits=to_number(row.get("sumxf")),
                    points=to_number(row.get("sumxfjd")),
                    gpa=to_number(row.get("pjxfjd")),
                )
            )
    return courses, semesters


def _parse_course(
    row: dict[str, Any], semester: str, items: dict[str, str], program: str, weighted: bool
) -> Course:
    name = _text(row, "kcname")
    exempt = _text(row, "cjgl037id") == "2"
    score = "免修" if exempt else _text(row, "zcjname1")
    credit = to_number(row.get("xf"))
    value = to_number(row.get("jd"))
    if value is None and _text(row, "cjgl037id") in {"4", "5", "6"}:  # 缺考、违纪等，页面显示 0
        value = 0.0
    elif value is None and score:
        value = point_of(score)
    elif value is not None and weighted and credit:
        value = value / credit
    details = {
        label: text for key, label in items.items() if (text := _text(row, f"cjxm{key}")) != ""
    }
    return Course(
        id=_text(row, "cjgl016id") or "|".join((program, semester, name, _text(row, "jsname"))),
        name=name,
        semester=semester,
        teacher=_text(row, "jsname"),
        category=_text(row, "kclbname"),
        module=_text(row, "kcmk"),
        credit=credit,
        score=score,
        point=round(value, 2) if value is not None else None,
        flag=_text(row, "cjbzname"),
        items={} if exempt else details,
        program=program,
    )


def _text(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    return "" if value is None else str(value).strip()


def _semester_names(rows: list[dict[str, Any]]) -> list[str]:
    """每一行属于哪个学期。

    课程行自带 ``xnxq`` 时直接使用。否则按汇总行的位置推断：
    汇总行可能在本学期课程的后面（列表以汇总行结尾），也可能在前面。
    """
    names = [_text(row, "xnxq") for row in rows]
    is_course = [bool(row.get("kcname")) for row in rows]
    if all(name for name, course in zip(names, is_course, strict=True) if course):
        return names
    summary_last = bool(rows) and not is_course[-1]
    order = range(len(rows) - 1, -1, -1) if summary_last else range(len(rows))
    current = ""
    for i in order:
        if is_course[i]:
            names[i] = names[i] or current
        else:
            current = names[i]
    return names


def _points_are_weighted(rows: list[dict[str, Any]]) -> bool:
    """判断 ``jd`` 列给的是绩点还是学分绩点（绩点 × 学分）。

    页面上这一列叫"学分绩点"，但字段含义没有文档。拿百分制成绩按换算表核对，由数据说话。
    """
    votes = 0
    for row in rows:
        value, credit = to_number(row.get("jd")), to_number(row.get("xf"))
        expected = point_of(row.get("zcjname1"))
        if not value or not credit or credit == 1 or not expected:
            continue
        if abs(value - expected * credit) < 0.02:
            votes += 1
        elif abs(value - expected) < 0.02:
            votes -= 1
        elif value > 4:
            votes += 1
    return votes > 0


def short_name(semester: str) -> str:
    """``2025-2026学年秋季学期`` → ``25 秋``；春季和夏季学期属于后一个年份。认不出的照原样。"""
    match = _SEMESTER.match(semester)
    if not match:
        return semester
    first, second, season = match.groups()
    return f"{first if season == '秋' else second} {season}"


def in_order(semesters: Iterable[str]) -> list[str]:
    """把学期去重，按时间先后排。只要有一个认不出来，就保持原来的顺序。"""
    names = list(dict.fromkeys(semesters))
    found = [match for name in names if (match := _SEMESTER.match(name))]
    if len(found) < len(names):
        return names
    return [m.string for m in sorted(found, key=lambda m: (m[1], "秋春夏".index(m[3])))]
