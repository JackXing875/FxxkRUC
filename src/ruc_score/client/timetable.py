"""课表：每周哪几节上什么课，以及校历，也就是哪一天是第几周。

先问什么、后问什么，哪几行是课，都照着官网的页面写，见
``/Njw2017/student/student-course-list/``。整理后的说明在 docs/api.md。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from ruc_score.client import jw as api
from ruc_score.client.fields import date, number, read, text
from ruc_score.client.jw import JwClient
from ruc_score.errors import ApiError, NetworkError, NotOpen, SessionConflict, SessionExpired

log = logging.getLogger(__name__)

MEETING = "8"
"""这一行不是课，是占着这个时间的会议。"""
WEEKS = 60
"""一个学期不会有这么多周，防着学校哪天写错。"""


@dataclass(frozen=True)
class Semester:
    id: str
    name: str = ""
    current: bool = False


@dataclass(frozen=True)
class Period:
    """课表左边的一格，多半是连着的两节。"""

    first: int
    last: int
    starts: str = ""
    ends: str = ""


@dataclass(frozen=True)
class Lesson:
    """每周固定的一次课。同一门课一周上两次，就有两个。"""

    name: str
    day: int = 0
    """1 是星期一，7 是星期日；0 是没有固定的时间。"""
    first: int = 0
    last: int = 0
    starts: str = ""
    ends: str = ""
    weeks: tuple[int, ...] = ()
    """哪几周上。空的是学校没有写，当作每周都上。"""
    span: str = ""
    """给人看的周次，例如「1-16 周」。"""
    title: str = ""
    teacher: str = ""
    assistant: str = ""
    place: str = ""
    campus: str = ""
    note: str = ""
    meeting: bool = False
    suspended: bool = False
    """停开了。"""


@dataclass(frozen=True)
class Day:
    """校历上的一天。"""

    date: str
    week: int
    note: str = ""
    """例如「放假」。平常的日子是空的。"""


@dataclass(frozen=True)
class Timetable:
    semester: Semester
    periods: tuple[Period, ...] = ()
    lessons: tuple[Lesson, ...] = ()
    days: tuple[Day, ...] = ()
    """没读到校历的话是空的，那就分不出哪天是第几周。"""


class Timetables:
    def __init__(self, jw: JwClient) -> None:
        self._jw = jw

    def semesters(self) -> list[Semester]:
        data = self._jw.call(api.DICTIONARIES, {"JwPublicXnxq": {}})
        return read("学期", data, _semesters)

    def read(self, semester: Semester) -> Timetable:
        """一个学期的课表。学校还没有开放的话，抛 :class:`NotOpen`。"""
        query = {"jczy013id": semester.id}
        modes = self._jw.call(api.PERIODS, {**query, "dwcheck": "1"})
        mode = read("节次", modes, lambda found: _mode(found, semester.id))
        if text(mode.get("sfxscxdycode")) != "1":  # 官网遇到这种情况也不去查
            raise NotOpen("学校还没有开放这个学期的课表")
        periods = read("节次", mode, _periods)
        mode_id = read("时间模式", mode, lambda found: found["id"])
        rows = self._jw.call(api.LESSONS, {**query, "pkgl002id": mode_id})
        lessons = read("课表", rows, lambda found: _lessons(found, periods))
        return Timetable(semester, _covering(periods, lessons), lessons, self._days(semester))

    def _days(self, semester: Semester) -> tuple[Day, ...]:
        """校历拿不到也不要紧，还能看整个学期的课表。"""
        try:
            data = self._jw.call(api.CALENDAR, {"xnxq": semester.id})
            return read("校历", data, _calendar)
        except (SessionConflict, SessionExpired):
            raise
        except (ApiError, NetworkError) as exc:
            log.warning("没有读到校历：%s", exc)
            return ()


def _semesters(data: dict[str, Any]) -> list[Semester]:
    return [
        Semester(text(row["id"]), text(row["name"]), text(row.get("sfdqxqcode")) == "1")
        for row in data["JwPublicXnxq"]
    ]


def _mode(data: list[dict[str, Any]] | None, semester: str) -> dict[str, Any]:
    """一个学期可能有几套作息时间，官网用的是最后一套。没有就是空的。"""
    found = [row for row in data or () if text(row["jczy013id"]) == semester]
    return found[-1] if found else {}


def _periods(mode: dict[str, Any]) -> tuple[Period, ...]:
    found = []
    for row in mode["pkgl00201List"]:
        numbers = [int(part) for part in text(row["zyxjs"]).split(",") if part]
        starts, ends = _clock(row.get("idjkssj")), _clock(row.get("idjjssj"))
        found.append(
            Period(
                numbers[0],
                numbers[-1],
                starts or _clock(row.get("djkssj")),
                ends or _clock(row.get("djjssj")),
            )
        )
    return tuple(sorted(found, key=lambda period: period.first))


def _covering(periods: tuple[Period, ...], lessons: tuple[Lesson, ...]) -> tuple[Period, ...]:
    """每次课都要有地方放：作息时间里没有的，补上一格。"""
    found = list(periods)
    for lesson in lessons:
        if lesson.day and not any(_meet(lesson, period) for period in found):
            found.append(Period(lesson.first, lesson.last, lesson.starts, lesson.ends))
    return tuple(sorted(found, key=lambda period: period.first))


def _meet(lesson: Lesson, period: Period) -> bool:
    return lesson.first <= period.last and period.first <= lesson.last


def _lessons(rows: list[dict[str, Any]] | None, periods: tuple[Period, ...]) -> tuple[Lesson, ...]:
    starts = {period.first: period.starts for period in periods}
    ends = {period.last: period.ends for period in periods}
    found = [_lesson(row, starts, ends) for row in rows or ()]
    found.sort(key=lambda lesson: (lesson.day, lesson.first, lesson.weeks))
    return tuple(dict.fromkeys(found))  # 几个老师一起上的，学校可能给出几行一样的


def _lesson(row: dict[str, Any], starts: dict[int, str], ends: dict[int, str]) -> Lesson:
    """``starts`` 和 ``ends`` 是每一格几点开始、几点结束，课上没有写时间的照着它来。"""
    when = text(row.get("pksj"))  # 10102：星期一第 1、2 节
    when = when if re.fullmatch(r"[1-7](?:\d{2})+", when) else ""
    day, first, last = (int(when[0]), int(when[1:3]), int(when[-2:])) if when else (0, 0, 0)
    if not 0 < first <= last:
        day = first = last = 0
    detailed = _weeks(_named(row.get("pkzcmx")))
    span = _named(row.get("pkzc"))
    weeks = detailed or _weeks(span)
    parity = _parity(row)
    if parity and not detailed:
        weeks = [week for week in weeks if week % 2 == (parity == "单")]
    title = _named(row.get("ktmc_name"))
    name = _named(row.get("kc_name")) or title
    meeting = text(row.get("pkztcode")) == MEETING
    return Lesson(
        name="会议" if meeting else name or "没写课名",
        meeting=meeting,
        day=day,
        first=first,
        last=last,
        starts=_clock(row.get("idjkssj")) or starts.get(first, ""),
        ends=_clock(row.get("idjjssj")) or ends.get(last, ""),
        weeks=tuple(weeks),
        span=_span(span, parity),
        title=title,
        teacher=_teachers(row),
        assistant=_names(row.get("zjls_name")),
        place=_named(row.get("js_name")),
        campus=_named(row.get("xq_name")),
        note=_named(row.get("bz")),
        suspended=text(row.get("sftkcode")) == "1",
    )


def _weeks(written: str) -> list[int]:
    """``1-8,10`` 是 1 到 8 周和第 10 周。"""
    found: set[int] = set()
    for first, last in re.findall(r"(\d+)(?:\s*[-~—至]\s*(\d+))?", written):
        found.update(range(max(int(first), 1), min(int(last or first), WEEKS) + 1))
    return sorted(found)


def _parity(row: dict[str, Any]) -> str:
    """只在单周或者双周上的，返回「单」或「双」。"""
    name = "" if text(row.get("sjbzcode")) == "1" else text(row.get("sjbz_name"))
    found = [word for word in "单双" if word in name]
    return found[0] if len(found) == 1 else ""


def _span(weeks: str, parity: str) -> str:
    return "，".join(
        filter(None, [f"{weeks} 周" if weeks else "", f"{parity}周" if parity else ""])
    )


def _teachers(row: dict[str, Any]) -> str:
    """几个老师分着上的，写明各上哪几周。"""
    names = [name.strip() for name in text(row.get("teachernames")).split(",") if name.strip()]
    weeks = text(row.get("jszc")).split(",")
    if len(names) == len(weeks) and len(set(weeks)) > 1:
        return "、".join(f"{name}（{span} 周）" for name, span in zip(names, weeks, strict=True))
    return "、".join(dict.fromkeys(names))


def _names(value: Any) -> str:
    return "、".join(filter(None, _named(value).split(",")))


def _named(value: Any) -> str:
    """学校有时候把「没有」写成 ``null`` 这几个字母。"""
    found = text(value)
    return "" if found == "null" else found


def _clock(value: Any) -> str:
    """``800`` 是 08:00。"""
    written = text(value)
    if re.fullmatch(r"\d{1,2}:\d\d(?::\d\d)?", written):
        written = "".join(written.split(":")[:2])
    found = number(written)
    if not isinstance(found, int):
        return ""
    hour, minute = divmod(found, 100)
    return f"{hour:02}:{minute:02}" if 0 < hour < 24 and minute < 60 else ""


def _calendar(data: dict[str, Any]) -> tuple[Day, ...]:
    found = []
    for row in data["jxzllist"] or ():
        week = number(row.get("zc"))
        if not isinstance(week, int) or not 1 <= week <= WEEKS:
            continue
        kind, remark = _named(row.get("zlbzlb_name")), _named(row.get("remark"))
        both = kind and remark and kind != "其他" and kind not in remark
        try:
            day = date(row.get("rq"))
        except (ValueError, OverflowError, OSError):
            continue  # 某一天缺日期，不影响其他周
        found.append(Day(day, week, f"{kind}：{remark}" if both else remark or kind))
    return tuple(sorted(found, key=lambda day: day.date))
