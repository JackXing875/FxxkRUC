"""模拟关闭、强制停止、跨机器开机计时及撤销，全部使用临时目录和虚构订阅。"""

from __future__ import annotations

import os
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask.testing import FlaskClient

import test_mobile
import test_webpush
from ruc_score import mobile, web
from ruc_score.config import Config
from ruc_score.errors import ConfigError, NotifyError
from ruc_score.mobile import DEVICES, Mobile, digest
from ruc_score.monitor import Monitor
from ruc_score.notify.webpush import Sender, Subscription
from ruc_score.storage import Vault
from ruc_score.web import devices
from ruc_score.web import mobile as gate
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel
from test_mobile import CODE, HEADERS, SETTINGS, login
from test_webpush import Browser, Site, encoded, post

site = test_webpush.site
sent = test_webpush.sent
tickets = test_mobile.tickets

DOMAIN = "score.example.com"


def cookie(client: FlaskClient) -> str:
    token = client.get_cookie(gate.COOKIE, domain=DOMAIN)
    assert token
    return str(token.value)


def resume(restarted: Site, token: str, expected: int = 200) -> FlaskClient:
    client = restarted.app.test_client()
    client.set_cookie(gate.COOKIE, token, domain=DOMAIN)
    assert client.get("/api/state", headers=HEADERS).status_code == expected
    return client


def restart(previous: Site, *, clean: bool = True) -> Site:
    if clean:
        previous.panel.phones.close()
    return Site(Monitor(previous.panel.config))


def test_restore_before_first_request_and_restrict_each_phone(
    site: Site, config: Config, sent: list[tuple[str, str]]
) -> None:
    browser = Browser("https://web.push.apple.com/report/a")
    a = site.join(browser)
    b = site.join(Browser("https://fcm.googleapis.com/fcm/send/b"))
    key = post(a, "status")["key"]
    second, first = site.admin()
    site.admin("rename", id=first["id"], name="我的手机")
    site.admin("push_rules", id=first["id"], topics=["grades", "day"])
    post(a, "topics", topics=["grades", "login"])
    post(b, "topics", topics=["hour"])
    previous = site.admin()
    token = cookie(a)
    path = config.home / DEVICES
    blob = path.read_bytes()
    clear = Vault(config.resolve_key()).open(blob)
    for value in (token, cookie(b), CODE, SETTINGS.gateway, SETTINGS.verifier):
        assert value.encode() not in clear
    assert digest(token).encode() in clear
    for value in (
        token,
        digest(token),
        "我的手机",
        browser.data["endpoint"],
        encoded(browser.auth),
    ):
        assert value.encode() not in blob
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    # 即使来不及执行 close，后台也在手机重新打开前恢复两端权限的交集。
    after = restart(site, clean=False)
    assert after.admin() == previous
    assert after.panel.phones.active_topics() == ["grades", "hour"]
    for topic in ("grades", "hour"):
        after.panel.monitor.send({}, phones=after.gate.channels(topic))
    assert sorted(sent) == [("a", "grades"), ("b", "hour")]
    phone = resume(after, token)
    assert post(phone, "status")["key"] == key
    data = phone.get("/api/state", headers=HEADERS).json
    assert data["mobile"]["until"] == first["login"] + gate.LIFETIME
    assert previous[1]["expires"] == previous[1]["last"] + gate.IDLE
    resume(after, digest(token), 401)
    resume(after, first["id"], 401)
    site.panel.phones.close()
    after.admin("revoke", id=first["id"])
    again = restart(after)
    resume(again, token, 401)
    resume(again, cookie(b))
    assert [d["id"] for d in again.admin()] == [second["id"]]
    assert again.panel.phones.active_topics() == ["hour"]


def test_restore_paired_phone_but_never_pending_ticket(site: Site, tickets: list[str]) -> None:
    issued = site.gate.manage("pair", {})
    client = site.app.test_client()
    assert client.post("/api/auth", headers=HEADERS, json={"pair": tickets[-1]}).status_code == 200
    site.gate.manage("pair", {})
    after = restart(site)
    resume(after, cookie(client))
    (device,) = after.admin()
    assert device["paired"] and device["id"] == issued["pending"]
    assert "pending" not in after.gate.manage("status", {})
    for ticket in tickets:
        response = after.app.test_client().post("/api/auth", headers=HEADERS, json={"pair": ticket})
        assert response.status_code == 401


@pytest.mark.parametrize("action", ["logout", "revoke_all", "rotate", "disable", "pause"])
def test_logout_and_migration_do_not_restore(site: Site, action: str) -> None:
    phone = site.join(Browser())
    token = cookie(phone)
    home = site.panel.config.home
    if action == "logout":
        assert phone.post("/api/mobile/logout", headers=HEADERS).status_code == 200
    elif action == "pause":
        site.panel.phones.pause()
    elif action == "disable":
        mobile.disable(home)
    else:
        site.admin(action)
    assert not (home / DEVICES).exists()
    after = restart(site)
    assert not after.admin() and not after.gate.channels("grades")
    resume(after, token, 401)


@pytest.mark.parametrize("action", ["unsubscribe", "push_remove", "push_rules", "topics"])
def test_durable_permission_changes(site: Site, action: str) -> None:
    phone = site.join(Browser())
    (device,) = site.admin()
    before = restart(site)
    other = resume(before, cookie(phone))
    if action in ("unsubscribe", "topics"):
        post(other, action, topics=[])
    else:
        before.admin(action, id=device["id"], topics=[])
    after = restart(before, clean=False)
    info = post(resume(after, cookie(phone)), "status")
    assert info["subscribed"] == (action in ("push_rules", "topics"))
    assert not after.panel.phones.active_topics()
    assert after.admin()[0]["id"] == device["id"]


def test_timers_use_elapsed_wall_time_across_boot(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = now = 1_800_000_000.0
    ticks = 100.0
    monkeypatch.setattr(gate, "time", SimpleNamespace(monotonic=lambda: ticks))
    monkeypatch.setattr(gate, "wall_clock", lambda: now)
    first = restart(site)
    one = cookie(first.join(Browser()))
    two = cookie(first.join())
    now += gate.IDLE - 1
    ticks = 2.0
    after = restart(first)
    resume(after, two)
    now += 1
    after = restart(after)
    resume(after, one, 401)
    resume(after, two)
    assert not after.gate.channels("day")
    while now < started + gate.LIFETIME:
        now = min(started + gate.LIFETIME, now + 6 * 86400)
        after = restart(after)
        resume(after, two, 401 if now == started + gate.LIFETIME else 200)
    assert not (after.panel.config.home / DEVICES).exists()


def test_background_check_prunes_expired_subscriptions(
    site: Site, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = 123.0
    monkeypatch.setattr(gate, "time", SimpleNamespace(monotonic=lambda: ticks))
    before = restart(site)
    phone = before.join(Browser())
    ticks += gate.IDLE
    assert not before.gate.channels("grades")
    assert not (config.home / DEVICES).exists()
    resume(restart(before, clean=False), cookie(phone), 401)


def test_rapid_polling_is_coalesced_and_close_flushes(
    site: Site, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticks = 200.0
    monkeypatch.setattr(gate, "time", SimpleNamespace(monotonic=lambda: ticks))
    before = restart(site)
    phone = before.join()
    path = config.home / DEVICES
    initial = path.read_bytes()
    for _ in range(5):
        ticks += 1
        assert phone.get("/api/state", headers=HEADERS).status_code == 200
    assert path.read_bytes() == initial
    ticks += gate.TOUCH_INTERVAL
    assert phone.get("/api/state", headers=HEADERS).status_code == 200
    saved = path.read_bytes()
    assert saved != initial
    ticks += 1
    assert phone.get("/api/state", headers=HEADERS).status_code == 200
    before.panel.phones.close()
    assert path.read_bytes() != saved


@pytest.mark.parametrize("status", [201, 404, 410, 429])
def test_revoked_or_rate_limited_provider_survives_shutdown(
    site: Site, status: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = site.join(Browser())
    monkeypatch.setattr(Sender, "deliver", lambda *_: status)
    post(phone, "test", 200 if status == 201 else 400)
    after = restart(site, clean=False)
    client = resume(after, cookie(phone))
    info = post(client, "status")
    assert info["subscribed"] == (status not in (404, 410))
    assert bool(info["sent"]) == (status == 201)
    if status in (201, 429):
        assert ("30 秒" if status == 201 else "限流") in post(client, "test", 400)["error"]


@pytest.mark.parametrize("key", ["missing", "changed", "broken"])
def test_signing_key_change_drops_only_the_subscription(
    site: Site, config: Config, key: str
) -> None:
    phone = site.join(Browser())
    path = config.home / "webpush.enc"
    path.unlink()
    if key == "changed":
        Sender(config, SETTINGS.origin)
    elif key == "broken":
        path.write_bytes(b"broken")
    after = restart(site)
    resume(after, cookie(phone))
    info = after.admin()[0]["push"]
    assert not info["subscribed"] and "密钥" in info["problem"]
    assert not after.panel.phones.active_topics()
    if key == "missing":
        assert not path.exists()


def test_load_fails_closed_and_desktop_can_reset(site: Site, config: Config) -> None:
    phone = site.join(Browser())
    token = cookie(phone)
    site.panel.phones.close()
    path = config.home / DEVICES
    saved = path.read_bytes()
    for item in (SETTINGS.rotate()[0], replace(SETTINGS, origin="https://other.example.com")):
        with pytest.raises(ConfigError, match="设备记录"):
            gate.MobileGate(config, item)
    with pytest.raises(ConfigError, match="设备记录"):
        gate.MobileGate(replace(config, key="x" * 40), SETTINGS)
    assert path.read_bytes() == saved
    path.write_bytes(b"corrupted")
    panel = Panel(Monitor(config))
    assert panel.phones.start() is None
    target = panel.phones.manage({"action": "status"})["target"]
    panel.phones.manage({"action": "rotate", "target": target})
    assert not path.exists()
    changed = Mobile.load(config.home)
    assert changed and changed != SETTINGS
    new = gate.MobileGate(config, changed)
    assert not new.manage("status", {})["devices"]
    client = create_app(panel, mobile=new).test_client()
    client.set_cookie(gate.COOKIE, token, domain=DOMAIN)
    assert client.get("/api/state", headers=HEADERS).status_code == 401


def test_old_delivery_cannot_resurrect_device(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    phone = site.join(Browser())
    (channel,) = site.gate.channels("day").values()

    def during_send(self: Sender, sub: Subscription, topic: str, ttl: int) -> int:
        site.admin("revoke_all")
        return 410

    monkeypatch.setattr(Sender, "deliver", during_send)
    with pytest.raises(NotifyError):
        channel.send()
    after = restart(site)
    resume(after, cookie(phone), 401)
    assert not after.admin()


def test_stale_writer_and_unsaved_login_are_rejected(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    phone = site.join(Browser())
    old = restart(site, clean=False)
    device_id = site.admin()[0]["id"]
    old.admin("revoke_all")
    with pytest.raises(ConfigError, match="变更"):
        site.gate.manage("rename", {"id": device_id, "name": "旧设备"})
    new = restart(old)
    resume(new, cookie(phone), 401)

    def deny(path: Path, data: bytes) -> None:
        raise PermissionError

    monkeypatch.setattr(devices, "write_private", deny)
    reply = new.app.test_client().post("/api/auth", headers=HEADERS, json={"token": CODE})
    assert reply.status_code == 400 and "Set-Cookie" not in reply.headers
    assert not new.gate.origin()


def test_device_limit_evicts_the_least_recent_even_after_restart(site: Site) -> None:
    tokens = [cookie(site.join()) for _ in range(gate.LIMIT)]
    after = restart(site)
    resume(after, tokens[0])
    after.join()
    again = restart(after)
    resume(again, tokens[0])
    resume(again, tokens[1], 401)
    assert len(again.admin()) == gate.LIMIT


def test_listener_ready_before_background_checks(
    config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        item = replace(SETTINGS, port=sock.getsockname()[1])
    item.save(config.home)
    panel = Panel(Monitor(config))
    access = gate.MobileGate(config, item)
    client = create_app(panel, mobile=access).test_client()
    login(client)
    key = post(client, "status")["key"]
    post(client, "subscribe", key=key, subscription=Browser().data)
    access.close()
    observed = []
    monkeypatch.setattr(Panel, "start", lambda panel: observed.append(panel.phones.active_topics()))
    with web.hosting(config):
        assert observed and "grades" in observed[0]
