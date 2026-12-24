"""选课清单：想选哪些班，各选到了哪一步。

单独存一个文件，不和成绩放在一起：旧版本的程序不认识它，换回旧版也不受影响。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from ruc_score.client.courses import Category, Round, Section

EVENTS_KEPT = 100

Status = Literal["waiting", "selected", "stopped"]


@dataclass
class Target:
    """清单里的一个班。"""

    section: Section
    round: Round
    category: Category
    status: Status = "waiting"
    note: str = ""
    """还在等的，是有名额也选不了的原因；停了的，是为什么停；选上的，是要提醒本人的话。"""
    agreed: str = ""
    """加入清单时，本人已经同意的学校提醒。"""
    at: float = 0.0
    """加入清单，或者选上、停下的时间。"""

    @property
    def id(self) -> str:
        return self.section.id

    def settle(self, status: Status, note: str, at: float) -> None:
        self.status, self.note, self.at = status, note, at

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        del data["section"]["row"]  # 学校的原始数据，每次查名额都会拿到新的
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Target:
        section = {**data["section"], "times": tuple(data["section"]["times"])}
        parts = {
            "section": Section(**section),
            "round": Round(**data["round"]),
            "category": Category(**data["category"]),
        }
        return cls(**{**data, **parts})


@dataclass
class Event:
    """发生过的一件事，显示在页面上。"""

    at: float
    name: str
    text: str


@dataclass
class Picks:
    owner: str = ""
    """清单是谁的。换了账号就作废，不能替另一个人选课。"""
    on: bool = True
    interval: int = 30
    """每隔多少秒查一次名额。"""
    limit: int = 0
    """选上几门就停；0 表示清单里的都要。"""
    targets: list[Target] = field(default_factory=list)
    """排在前面的先选。"""
    events: list[Event] = field(default_factory=list)

    @property
    def waiting(self) -> list[Target]:
        return [target for target in self.targets if target.status == "waiting"]

    @property
    def selected(self) -> int:
        return sum(target.status == "selected" for target in self.targets)

    @property
    def enough(self) -> bool:
        return 0 < self.limit <= self.selected

    def belong_to(self, owner: str) -> bool:
        """换了账号就清空，返回有没有清空。"""
        changed_hands = bool(self.targets) and self.owner != owner
        if changed_hands:
            self.targets, self.events = [], []
        self.owner = owner
        return changed_hands

    def log(self, at: float, name: str, text: str) -> None:
        last = self.events[-1] if self.events else None
        if last and (last.name, last.text) == (name, text):
            last.at = at
        else:
            self.events = [*self.events, Event(at, name, text)][-EVENTS_KEPT:]

    def to_dict(self) -> dict[str, Any]:
        targets = [target.to_dict() for target in self.targets]
        return {**self.__dict__, "targets": targets, "events": [asdict(e) for e in self.events]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Picks:
        targets = [Target.from_dict(target) for target in data["targets"]]
        events = [Event(**event) for event in data["events"]]
        return cls(**{**data, "targets": targets, "events": events})
