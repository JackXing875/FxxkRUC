"""演示模式：全部数据都是虚构的，但走的是真正的监控流程，每检查一次就"出"一门课。"""

from __future__ import annotations

import contextlib
import tempfile
import time
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from ruc_score.client import RucClient, Session
from ruc_score.config import Config, MonitorConfig
from ruc_score.diff import Change, FieldChange
from ruc_score.errors import LoginFailed
from ruc_score.grading import point, summarize
from ruc_score.login import LoginService, PendingPassword, PendingWeChat
from ruc_score.models import Course, Rank, Snapshot, Student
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

NO_LOGIN = "演示里不用登录。想接着看，重新运行 ruc-score web --demo"


@contextlib.contextmanager
def demo_monitor() -> Iterator[Monitor]:
    with tempfile.TemporaryDirectory(prefix="ruc-score-demo-") as folder:
        config = Config(home=Path(folder), key=generate_key())
        config.monitor = MonitorConfig(active_hours="00:00-24:00")
        monitor = Monitor(config, attended=True)
        state = _initial_state()
        monitor.store.save(state)
        monitor.login = DemoLogin(config, monitor.store, DemoClient(state.session))
        yield monitor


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
        self._released = 0
        self._checks = 0

    def ensure(self) -> None:
        time.sleep(0.8)  # 让界面上的"正在检查"看得见

    def export(self) -> Session:
        return self.session

    def fetch(self, *, rank: bool = True, minor: bool = False, graduate: bool = False) -> Snapshot:
        self._released += self._checks > 0  # 启动后的第一次检查没有新成绩
        self._checks += 1
        return _snapshot(self._released)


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
    day = datetime.now() - timedelta(days=days)
    hour, minute = map(int, clock.split(":"))
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
