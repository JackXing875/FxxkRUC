"""只使用临时文件、虚构域名和替身服务。不会改动本机系统服务或发起公网签发。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ruc_score.errors import ConfigError, ServerError
from ruc_score.mobile import Mobile
from ruc_score.remote import caddy_host as host
from ruc_score.remote import https, ssh
from ruc_score.remote.link import Reply
from ruc_score.remote.place import Place

DOMAIN = "score.example.com"
ORIGIN = "https://" + DOMAIN
ITEM = Mobile(ORIGIN, 18765, "a" * 64, "b" * 64)
PLAN = {
    "domain": DOMAIN,
    "port": ITEM.port,
    "peer": "192.0.2.1",
    "config": ITEM.caddyfile(),
    "live": True,
    "mode": "dedicated",
}
REPORT = {
    "records": ["192.0.2.1"],
    "ports": {"80": "free", "443": "free"},
    "mode": "dedicated",
    "installed": False,
    "binary": "",
    "matched": True,
    "problems": [],
}
ENTRY = {"target": "live", "origin": ORIGIN, "port": ITEM.port, "listening": True}
BODY = {
    **ENTRY,
    "user": "root",
    "password": "once",
    "confirmed": True,
    "mode": "dedicated",
    "action": "deploy",
}


def test_dns_matches_every_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host, "run", lambda *args, **opts: "3: eth0 inet6 2606:4700:4700::1111/64")
    found = ["8.8.8.8", "2606:4700:4700::1111"]
    monkeypatch.setattr(
        host.socket, "getaddrinfo", lambda *args, **opts: [(0, 0, 0, 0, (ip, 443)) for ip in found]
    )
    assert host.addresses(DOMAIN, "8.8.8.8")[1]
    found.append("1.1.1.1")
    assert not host.addresses(DOMAIN, "8.8.8.8")[1]
    found[:] = ["127.0.0.1"]
    assert not host.addresses(DOMAIN, "127.0.0.1")[1]


@pytest.mark.parametrize(
    "address",
    [
        "https://localhost",
        "https://127.0.0.1",
        ORIGIN + ":8443",
        "http://" + DOMAIN,
        ORIGIN + "/x",
        "https://example.com\n}",
    ],
)
def test_restrict_public_site(address: str) -> None:
    with pytest.raises((ServerError, ConfigError)):
        https.settings(BODY | {"origin": address}, {"target": "live"})


def test_rejects_changed_config() -> None:
    conf = {"entrance": "e" * 32, "caddyfile": ITEM.caddyfile()}
    assert https.validated_config(conf, DOMAIN, 18765).gateway == ITEM.gateway
    for text in (
        ITEM.caddyfile() + "other.example {}",
        ITEM.caddyfile().replace("18765", "8765"),
        ITEM.caddyfile().replace("127.0.0.1", "192.0.2.5"),
    ):
        with pytest.raises(ServerError):
            https.validated_config({**conf, "caddyfile": text}, DOMAIN, 18765)


def test_ports_detect_other_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    def table(path: Path) -> str:
        if path.name not in ("tcp", "udp"):
            return ""
        tag = "0A" if path.name == "tcp" else "07"
        return "head\n 0: 00000000:01BB 00000000:0000 " + tag + " 0 0 0 1000 0 777\n"

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", table)
        result = host.ports(18765, "")
    assert result == {"80": "free", "443": "busy", "443/udp": "busy", "18765": "free"}


def test_wrong_archive_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(host.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        host.urllib.request, "urlopen", lambda *a, **kw: host.io.BytesIO(b"changed")
    )
    with pytest.raises(host.Refused, match="校验"):
        host.download()


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """重定向全部写入位置和系统操作，保留部署及回滚逻辑。"""
    for name, child in (
        ("BASE", "etc"),
        ("MAIN", "Caddyfile"),
        ("UNIT", "test.service"),
        ("BINARY", "caddy"),
    ):
        monkeypatch.setattr(host, name, tmp_path / child)
    monkeypatch.setattr(host, "SITE", host.BASE / "site")
    monkeypatch.setattr(host, "IMPORT", f"import {host.SITE}")
    calls = []
    state = SimpleNamespace(calls=calls, fail="", accept=True, running=False, report=REPORT.copy())

    def command(*args: str, **kw: object) -> str:
        calls.append(args)
        if state.fail and state.fail in args:
            state.fail = ""
            raise host.Refused("测试故障")
        return "v2.11.9" if "version" in args else ""

    def service(unit: str, field: str) -> str:
        if field == "ActiveState" and state.running:
            return "active"
        return ""

    def check_path(path: Path) -> None:
        assert path.is_relative_to(tmp_path)

    def snapshot(path: Path) -> host.Snapshot | None:
        check_path(path)
        if not path.exists():
            return None
        return host.Snapshot(path.read_bytes(), modes[path], 0)

    def write(self: host.Snapshot, path: Path) -> None:
        check_path(path)
        path.write_bytes(self.content)
        modes[path] = self.mode

    modes = {host.MAIN: 0o644}
    monkeypatch.setattr(host.Snapshot, "read", staticmethod(snapshot))
    monkeypatch.setattr(host.Snapshot, "write", write)
    monkeypatch.setattr(host, "safe_directory", check_path)
    monkeypatch.setattr(host, "caddy_group", lambda: 0)
    monkeypatch.setattr(host, "inspect", lambda plan: state.report)
    monkeypatch.setattr(host, "service", service)
    monkeypatch.setattr(host, "run", command)
    monkeypatch.setattr(host, "download", lambda: b"program")
    monkeypatch.setattr(host, "approval", lambda: state.accept)
    return state


@pytest.mark.parametrize("failed", ["validate", "enable", "start", "verify"])
def test_new_service_unwinds_in_reverse(machine: SimpleNamespace, failed: str) -> None:
    machine.fail = failed
    machine.accept = False
    assert host.apply(PLAN)["rollback"]
    assert not any(path.exists() for path in (host.UNIT, host.SITE, host.BASE, host.BINARY))
    if failed == "verify":
        assert ("systemctl", "stop", host.UNIT.name) in machine.calls
        assert ("systemctl", "disable", host.UNIT.name) in machine.calls


def test_service_recovery_errors_still_restore_config(machine: SimpleNamespace) -> None:
    machine.accept = False
    machine.fail = "stop"
    result = host.apply(PLAN)
    assert not result["rollback"] and not host.SITE.exists()
    assert ("systemctl", "disable", host.UNIT.name) in machine.calls


def test_preflight_aborts_before_changes(machine: SimpleNamespace) -> None:
    machine.report["problems"] = ["端口冲突"]
    with pytest.raises(host.Refused, match="端口冲突"):
        host.apply(PLAN)
    assert not machine.calls and not host.BASE.exists()


def test_shared_caddy_preserves_other_sites_and_is_idempotent(machine: SimpleNamespace) -> None:
    original = b"other.example.net {\n respond 204\n}\n"
    host.MAIN.write_bytes(original)
    machine.report["mode"] = "shared"
    plan = PLAN | {"mode": "shared"}
    machine.fail = "reload"
    assert host.apply(plan)["rollback"]
    assert host.MAIN.read_bytes() == original and not host.SITE.exists()
    assert machine.calls.count(("systemctl", "reload", host.SHARED)) == 2
    assert host.apply(plan)["ok"]
    old = host.SITE.read_bytes()
    machine.accept = False
    changed = plan | {"config": ITEM.caddyfile().replace(ITEM.gateway, "f" * 64)}
    assert host.apply(changed)["rollback"]
    assert host.SITE.read_bytes() == old
    main = host.MAIN.read_bytes()
    assert main.startswith(original) and main.count(host.IMPORT.encode()) == 1
    assert ITEM.gateway.encode() not in main
    assert not host.UNIT.exists()


def test_unmanaged_file_never_overwritten(machine: SimpleNamespace) -> None:
    host.UNIT.write_text("belongs to another service")
    assert host.apply(PLAN)["rollback"]
    assert host.UNIT.read_text() == "belongs to another service"
    assert not host.SITE.exists()


def test_partial_recovery_is_explicit(
    machine: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def updated() -> bool:
        host.SITE.write_text("edited independently")
        return False

    monkeypatch.setattr(host, "approval", updated)
    result = host.apply(PLAN)
    assert not result["rollback"] and "回滚未完成" in result["error"]
    assert host.SITE.read_text() == "edited independently"


def test_ssh_admin_is_pinned_and_secrets_not_in_command(monkeypatch: pytest.MonkeyPatch) -> None:
    key = ssh.Key.generate()
    place = Place("there", "id", 1, "server.example.com", 2222, "ruc-score", key.line, "00")

    def connect(address: ssh.Address, host_key: ssh.Key, **kw: object) -> object:
        assert (
            address == ssh.Address(place.host, 2222, "root")
            and host_key.fingerprint == key.fingerprint
        )
        assert kw["password"] == BODY["password"]
        return SimpleNamespace(address=address, run=run)

    def run(*args: str, **kw: object) -> ssh.Done:
        assert ITEM.gateway not in " ".join(args)
        assert ITEM.gateway in str(kw["data"])
        return ssh.Done(0, (host.RESULT + '{"ok":true}').encode(), "")

    monkeypatch.setattr(ssh, "connect", connect)
    line = https.administrator(place, {**BODY, "address": "other.example.com", "port": 22})
    assert https.execute(line, PLAN, verify=lambda: True)["ok"]


@pytest.mark.parametrize("existing", [True, False])
@pytest.mark.parametrize("success", [True, False])
def test_approval_requires_verified_qr(
    existing: bool, success: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def relay(method: str, path: str, body: bytes, **kw: object) -> Reply:
        assert path == https.CONTROL and method == "POST"
        request = json.loads(body)
        assert "password" not in request and "key" not in request
        action = request["action"]
        calls.append(action)
        data = {
            "status": ENTRY if existing else {"target": "off"},
            "provision": ENTRY,
            "disable": {},
            "config": {"entrance": "c" * 32, "caddyfile": ITEM.caddyfile()},
            "pair": {"qr": "png", "pending": "pending"},
        }[action]
        return Reply(200, json.dumps(data).encode())

    def execute(line: object, plan: dict, **kwargs: object) -> dict:
        if "verify" not in kwargs:
            return REPORT
        assert plan["config"] == ITEM.caddyfile()
        if not kwargs["verify"]():
            raise ServerError("已回滚本次更改")
        return {"ok": True}

    def check(item: Mobile, entrance: str) -> dict:
        assert item.gateway == ITEM.gateway and entrance == "c" * 32
        if not success:
            raise ConfigError("证书验证失败")
        return {"expires": 123}

    class Closed:
        closed = False

        def close(self) -> None:
            self.closed = True

    admin = Closed()
    monkeypatch.setattr(https, "execute", execute)
    monkeypatch.setattr(https, "administrator", lambda *a: admin)
    monkeypatch.setattr(https, "check_site", check)
    monkeypatch.setattr(https, "WAIT", 0.01)
    monkeypatch.setattr(https, "RETRY", 0.02)
    link = SimpleNamespace(connection=lambda: SimpleNamespace(peer="192.0.2.1"))
    controller = https.HTTPS(SimpleNamespace(relay=relay))
    controller.busy = True
    body = BODY if existing else BODY | {"target": "off"}
    if success:
        assert controller.request(None, link, body)["qr"] == "png"
        assert calls[-1] == "pair" and "disable" not in calls
    else:
        with pytest.raises(ServerError, match=r"证书验证失败.*回滚"):
            controller.request(None, link, body)
        assert "pair" not in calls and ("disable" in calls) != existing
    assert admin.closed
