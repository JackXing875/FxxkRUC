"""校园网认证只对回环地址上的虚构门户测试，绝不操作正在使用的连接。"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
import requests
from flask import Flask, Response, request

from conftest import Clock
from fake_ruc import Running
from ruc_score.campus_auth import CampusAccess, Saved
from ruc_score.client import campus
from ruc_score.client.srun import login_params
from ruc_score.config import Config
from ruc_score.errors import ConfigError, NetworkError
from ruc_score.monitor import Monitor
from ruc_score.remote import carry
from ruc_score.remote.outbox import Outbox
from ruc_score.storage import MAGIC, SealedStore
from ruc_score.traffic import Meter
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel
from test_traffic import HEADERS, Portal, Reminders

ACCOUNT = "2026000001"
PASSWORD = "DemoTest-42!"
ADDRESS = "10.1.2.3"
CHALLENGE = "a1b2c3d4" * 8
CREDENTIALS = {"username": ACCOUNT, "password": PASSWORD, "enabled": True, "remember": True}


@pytest.mark.parametrize(
    ("password", "digest"),
    [
        (PASSWORD, "8553f8121ff44d824a2b3eaf43daca996a20d7a0d6a1026c5572f704788a31d5"),
        ("演示Ab@2026", "5eb3cfbb7e3eea3d10c73f21902c11dc32bf59e114e318ac6354290f9ae9ebb9"),
    ],
)
def test_matches_official_browser(password: str, digest: str) -> None:
    """官网 RUC 主题的 main.js 和 Portal.js 在离线浏览器用同一组虚构输入生成的结果。"""
    fields = login_params(ACCOUNT, password, ADDRESS, CHALLENGE)
    data = fields["password"] + fields["chksum"] + fields["info"]
    assert hashlib.sha256(data.encode()).hexdigest() == digest


class SRun(Portal):
    def __init__(self) -> None:
        super().__init__()
        self.info["user_name"] = ACCOUNT
        self.offline()
        self.address = ADDRESS
        self.token = CHALLENGE
        self.challenges = 0
        self.submissions: list[dict[str, str]] = []
        self.reply = {"error": "ok", "suc_msg": "login_ok", "ploy_msg": "E0000"}
        self.connect = True
        self.early = False
        self.redirected = False
        self.http_status = 200
        self.extra = ""
        self.wait = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def offline(self) -> None:
        self.answer = 'ruc({"error":"not_online_error","error_msg":"NotOnlineError"})'

    def app(self) -> Flask:
        app = super().app()

        @app.get("/srun_portal_pc")
        def pc() -> str:
            assert request.args.to_dict() == {"ac_id": "1", "theme": "ruc"}
            return (
                '<input id="password"><input id="remember">'
                f'<button id="login-account"></button>{self.extra}'
                f'<script>CONFIG = {{online:false,ip:"{self.address}",portal:{{}}}};</script>'
            )

        @app.get("/cgi-bin/get_challenge")
        def token() -> str:
            self.challenges += 1
            assert request.args["username"] == ACCOUNT and request.args["ip"] == ADDRESS
            if self.early:
                self.answer = None
            data = {"error": "ok", "challenge": self.token, "client_ip": ADDRESS}
            return f"ruc({json.dumps(data)})"

        @app.get("/cgi-bin/srun_portal")
        def submit() -> Response:
            self.submissions.append(request.args.to_dict())
            if self.wait:
                self.entered.set()
                self.release.wait(5)
            if self.connect:
                self.answer = None
            if self.redirected:
                return Response(status=302, headers={"Location": "/unexpected"})
            return Response(f"ruc({json.dumps(self.reply)})", status=self.http_status)

        @app.get("/unexpected")
        def unexpected() -> str:
            self.redirected = False
            return "unexpected"

        return app


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[SRun]:
    portal = SRun()
    with Running(portal):
        monkeypatch.setattr(campus, "PAGE", f"{portal.base}/")
        monkeypatch.setattr(campus, "_on_this_device", lambda ip: ip == ADDRESS)
        yield portal


@pytest.fixture
def access(config: Config, clock: Clock) -> CampusAccess:
    auth = CampusAccess(config, clock)
    auth.configure(CREDENTIALS)
    return auth


def check(access: CampusAccess) -> campus.Usage | None:
    return access.check(True, lambda: False)


def test_login_verified_then_alert(site: SRun, access: CampusAccess, config: Config) -> None:
    told = Reminders()
    site.has(1.5)
    meter = Meter(config.home / "reminded", lambda: 5, told.tell, access=access)
    meter.look()
    assert (site.asked, site.challenges, len(site.submissions)) == (3, 1, 1)
    assert site.submissions[0] == {
        **login_params(ACCOUNT, PASSWORD, ADDRESS, CHALLENGE),
        "callback": "ruc",
    }
    assert access.view()["status"] == "online"
    assert meter.left == "1.5 GB" and len(told) == 1
    meter.look()
    assert len(site.submissions) == len(told) == 1


def test_independent_of_traffic_limit(site: SRun, access: CampusAccess, config: Config) -> None:
    told = Reminders()
    meter = Meter(config.home / "reminded", lambda: 0, told.tell, access=access)
    meter.look()
    assert len(site.submissions) == 1 and not told and meter.view() is None
    access.configure({"enabled": False})
    site.offline()
    meter.look()
    assert site.asked == 3
    with pytest.raises(campus.Offline):
        check(access)
    assert len(site.submissions) == 1


def test_detect_on_demand_even_without_alerts(site: SRun, monitor: Monitor) -> None:
    monitor.config.traffic.remind_below = 0
    panel = Panel(monitor)
    meter = panel.meter
    assert meter and meter.access
    client = create_app(panel).test_client()
    meter.look()
    assert site.asked == 0
    assert client.post("/api/campus/check", headers=HEADERS).status_code == 200
    assert client.post("/api/campus/check", headers=HEADERS).status_code == 400
    meter.look()
    assert site.asked == 1 and not site.challenges
    assert meter.access.view()["status"] == "offline"


def test_http_refusal_or_extra_verification(site: SRun, access: CampusAccess) -> None:
    site.connect = False
    site.http_status = 429
    with pytest.raises(campus.Offline):
        check(access)
    assert access.view()["pause"] and len(site.submissions) == 1
    access.configure(None)
    access.configure(CREDENTIALS)
    site.extra = '<input name="captcha">'
    with pytest.raises(campus.Offline):
        check(access)
    assert access.view()["pause"] and len(site.submissions) == 1 and site.challenges == 1


def test_online_elsewhere_and_during_challenge(site: SRun, access: CampusAccess) -> None:
    site.early = True
    assert check(access)
    site.info["user_name"] = "someone-else"
    with pytest.raises(campus.OtherAccount):
        check(access)
    assert access.view()["status"] == "other"
    assert site.challenges == 1 and not site.submissions


def test_never_disconnect_another_user(site: SRun, access: CampusAccess) -> None:
    site.reply = {"error": "ip_already_online_error", "error_msg": "IpAlreadyOnlineError"}
    site.info["user_name"] = "someone-else"
    with pytest.raises(campus.OtherAccount):
        check(access)
    assert len(site.submissions) == 1 and site.asked == 3


@pytest.mark.parametrize("answer", ["ruc({})", "<html>login</html>", 'ruc({"error":"busy"})'])
def test_unknown_state_never_logs_in(site: SRun, access: CampusAccess, answer: str) -> None:
    site.answer = answer
    with pytest.raises(NetworkError):
        check(access)
    assert not site.challenges and not site.submissions


def test_different_ip_and_bad_challenge(site: SRun, access: CampusAccess) -> None:
    site.address = "192.0.2.1"
    with pytest.raises(NetworkError, match="直连"):
        check(access)
    assert not site.challenges
    site.address = ADDRESS
    site.token = "bad"
    with pytest.raises(NetworkError, match="不匹配"):
        check(access)
    assert not site.submissions


def test_no_redirect_and_verify_after_lost_response(site: SRun, access: CampusAccess) -> None:
    site.redirected = True
    assert check(access)
    assert site.redirected and site.asked == 3


def test_false_success_backoff_and_restart(
    site: SRun, access: CampusAccess, clock: Clock, config: Config
) -> None:
    site.connect = False
    for delay in (60, 300):
        with pytest.raises(campus.Offline):
            check(access)
        assert access.view()["retry_at"] == clock.now + delay
        before = len(site.submissions)
        clock.forward(delay - 1)
        access = CampusAccess(config, clock)
        with pytest.raises(campus.Offline):
            check(access)
        assert len(site.submissions) == before
        clock.forward(1)
    with pytest.raises(campus.Offline):
        check(access)
    assert "三次" in access.view()["pause"]
    clock.forward(86400)
    with pytest.raises(campus.Offline):
        check(access)
    assert len(site.submissions) == 3
    site.answer = None
    assert check(access)
    assert not access.view()["pause"]


def test_even_short_lived_successes_are_limited(
    site: SRun, access: CampusAccess, clock: Clock
) -> None:
    start = clock.now
    for _ in range(3):
        assert check(access)
        site.offline()
        clock.forward(60)
    with pytest.raises(campus.Offline):
        check(access)
    assert access.view()["retry_at"] == start + 1800
    assert len(site.submissions) == 3


@pytest.mark.parametrize("code", ["E2531", "E2533", "captcha", "unknown"])
def test_rejected_stays_paused(
    site: SRun, access: CampusAccess, config: Config, clock: Clock, code: str
) -> None:
    site.connect = False
    site.reply = {"error": "fail", "error_msg": code, "ploy_msg": PASSWORD}
    with pytest.raises(campus.Offline):
        check(access)
    access = CampusAccess(config, clock)
    clock.forward(7200)
    for data in [{"enabled": False}, {"enabled": True}, CREDENTIALS]:
        access.configure(data)
        with pytest.raises(campus.Offline):
            check(access)
    assert len(site.submissions) == 1
    assert access.view()["pause"] and PASSWORD not in str(access.view())
    access.configure(CREDENTIALS | {"password": "Updated!"})
    assert not access.view()["pause"]


def test_no_submission_without_durable_reservation(
    site: SRun, access: CampusAccess, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("ruc_score.storage.write_private", full)
    with pytest.raises(NetworkError):
        check(access)
    assert site.challenges == 1 and not site.submissions


def test_cancellation_before_submission(site: SRun, access: CampusAccess) -> None:
    with pytest.raises(campus.Offline):
        access.check(True, lambda: site.challenges > 0)
    assert site.challenges == 1 and not site.submissions


def test_one_process_at_a_time(site: SRun, access: CampusAccess, config: Config) -> None:
    site.wait = True
    worker = threading.Thread(target=check, args=(access,))
    worker.start()
    try:
        assert site.entered.wait(4)
        other = CampusAccess(config)
        with pytest.raises(NetworkError):
            check(other)
        with pytest.raises(ConfigError):
            other.configure(None)
        assert len(site.submissions) == 1
    finally:
        site.release.set()
        worker.join(5)
    assert access.view()["status"] == "online"


def test_timeout_does_not_reveal_url(
    site: SRun, access: CampusAccess, monkeypatch: pytest.MonkeyPatch
) -> None:
    get = requests.Session.get
    count = 0

    def fail(self: requests.Session, url: str, **kwargs: Any) -> requests.Response:
        nonlocal count
        if url.endswith("/srun_portal"):
            count += 1
            raise requests.Timeout(f"{url}?username={ACCOUNT}&password={PASSWORD}")
        return get(self, url, **kwargs)

    monkeypatch.setattr(requests.Session, "get", fail)
    for _ in range(3):
        with pytest.raises(campus.Offline) as error:
            check(access)
        assert PASSWORD not in str(error.value) + str(access.view())
    assert count == 1


def test_encrypted_local_credentials(monitor: Monitor, config: Config) -> None:
    panel = Panel(monitor)
    client = create_app(panel).test_client()
    url = "/api/campus"
    assert client.put(url, json=CREDENTIALS).status_code == 403
    assert (
        client.put(url, headers=HEADERS, json=CREDENTIALS | {"remember": False}).status_code == 400
    )
    assert client.put(url, headers=HEADERS, json=CREDENTIALS | {"password": ""}).status_code == 400
    assert client.put(url, headers=HEADERS, json={"enabled": True}).status_code == 400
    put = client.put(url, headers=HEADERS, json=CREDENTIALS)
    assert put.status_code == 200, put.text
    assert put.json["saved"] and put.json["enabled"]
    path = config.home / "campus.enc"
    assert path.read_bytes().startswith(MAGIC)
    saved = SealedStore(path, config.resolve_key(), Saved).load()
    assert saved.credentials and saved.credentials.password == PASSWORD
    for text in [
        put.text,
        client.get("/api/state").text,
        client.get("/api/settings").text,
        repr(path.read_bytes()),
        repr(saved),
        str(carry.pack(config, login=True, password=True)),
    ]:
        assert ACCOUNT not in text and PASSWORD not in text
    assert not monitor.store.load().credentials
    assert client.put(url, headers=HEADERS, json={"enabled": False}).json["saved"]
    new = CREDENTIALS | {"username": "someone-new", "password": "another-example"}
    assert client.put(url, headers=HEADERS, json=new).status_code == 200
    assert (
        SealedStore(path, config.resolve_key(), Saved).load().credentials.username == "someone-new"
    )
    assert client.delete(url, headers=HEADERS).status_code == 200
    assert not path.exists() and not client.get("/api/state").json["campus"]["saved"]


def test_local_when_grades_moved(monitor: Monitor) -> None:
    panel = Panel(monitor)
    panel.server = SimpleNamespace(away=True)
    client = create_app(panel).test_client()
    response = client.put("/api/campus", headers=HEADERS, json=CREDENTIALS)
    assert response.status_code == 200 and response.json["saved"]


def test_private_endpoint_and_corrupt_file(monitor: Monitor, config: Config) -> None:
    for panel in (Panel(monitor, demo=True), Panel(monitor, outbox=Outbox("move"))):
        client = create_app(panel).test_client()
        assert client.put("/api/campus", headers=HEADERS, json=CREDENTIALS).status_code == 403
    panel = Panel(monitor, token="dummy")
    client = create_app(panel).test_client()
    assert client.put("/api/campus", headers=HEADERS, json=CREDENTIALS).status_code == 401
    client.post("/api/auth", headers=HEADERS, json={"token": panel.token})
    assert (
        client.put(
            "/api/campus",
            headers=HEADERS,
            json=CREDENTIALS,
            environ_base={"REMOTE_ADDR": "10.0.0.5"},
        ).status_code
        == 403
    )
    path = config.home / "campus.enc"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"broken")
    assert client.get("/api/state").json["campus"]["damaged"]
    assert client.delete("/api/campus", headers=HEADERS).status_code == 200
    assert not path.exists()
