"""自动选课：盯着清单里的班，一有名额就选。

面板运行期间常驻，和查分轮流使用同一份登录态。它只选课，从不退课。
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable, Collection
from dataclasses import dataclass
from threading import Event
from typing import Literal, TypeVar

from ruc_score import awake, messages
from ruc_score.client import CourseCenter, RucClient
from ruc_score.client.courses import Category, Door, Listing, Round, Section, verdict
from ruc_score.config import parse_window, seconds_until
from ruc_score.errors import (
    ApiError,
    ConfigError,
    EnrollError,
    LoginFailed,
    LoginRequired,
    NetworkError,
    RucScoreError,
    SessionConflict,
    SessionExpired,
)
from ruc_score.monitor import YIELD_SECONDS, Monitor, nap
from ruc_score.notify import Compose
from ruc_score.picks import Picks, Target
from ruc_score.storage import SealedStore

log = logging.getLogger(__name__)
T = TypeVar("T")

MIN_INTERVAL = 15
IDLE_SECONDS = 3600
DAYTIME = (7 * 60, 23 * 60)
"""按学校的规定，退掉的名额只在这段时间里放出来。"""
NIGHT_SECONDS = 600
ASIDE_SECONDS = 5 * 60
"""账号正在别处登录时，让路多久。比查分短，因为选课不等人。"""
SOON_SECONDS = 5
SOON_TIMES = 12
"""学校说「稍后再试」时，头几次很快就再试，例如选课刚开始的那一分钟。"""
TRIES = 3
"""看着有名额，提交了却没选上，连续这么多次就先歇一会儿；不知道原因的话就不再试。"""
REST_SECONDS = 5 * 60
QUIET_SECONDS = 30 * 60
"""同一个班「有名额但是选不了」，隔这么久才再通知一次。"""
STUCK_SECONDS = 10 * 60
"""这么久都没能查到名额，就通知本人。"""
HOLD_SECONDS = 12 * 3600
"""离开始选课不到这么久，就不让电脑自动睡着。"""

ANOTHER_CLASS = "这门课已经选过了，想换到这个班，要先到官网退掉原来的"
GONE = "教务系统里找不到这个班了"

Phase = Literal[
    "empty", "paused", "early", "looking", "watching", "night", "aside", "login", "trouble"
]


@dataclass(frozen=True)
class Question:
    """加入清单之前，要本人点头的事。"""

    key: str
    text: str


class Picker:
    def __init__(self, monitor: Monitor, hours: tuple[int, int] = DAYTIME) -> None:
        """``hours`` 是一天里学校会放出名额的时段。"""
        self.monitor = monitor
        self.hours = hours
        config = monitor.config
        self.store = SealedStore(config.home / "picks.enc", config.resolve_key(), Picks)
        self.phase: Phase = "empty"
        self.problem = ""
        self.looked_at = 0.0
        self.next_at = 0.0
        self._hurry = Event()
        self._stopping = Event()
        self._eager = False
        """本人要求现在就看，不再让路。"""
        self._lost: tuple[float, float] | None = None
        """过期了的那份登录态，换了新的才接着看。"""
        self._failures = 0
        self._failing_since = 0.0
        self._alarmed = False
        self._token = ""
        self._doors: dict[str, Door] = {}
        self._rounds: dict[str, Round] = {}
        self._menus: dict[str, dict[str, Category]] = {}
        self._tries: dict[str, tuple[int, float]] = {}
        self._misses: dict[str, int] = {}
        self._told: dict[str, float] = {}
        self._soon = 0
        self._letters: list[Compose] = []
        """要发的通知。先把课选完再发，免得发得慢，耽误了下一门。"""

    # ---- 找课 ----

    def rounds(self) -> list[Round]:
        found = self._ask(lambda courses: courses.rounds())
        self._rounds = {round.id: round for round in found}
        return found

    def categories(self, round_id: str) -> list[Category]:
        round = self._round(round_id)

        def job(courses: CourseCenter) -> list[Category]:
            self._door(courses, round)  # 这一轮不能选的话，在这里就说明原因
            return courses.categories(round)

        found = self._ask(job)
        self._menus[round_id] = {category.key: category for category in found}
        return found

    def sections(self, round_id: str, key: str) -> tuple[Section, ...]:
        round, category = self._round(round_id), self._category(round_id, key)
        return self._ask(lambda courses: self._list(courses, round, category)).sections

    def _round(self, round_id: str) -> Round:
        if round_id not in self._rounds:
            self.rounds()
        if round_id not in self._rounds:
            raise EnrollError("这一轮选课已经不在了，请重新选")
        return self._rounds[round_id]

    def _category(self, round_id: str, key: str) -> Category:
        if key not in self._menus.get(round_id, {}):
            self.categories(round_id)
        if key not in self._menus[round_id]:
            raise EnrollError("这一类课已经不在了，请重新选")
        return self._menus[round_id][key]

    def _ask(self, job: Callable[[CourseCenter], T]) -> T:
        """本人正在页面上操作，替他去问。账号在别处登录着的话，以这里为准。"""
        try:
            return self._borrow(job)
        except SessionConflict:
            return self._borrow(job)

    def _borrow(self, job: Callable[[CourseCenter], T]) -> T:
        with self.monitor.borrow() as client:
            return client.signed_in(lambda: self._visit(client, job), probe=False)

    def _visit(self, client: RucClient, job: Callable[[CourseCenter], T]) -> T:
        if client.jw.token != self._token:  # 登录换新了，进入选课的那一步要重来
            self._doors.clear()
            self._token = client.jw.token
        try:
            return job(client.courses)
        except (ApiError, NetworkError):  # 学校那边准备好的数据可能失效了，下次重新进入
            self._doors.clear()
            raise

    def _door(self, courses: CourseCenter, round: Round) -> Door:
        if round.id not in self._doors:
            door = courses.enter(round)
            if door.drop_only:
                raise EnrollError("这一轮只能退课，不能选课")
            if not door.immediate:
                raise EnrollError(
                    "这一轮要先报志愿，结束后由学校统一筛选，早报晚报都一样，请到官网上报"
                )
            self._doors[round.id] = door
        return self._doors[round.id]

    def _list(self, courses: CourseCenter, round: Round, category: Category) -> Listing:
        return courses.sections(self._door(courses, round), category, fresh=True)

    # ---- 改清单 ----

    def add(
        self, round_id: str, key: str, section_id: str, agreed: Collection[str] = ()
    ) -> list[Question]:
        """把一个班加进清单。

        有事要先问本人的话，不加，把问题返回；本人同意后，带着它们的 ``key`` 再来一次。
        """
        round, category = self._round(round_id), self._category(round_id, key)

        def job(courses: CourseCenter) -> tuple[Section, str, str]:
            listing = self._list(courses, round, category)
            section = next((one for one in listing.sections if one.id == section_id), None)
            if section is None:
                raise EnrollError(GONE)
            if section.chosen:
                return section, "", ""
            return section, courses.remark(listing, section), courses.clash(listing, section)

        section, remark, clash = self._ask(job)
        now, owner = self.monitor.now(), self.monitor.store.load().owner
        at_once = self.store.load().on and not _until_open(round, now)
        questions = _questions(section, remark, clash, at_once)
        if any(question.key not in agreed for question in questions):
            return questions
        with self.store.update() as picks:
            picks.belong_to(owner)
            if any(target.id == section_id for target in picks.waiting):
                raise EnrollError("它已经在清单里了")
            picks.targets = [target for target in picks.targets if target.id != section_id]
            picks.targets.append(Target(section, round, category, agreed=remark, at=now))
        self._forget(section_id)
        self.hurry()
        return []

    def remove(self, section_id: str) -> None:
        with self.store.update() as picks:
            picks.targets = [target for target in picks.targets if target.id != section_id]

    def again(self, section_id: str) -> None:
        """停下了的那个班，接着等。"""
        with self.store.update() as picks:
            for target in picks.targets:
                if target.id == section_id and target.status == "stopped":
                    target.settle("waiting", "", self.monitor.now())
        self._forget(section_id)
        self.hurry()

    def change(
        self, *, on: bool | None = None, interval: int | None = None, limit: int | None = None
    ) -> None:
        if interval is not None and interval < MIN_INTERVAL:
            raise ConfigError(f"最快 {MIN_INTERVAL} 秒看一次，请对学校的服务器友善一点")
        with self.store.update() as picks:
            picks.on = picks.on if on is None else on
            picks.interval = picks.interval if interval is None else interval
            picks.limit = picks.limit if limit is None else max(limit, 0)
            if on and picks.enough:
                raise ConfigError(f"已经选上 {picks.selected} 门了，想接着选，先改一下「选上几门」")
        self.hurry()

    def hurry(self) -> None:
        """现在就看一次。正在让路的话，也不让了。"""
        self._eager = True
        self._lost = None
        self._hurry.set()

    def _forget(self, section_id: str) -> None:
        for memory in (self._tries, self._misses, self._told):
            memory.pop(section_id, None)

    # ---- 常驻 ----

    def run(self) -> None:
        """一直看着，直到 :meth:`stop`。没有人盯着它，所以出了意外也不能停。"""
        while not self._stopping.is_set():
            self._hurry.clear()
            wait = self.step()
            awake.hold(self.phase not in {"empty", "paused"} and wait <= HOLD_SECONDS)
            self.next_at = self.monitor.now() + wait
            nap(lambda: self.next_at, self._hurry, self.monitor.now)
        awake.hold(False)

    def step(self) -> float:
        """该看就看一次，把结果通知本人。返回过多少秒再来。"""
        try:
            self.phase, wait = self._turn()
        except Exception as exc:
            expected = isinstance(exc, RucScoreError)
            log.error("自动选课出错：%s", exc, exc_info=None if expected else exc)
            self.problem = str(exc) if expected else f"发生意外（{type(exc).__name__}）"
            self.phase, wait = "trouble", 60
        letters, self._letters = self._letters, []
        for letter in letters:
            self.monitor.tell(letter)
        return wait

    def stop(self) -> None:
        self._stopping.set()
        self._hurry.set()

    def _turn(self) -> tuple[Phase, float]:
        """返回现在的状况，以及过多少秒再来。"""
        eager, self._eager = self._eager, False
        state, now = self.monitor.store.load(), self.monitor.now()
        picks = self.store.load()
        if picks.belong_to(state.owner):
            self.store.save(picks)
        if not picks.waiting:
            return "empty", IDLE_SECONDS
        if not picks.on:
            return "paused", IDLE_SECONDS
        early = min(_until_open(target.round, now) for target in picks.waiting)
        if early:
            return "early", early
        aside = state.busy_until - YIELD_SECONDS + ASIDE_SECONDS - now
        if 0 < aside <= ASIDE_SECONDS and not eager:
            return "aside", aside
        session = state.session
        if session is None or (session.login_at, session.renewed_at) == self._lost:
            return "login", 10
        return self._attempt(picks, now)

    def _attempt(self, picks: Picks, now: float) -> tuple[Phase, float]:
        self.phase = "looking"
        soon = self._soon
        try:
            self._borrow(self._look)
        except LoginRequired:
            session = self.monitor.store.load().session
            self._lost = (session.login_at, session.renewed_at) if session else None
            return "login", 10
        except SessionConflict:
            return "aside", ASIDE_SECONDS
        except (ApiError, LoginFailed, NetworkError) as exc:
            self._failures += 1
            self._failing_since = self._failing_since or now
            self.problem = str(exc)
            if now - self._failing_since >= STUCK_SECONDS and not self._alarmed:
                self._alarmed = True
                self._letters.append(messages.picking_stuck(self.problem))
            return "trouble", min(picks.interval * 2 ** (self._failures - 1), 120)
        self._failures, self._failing_since, self._alarmed = 0, 0.0, False
        self.looked_at = self.monitor.now()
        if self._soon > soon and self._soon <= SOON_TIMES:
            return "watching", SOON_SECONDS
        if self._soon == soon:
            self._soon = 0
        openings = [_until_open(target.round, now) for target in picks.waiting]
        opening = min((wait for wait in openings if wait), default=IDLE_SECONDS)
        morning = seconds_until(self.hours, now)
        if morning:
            return "night", min(NIGHT_SECONDS, morning, opening)
        return "watching", min(picks.interval * random.uniform(0.8, 1.2), opening)  # noqa: S311

    # ---- 看名额 ----

    def _look(self, courses: CourseCenter) -> None:
        now = self.monitor.now()
        if not self._doors or any(_over(t.round, now) for t in self.store.load().waiting):
            self._review(courses)
        waiting = [t for t in self.store.load().waiting if not _until_open(t.round, now)]
        rounds = {target.round.id: target.round for target in waiting}
        for round_id, category in dict.fromkeys((t.round.id, t.category) for t in waiting):
            try:
                listing = self._list(courses, rounds[round_id], category)
            except EnrollError as exc:
                self._give_up([t for t in waiting if t.round.id == round_id], str(exc))
                continue
            if not listing.sections:
                raise NetworkError("名额列表是空的，学校可能正在维护")
            self._go_through(courses, listing)

    def _review(self, courses: CourseCenter) -> None:
        """核对每一轮的时间，学校可能改过。结束了的，清单里的班也就不用再等。"""
        latest, now = {round.id: round for round in courses.rounds()}, self.monitor.now()
        with self.store.update() as picks:
            for target in picks.waiting:
                target.round = latest.get(target.round.id, target.round)
            missed = [target for target in picks.waiting if _over(target.round, now)]
            for target in missed:
                target.settle("stopped", "这一轮选课结束了，没有等到名额", now)
            over = {target.round.id for target in missed}
            won = [t for t in picks.targets if t.status == "selected" and t.round.id in over]
        if missed:
            names = [[target.section.name for target in group] for group in (won, missed)]
            self._letters.append(messages.picking_over(*names))

    def _go_through(self, courses: CourseCenter, listing: Listing) -> None:
        found = {section.id: section for section in listing.sections}
        with self.store.update() as picks:  # 先把人数记下来，页面上马上看得到
            group = [
                target
                for target in picks.waiting
                if target.round.id == listing.door.round.id and target.category == listing.category
            ]
            was_full = {target.id for target in group if not target.section.free}
            for target in group:
                target.section = found.get(target.id, target.section)
        for target in group:
            if not self._wanted(target.id):
                continue
            if target.id not in found:
                self._missing(courses, listing, target)
                continue
            self._misses.pop(target.id, None)
            hurdle = self._hurdle(courses, listing, target)
            if hurdle is None:
                self._submit(courses, listing, target)
                continue
            if hurdle != target.note:
                self._note(target.id, hurdle)
            if hurdle and target.section.free and target.id in was_full:
                self._remind(target.section, hurdle)

    def _wanted(self, section_id: str) -> bool:
        """还要不要：本人可能刚刚暂停了，或者把它移出了清单；也可能已经选够了。"""
        picks = self.store.load()
        return picks.on and any(target.id == section_id for target in picks.waiting)

    def _hurdle(self, courses: CourseCenter, listing: Listing, target: Target) -> str | None:
        """现在为什么选不了。没有名额是空字符串，可以选是 ``None``。"""
        section = target.section
        if section.chosen:
            if target.note != ANOTHER_CLASS and courses.has(listing.door.round, section):
                self._won(section)
                return ""
            return ANOTHER_CLASS
        if not section.free:
            self._tries.pop(section.id, None)
            return ""
        try:
            remark = courses.remark(listing, section)
        except EnrollError as exc:
            return str(exc)
        if remark and remark != target.agreed:
            return f"学校提示：{remark}"
        other = courses.clash(listing, section)
        return f"和《{other}》时间冲突，要先到官网退掉它" if other else None

    def _missing(self, courses: CourseCenter, listing: Listing, target: Target) -> None:
        self._misses[target.id] = misses = self._misses.get(target.id, 0) + 1
        if misses < TRIES:  # 也许只是学校这一次没有返回全
            return
        if courses.has(listing.door.round, target.section):
            self._won(target.section)
        else:
            self._give_up([target], GONE)

    # ---- 选 ----

    def _submit(self, courses: CourseCenter, listing: Listing, target: Target) -> None:
        section, now = target.section, self.monitor.now()
        tries, last = self._tries.get(section.id, (0, 0.0))
        if (tries >= TRIES and now - last < REST_SECONDS) or not self._wanted(section.id):
            return
        self._tries[section.id] = (tries + 1, now)
        try:
            courses.select(listing, section)
        except (SessionConflict, SessionExpired):
            raise
        except ApiError as exc:
            log.warning("提交选课没有成功：%s", exc)
            kind = verdict(exc)
            if kind == "slow":  # 和查不到名额一样，隔得越来越久
                raise
            if kind == "busy":
                self._soon += 1
                self._tries[section.id] = (tries, now)
                self._doors.clear()  # 相当于在官网上刷新页面
            if kind == "final" and self._landed(courses, listing, section):
                self._won(section)
            elif kind == "final" or (kind == "unknown" and tries + 1 >= TRIES):
                self._give_up([target], exc.reason)
            else:
                self._record(section, f"有名额，没有选上：{exc.reason}")
        except NetworkError as exc:  # 没等到回复，不等于没选上
            log.warning("提交选课后没有收到回复：%s", exc)
            if self._landed(courses, listing, section):
                self._won(section)
            else:
                self._record(section, "有名额，提交时网络出了问题，马上再试")
        else:
            landed = self._landed(courses, listing, section)
            self._won(section, "" if landed else "选课结果里还没有显示，请到官网核对一下")

    @staticmethod
    def _landed(courses: CourseCenter, listing: Listing, section: Section) -> bool:
        """选课结果里是不是已经有它了。查不到就算没有，下次看名额时还会再核对。"""
        try:
            return courses.has(listing.door.round, section)
        except (ApiError, NetworkError) as exc:
            log.warning("没能核对选课结果：%s", exc)
            return False

    # ---- 有了结果 ----

    def _won(self, section: Section, note: str = "") -> None:
        now = self.monitor.now()
        with self.store.update() as picks:
            for target in picks.waiting:
                if target.id == section.id:
                    target.settle("selected", note, now)
                elif target.section.course == section.course:
                    target.settle("stopped", "同一门课已经选上了别的班", now)
            picks.log(now, section.name, "选上了")
            enough = picks.enough
            picks.on = picks.on and not enough
        log.info("选上了一门课")
        lines = [note, f"已经选上 {picks.selected} 门，不再选别的了" if enough else ""]
        self._letters.append(messages.seat_taken(section, [f"{line}。" for line in lines if line]))

    def _give_up(self, targets: list[Target], reason: str) -> None:
        now, given_up = self.monitor.now(), {target.id for target in targets}
        with self.store.update() as picks:
            for target in picks.waiting:
                if target.id in given_up:
                    target.settle("stopped", reason, now)
                    picks.log(now, target.section.name, f"不再等了：{reason}")
        self._letters += [messages.pick_stopped(target.section, reason) for target in targets]

    def _remind(self, section: Section, hurdle: str) -> None:
        now = self.monitor.now()
        if now - self._told.get(section.id, 0.0) < QUIET_SECONDS:
            return
        self._told[section.id] = now
        self._record(section, f"有名额，没有替你选：{hurdle}")
        self._letters.append(messages.seat_blocked(section, hurdle))

    def _note(self, section_id: str, note: str) -> None:
        with self.store.update() as picks:
            for target in picks.waiting:
                if target.id == section_id:
                    target.note = note

    def _record(self, section: Section, text: str) -> None:
        with self.store.update() as picks:
            picks.log(self.monitor.now(), section.name, text)


def _questions(section: Section, remark: str, clash: str, at_once: bool) -> list[Question]:
    only_remind = "除非你先到官网退掉，否则有名额时只提醒你，不会替你选。"
    found = [Question(f"remark:{remark}", f"学校提示：{remark}")] if remark else []
    if section.chosen:
        found.append(Question("chosen", f"这门课你已经选过了。{only_remind}"))
    elif clash:
        found.append(Question(f"clash:{clash}", f"它和《{clash}》时间冲突。{only_remind}"))
    elif section.free and at_once:
        found.append(Question("free", f"现在就有 {section.free} 个名额，加入后马上替你选上。"))
    return found


def _over(round: Round, now: float) -> bool:
    return round.closes is not None and now >= round.closes


def _until_open(round: Round, now: float) -> float:
    """还要多少秒才能选。现在就能选，或者已经结束了，都是 0。"""
    if round.opens and now < round.opens:
        return round.opens - now
    if not round.hours or _over(round, now):
        return 0
    return seconds_until(parse_window(round.hours), now)
