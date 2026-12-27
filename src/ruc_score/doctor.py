"""``ruc-score doctor``：逐项检查，告诉用户到底是哪一环出了问题。

学校的网站时常调整。这里把程序依赖的每个假设单独验证一遍，
下次改版时一眼就能看出是登录页变了、接口搬了，还是仅仅网络不通。
"""

from __future__ import annotations

import platform
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Literal

from ruc_score import __version__
from ruc_score.client import CourseCenter, RucClient, Timetables
from ruc_score.client.jw import PATHS
from ruc_score.config import Config
from ruc_score.errors import Elsewhere, EnrollError, NotOpen, RucScoreError
from ruc_score.monitor import Monitor
from ruc_score.notify import Notifier


@dataclass(frozen=True)
class Outcome:
    detail: str
    level: Literal["ok", "todo", "failed"] = "ok"
    """``todo`` 表示没有出错，只是还缺一步设置。"""


class _Todo(Exception):
    """检查没有出错，只是还没设置。"""


def about(kind: str) -> str:
    """版本和系统。提 issue 时，先要知道的就是这些。"""
    system = f"{platform.system()} {platform.release()}"
    return f"RUC-Score {__version__} {kind}，Python {platform.python_version()}，{system}"


def run(config: Config, monitor: Monitor | None = None) -> Iterator[tuple[str, Outcome]]:
    """按固定顺序给出结果。网络检查互不依赖，同时进行。

    ``monitor`` 是正在运行的那个，要用登录态时向它借，免得和查分、选课抢着用。
    """
    yield "状态文件", _attempt(_state, config)  # 最先执行：首次运行时会在这里生成密钥
    checks: list[tuple[str, Callable[[Config], str]]] = [
        ("通知配置", lambda current: _channels(current, monitor)),
        ("统一身份认证登录页", _login_page),
        ("微信登录二维码", _wechat),
        ("教务系统接口地址", _api_paths),
    ]
    with ThreadPoolExecutor(max_workers=len(checks) + 1) as pool:
        account = pool.submit(_account, config, monitor)
        pending = [(name, pool.submit(_attempt, check, config)) for name, check in checks]
        for name, future in pending:
            yield name, future.result()
        yield from account.result()


def reach_school(config: Config) -> None:
    """不用登录就能看的几个页面，这台机器都打得开。打不开就抛出原因。"""
    _login_page(config)
    _api_paths(config)


def _account(config: Config, monitor: Monitor | None) -> list[tuple[str, Outcome]]:
    """要登录才能检查的，一项一项来。"""

    def lender(config: Config) -> Monitor:
        return monitor or Monitor(replace(config, notify=[]))

    session = _attempt(lambda config: _session(lender(config)), config)
    courses = timetable = Outcome("登录之后才能检查", "todo")
    if session.level == "ok":
        courses = _attempt(lambda config: _selection(lender(config)), config)
        timetable = _attempt(lambda config: _timetable(lender(config)), config)
    return [("登录状态", session), ("选课", courses), ("课表", timetable)]


def _attempt(check: Callable[[Config], str], config: Config) -> Outcome:
    try:
        return Outcome(check(config))
    except (_Todo, Elsewhere, NotOpen) as exc:
        return Outcome(str(exc), "todo")
    except RucScoreError as exc:
        return Outcome(str(exc), "failed")


def _anonymous(config: Config) -> RucClient:
    return RucClient(cas_url=config.cas_url, jw_url=config.jw_url)


def _state(config: Config) -> str:
    state = config.store().load()
    count = len(state.snapshot.courses) if state.snapshot else 0
    return f"已记录 {count} 门课程，保存在 {config.state_path}"


def _channels(config: Config, monitor: Monitor | None = None) -> str:
    names = [channel.label for channel in Notifier(config.notify).channels.values()]
    if monitor and (phones := monitor.phones("grades")):
        names.append(f"手机成绩提醒（{len(phones)} 台）")
    if not names:
        if monitor:
            raise _Todo("未开启成绩提醒，请检查电脑和手机的通知选择，或添加其他通知渠道")
        raise _Todo("还没有通知渠道，出分时不会收到通知")
    return "、".join(names)


def _login_page(config: Config) -> str:
    page = _anonymous(config).cas.open_login_page()
    parts = ["有验证码" if page.needs_captcha else "无验证码"]
    parts.append("密码由页面加密" if page.encrypts_password else "密码经 HTTPS 直接提交")
    return "，".join(parts)


def _wechat(config: Config) -> str:
    cas = _anonymous(config).cas
    cas.poll_wechat(cas.start_wechat())
    return "可以生成，状态查询正常"


def _api_paths(config: Config) -> str:
    table = _anonymous(config).jw.api_table()
    moved = [api for api, path in PATHS.items() if table.get(api) != path]
    if moved:
        names = "、".join(api.rpartition(".")[2] for api in moved)
        return f"有 {len(moved)} 个接口与内置地址不同（{names}），运行时会自动纠正"
    return f"{len(PATHS)} 个接口全部一致"


def _session(monitor: Monitor) -> str:
    monitor.login.adopt_exported()
    if monitor.store.load().session is None:
        raise _Todo("还没有登录")
    with monitor.borrow() as client:
        client.ensure()
    return "有效"


def _selection(monitor: Monitor) -> str:
    with monitor.borrow() as client:
        return client.signed_in(lambda: _read_everything(client.courses), probe=False)


def _read_everything(courses: CourseCenter) -> str:
    """自动选课要读的数据都读一遍，看看认不认得。只读，不提交。"""
    open_now = [round for round in courses.rounds() if round.enterable]
    if not open_now:
        return "现在没有能进入的选课"
    round = open_now[0]
    try:
        door = courses.enter(round)
        categories = courses.categories(round)
        for category in categories:
            listing = courses.sections(door, category)
            if listing.sections:
                break
        else:
            return f"能进入，{len(categories)} 类课里都没有班"
        section = listing.sections[0]
        courses.has(round, section)
        courses.clash(listing, section)
        courses.remark(listing, section)
    except EnrollError as exc:
        return str(exc)
    kind = "先到先得" if door.immediate else "要先报志愿"
    return f"{kind}，{len(categories)} 类课，{category.name}有 {len(listing.sections)} 个班"


def _timetable(monitor: Monitor) -> str:
    with monitor.borrow() as client:
        return client.signed_in(lambda: _read_timetable(client.timetables), probe=False)


def _read_timetable(timetables: Timetables) -> str:
    """结果会贴到 issue 里，只说有多少，不写是什么课。"""
    semester = next((one for one in timetables.semesters() if one.current), None)
    if semester is None:
        return "学校没有写现在是哪个学期"
    table = timetables.read(semester)
    weeks = len({day.week for day in table.days})
    calendar = f"校历有 {weeks} 周" if weeks else "没有读到校历"
    return f"{semester.name}，{len(table.lessons)} 条上课安排，{calendar}"
