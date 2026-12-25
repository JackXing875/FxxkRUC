"""本人记下的作业和截止时间。提醒见 reminder.py。

单独存一个文件：成绩和登录状态每次查分都会改写，作业不掺在里面。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from ruc_score.config import Config
from ruc_score.storage import SealedStore

HOUR = 3600
DAY = 24 * HOUR
LEADS = (DAY, HOUR)
"""截止前多久提醒。"""


@dataclass
class Homework:
    id: str
    course: str
    what: str
    """要交什么，可以不写。"""
    due: float = 0.0
    owner: str = ""
    """是谁的。没有登录过也能记，那就是空的。"""
    done: bool = False
    settled: list[int] = field(default_factory=list)
    """不用再提醒的是哪几次：提醒过了，或者记下来的时候就已经晚了。"""

    delivered: dict[str, int] = field(default_factory=dict)
    """部分送达时，记下各渠道已经收到的那一次。"""

    def set_due(self, due: float, now: float) -> None:
        """定下截止时间，从现在起重新算还要提醒哪几次。"""
        self.due = due
        self.delivered.clear()
        self.settled = [lead for lead in LEADS if due - lead < now]

    @property
    def ahead(self) -> list[int]:
        """还要提醒哪几次，写的是截止前多少秒。"""
        return [] if self.done else [lead for lead in LEADS if lead not in self.settled]


@dataclass
class Notebook:
    items: list[Homework] = field(default_factory=list)

    def mine(self, owner: str) -> list[Homework]:
        return [item for item in self.items if item.owner == owner]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Notebook:
        return cls([Homework(**item) for item in data["items"]])


def notebook_store(config: Config) -> SealedStore[Notebook]:
    return SealedStore(config.home / "homework.enc", config.resolve_key(), Notebook)
