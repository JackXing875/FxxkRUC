"""手机安装窗口的配对、测试推送的单次回执。所有凭据和订阅只在临时目录生成。"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import http_ece
import pytest
import requests

import test_mobile
import test_webpush
from ruc_score.mobile import DEVICES, digest
from ruc_score.notify.webpush import Sender, Subscription
from ruc_score.storage import Vault
from ruc_score.web import mobile as gate
from test_mobile import HEADERS, LOCAL
from test_mobile_restart import cookie, restart, resume
from test_webpush import Browser, Site, post

site = test_webpush.site
tickets = test_mobile.tickets
RECEIPT = "/api/mobile/receipt"


def test_manual_pair_is_private_one_use_and_preserves_other_devices(
    site: Site, tickets: list[str]
) -> None:
    existing = site.join(Browser())
    issued = site.gate.manage("pair", {})
    code = issued["pair_code"]
    assert re.fullmatch(r"[A-HJ-NP-Z2-9]{4}(-[A-HJ-NP-Z2-9]{4}){3}", code)
    assert code not in json.dumps(site.gate.manage("status", {}))
    phone = site.app.test_client()
    url = "/api/auth"
    assert phone.post(url, headers=HEADERS, json={"token": code}).status_code == 401
    assert phone.post(url, headers=HEADERS, json={"pair": code}).status_code == 401
    assert phone.post(url, headers=HEADERS, json={"pair_code": tickets[-1]}).status_code == 401
    given = code.lower().replace("-", " ")
    response = phone.post(url, headers=HEADERS, json={"pair_code": given})
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    assert code not in response.text
    for body in ({"pair": tickets[-1]}, {"pair_code": code}):
        assert site.app.test_client().post(url, headers=HEADERS, json=body).status_code == 401
    config = site.panel.config
    decrypted = Vault(config.resolve_key()).open((config.home / DEVICES).read_bytes())
    for value in (code, code.replace("-", ""), tickets[-1]):
        assert value.encode() not in decrypted
    after = restart(site)
    new, old = after.admin()
    assert new["manual"] and new["paired"] and new["id"] == issued["pending"]
    assert old["push"]["subscribed"] and not old["manual"]
    resume(after, cookie(phone))
    resume(after, cookie(existing))


def test_manual_and_qr_race_for_one_ticket(site: Site, tickets: list[str]) -> None:
    issued = site.gate.manage("pair", {})

    def use(body: dict[str, str]) -> int:
        response = site.app.test_client().post("/api/auth", headers=HEADERS, json=body)
        return response.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(use, [{"pair": tickets[-1]}, {"pair_code": issued["pair_code"]}]))
    assert sorted(answers) == [200, 401] and len(site.admin()) == 1


@pytest.mark.parametrize(
    "event", ["expire", "cancel", "replace", "restart", "rotate", "revoke_all"]
)
def test_dropped_pair_code(site: Site, event: str, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 200.0
    monkeypatch.setattr(gate, "time", SimpleNamespace(monotonic=lambda: now))
    issued = site.gate.manage("pair", {})
    if event == "expire":
        now += gate.PAIR_LIFE
    elif event == "restart":
        site = restart(site)
    elif event == "rotate":
        site.admin("rotate")
    elif event == "replace":
        site.gate.manage("pair", {})
    else:
        site.gate.manage(event, {"id": issued["pending"]})
    result = site.app.test_client().post(
        "/api/auth", headers=HEADERS, json={"pair_code": issued["pair_code"]}
    )
    assert result.status_code == 401 and "Set-Cookie" not in result.headers


def test_manual_attempts_limited_for_ticket_across_sources(site: Site, tickets: list[str]) -> None:
    issued = site.gate.manage("pair", {})
    for i in range(5):
        headers = HEADERS | {"X-RUC-Client": f"192.0.2.{i + 10}"}
        assert (
            site.app.test_client()
            .post("/api/auth", headers=headers, json={"pair_code": "bad"})
            .status_code
            == 401
        )
    phone = site.app.test_client()
    assert (
        phone.post(
            "/api/auth", headers=HEADERS, json={"pair_code": issued["pair_code"]}
        ).status_code
        == 401
    )
    assert phone.post("/api/auth", headers=HEADERS, json={"pair": tickets[-1]}).status_code == 200


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    codes = []

    def send(self: Sender, sub: Subscription, topic: str, ttl: int, receipt: str = "") -> int:
        assert topic == "test" and len(receipt) == 32
        codes.append(receipt)
        return 201

    monkeypatch.setattr(Sender, "deliver", send)
    return codes


def test_encrypted_confirmation_before_provider_reply(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    browser = Browser()
    phone = site.join(browser)
    deliveries = []

    def accept(session: requests.Session, url: str, **kwargs: Any) -> requests.Response:
        message = json.loads(
            http_ece.decrypt(kwargs["data"], private_key=browser.private, auth_secret=browser.auth)
        )
        deliveries.append(message["topic"])
        if message["topic"] == "test":
            code = message["receipt"]
            assert phone.post(RECEIPT, headers=HEADERS, json={"receipt": code}).status_code == 200
        else:
            assert message == {"topic": "grades"}
        result = requests.Response()
        result.status_code = 201
        result._content_consumed = True
        return result

    monkeypatch.setattr(requests.Session, "post", accept)
    info = post(phone, "test")
    assert info["sent"] and info["check"]["confirmed"]
    site.panel.monitor.send({}, phones=site.gate.channels("grades"))
    assert deliveries == ["test", "grades"]
    assert site.admin()[0]["push"]["check"] == info["check"]


def test_receipt_bound_to_cookie_once_without_renewal(site: Site, probes: list[str]) -> None:
    phone = site.join(Browser())
    other = site.join()
    (older, owner) = site.admin()
    assert not older["push"]["subscribed"]
    sent = site.admin("push_test", id=owner["id"])
    check = sent[1]["push"]["check"]
    assert check["waiting"] and not check["confirmed"]
    code = probes[-1]
    for private in (code, digest(code)):
        assert private not in json.dumps(sent)
        assert private not in json.dumps(post(phone, "status"))
    body = {"receipt": code}
    assert site.app.test_client().post(RECEIPT, headers=HEADERS, json=body).status_code == 401
    assert site.desktop.post(RECEIPT, headers=LOCAL, json=body).status_code == 403
    assert other.post(RECEIPT, headers=HEADERS, json=body).status_code == 400
    assert (
        phone.post(
            RECEIPT, headers=HEADERS | {"Origin": "https://other.example.com"}, json=body
        ).status_code
        == 403
    )
    assert phone.post(RECEIPT, headers=HEADERS, json={"receipt": "no"}).status_code == 400
    # 服务重启后，手机即使没有再次打开页面，仍可完成未超时的回执。
    restored = restart(site)
    client = restored.app.test_client()
    client.set_cookie(gate.COOKIE, cookie(phone), domain="score.example.com")
    current = restored.gate._sessions[digest(cookie(phone))]
    before = current.last
    assert client.post(RECEIPT, headers=HEADERS, json=body).status_code == 200
    assert current.last == before
    assert client.post(RECEIPT, headers=HEADERS, json=body).status_code == 400
    again = restart(restored)
    confirmed = again.admin()[1]["push"]["check"]
    assert confirmed["confirmed"] >= check["started"] and not confirmed["waiting"]
    assert post(resume(again, cookie(phone)), "status")["check"] == confirmed


@pytest.mark.parametrize(
    "event", ["timeout", "new_test", "unsubscribe", "push_remove", "revoke", "logout"]
)
def test_old_receipt_is_useless(site: Site, probes: list[str], event: str) -> None:
    phone = site.join(Browser())
    post(phone, "test")
    code = probes[-1]
    pref = next(iter(site.gate._sessions.values())).push
    status = 400
    if event == "timeout":
        assert pref.check
        pref.check.started -= 120
        assert not post(phone, "status")["check"]["waiting"]
    elif event == "new_test":
        pref.next_test = 0
        post(phone, "test")
    elif event == "unsubscribe":
        post(phone, "unsubscribe")
    elif event == "logout":
        phone.post("/api/mobile/logout", headers=HEADERS)
        status = 401
    else:
        site.admin(event, id=site.admin()[0]["id"])
        if event == "revoke":
            status = 401
    assert phone.post(RECEIPT, headers=HEADERS, json={"receipt": code}).status_code == status
    if event == "new_test":
        assert phone.post(RECEIPT, headers=HEADERS, json={"receipt": probes[-1]}).status_code == 200


def test_diagnostics_count_only_phones_allowed_to_receive_grades(site: Site) -> None:
    site.panel.config.notify = []
    phone = site.join(Browser())
    other = site.join(Browser("https://fcm.googleapis.com/fcm/send/extra"))
    post(other, "topics", topics=["hour"])

    def check() -> dict[str, str]:
        report = site.desktop.post("/api/doctor", headers=LOCAL).json
        return next(item for item in report if item["name"] == "通知配置")

    result = check()
    assert result["level"] == "ok" and "手机成绩提醒（1 台）" in result["detail"]
    site.admin("push_rules", id=site.admin()[1]["id"], topics=["day"])
    assert check()["level"] == "todo"
    assert post(phone, "status")["subscribed"]


def test_stage_seven_device_file_still_works(site: Site) -> None:
    phone = site.join(Browser())
    config = site.panel.config
    site.panel.phones.close()
    path = config.home / DEVICES
    vault = Vault(config.resolve_key())
    data = json.loads(vault.open(path.read_bytes()))
    record = next(iter(data["devices"].values()))
    del record["check"], record["manual"]
    path.write_bytes(vault.seal(json.dumps(data).encode()))
    after = restart(site)
    restored = post(resume(after, cookie(phone)), "status")
    assert restored["subscribed"] and restored["check"] is None
