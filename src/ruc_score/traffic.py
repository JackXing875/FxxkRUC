"""看着校园网的流量，不多了就提醒一次。

只有连着校园网的电脑才查得到，所以查分放到服务器上以后，这件事也还是由本人的电脑来做。
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any

from ruc_score import messages
from ruc_score.campus_auth import CampusAccess
from ruc_score.client import campus
from ruc_score.client.campus import GB, Usage, size
from ruc_score.errors import ConfigError, NetworkError
from ruc_score.monitor import patrol
from ruc_score.notify import Compose
from ruc_score.storage import delete, write_private

EVERY_SECONDS = 5 * 60
NEAR_SECONDS = 2 * 60
"""快到要提醒的时候，看得勤一点。"""
RETRY_SECONDS = (60, 2 * 60, 5 * 60, 10 * 60)
"""查不到的时候隔多久再试。多半是没有连校园网，不用一直试。"""

log = logging.getLogger(__name__)


class Meter:
    """隔几分钟看一次，少于本人定的数就提醒一次。

    ``limit`` 是剩多少 GB 时提醒，0 就是不用这项功能。提醒过没有记在 ``path``，重新启动也不会
    再说一遍；充了流量或者到了下个月，又会重新开始看。
    """

    def __init__(
        self,
        path: Path,
        limit: Callable[[], float],
        tell: Callable[[Compose], bool],
        changed: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.time,
        access: CampusAccess | None = None,
        push: Callable[[str], bool] | None = None,
    ) -> None:
        self.access = access
        self.usage: Usage | None = None
        self.problem = ""
        self._path = path
        self._limit = limit
        self._tell = tell
        self._push = push
        self._pending_push: tuple[float, str] | None = None
        self._pushed: float | None = None
        self._changed = changed
        self._clock = clock
        self._told: float | None = None
        """提醒过的是算到什么时候的流量。文件里也记着，但是文件可能写不进去。"""
        self._failures = 0
        self._wake = Event()
        self._detect = Event()
        self._next_detection = 0.0
        self._stopping = Event()

    def run(self) -> None:
        """一直看着，直到 :meth:`stop`。"""
        patrol(self.look, self._wake, self._stopping, self._clock)

    def hurry(self) -> None:
        """设置改过了，马上看一次。"""
        self._wake.set()

    def detect(self) -> None:
        """主动检查也交给同一个后台线程，不清空认证失败次数和退避时间。"""
        now = self._clock()
        if now < self._next_detection:
            raise ConfigError("刚刚检测过，请隔 15 秒再试")
        self._next_detection = now + 15
        self._detect.set()
        self.hurry()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()

    def look(self) -> float:
        """看一次，返回过多久再来看。"""
        usage, problem, again = None, "", float(EVERY_SECONDS)
        limit = self._limit()
        requested = self._detect.is_set()
        self._detect.clear()
        if limit or self.access:
            try:
                usage = (
                    self.access.check(bool(limit) or requested, self._stopping.is_set)
                    if self.access
                    else campus.traffic()
                )
                self._failures = 0
            except NetworkError as exc:
                problem = str(exc)
                again = RETRY_SECONDS[min(self._failures, len(RETRY_SECONDS) - 1)]
                self._failures += 1
        if self._stopping.is_set():
            return again
        changed = (usage, problem) != (self.usage, self.problem)
        self.usage, self.problem = usage, problem
        limit = self._limit()
        if usage and limit:
            again = self._weigh(usage, limit)
        if changed:
            self._changed()
        return again

    def _weigh(self, usage: Usage, limit: float) -> float:
        """不多了就提醒。返回过多久再来看。"""
        if usage.left >= limit * GB:
            self._told = None
            self._pending_push = None
            self._pushed = None
            delete(self._path)
        else:
            cycle = usage.renews_at
            reminded = self._reminded(cycle)
            if self._pending_push and self._pending_push[0] != cycle:
                self._pending_push = None
            if self._push and not self._pending_push and not reminded and self._pushed != cycle:
                self._pending_push = (cycle, secrets.token_hex(12))
            # SSH 暂时断开时，只补手机那一份，不重复发已经成功的桌面和邮件提醒。
            if self._push and self._pending_push and self._push(self._pending_push[1]):
                self._pending_push = None
                self._pushed = cycle
            if not reminded:
                if not self._tell(messages.traffic_low(usage, limit)):
                    return RETRY_SECONDS[-1]
                log.info("提醒过校园网流量不多了")
                self._told = cycle
                write_private(self._path, str(cycle).encode())
        return NEAR_SECONDS if usage.left < 2 * limit * GB else EVERY_SECONDS

    def _reminded(self, renews_at: float) -> bool:
        """算到 ``renews_at`` 的流量，是不是已经提醒过了。"""
        if self._told is None:
            try:
                self._told = float(self._path.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                return False
        return self._told == renews_at

    @property
    def left(self) -> str:
        """还能用多少。查不到，或者不限量，就是空的。"""
        found = self.usage if self._limit() else None
        return size(found.left) if found and found.left != float("inf") else ""

    def view(self) -> dict[str, Any] | None:
        """页面上要显示的。没有用这项功能就是 ``None``。"""
        limit, usage = self._limit(), self.usage
        if not limit:
            return None
        return {
            "left": self.left,
            "low": usage is not None and usage.left < limit * GB,
            "paid": usage.paid if usage else "",
            "spent": usage.spent if usage else "",
            "plan": usage.plan if usage else "",
            "problem": self.problem,
            "page": campus.PAGE,
        }
