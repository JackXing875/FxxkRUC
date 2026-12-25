"""第一次用一台服务器：连上去，装好程序，看看能不能用。

到交给 :meth:`Server.move` 之前，这台电脑上的查分和选课一直照常运行；半路不装了或者
出了错，就把已经装上的删掉。
"""

from __future__ import annotations

import contextlib
import logging
import secrets
import time
from dataclasses import replace
from threading import Event, Thread
from typing import TYPE_CHECKING, Any

from ruc_score.errors import RucScoreError, ServerError
from ruc_score.homework import notebook_store
from ruc_score.remote import carry, deploy
from ruc_score.remote.link import seal
from ruc_score.remote.place import Place
from ruc_score.remote.ssh import Address, Connection, Key, connect, host_key

if TYPE_CHECKING:
    from ruc_score.remote.server import Server

log = logging.getLogger(__name__)

STEPS = (
    "连接服务器",
    "准备运行它的用户",
    "安装程序",
    "看看服务器能不能打开学校的网站",
    "停下这台电脑上的，把记录搬过去",
)


class Setup:
    def __init__(
        self,
        server: Server,
        address: Address,
        fingerprint: str,
        password: str,
        key: Key | None,
        with_password: bool,
    ) -> None:
        self._server = server
        self._address = address
        self._fingerprint = fingerprint
        self._password = password
        self._key = key
        self._with_password = with_password
        self._answer = ""
        self._answered = Event()
        self._cancelled = False
        self._installed: Place | None = None
        """已经在服务器上装了东西，没搬成的话要删掉。那里原来就有的不会动。"""
        self.at = 0
        self.note = ""
        self.error = ""
        self.question: dict[str, Any] | None = None
        self.running = True

    def start(self) -> None:
        Thread(target=self._run, name="setup", daemon=True).start()

    def view(self) -> dict[str, Any]:
        return {
            "host": str(self._address),
            "steps": STEPS,
            "at": self.at,
            "note": self.note,
            "error": self.error,
            "question": self.question,
            "running": self.running,
        }

    def answer(self, choice: str) -> None:
        if self.question and choice in {one["key"] for one in self.question["choices"]}:
            self._answer = choice
            self.question = None
            self._answered.set()

    def cancel(self) -> None:
        """不装了。已经开始搬的话，就不能半途而废了。"""
        if self.at < len(STEPS) - 1:
            self._cancelled = True
            self._answered.set()

    def _run(self) -> None:
        try:
            self._server.move(self._prepare())
            self._installed = None
            self._server.setup = None  # 接下来怎么样，看 Server 的
        except _Cancelled:
            self.error = "没有装，还在这台电脑上运行"
        except Exception as exc:
            self.error = str(exc)
            if not isinstance(exc, RucScoreError):
                log.error("安装到服务器上时发生意外", exc_info=exc)
                self.error = f"发生意外（{type(exc).__name__}），详情见日志"
            if self._installed:  # 已经装了一阵，本人多半去做别的了
                self._server.tell("没有装到服务器上", self.error)
        finally:
            self.question = None
            if self._installed:
                self._server.tidy(self._installed)
            self.running = False

    def _prepare(self) -> Place:
        """装好程序，返回以后怎么连上它。"""
        config = self._server.config
        host = host_key(self._address)
        if host.fingerprint != self._fingerprint:
            raise ServerError("服务器的指纹和刚才不一样，先不要继续，换个网络再看看")
        with contextlib.closing(
            connect(self._address, host, password=self._password, key=self._key)
        ) as connection:
            self._password, self._key = "", None  # 只用这一次
            machine = deploy.examine(connection)
            self._next(1, machine.name)
            key = Key.generate()
            address = deploy.make_user(connection, machine, key, host)
        place = self._installed = Place(
            phase="moving",
            move=secrets.token_hex(8),
            since=time.time(),
            host=address.host,
            port=address.port,
            user=address.user,
            host_key=host.line,
            secret=seal(key, config),
            with_password=self._with_password,
        )
        with contextlib.closing(connect(address, host, key=key)) as connection:
            self._next(2)
            deploy.install(connection, machine, self._report)
            build = deploy.package()[0]
            found = deploy.ask(connection, "status", build=build)
            if found["owner"] and self._ask_which(found) == "theirs":
                self._next(4)
                return replace(place, phase="there", move=found["move"])
            place = replace(place, over=found["move"])
            self._next(3)
            _insist_school(connection, build)
        self._next(4)
        return place

    def _ask_which(self, found: dict[str, Any]) -> str:
        """服务器上已经有一份了，可能是在另一台电脑上装的。"""
        config = self._server.config
        mine = config.store().load().owner
        text = f"这台服务器上已经有一份，是{found['name'] or found['owner']}的。"
        choices = [{"key": "mine", "label": "换成这台电脑上的"}]
        if not mine or mine == found["owner"]:
            choices.insert(0, {"key": "theirs", "label": "用服务器上的"})
            waiting = len(carry.pick_store(config).load().waiting)
            now, items = time.time(), notebook_store(config).load().mine(mine)
            due = sum(item.due > now and not item.done for item in items)
            again = [f"在等名额的 {waiting} 个班"] if waiting else []
            again += [f"没做完的 {due} 项作业"] if due else []
            if again:
                text += f"用服务器上的话，这台电脑上{'和'.join(again)}要在那边重新加。"
        else:
            text += "和这台电脑上登录的不是同一个账号，换掉的话，那一份就没有了。"
        self.question = {"text": text, "choices": choices}
        self._server.tell("装到服务器上，还差一步", text)
        self._answered.wait()
        self._insist_wanted()
        return self._answer

    def _next(self, step: int, note: str = "") -> None:
        self._insist_wanted()
        self.at, self.note = step, note

    def _report(self, note: str) -> None:
        self._insist_wanted()
        self.note = note

    def _insist_wanted(self) -> None:
        if self._cancelled:
            raise _Cancelled


def _insist_school(connection: Connection, build: str) -> None:
    try:
        deploy.ask(connection, "school", build=build)
    except deploy.Refused as exc:
        raise ServerError(f"这台服务器打不开学校的网站，没法用它查分。{exc}") from None


class _Cancelled(Exception):
    """本人不装了。"""
