"""手机入口只通过受信任的 HTTPS 代理访问，独立于本机和教务系统的登录。"""

from __future__ import annotations

import json
import socket
from concurrent.futures import ThreadPoolExecutor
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
from ruc_score.web import app, mobile_admin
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
    access = gate.MobileGate(panel.config, SETTINGS)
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
    devices = home / mobile.DEVICES
    devices.write_bytes(b"old-device")
    assert code not in run("rotate")
    assert not devices.exists()
    rotated = Mobile.load(home)
    assert rotated and rotated.gateway == item.gateway and rotated.verifier != item.verifier
    devices.write_bytes(b"another-device")
    run("disable")
    assert Mobile.load(home) is None and not devices.exists()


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
        "mobile/https",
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
    access = gate.MobileGate(panel.config, SETTINGS)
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
        panel.phones.close()


MANAGE = "/api/mobile/manage"
LOCAL = {"X-RUC-Score": "1", "Origin": "http://localhost"}


def test_only_local_admin_can_manage_access(panel: Panel) -> None:
    body = {"action": "status"}
    client = app.create_app(panel).test_client()
    assert client.post(MANAGE, json=body, headers=LOCAL).status_code == 401
    client.set_cookie(app.COOKIE, panel.token)
    client.set_cookie(app.COOKIE, panel.token, domain="elsewhere.example.com")
    assert client.post(MANAGE, json=body).status_code == 403
    for headers in (
        {"Origin": SITE},
        {"Host": "elsewhere.example.com", "Origin": "http://elsewhere.example.com"},
        {"X-Forwarded-For": "127.0.0.1"},
        {"Forwarded": "for=127.0.0.1"},
        {"X-RUC-Gateway": SETTINGS.gateway},
    ):
        assert client.post(MANAGE, json=body, headers=LOCAL | headers).status_code == 403
    assert (
        client.post(
            MANAGE, json=body, headers=LOCAL, environ_overrides={"REMOTE_ADDR": "192.0.2.1"}
        ).status_code
        == 403
    )
    reply = client.post(MANAGE, json=body, headers=LOCAL)
    assert reply.status_code == 200 and reply.headers["Cache-Control"] == "no-store"
    assert SETTINGS.gateway not in reply.text and SETTINGS.verifier not in reply.text
    assert not reply.json["listening"]
    assert client.post(MANAGE, json={"action": "config"}, headers=LOCAL).status_code == 400
    mobile_client = phone(panel)
    login(mobile_client)
    assert mobile_client.post(MANAGE, json=body, headers=HEADERS).status_code == 403
    panel.outbox = None
    panel.config.web.host = "0.0.0.0"
    assert client.post(MANAGE, json=body, headers=LOCAL).status_code == 403
    panel.config.web.host = "127.0.0.1"
    panel.demo = True
    assert client.post(MANAGE, json=body, headers=LOCAL).status_code == 403


def test_check_needs_the_same_listener_and_a_protected_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = requests.Response()
    reply.status_code = 401
    reply._content = b'{"code":"mobile_auth"}'
    reply._content_consumed = True
    reply.headers["X-RUC-Entrance"] = "running"

    def fetch(http: requests.Session, url: str, **kw: object) -> requests.Response:
        assert not http.trust_env and url == SITE + "/api/state"
        assert kw["allow_redirects"] is False
        assert "headers" not in kw and "cookies" not in kw and "auth" not in kw
        return reply

    monkeypatch.setattr(requests.Session, "get", fetch)
    mobile.check_site(SETTINGS, "running")
    with pytest.raises(ConfigError, match="当前面板"):
        mobile.check_site(SETTINGS, "another")
    reply.status_code = 302
    with pytest.raises(ConfigError, match="302"):
        mobile.check_site(SETTINGS, "running")
    reply.status_code = 200
    with pytest.raises(ConfigError, match="200"):
        mobile.check_site(SETTINGS, "running")


def test_start_stop_and_port_conflict(config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    panel = Panel(Monitor(config))
    client = app.create_app(panel).test_client()
    home = config.home
    path = home / mobile.FILE
    target = client.post(MANAGE, headers=LOCAL, json={"action": "status"}).json["target"]

    def manage(action: str, status: int = 200, **kw: object) -> dict:
        response = client.post(MANAGE, headers=LOCAL, json=dict(action=action, target=target, **kw))
        assert response.status_code == status
        assert response.headers["Cache-Control"] == "no-store"
        return response.json

    for bad in (True, 1023, "18765", 65536, None, 2345.6):
        manage("enable", 400, origin=SITE, port=bad)
    manage("enable", 400, origin="http://here.invalid")
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        port = occupied.getsockname()[1]
        occupied.listen()
        manage("enable", 400, origin=SITE, port=port)
        assert not path.exists()
    try:
        with monkeypatch.context() as patch:

            def failed(self: Mobile, home: Path) -> None:
                raise PermissionError

            patch.setattr(Mobile, "save", failed)
            manage("enable", 400, origin=SITE, port=port)
            assert not panel.phones.origin() and not path.exists()
        live = manage("enable", origin=SITE, port=port)
        assert live["listening"] and live["origin"] == SITE and live["devices"] == []
        assert "code" not in live
        manage("disable", 400)  # 原页面还指向启用前的配置
        target = live["target"]
        conf = Mobile.load(home)
        assert (
            conf and conf.gateway not in json.dumps(live) and conf.verifier not in json.dumps(live)
        )
        assert manage("config")["caddyfile"] == conf.caddyfile()
        assert client.get("/api/state").json["mobile_origin"] == SITE
        manage("enable", 400, origin=SITE)
        manage("unknown", 400)
        with requests.Session() as http:
            http.trust_env = False
            url = f"http://127.0.0.1:{port}"
            headers = HEADERS | {"X-RUC-Gateway": conf.gateway}
            assert http.get(url + "/api/state", timeout=4).status_code == 403
            reply = http.get(url + "/api/state", headers=headers, timeout=4)
            assert reply.status_code == 401
            entrance = reply.headers["X-RUC-Entrance"]

            def check(item: Mobile, expected: str) -> None:
                assert item == conf and expected == entrance

            monkeypatch.setattr(mobile_admin, "check_site", check)
            assert "qr" not in manage("check")
            qr = manage("pair")
            assert qr["qr"].startswith("data:image/png;base64,") and qr["seconds"] == gate.PAIR_LIFE
            state = manage("status")
            assert "qr" not in state and state["pending"] == qr["pending"]
            rotated = manage("rotate")
            assert "pending" not in rotated and "code" not in manage("status")
            assert (
                http.post(
                    url + "/api/auth", headers=headers, json={"token": rotated["code"]}, timeout=4
                ).status_code
                == 200
            )
            record = manage("status")["devices"][0]
            assert not record["paired"]
            assert record["id"] not in client.get("/api/state").text
            manage("revoke", id=record["id"])
            assert http.get(url + "/api/state", headers=headers, timeout=4).status_code == 401
            manage("disable")
        assert not path.exists() and "mobile_origin" not in client.get("/api/state").json
        with socket.socket() as probe:
            probe.settimeout(1)
            assert probe.connect_ex(("127.0.0.1", port)) != 0
        assert client.get("/api/state").status_code == 200
    finally:
        panel.phones.close()


def test_existing_config_can_be_started_and_repaired(
    panel: Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = panel.config.home
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        port = occupied.getsockname()[1]
        occupied.listen()
        item = replace(SETTINGS, port=port)
        item.save(home)
        admin = panel.phones
        target = admin.manage({"action": "status"})["target"]
        with pytest.raises(ConfigError):
            admin.manage({"action": "start", "target": target})
        assert Mobile.load(home) == item
    try:
        assert admin.manage({"action": "start", "target": target})["listening"]

        def bad_site(*args: object) -> None:
            raise ConfigError("HTTPS 证书验证失败")

        monkeypatch.setattr(mobile_admin, "check_site", bad_site)
        with pytest.raises(ConfigError, match="证书"):
            admin.manage({"action": "pair", "target": target})
        assert "pending" not in admin.manage({"action": "status"})

        def moved(*args: object) -> None:
            admin.manage({"action": "disable", "target": target})

        monkeypatch.setattr(mobile_admin, "check_site", moved)
        with pytest.raises(ConfigError, match="变更"):
            admin.manage({"action": "pair", "target": target})
        assert not admin.origin()
        path = home / mobile.FILE
        path.write_text("not json")
        damaged = admin.manage({"action": "status"})
        assert damaged["broken"]
        admin.manage({"action": "disable", "target": damaged["target"]})
        assert not path.exists()
    finally:
        admin.close()


@pytest.mark.parametrize("paired", [True, False])
def test_provisional_listener_after_timeout(
    config: Config, monkeypatch: pytest.MonkeyPatch, paired: bool
) -> None:
    panel = Panel(Monitor(config), outbox=Outbox("test-deploy"))
    admin = panel.phones
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    target = admin.manage({"action": "status"})["target"]
    try:
        ready = admin.manage(
            {"action": "provision", "target": target, "origin": SITE, "port": port}
        )
        assert ready["listening"] and admin._pending
        if paired:
            info = {"issuer": "Testing", "checked": 100, "expires": 300}
            monkeypatch.setattr(mobile_admin, "check_site", lambda *args: info)
            answer = admin.manage({"action": "pair", "target": ready["target"]})
            assert answer["qr"] and answer["certificate"] == info
            assert admin.manage({"action": "status"})["certificate"] == info
        admin._expire(ready["target"])
        assert bool(Mobile.load(config.home)) == paired
        assert bool(admin.origin()) == paired
    finally:
        admin.close()


@pytest.fixture
def tickets(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []
    make = gate.segno.make

    def capture(url: str, **kwargs: object) -> gate.segno.QRCode:
        assert url.startswith(SITE + "/#/pair/") and "?" not in url and CODE not in url
        urls.append(url.split("/")[-1])
        return make(url, **kwargs)

    monkeypatch.setattr(gate.segno, "make", capture)
    return urls


def test_pair_single_use_under_concurrent_scans(panel: Panel, tickets: list[str]) -> None:
    access = gate.MobileGate(panel.config, SETTINGS)
    service = app.create_app(panel, mobile=access)
    issued = access.manage("pair", {})
    token = tickets[0]
    assert token not in (panel.config.home / mobile.FILE).read_text()
    assert token not in json.dumps(access.manage("status", {}))
    assert token != issued["pending"]
    assert (
        service.test_client()
        .post(
            "/api/auth", headers=HEADERS | {"Origin": "https://bad.example"}, json={"pair": token}
        )
        .status_code
        == 403
    )
    assert (
        service.test_client().post("/api/auth", headers=HEADERS, json={"token": token}).status_code
        == 401
    )

    def scan(_: int) -> int:
        reply = service.test_client().post("/api/auth", headers=HEADERS, json={"pair": token})
        assert ("Set-Cookie" in reply.headers) == (reply.status_code == 200)
        return reply.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(scan, range(2))) == [200, 401]
    state = access.manage("status", {})
    assert "pending" not in state and "qr" not in state
    assert len(state["devices"]) == 1 and state["devices"][0]["id"] == issued["pending"]


def test_tickets_expire_cancel_replace_and_rotate(
    panel: Panel, tickets: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 10.3
    monkeypatch.setattr(gate, "time", SimpleNamespace(monotonic=lambda: now))
    access = gate.MobileGate(panel.config, SETTINGS)
    client = app.create_app(panel, mobile=access).test_client()

    def rejected(token: str) -> None:
        reply = client.post("/api/auth", headers=HEADERS, json={"pair": token})
        assert reply.status_code == 401 and reply.json["code"] == "pair_expired"
        assert "Set-Cookie" not in reply.headers

    # 浮点运算中 (10.3 + 120) - 10.3 略大于 120，倒计时不能显示成 121 秒。
    assert access.manage("pair", {})["seconds"] == gate.PAIR_LIFE
    assert access.manage("status", {})["seconds"] == gate.PAIR_LIFE
    now += gate.PAIR_LIFE
    rejected(tickets[-1])
    first = access.manage("pair", {})
    second = access.manage("pair", {})
    rejected(tickets[-2])
    assert access.manage("cancel", {"id": first["pending"]})["pending"] == second["pending"]
    assert "pending" not in access.manage("cancel", {"id": second["pending"]})
    rejected(tickets[-1])
    access.manage("pair", {})
    rejected(CODE)
    SETTINGS.rotate()[0].save(panel.config.home)
    rejected(tickets[-1])
    access.manage("pair", {})
    access.close()
    assert client.post("/api/auth", headers=HEADERS, json={"pair": tickets[-1]}).status_code == 403


def test_device_ids_are_not_credentials(panel: Panel, tickets: list[str]) -> None:
    access = gate.MobileGate(panel.config, SETTINGS)
    service = app.create_app(panel, mobile=access)
    first, second = service.test_client(), service.test_client()
    access.manage("pair", {})
    headers = HEADERS | {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 19_1) Safari"}
    assert first.post("/api/auth", headers=headers, json={"pair": tickets[0]}).status_code == 200
    login(second)
    state = access.manage("status", {})
    other, mine = state["devices"]
    assert mine["paired"] and not other["paired"] and mine["name"] == "iPhone"
    assert mine["login"] <= mine["last"]
    for client in (first, second):
        cookie = client.get_cookie(gate.COOKIE, domain="score.example.com")
        assert cookie and cookie.value not in json.dumps(state)
        assert client.post(MANAGE, headers=HEADERS, json={"action": "status"}).status_code == 403
    unknown = service.test_client()
    unknown.set_cookie(gate.COOKIE, mine["id"], domain="score.example.com")
    assert unknown.get("/api/state", headers=HEADERS).status_code == 401
    for invalid in ("", " ", "x" * 33, "x\ny", None):
        with pytest.raises(ConfigError):
            access.manage("rename", {"id": mine["id"], "name": invalid})
    change = access.manage("rename", {"id": mine["id"], "name": " 我的手机 "})
    assert change["devices"][1]["name"] == "我的手机"
    assert access.manage("revoke", mine)["devices"] == [other]
    assert first.get("/api/state", headers=HEADERS).status_code == 401
    assert second.get("/api/state", headers=HEADERS).status_code == 200
    access.manage("pair", {})
    assert access.manage("revoke_all", {}) == {"devices": []}
    assert second.get("/api/state", headers=HEADERS).status_code == 401
    login(second)
    assert second.post("/api/mobile/logout", headers=HEADERS).status_code == 200
    assert access.manage("status", {}) == {"devices": []}
