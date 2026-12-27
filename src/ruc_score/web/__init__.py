"""本地网页面板：查看成绩、登录、设置通知，并在后台持续监控。"""

from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import secrets
import socket
import sys
import time
import webbrowser
from collections.abc import Callable, Iterator
from ctypes import wintypes
from pathlib import Path
from threading import Event, Thread
from typing import Any

import requests
from flask import Flask
from waitress.server import create_server

from ruc_score.config import Config
from ruc_score.errors import ConfigError
from ruc_score.monitor import Monitor
from ruc_score.remote.outbox import Outbox
from ruc_score.storage import delete, write_private
from ruc_score.web.app import COOKIE, HEADER, LOCAL_HOSTS, create_app
from ruc_score.web.demo import demo_monitor, demo_traffic
from ruc_score.web.mobile import MobileGate
from ruc_score.web.panel import Panel, Shell

RECORD = "panel.json"
"""正在运行的面板把地址记在数据目录里，别的命令靠它找到面板。"""

log = logging.getLogger(__name__)


def serve(config: Config, *, open_browser: bool = True, demo: bool = False) -> None:
    running = None if demo else _running(config)
    if running:  # 开机自启的那个可能已经在后台了，打开它就行，不用再起一个
        _announce("面板已经在运行：%s", running["url"], token_for(config), open_browser)
        return
    with hosting(config, demo=demo) as (url, panel):
        _announce("面板地址：%s（按 Ctrl+C 停止）", url, panel.token, open_browser)
        wait(panel)
    log.info("面板已停止")


@contextlib.contextmanager
def hosting(
    config: Config,
    *,
    demo: bool = False,
    shell: Shell | None = None,
    at: Path | None = None,
    outbox: Outbox | None = None,
) -> Iterator[tuple[str, Panel]]:
    """启动面板和监控，给出面板的地址；离开时把它们停掉。

    ``at`` 和 ``outbox`` 是在服务器上替本人的电脑运行时用的：主面板只听一个套接字文件，
    能打开这个文件的只有同一个用户，所以也不用口令。
    """
    source = demo_monitor() if demo else contextlib.nullcontext(Monitor(config, attended=True))
    with source as monitor:
        monitor.login.adopt_exported()
        token = config.web.token if demo or at else token_for(config)
        panel = Panel(monitor, token=token, demo=demo, shell=shell, outbox=outbox)
        if demo and panel.meter:
            panel.meter.usage = demo_traffic()
        app = create_app(panel)
        server: Any
        if at:
            server = create_server(app, unix_socket=str(at), unix_socket_perms="600", threads=8)
            url = ""
        else:
            server = _listen(app, config)
            url = _url(config.web.host, server.effective_port)
        record = config.home / RECORD
        # 页面开着的时候连接不断，服务器自己的循环停不下来，所以让它在后台线程里跑
        Thread(target=server.run, name="web", daemon=True).start()
        try:
            # 在第一轮查分、作业和流量检查前恢复手机订阅，避免重启期间漏掉提醒。
            if not demo and not panel.away:
                _mobile_listener(panel)
            panel.start()
            if url and not demo:
                about = {"url": url, "id": panel.id, "pid": os.getpid()}
                write_private(record, json.dumps(about).encode())
            yield url, panel
        except KeyboardInterrupt:  # 按了 Ctrl+C，或者被 systemd 停掉，都算正常退出
            pass
        finally:
            panel.stop(60 if at else 3)  # 服务器上没有人等着，正在查分或者选课就让它做完
            if url and not demo:
                delete(record)
            # 套接字要在服务器自己的线程里关。这时可能还有回复没收尾，它再报错也没有意义
            logging.getLogger("waitress").disabled = True
            with contextlib.suppress(OSError):
                server.trigger.pull_trigger(server.close)


def wait(panel: Panel) -> None:
    """一直等到有人让面板退出。"""
    while not panel.leaving.wait(0.5):  # Windows 上不带超时的等待收不到 Ctrl+C
        pass


def stop(config: Config) -> bool:
    """让后台面板退出；没有在运行时返回 ``False``。"""
    running = _running(config)
    if not running:
        return False
    with _watching(running.get("pid")) as exited:
        headers, cookies = {HEADER: "1"}, {COOKIE: token_for(config)}
        try:
            with _direct() as http:
                url = f"{running['url']}/api/quit"
                reply = http.post(url, headers=headers, cookies=cookies, timeout=5)
        except requests.RequestException as exc:
            raise ConfigError(f"无法让面板退出（{type(exc).__name__}）") from None
        if not reply.ok:
            raise ConfigError(f"面板拒绝退出：{reply.json().get('error', reply.status_code)}")
        deadline = time.monotonic() + 15
        while _alive(running) or not exited():
            if time.monotonic() > deadline:
                raise ConfigError("面板没有按时退出，请在任务管理器里结束它")
            time.sleep(0.2)
    return True


def wait_until_running(config: Config, timeout: float = 20) -> bool:
    """等后台的面板启动好；启动失败时返回 ``False``。"""
    deadline = time.monotonic() + timeout
    while not _running(config):
        if time.monotonic() > deadline:
            return False
        time.sleep(0.2)
    return True


def _announce(message: str, url: str, token: str, open_browser: bool) -> None:
    log.info(message, url)
    if token:
        log.info("访问口令：%s", token)
    if open_browser:
        webbrowser.open(url)


def _listen(app: Flask, config: Config) -> Any:
    host, port = config.web.host, config.web.port
    # 只给本机用时，地址由程序自己打开，端口是多少无所谓；而 Windows 每次开机都可能把
    # 默认端口分给别的程序，不能因此就不监控了。设了口令的多半有反向代理指着固定的端口。
    flexible = host in LOCAL_HOSTS and not config.web.token
    bind = "127.0.0.1" if host == "localhost" else host
    try:
        listener = _bind(bind, port)
    except OSError as exc:
        if not flexible:
            raise ConfigError(
                f"无法监听端口 {port}（{exc.strerror}），可以用 --port 换一个"
            ) from None
        log.info("端口 %d 被占用，这次换一个空闲的", port)
        listener = _bind(bind, 0)
    return create_server(app, sockets=[listener], threads=8)


def _mobile_listener(panel: Panel) -> Any:
    return panel.phones.start()


def _start_phone(panel: Panel, gate: MobileGate) -> Any:
    app = create_app(panel, mobile=gate)
    listener = _bind("127.0.0.1", gate.settings.port)
    try:
        server = create_server(app, sockets=[listener], threads=4, max_request_body_size=256 * 1024)
    except Exception:
        listener.close()
        raise

    def run() -> None:
        try:
            server.run()
        finally:
            server.task_dispatcher.shutdown()

    Thread(target=run, name="mobile", daemon=True).start()
    return server


def _stop_phone(server: Any) -> None:
    # 在 Waitress 自己的线程里释放端口和代理的长连接，允许在设置中再次开启。
    stopped = Event()

    def finish() -> None:
        server.close()
        for channel in list(server.active_channels.values()):
            channel.close()
        stopped.set()

    with contextlib.suppress(OSError):
        server.trigger.pull_trigger(finish)
        stopped.wait(2)


def _bind(host: str, port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    try:
        if sys.platform == "win32":
            # 默认的做法允许两个程序同时监听一个端口，谁收到请求全凭运气
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:  # 重启时不用等上一个连接的端口过期
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
    except OSError:
        listener.close()
        raise
    return listener


def _url(host: str, port: int) -> str:
    reachable = "127.0.0.1" if host in {*LOCAL_HOSTS, "0.0.0.0"} else host  # noqa: S104
    return f"http://{reachable}:{port}"


def _running(config: Config) -> dict[str, Any] | None:
    """本人正在运行的面板。"""
    try:
        record: dict[str, Any] = json.loads((config.home / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if _alive(record) else None


def _alive(record: dict[str, Any]) -> bool:
    """记录可能过时了：面板意外退出后，同一个端口上也许已经是别人的程序。"""
    try:
        with _direct() as http:
            reply = http.get(f"{record['url']}/api/panel", timeout=1)
            return reply.text == str(record["id"])
    except requests.RequestException:
        return False


@contextlib.contextmanager
def _watching(pid: int | None) -> Iterator[Callable[[], bool]]:
    """盯着一个进程，看它是不是已经结束。

    面板答不上话之后，进程还要收一会儿尾。Windows 上，在它结束之前不能替换程序文件。
    """
    if sys.platform == "win32" and pid not in {None, os.getpid()}:
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = wintypes.HANDLE
        process = wintypes.HANDLE(kernel.OpenProcess(0x0010_0000, False, pid))  # SYNCHRONIZE
        try:
            yield lambda: not process or kernel.WaitForSingleObject(process, 0) == 0
        finally:
            kernel.CloseHandle(process)
    else:
        yield lambda: True


def _direct() -> requests.Session:
    """访问自己的面板，不走系统代理。"""
    session = requests.Session()
    session.trust_env = False
    return session


def token_for(config: Config) -> str:
    """访问口令，没设置就生成一个并记住。

    只在自己的 Windows 或 Mac 上用时可以没有。Linux 服务器常常多人共用，
    其他用户也能连上本机端口，所以和开放给其他设备时一样需要口令。
    """
    personal = config.web.host in LOCAL_HOSTS and sys.platform in {"win32", "darwin"}
    if config.web.token or personal:
        return config.web.token
    path = config.home / "web-token"
    if not path.exists():
        write_private(path, secrets.token_urlsafe(18).encode())
    return path.read_text(encoding="utf-8").strip()
