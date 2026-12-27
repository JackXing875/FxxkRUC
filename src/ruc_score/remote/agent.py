"""在服务器上运行的这一头：``python -m ruc_score.remote.agent <命令>``。

本人的电脑通过 SSH 运行它，从标准输入给它一个 JSON，它在标准输出上写一行记号，再回答一个 JSON。
每条命令都可以重复运行，断在中间的话再来一次就好；连接断了，已经开始的也会做完。

可能有几台电脑连着同一台服务器，所以每条命令都带着 ``move`` 和 ``who``：要管的是哪一次
搬来的数据，以及是哪台电脑在说话。

目录 ``~/.local/share/ruc-score`` 里::

    cpython-…/      单独的 Python
    2.3.0-1a2b3c/   一个版本的程序和它的组件
    current         正在用的版本
    data/           登录状态、成绩记录、清单、设置和日志
"""

from __future__ import annotations

import contextlib
import errno
import http.client
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from ruc_score import __version__, doctor, logs, messages, web
from ruc_score.config import Config, load_config
from ruc_score.errors import RucScoreError
from ruc_score.mobile import forget_devices
from ruc_score.notify import desktop
from ruc_score.remote import MARK, carry
from ruc_score.remote.outbox import Outbox
from ruc_score.storage import write_private

if sys.platform != "win32":
    import fcntl

BASE = Path.home() / ".local/share/ruc-score"
DATA = BASE / "data"
CURRENT = BASE / "current"
MOVE = "move-id"
"""数据是哪一次搬来的。"""
TAKEN = "taken-by"
"""哪台电脑把它搬走了。在那以后，别的电脑不能又让它运行起来。"""
COMPUTERS = "computers"
"""哪几台电脑连着，每台一个空文件，时间是最近一次来的时候。删除时 ``remove.sh`` 要看它。"""
HELLO = "say-hello"
"""刚搬来，启动以后要从这里发一条通知，看看各个渠道收不收得到。"""
UNIT = "ruc-score.service"
START_SECONDS = 60
"""配置低的服务器，头一次启动要好一会儿。"""

Answer = dict[str, Any]

log = logging.getLogger(__name__)


def main() -> None:
    command = sys.argv[1]
    if command == "serve":
        serve()
        return
    try:
        order = json.loads(sys.stdin.buffer.read() or b"{}")
        with contextlib.nullcontext() if command == "school" else _alone():
            answer = COMMANDS[command](order)
    except Taken as exc:
        answer = {"error": str(exc), "taken": True}
    except RucScoreError as exc:
        answer = {"error": str(exc)}
    except OSError as exc:
        full = exc.errno in {errno.ENOSPC, errno.EDQUOT}
        answer = {"error": "服务器的硬盘满了" if full else f"服务器上读写文件出错：{exc}"}
    print(MARK)
    print(json.dumps(answer))


class Taken(RucScoreError):
    """已经由另一台电脑接手了。"""


ANOTHERS = "服务器上现在运行的，是从另一台电脑搬来的"


# ---- 常驻 ----


def serve() -> None:
    """由 systemd 启动，一直运行。只听一个套接字文件，别的用户和外面都连不上。"""
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # 停的时候和按 Ctrl+C 一样
    logs.configure(logs.to_file(DATA))
    try:
        _serve()
    except Exception as exc:  # 电脑上要看得到为什么没能启动，见 _last_words
        log.error("%s", exc, exc_info=not isinstance(exc, RucScoreError))
        raise


def _serve() -> None:
    outbox = Outbox(_moved())
    desktop.present = outbox.put
    with web.hosting(_config(), at=_socket(), outbox=outbox) as (_, panel):
        log.info("已启动，版本 %s", __version__)
        hello = DATA / HELLO
        if hello.exists():
            hello.unlink()
            panel.monitor.tell(messages.moved_in())
        web.wait(panel)


# ---- 电脑上的程序让做的 ----


def status(_: Answer) -> Answer:
    """现在是什么情况，什么也不改。"""
    kept = (DATA / "state.enc").exists() and not (DATA / TAKEN).exists()
    state = _config().store().load() if kept else None
    return {
        "version": __version__,
        "build": CURRENT.readlink().name if CURRENT.is_symlink() else "",
        "move": _moved(),
        "owner": state.owner if state else "",
        "name": state.session.name if state and state.session else "",
    }


def school(_: Answer) -> Answer:
    """从这里能不能打开学校的网站。"""
    doctor.reach_school(_config())
    return {}


def begin(order: Answer) -> Answer:
    """把搬来的东西放好，开始运行。同一次搬家只放一遍：它可能已经开始运行，又记下了新的。

    原来就有的，只有本人同意换掉的那一份能换。搬到一半过了几天才接着搬的话，那里可能已经
    是从另一台电脑搬来的了。
    """
    if _moved() == order["move"]:
        _insist_ours(order)
    elif _moved() != order["over"]:
        raise Taken(ANOTHERS)
    else:
        arriving = BASE / "data.new"
        carry.unpack(_config(arriving), order["data"])
        write_private(arriving / MOVE, order["move"].encode())
        write_private(arriving / HELLO, b"")
        _stop()
        _replace(arriving, DATA)
    _point_to(_build())
    (DATA / TAKEN).unlink(missing_ok=True)
    try:
        _launch()
    except RucScoreError:  # 没有搬成，不能留着它自己反复地试
        write_private(DATA / TAKEN, order["who"].encode())
        _stop()
        raise
    _tidy(_build())
    return {}


def start(order: Answer) -> Answer:
    """没有在运行的话，让它运行。"""
    _insist_ours(order)
    (DATA / TAKEN).unlink(missing_ok=True)
    if not _healthy():
        _launch()
    return {}


def switch(order: Answer) -> Answer:
    """换成这个版本。起不来的话，换回原来的版本和当时的数据。"""
    _insist_ours(order)
    before, unit = CURRENT.readlink().name, _unit_path().read_text(encoding="utf-8")
    if before == _build():
        return start(order)
    _stop()
    kept = BASE / "data.before"
    try:
        shutil.copytree(DATA, kept)
    except OSError:
        _launch(unit)
        raise RucScoreError("留不下备份，服务器的硬盘可能满了") from None
    _point_to(_build())
    try:
        _launch()
    except RucScoreError as exc:
        _stop()
        _replace(kept, DATA)
        _point_to(before)
        _launch(unit)
        raise RucScoreError(f"新版本没能启动，已经换回原来的。{exc}") from None
    _tidy(before, _build())
    return {}


def stop(order: Answer) -> Answer:
    """停下，开机也不再运行，把全部内容交回去。"""
    _insist_ours(order)
    _stop()
    forget_devices(DATA)
    write_private(DATA / TAKEN, order["who"].encode())
    return {"data": carry.pack(_config(), login=True, password=True)}


def export(order: Answer) -> Answer:
    """给电脑上留一份底，不含登录状态和密码。"""
    _insist_ours(order)
    return {"data": carry.pack(_config(), login=False)}


COMMANDS: dict[str, Callable[[Answer], Answer]] = {
    job.__name__: job for job in (status, school, begin, start, switch, stop, export)
}


# ---- 做事的部分 ----

UNIT_TEXT = """\
[Unit]
Description=RUC-Score

[Service]
ExecStart=%h/.local/share/ruc-score/current/bin/python -I -m ruc_score.remote.agent serve
Environment=TZ=Asia/Shanghai
Restart=always
RestartSec=10
TimeoutStopSec=90

[Install]
WantedBy=default.target
"""


def _config(home: Path | None = None) -> Config:
    """设置都从电脑上搬来，这台服务器上的环境变量不算。换学校的地址只在测试时用。"""
    env = {key: value for key, value in os.environ.items() if key.endswith(("_CAS_URL", "_JW_URL"))}
    return load_config({**env, "RUC_SCORE_HOME": str(home or DATA)})


@contextlib.contextmanager
def _alone() -> Iterator[None]:
    """一件一件来。断线以后又来一次的时候，上一次的可能还没有做完。"""
    with (BASE / "lock").open("w") as file:
        if sys.platform != "win32":
            fcntl.flock(file, fcntl.LOCK_EX)
        _settle()
        yield


def _settle() -> None:
    """上一次做到一半就断了的话（例如服务器正好重启），先收拾好。"""
    old = BASE / "data.old"
    if old.exists() and not DATA.exists():
        old.rename(DATA)
    for name in ("data.new", "data.old", "data.before"):
        shutil.rmtree(BASE / name, ignore_errors=True)


def _build() -> str:
    """这个程序自己是哪个版本，也就是它所在的文件夹。"""
    return Path(sys.prefix).name


def _moved() -> str:
    return _note(MOVE)


def _note(name: str) -> str:
    try:
        return (DATA / name).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _insist_ours(order: Answer) -> None:
    """说话的这台电脑还管不管得着这里的数据。管得着就记下它来过。"""
    if _moved() != order["move"]:
        raise Taken(ANOTHERS)
    if _note(TAKEN) not in {"", order["who"]}:
        raise Taken("另一台电脑把它搬走了，在那台电脑上运行")
    write_private(DATA / COMPUTERS / order["who"].replace("/", "_"), b"")


def _replace(source: Path, target: Path) -> None:
    old = target.with_name("data.old")
    if target.exists():
        target.rename(old)
    source.rename(target)
    shutil.rmtree(old, ignore_errors=True)


def _point_to(build: str) -> None:
    link = CURRENT.with_name("current.new")
    link.unlink(missing_ok=True)
    link.symlink_to(build)
    link.replace(CURRENT)


def _tidy(*builds: str) -> None:
    """新的已经在运行了：只留这几个版本和它们用的 Python，换之前留的那份数据也不要了。"""
    shutil.rmtree(BASE / "data.before", ignore_errors=True)
    pythons = {(BASE / build / "bin/python").resolve().parent.parent.name for build in builds}
    for place in BASE.iterdir():
        installed = place.name.startswith("cpython-") or (place / "ready").exists()
        if installed and not place.is_symlink() and place.name not in {*builds, *pythons}:
            shutil.rmtree(place, ignore_errors=True)


def _launch(text: str = "") -> None:
    """启动现在的版本，以后开机也自动启动。已经在运行的话重新启动。"""
    unit = _unit_path()
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(text or UNIT_TEXT, encoding="utf-8")
    logged = _log_size()
    _systemctl("daemon-reload")
    _systemctl("enable", UNIT)
    _systemctl("restart", UNIT)
    deadline = time.monotonic() + START_SECONDS
    while not _healthy():
        if time.monotonic() > deadline:
            raise RucScoreError(f"服务器上的程序没能启动：{_last_words(logged)}")
        time.sleep(0.3)


def _stop() -> None:
    """停下，而且开机也不再启动。没停住就抛出来，不能当作停了。"""
    if not _unit_path().exists():
        return
    _systemctl("disable", "--now", UNIT)
    if _healthy():
        raise RucScoreError("服务器上的程序没能停下来")


def _healthy() -> bool:
    """面板答得上来，而且读得出保存的东西。"""
    line = http.client.HTTPConnection("localhost", timeout=10)
    if sys.platform != "win32":
        line.sock = socket.socket(socket.AF_UNIX)
    try:
        with contextlib.closing(line):
            line.sock.settimeout(10)
            line.sock.connect(str(_socket()))
            line.request("GET", "/api/state")
            return line.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False


def _log_size() -> int:
    log = DATA / logs.FILE
    return log.stat().st_size if log.exists() else 0


def _last_words(since: int) -> str:
    """这一次启动写下的最后一行，不要前面的时间。以前的不算，那说的是别的事。"""
    text = b""
    if _log_size() > since:
        text = (DATA / logs.FILE).read_bytes()[since:]
    lines = text.decode("utf-8", "replace").strip().splitlines()
    return re.sub(r"^[\d-]+ [\d:,]+ ", "", lines[-1]) if lines else "没有留下日志"


def _runtime() -> Path:
    if sys.platform != "win32":
        return Path(f"/run/user/{os.getuid()}")
    raise RucScoreError("只能放到 Linux 服务器上")


def _socket() -> Path:
    return _runtime() / "ruc-score.sock"


def _unit_path() -> Path:
    return Path.home() / ".config/systemd/user" / UNIT


def _systemctl(*arguments: str) -> None:
    ready = _runtime() / "systemd/private"
    for _ in range(150):  # 刚设成不登录也运行，这个用户的 systemd 还要一会儿才起来
        if ready.exists():
            break
        time.sleep(0.1)
    done = _run("systemctl", "--user", *arguments)
    if done.returncode:
        raise RucScoreError(f"systemctl {arguments[0]} 没有成功：{done.stderr.strip()}")


def _run(*command: str) -> subprocess.CompletedProcess[str]:
    runtime = _runtime()
    env = {
        **os.environ,
        "XDG_RUNTIME_DIR": str(runtime),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus",
    }
    return subprocess.run(  # noqa: S603
        command, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False
    )


if __name__ == "__main__":
    main()
