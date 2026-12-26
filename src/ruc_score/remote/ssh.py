"""用 SSH 连服务器：登录，运行命令。

asyncssh 是异步的，程序的其余部分都是普通线程，所以它单独待在一个线程里，
外面调用时等它做完。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shlex
import socket
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import CancelledError
from dataclasses import dataclass
from pathlib import Path
from threading import Lock, Thread
from typing import Any, Literal, TypeVar, cast

import asyncssh

from ruc_score.errors import ServerError

T = TypeVar("T")

CONNECT_SECONDS = 15
KEEPALIVE_SECONDS = 15
KEEPALIVE_MISSES = 2
"""这么多次没有回音，就当作断了：电脑睡醒以后，原来的连接看着还在，其实已经没用了。"""
PARTING_SECONDS = 3
"""不等一条命令了，给它这么久收尾。"""
LIMIT = 8 * 1024 * 1024
"""服务器一次最多说这么多。再多就是出错了，不能一直收下去。"""

KEY_NAME = "RUC-Score"

# 它会把地址、用户名和运行的每一条命令写进日志，而日志是要贴给别人看的
logging.getLogger("asyncssh").setLevel(logging.WARNING)


class LoginRefused(ServerError):
    """服务器不让登录。"""


class Unfamiliar(ServerError):
    """服务器的指纹和上次不一样。"""


class Dropped(ServerError):
    """说到一半，连接断了。"""


@dataclass(frozen=True)
class Address:
    host: str
    port: int
    user: str

    @classmethod
    def parse(cls, text: str, port: object = "", user: str = "") -> Address:
        """``text`` 可以只是地址，也可以是整条 ``ssh root@1.2.3.4 -p 2222``。"""
        words = text.split()
        if words[:1] == ["ssh"]:
            del words[0]
            for flag in ("-p", "-l"):
                if flag in words[:-1]:
                    at = words.index(flag)
                    port, user = (words[at + 1], user) if flag == "-p" else (port, words[at + 1])
                    del words[at : at + 2]
        if len(words) != 1:
            raise ServerError("请填写服务器的地址，例如 1.2.3.4")
        name, _, host = words[0].rpartition("@")
        with_port = re.fullmatch(r"\[(.+)\]:(\d+)|([^:]+):(\d+)", host)
        if with_port:
            host, port = with_port[1] or with_port[3], with_port[2] or with_port[4]
        host = host.strip("[]")
        if not re.fullmatch(r"[\w.:%-]+", host) or host.startswith("-"):
            raise ServerError(f"{host!r} 不像是服务器的地址")
        typed = str(port).strip() or "22"
        number = int(typed) if re.fullmatch(r"\d{1,5}", typed) else 0
        if not 0 < number < 65536:
            raise ServerError(f"端口要在 1 到 65535 之间，现在是 {typed}")
        user = (name or user).strip()
        if not user:
            raise ServerError("请填写登录服务器用的用户名")
        return cls(host, number, user)

    def __str__(self) -> str:
        return self.host if self.port == 22 else f"{self.host}:{self.port}"


@dataclass(frozen=True)
class Key:
    """服务器的身份，或者登录用的钥匙。"""

    raw: asyncssh.SSHKey

    @classmethod
    def generate(cls) -> Key:
        """给这台电脑用的新钥匙。名字里有日期，以后在服务器上看得出是哪一把。"""
        name = time.strftime(f"{KEY_NAME}-%Y%m%d")
        return cls(asyncssh.generate_private_key("ssh-ed25519", comment=name))

    @classmethod
    def private(cls, text: str, passphrase: str = "") -> Key:
        """读本人选的私钥文件。"""
        if "PuTTY-User-Key-File" in text:
            raise ServerError("这是 PuTTY 格式的私钥，请用 PuTTYgen 导出成 OpenSSH 格式再选")
        if text.startswith(("ssh-", "ecdsa-")):
            raise ServerError("这是公钥，请选另一个名字里没有 .pub 的文件")
        try:
            return cls(asyncssh.import_private_key(text, passphrase or None))
        except asyncssh.KeyEncryptionError:
            raise ServerError("私钥的密码不对") from None
        except (UnicodeError, ValueError) as exc:
            if "Passphrase must" in str(exc):
                raise ServerError("这个私钥有密码，请填上") from None
            if "decrypt" in str(exc):
                raise ServerError("私钥的密码不对") from None
            raise ServerError("这不是能用的私钥文件") from None

    @classmethod
    def public(cls, text: str) -> Key:
        return cls(asyncssh.import_public_key(text))

    @property
    def fingerprint(self) -> str:
        return self.raw.get_fingerprint()

    @property
    def kind(self) -> str:
        """哪一种，也是服务器上存它的文件名里的那一段，例如 ed25519。"""
        name = self.raw.get_algorithm()
        return "ecdsa" if name.startswith("ecdsa") else name.removeprefix("ssh-")

    @property
    def line(self) -> str:
        """公钥，写成 ``authorized_keys`` 里的一行。"""
        return self.raw.export_public_key("openssh").decode().strip()

    @property
    def secret(self) -> str:
        return self.raw.export_private_key("openssh").decode()


@dataclass(frozen=True)
class Done:
    """一条命令的结果。"""

    code: int
    raw: bytes
    error: str

    @property
    def ok(self) -> bool:
        return self.code == 0

    @property
    def output(self) -> str:
        return self.raw.decode("utf-8", "replace")

    @property
    def reason(self) -> str:
        """失败的原因：最后一行有内容的话。"""
        lines = [line.strip() for line in f"{self.output}\n{self.error}".splitlines()]
        return next((line for line in reversed(lines) if line), f"退出码 {self.code}")


class Connection:
    """登录好的连接。"""

    def __init__(self, raw: asyncssh.SSHClientConnection, address: Address) -> None:
        self._raw = raw
        self.address = address

    @property
    def closed(self) -> bool:
        return self._raw.is_closed()

    @property
    def peer(self) -> str:
        """核对域名时只信任本条已认证的 SSH 连接实际连到的地址。"""
        return str(self._raw.get_extra_info("peername")[0])

    def run(
        self,
        *command: str,
        data: bytes = b"",
        timeout: float = 60,
        on_line: Callable[[str], None] | None = None,
        decision: tuple[str, Callable[[], bool]] | None = None,
    ) -> Done:
        """运行一条命令，等它结束。``on_line`` 每收到一行输出就调用一次。"""
        job = _run(self._raw, shlex.join(command), data, on_line, decision)
        return _wait(job, timeout, self.address, late="服务器太久没有回应，先不等了")

    def close(self) -> None:
        async def leave() -> None:
            self._raw.close()
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._raw.wait_closed(), 3)

        with contextlib.suppress(ServerError):
            _wait(leave(), 5, self.address)


def host_key(address: Address) -> Key:
    """服务器的身份。这时还没有把任何密码交给它。"""

    async def ask() -> asyncssh.SSHKey | None:
        return await asyncssh.get_server_host_key(address.host, address.port, config=None)

    try:
        found = _wait(ask(), CONNECT_SECONDS, address)
    except Dropped:
        found = None
    if found is None:
        raise ServerError(f"{address} 上的好像不是 SSH，看看地址和端口有没有写错")
    return Key(found)


Met = Literal["same", "changed", "never"]


def met(address: Address, key: Key, path: Path | None = None) -> Met:
    """本人以前用别的 SSH 软件连过这个地址吗？连过的话，指纹和那时一样不一样。"""
    path = path or Path.home() / ".ssh/known_hosts"
    name = address.host if address.port == 22 else f"[{address.host}]:{address.port}"
    try:
        hosts = asyncssh.import_known_hosts(path.read_text(encoding="utf-8"))
        here, *_ = hosts.match(name, "", None)
        elsewhere, *_ = hosts.match(address.host, "", None)
    except (OSError, ValueError):
        return "never"
    if any(one.public_data == key.raw.public_data for one in [*here, *elsewhere]):
        return "same"
    # 别的端口后面可能是另一台机器，不一样也正常；记下的是另一种钥匙的话，比不出来
    return "changed" if any(Key(one).kind == key.kind for one in here) else "never"


def connect(
    address: Address, host: Key, *, password: str = "", key: Key | None = None
) -> Connection:
    """登录。服务器的身份必须是 ``host``。"""

    async def login() -> asyncssh.SSHClientConnection:
        return await asyncssh.connect(
            address.host,
            address.port,
            username=address.user,
            password=password or None,
            client_keys=[key.raw] if key else None,
            known_hosts=([host.raw], [], []),
            config=None,
            agent_path=None,
            gss_host=None,
            x509_trusted_certs=None,
            compression_algs=["zlib@openssh.com", "none"],
            connect_timeout=CONNECT_SECONDS,
            login_timeout=CONNECT_SECONDS,
            keepalive_interval=KEEPALIVE_SECONDS,
            keepalive_count_max=KEEPALIVE_MISSES,
        )

    try:
        return Connection(_wait(login(), CONNECT_SECONDS + 5, address), address)
    except LoginRefused:
        if password and not _takes_passwords(address):
            raise LoginRefused("这台服务器不能用密码登录，请换成私钥") from None
        raise


def _takes_passwords(address: Address) -> bool:
    """服务器接不接受密码。问不出来就当作接受。"""

    async def ask() -> list[str]:
        found = await asyncssh.get_server_auth_methods(
            address.host, address.port, address.user, config=None
        )
        return list(found)

    try:
        ways = _wait(ask(), CONNECT_SECONDS, address)
    except ServerError:
        return True
    return not ways or not {"password", "keyboard-interactive"}.isdisjoint(ways)


async def _run(
    raw: asyncssh.SSHClientConnection,
    command: str,
    data: bytes,
    on_line: Callable[[str], None] | None,
    decision: tuple[str, Callable[[], bool]] | None = None,
) -> Done:
    started = await raw.create_process(command, encoding=None)
    process = cast("asyncssh.SSHClientProcess[bytes]", started)
    try:
        with contextlib.suppress(BrokenPipeError):  # 命令没有读完就结束了，看它怎么说
            process.stdin.write(data)
            if not decision:
                process.stdin.write_eof()

        async def read_output() -> bytes:
            output, told = bytearray(), 0
            answered = False
            while piece := await process.stdout.read(65536):
                output += piece
                if len(output) > LIMIT:
                    raise asyncssh.ConnectionLost("输出太长了")
                while (on_line or decision) and (end := output.find(b"\n", told)) >= 0:
                    line = output[told:end].decode("utf-8", "replace")
                    told = end + 1
                    if on_line:
                        on_line(line)
                    if decision and not answered and line == decision[0]:
                        # 验证要经过另一条 SSH 通道，不能堵住事件循环。
                        answered = True
                        accepted = await asyncio.to_thread(decision[1])
                        process.stdin.write(b"commit\n" if accepted else b"rollback\n")
                        process.stdin.write_eof()
            return bytes(output)

        async def read_errors() -> str:
            text = bytearray()
            while piece := await process.stderr.read(65536):
                text = (text + piece)[-65536:]  # 只有最后几行有用
            return text.decode("utf-8", "replace")

        output, error = await asyncio.gather(read_output(), read_errors())
        await process.wait_closed()
    finally:
        # OpenSSH 要等命令结束了才关上。命令卡住的话，一直等下去，时限就不管用了
        process.close()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(process.wait_closed(), PARTING_SECONDS)
    if process.returncode is None:
        raise asyncssh.ConnectionLost("命令还没有结束，连接就断了")
    return Done(process.returncode, output, error)


# ---- 异步的部分 ----

_loop: asyncio.AbstractEventLoop | None = None
_starting = Lock()


def _running_loop() -> asyncio.AbstractEventLoop:
    """第一次用到时才启动。"""
    global _loop
    with _starting:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            Thread(target=_loop.run_forever, name="ssh", daemon=True).start()
        return _loop


def _wait(job: Coroutine[Any, Any, T], timeout: float, address: Address, late: str = "") -> T:
    """在那个线程里做，等它做完；出了问题，换成给人看的说法。"""

    async def limited() -> T:
        return await asyncio.wait_for(job, timeout)

    try:
        return asyncio.run_coroutine_threadsafe(limited(), _running_loop()).result()
    except asyncssh.PermissionDenied:
        raise LoginRefused(
            f"服务器不让 {address.user} 登录：用户名、密码或私钥不对，也可能它不让这个用户登录"
        ) from None
    except asyncssh.HostKeyNotVerifiable:
        raise Unfamiliar(f"{address} 的指纹和上次不一样，重装过系统就会这样") from None
    except asyncssh.ConnectionLost as exc:
        raise Dropped(f"和 {address} 的连接断了：{exc.reason}") from None
    except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
        raise Dropped(f"和 {address} 的连接断了") from None
    except (asyncssh.Error, OSError, asyncio.TimeoutError, CancelledError) as exc:
        slow = isinstance(exc, asyncio.TimeoutError | TimeoutError)
        raise ServerError(late if late and slow else _explain(exc, address)) from None


def _explain(exc: BaseException, address: Address) -> str:
    if isinstance(exc, socket.gaierror):
        return f"找不到 {address.host}，看看地址有没有写错"
    if isinstance(exc, ConnectionRefusedError):
        return f"{address.host} 的 {address.port} 端口上没有 SSH，看看端口对不对"
    if isinstance(exc, asyncio.TimeoutError | TimeoutError | asyncssh.TimeoutError):
        return (
            f"{address} 一直没有回应，看看地址对不对、服务器开着没有，"
            f"以及云控制台的防火墙有没有放行 {address.port} 端口"
        )
    if isinstance(exc, asyncssh.Error):
        return f"和 {address} 的连接断了：{exc.reason}"
    return f"连不上 {address}（{getattr(exc, 'strerror', '') or type(exc).__name__}）"
