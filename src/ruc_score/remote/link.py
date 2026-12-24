"""和服务器之间的连接：断了会重连，也经它访问那边的面板。"""

from __future__ import annotations

import http.client
import io
import socket
from threading import BoundedSemaphore, Lock
from typing import Any, NamedTuple, cast

from ruc_score.config import Config
from ruc_score.errors import ServerError
from ruc_score.remote import deploy
from ruc_score.remote.place import Place
from ruc_score.remote.ssh import Address, Connection, Dropped, Key, LoginRefused, connect
from ruc_score.storage import Vault

AT_ONCE = 4
"""同时最多几个请求。面板自己的线程有限，不能都耗在等服务器上。"""

# 把请求原样交给那边的面板，再把回答原样拿回来。不用 SSH 转发，因为有的服务器关掉了它
_PIPE = """
import os, shutil, socket, sys
line = socket.socket(socket.AF_UNIX)
line.settimeout(float(sys.argv[1]))
try:
    line.connect(f"/run/user/{os.getuid()}/ruc-score.sock")
except OSError:
    sys.exit(7)
line.sendall(sys.stdin.buffer.read())
shutil.copyfileobj(line.makefile("rb"), sys.stdout.buffer)
"""


class Reply(NamedTuple):
    status: int
    body: bytes


class NotRunning(ServerError):
    """连得上服务器，但上面的面板没有在运行。"""


class Link:
    def __init__(self, place: Place, config: Config) -> None:
        self._address = Address(place.host, place.port, place.user)
        self._host = Key.public(place.host_key)
        self._key = Key.private(
            Vault(config.resolve_key()).open(bytes.fromhex(place.secret)).decode()
        )
        self._move = place.move
        self._connection: Connection | None = None
        self._connecting = Lock()
        self._slots = BoundedSemaphore(AT_ONCE)

    def connection(self) -> Connection:
        """现在的连接，断了就重连。"""
        with self._connecting:
            if self._connection is None or self._connection.closed:
                try:
                    self._connection = connect(self._address, self._host, key=self._key)
                except LoginRefused:
                    raise LoginRefused(
                        "服务器不认这台电脑的钥匙了，可能是在另一台电脑上搬走了"
                    ) from None
            return self._connection

    def drop(self) -> None:
        """不要现在的连接了，下次重新连。"""
        with self._connecting:
            connection, self._connection = self._connection, None
        if connection:
            connection.close()

    def do(self, command: str, build: str = "", **order: Any) -> dict[str, Any]:
        """让那边做一件事，见 ``agent.py``。"""
        order |= {"move": self._move, "who": self._key.fingerprint}
        return deploy.ask(self.connection(), command, order, build=build)

    def remove(self) -> None:
        """把那边的删掉，以后也不再登录。"""
        deploy.remove(self.connection(), self._move, self._key)

    def ask(self, method: str, target: str, body: bytes = b"", *, timeout: float = 15) -> Reply:
        """访问那边的面板。没有等到回答就不再重发，因为那边可能已经照做了。"""
        if not self._slots.acquire(blocking=False):
            raise ServerError("前面的操作服务器还没有做完，等一下再试")
        try:
            headers = [
                f"{method} {target} HTTP/1.1",
                "Host: localhost",
                "X-RUC-Score: 1",
                "Connection: close",
                "Content-Type: application/json",
                f"Content-Length: {len(body)}",
            ]
            done = self.connection().run(
                *(f"{deploy.BASE}/current/bin/python", "-I", "-S", "-c", _PIPE, str(timeout)),
                data="\r\n".join([*headers, "", ""]).encode() + body,
                timeout=timeout + 5,
            )
        finally:
            self._slots.release()
        if done.code in {7, 126, 127}:  # 连不上那个套接字，或者连 Python 都没有了
            raise NotRunning("服务器上的程序没有在运行")
        if not done.ok:
            raise ServerError("服务器上的程序太久没有回答，过一会儿再试")
        try:
            response = http.client.HTTPResponse(cast(socket.socket, _Received(done.raw)))
            response.begin()
            return Reply(response.status, response.read())
        except http.client.HTTPException:
            raise Dropped("服务器上的程序没有答完就停了") from None


class _Received:
    """已经收完的回答，交给标准库去拆。"""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def makefile(self, _: str) -> io.BytesIO:
        return io.BytesIO(self._data)


def seal(key: Key, config: Config) -> str:
    """私钥存下来的样子，和登录态用同一个密钥加密。"""
    return Vault(config.resolve_key()).seal(key.secret.encode()).hex()
