"""和装好的服务器之间的连接：问什么，怎么听懂回答。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ruc_score.config import Config, build_config
from ruc_score.errors import ServerError
from ruc_score.remote import MARK, link
from ruc_score.remote.link import Link, NotRunning, seal
from ruc_score.remote.place import Place
from ruc_score.remote.ssh import Done, Dropped, Key, LoginRefused

HEAD = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n"


class Wire:
    """登录好的连接，按准备好的回答。"""

    closed = False

    def __init__(self) -> None:
        self.answer = Done(0, f"{MARK}\n".encode() + HEAD + b"{}", "")
        self.data = b""

    def run(self, *command: str, data: bytes = b"", timeout: float = 60) -> Done:
        self.data = data
        return self.answer

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return build_config({}, tmp_path / "home")


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire()
    monkeypatch.setattr(link, "connect", lambda *_, **__: wire)
    return wire


@pytest.fixture
def line(config: Config, wire: Wire) -> Link:
    host, key = Key.generate(), Key.generate()
    where = ("203.0.113.7", 22, "ruc-score", host.line)
    return Link(Place("there", "move-1", 1.0, *where, seal(key, config)), config)


def test_asks_the_panel_there(line: Link, wire: Wire) -> None:
    assert line.ask("POST", "/api/check", b"{}") == (200, b"{}")
    assert wire.data.startswith(b"POST /api/check HTTP/1.1\r\n")
    assert wire.data.endswith(b"\r\n\r\n{}")


def test_server_that_greets_everyone(line: Link, wire: Wire) -> None:
    """有的人让服务器一登录就显示几句话，那几句不是面板说的。"""
    wire.answer = Done(0, b"HTTP/1.1 500 Welcome!\n" + wire.answer.raw, "")
    assert line.ask("GET", "/api/state").status == 200


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (Done(7, b"", ""), NotRunning),
        (Done(127, b"", "sh: not found"), NotRunning),
        (Done(1, f"{MARK}\n".encode(), "TimeoutError: timed out"), ServerError),
        (Done(0, f"{MARK}\n".encode(), ""), Dropped),
        (Done(0, f"{MARK}\n".encode() + HEAD + b"{", ""), Dropped),
        (Done(0, b"Welcome!\n", ""), Dropped),
    ],
)
def test_no_answer(answer: Done, problem: type[Exception], line: Link, wire: Wire) -> None:
    wire.answer = answer
    with pytest.raises(problem) as caught:
        line.ask("GET", "/api/state")
    assert type(caught.value) is problem


def test_connects_again(line: Link, wire: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    logins: list[Any] = []
    monkeypatch.setattr(link, "connect", lambda *_, **__: logins.append(1) or wire)
    assert line.connection() is line.connection()
    assert len(logins) == 1
    line.drop()
    assert wire.closed
    line.connection()
    assert len(logins) == 2


def test_key_is_not_accepted_any_more(line: Link, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise LoginRefused("服务器不让 ruc-score 登录：用户名、密码或私钥不对")

    monkeypatch.setattr(link, "connect", refuse)
    with pytest.raises(LoginRefused, match="不认这台电脑的钥匙"):
        line.connection()
