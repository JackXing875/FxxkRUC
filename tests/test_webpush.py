"""隔离的手机通知测试。使用临时订阅和本机收件箱，不接触真实推送服务。"""

from __future__ import annotations

import base64
import json
import secrets
import time
from dataclasses import replace
from typing import Any

import http_ece
import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from flask.testing import FlaskClient
from py_vapid import Vapid02

from conftest import Clock, Inbox, sign_in
from fake_ruc import FakeRuc, course, summary
from ruc_score.client.campus import GB, Usage
from ruc_score.config import Config
from ruc_score.errors import ConfigError, NotifyError, ServerError
from ruc_score.homework import DAY, HOUR
from ruc_score.monitor import Monitor, Status
from ruc_score.notify import Notifier
from ruc_score.notify.webpush import TOPICS, Sender, Subscription
from ruc_score.remote.link import Reply
from ruc_score.remote.outbox import Outbox
from ruc_score.web.app import create_app
from ruc_score.web.mobile import IDLE, MobileGate
from ruc_score.web.panel import Panel
from test_homework import add
from test_mobile import HEADERS, LOCAL, MANAGE, SETTINGS, SITE, login

PUSH = "/api/mobile/push"
TRAFFIC = "/api/mobile/traffic"


def encoded(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().strip("=")


class Browser:
    def __init__(self, endpoint: str = "https://web.push.apple.com/report/test-only"):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.public = self.private.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.auth = secrets.token_bytes(16)
        self.data = {
            "endpoint": endpoint,
            "keys": {"auth": encoded(self.auth), "p256dh": encoded(self.public)},
        }


def post(client: FlaskClient, action: str, status: int = 200, **data: Any) -> dict[str, Any]:
    response = client.post(PUSH, headers=HEADERS, json={"action": action, **data})
    assert response.status_code == status, response.json.get("error")
    assert response.headers["Cache-Control"] == "no-store"
    return response.json


class Site:
    def __init__(self, monitor: Monitor):
        SETTINGS.save(monitor.config.home)
        self.panel = Panel(monitor)
        self.gate = MobileGate(monitor.config, SETTINGS)
        self.panel.phones._gate = self.gate
        self.app = create_app(self.panel, mobile=self.gate)
        self.desktop = create_app(self.panel).test_client()
        self.target = self.panel.phones.manage({"action": "status"})["target"]

    def admin(self, action: str = "status", **data: Any) -> list[dict[str, Any]]:
        reply = self.desktop.post(
            MANAGE, headers=LOCAL, json={"action": action, "target": self.target, **data}
        )
        assert reply.status_code == 200
        return reply.json["devices"]

    def join(self, browser: Browser | None = None) -> FlaskClient:
        client = self.app.test_client()
        login(client)
        state = post(client, "status")
        assert not state["subscribed"] and state["wanted"] == list(TOPICS)
        if browser:
            assert post(client, "subscribe", key=state["key"], subscription=browser.data)[
                "subscribed"
            ]
        return client


@pytest.fixture
def site(monitor: Monitor) -> Site:
    return Site(monitor)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    received: list[tuple[str, str]] = []

    def deliver(self: Sender, sub: Subscription, topic: str, ttl: int, receipt: str = "") -> int:
        assert bool(receipt) == (topic == "test")
        assert 0 <= ttl <= 3600
        received.append((sub.endpoint.rsplit("/", 1)[1], topic))
        return 201

    monkeypatch.setattr(Sender, "deliver", deliver)
    return received


def test_encrypted_post_and_signing(
    site: Site, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser()
    client = site.join(browser)
    key = post(client, "status")["key"]
    assert Sender(config, SITE).public == key
    stored = (config.home / "webpush.enc").read_bytes()
    assert b"PRIVATE KEY" not in stored and key.encode() not in stored
    auth: list[str] = []
    bodies = []

    def accept(session: requests.Session, url: str, **kwargs: Any) -> requests.Response:
        assert not session.trust_env and not kwargs["allow_redirects"]
        assert url == browser.data["endpoint"]
        body, headers = kwargs["data"], kwargs["headers"]
        assert len(body) <= 4096 and b"topic" not in body
        assert headers["Content-Encoding"] == "aes128gcm"
        assert headers["Content-Type"] == "application/octet-stream"
        assert headers["TTL"] == "60" and headers["Urgency"] == "high"
        clear = http_ece.decrypt(body, private_key=browser.private, auth_secret=browser.auth)
        payload = json.loads(clear)
        if not bodies:
            receipt = payload.pop("receipt")
            assert len(receipt) == 32 and receipt.encode() not in body
        assert payload == {"topic": "test"}
        bodies.append(body)
        authorization = headers["Authorization"]
        assert Vapid02.verify(authorization)
        assert authorization.endswith("k=" + key)
        claims = json.loads(base64.urlsafe_b64decode(authorization.split(".")[1] + "=="))
        assert claims["sub"] == SITE and claims["aud"] == "https://web.push.apple.com"
        assert time.time() < claims["exp"] < time.time() + DAY
        auth.append(authorization)
        response = requests.Response()
        response.status_code = 201
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, "post", accept)
    assert post(client, "test")["sent"]
    assert "30 秒" in post(client, "test", 400)["error"]
    sender = site.gate._sender
    assert sender
    assert sender.deliver(Subscription.read(browser.data), "test", 60) == 201
    assert auth[0] == auth[1] and bodies[0] != bodies[1]


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://web.push.apple.com/path",
        "https://127.0.0.1/path",
        "https://fcm.googleapis.com@localhost/path",
        "https://web.push.apple.com:8080/path",
        "https://web.push.apple.com.evil.test/sub",
        "https://push.test/secret",
        "file:///local",
        "https://web.push.apple.com/\nline",
        "https://updates.push.services.mozilla.com/",
    ],
)
def test_rejects_unknown_endpoint(endpoint: str) -> None:
    with pytest.raises(ConfigError):
        Subscription.read(Browser(endpoint).data)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://fcm.googleapis.com/fcm/send/key:abc",
        "https://updates.push.services.mozilla.com/wpush/v2/id",
        "https://wns2-example.notify.windows.com/w/?token=abc%3D",
        "https://web.push.apple.com/xyz",
    ],
)
def test_browser_endpoints(endpoint: str) -> None:
    assert Subscription.read(Browser(endpoint).data).endpoint == endpoint


def test_subscription_input_and_boundaries(site: Site) -> None:
    anonymous = site.app.test_client()
    post(anonymous, "status", 401)
    worker = anonymous.get("/push-worker.js", headers=HEADERS)
    assert worker.status_code == 200 and worker.mimetype == "text/javascript"
    assert worker.headers["Cache-Control"] == "no-store" and b"showNotification" in worker.data
    worker.close()
    assert site.desktop.get("/push-worker.js").status_code == 404
    assert site.desktop.post(PUSH, headers=LOCAL).status_code == 404
    assert site.desktop.post(TRAFFIC, headers=LOCAL).status_code == 403
    phone = site.join()
    assert phone.post(TRAFFIC, headers=HEADERS).status_code == 403
    assert phone.post(MANAGE, headers=HEADERS, json={"action": "push_rules"}).status_code == 403
    assert (
        phone.post(PUSH, headers=HEADERS | {"Origin": "https://other.invalid"}).status_code == 403
    )
    post(phone, "topics", 400, topics=["wrong"])
    post(phone, "topics", 400, topics="grades")
    post(phone, "push_rules", 400, topics=[])
    browser = Browser()
    key = post(phone, "status")["key"]
    post(phone, "subscribe", 400, subscription=browser.data, key="stale")
    for malformed in (
        None,
        {},
        {"auth": "!", "p256dh": encoded(browser.public)},
        {"p256dh": encoded(bytes(65)), "auth": encoded(browser.auth)},
    ):
        post(phone, "subscribe", 400, subscription={**browser.data, "keys": malformed}, key=key)
    assert not site.admin()[0]["push"]["subscribed"]


def test_each_phone_controls_only_itself(site: Site, sent: list[tuple[str, str]]) -> None:
    one = Browser()
    a = site.join(one)
    b = site.join(Browser("https://fcm.googleapis.com/fcm/send/two"))
    second, first = site.admin()
    key = post(b, "status")["key"]
    post(b, "subscribe", 400, key=key, subscription=one.data)
    post(a, "topics", topics=["hour", "traffic"], id=second["id"])
    site.admin("push_rules", id=first["id"], topics=["day", "hour"])
    post(a, "topics", topics=["hour", "traffic"], allowed=list(TOPICS))
    assert post(a, "status")["allowed"] == ["day", "hour"]
    assert post(b, "status")["wanted"] == list(TOPICS)
    state = a.get("/api/state", headers=HEADERS)
    assert state.json["monitor"]["phone_topics"] == ["hour"]
    for result in [state.text, json.dumps(site.admin()), json.dumps(post(a, "status"))]:
        assert one.data["endpoint"] not in result and encoded(one.auth) not in result
        assert encoded(one.public) not in result
    for name in ("day", "hour", "traffic"):
        site.panel.monitor.send({}, phones=site.gate.channels(name))
    assert sorted(sent) == sorted(
        [("test-only", "hour"), ("two", "day"), ("two", "hour"), ("two", "traffic")]
    )
    site.admin("push_rules", id=first["id"], topics=[])
    post(a, "test", 400)
    site.admin("push_remove", id=first["id"])
    assert not post(a, "status")["subscribed"]
    post(a, "subscribe", 400, key=key, subscription=one.data)
    post(b, "unsubscribe")
    assert not site.gate.channels("hour")


@pytest.mark.parametrize(
    "action", ["logout", "revoke", "revoke_all", "rotate", "close", "expire", "unsubscribe"]
)
def test_recheck_before_sending(site: Site, sent: list[tuple[str, str]], action: str) -> None:
    client = site.join(Browser())
    (channel,) = site.gate.channels("login").values()
    if action == "logout":
        assert client.post("/api/mobile/logout", headers=HEADERS).status_code == 200
    elif action == "expire":
        next(iter(site.gate._sessions.values())).last -= IDLE
    elif action == "close":
        site.gate.close()
    elif action == "unsubscribe":
        post(client, action)
    else:
        site.admin(action, id=site.admin()[0]["id"])
    assert not site.gate.channels("login")
    with pytest.raises(NotifyError):
        channel.send()
    assert not sent


@pytest.mark.parametrize("status", [404, 410, 429, 500, 307])
def test_rejected_message(site: Site, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    client = site.join(Browser())
    monkeypatch.setattr(Sender, "deliver", lambda *_: status)
    post(client, "test", 400)
    info = post(client, "status")
    assert bool(info["problem"]) and not info["sent"]
    assert info["subscribed"] == (status not in {404, 410})
    if status == 429:
        assert "限流" in post(client, "test", 400)["error"]


def test_old_failure_cannot_clear_new_subscription(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = site.join(Browser())

    def swap(*_: Any) -> int:
        post(phone, "unsubscribe")
        post(phone, "subscribe", key=post(phone, "status")["key"], subscription=Browser().data)
        return 410

    monkeypatch.setattr(Sender, "deliver", swap)
    post(phone, "test", 400)
    assert post(phone, "status")["subscribed"] and not post(phone, "status")["problem"]


def test_grades_and_expired_login_without_other_channels(
    site: Site, monitor: Monitor, ruc: FakeRuc, sent: list[tuple[str, str]]
) -> None:
    monitor.notifier = Notifier([])
    site.join(Browser())
    monitor.attended = True
    monitor.check(prompt=True)
    assert not sent
    ruc.rows = [course("物理"), summary()]
    sign_in(ruc, monitor.login)
    assert monitor.check().status is Status.STARTED and not sent
    ruc.rows[0] = course("物理", "95")
    assert monitor.check().status is Status.UPDATED
    assert monitor.check().status is Status.UNCHANGED
    ruc.expire_everything()
    assert monitor.check(prompt=True).status is Status.LOGIN_REQUIRED
    assert monitor.check(prompt=True).status is Status.LOGIN_REQUIRED
    assert sent == [("test-only", "grades"), ("test-only", "login")]
    assert monitor.invitation is None


def test_retry_grades_only_on_failed_phone(
    site: Site, monitor: Monitor, ruc: FakeRuc, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.join(Browser())
    site.join(Browser("https://fcm.googleapis.com/fcm/send/two"))
    ruc.rows = [course("物理"), summary()]
    sign_in(ruc, monitor.login)
    monitor.check()
    inbox.clear()
    calls = []

    def deliver(self: Sender, sub: Subscription, topic: str, ttl: int) -> int:
        assert topic == "grades"
        name = sub.endpoint.rsplit("/", 1)[1]
        calls.append(name)
        return 503 if name == "two" and calls.count("two") == 1 else 201

    monkeypatch.setattr(Sender, "deliver", deliver)
    ruc.rows[0] = course("物理", "95")
    monitor.check()
    assert len(monitor.store.load().unsent) == 1
    monitor.check()
    assert not monitor.store.load().unsent
    assert sorted(calls) == ["test-only", "two", "two"] and len(inbox) == 1


def test_homework_both_deadlines_and_skip_done(
    site: Site, clock: Clock, sent: list[tuple[str, str]], inbox: Inbox
) -> None:
    site.join(Browser())
    book = site.panel.reminder
    item = add(book)
    second = add(book, name="英语")
    book.change(second.id, done=True)
    clock.now = item.due - DAY - 1
    assert book.look() == 1 and not sent
    clock.forward(1)
    book.look()
    book.look()
    assert sent == [("test-only", "day")]
    clock.now = item.due - HOUR
    book.look()
    book.look()
    assert sent == [("test-only", "day"), ("test-only", "hour")] and len(inbox) == 2
    assert not book.items()[0].ahead


def test_different_devices_for_each_deadline_and_late_retry(
    site: Site, clock: Clock, monitor: Monitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor.notifier = Notifier([])
    a = site.join(Browser())
    b = site.join(Browser("https://fcm.googleapis.com/fcm/send/two"))
    post(a, "topics", topics=["day"])
    post(b, "topics", topics=["hour"])
    calls = []

    def deliver(self: Sender, sub: Subscription, topic: str, ttl: int) -> int:
        calls.append((sub.endpoint.rsplit("/", 1)[1], topic, ttl))
        return 503 if topic == "hour" and calls.count(("two", "hour", 90)) == 1 else 201

    monkeypatch.setattr(Sender, "deliver", deliver)
    book = site.panel.reminder
    one = add(book)
    add(book, left=2 * DAY - HOUR - 90, name="英语")
    clock.now = one.due - 90
    book.look()
    book.look()
    book.look()
    assert sorted(calls) == [("test-only", "day", 3600), ("two", "hour", 90), ("two", "hour", 90)]
    assert book.items()[0].ahead == []


def test_traffic_over_ssh_retries_independently(
    site: Site, config: Config, sent: list[tuple[str, str]], inbox: Inbox
) -> None:
    site.join(Browser())
    hosted = site.panel
    hosted.outbox = Outbox("only-for-test")
    client = site.desktop
    assert client.post(TRAFFIC, headers=LOCAL, json={"event": "bad"}).status_code == 400
    calls = []

    class Link:
        away = True

        def relay(self, method: str, target: str, body: bytes, *, timeout: float) -> Reply:
            assert method == "POST" and target == TRAFFIC and list(json.loads(body)) == ["event"]
            calls.append(body)
            if len(calls) == 1:
                raise ServerError("未连接")
            reply = client.post(target, headers=LOCAL, json=json.loads(body))
            return Reply(reply.status_code, reply.data)

    desk = Panel(Monitor(config))
    desk.server = Link()
    meter = desk.meter
    assert meter
    low = Usage(2 * GB, 0, 0, time.time() + 60, "校园套餐")
    meter._weigh(low, 5)
    assert len(inbox) == 1 and not sent
    meter._weigh(low, 5)
    meter._weigh(low, 5)
    assert len(inbox) == 1 and sent == [("test-only", "traffic")]
    assert len(calls) == 2 and calls[0] == calls[1]
    assert desk.push_traffic(json.loads(calls[0])["event"]) and len(sent) == 1
    meter._weigh(replace(low, left=10 * GB), 5)
    meter._weigh(low, 5)
    assert len(inbox) == len(sent) == 2


def test_push_not_repeated_while_webhook_failed(
    site: Site, config: Config, sent: list[tuple[str, str]], inbox: Inbox
) -> None:
    site.join(Browser())
    meter = site.panel.meter
    assert meter
    usage = Usage(GB, 0, 0, 1, "月包")
    inbox.broken = True
    meter._weigh(usage, 2)
    inbox.broken = False
    meter._weigh(usage, 2)
    assert len(inbox) == 1 and sent == [("test-only", "traffic")]


def test_desktop_test_uses_same_limits_and_only_the_chosen_device(
    site: Site, sent: list[tuple[str, str]]
) -> None:
    a = site.join(Browser())
    b = site.join(Browser("https://fcm.googleapis.com/fcm/send/two"))
    second, first = site.admin()
    site.admin("push_test", id=first["id"])
    assert sent == [("test-only", "test")]
    assert "30 秒" in post(a, "test", 400)["error"]
    assert post(b, "test")["sent"]
    site.admin("push_rules", id=second["id"], topics=[])
    result = site.desktop.post(
        MANAGE,
        headers=LOCAL,
        json={
            "action": "push_test",
            "id": second["id"],
            "target": site.target,
        },
    )
    assert result.status_code == 400 and len(sent) == 2
    assert set(site.panel.view()["monitor"]["phone_topics"]) == set(TOPICS)
    site.admin("push_remove", id=first["id"])
    assert site.panel.view()["monitor"]["phone_topics"] == []


def test_secrets_never_in_errors_or_logs(
    site: Site, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    browser = Browser()
    phone = site.join(browser)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise requests.RequestException(
            f"endpoint {browser.data} {kwargs['headers']['Authorization']}"
        )

    monkeypatch.setattr(requests.Session, "post", fail)
    assert not site.panel.push_traffic("b" * 24)
    state = post(phone, "status")
    assert "暂时无法连接" in state["problem"]
    for text in (caplog.text, json.dumps(site.admin()), json.dumps(state)):
        assert "vapid t=" not in text and encoded(browser.auth) not in text
        assert browser.data["endpoint"] not in text


def test_corrupt_signing_key_does_not_disable_the_panel(site: Site, config: Config) -> None:
    client = site.app.test_client()
    login(client)
    path = config.home / "webpush.enc"
    path.write_bytes(b"broken")
    assert "密钥" in post(client, "status", 400)["error"]
    assert path.read_bytes() == b"broken"
    assert client.get("/api/state", headers=HEADERS).status_code == 200
    assert not site.gate.channels("grades")
