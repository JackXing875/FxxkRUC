"""作业快截止的时候发通知。面板运行期间常驻。

由正在查分的那台机器来提醒，所以放到服务器上以后，电脑关着也收得到。
"""

from __future__ import annotations

import secrets
from datetime import datetime
from threading import Event

from ruc_score import messages
from ruc_score.errors import ConfigError
from ruc_score.homework import DAY, HOUR, LEADS, Homework, notebook_store
from ruc_score.models import CHINA
from ruc_score.monitor import Monitor, patrol

RETRY_SECONDS = (60, 2 * 60, 5 * 60, 10 * 60)
"""有渠道没发出去，隔多久再试。电脑刚醒过来的时候，往往还没有连上网。"""
IDLE_SECONDS = HOUR
KEPT_SECONDS = 7 * DAY
"""截止以后再留这么久，之后就不显示了。"""
FARTHEST_SECONDS = 366 * DAY
"""比这还远的，多半是年份填错了。"""

WRITTEN = "%Y-%m-%dT%H:%M"


class Reminder:
    def __init__(self, monitor: Monitor) -> None:
        self.monitor = monitor
        self.store = notebook_store(monitor.config)
        self._told: dict[tuple[str, float, int], set[str]] = {}
        self._failures = 0
        self._wake = Event()
        self._stopping = Event()

    # ---- 记下来 ----

    def items(self) -> list[Homework]:
        """本人的作业，先截止的在前。"""
        owner = self.monitor.store.load().owner
        mine = _recent(self.store.load().mine(owner), self.monitor.now())
        return sorted(mine, key=lambda item: item.due)

    def add(self, course: str, what: str, due: str) -> None:
        now = self.monitor.now()
        item = Homework(secrets.token_hex(8), _course(course), what.strip())
        item.owner = self.monitor.store.load().owner
        item.set_due(_moment(due, now), now)
        with self.store.update() as notebook:
            notebook.items = [*_recent(notebook.items, now), item]
        self.hurry()

    def change(
        self,
        id: str,
        *,
        course: str | None = None,
        what: str | None = None,
        due: str | None = None,
        done: bool | None = None,
    ) -> None:
        now = self.monitor.now()
        owner = self.monitor.store.load().owner
        with self.store.update() as notebook:
            item = next((one for one in notebook.mine(owner) if one.id == id), None)
            if item is None:
                raise ConfigError("这项作业已经删掉了")
            item.course = item.course if course is None else _course(course)
            item.what = item.what if what is None else what.strip()
            reopened = item.done and done is False
            item.done = item.done if done is None else done
            if due is not None and due != _written(item.due):
                item.set_due(_moment(due, now), now)
            elif reopened:  # 又说没有做完：错过了的提醒不用补，本人刚刚还在看着它
                item.settled = [lead for lead in LEADS if item.due - lead <= now]
                item.delivered.clear()
        self.hurry()

    def remove(self, id: str) -> None:
        owner = self.monitor.store.load().owner
        with self.store.update() as notebook:
            notebook.items = [
                item for item in notebook.items if item.id != id or item.owner != owner
            ]
        self.hurry()

    # ---- 提醒 ----

    def run(self) -> None:
        """一直看着，直到 :meth:`stop`。"""
        patrol(self.look, self._wake, self._stopping, self.monitor.now)

    def hurry(self) -> None:
        """作业或者通知渠道改过了，马上看一次。"""
        self._wake.set()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()

    def look(self) -> float:
        """到时候的提醒一次，返回过多久再来看。

        电脑睡着、关着而错过的，回来就补上，写的是还剩多少时间；已经截止的不再提醒。
        两次都错过了，也只说一次。
        """
        now = self.monitor.now()
        waiting = [item for item in self.items() if item.due > now and not item.done]
        regular = set(self.monitor.notifier.channels)
        phones = {DAY: self.monitor.phones("day"), HOUR: self.monitor.phones("hour")}
        channels = {lead: regular | set(phones[lead]) for lead in LEADS}
        push = {}
        letters: dict[str, list[Homework]] = {}
        late = []
        next_at = now + IDLE_SECONDS
        for item in waiting:
            # 即使上一条还在重试，也不能错过下一项作业或前一小时的提醒。
            ahead = [item.due - lead for lead in item.ahead if item.due - lead > now]
            next_at = min([next_at, *ahead])
            missed = [lead for lead in item.ahead if item.due - lead <= now]
            if not missed:
                continue
            lead = min(missed)
            if not channels[lead]:
                continue
            key = (item.id, item.due, lead)
            told = self._told.setdefault(key, set())
            told.update(name for name, sent in item.delivered.items() if sent == lead)
            for name in channels[lead] - told:
                phone = phones[lead].get(name)
                if phone:
                    # 不能把一天前的提醒堆到下一次提醒，也不要在截止后送达。
                    until = item.due - (HOUR if lead == DAY else 0)
                    phone.ttl = min(phone.ttl, int(until - now))
                    push[name] = phone
                else:
                    letters.setdefault(name, []).append(item)
            late.append((item, key))

        sent = self.monitor.send(
            {k: messages.homework_due(v, now) for k, v in letters.items()}, phones=push
        )
        delivered = {name for name, result in sent.items() if result.ok}
        for _, key in late:
            self._told[key].update(delivered & channels[key[2]])
        if any(self._told[key] for _, key in late):
            self._settle(late, channels)
        failed = any(not result.ok for result in sent.values())
        self._failures = self._failures + 1 if failed else 0
        if failed:
            delay = RETRY_SECONDS[min(self._failures, len(RETRY_SECONDS)) - 1]
            next_at = min(next_at, now + delay)
        return max(0.0, next_at - self.monitor.now())

    def _settle(
        self, late: list[tuple[Homework, tuple[str, float, int]]], channels: dict[int, set[str]]
    ) -> None:
        """按渠道记下已送达的提醒。保存失败时先留在内存里，避免下一轮重复发送。"""
        with self.store.update() as notebook:
            by_id = {item.id: item for item in notebook.items}
            for old, key in late:
                item = by_id.get(old.id)
                if not item or item.owner != old.owner or item.due != old.due or item.done:
                    continue
                lead = key[2]
                if channels[lead] <= self._told[key]:
                    item.settled = [one for one in LEADS if one >= lead]
                    item.delivered.clear()
                else:
                    item.delivered = dict.fromkeys(self._told[key], lead)
        self._told.clear()


def _recent(items: list[Homework], now: float) -> list[Homework]:
    return [item for item in items if item.due + KEPT_SECONDS > now]


def _course(name: str) -> str:
    if not name.strip():
        raise ConfigError("写一下是哪门课的作业")
    return name.strip()


def _written(due: float) -> str:
    return datetime.fromtimestamp(due, CHINA).strftime(WRITTEN)


def _moment(due: str, now: float) -> float:
    """``2026-12-28T23:59``，北京时间。"""
    try:
        at = datetime.strptime(due, WRITTEN).replace(tzinfo=CHINA).timestamp()
    except (ValueError, OverflowError, OSError):
        raise ConfigError("截止时间没有填完整") from None
    if at <= now:
        raise ConfigError("这个截止时间已经过了")
    if at - now > FARTHEST_SECONDS:
        raise ConfigError("这个截止时间在一年以后，看看年份填对了没有")
    return at
