"""查分和选课在服务器上运行时，这台电脑上的面板、命令和图标。"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from flask.testing import FlaskClient

import ruc_score.web as web
from conftest import sign_in
from fake_ruc import FakeRuc, course, summary
from ruc_score import desktop
from ruc_score.config import Config
from ruc_score.errors import Elsewhere, ServerError
from ruc_score.login import LoginService
from ruc_score.monitor import Monitor, Result, Status
from ruc_score.remote import place
from ruc_score.remote.link import Reply
from ruc_score.remote.outbox import Outbox
from ruc_score.remote.place import Place, insist_here
from ruc_score.remote.server import Server
from ruc_score.remote.ssh import Address, Key
from ruc_score.web import elsewhere
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel

HEADERS = {"X-RUC-Score": "1"}
STATIC = Path(web.__file__).parent / "static"


def move_away(config: Config, phase: place.Phase = "there") -> Place:
    where = ("203.0.113.7", 22, "ruc-score", Key.generate().line)
    return Place(phase, "move-1", 1.0, *where, secret="00").save(config.home)


@pytest.fixture
def panel(ruc: FakeRuc, config: Config, monitor: Monitor, monkeypatch: pytest.MonkeyPatch) -> Panel:
    """登录过、查过一次，然后搬走了。"""
    ruc.rows = [course("逻辑学导论", "92", jd=4.0), summary()]
    sign_in(ruc, LoginService(config, monitor.store))
    monitor.check()
    move_away(config)
    monkeypatch.setattr(Server, "start", lambda _: None)
    return Panel(monitor)


@pytest.fixture
def client(panel: Panel) -> FlaskClient:
    return create_app(panel).test_client()


class Far:
    """那边的面板：记下转过去的请求。"""

    def __init__(self, server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked: list[tuple[str, str, Any]] = []
        self.reply = Reply(200, b'{"ok": true}')
        server.link = "ok"
        monkeypatch.setattr(server, "relay", self.relay)

    def relay(self, method: str, target: str, body: bytes = b"", *, timeout: float) -> Reply:
        self.asked.append((method, target, json.loads(body) if body else None))
        return self.reply


@pytest.fixture
def far(panel: Panel, monkeypatch: pytest.MonkeyPatch) -> Far:
    assert panel.server
    return Far(panel.server, monkeypatch)


# ---- 转过去的 ----


def test_page_works_on_the_server(client: FlaskClient, far: Far) -> None:
    assert client.post("/api/check", headers=HEADERS, json={}).json == {"ok": True}
    client.put("/api/settings", headers=HEADERS, json={"monitor": {"interval_minutes": 5}})
    client.get("/api/courses/sections?round=1&category=12///&evil=1")
    assert far.asked == [
        ("POST", "/api/check", {}),
        ("PUT", "/api/settings", {"monitor": {"interval_minutes": 5}}),
        ("GET", "/api/courses/sections?round=1&category=12%2F%2F%2F", None),
    ]


def test_mobile_admin_verified_before_relay(client: FlaskClient, far: Far, panel: Panel) -> None:
    path = "/api/mobile/manage"
    body = {"action": "status"}
    wrong = HEADERS | {"Origin": "https://other.example.com"}
    assert client.post(path, json=body, headers=wrong).status_code == 403
    assert not far.asked
    assert client.post(path, json=body, headers=HEADERS).status_code == 200
    assert far.asked == [("POST", path, body)]
    assert not (panel.config.home / "mobile.json").exists()


def test_https_credentials_never_relayed(client: FlaskClient, far: Far, panel: Panel) -> None:
    path = "/api/mobile/https"
    body = {"action": "deploy", "password": "only-for-ssh"}
    assert (
        client.post(
            path, json=body, headers=HEADERS | {"Origin": "https://other.example"}
        ).status_code
        == 403
    )
    assert (
        client.post(
            path, json=body, headers=HEADERS, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}
        ).status_code
        == 403
    )
    assert client.post(path, json=body, headers=HEADERS).status_code == 400
    assert not far.asked
    assert panel.server
    panel.server.https.busy = True
    assert client.post(path, json={"action": "progress"}, headers=HEADERS).json["running"]
    assert (
        client.post("/api/mobile/manage", json={"action": "disable"}, headers=HEADERS).status_code
        == 409
    )
    assert client.post("/api/server/back", json={}, headers=HEADERS).status_code == 400
    assert not far.asked


def test_timetable_and_homework_relay(client: FlaskClient, far: Far, panel: Panel) -> None:
    client.get("/api/timetable?semester=T%2F2&unknown=1")
    client.post("/api/timetable", json={"semester": "T2"}, headers=HEADERS)
    for method in ("POST", "PUT", "DELETE"):
        client.open("/api/homework", method=method, json={"id": "example"}, headers=HEADERS)
    assert far.asked == [
        ("GET", "/api/timetable?semester=T%2F2", None),
        ("POST", "/api/timetable", {"semester": "T2"}),
        ("POST", "/api/homework", {"id": "example"}),
        ("PUT", "/api/homework", {"id": "example"}),
        ("DELETE", "/api/homework", {"id": "example"}),
    ]
    assert panel.server
    panel.server.link = "lost"
    assert "read_at" in client.get("/api/timetable").json
    assert len(far.asked) == 5


def test_everything_the_page_asks_for_is_known() -> None:
    """页面上新加的操作，要么转过去，要么由这台电脑自己回答，不能漏掉。"""
    asked = set()
    for script in STATIC.rglob("*.js"):
        text = script.read_text(encoding="utf-8")
        asked |= set(re.findall(r"""api\(\s*[`'"]([a-z][\w/.-]*)""", text))
    known = {path.removeprefix("/api/") for _, path in elsewhere.RELAYED}
    here = tuple(path.removeprefix("/api/") for path in elsewhere.HERE)
    assert len(asked) > 15
    assert {path for path in asked if path not in known and not path.startswith(here)} == set()


def test_every_address_of_the_panel_is_decided(panel: Panel) -> None:
    rules = [rule for rule in create_app(panel).url_map.iter_rules() if "/api/" in rule.rule]
    for rule in rules:
        if rule.rule.startswith(elsewhere.HERE):
            continue
        path = re.sub(r"<\w+>", "csv", rule.rule)
        for method in (rule.methods or set()) - {"HEAD", "OPTIONS"}:
            assert (method, path) in elsewhere.RELAYED, f"{method} {path}"


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/api/export.csv"), ("GET", "/api/../quit"), ("DELETE", "/api/state/x")],
)
def test_nothing_else_is_relayed(client: FlaskClient, far: Far, method: str, path: str) -> None:
    assert client.open(path, method=method, headers=HEADERS).status_code >= 400
    assert far.asked == []


def test_answers_are_only_data(client: FlaskClient, far: Far) -> None:
    """服务器万一被别人控制了，也不能让这台电脑的页面运行它给的脚本。"""
    far.reply = Reply(200, b"<script>alert(1)</script>")
    answer = client.get("/api/settings")
    assert (answer.status_code, answer.mimetype) == (400, "application/json")
    assert "script" not in answer.text
    far.reply = Reply(500, b'{"error": "oops"}')
    answer = client.get("/api/settings")
    assert (answer.status_code, answer.json) == (400, {"error": "oops"})


@pytest.mark.parametrize("kind", ["csv", "json"])
def test_export_is_made_here(kind: str, client: FlaskClient, far: Far, monitor: Monitor) -> None:
    """服务器给的只当数据：课程名里夹着公式，在表格软件里也不能运行。"""
    snapshot = monitor.store.load().snapshot
    assert snapshot
    trick = replace(snapshot.courses[0], name="=HYPERLINK(1)")
    sent = replace(snapshot, courses=(trick, *snapshot.courses[1:]))
    far.reply = Reply(200, json.dumps(sent.to_dict()).encode())
    download = client.get(f"/api/export.{kind}")
    assert far.asked == [("GET", "/api/export.json", None)]
    assert f"ruc-score.{kind}" in download.headers["Content-Disposition"]
    assert "HYPERLINK" in download.text
    assert (",'=HYPERLINK" in download.text) == (kind == "csv")
    for nonsense in (b"<script>alert(1)</script>", b"[1]", b'{"courses": [1]}', b"null"):
        far.reply = Reply(200, nonsense)
        answer = client.get(f"/api/export.{kind}")
        assert (answer.status_code, answer.json["error"]) == (400, "看不懂服务器的回答")


def test_changes_still_need_the_panel_header(client: FlaskClient, far: Far) -> None:
    """转过去之前，这边的检查一样不少。"""
    assert client.post("/api/check", json={}).status_code == 403
    assert client.post("/api/server/back", json={}).status_code == 403
    assert client.get("/api/settings", headers={"Host": "evil.test"}).status_code == 403
    assert far.asked == []


def test_shows_what_the_server_says(panel: Panel, client: FlaskClient, far: Far) -> None:
    there = {"monitor": {"status": "unchanged"}, "version": "1", "autostart": True, "server": 1}
    far.reply = Reply(200, b"{}")
    assert panel.server
    panel.server.latest = lambda: there  # type: ignore[method-assign]
    state = client.get("/api/state").json
    assert state["monitor"] == {"status": "unchanged"}
    assert state["version"] != "1", "版本、开机自启这些是这台电脑的"
    assert state["autostart"] is None
    assert state["server"]["phase"] == "there"


def test_out_of_contact(panel: Panel, client: FlaskClient) -> None:
    """显示留的底，但是不能让人以为还在好好地运行。"""
    state = client.get("/api/state").json
    assert state["server"]["host"] == "203.0.113.7"
    assert state["grades"], "成绩还看得到"
    watching = state["monitor"]
    assert (watching["activity"], watching["status"], watching["next_at"]) == ("idle", "", 0)
    assert state["picks"]["phase"] == "unknown"
    answer = client.post("/api/check", headers=HEADERS, json={})
    assert (answer.status_code, "连接服务器" in answer.json["error"]) == (400, True)
    assert panel.standing() == "unsure"
    download = client.get("/api/export.csv")
    assert download.status_code == 200, "页面上看得到的，就能导出"
    assert "逻辑学导论" in download.text
    assert panel.server
    panel.server.link = "ok"
    assert panel.standing() == "ok"


# ---- 这边不能再用登录态 ----


@pytest.mark.parametrize("phase", ["moving", "there", "leaving"])
def test_nothing_runs_here(
    phase: place.Phase, ruc: FakeRuc, config: Config, monitor: Monitor
) -> None:
    sign_in(ruc, LoginService(config, monitor.store))
    asked = len(ruc.calls)
    move_away(config, phase)
    service = LoginService(config, monitor.store)
    for use in (service.client, service.logout, service.forget_password, monitor.check):
        with pytest.raises(Elsewhere):
            use()
    assert len(ruc.calls) == asked


def test_left_behind_program_does_not_block(config: Config) -> None:
    move_away(config, "left")
    insist_here(config.home)


def test_login_that_was_under_way_while_moving(
    ruc: FakeRuc, config: Config, monitor: Monitor
) -> None:
    pending = LoginService(config, monitor.store).start_wechat()
    move_away(config)
    ruc.confirm(pending.link)
    with pytest.raises(Elsewhere):
        pending.poll()
    assert monitor.store.load().session is None


# ---- 停下和重新开始 ----


@pytest.fixture
def busy(
    ruc: FakeRuc, config: Config, monitor: Monitor, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Panel]:
    sign_in(ruc, LoginService(config, monitor.store))
    panel = Panel(Monitor(config, attended=True))
    panel.start()
    yield panel
    panel.stop()


def until(condition: Callable[[], Any], timeout: float = 8) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_halt_and_resume(busy: Panel, ruc: FakeRuc) -> None:
    until(lambda: busy.monitor.last_result)
    before = busy.monitor
    busy.halt()
    asked = len(ruc.calls)
    before.check_soon()
    time.sleep(0.3)
    assert len(ruc.calls) == asked
    assert not [t for t in threading.enumerate() if t in busy._threads]
    busy.resume()
    until(lambda: busy.monitor.last_result)
    assert busy.monitor is not before
    assert len(ruc.calls) > asked


def test_halt_gives_up_if_a_check_does_not_end(
    busy: Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    until(lambda: busy.monitor.last_result)
    monkeypatch.setattr("ruc_score.web.panel.HALT_SECONDS", 0.2)
    with busy.monitor._running, pytest.raises(ServerError, match="没有停下来"):
        busy.halt()


def test_does_not_start_here_when_away(panel: Panel) -> None:
    panel.start()
    assert panel._threads == []


# ---- 填写服务器 ----


def test_setting_up(client: FlaskClient, panel: Panel, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []
    assert panel.server
    monkeypatch.setattr(
        panel.server, "set_up", lambda *args, **more: asked.append((*args, more["with_password"]))
    )
    form = {
        "address": "ssh ubuntu@1.2.3.4",
        "port": "22",
        "user": "root",
        "fingerprint": "SHA256:x",
    }
    answer = client.post("/api/server", headers=HEADERS, json=form)
    assert "请填写密码" in answer.json["error"]
    key = Key.generate()
    for more in ({"password": "p"}, {"key": key.secret, "with_password": True}):
        assert client.post("/api/server", headers=HEADERS, json={**form, **more}).json["ok"]
    address = Address("1.2.3.4", 22, "ubuntu")
    assert asked[0] == (address, "SHA256:x", "p", None, False)
    assert asked[1][3].fingerprint == key.fingerprint
    assert asked[1][4] is True


@pytest.mark.parametrize("path", ["server", "server/look"])
def test_passwords_never_cross_the_network(
    client: FlaskClient, panel: Panel, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    panel.config.web.host = "0.0.0.0"
    answer = client.post(f"/api/{path}", headers=HEADERS, json={"address": "1.2.3.4", "user": "x"})
    assert (answer.status_code, "不安全" in answer.json["error"]) == (400, True)
    panel.config.web.host = "127.0.0.1"


def test_other_buttons_still_work_when_the_panel_is_open_to_others(
    client: FlaskClient, panel: Panel, config: Config
) -> None:
    panel.config.web.host = "0.0.0.0"
    assert client.post("/api/server/back", headers=HEADERS, json={}).json == {"ok": True}
    kept = Place.load(config.home)
    assert kept and kept.phase == "leaving"


def test_not_from_a_demo_or_from_the_server_itself(monitor: Monitor) -> None:
    for panel in (Panel(monitor, demo=True), Panel(monitor, outbox=Outbox("move-1"))):
        answer = create_app(panel).test_client().post("/api/server/retry", headers=HEADERS, json={})
        assert answer.status_code == 400


def test_unknown_action(client: FlaskClient) -> None:
    assert client.post("/api/server/explode", headers=HEADERS, json={}).status_code == 404


def test_ssh_is_not_loaded_for_nothing(monitor: Monitor) -> None:
    """多数人用不着服务器，不该让他们每次启动都多等半秒。"""
    assert Panel(monitor).server is None


def test_the_server_tells_what_it_holds(monitor: Monitor) -> None:
    view = Panel(monitor, outbox=Outbox("move-7")).view()
    assert (view["move"], view["notes"]) == ("move-7", [])


# ---- 图标 ----


def test_icon(panel: Panel, config: Config, monkeypatch: pytest.MonkeyPatch, far: Far) -> None:
    tips: list[tuple[bool, str]] = []

    class Ui:
        def __init__(self, app: Any) -> None: ...
        def post(self, action: Callable[[], None]) -> None:
            action()

        def status(self, *, news: bool, tip: str) -> None:
            tips.append((news, tip))

        def balloon(self, title: str, text: str) -> None:
            tips.append((True, title))

    app = desktop.App(config, Ui)
    app._panel = panel
    server = panel.server
    assert server
    assert app.continues
    account = {"account": {"name": "林知夏"}}
    changes = [{"course": {"id": "a"}}, {"course": {"id": "b"}}]
    server._latest = {**account, "history": [{"unseen": True, "changes": changes}]}
    app.refresh()
    assert tips[-1] == (True, "RUC-Score：2 门新成绩，在服务器上运行")
    server._latest = {**account, "history": [{"unseen": False, "changes": changes}]}
    app.refresh()
    assert tips[-1] == (False, "RUC-Score：没有新成绩，在服务器上运行")
    server.last_result = Result(Status.LOGIN_REQUIRED, "登录已过期")
    app.refresh()
    assert "登录过期了" in tips[-1][1]
    for link, words in (("lost", "连不上服务器"), ("gone", "没有在查分了"), ("newer", "新版本")):
        server.link = link
        app.refresh()
        assert words in tips[-1][1]
        assert app.continues == (link == "newer")
    panel.check_soon()
    assert far.asked[-1][:2] == ("POST", "/api/check")
