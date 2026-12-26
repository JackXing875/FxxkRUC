"""连服务器：登录、运行命令，以及各种连不上的说法。

这里的服务器由 asyncssh 开在本机上。真的 Linux 服务器由 test_server_live.py 检查。
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncssh
import pytest

from ruc_score.errors import ServerError
from ruc_score.remote import ssh
from ruc_score.remote.ssh import (
    Address,
    Connection,
    Dropped,
    Key,
    LoginRefused,
    Unfamiliar,
    connect,
    host_key,
    met,
)

PASSWORD = "pass-word-1"


class Sshd:
    """本机上的 SSH 服务器，认得几条假的命令。"""

    def __init__(self) -> None:
        self._private = Key.generate()
        self.key = Key.public(self._private.line)
        self.keys: list[Key] = []
        self.passwords = True
        self.tried: list[str] = []
        self.address = Address("127.0.0.1", 0, "root")
        self._listener: asyncssh.SSHAcceptor | None = None

    def start(self) -> None:
        sshd = self

        class Door(asyncssh.SSHServer):
            def begin_auth(self, username: str) -> bool:
                return True

            def password_auth_supported(self) -> bool:
                return sshd.passwords

            def validate_password(self, username: str, password: str) -> bool:
                sshd.tried.append(password)
                return (username, password) == ("root", PASSWORD)

            def public_key_auth_supported(self) -> bool:
                return True

            def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
                return any(key.public_data == one.raw.public_data for one in sshd.keys)

        async def listen() -> asyncssh.SSHAcceptor:
            return await asyncssh.create_server(
                Door,
                "127.0.0.1",
                0,
                server_host_keys=[self._private.raw],
                process_factory=_obey,
                encoding=None,
            )

        self._listener = _now(listen())
        self.address = Address("127.0.0.1", self._listener.get_port(), "root")

    def stop(self) -> None:
        async def close() -> None:
            assert self._listener
            self._listener.close()

        _now(close())


def _now(job: Any) -> Any:
    return asyncio.run_coroutine_threadsafe(job, ssh._running_loop()).result(10)


async def _obey(process: asyncssh.SSHServerProcess[bytes]) -> None:
    command = process.command or ""
    if command == "cat":
        process.stdout.write(await process.stdin.read())
    if command == "fail":
        process.stdout.write("一行输出\n\n".encode())
        process.stderr.write("警告\n磁盘满了\n".encode())
    if command == "ask":
        assert await process.stdin.readline() == b"plan\n"
        process.stdout.write(b"wait\nconfirm\n")
        process.stdout.write(await process.stdin.readline())
    if command == "count":
        for piece in ("一\n二", "\n三\n", "没有换行"):
            process.stdout.write(piece.encode())
            await asyncio.sleep(0.02)
    if command == "flood":
        process.stdout.write(b"x" * 100_000)
    if command == "hang":
        await asyncio.sleep(30)
    if command == "vanish":
        process.get_extra_info("connection").abort()
        return
    process.exit(3 if command == "fail" else 0)


@pytest.fixture
def sshd() -> Iterator[Sshd]:
    server = Sshd()
    server.start()
    yield server
    server.stop()


@pytest.fixture
def connection(sshd: Sshd) -> Iterator[Connection]:
    connection = connect(sshd.address, sshd.key, password=PASSWORD)
    yield connection
    connection.close()


# ---- 填写的地址 ----


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        (("1.2.3.4", "", "root"), ("1.2.3.4", 22, "root")),
        (("  1.2.3.4 ", "2222", " ubuntu "), ("1.2.3.4", 2222, "ubuntu")),
        (("ubuntu@1.2.3.4", "22", "root"), ("1.2.3.4", 22, "ubuntu")),
        (("1.2.3.4:2222", "22", "root"), ("1.2.3.4", 2222, "root")),
        (("ssh root@my.host.cn -p 2222", "22", "x"), ("my.host.cn", 2222, "root")),
        (("ssh -p 2222 -l ubuntu my.host.cn", "22", "x"), ("my.host.cn", 2222, "ubuntu")),
        (("[2001:db8::1]:2222", "", "root"), ("2001:db8::1", 2222, "root")),
        (("2001:db8::1", "22", "root"), ("2001:db8::1", 22, "root")),
    ],
)
def test_addresses_people_type(typed: tuple[str, str, str], expected: tuple[str, int, str]) -> None:
    assert Address.parse(*typed) == Address(*expected)


@pytest.mark.parametrize(
    ("typed", "problem"),
    [
        (("", "22", "root"), "请填写服务器的地址"),
        (("1.2.3.4 5.6.7.8", "22", "root"), "请填写服务器的地址"),
        (("https://1.2.3.4/", "22", "root"), "不像是服务器的地址"),
        (("-oProxyCommand=calc", "22", "root"), "不像是服务器的地址"),
        (("1.2.3.4", "99999", "root"), "端口要在 1 到 65535 之间"),
        (("1.2.3.4", "0", "root"), "端口要在 1 到 65535 之间"),
        (("1.2.3.4", "二十二", "root"), "端口要在 1 到 65535 之间"),
        (("1.2.3.4", "22", " "), "用户名"),
    ],
)
def test_addresses_that_make_no_sense(typed: tuple[str, str, str], problem: str) -> None:
    with pytest.raises(ServerError, match=problem):
        Address.parse(*typed)


# ---- 私钥文件 ----


def test_private_key_files() -> None:
    key = Key.generate()
    assert Key.private(key.secret).fingerprint == key.fingerprint
    locked = key.raw.export_private_key("openssh", passphrase="open").decode()
    assert Key.private(locked, "open").fingerprint == key.fingerprint
    old = asyncssh.generate_private_key("ecdsa-sha2-nistp256")
    assert Key.private(old.export_private_key("pkcs1-pem").decode()).kind == "ecdsa"


@pytest.mark.parametrize(
    ("text", "passphrase", "problem"),
    [
        ("PuTTY-User-Key-File-3: ssh-ed25519\n", "", "PuTTYgen"),
        ("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5 me@home", "", "这是公钥"),
        ("你好", "", "不是能用的私钥"),
        (
            "-----BEGIN OPENSSH PRIVATE KEY-----\n字\n-----END OPENSSH PRIVATE KEY-----",
            "",
            "不是能用",
        ),
        ("", "", "不是能用的私钥"),
    ],
)
def test_files_that_are_not_private_keys(text: str, passphrase: str, problem: str) -> None:
    with pytest.raises(ServerError, match=problem):
        Key.private(text, passphrase)


@pytest.mark.parametrize("kind", ["openssh", "pkcs8-pem"])
def test_key_with_a_passphrase(kind: str) -> None:
    locked = Key.generate().raw.export_private_key(kind, passphrase="open").decode()
    with pytest.raises(ServerError, match="有密码，请填上"):
        Key.private(locked)
    with pytest.raises(ServerError, match="私钥的密码不对"):
        Key.private(locked, "wrong")


# ---- 登录 ----


def test_login_with_a_password(sshd: Sshd) -> None:
    assert host_key(sshd.address).fingerprint == sshd.key.fingerprint
    assert sshd.tried == [], "看指纹的时候还不能把密码交出去"
    connect(sshd.address, sshd.key, password=PASSWORD).close()


def test_login_with_a_key(sshd: Sshd) -> None:
    mine = Key.generate()
    with pytest.raises(LoginRefused):
        connect(sshd.address, sshd.key, key=mine)
    sshd.keys.append(Key.public(mine.line))
    connect(sshd.address, sshd.key, key=mine).close()


def test_wrong_password(sshd: Sshd) -> None:
    with pytest.raises(LoginRefused, match="用户名、密码或私钥不对"):
        connect(sshd.address, sshd.key, password="wrong")
    assert set(sshd.tried) == {"wrong"}
    assert len(sshd.tried) <= 2, "试多了会被服务器封掉"


def test_server_that_only_takes_keys(sshd: Sshd) -> None:
    sshd.passwords = False
    with pytest.raises(LoginRefused, match="不能用密码登录，请换成私钥"):
        connect(sshd.address, sshd.key, password=PASSWORD)


def test_never_talks_to_an_impostor(sshd: Sshd) -> None:
    with pytest.raises(Unfamiliar, match="指纹和上次不一样"):
        connect(sshd.address, Key.public(Key.generate().line), password=PASSWORD)
    assert sshd.tried == []


def test_nothing_there() -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))  # 占着，但是不听，连它会被拒绝
        address = Address("127.0.0.1", busy.getsockname()[1], "root")
        with pytest.raises(ServerError, match=r"端口上没有 SSH|一直没有回应"):
            host_key(address)


def test_something_else_is_there() -> None:
    with socket.create_server(("127.0.0.1", 0)) as web:

        def answer() -> None:
            line, _ = web.accept()
            with line:
                line.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

        threading.Thread(target=answer, daemon=True).start()
        with pytest.raises(ServerError, match="好像不是 SSH"):
            host_key(Address("127.0.0.1", web.getsockname()[1], "root"))


def test_silent_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ssh, "CONNECT_SECONDS", 0.3)
    problem = pytest.raises(ServerError, match=r"一直没有回应.*防火墙")
    with socket.create_server(("127.0.0.1", 0)) as silent, problem:
        host_key(Address("127.0.0.1", silent.getsockname()[1], "root"))


def test_known_from_other_software(sshd: Sshd, tmp_path: Path) -> None:
    hosts = tmp_path / "known_hosts"
    assert met(sshd.address, sshd.key, hosts) == "never"
    public = " ".join(sshd.key.line.split()[:2])
    hosts.write_text(f"[127.0.0.1]:{sshd.address.port} {public}\n", encoding="utf-8")
    assert met(sshd.address, sshd.key, hosts) == "same"
    assert met(sshd.address, Key.generate(), hosts) == "changed", "要提醒，不能说是第一次连接"
    another_kind = Key(asyncssh.generate_private_key("ecdsa-sha2-nistp256"))
    assert met(sshd.address, another_kind, hosts) == "never", "比不出来"
    assert met(Address("127.0.0.2", sshd.address.port, "root"), sshd.key, hosts) == "never"


def test_only_met_on_another_port(sshd: Sshd, tmp_path: Path) -> None:
    """以前连的是同一个地址的 22 端口，后面可能是另一台机器，例如实验室的网关。"""
    hosts = tmp_path / "known_hosts"
    for key, expected in ((Key.generate(), "never"), (sshd.key, "same")):
        hosts.write_text(f"127.0.0.1 {' '.join(key.line.split()[:2])}\n", encoding="utf-8")
        assert met(sshd.address, sshd.key, hosts) == expected


# ---- 运行命令 ----


def test_bytes_go_through_unchanged(connection: Connection) -> None:
    data = bytes(range(256)) * 1000
    done = connection.run("cat", data=data)
    assert done.ok
    assert done.raw == data


def test_failure_has_a_reason(connection: Connection) -> None:
    done = connection.run("fail")
    assert (done.code, done.ok, done.reason) == (3, False, "磁盘满了")


@pytest.mark.parametrize("accept", [True, False])
def test_decision_can_use_another_channel(connection: Connection, accept: bool) -> None:
    def verify() -> bool:
        assert connection.run("cat", data=b"another", timeout=3).raw == b"another"
        return accept

    assert connection.peer == "127.0.0.1"
    done = connection.run("ask", data=b"plan\n", decision=("confirm", verify), timeout=6)
    assert done.ok and done.output.splitlines() == [
        "wait",
        "confirm",
        "commit" if accept else "rollback",
    ]


def test_tells_line_by_line(connection: Connection) -> None:
    lines: list[str] = []
    assert connection.run("count", on_line=lines.append).ok
    assert lines == ["一", "二", "三"]


def test_connection_breaks_in_the_middle(connection: Connection) -> None:
    with pytest.raises(Dropped, match="连接断了"):
        connection.run("vanish")
    with pytest.raises(ServerError):
        connection.run("cat")
    assert connection.closed


def test_command_that_never_ends(connection: Connection) -> None:
    with pytest.raises(ServerError, match="太久没有回应"):
        connection.run("hang", timeout=0.2)
    assert connection.run("cat", data=b"x").raw == b"x", "别的命令不受影响"


def test_server_that_does_not_let_go(
    connection: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenSSH 要等命令结束了才关上。命令卡住的时候，时限也要管用。"""

    async def never(_: object) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(asyncssh.SSHClientProcess, "wait_closed", never)
    monkeypatch.setattr(ssh, "PARTING_SECONDS", 0.1, raising=False)
    started = time.monotonic()
    with pytest.raises(ServerError, match="太久没有回应"):
        connection.run("hang", timeout=0.2)
    assert time.monotonic() - started < 5


def test_does_not_swallow_everything(
    connection: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ssh, "LIMIT", 1000)
    with pytest.raises(Dropped, match="输出太长了"):
        connection.run("flood")


def test_stopping_halfway(connection: Connection) -> None:
    """本人点了取消，正在说进度的那一行里就会抛出来。"""

    def give_up(line: str) -> None:
        raise RuntimeError(line)

    with pytest.raises(RuntimeError, match="一"):
        connection.run("count", on_line=give_up)


def test_log_says_nothing_about_the_server(sshd: Sshd, caplog: pytest.LogCaptureFixture) -> None:
    """日志是要贴给别人看的。"""
    caplog.set_level(logging.DEBUG)
    connection = connect(sshd.address, sshd.key, password=PASSWORD)
    connection.run("cat", data=b"x")
    connection.close()
    assert not [record for record in caplog.records if record.name.startswith("asyncssh")]
