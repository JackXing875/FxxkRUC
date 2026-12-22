"""人大的绩点规则与汇总计算。

换算表抄自教务系统成绩页面底部的说明：

    A(90-100) 4.0   A-(86-89) 3.7   B+(83-85) 3.3   B(80-82) 3.0   B-(76-79) 2.7
    C+(73-75) 2.3   C(70-72) 2.0    C-(66-69) 1.7   D+(63-65) 1.3  D(60-62) 1.0   F 0
    每门课学分绩点 = 学分 × 绩点；平均学分绩点 = 学分绩点之和 ÷ 学分之和
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ruc_score.models import Course

SCALE: tuple[tuple[float, str, float], ...] = (
    (90, "A", 4.0),
    (86, "A-", 3.7),
    (83, "B+", 3.3),
    (80, "B", 3.0),
    (76, "B-", 2.7),
    (73, "C+", 2.3),
    (70, "C", 2.0),
    (66, "C-", 1.7),
    (63, "D+", 1.3),
    (60, "D", 1.0),
    (0, "F", 0.0),
)


def to_number(value: object) -> float | None:
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def letter(score: object) -> str:
    """分数对应的等级；``P``、``免修`` 这类非数字成绩返回空字符串。"""
    number = to_number(score)
    if number is None:
        return ""
    return next((name for floor, name, _ in SCALE if number >= floor), "F")


def point(score: object) -> float | None:
    number = to_number(score)
    if number is None:
        return None
    return next((value for floor, _, value in SCALE if number >= floor), 0.0)


def format_point(value: float | None) -> str:
    """单门课的绩点：通常一位小数，写成 ``4.0`` 而不是 ``4``。"""
    if value is None:
        return ""
    return f"{value:.1f}" if abs(value * 10 - round(value * 10)) < 1e-6 else f"{value:.2f}"


@dataclass(frozen=True)
class Totals:
    credits: float = 0.0
    """全部已出分课程的学分。"""
    gpa_credits: float = 0.0
    """参与绩点计算的学分。"""
    points: float = 0.0
    """学分绩点之和。"""
    average: float | None = None
    """百分制成绩的学分加权平均。"""

    @property
    def gpa(self) -> float | None:
        return self.points / self.gpa_credits if self.gpa_credits else None


def summarize(courses: Iterable[Course]) -> Totals:
    credits = gpa_credits = points = weighted = weight = 0.0
    for course in courses:
        if not course.score or not course.credit:
            continue
        credits += course.credit
        number = to_number(course.score)
        if number is None:  # 通过制、免修不计入绩点
            continue
        if course.point is not None:
            gpa_credits += course.credit
            points += course.credit * course.point
        weighted += number * course.credit
        weight += course.credit
    return Totals(credits, gpa_credits, points, weighted / weight if weight else None)
