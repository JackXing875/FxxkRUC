"""``ruc-score doctor``：逐项检查，告诉用户到底是哪一环出了问题。

学校的网站时常调整。这里把程序依赖的每个假设单独验证一遍，
下次改版时一眼就能看出是登录页变了、接口搬了，还是仅仅网络不通。
"""

from __future__ import annotations

import platform
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal

from ruc_score import __version__
from ruc_score.client import RucClient
from ruc_score.client.jw import PATHS
from ruc_score.config import Config
from ruc_score.errors import RucScoreError
from ruc_score.login import LoginService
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


def run(config: Config) -> Iterator[tuple[str, Outcome]]:
    """按固定顺序给出结果。网络检查互不依赖，同时进行。"""
    yield "状态文件", _attempt(_state, config)  # 最先执行：首次运行时会在这里生成密钥
    checks: list[tuple[str, Callable[[Config], str]]] = [
        ("通知配置", _channels),
        ("统一身份认证登录页", _login_page),
        ("微信登录二维码", _wechat),
        ("教务系统接口地址", _api_paths),
        ("登录状态", _session),
    ]
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        pending = [(name, pool.submit(_attempt, check, config)) for name, check in checks]
        for name, future in pending:
            yield name, future.result()


def _attempt(check: Callable[[Config], str], config: Config) -> Outcome:
    try:
        return Outcome(check(config))
    except _Todo as exc:
        return Outcome(str(exc), "todo")
    except RucScoreError as exc:
        return Outcome(str(exc), "failed")


def _anonymous(config: Config) -> RucClient:
    return RucClient(cas_url=config.cas_url, jw_url=config.jw_url)


def _state(config: Config) -> str:
    state = config.store().load()
    count = len(state.snapshot.courses) if state.snapshot else 0
    return f"已记录 {count} 门课程，保存在 {config.state_path}"


def _channels(config: Config) -> str:
    names = "、".join(channel.label for channel in Notifier(config.notify).channels.values())
    if not names:
        raise _Todo("还没有通知渠道，出分时不会收到通知")
    return names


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


def _session(config: Config) -> str:
    service = LoginService(config, config.store())
    service.adopt_exported()
    state = service.store.load()
    if state.session is None:
        raise _Todo("还没有登录")
    client = service.client(state)
    client.ensure()
    with service.store.update() as latest:
        if latest.session and latest.session.login_at == state.session.login_at:
            latest.session = client.export()
    return "有效"
