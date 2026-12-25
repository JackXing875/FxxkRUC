"""课表：向学校要来以后存一份底，没有登录、连不上学校的时候也看得到。"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from typing import Any

from ruc_score.client import RucClient
from ruc_score.client.timetable import Day, Lesson, Period, Semester, Timetable
from ruc_score.config import Config
from ruc_score.errors import NetworkError, NotOpen, SessionConflict, StateError
from ruc_score.monitor import Monitor
from ruc_score.storage import SealedStore

BEFORE, AFTER = 3, 3
"""除了这个学期，前后各能看几个。学校那边从入学前到以后好几年的都有。"""
MAKING_WAY = "账号正在别处登录，先不更新课表，免得把你挤下线"

log = logging.getLogger(__name__)


@dataclass
class Shelf:
    """存着的几个学期的课表。"""

    owner: str = ""
    """是谁的课表。换了账号就不能再给人看。"""
    semesters: list[Semester] = field(default_factory=list)
    tables: list[Timetable] = field(default_factory=list)
    read_at: dict[str, float] = field(default_factory=dict)
    """{学期: 什么时候向学校要来的}"""

    def keep(self, table: Timetable, now: float) -> None:
        others = [one for one in self.tables if one.semester.id != table.semester.id]
        self.tables = [*others, table]
        self.read_at[table.semester.id] = now

    def find(self, semester: str) -> Timetable | None:
        return next((table for table in self.tables if table.semester.id == semester), None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Shelf:
        semesters = [Semester(**semester) for semester in data["semesters"]]
        tables = [_table(table) for table in data["tables"]]
        return cls(**{**data, "semesters": semesters, "tables": tables})


def shelf_store(config: Config) -> SealedStore[Shelf]:
    return SealedStore(config.home / "timetable.enc", config.resolve_key(), Shelf)


def on_shelf(store: SealedStore[Shelf]) -> Shelf:
    """存着的课表。读不出来就当作没有，反正可以再向学校要。"""
    try:
        return store.load()
    except StateError as exc:
        log.warning("存着的课表读不出来，要重新向学校要：%s", exc)
        return Shelf()


class Schedule:
    def __init__(self, monitor: Monitor) -> None:
        self.monitor = monitor
        self.store = shelf_store(monitor.config)

    def view(self, semester: str = "") -> dict[str, Any]:
        """页面上要显示的，是存着的那一份，不去问学校。没有写哪个学期，就是现在的。"""
        shelf = self._shelf(self.monitor.store.load().owner)
        chosen = semester or next((one.id for one in shelf.semesters if one.current), "")
        table = shelf.find(chosen) or Timetable(Semester(chosen))
        return {
            **asdict(table),
            "semester": chosen,
            "semesters": [asdict(one) for one in _nearby(shelf.semesters)],
            "read_at": shelf.read_at.get(chosen, 0.0),
        }

    def refresh(self, semester: str = "", *, insist: bool = False) -> dict[str, Any]:
        """向学校要最新的。

        ``insist`` 是本人点了刷新，账号在别处登录着的话，也以这里为准；否则就让一让。
        """
        if not insist and self.monitor.store.load().busy_until > self.monitor.now():
            raise NetworkError(MAKING_WAY)
        try:
            return self.view(self._read(semester))
        except SessionConflict:
            if not insist:
                raise NetworkError(MAKING_WAY) from None
            return self.view(self._read(semester))

    def _read(self, semester: str) -> str:
        with self.monitor.borrow() as client:
            return client.signed_in(lambda: self._keep(client, semester), probe=False)

    def _keep(self, client: RucClient, semester: str) -> str:
        """存下来，返回是哪个学期的。"""
        shelf = self._shelf(client.session.username)
        shelf.semesters = client.timetables.semesters()
        self.store.save(shelf)  # 先存学期：这个学期还看不了的话，页面上才有别的可以选
        chosen = next(
            (one for one in shelf.semesters if (one.id == semester if semester else one.current)),
            None,
        )
        if chosen is None:
            raise NotOpen("学校没有写现在是哪个学期，请自己选一个")
        shelf.keep(client.timetables.read(chosen), self.monitor.now())
        self.store.save(shelf)
        return chosen.id

    def _shelf(self, owner: str) -> Shelf:
        """换过账号的话，原来那个人的就不要了。"""
        shelf = on_shelf(self.store)
        return shelf if shelf.owner == owner else Shelf(owner)


def _nearby(semesters: list[Semester]) -> list[Semester]:
    """这个学期前后的几个，新的在前。"""
    ordered = sorted(semesters, key=lambda semester: semester.id)
    now = next((at for at, one in enumerate(ordered) if one.current), len(ordered) - 1)
    return ordered[max(now - BEFORE, 0) : now + AFTER + 1][::-1]


def _table(data: dict[str, Any]) -> Timetable:
    return Timetable(
        semester=Semester(**data["semester"]),
        periods=tuple(Period(**period) for period in data["periods"]),
        lessons=tuple(
            Lesson(**{**lesson, "weeks": tuple(lesson["weeks"])}) for lesson in data["lessons"]
        ),
        days=tuple(Day(**day) for day in data["days"]),
    )
