"""桌面版。真的窗口由 packaging/smoke.py 在打包之后检查，这里用假的界面。"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from conftest import Inbox, sign_in
from fake_ruc import FakeRuc, course, summary
from ruc_score import autostart, desktop, messages, update, web
from ruc_score.config import Config, load_config
from ruc_score.desktop.memo import Memo
from ruc_score.errors import ConfigError, NetworkError
from ruc_score.login import LoginService
from ruc_score.monitor import Monitor, Status
from ruc_score.notify import Message, create_channel
from ruc_score.notify import desktop as notifications
from ruc_score.storage import claim
from ruc_score.wake import wake
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel

HEADERS = {"X-RUC-Score": "1"}


class FakeUi:
    """只记下让界面做了什么。"""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.opened: list[str] = []
        self.balloons: list[tuple[str, str]] = []
        self.news, self.tip, self.closed = False, "", False

    def post(self, action: Callable[[], None]) -> None:
        action()

    def close(self) -> None:
        self.closed = True

    def status(self, *, news: bool, tip: str) -> None:
        self.news, self.tip = news, tip

    def balloon(self, title: str, text: str) -> None:
        self.balloons.append((title, text))

    def open(self, url: str, profile: Path) -> None:
        self.opened.append(url)


@pytest.fixture
def ui(monkeypatch: pytest.MonkeyPatch) -> list[FakeUi]:
    """每启动一次桌面版，就多一个假的界面。"""
    started: list[FakeUi] = []

    def start(app: Any) -> FakeUi:
        started.append(FakeUi(app))
        return started[-1]

    monkeypatch.setattr(desktop, "_interface", lambda: start)
    return started


@contextlib.contextmanager
def running(config: Config, ui: list[FakeUi], *, hidden: bool = False) -> Iterator[FakeUi]:
    config.web.port = 0
    thread = threading.Thread(target=desktop.run, args=(config,), kwargs={"hidden": hidden})
    thread.start()
    deadline = time.monotonic() + 8
    while not (ui and ui[0].tip):  # 面板起来以后才会给图标写上字
        assert time.monotonic() < deadline
        time.sleep(0.05)
    try:
        yield ui[0]
    finally:
        ui[0].app.quit()
        thread.join(10)
        assert not thread.is_alive()


# ---- 启动与退出 ----


def test_starts_opens_and_quits(config: Config, inbox: Inbox, ui: list[FakeUi]) -> None:
    with running(config, ui) as face:
        assert face.opened == [web._running(config)["url"]]
        assert face.tip == "RUC-Score：还没有登录"
        assert notifications.present
    assert face.closed
    assert not notifications.present, "退出之后不能再托它弹通知"
    assert not (config.home / web.RECORD).exists()


def test_second_start_opens_the_first_window(
    config: Config, inbox: Inbox, ui: list[FakeUi]
) -> None:
    with running(config, ui, hidden=True) as face:
        assert face.opened == [], "开机自启时不打开窗口"
        desktop.run(config, hidden=True)
        assert face.opened == []
        desktop.run(config)
        assert wake(config.home, web.token_for(config))
        assert len(face.opened) == 2
    assert len(ui) == 1


def test_takes_over_from_the_web_version(config: Config, inbox: Inbox, ui: list[FakeUi]) -> None:
    config.web.port = 0
    thread = threading.Thread(target=web.serve, args=(config,), kwargs={"open_browser": False})
    thread.start()
    assert web.wait_until_running(config, 8)
    assert not wake(config.home, web.token_for(config)), "网页版没有窗口"
    before = web._running(config)
    with running(config, ui):
        thread.join(5)
        assert not thread.is_alive()
        assert web._running(config)["id"] != before["id"]


def test_nothing_to_wake(tmp_path: Path) -> None:
    assert not wake(tmp_path)
    (tmp_path / web.RECORD).write_text('{"url": "http://127.0.0.1:9"}', encoding="utf-8")
    assert not wake(tmp_path)
    (tmp_path / web.RECORD).write_text("[]", encoding="utf-8")
    assert not wake(tmp_path)


def test_first_start_turns_on_desktop_notifications(
    ui: list[FakeUi], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = load_config()
    assert not config.notify
    with running(config, ui):
        assert config.notify == [{"type": "desktop"}]
    assert load_config().notify == [{"type": "desktop"}]


def test_existing_settings_are_left_alone(ui: list[FakeUi]) -> None:
    config = load_config()
    config.path.parent.mkdir(parents=True, exist_ok=True)
    config.path.write_text("notify = []\n", encoding="utf-8")
    with running(config, ui):
        assert not config.notify
    assert config.path.read_text(encoding="utf-8") == "notify = []\n"


def test_missing_parts_are_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "clr", None)
    monkeypatch.delitem(sys.modules, "ruc_score.desktop.winforms", raising=False)
    expected = "还缺桌面版要用的组件" if sys.platform == "win32" else "只支持 Windows"
    with pytest.raises(ConfigError, match=expected):
        desktop.run(load_config())


@pytest.mark.skipif(sys.platform != "win32", reason="对话框只有 Windows 才有")
def test_errors_are_shown_without_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        from ruc_score.desktop import win32

        shown: list[str] = []
        monkeypatch.setattr(win32, "message_box", shown.append)
        monkeypatch.setattr(sys, "stderr", None)
        with pytest.raises(ConfigError), desktop.explaining():
            raise ConfigError("设置写错了")
        assert shown == ["RUC-Score 没能启动。\n\n设置写错了"]


# ---- 图标、通知 ----


@pytest.fixture
def app(config: Config, monitor: Monitor, ui: list[FakeUi]) -> desktop.App:
    """不起服务器，只把窗口、图标和面板接在一起。"""
    face = desktop.App(config, desktop._interface())
    face._panel = Panel(monitor, shell=face)
    return face


def test_icon_follows_the_grades(
    app: desktop.App, ui: list[FakeUi], ruc: FakeRuc, config: Config, monitor: Monitor
) -> None:
    ruc.rows = [course("数据结构", "92", jd=4.0), course("操作系统"), summary()]
    sign_in(ruc, LoginService(config, monitor.store))
    app.refresh(monitor.check())
    assert (ui[0].news, ui[0].tip) == (False, "RUC-Score：没有新成绩")
    ruc.rows = [course("数据结构", "92", jd=4.0), course("操作系统", "88", jd=3.7), summary()]
    app.refresh(monitor.check())
    assert (ui[0].news, ui[0].tip) == (True, "RUC-Score：1 门新成绩")
    app._panel.mark_seen()
    assert (ui[0].news, ui[0].tip) == (False, "RUC-Score：没有新成绩")
    assert ui[0].balloons == [], "没点过「立即检查」，就不用回话"


def test_check_from_the_menu_reports_back(
    app: desktop.App, ui: list[FakeUi], ruc: FakeRuc, config: Config, monitor: Monitor
) -> None:
    app.check()
    app.refresh(monitor.check())
    assert ui[0].balloons.pop() == ("要先登录教务系统", "点这里打开窗口。")
    ruc.rows = [course("操作系统"), summary()]
    sign_in(ruc, LoginService(config, monitor.store))
    assert monitor.check().status is Status.STARTED
    app.check()
    app.refresh(monitor.check())
    assert ui[0].balloons.pop() == ("没有新成绩", "")
    ruc.rows = [course("操作系统", "88", jd=3.7), summary()]
    app.check()
    app.refresh(monitor.check())
    assert ui[0].balloons.pop()[0] == "有新成绩"
    ruc.failures = [502] * 10
    app.check()
    app.refresh(monitor.check())
    assert ui[0].balloons.pop()[0] == "这次没查成"
    app.refresh(monitor.check())
    assert ui[0].balloons == [], "只回一次"


def test_notifications_use_our_own_icon(
    app: desktop.App, ui: list[FakeUi], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifications, "present", app._notify)
    channel = create_channel({"type": "desktop"})
    channel.send(Message("出分了", "第一行\n\n第二行", "", ""))
    assert ui[0].balloons.pop() == ("出分了", "第一行\n第二行")
    channel.send(messages.login_needed("https://cas.test/x", b"png", 10)("full"))
    _, text = ui[0].balloons.pop()
    assert "https" not in text and "重新登录" in text


def test_closing_the_window_is_explained_once(
    app: desktop.App, ui: list[FakeUi], config: Config
) -> None:
    app.window_closed()
    app.window_closed()
    assert [title for title, _ in ui[0].balloons] == ["RUC-Score 还在后台运行"]
    assert Memo.load(config.home / "desktop.json").noticed


# ---- 记住的小事 ----


def test_memo_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "desktop.json"
    memo = Memo(path, window=[1, 2, 800, 600], scale=1.5, maximized=True, dark=True)
    memo.save()
    assert Memo.load(path) == memo


@pytest.mark.parametrize(
    "content", ["", "[]", "{", '{"window": 3}', '{"window": [1, 2]}', '{"window": ["a", 0, 0, 0]}']
)
def test_damaged_memo_is_ignored(tmp_path: Path, content: str) -> None:
    path = tmp_path / "desktop.json"
    path.write_text(content, encoding="utf-8")
    assert Memo.load(path) == Memo(path)


def test_only_one_can_claim(tmp_path: Path) -> None:
    path = tmp_path / "home" / "app.lock"
    with claim(path) as first, claim(path) as second:
        assert (first, second) == (True, False)
    with claim(path) as again:
        assert again


# ---- 面板上和程序本身有关的几项 ----


def test_web_version_has_no_window(monitor: Monitor) -> None:
    client = create_app(Panel(monitor)).test_client()
    assert client.get("/api/state").json["autostart"] is None
    assert client.post("/api/app/show", headers=HEADERS).status_code == 404
    reply = client.put("/api/app/autostart", headers=HEADERS, json={"on": True})
    assert (reply.status_code, "ruc-score autostart" in reply.json["error"]) == (400, True)


def test_autostart_can_be_switched_in_the_settings(
    app: desktop.App, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(autostart, "register", lambda: calls.append("on"))
    monkeypatch.setattr(autostart, "disable", lambda: calls.append("off"))
    monkeypatch.setattr(autostart, "enabled", lambda: calls[-1:] == ["on"])
    client = create_app(app._panel).test_client()
    assert client.get("/api/state").json["autostart"] is False
    assert client.put("/api/app/autostart", headers=HEADERS, json={"on": True}).status_code == 200
    assert client.get("/api/state").json["autostart"] is True
    app.start_with_windows(on=False)
    assert calls == ["on", "off"]


@pytest.mark.parametrize(
    ("released", "newer"),
    [("v99.0.0", "99.0.0"), (f"v{update.__version__}", ""), ("v2.0", "")],
)
def test_update_check(
    monitor: Monitor, monkeypatch: pytest.MonkeyPatch, released: str, newer: str
) -> None:
    page = f"https://github.com/JackXing875/FxxkRUC/releases/tag/{released}"
    answer_from_github(monkeypatch, {"Location": page})
    client = create_app(Panel(monitor)).test_client()
    reply = client.post("/api/update", headers=HEADERS)
    assert reply.json == {"version": newer, "page": update.RELEASES}


def test_versions_are_compared_as_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update, "__version__", "2.9.0")
    answer_from_github(monkeypatch, {"Location": "/releases/tag/v2.10.0"})
    assert update.newer_version() == "2.10.0"


def test_update_check_without_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    answer_from_github(monkeypatch, {})
    with pytest.raises(NetworkError, match="HTTP 302"):
        update.newer_version()

    def offline(*_: Any, **__: Any) -> None:
        raise update.requests.ConnectionError

    monkeypatch.setattr(update.requests, "head", offline)
    with pytest.raises(NetworkError, match="连不上 GitHub"):
        update.newer_version()


def answer_from_github(monkeypatch: pytest.MonkeyPatch, headers: dict[str, str]) -> None:
    reply = update.requests.Response()
    reply.status_code = 302
    reply.headers.update(headers)
    monkeypatch.setattr(update.requests, "head", lambda *_, **__: reply)


def test_doctor_on_the_settings_page(monitor: Monitor) -> None:
    client = create_app(Panel(monitor)).test_client()
    found = client.post("/api/doctor", headers=HEADERS).json
    assert "网页版" in found[0]["detail"]
    assert {one["name"]: one["level"] for one in found}["登录状态"] == "todo"
    assert monitor.config.key not in json.dumps(found, ensure_ascii=False)
    demo = create_app(Panel(monitor, demo=True)).test_client()
    assert demo.post("/api/doctor", headers=HEADERS).status_code == 400
