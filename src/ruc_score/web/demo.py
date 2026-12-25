"""演示模式：全部数据都是虚构的，但走的是真正的监控流程，每检查一次就"出"一门课。"""

from __future__ import annotations

import contextlib
import re
import tempfile
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from ruc_score.client import CourseCenter, RucClient, Session, Timetables
from ruc_score.client.campus import GB, Usage
from ruc_score.client.courses import WEEKDAYS, Category, Door, Listing, Round, Section
from ruc_score.client.jw import JwClient
from ruc_score.client.timetable import Day, Lesson, Period, Semester, Timetable
from ruc_score.config import Config, MonitorConfig
from ruc_score.diff import Change, FieldChange
from ruc_score.errors import LoginFailed
from ruc_score.grading import point, summarize
from ruc_score.homework import Homework, Notebook, notebook_store
from ruc_score.login import LoginService, PendingPassword, PendingWeChat
from ruc_score.models import CHINA, Course, Rank, Snapshot, Student
from ruc_score.monitor import Monitor
from ruc_score.storage import HistoryEntry, State, StateStore, generate_key

# 课程 | 教师 | 类别 | 学分 | 成绩 | 平时 | 期末；成绩后面带星号的还没公布
TRANSCRIPT = """
# 2024-2025学年秋季学期
古代汉语 | 沈怀瑾 | 专业基础课 | 3 | 88 | 91 | 86
中国古代史 | 陆鸣 | 专业基础课 | 4 | 84 | 90 | 81
逻辑学导论 | 顾之遥 | 通识核心课 | 2 | 92 | 95 | 90
学术英语读写 | 周以宁 | 公共外语 | 2 | 86 | 88 | 85
羽毛球（初级） | 秦朗 | 公共体育 | 1 | 95 | 96 | 94
# 2024-2025学年春季学期
史学概论 | 陆鸣 | 专业基础课 | 3 | 87 | 90 | 85
世界上古史 | 温若水 | 专业核心课 | 3 | 90 | 92 | 89
目录学与文献检索 | 沈怀瑾 | 专业基础课 | 2 | 93 | 95 | 92
艺术史十讲 | 叶青 | 通识核心课 | 2 | 89 | 93 | 87
社会实践 | | 实践环节 | 2 | P | |
# 2025-2026学年秋季学期
历史地理学 | 江以南 | 专业核心课 | 3 | 91 | 94 | 89
世界近代史 | 温若水 | 专业核心课 | 4 | 86 | 89 | 84
考古学通论 | 江以南 | 专业选修课 | 2 | 90 | 90 | 90
第二外语（德语一） | 周以宁 | 公共外语 | 3 | 82 | 88 | 78
定向越野 | 秦朗 | 公共体育 | 1 | 93 | 95 | 92
# 2025-2026学年春季学期
史学理论与方法 | 陆鸣 | 专业核心课 | 3 | 92 | 94 | 91
中国近代社会史 | 顾之遥 | 专业核心课 | 3 | 90 | 93 | 88
口述史工作坊 | 叶青 | 专业选修课 | 2 | 94 | 95 | 93
第二外语（德语二） | 周以宁 | 公共外语 | 3 | 85 | 90 | 82
田野调查 | 江以南 | 实践环节 | 2 | 91 | 92 | 90
# 2026-2027学年秋季学期
城市史专题 | 顾之遥 | 专业选修课 | 2 | 92 | 95 | 90
史料研读 | 沈怀瑾 | 专业核心课 | 3 | 89* | 92 | 87
博物馆学概论 | 叶青 | 专业选修课 | 2 | 95* | 96 | 94
全球史导论 | 温若水 | 专业核心课 | 3 | 87* | 90 | 85
学年论文 | 陆鸣 | 实践环节 | 2 | 93* | |
"""

# 课程 | 班 | 教师 | 学分 | 时间 | 地点 | 容量 | 已选；后面的 +60 表示打开一分钟以后空出一个名额
CLASSES = """
# 专业选修课
明清社会经济史 | 01班 | 江以南 | 2 | 星期一 7-8 节，1-16 周 | 教二2304 | 60 | 60
敦煌文献导读 | 01班 | 沈怀瑾 | 2 | 星期二 3-4 节，1-16 周 | 教二2305 | 25 | 25+60
数字人文方法 | 01班 | 顾之遥 | 2 | 星期三 5-6 节，1-16 周 | 立德楼0603 | 45 | 42
文物鉴定与保护 | 01班 | 叶青 | 2 | 星期五 3-4 节，1-16 周 | 教三3101 | 30 | 30
西方史学名著选读 | 01班 | 陆鸣 | 2 | 星期四 1-2 节，1-16 周 | 教二2110 | 40 | 40+90
# 通识核心课
电影中的历史 | 01班 | 温若水 | 2 | 星期三 11-13 节，1-12 周 | 明商0401 | 120 | 120+120
科学史十五讲 | 01班 | 顾之遥 | 2 | 星期一 11-12 节，1-16 周 | 明商0402 | 150 | 150
科学史十五讲 | 02班 | 周以宁 | 2 | 星期四 11-12 节，1-16 周 | 明商0402 | 150 | 138
音乐与社会 | 01班 | 叶青 | 2 | 星期二 9-10 节，1-16 周 | 艺术楼0302 | 80 | 80
# 公共体育：羽毛球
羽毛球（中级） | 01班 | 秦朗 | 1 | 星期二 7-8 节，1-16 周 | 世纪馆 | 30 | 30
羽毛球（中级） | 02班 | 秦朗 | 1 | 星期五 7-8 节，1-16 周 | 世纪馆 | 30 | 30+60
"""

# 课程 | 班 | 教师 | 时间 | 地点
LESSONS = """
史料研读 | 01班 | 沈怀瑾 | 星期一 1-2 节，1-16 周 | 教二2304
全球史导论 | 01班 | 温若水 | 星期一 7-8 节，1-16 周 | 教二2110
城市史专题 | 01班 | 顾之遥 | 星期二 3-4 节，1-16 周 | 教三3101
博物馆学概论 | 01班 | 叶青 | 星期三 7-8 节，1-16 周 | 立德楼0603
史料研读 | 01班 | 沈怀瑾 | 星期四 3-4 节，1-16 周，双周 | 教二2304
学年论文 | 03班 | 陆鸣 | 星期四 9-10 节，1-16 周 | 人文楼0512
全球史导论 | 01班 | 温若水 | 星期五 5-6 节，1-16 周，双周 | 教二2110
"""
WHEN = re.compile(r"星期(.) (\d+)-(\d+) 节，((\d+)-(\d+) 周(?:，([单双])周)?)")
BLOCKS = ("08:00", "10:00", "12:00", "14:00", "16:00", "18:00", "19:40")
"""第 1、3、5……节几点开始，后面一节紧接着，每节 45 分钟。"""

# 课程 | 要交什么 | 几天以后截止 | 做完了没有
HOMEWORK = """
博物馆学概论 | 展览评述 | -2 | 做完了
史料研读 | 读书报告，三千字 | 1 |
城市史专题 | 街区走访的笔记 | 4 |
全球史导论 | 期末论文 | 11 |
"""

NO_LOGIN = "演示里不用登录。想接着看，重新运行 ruc-score web --demo"


@contextlib.contextmanager
def demo_monitor() -> Iterator[Monitor]:
    with tempfile.TemporaryDirectory(prefix="ruc-score-demo-") as folder:
        config = Config(home=Path(folder), key=generate_key())
        config.monitor = MonitorConfig(active_hours="00:00-24:00")
        monitor = Monitor(config, attended=True)
        state = _initial_state()
        monitor.store.save(state)
        notebook_store(config).save(_notebook(state.owner))
        monitor.login = DemoLogin(config, monitor.store, DemoClient(state.session))
        yield monitor


def demo_traffic() -> Usage:
    today = datetime.now(CHINA)
    month = (today.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0)
    return Usage(36.2 * GB, 0, 63.8 * GB, month.timestamp(), "每月免费 100 GB")


class DemoLogin(LoginService):
    def __init__(self, config: Config, store: StateStore, client: RucClient) -> None:
        super().__init__(config, store)
        self._client = client

    def client(self, state: State | None = None) -> RucClient:
        return self._client

    def adopt_exported(self) -> bool:
        return False

    def start_wechat(self, *, switch: bool = False) -> PendingWeChat:
        raise LoginFailed(NO_LOGIN)

    def start_password(self, *, switch: bool = False) -> PendingPassword:
        raise LoginFailed(NO_LOGIN)


class DemoClient(RucClient):
    def __init__(self, session: Session | None) -> None:
        super().__init__(session)
        self.courses = center = DemoCenter(self.jw)
        self.timetables = DemoTimetables(self.jw, center)
        self._released = 0
        self._checks = 0

    def ensure(self, *, probe: bool = True) -> None:
        time.sleep(0.8 if probe else 0.2)  # 让界面上的"正在检查"看得见

    def export(self) -> Session:
        return self.session

    def fetch(self, *, rank: bool = True, minor: bool = False, graduate: bool = False) -> Snapshot:
        self._released += self._checks > 0  # 启动后的第一次检查没有新成绩
        self._checks += 1
        return _snapshot(self._released)


class DemoCenter(CourseCenter):
    """虚构的选课中心，行为和学校的一样：先看名额，有了再提交。"""

    def __init__(self, jw: JwClient) -> None:
        super().__init__(jw)
        self._opened = 0.0
        self._selected: set[str] = set()

    def rounds(self) -> list[Round]:
        semester, opens, closes = (
            "2026-2027学年春季学期",
            _days_ago(1, "14:00"),
            _days_ago(-2, "17:00"),
        )
        return [Round("demo", "", "", "本科生选课", "先到先得", semester, opens, closes)]

    def enter(self, round: Round) -> Door:
        return Door(round, {})

    def categories(self, round: Round) -> list[Category]:
        return [Category(name, name) for name in _classes()]

    def sections(self, door: Door, category: Category, *, fresh: bool = False) -> Listing:
        self._opened = self._opened or time.time()
        return Listing(door, category, tuple(map(self._section, _classes()[category.code])))

    def lessons(self) -> list[Lesson]:
        """选上的班什么时候上课。"""
        found = []
        for line in (line for lines in _classes().values() for line in lines):
            name, title, teacher, _, when, place, *_ = line.split(" | ")
            if f"{name}/{title}" in self._selected:
                found.append(_lesson(name, title, teacher, when, place))
        return found

    def _section(self, line: str) -> Section:
        name, title, teacher, credit, when, place, capacity, count = line.split(" | ")
        id, (taken, _, delay) = f"{name}/{title}", count.partition("+")
        freed = bool(delay) and time.time() - self._opened >= int(delay)
        return Section(
            id=id,
            course=name,
            name=name,
            title=title,
            teacher=teacher,
            credit=float(credit),
            times=(when,),
            place=place,
            campus="中关村校区",
            capacity=int(capacity),
            taken=int(taken) - freed + (id in self._selected),
            chosen=name in self._selected,
            clashing=name == "西方史学名著选读",
        )

    def has(self, round: Round, section: Section) -> bool:
        return section.id in self._selected

    def clash(self, listing: Listing, section: Section) -> str:
        return "学术英语写作" if section.clashing else ""

    def remark(self, listing: Listing, section: Section) -> str:
        return "建议先修过统计学基础" if section.name == "数字人文方法" else ""

    def select(self, listing: Listing, section: Section) -> None:
        self._selected |= {section.id, section.name}


class DemoTimetables(Timetables):
    """虚构的课表。不管哪天看，都是第 16 周；下学期的课表上，是刚刚选上的课。"""

    def __init__(self, jw: JwClient, center: DemoCenter) -> None:
        super().__init__(jw)
        self._center = center

    def semesters(self) -> list[Semester]:
        return [
            Semester("2026-2027-1", "2026-2027学年秋季学期", current=True),
            Semester("2026-2027-2", "2026-2027学年春季学期"),
        ]

    def read(self, semester: Semester) -> Timetable:
        today = datetime.now(CHINA).date()
        monday = today - timedelta(days=today.weekday() + (15 if semester.current else -10) * 7)
        lines = LESSONS.strip().splitlines()
        return Timetable(
            semester,
            periods=tuple(
                Period(first, first + 1, _clock(first), _clock(first + 1, 45))
                for first in range(1, 2 * len(BLOCKS), 2)
            ),
            lessons=tuple(
                [_lesson(*line.split(" | ")) for line in lines]
                if semester.current
                else self._center.lessons()
            ),
            days=tuple(
                Day((monday + timedelta(days=day)).isoformat(), day // 7 + 1, _remark(day // 7 + 1))
                for day in range(18 * 7)
            ),
        )


def _remark(week: int) -> str:
    return "考试周" if week > 16 else ""


def _lesson(name: str, title: str, teacher: str, when: str, place: str) -> Lesson:
    ((day, first, last, span, start, end, parity),) = WHEN.findall(when)
    weeks = range(int(start), int(end) + 1)
    return Lesson(
        name=name,
        day=WEEKDAYS.index(day) + 1,
        first=int(first),
        last=int(last),
        starts=_clock(int(first)),
        ends=_clock(int(last), 45),
        weeks=tuple(week for week in weeks if not parity or week % 2 == (parity == "单")),
        span=span,
        title=title,
        teacher=teacher,
        place=place,
        campus="中关村校区",
    )


def _clock(period: int, minutes: int = 0) -> str:
    """第几节开始以后，再过几分钟是几点。"""
    hour, minute = map(int, BLOCKS[(period - 1) // 2].split(":"))
    at = hour * 60 + minute + 45 * ((period - 1) % 2) + minutes
    return f"{at // 60:02}:{at % 60:02}"


def _notebook(owner: str) -> Notebook:
    notebook = Notebook()
    for line in HOMEWORK.strip().splitlines():
        course, what, days, done = (part.strip() for part in line.split("|"))
        item = Homework(str(len(notebook.items)), course, what, owner=owner, done=bool(done))
        item.set_due(_days_ago(-int(days), "23:59"), time.time())
        notebook.items.append(item)
    return notebook


def _classes() -> dict[str, list[str]]:
    groups = [group.splitlines() for group in CLASSES.strip().removeprefix("# ").split("\n# ")]
    return {name: lines for name, *lines in groups}


def _snapshot(released: int) -> Snapshot:
    courses = _courses(released)
    return Snapshot(
        fetched_at=time.time(),
        student=Student("2024200000", "林知夏", "历史学院", "历史学", "2024"),
        courses=tuple(courses),
        rank=Rank(major=str(max(9 - released, 6)), group="3"),
    )


def _courses(released: int) -> list[Course]:
    courses: list[Course] = []
    semester = ""
    hidden = 0
    for line in TRANSCRIPT.strip().splitlines():
        if line.startswith("#"):
            semester = line[2:]
            continue
        name, teacher, category, credit, score, usual, final = (p.strip() for p in line.split("|"))
        if score.endswith("*"):
            hidden += 1
            score = score[:-1] if hidden <= released else ""
        items = {"平时": usual, "期末": final if score else ""}
        courses.append(
            Course(
                id=str(len(courses)),
                name=name,
                semester=semester,
                teacher=teacher,
                category=category,
                credit=float(credit),
                score=score,
                point=point(score),
                items={label: value for label, value in items.items() if value},
            )
        )
    return courses


def _initial_state() -> State:
    """编一点历史，好让动态列表不是空的。"""
    snapshot = _snapshot(0)
    by_name = {course.name: course for course in snapshot.courses}
    latest, regraded = by_name["城市史专题"], by_name["第二外语（德语二）"]
    before = summarize(course for course in snapshot.courses if course is not latest).gpa
    earlier = [replace(c, score="82", point=3.0) if c is regraded else c for c in snapshot.courses]
    history = [
        HistoryEntry(
            _days_ago(160, "10:26"),
            [
                Change(
                    "changed",
                    regraded,
                    (FieldChange("最终成绩", "82", "85"), FieldChange("绩点", "3.0", "3.3")),
                )
            ],
            summarize(course for course in earlier if course is not by_name["城市史专题"]).gpa,
            before,
        ),
        HistoryEntry(_days_ago(2, "16:42"), [Change("new", latest)], before, snapshot.gpa),
    ]
    login_at = _days_ago(3, "09:15")
    session = Session(username="2024200000", name="林知夏", method="wechat", login_at=login_at)
    return State(
        session=session,
        owner=session.username,
        snapshot=snapshot,
        history=history,
        seen_at=time.time(),
    )


def _days_ago(days: int, clock: str) -> float:
    day = datetime.now(CHINA) - timedelta(days=days)
    hour, minute = map(int, clock.split(":"))
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
