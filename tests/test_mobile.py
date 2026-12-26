"""手机入口只通过受信任的 HTTPS 代理访问，独立于本机和教务系统的登录。"""

from __future__ import annotations

import json
import socket
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from click.testing import CliRunner
from flask.testing import FlaskClient

from ruc_score import mobile, web
from ruc_score.cli import cli
from ruc_score.config import Config
from ruc_score.errors import ConfigError
from ruc_score.mobile import Mobile, digest
from ruc_score.monitor import Monitor
from ruc_score.remote.outbox import Outbox
from ruc_score.web import app
from ruc_score.web import mobile as gate
from ruc_score.web.panel import Panel

SITE = "https://score.example.com"
CODE = "test-only"
SETTINGS = Mobile(SITE, 18765, "a" * 64, digest(CODE))
HEADERS = {
    "Host": "score.example.com",
    "Origin": SITE,
    "X-RUC-Score": "1",
    "X-RUC-Gateway": SETTINGS.gateway,
    "X-RUC-Scheme": "https",
    "X-RUC-Client": "192.0.2.1",
}


@pytest.fixture
def panel(monitor: Monitor) -> Panel:
    SETTINGS.save(monitor.config.home)
    return Panel(monitor, token="local-only", outbox=Outbox("private-move"))


def phone(panel: Panel) -> FlaskClient:
    access = gate.MobileGate(panel.config.home, SETTINGS)
    return app.create_app(panel, mobile=access).test_client()


def login(client: FlaskClient, code: str = CODE) -> str:
    response = client.post("/api/auth", headers=HEADERS, json={"token": code})
    assert response.status_code == 200
    return response.headers["Set-Cookie"]


@pytest.mark.parametrize(
    "url",
    [
        "http://score.example.com",
        "https://user@host",
        "https://example.com/path",
        "https://host?key=1",
        "https://host#here",
        "https://host:0",
        "https://host:65536",
        "https://*.example.com",
        "https://localhost\n}",
        "https://a,localhost",
    ],
)
def test_single_https_site(url: str) -> None:
    with pytest.raises(ConfigError):
        mobile.site(url)


def test_commands_use_private_files_and_do_not_print_credential_again(tmp_path: Path) -> None:
    env = {"RUC_SCORE_HOME": str(tmp_path / "data")}
    runner = CliRunner()

    def run(*args: str) -> str:
        result = runner.invoke(cli, ["mobile", *args], env=env)
        assert result.exit_code == 0, result.exception
        return result.output

    home = Path(env["RUC_SCORE_HOME"])
    assert Mobile.load(home) is None
    output = run("enable", "https://Score.example.com:443/", "--port", "19300")
    code = output.splitlines()[1].split()[-1]
    item = Mobile.load(home)
    assert item and item.origin == SITE and item.port == 19300
    assert len(code) == 32 and item.verifier == digest(code)
    assert code not in (home / mobile.FILE).read_text()
    status, config = run("status"), run("caddyfile")
    assert (
        code not in status + config and item.gateway not in status and item.verifier not in config
    )
    assert config.startswith(SITE + " {") and "reverse_proxy 127.0.0.1:19300" in config
    assert "header_up X-RUC-Scheme {scheme}" in config and item.gateway in config
    assert runner.invoke(cli, ["mobile", "enable", SITE], env=env).exit_code
    assert Mobile.load(home) == item
    assert code not in run("rotate")
    rotated = Mobile.load(home)
    assert rotated and rotated.gateway == item.gateway and rotated.verifier != item.verifier
    run("disable")
    assert Mobile.load(home) is None


def test_proxy_only(panel: Panel) -> None:
    client = phone(panel)
    for path in ("/", "/static/manifest.webmanifest"):
        with client.get(path, headers=HEADERS) as page:
            assert page.status_code == 200
    reply = client.get("/api/state", headers=HEADERS)
    assert reply.status_code == 401 and reply.json["code"] == "mobile_auth"
    assert reply.headers["Cache-Control"] == "no-store"
    assert client.get("/api/panel", headers=HEADERS).status_code == 401
    for wrong in [
        {"Host": "other.example.com"},
        {"Host": "score.example.com:8765"},
        {"X-RUC-Gateway": ""},
        {"X-RUC-Scheme": "http", "X-Forwarded-Proto": "https"},
        {"Origin": "https://other.example.com"},
        {"Origin": ""},
        {"X-RUC-Score": ""},
    ]:
        response = client.post("/api/auth", headers={**HEADERS, **wrong}, json={"token": CODE})
        assert response.status_code == 403 and "Set-Cookie" not in response.headers
    assert (
        client.get("/", headers=HEADERS, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}).status_code
        == 403
    )
    local = app.create_app(panel).test_client()
    assert local.get("/", headers=HEADERS).status_code == 403
    assert local.get("/api/state").status_code == 401
    assert client.post("/api/auth", headers=HEADERS, json={"token": panel.token}).status_code == 401


def test_mobile_session_does_not_grant_admin_access(
    panel: Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert panel.outbox
    monkeypatch.setattr(panel.outbox, "collect", lambda: pytest.fail("手机不能冒充桌面接收通知"))
    client = phone(panel)
    cookie = login(client)
    assert cookie.startswith(gate.COOKIE + "=") and CODE not in cookie
    for flag in ("Secure", "HttpOnly", "SameSite=Strict", "Path=/"):
        assert flag in cookie
    assert "Domain=" not in cookie
    data = client.get("/api/state", headers=HEADERS).json
    assert data["mobile"]["origin"] == SITE and data["server"]["phase"] == "there"
    assert all(key not in data for key in ("setup", "notes", "move", "campus", "update"))
    assert panel.token not in json.dumps(data) and SETTINGS.gateway not in json.dumps(data)
    for route in (
        "quit",
        "server",
        "server/look",
        "server/back",
        "app/show",
        "app/update",
        "doctor",
        "campus/check",
        "notify/test",
    ):
        assert client.post(f"/api/{route}", headers=HEADERS, json={}).status_code == 403
    assert client.get("/api/settings", headers=HEADERS).status_code == 403
    assert client.put("/api/settings", headers=HEADERS, json={}).status_code == 403
    assert (
        client.post("/api/login/wechat", headers=HEADERS, json={"switch": True}).status_code == 403
    )
    assert not panel.leaving.is_set()
    assert client.get("/api/timetable", headers=HEADERS).status_code == 200
    task = {"course": "史料研读", "what": "报告", "due": "2026-12-28T12:00"}
    assert client.post("/api/homework", headers=HEADERS, json=task).status_code == 200
    assert panel.view(collect=False)["homework"]["items"][0]["what"] == "报告"


def test_device_logout_and_rotation(panel: Panel) -> None:
    access = gate.MobileGate(panel.config.home, SETTINGS)
    service = app.create_app(panel, mobile=access)
    one, two = service.test_client(), service.test_client()
    assert login(one) != login(two)
    first = one.get_cookie(gate.COOKIE, domain="score.example.com")
    assert first
    assert one.post("/api/mobile/logout", headers=HEADERS).status_code == 200
    one.set_cookie(gate.COOKIE, first.value, domain="score.example.com")
    assert one.get("/api/state", headers=HEADERS).status_code == 401
    assert two.get("/api/state", headers=HEADERS).status_code == 200
    replace(SETTINGS, verifier=digest("changed")).save(panel.config.home)
    assert two.get("/api/state", headers=HEADERS).status_code == 401
    login(two, "changed")
    (panel.config.home / mobile.FILE).unlink()
    assert two.get("/api/state", headers=HEADERS).status_code == 403
    SETTINGS.save(panel.config.home)
    assert one.get("/api/state", headers=HEADERS).status_code == 401
    login(two)
    (panel.config.home / mobile.FILE).write_text("{}")
    assert two.get("/api/state", headers=HEADERS).status_code == 403


def test_throttling_and_expiry(panel: Panel, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0
    monkeypatch.setattr(gate, "time", SimpleNamespace(monotonic=lambda: now))
    client = phone(panel)
    for _ in range(5):
        response = client.post("/api/auth", headers=HEADERS, json={"token": "wrong"})
        assert response.status_code == 401
    limited = client.post("/api/auth", headers=HEADERS, json={"token": CODE})
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "300"
    now += gate.WINDOW
    login(client)
    now += gate.IDLE
    assert client.get("/api/state", headers=HEADERS).status_code == 401
    login(client)
    for _ in range(4):
        now += 6 * 86400
        assert client.get("/api/state", headers=HEADERS).status_code == 200
    now += 6 * 86400
    assert client.get("/api/state", headers=HEADERS).status_code == 401


def test_listener_is_opt_in_and_shares_the_running_panel(config: Config) -> None:
    panel = Panel(Monitor(config), outbox=Outbox("testing"))
    assert web._mobile_listener(panel) is None
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        replace(SETTINGS, port=port).save(config.home)
        sock.listen()
        assert web._mobile_listener(panel) is None
    server = web._mobile_listener(panel)
    assert server is not None
    try:
        with requests.Session() as http:
            http.trust_env = False
            base = f"http://127.0.0.1:{port}"
            assert http.get(base + "/api/state", timeout=4).status_code == 403
            response = http.get(base + "/api/state", headers=HEADERS, timeout=4)
            assert response.status_code == 401 and response.json()["code"] == "mobile_auth"
    finally:
        server.trigger.pull_trigger(server.close)
