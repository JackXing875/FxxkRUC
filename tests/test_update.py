"""桌面版自己更新：找新版本、下载、核对、安装。换文件由安装程序做，见 packaging/smoke.py。"""

from __future__ import annotations

import hashlib
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ruc_score import __version__, desktop, update
from ruc_score.config import Config
from ruc_score.desktop import updater as module
from ruc_score.desktop.memo import Memo
from ruc_score.desktop.updater import EVERY_SECONDS, RETRY_SECONDS, Progress, Updater
from ruc_score.errors import ConfigError, NetworkError
from ruc_score.monitor import Monitor
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel
from test_desktop import HEADERS, FakeUi

SETUP = bytes(range(256)) * 2000


class GitHub:
    """假的发布页，下载时和真的一样先跳转一次。"""

    def __init__(self) -> None:
        self.latest = "99.0.0"
        self.setup = SETUP
        self.checksum = f"{hashlib.sha256(SETUP).hexdigest()}  {update.SETUP}\n".encode()
        self.ranges = True
        self.breaks_after = 0
        """发到这么多字节就断开，只断一次。"""
        self.down = False
        self.renamed = False
        """仓库改了名，旧的地址会跳转过去。"""
        self.asked: list[str] = []
        """下载安装程序时要的是哪一段。"""

    def answer(self, http: BaseHTTPRequestHandler) -> None:
        if self.down:
            http.send_error(503)
        elif self.renamed and "/FxxkRUC/" in http.path:
            self._reply(http, 301, {"Location": http.path.replace("FxxkRUC", "RUC-Score")})
        elif http.path.endswith("/releases/latest"):
            self._reply(http, 302, {"Location": f"/releases/tag/v{self.latest}"})
        elif http.path.startswith("/releases/tag/"):
            self._reply(http, 200, {})
        elif http.path.startswith("/JackXing875/"):
            self._reply(http, 302, {"Location": f"/files/{http.path.rsplit('/', 1)[1]}"})
        elif http.path.endswith(update.CHECKSUM):
            self._reply(http, 200 if self.checksum else 404, {}, self.checksum)
        else:
            self._send_setup(http)

    def _send_setup(self, http: BaseHTTPRequestHandler) -> None:
        wanted = http.headers.get("Range", "")
        self.asked.append(wanted)
        start = int(wanted.removeprefix("bytes=").removesuffix("-") or 0) if self.ranges else 0
        if start >= len(self.setup):
            self._reply(http, 416, {})
            return
        rest = self.setup[start:]
        stop, self.breaks_after = self.breaks_after or len(rest), 0
        self._reply(http, 206 if start else 200, {}, rest, stop)

    @staticmethod
    def _reply(
        http: BaseHTTPRequestHandler,
        code: int,
        headers: dict[str, str],
        body: bytes = b"",
        stop: int | None = None,
    ) -> None:
        http.send_response(code)
        for name, value in ({"Content-Length": str(len(body))} | headers).items():
            http.send_header(name, value)
        http.end_headers()
        if http.command == "GET":
            http.wfile.write(body[:stop])


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[GitHub]:
    fake = GitHub()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            fake.answer(self)

        do_HEAD = do_GET

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/JackXing875/FxxkRUC"
    monkeypatch.setattr(update, "PROJECT", base)
    yield fake
    server.shutdown()
    thread.join()
    server.server_close()


# ---- 下载 ----


def fetch(folder: Path, report: Callable[[float], None] = lambda _: None) -> Path:
    return update.download("99.0.0", update.expected_sum("99.0.0"), folder, report)


def test_download(github: GitHub, tmp_path: Path) -> None:
    seen: list[float] = []
    found = fetch(tmp_path / "update", seen.append)
    assert (found.name, found.read_bytes()) == ("RUC-Score-Setup-99.0.0.exe", SETUP)
    assert seen == sorted(seen)
    assert seen[-1] == 1
    assert fetch(tmp_path / "update") == found
    assert github.asked == [""], "已经下载好的，不用再下一遍"


def test_repository_can_be_renamed(github: GitHub, tmp_path: Path) -> None:
    """装出去的程序里写着旧的地址，仓库改名以后也要能更新。"""
    github.renamed = True
    assert update.newer_version() == "99.0.0"
    assert fetch(tmp_path).read_bytes() == SETUP


@pytest.mark.parametrize("ranges", [True, False])
def test_broken_download_continues(github: GitHub, tmp_path: Path, ranges: bool) -> None:
    github.breaks_after, github.ranges = 300_000, ranges
    with pytest.raises(NetworkError, match="接着下载"):
        fetch(tmp_path)
    seen: list[float] = []
    assert fetch(tmp_path, seen.append).read_bytes() == SETUP
    have = int(github.asked[1].removeprefix("bytes=").removesuffix("-"))
    assert 0 < have <= 300_000
    assert (seen[0] > have / len(SETUP)) is ranges, "不肯接着给的话，就从头来"


def test_complete_but_not_yet_checked(github: GitHub, tmp_path: Path) -> None:
    (tmp_path / "99.0.0.part").write_bytes(SETUP)
    assert fetch(tmp_path).read_bytes() == SETUP
    assert github.asked == [f"bytes={len(SETUP)}-"]


def test_altered_setup_is_not_used(github: GitHub, tmp_path: Path) -> None:
    github.setup = SETUP[:-1] + b"?"
    with pytest.raises(update.Unfit, match="对不上"):
        fetch(tmp_path)
    assert not list(tmp_path.iterdir())


def test_refused_downloads(github: GitHub, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checksum, github.checksum = update.expected_sum("99.0.0"), b""
    with pytest.raises(NetworkError, match="HTTP 404"):
        update.expected_sum("99.0.0")
    github.down = True
    with pytest.raises(NetworkError, match="HTTP 503"):
        update.download("99.0.0", checksum, tmp_path)
    monkeypatch.setattr(update, "PROJECT", "http://127.0.0.1:9")
    with pytest.raises(NetworkError, match="连不上 GitHub"):
        update.expected_sum("99.0.0")
    with pytest.raises(NetworkError, match="接着下载"):
        update.download("99.0.0", checksum, tmp_path)


# ---- 桌面版在后台准备 ----


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "update"


@pytest.fixture
def updater(folder: Path) -> Updater:
    return Updater(folder)


def test_prepares_the_new_version(github: GitHub, folder: Path) -> None:
    seen: list[str] = []
    updater = Updater(folder, lambda: seen.append(updater.progress.phase))
    github.latest = __version__
    assert updater.look() == EVERY_SECONDS
    assert updater.progress == Progress()
    github.latest = "99.0.0"
    assert updater.look() == EVERY_SECONDS
    assert updater.progress == Progress("99.0.0", "ready", 1)
    assert updater.look() == EVERY_SECONDS
    assert seen == ["waiting", "downloading", "ready"]
    github.latest = "99.1.0"
    updater.look()
    assert updater.progress.version == "99.1.0"
    assert [one.name for one in folder.iterdir()] == ["RUC-Score-Setup-99.1.0.exe"]
    assert len(github.asked) == 2


def test_retries_when_the_network_is_bad(github: GitHub, updater: Updater) -> None:
    github.down = True
    assert [updater.look() for _ in range(4)] == [*RETRY_SECONDS, RETRY_SECONDS[-1]]
    assert updater.progress.version == "", "还不知道有没有新版本"
    github.down, github.breaks_after = False, 1000
    updater.look()
    assert (updater.progress.version, updater.progress.phase) == ("99.0.0", "waiting")
    assert "连接断了" in updater.progress.problem
    assert updater.look() == EVERY_SECONDS
    assert updater.progress == Progress("99.0.0", "ready", 1)
    github.down = True
    assert updater.look() == RETRY_SECONDS[0]
    assert updater.progress == Progress("99.0.0", "ready", 1), "已经下载好的不受影响"


def test_does_not_waste_traffic_on_an_altered_setup(github: GitHub, updater: Updater) -> None:
    github.setup = b"MZ"
    assert updater.look() == EVERY_SECONDS
    assert "对不上" in updater.progress.problem


def test_no_room_for_the_setup(
    github: GitHub, updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(update, "ROOM", 2**62)
    assert updater.look() == EVERY_SECONDS
    assert updater.progress.problem == "硬盘快满了，存不下安装程序"
    assert github.asked == [], "最后一点空间要留给成绩和登录"


def test_setup_taken_away_by_the_antivirus(
    github: GitHub, updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没有签名的程序容易被误报。刚下完就被拿走了的话，今天不再下第二遍。"""

    def taken(path: Path) -> str:
        path.unlink()
        raise OSError(22, "Invalid argument")

    monkeypatch.setattr(update, "actual_sum", taken)
    assert updater.look() == EVERY_SECONDS
    assert "被杀毒软件拦下了" in updater.progress.problem


def test_runs_in_the_background(
    github: GitHub, updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread = threading.Thread(target=updater.run)
    thread.start()
    updater.hurry("99.0.0")
    assert updater.progress.version == "99.0.0", "点了「检查更新」，马上就要看得到"
    until(lambda: updater.progress.phase == "ready")
    updater.hurry("99.0.0")
    assert updater.progress.phase == "ready", "再点一次，不会重新下载"

    def slow(_address: str, _part: Path, report: Callable[[float], None]) -> None:
        while True:
            time.sleep(0.01)
            report(0.5)

    monkeypatch.setattr(update, "_fetch", slow)
    github.latest = "99.1.0"
    updater.hurry("99.1.0")
    until(lambda: updater.progress.done == 0.5)
    updater.stop()
    thread.join(5)
    assert not thread.is_alive(), "正在下载时也要能马上退出"


def until(ready: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not ready():
        assert time.monotonic() < deadline
        time.sleep(0.01)


# ---- 安装 ----


def test_only_installed_programs_update_themselves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not Updater.fits(), "从源码运行的"
    monkeypatch.setattr(module.sys, "platform", "win32")
    monkeypatch.setattr(module.sys, "executable", str(tmp_path / "RUC-Score.exe"))
    monkeypatch.setattr(module.sys, "frozen", True, raising=False)
    assert not Updater.fits(), "只是解压出来的"
    (tmp_path / "unins000.exe").touch()
    assert Updater.fits()


def test_runs_the_setup(
    github: GitHub, updater: Updater, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ConfigError, match="还没有准备好"):
        updater.install()
    updater.look()
    started: list[Any] = []
    leave = threading.Event()

    def popen(command: list[str], *, env: dict[str, str], creationflags: int) -> Any:
        started.extend([command, env, creationflags])
        return SimpleNamespace(wait=lambda: leave.wait(5) and 2)

    monkeypatch.setenv("_PYI_ARCHIVE_FILE", "x")
    monkeypatch.setenv("RUC_SCORE_HOME", str(folder.parent))
    monkeypatch.setattr(subprocess, "Popen", popen)
    updater.install()
    until(lambda: bool(started))
    command, env, _ = started
    assert command[0] == str(folder / "RUC-Score-Setup-99.0.0.exe")
    assert "/update=yes" in command
    assert re.match(r"/DIR=.+", command[-2])
    assert "_PYI_ARCHIVE_FILE" not in env
    assert env["RUC_SCORE_HOME"] == str(folder.parent), "新版本要接着用同一个数据目录"
    with pytest.raises(ConfigError, match="正在更新"):
        updater.install()
    assert updater.look() == EVERY_SECONDS
    assert updater.progress.phase == "installing"
    assert Updater(folder).attempted() == "99.0.0", "重新打开以后，要知道刚才在装哪个版本"
    leave.set()
    until(lambda: updater.progress.phase == "ready")
    assert updater.progress.problem == "安装程序中途退出了，代码 2"
    assert Updater(folder).attempted() == ""


def test_setup_that_cannot_run(
    github: GitHub, updater: Updater, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def blocked(*_: object, **__: object) -> None:
        raise OSError(22, "应用程序控制策略已阻止此文件")

    monkeypatch.setattr(subprocess, "Popen", blocked)
    updater.look()
    updater.install()
    until(lambda: updater.progress.phase == "ready")
    assert updater.progress.problem == "安装程序运行不了，应用程序控制策略已阻止此文件"
    assert Updater(folder).attempted() == ""


@pytest.mark.parametrize("accident", ["改动过", "不见了", "打不开"])
def test_altered_after_the_download(
    github: GitHub, updater: Updater, folder: Path, monkeypatch: pytest.MonkeyPatch, accident: str
) -> None:
    def locked(_: Path) -> str:
        raise PermissionError(13, "Permission denied")

    updater.look()
    setup = folder / "RUC-Score-Setup-99.0.0.exe"
    with monkeypatch.context() as patch:
        if accident == "打不开":
            patch.setattr(update, "actual_sum", locked)
        elif accident == "不见了":
            setup.unlink()
        else:
            setup.write_bytes(b"MZ")
        with pytest.raises(ConfigError, match="正在重新下载"):
            updater.install()
    assert updater.progress.phase == "downloading"
    updater.look()
    assert updater.progress.phase == "ready"


# ---- 窗口、图标和页面 ----


@pytest.fixture
def app(
    config: Config, monitor: Monitor, updater: Updater, monkeypatch: pytest.MonkeyPatch
) -> desktop.App:
    """能自己更新的桌面版，不起服务器。"""
    face = desktop.App(config, FakeUi)
    face._panel = Panel(monitor, shell=face)
    monkeypatch.setattr(updater, "_changed", face._offer)
    face.updater = updater
    return face


def test_offers_each_version_once(github: GitHub, app: desktop.App, config: Config) -> None:
    updater, balloons = app.updater, app._ui.balloons
    assert updater
    assert app.newer == ""
    updater.look()
    assert app.newer == "99.0.0"
    assert [title for title, _ in balloons] == ["RUC-Score 99.0.0 可以更新了"]
    app._offer()
    assert len(balloons) == 1
    assert Memo.load(config.home / "desktop.json").offered == "99.0.0", "重新打开以后也不再说"


@pytest.mark.parametrize(
    ("wanted", "said"),
    [
        (__version__, [f"已经更新到 {__version__}"]),
        ("99.0.0", ["没有更新到 99.0.0"]),
        ("", []),
    ],
)
def test_tells_how_the_update_went(
    app: desktop.App, folder: Path, config: Config, wanted: str, said: list[str]
) -> None:
    if wanted:
        folder = config.home / "update"
        folder.mkdir(parents=True)
        (folder / module.MARK).write_text(wanted, encoding="utf-8")
    app._keep_up_to_date()
    assert app.updater
    app.updater.stop()
    assert [title for title, _ in app._ui.balloons] == said


def test_update_from_the_page(
    github: GitHub, app: desktop.App, monkeypatch: pytest.MonkeyPatch
) -> None:
    updater = app.updater
    assert updater
    client = create_app(app._panel).test_client()

    def progress() -> dict[str, Any]:
        found: dict[str, Any] = client.get("/api/state").json["update"]
        return found

    assert progress() == {"version": "", "phase": "waiting", "done": 0, "problem": ""}
    reply = client.post("/api/app/update", headers=HEADERS)
    assert (reply.status_code, reply.json["error"]) == (400, "新版本还没有准备好")
    assert client.post("/api/update", headers=HEADERS).json["version"] == "99.0.0"
    assert progress()["phase"] == "downloading"
    updater.look()
    monkeypatch.setattr(updater, "_launch", lambda _: 5)
    app._panel.server = SimpleNamespace(away=False, setup=SimpleNamespace(running=True))
    reply = client.post("/api/app/update", headers=HEADERS)
    assert "正在往服务器上安装" in reply.json["error"]
    app._panel.server = None
    assert client.post("/api/app/update", headers=HEADERS).status_code == 200
    until(lambda: bool(progress()["problem"]))
    assert app._ui.balloons[-1] == ("没有更新到 99.0.0", "安装程序中途退出了，代码 5。")


def test_update_from_the_icon(app: desktop.App) -> None:
    app.update()
    assert app._ui.balloons == [("现在还不能更新", "新版本还没有准备好")]


def test_web_version_points_to_the_downloads(github: GitHub, monitor: Monitor) -> None:
    client = create_app(Panel(monitor)).test_client()
    assert client.get("/api/state").json["update"] is None
    assert client.post("/api/update", headers=HEADERS).json["version"] == "99.0.0"
    reply = client.post("/api/app/update", headers=HEADERS)
    assert (reply.status_code, "发布页" in reply.json["error"]) == (400, True)
