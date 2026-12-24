"""服务器上的「桌面通知」：服务器没有桌面，等本人电脑上的程序来取，由它弹出来。"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from threading import Lock
from typing import Any

from ruc_score.errors import NotifyError
from ruc_score.notify import Message, desktop

ABSENT_SECONDS = 90
"""这么久没有电脑来取，就当作都关着。"""
KEEP_SECONDS = 180


@dataclass(frozen=True)
class Note:
    at: float
    title: str
    text: str


class Outbox:
    def __init__(self, move: str, clock: Callable[[], float] = time.time) -> None:
        self.move = move
        """这里的数据是哪一次搬来的。来取的电脑靠它看出，是不是已经换成别的电脑搬来的了。"""
        self._clock = clock
        self._notes: list[Note] = []
        self._visited = clock()
        """电脑最近一次来取的时间。刚启动时当作来过：搬过来的那台电脑马上就会来。"""
        self._lock = Lock()

    def put(self, message: Message) -> None:
        """没有电脑连着就算没送达，新成绩会在下次检查时再试。"""
        now = self._clock()
        with self._lock:
            if now - self._visited > ABSENT_SECONDS:
                raise NotifyError("桌面通知：没有电脑连着服务器，弹不出来")
            self._notes.append(Note(now, message.title, desktop.brief(message)))

    def collect(self) -> list[dict[str, Any]]:
        """最近的几条。不止一台电脑来取，所以取走了也还留一会儿。"""
        now = self._clock()
        with self._lock:
            self._visited = now
            self._notes = [note for note in self._notes if now - note.at < KEEP_SECONDS]
            return [asdict(note) for note in self._notes]
