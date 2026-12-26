"""命令行入口。"""

from __future__ import annotations

import contextlib
import logging
import os
import platform
import signal
import sys
import tempfile
from datetime import datetime
from pathlib import Path

import click
import segno
from rich.console import Console
from rich.logging import RichHandler
from rich.markup import escape
from rich.table import Table

from ruc_score import __version__, autostart, logs, messages
from ruc_score.client import Session, campus
from ruc_score.config import Config, default_home, load_config
from ruc_score.errors import ConfigError, LoginRequired, RucScoreError
from ruc_score.export import to_csv, to_json
from ruc_score.grading import format_point, letter, summarize
from ruc_score.login import LoginService, PendingWeChat
from ruc_score.mobile import mobile
from ruc_score.models import CHINA, Course, Snapshot
from ruc_score.monitor import Monitor, Result, Status
from ruc_score.notify import CHANNELS, Notifier
from ruc_score.remote.place import Place, insist_here, runs_on
from ruc_score.storage import State, Vault, export_session, generate_key

log = logging.getLogger(__name__)
console = Console(highlight=False)
errors = Console(highlight=False, stderr=True)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="ruc-score")
@click.option("-v", "--verbose", is_flag=True, help="输出调试日志。")
def cli(verbose: bool) -> None:
    """人大成绩监控：出分即时通知，自带本地成绩面板。

    第一次使用：先运行 login 登录，再运行 web 打开面板。
    """
    if sys.stderr is None:  # 开机自启的后台进程没有终端
        handler = logs.to_file(default_home(os.environ))
    else:
        handler = RichHandler(console=console, show_path=False, show_level=verbose)
    logs.configure(handler, logging.DEBUG if verbose else logging.INFO)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows 重定向输出时默认不是 UTF-8
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        cli.main(standalone_mode=False)
    except RucScoreError as exc:
        if sys.stderr is None:
            log.error("%s", exc)
        errors.print(f"[red]{escape(str(exc))}[/red]")
        sys.exit(exc.exit_code)
    except click.ClickException as exc:
        exc.show()
        sys.exit(exc.exit_code)
    except (click.Abort, KeyboardInterrupt):
        console.print("已取消")
        sys.exit(130)


# ---- 登录 ----


@cli.command()
@click.option("--password", "method", flag_value="password", help="用学工号、密码和验证码登录。")
@click.option("--token", "method", flag_value="token", help="粘贴浏览器里的教务 token。")
@click.option("--switch", is_flag=True, help="换一个账号，会清空现有记录。")
@click.option("--timeout", default=180, show_default=True, help="等待微信确认的秒数。")
def login(method: str | None, switch: bool, timeout: int) -> None:
    """登录教务系统，默认用微信扫码。"""
    config = load_config()
    service = LoginService(config, config.store())
    if method == "password":
        session = _login_password(service, switch)
    elif method == "token":
        console.print(
            "在浏览器里登录教务系统后，按 F12 打开控制台，运行下面这行，再把结果粘贴到这里：\n"
            "  [bold]copy(localStorage.qzdatasoft)[/bold]"
        )
        session = service.use_token(click.prompt("token", hide_input=True), switch=switch)
    else:
        with console.status("正在获取二维码"):
            pending = service.start_wechat(switch=switch)
        show_qrcode(pending)
        with console.status("等待确认") as status:
            session = pending.wait(
                timeout, on_tick=lambda left: status.update(f"等待确认，还剩 {left:.0f} 秒")
            )
    console.print(f"[green]登录成功[/green]：{escape(session.name)}（{session.username}）")
    console.print(
        "接下来可以运行 [bold]ruc-score web[/bold] 打开面板，或 ruc-score check 查一次成绩"
    )


def show_qrcode(pending: PendingWeChat) -> None:
    """在终端里画出二维码。内容自己重新编码，比官网那张图小一圈，窄终端也放得下。"""
    code = segno.make(pending.link, error="l", micro=False)
    width = code.symbol_size(border=2)[0]
    if console.is_terminal and console.width < width:
        path = Path(tempfile.mkdtemp(prefix="ruc-score-")) / "login.png"
        path.write_bytes(pending.image)
        console.print(f"终端太窄，画不下二维码，图片已存到 {path}")
        click.launch(str(path))
    else:
        console.print(render_qrcode(code), no_wrap=True, crop=False, overflow="ignore")
    console.print("用微信扫码，或者把这个链接发到微信里点开：")
    console.print(pending.link, soft_wrap=True, style="dim")


def render_qrcode(code: segno.QRCode) -> str:
    """一个字符表示上下两个模块；固定黑白配色，深色和浅色终端都能扫。"""
    rows = [list(row) for row in code.matrix_iter(border=2)]
    if len(rows) % 2:
        rows.append([0] * len(rows[0]))
    lines = []
    for top, bottom in zip(rows[::2], rows[1::2], strict=True):
        cells = (" ▄▀█"[2 * (not a) + (not b)] for a, b in zip(top, bottom, strict=True))
        lines.append("[white on black]" + "".join(cells) + "[/]")
    return "\n".join(lines)


def _login_password(service: LoginService, switch: bool) -> Session:
    pending = service.start_password(switch=switch)
    saved = pending.saved
    if saved and not click.confirm(f"用保存的密码登录 {saved.username}？", default=True):
        saved = None
    if not saved:
        username = click.prompt("学工号")
        password = click.prompt("密码", hide_input=True)
        remember = click.confirm("记住密码，以后只填验证码？能登录这台电脑的人可以解开它")
    captcha = ""
    if pending.needs_captcha:
        path = Path(tempfile.mkdtemp(prefix="ruc-score-")) / "captcha.jpg"
        path.write_bytes(pending.captcha())
        click.launch(str(path))
        captcha = click.prompt(f"验证码（图片已打开，路径 {path}）")
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    if saved:
        return pending.submit_saved(captcha)
    return pending.submit(username, password, captcha, remember=remember)


@cli.command()
def logout() -> None:
    """退出登录，保存的密码也一起删掉。成绩记录保留。"""
    config = load_config()
    LoginService(config, config.store()).logout()
    console.print("已退出登录，成绩记录还在")


# ---- 监控 ----


@cli.command()
@click.option("--ci", is_flag=True, help="GitHub Actions 模式：日志不含成绩，登录失效时推送链接。")
def check(ci: bool) -> None:
    """查一次成绩，有变动就通知。"""
    config = load_config()
    if ci:
        _check_ci(config)
        return
    result = Monitor(config).check()
    _print_result(result)
    if not result.ok:
        sys.exit(LoginRequired.exit_code if result.status is Status.LOGIN_REQUIRED else 4)


def _check_ci(config: Config) -> None:
    """定时任务里，临时性故障不应该让工作流失败，否则 GitHub 每次都会发邮件。"""
    if not config.key:
        print("::notice::还没有配置 RUC_SCORE_KEY，跳过。配置方法见 docs/github-actions.md")
        return
    if not config.notify:
        raise ConfigError("没有配置任何通知渠道，查到成绩也无处可发")

    def on_prompt(pending: PendingWeChat) -> None:
        print(render_plain(segno.make(pending.link, error="l", micro=False)))

    # 手动运行说明本人就在旁边：可以直接扫日志里的二维码，也允许立刻再推送一次登录链接
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    monitor = Monitor(config, on_login_prompt=on_prompt if manual else None)
    if monitor.login.adopt_exported():
        print("已采用 RUC_SCORE_SESSION 中的登录状态")
    if manual:
        with monitor.store.update() as state:
            state.login_prompted_at = None
    if manual or config.monitor.is_active(monitor.now()):
        result = monitor.check(prompt=True, force=manual)
    else:
        result = monitor.keep_alive()
    if result.ok:
        print(result.message)
    else:
        print(f"::warning::{result.message}")


def render_plain(code: segno.QRCode) -> str:
    """不带颜色的二维码，给 Actions 日志用（深色背景）。"""
    return "\n".join(
        "".join("  " if dark else "██" for dark in row) for row in code.matrix_iter(border=2)
    )


@cli.command()
def watch() -> None:
    """在前台持续监控，适合服务器和 Docker。"""
    config = load_config()
    if not config.notify:
        console.print("[yellow]没有配置通知渠道，变动只会显示在这里[/yellow]")
    monitor = Monitor(config, on_login_prompt=show_qrcode)
    monitor.store.load()  # 密钥不对之类的问题，开始之前就要报出来
    monitor.login.adopt_exported()
    console.print(f"开始监控，每 {config.monitor.interval_minutes:g} 分钟检查一次，按 Ctrl+C 停止")

    _exit_cleanly_on_sigterm()
    with contextlib.suppress(KeyboardInterrupt):
        monitor.watch(lambda result: _print_result(result, f"，下次检查 {clock(monitor.next_at)}"))
    console.print("监控已停止")


def _print_result(result: Result, suffix: str = "") -> None:
    color = "green" if result.ok else "yellow"
    console.print(f"[{color}]{escape(result.message)}[/{color}]{suffix}")
    for change in result.changes:
        for line in messages.describe_change(change):
            console.print(escape(line))


# ---- 查看 ----


@cli.command()
@click.option("--semester", "-s", help="只看名称中包含这段文字的学期。")
@click.option("--json", "as_json", is_flag=True, help="输出 JSON。")
def show(semester: str | None, as_json: bool) -> None:
    """显示已保存的成绩单，不访问网络。"""
    snapshot = _snapshot(load_config())
    if as_json:
        print(to_json(snapshot).decode())
        return
    groups: dict[str, list[Course]] = {}
    for course in snapshot.courses:
        if not semester or semester in course.semester:
            groups.setdefault(course.semester or "未知学期", []).append(course)
    if not groups:
        raise click.ClickException(f"没有找到包含“{semester}”的学期")
    for name, courses in groups.items():
        console.print(_grade_table(name, courses))
    parts = [f"总绩点 {snapshot.gpa:.3f}"] if snapshot.gpa is not None else []
    totals = summarize(snapshot.counted)
    if totals.average is not None:
        parts.append(f"加权平均分 {totals.average:.2f}")
    parts.append(f"学分 {totals.credits:g}")
    if snapshot.rank and snapshot.rank.major:
        parts.append(f"专业排名 {snapshot.rank.major}")
    console.print("  ".join(parts), style="bold")
    console.print(f"更新于 {clock(snapshot.fetched_at, date=True)}", style="dim")


def _grade_table(name: str, courses: list[Course]) -> Table:
    table = Table(title=name, title_justify="left", title_style="bold", header_style="dim")
    table.add_column("课程", overflow="fold")
    for label in ("学分", "成绩", "等级", "绩点"):
        table.add_column(label, justify="right")
    table.add_column("分项", style="dim", overflow="fold")
    for course in courses:
        table.add_row(
            escape(course.name),
            "" if course.credit is None else f"{course.credit:g}",
            f"[bold]{escape(course.score)}[/bold]" if course.score else "[dim]未公布[/dim]",
            letter(course.score),
            format_point(course.point),
            escape("  ".join(f"{k} {v}" for k, v in course.items.items())),
        )
    return table


@cli.command()
@click.argument("target", type=click.Path(dir_okay=False, path_type=Path))
def export(target: Path) -> None:
    """把成绩单导出为 .csv 或 .json 文件。"""
    snapshot = _snapshot(load_config())
    if target.suffix == ".json":
        target.write_bytes(to_json(snapshot))
    elif target.suffix == ".csv":
        target.write_bytes(to_csv(snapshot))
    else:
        raise click.ClickException("文件名要以 .csv 或 .json 结尾")
    console.print(f"已导出 {len(snapshot.courses)} 门课程到 {target}")


@cli.command()
def status() -> None:
    """查看登录状态和监控状态，不访问网络。"""
    config = load_config()
    state = config.store().load()
    table = Table.grid(padding=(0, 2))
    table.add_column(no_wrap=True)
    table.add_column(overflow="fold")
    for label, value in _status_rows(config, state):
        table.add_row(f"[dim]{label}[/dim]", escape(value))
    console.print(table)


def _status_rows(config: Config, state: State) -> list[tuple[str, str]]:
    session = state.session
    rows = [("账号", f"{session.name}（{session.username}）" if session else "未登录")]
    if session:
        rows.append(("登录于", clock(session.login_at, date=True)))
        rows.append(("最近续期", clock(session.renewed_at, date=True)))
        if session.token_expires_at:
            rows.append(("教务 token 到期", clock(session.token_expires_at, date=True)))
        if session.cas_expires_at:
            rows.append(("自动登录到期", clock(session.cas_expires_at, date=True)))
        if state.credentials:
            rows.append(("密码", "已保存，重新登录只用填验证码"))
    checked = clock(state.last_success_at, date=True) if state.last_success_at else "从未"
    rows.append(("最近成功查分", checked))
    if state.last_error:
        rows.append(("最近的问题", state.last_error))
    if host := runs_on(config.home):
        rows.insert(0, ("运行在", f"服务器 {host}，以下是最近一次从那里抄来的"))
    channels = "、".join(CHANNELS[c["type"]].label for c in config.notify if c["type"] in CHANNELS)
    rows.append(("通知渠道", channels or "未配置"))
    rows.append(("数据目录", str(config.home)))
    return rows


@cli.command()
def traffic() -> None:
    """看看校园网还剩多少流量，电脑要连着校园网。"""
    usage = campus.traffic()
    left = "不限" if usage.left == float("inf") else f"还剩 {campus.size(usage.left)}"
    console.print("，".join(filter(None, [f"可用流量{left}", usage.paid])))
    console.print(usage.spent)
    if usage.plan:
        console.print(escape(usage.plan), style="dim")


# ---- 面板 ----

cli.add_command(mobile)


@cli.command()
@click.option("--host", help="监听地址，默认只允许本机访问。")
@click.option("--port", type=int, help="端口，默认 8765。")
@click.option("--no-browser", is_flag=True, help="启动后不自动打开浏览器。")
@click.option("--demo", is_flag=True, help="用虚构数据体验面板，不需要登录。")
@click.option("--stop", is_flag=True, help="让正在后台运行的面板退出。")
def web(host: str | None, port: int | None, no_browser: bool, demo: bool, stop: bool) -> None:
    """打开网页面板，并在后台持续监控。"""
    from ruc_score import web as panel

    config = load_config()
    config.web.host = host or config.web.host
    # 演示另用一个端口，免得和正在运行的面板撞上
    config.web.port = port or (8766 if demo else config.web.port)
    if stop:
        console.print("已停止" if panel.stop(config) else "没有正在运行的面板")
        _mention_server(config)
    else:
        _exit_cleanly_on_sigterm()
        panel.serve(config, open_browser=not no_browser, demo=demo)


@cli.command()
@click.option("--hidden", is_flag=True, help="先不打开窗口，只在后台运行。")
@click.option("--demo", is_flag=True, help="用虚构的数据演示，不需要登录。")
def app(hidden: bool, demo: bool) -> None:
    """打开桌面版，目前只有 Windows 能用。"""
    from ruc_score import desktop

    with desktop.explaining():
        desktop.run(load_config(), hidden=hidden, demo=demo)


@cli.command("autostart")
@click.option("--off", is_flag=True, help="取消开机自启，并停止后台面板。")
def autostart_command(off: bool) -> None:
    """开机自启：登录系统后，面板自动在后台运行。"""
    from ruc_score import web as panel

    config = load_config()
    if off:
        existed = autostart.disable()
        panel.stop(config)
        console.print("已取消开机自启" if existed else "没有开启过开机自启")
        _mention_server(config)
        return
    panel.stop(config)  # 换成新启动的这一个，升级之后重新运行本命令即可生效
    autostart.enable(config.home / logs.FILE)
    if not panel.wait_until_running(config):
        raise ConfigError(f"已设为开机自启，但面板没能启动，原因见 {_where_is_the_log(config)}")
    console.print("[green]已开启[/green]：面板正在后台运行，以后开机也会自动启动")
    console.print("打开面板用 [bold]ruc-score web[/bold]，取消用 ruc-score autostart --off")
    if not config.notify:
        console.print("[yellow]还没有设置通知渠道，出分时不会提醒，请在面板的设置里添加[/yellow]")


def _mention_server(config: Config) -> None:
    place = Place.load(config.home)
    if place and place.phase == "there":
        console.print(
            "查分和选课放在服务器上，不受影响。要停下来，请在面板的「设置」里搬回这台电脑"
        )
    elif place and place.away:
        console.print("[yellow]正搬到一半，两边可能都没有在运行[/yellow]，重新打开面板会接着搬")


def _where_is_the_log(config: Config) -> str:
    if platform.system() == "Linux":
        return "journalctl --user -u ruc-score"
    return str(config.home / logs.FILE)


# ---- 通知 ----


@cli.command("test-notify")
def test_notify() -> None:
    """向所有已配置的渠道发一条测试通知。"""
    config = load_config()
    notifier = Notifier(config.notify, config.privacy.detail)
    if not notifier:
        raise ConfigError(f"还没有配置通知渠道，请编辑 {config.path} 或在网页面板里添加")
    failed = False
    for item in notifier.send(messages.test_message()).values():
        failed |= not item.ok
        if item.ok:
            console.print(f"[green]已发送[/green] {item.channel}")
        else:
            console.print(f"[red]{escape(item.error)}[/red]")
    if failed:
        sys.exit(1)


# ---- 云端 ----


@cli.command()
def keygen() -> None:
    """生成一个加密密钥，用作 RUC_SCORE_KEY。"""
    print(generate_key())


@cli.command("export-session")
@click.option("--key", envvar="RUC_SCORE_KEY", help="云端使用的 RUC_SCORE_KEY。")
def export_session_command(key: str | None) -> None:
    """导出加密后的登录状态，用作 GitHub Secret RUC_SCORE_SESSION。"""
    config = load_config()
    insist_here(config.home)
    state = config.store().load()
    if state.session is None:
        raise LoginRequired("还没有登录，请先运行 `ruc-score login`")
    key = key or click.prompt("云端的 RUC_SCORE_KEY", hide_input=True, err=True)
    print(export_session(Vault(key), state.session, state.owner))


# ---- 诊断 ----


@cli.command()
def doctor() -> None:
    """逐项检查网络、学校接口、登录状态和配置，排查问题时先运行它。"""
    from ruc_score.doctor import about, run

    marks = {
        "ok": "[green]正常[/green]",
        "todo": "[yellow]待办[/yellow]",
        "failed": "[red]失败[/red]",
    }
    console.print(about("命令行"))
    failed = False
    for name, outcome in run(load_config()):
        failed |= outcome.level == "failed"
        console.print(f"{marks[outcome.level]} {name}：{escape(outcome.detail)}", soft_wrap=True)
    if failed:
        sys.exit(1)


# ---- 公用 ----


def _exit_cleanly_on_sigterm() -> None:
    """让 docker stop 和 systemctl stop 与按 Ctrl+C 一样。容器里的主进程默认会无视这个信号。"""
    signal.signal(signal.SIGTERM, signal.default_int_handler)


def _snapshot(config: Config) -> Snapshot:
    snapshot = config.store().load().snapshot
    if snapshot is None:
        raise click.ClickException(
            "还没有成绩记录，请先运行 `ruc-score login` 和 `ruc-score check`"
        )
    return snapshot


def clock(at: float, *, date: bool = False) -> str:
    text = "%Y-%m-%d %H:%M" if date else "%H:%M"
    return datetime.fromtimestamp(at, CHINA).strftime(text)
