"""放到服务器上运行：搬过去，看着那边，再搬回来；每一步都可能断在中间。

这里的服务器是假的。真的登录、安装、运行由 test_server_live.py 检查。
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ruc_score import __version__, settings
from ruc_score.client import Session
from ruc_score.client.courses import Category, Round, Section
from ruc_score.config import Config, build_config
from ruc_score.errors import ServerError, StateError
from ruc_score.monitor import Result, Status
from ruc_score.picks import Picks, Target
from ruc_score.remote import carry, deploy, place, setup_job
from ruc_score.remote import server as controller
from ruc_score.remote.link import NotRunning, Reply
from ruc_score.remote.place import Place
from ruc_score.remote.server import Server
from ruc_score.remote.ssh import Address, Dropped, Key, LoginRefused, Unfamiliar
from ruc_score.storage import Credentials, State

HOST = "203.0.113.7"
CUT = Dropped("连接断了")
NO_KEY = LoginRefused("服务器不认这台电脑的钥匙了")


class There:
    """那台服务器。每一步都可以出事：做之前就断了，或者做完了，回答却没有收到。"""

    def __init__(self) -> None:
        self.installed = self.running = False
        self.shared = False
        """另一台电脑也连着同一份。"""
        self.data: dict[str, Any] = {}
        self.move = self.taken = ""
        self.version, self.build = __version__, deploy.package()[0]
        self.panel: dict[str, Any] = {
            "monitor": {
                "activity": "idle",
                "status": "unchanged",
                "problem": "",
                "checked_at": 1.0,
            },
            "account": {"name": "林知夏"},
            "history": [],
            "notes": [],
        }
        self.done: list[str] = []
        self.trouble: dict[str, Exception | Callable[[], None]] = {}
        """{步骤: 出什么事}。步骤后面加了「!」，是做完以后才出事。"""

    @contextlib.contextmanager
    def step(self, name: str) -> Iterator[None]:
        self._happen(name)
        self.done.append(name)
        yield
        self._happen(f"{name}!")

    def _happen(self, name: str) -> None:
        trouble = self.trouble.pop(name, None)
        if isinstance(trouble, Exception):
            raise trouble
        if trouble:
            trouble()

    # ---- 上面的程序做的，和 agent.py 里的意思一样 ----

    def status(self, order: dict[str, Any], build: str) -> dict[str, Any]:
        state = self.data.get("state", {}) if not self.taken else {}
        session = state.get("session") or {}
        return {
            "version": self.version,
            "build": self.build,
            "move": self.move,
            "owner": state.get("owner", ""),
            "name": session.get("name", ""),
        }

    def begin(self, order: dict[str, Any], build: str) -> dict[str, Any]:
        if self.move == order["move"]:
            self._insist_ours(order)
        elif self.move != order["over"]:
            raise deploy.Taken("服务器上现在运行的，是从另一台电脑搬来的")
        else:
            self.data, self.move = order["data"], order["move"]
        self.build, self.running, self.taken = build, True, ""
        return {}

    def start(self, order: dict[str, Any], build: str) -> dict[str, Any]:
        self._insist_ours(order)
        self.running, self.taken = True, ""
        return {}

    def switch(self, order: dict[str, Any], build: str) -> dict[str, Any]:
        self.version, self.build, self.running = __version__, build, True
        return {}

    def stop(self, order: dict[str, Any], build: str) -> dict[str, Any]:
        self._insist_ours(order)
        self.running, self.taken = False, order["who"]
        return {"data": self.data}

    def export(self, order: dict[str, Any], build: str) -> dict[str, Any]:
        self._insist_ours(order)
        return {"data": {**self.data, "state": {**self.data["state"], "session": None}}}

    def _insist_ours(self, order: dict[str, Any]) -> None:
        if self.move != order["move"] or self.taken not in {"", order["who"]}:
            raise deploy.Taken("另一台电脑把它搬走了")


class Wire:
    """代替 :class:`ruc_score.remote.link.Link`。"""

    def __init__(self, there: There, place: Place) -> None:
        self._there, self._place = there, place

    def connection(self) -> There:
        with self._there.step("connect"):
            return self._there

    def drop(self) -> None:
        self._there.done.append("drop")

    def do(self, command: str, build: str = "", **order: Any) -> dict[str, Any]:
        order |= {"move": self._place.move, "who": self._place.secret}
        with self._there.step(command):
            if not self._there.installed:
                raise deploy.NotInstalled("服务器上的程序不见了")
            answer = getattr(self._there, command)(order, build)
        return json.loads(json.dumps(answer))  # type: ignore[no-any-return]

    def ask(self, method: str, target: str, body: bytes = b"", *, timeout: float = 15) -> Reply:
        with self._there.step(target):
            if not self._there.running:
                raise NotRunning("服务器上的程序没有在运行")
            return Reply(200, json.dumps({**self._there.panel, "move": self._there.move}).encode())

    def remove(self, connection: There, *, everyone: bool = False) -> bool:
        with connection.step("remove"):
            ours = connection.move in {"", self._place.move}
            shared = ours and connection.shared and connection.taken != self._place.secret
            if ours and (everyone or not shared):
                connection.installed = connection.running = shared = False
        if shared:
            raise deploy.Shared("服务器上的没有删，另一台电脑也连着它")
        return ours


class Computer:
    """这台电脑上的查分和选课。"""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.running = True
        self.told: list[Result | None] = []

    def halt(self) -> None:
        self.running = False

    def resume(self, config: Config | None = None) -> None:
        self.config, self.running = config or self.config, True

    def mirror(self, config: Config) -> None:
        self.config = config

    def changed(self, result: Result | None = None) -> None:
        self.told.append(result)


@pytest.fixture
def there(monkeypatch: pytest.MonkeyPatch) -> There:
    there = There()

    def install(connection: There, machine: Any, report: Callable[[str], None]) -> None:
        with connection.step("install"):
            report("正在安装组件")
            connection.installed = True

    monkeypatch.setattr(controller, "Link", lambda place, _: Wire(there, place))
    monkeypatch.setattr(deploy, "examine", lambda _: SimpleNamespace(name="Ubuntu 24.04", admin=()))
    monkeypatch.setattr(deploy, "install", install)
    # 后台的线程不真的开，由测试一步一步地推
    monkeypatch.setattr(controller, "Thread", lambda **_: SimpleNamespace(start=lambda: None))
    return there


@pytest.fixture
def balloons(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    shown: list[tuple[str, str]] = []
    monkeypatch.setattr(controller, "_present", lambda title, text: shown.append((title, text)))
    return shown


@pytest.fixture
def computer(tmp_path: Path, balloons: list[tuple[str, str]]) -> Computer:
    config = build_config({"notify": [{"type": "bark", "key": "k"}]}, tmp_path / "home")
    session = Session(token="jwt", username="2024200001", name="林知夏", method="wechat")
    saved = Credentials("2024200001", "a secret")
    config.store().save(State(session=session, owner="2024200001", credentials=saved))
    carry.pick_store(config).save(Picks("2024200001", interval=15, targets=[target("史学概论")]))
    return Computer(config)


def target(name: str) -> Target:
    section = Section(f"K-{name}", f"C-{name}", name)
    return Target(section, Round("1", "1", "2026-2027-2"), Category("专业选修课", "12"))


def record(*, with_password: bool = False) -> Place:
    where = (HOST, 22, "ruc-score", "ssh-ed25519 A")
    return Place("moving", "move-1", time.time(), *where, "me", with_password=with_password)


def step(server: Server, times: int = 1) -> float:
    """后台走这么多步，返回它打算过多久再来。"""
    wait = 0.0
    for _ in range(times):
        if server.place and server._link:
            wait = server._turn(server._link, server.place)
    return wait


def moved(computer: Computer) -> Server:
    server = Server(computer)
    server.move(record())
    step(server, 2)
    assert (server.place and server.place.phase, server.link) == ("there", "ok")
    return server


def on_disk(computer: Computer) -> str:
    kept = Place.load(computer.config.home)
    return kept.phase if kept else "here"


# ---- 搬过去 ----


def test_moves_everything(there: There, computer: Computer) -> None:
    server = Server(computer)
    server.move(record())
    assert not computer.running
    assert on_disk(computer) == "moving"  # 先记下来，再动手
    step(server)
    assert there.running, server.view()
    assert on_disk(computer) == "there"
    assert there.data["state"]["session"]["token"] == "jwt"
    assert there.data["picks"]["interval"] == 15
    assert there.data["settings"]["notify"] == [{"type": "bark", "key": "k"}]
    kept = computer.config.store().load()  # 登录跟着走了，这边不留，名字还用来显示
    assert kept.session and (kept.session.name, kept.session.token) == ("林知夏", "")
    assert kept.credentials is None


@pytest.mark.parametrize("agreed", [False, True])
def test_saved_password_moves_only_if_agreed(
    agreed: bool, there: There, computer: Computer
) -> None:
    server = Server(computer)
    server.move(record(with_password=agreed))
    step(server)
    assert bool(there.data["state"]["credentials"]) == agreed
    assert computer.config.store().load().credentials is None, "只存在运行的那个地方"
    server.bring_back()
    step(server)
    assert bool(computer.config.store().load().credentials) == agreed


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("at", ["connect", "install", "begin", "begin!"])
def test_goes_on_moving_after_a_break(
    at: str, restart: bool, there: There, computer: Computer
) -> None:
    there.trouble[at] = CUT
    server = Server(computer)
    server.move(record())
    step(server)
    assert (server.view()["phase"], server.link) == ("moving", "lost")
    assert not computer.running, "说不准那边开始了没有，这边就不能运行"
    if restart:
        server = Server(computer)
        assert server.away
        server.start()
    step(server, 2)
    assert (on_disk(computer), server.link) == ("there", "ok")
    assert there.running
    assert not computer.running
    assert there.data["state"]["session"]["token"] == "jwt"


def test_stays_here_if_it_will_not_start_there(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    there.trouble["begin!"] = deploy.Refused("服务器上的程序没能启动：内存不够")
    server = Server(computer)
    server.move(record())
    step(server)
    assert computer.running
    assert not there.running
    assert on_disk(computer) == "here"
    assert server.view() == {
        "phase": "here",
        "problem": "没有搬成。服务器上的程序没能启动：内存不够",
    }
    said = ("还在这台电脑上运行", "没有搬成。服务器上的程序没能启动：内存不够。点这里看看。")
    assert balloons == [said], "本人可能以为搬好了，正要关电脑"
    session = computer.config.store().load().session
    assert session and session.token == "jwt", "登录还在这边"


def test_does_not_come_back_until_the_other_side_is_surely_off(
    there: There, computer: Computer
) -> None:
    """那边说没能启动，去删的时候又断了：可能还在反复重启。"""
    there.trouble |= {"begin!": deploy.Refused("没能启动"), "remove": CUT}
    server = Server(computer)
    server.move(record())
    step(server)
    assert not computer.running
    assert on_disk(computer) == "moving"
    there.trouble["begin!"] = CUT
    step(server, 3)
    assert there.running
    assert on_disk(computer) == "there"
    there.trouble["/api/state"] = CUT  # 那次没有删成，以后再登录不了，就不能当作删完了
    step(server)
    server.give_up()
    there.trouble["connect"] = NO_KEY
    step(server)
    assert on_disk(computer) == "left"


def test_deletion_that_was_overtaken(there: There, computer: Computer) -> None:
    """没有删成，接着又搬了一次，那边可能已经开始运行了。这时登录不了，就不能当作删完了。"""
    there.trouble |= {"begin!": deploy.Refused("没能启动"), "remove": CUT}
    server = Server(computer)
    server.move(record())
    step(server)
    there.trouble["begin!"] = CUT
    step(server)
    assert there.running
    there.trouble["connect"] = NO_KEY
    step(server)
    assert on_disk(computer) == "moving"
    assert not computer.running


def test_nothing_was_left_there_after_all(there: There, computer: Computer) -> None:
    """没有搬成，那边删完了，回答却没有收到：钥匙是最后删的，它没有了就能放心在这边接着运行。"""
    there.trouble |= {"begin!": deploy.Refused("没能启动"), "remove!": CUT}
    server = Server(computer)
    server.move(record())
    step(server)
    assert not computer.running
    server = Server(computer)  # 正好也重新启动了
    server.start()
    there.trouble["connect"] = NO_KEY
    step(server)
    assert computer.running
    assert on_disk(computer) == "here"
    assert "没有搬成" in server.view()["problem"]


def test_someone_else_moved_in_meanwhile(there: There, computer: Computer) -> None:
    """搬到一半电脑关了，过几天才接着搬。那时服务器上已经是从另一台电脑搬来的，不能盖掉。"""
    there.trouble["install"] = CUT
    server = Server(computer)
    server.move(record())
    step(server)
    theirs = {"state": State(owner="2024200001").to_dict()}
    there.move, there.data, there.installed, there.running = "move-2", theirs, True, True
    server = Server(computer)
    server.start()
    step(server)
    assert (server.link, there.move, there.data) == ("taken", "move-2", theirs)
    assert not computer.running, "那边已经有一份在运行了"
    server.give_up()
    step(server)
    assert computer.running
    assert there.running, "那是别人的，不能停"
    assert on_disk(computer) == "here"


def test_nothing_changes_if_this_side_will_not_stop(there: There, computer: Computer) -> None:
    def halt() -> None:
        raise ServerError("正在进行的查分一直没有停下来，过几分钟再试")

    computer.halt = halt  # type: ignore[method-assign]
    server = Server(computer)
    with pytest.raises(ServerError, match="没有停下来"):
        server.move(record())
    assert computer.running
    assert on_disk(computer) == "here"
    assert there.done == []


# ---- 搬回来 ----


def test_brings_everything_back(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.data["picks"] = Picks("2024200001", targets=[target("目录学")]).to_dict()
    there.data["settings"]["monitor"]["interval_minutes"] = 33
    server.bring_back()
    step(server)
    assert computer.running
    assert not there.running
    assert computer.config.monitor.interval_minutes == 33
    assert [t.section.name for t in carry.pick_store(computer.config).load().targets] == ["目录学"]
    state = computer.config.store().load()
    assert state.session and state.session.token == "jwt"
    step(server)
    assert not there.installed
    assert server.view() == {"phase": "here", "problem": ""}


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("at", ["status", "stop", "stop!", "remove", "remove!"])
def test_goes_on_moving_back_after_a_break(
    at: str, restart: bool, there: There, computer: Computer
) -> None:
    server = moved(computer)
    there.trouble[at] = CUT
    server.bring_back()
    step(server, 2 if "remove" in at else 1)
    assert computer.running == ("remove" in at), "确定那边停了，这边才开始"
    if restart:
        server = Server(computer)
        assert server.away == ("remove" not in at)
        server.start()
    step(server, 2)
    assert on_disk(computer) == "here"
    assert computer.running or restart  # 重新打开的程序，由面板自己开始运行
    assert not there.running
    assert not there.installed
    kept = computer.config.store().load()
    assert kept.session and kept.session.token == "jwt"


def test_deleted_while_moving_back(there: There, computer: Computer) -> None:
    """已经停下又删掉了，这边却没收到：用留的底接着来，选课等本人核对。"""
    server = moved(computer)
    there.installed = there.running = False
    server.bring_back()
    step(server)
    assert computer.running
    assert not carry.pick_store(computer.config).load().on
    step(server)
    assert on_disk(computer) == "here"


def busy() -> None:
    raise StateError("状态文件一直被另一个 RUC-Score 占用")


def test_list_that_cannot_be_paused(
    there: There, computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """清单一时写不了：不能弄成两边都不运行，也不能照着可能过时的清单接着选。"""
    server = moved(computer)
    there.trouble["/api/state"] = CUT
    step(server)
    with monkeypatch.context() as patch:
        patch.setattr(server, "_pause_picks", busy)
        with pytest.raises(StateError):
            server.give_up()
    assert (on_disk(computer), computer.running) == ("there", False)
    server.give_up()  # 没有改成，所以可以再点一次
    assert (on_disk(computer), computer.running) == ("left", True)


def test_deleted_there_and_the_list_cannot_be_paused(
    there: There, computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = moved(computer)
    there.installed = there.running = False
    server.bring_back()
    with monkeypatch.context() as patch:
        patch.setattr(server, "_pause_picks", busy)
        assert step(server)
    assert (on_disk(computer), server.link) == ("leaving", "gone")
    step(server)
    assert computer.running


def test_background_work_goes_on(
    there: There, computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """连怎么回事都记不下来（例如硬盘满了），也只是过一阵再来。"""
    server = moved(computer)
    turns = []

    def turn(*_: Any) -> float:
        turns.append(server.doing)
        server.doing = "正在连接服务器"
        if len(turns) == 1:
            raise OSError("No space left on device")
        server.stop()
        return 0

    monkeypatch.setattr(server, "_turn", turn)
    monkeypatch.setattr(controller, "nap", lambda *_: None)
    assert server._link
    server._run(server._link)
    assert turns == ["", ""]


@pytest.mark.parametrize("restart", [False, True])
def test_already_deleted_and_the_key_too(restart: bool, there: There, computer: Computer) -> None:
    server = moved(computer)
    server.bring_back()
    there.trouble["remove!"] = CUT
    step(server, 2)
    assert on_disk(computer) == "left"
    if restart:
        server = Server(computer)
        server.start()
    there.trouble["connect"] = NO_KEY  # 钥匙是最后删的
    step(server)
    assert on_disk(computer) == "here"


def test_could_not_be_deleted(there: There, computer: Computer) -> None:
    """那边说删不掉，后来又不让登录了：不能当作已经删完。"""
    server = moved(computer)
    server.bring_back()
    there.trouble["remove"] = deploy.Refused("没能删掉服务器上的程序：没能停下来")
    step(server, 2)
    assert "没能停下来" in server.problem
    there.trouble["connect"] = NO_KEY
    step(server)
    assert on_disk(computer) == "left"


# ---- 本人点的，比做到一半的事要紧 ----


def test_giving_up_in_the_middle_of_moving(there: There, computer: Computer) -> None:
    server = Server(computer)
    server.move(record())
    there.trouble["begin!"] = server.give_up
    step(server)
    assert on_disk(computer) == "left"
    assert computer.running
    assert carry.pick_store(computer.config).load().on, "还没搬完，清单没有变过"
    step(server)
    assert not there.running
    assert on_disk(computer) == "here"


@pytest.mark.parametrize("at", ["connect", "install"])
def test_called_off_while_installing(at: str, there: There, computer: Computer) -> None:
    """这边已经接着运行了，就不能再让那边也开始。"""
    server = Server(computer)
    server.move(record())
    there.trouble[at] = server.give_up
    step(server)
    assert "begin" not in there.done
    assert computer.running
    step(server)
    assert on_disk(computer) == "here"


def test_called_off_while_starting_it_again(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.trouble["/api/state"] = CUT
    step(server)
    there.running = False
    there.trouble["status"] = server.give_up
    step(server)
    assert "start" not in there.done
    assert not there.running
    assert computer.running


@pytest.mark.parametrize("act", ["stay", "give_up"])
@pytest.mark.parametrize(
    "answer", [deploy.Taken("另一台电脑把它搬走了"), deploy.NotInstalled("服务器上的程序不见了")]
)
def test_clicked_just_before_the_answer(
    act: str, answer: ServerError, there: There, computer: Computer
) -> None:
    """等着那边回答的时候点了别的：以本人的为准，后台也不能因此停掉。"""
    server = moved(computer)
    server.bring_back()
    there.trouble["stop"] = CUT
    step(server)

    def click() -> None:
        getattr(server, act)()
        raise answer

    there.trouble["stop"] = click
    assert step(server) == 0
    assert on_disk(computer) == {"stay": "there", "give_up": "left"}[act]


def test_dismissed_during_an_attempt(there: There, computer: Computer) -> None:
    """说了不用管它，正在试的那一次才失败：不能又冒出一句来。"""
    server = moved(computer)
    there.trouble["/api/state"] = CUT
    step(server)
    server.give_up()

    def click() -> None:
        server.forget()
        raise CUT

    there.trouble["connect"] = click
    step(server)
    assert server.view() == {"phase": "here", "problem": ""}


def test_changing_ones_mind_in_the_middle_of_moving_back(there: There, computer: Computer) -> None:
    server = moved(computer)
    server.bring_back()
    there.trouble["stop!"] = server.stay
    step(server)
    assert on_disk(computer) == "there"
    assert not computer.running
    step(server)
    assert there.running
    assert server.link == "ok"


@pytest.mark.parametrize("act", ["bring_back", "stay", "give_up", "remove_anyway"])
def test_clicks_that_came_too_late(act: str, there: There, computer: Computer) -> None:
    with pytest.raises(ServerError, match="情况已经变了"):
        getattr(Server(computer), act)()
    assert computer.running


def test_giving_up_is_only_for_a_lost_server(there: There, computer: Computer) -> None:
    server = moved(computer)
    with pytest.raises(ServerError, match="请用「搬回这台电脑」"):
        server.give_up()
    there.trouble["/api/state"] = CUT
    step(server)
    server.give_up()
    assert computer.running
    picks = carry.pick_store(computer.config).load()
    assert not picks.on
    assert "核对一下" in picks.events[-1].text
    step(server)  # 后来又连得上了，就去停掉它
    assert not there.running
    assert on_disk(computer) == "here"


@pytest.mark.parametrize("restart", [False, True])
def test_locked_out_while_it_may_still_be_running(
    restart: bool, there: There, computer: Computer
) -> None:
    """不等服务器了，后来它不让登录：上面的说不准还在选课，不能当作已经删掉。"""
    server = moved(computer)
    there.trouble["/api/state"] = CUT
    step(server)
    server.give_up()
    if restart:
        server = Server(computer)
        server.start()
    for _ in range(3):
        there.trouble["connect"] = NO_KEY
        step(server)
        assert on_disk(computer) == "left"
    view = server.view()
    assert (view["link"], view["stopped"]) == ("refused", False)
    step(server)  # 又让登录了
    assert not there.running
    assert on_disk(computer) == "here"


def left_with_another_computer(there: There, computer: Computer) -> Server:
    server = moved(computer)
    there.shared = True
    there.trouble["/api/state"] = CUT
    step(server)
    server.give_up()
    return server


@pytest.mark.parametrize("restart", [False, True])
def test_another_computer_still_uses_it(
    restart: bool, there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    """这台不等了，另一台电脑却一直连着：不能擅自停掉它，但是要一直说着，两边都在运行。"""
    server = left_with_another_computer(there, computer)
    there.trouble["remove!"] = CUT  # 头一次的回答没有收到
    step(server)
    for _ in range(3):
        if restart:
            server = Server(computer)
            server.start()
            balloons.clear()
        assert step(server) >= 600
        assert there.running
        view = server.view()
        assert (view["phase"], view["link"], view["doing"]) == ("left", "shared", "")
        assert "另一台电脑也连着它" in view["problem"]
        assert [title for title, _ in balloons] == ["服务器上的也还在运行"]
    server.remove_anyway()
    assert server.view()["doing"]
    step(server)
    assert not there.installed
    assert server.view() == {"phase": "here", "problem": ""}


def test_the_other_computer_moves_it_back_later(there: There, computer: Computer) -> None:
    """它搬完以后，所有的钥匙都收回了，也就没有要管的了。"""
    server = left_with_another_computer(there, computer)
    step(server)
    there.trouble["connect"] = NO_KEY
    step(server)
    assert server.view() == {"phase": "here", "problem": ""}


def test_moving_back_is_for_every_computer(there: There, computer: Computer) -> None:
    """好好地搬回来的，不管还有谁连着，都删掉。"""
    server = moved(computer)
    there.shared = True
    server.bring_back()
    step(server)
    assert server.view()["stopped"]
    step(server)
    assert not there.installed
    assert server.view() == {"phase": "here", "problem": ""}


# ---- 看着那边 ----


@pytest.mark.parametrize("phase", ["moving", "leaving"])
def test_stuck_halfway(
    phase: str,
    there: There,
    computer: Computer,
    balloons: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """搬到一半连不上了：现在哪边都没有在查，要说出来。"""
    if phase == "moving":
        server = Server(computer)
        server.move(record())
    else:
        server = moved(computer)
        server.bring_back()
        there.trouble["stop!"] = CUT
        step(server)
    monkeypatch.setattr(server, "_online", lambda: True)
    now = time.time()
    for minutes in (1, 15):
        monkeypatch.setattr(controller.time, "time", lambda now=now + minutes * 60: now)
        there.trouble["connect"] = there.trouble["status"] = CUT
        step(server)
        assert (server.view()["phase"], server.link) == (phase, "lost")
        assert server.plight == "正搬到一半，两边可能都没有在运行"
    ((_, text),) = balloons
    assert "两边可能都没有在运行" in text


def test_program_there_will_not_start(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    """连得上，只是起不来：两边都没有在运行，要马上说清楚。登录和清单还在那边，能搬回来。"""
    server = moved(computer)
    for _ in range(3):
        there.running = False
        there.trouble["start"] = deploy.Refused("服务器上的程序没能启动：内存不够")
        assert step(server) <= 120, "要接着试"
        assert (server.link, server.problem) == ("down", "服务器上的程序没能启动：内存不够")
        assert not server.running
        assert not server.view()["behind"]
    ((title, text),) = balloons
    assert title == server.plight == "服务器上没有在运行"
    assert "内存不够" in text
    server.bring_back()
    step(server)
    assert computer.running
    session = computer.config.store().load().session
    assert session and session.token == "jwt"
    assert carry.pick_store(computer.config).load().on


def test_newer_program_there_will_not_start(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    """要先更新这台电脑上的才搬得回来，不能只说「可以先搬回来」。"""
    server = moved(computer)
    there.version, there.build, there.running = "99.0.0", "99.0.0-abc", False
    server.link = "connecting"
    there.trouble["start"] = deploy.Refused("服务器上的程序没能启动：内存不够")
    step(server)
    view = server.view()
    assert (view["link"], view["behind"]) == ("down", True)
    assert "内存不够。服务器上的已经是新版本 99.0.0，请把这台电脑上的" in view["problem"]
    assert view["problem"] in balloons[0][1]
    server.give_up()
    assert computer.running
    step(server)
    assert not there.installed


def test_reminds_again_next_time(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    """两边的版本不一样，那边照常运行：这时也算好了，下次再出事要重新提醒。"""
    server = moved(computer)
    there.version, there.build = "99.0.0", "99.0.0-abc"
    server.link, server.confirmed_at = "connecting", 0.0
    for times in (1, 2):
        there.running = False
        there.trouble["start"] = deploy.Refused("内存不够")
        step(server)
        assert (server.link, len(balloons)) == ("down", times)
        step(server)
        assert (server.link, server._lost_at) == ("newer", 0.0)
        assert server.confirmed_at


def test_missing_copy_is_not_a_lost_server(there: There, computer: Computer) -> None:
    server = moved(computer)
    server._copy_at = 0.0
    there.trouble["export"] = deploy.Refused("服务器的硬盘满了")
    step(server)
    assert server.link == "ok"


def test_losing_contact_starts_nothing_here(
    there: There,
    computer: Computer,
    balloons: list[tuple[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server, online, waits = moved(computer), False, []
    monkeypatch.setattr(server, "_online", lambda: online)
    now = time.time()
    for minutes in range(0, 40, 2):
        monkeypatch.setattr(controller.time, "time", lambda now=now + minutes * 60: now)
        online = minutes > 20  # 开始是这台电脑自己断了网，不能怪服务器
        there.trouble["/api/state"] = there.trouble["connect"] = there.trouble["status"] = CUT
        waits.append(step(server))
        assert not computer.running
        assert on_disk(computer) == "there"
        assert bool(balloons) == online
    assert len(balloons) == 1
    assert waits[:6] == [5, 10, 20, 40, 80, 120]
    assert max(waits) == 120
    assert server.latest() is None, "不能把旧的当成现在的"
    there.trouble.clear()
    step(server)
    assert (server.link, server.problem) == ("ok", "")


@pytest.mark.parametrize(
    ("reason", "link"),
    [
        (LoginRefused("服务器不认这台电脑的钥匙了"), "refused"),
        (Unfamiliar("指纹和上次不一样"), "refused"),
        (deploy.Taken("另一台电脑把它搬走了"), "taken"),
        (deploy.NotInstalled("服务器上的程序不见了"), "gone"),
    ],
)
def test_shut_out(
    reason: ServerError,
    link: str,
    there: There,
    computer: Computer,
    balloons: list[tuple[str, str]],
) -> None:
    server = moved(computer)
    for _ in range(3):
        there.trouble["/api/state"] = there.trouble["status"] = reason
        assert step(server) >= 600, "等本人决定，不用一直试"
    assert (server.link, server.problem) == (link, str(reason))
    assert not computer.running
    assert len(balloons) == 1
    server.give_up()
    assert computer.running


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (deploy.NotInstalled("服务器上的程序不见了"), "here"),
        (deploy.Taken("另一台电脑把它搬走了"), "here"),
        (LoginRefused("服务器不认这台电脑的钥匙了"), "left"),
    ],
)
def test_no_key_left_to_clean_up_with(
    before: ServerError, after: str, there: There, computer: Computer
) -> None:
    """另一台电脑搬完，会把钥匙全收回，那就没有要删的了；一直就登录不了的，说不准删了没有。"""
    server = moved(computer)
    there.trouble["/api/state"] = there.trouble["status"] = before
    step(server)
    server.give_up()
    there.trouble["connect"] = NO_KEY
    step(server)
    assert on_disk(computer) == after
    server.forget()
    assert on_disk(computer) == "here"


def test_moved_away_and_then_locked_out(there: There, computer: Computer) -> None:
    """另一台电脑搬走以后，会把钥匙全收回：还是说搬走了，不改口说登录不了。"""
    server = moved(computer)
    there.running, there.taken = False, "someone else"
    step(server)
    there.trouble["connect"] = there.trouble["status"] = NO_KEY
    assert step(server) >= 600
    assert (server.link, server.problem) == ("taken", "另一台电脑把它搬走了")


def test_replacing_did_not_work(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    """要换掉从另一台电脑搬来的那一份，没有成功：它还在运行，得说出来。"""
    there.installed = there.running = True
    there.move = "old"
    there.trouble["begin"] = deploy.Refused("服务器的硬盘满了")
    server = Server(computer)
    server.move(replace(record(), over="old"))
    step(server)
    assert there.running
    assert computer.running
    problem = server.view()["problem"]
    assert problem.startswith("没有搬成。服务器的硬盘满了。服务器上现在运行的，是从另一台电脑")
    assert problem in balloons[0][1]


def test_another_computer_put_its_own_there(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    server = moved(computer)
    there.move, there.data = "move-2", {"state": State(owner="2024200002").to_dict()}
    step(server)
    assert server.link == "taken"
    assert computer.config.store().load().owner == "2024200001", "不能把别人的抄过来"
    server.give_up()
    balloons.clear()
    step(server)
    assert on_disk(computer) == "here"
    assert there.running, "那是别人的，不能停"
    assert "从另一台电脑搬来的" in server.view()["problem"]
    assert [title for title, _ in balloons] == ["服务器上的也还在运行"]


def test_another_computer_moved_it_back(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.running, there.taken = False, "someone else"
    step(server)
    assert server.link == "taken"
    assert not there.running, "不能又把它启动起来"
    server.bring_back()  # 两台电脑差不多同时点了搬回去
    step(server)
    assert on_disk(computer) == "there"
    assert not computer.running


def test_starts_it_again_if_it_stopped(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.running = False
    step(server)
    assert there.running
    assert server.link == "ok"


def test_keeps_a_copy(there: There, computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    server = moved(computer)
    there.data["settings"]["monitor"]["interval_minutes"] = 44
    copies = there.done.count("export")
    step(server, 3)
    assert there.done.count("export") == copies
    later = time.time() + 700
    monkeypatch.setattr(controller.time, "time", lambda: later)
    step(server)
    assert computer.config.monitor.interval_minutes == 44
    assert computer.config.store().load().session is None, "登录不抄"


def test_results_reach_the_tray(there: There, computer: Computer) -> None:
    server = moved(computer)
    computer.told.clear()
    step(server)
    assert computer.told == [None]  # 没有新的结果
    there.panel["monitor"].update(checked_at=2.0, status="updated")
    step(server)
    assert Result(Status.UPDATED, "") in computer.told


def test_notes_are_shown_once(
    there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    server = moved(computer)
    there.panel["notes"] = [{"at": 5.0, "title": "出分了", "text": "史学概论 95"}]
    step(server, 2)
    server.latest()
    assert balloons == [("出分了", "史学概论 95")]


def test_text_from_the_server_is_only_text(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []
    monkeypatch.setattr(
        controller, "Desktop", lambda _: SimpleNamespace(send=lambda message: sent.append(message))
    )
    controller._present("标" * 500, "字" * 5000)
    (message,) = sent
    assert (len(message.title), len(message.text)) == (80, 240)
    assert not message.image


# ---- 版本 ----


def test_updates_an_older_program(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.version, there.build = "1.0.0", "1.0.0-abc"
    server.link = "connecting"
    step(server)
    assert there.build == deploy.package()[0]
    assert server.link == "ok"


def test_keeps_the_old_one_running_if_the_update_fails(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.version, there.build = "1.0.0", "1.0.0-abc"
    there.trouble["switch"] = deploy.Refused("新版本没能启动，已经换回原来的")
    server.link = "connecting"
    assert step(server) >= 600
    assert server.link == "older"
    assert "还是旧版本 1.0.0" in server.problem
    server.bring_back()
    step(server, 2)
    assert computer.running
    assert on_disk(computer) == "here"


def test_does_not_keep_interrupting_it(there: There, computer: Computer) -> None:
    """启动不了新版本的话，每试一次都要让它停一阵，所以本人不点「再试」就不再试。"""
    server = moved(computer)
    there.version, there.build = "1.0.0", "1.0.0-abc"
    there.trouble["switch"] = deploy.Refused("新版本没能启动，已经换回原来的")
    server.link = "connecting"
    step(server, 3)
    assert (server.link, there.done.count("switch")) == ("older", 0)
    assert there.running
    there.running = False  # 旧的停了，还是要让它运行
    step(server)
    assert there.running
    server.retry()
    step(server)
    assert (server.link, there.done.count("switch")) == ("ok", 1)


@pytest.mark.parametrize("at", ["install", "examine"])
def test_server_that_can_not_take_the_new_version(
    at: str, there: There, computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """硬盘满了，或者组件下载不下来：连得上，只是装不了，旧的照常运行，也随时能搬回来。"""

    def refuse(*_: Any) -> None:
        raise deploy.Refused("服务器的硬盘快满了，至少要空出 500 MB")

    server = moved(computer)
    there.version, there.build = "1.0.0", "1.0.0-abc"
    there.data["settings"]["monitor"]["interval_minutes"] = 44
    monkeypatch.setattr(deploy, at, refuse)
    server.link, server._copy_at = "connecting", 0.0
    assert step(server) >= 600
    assert server.link == "older"
    assert "硬盘快满了" in server.problem
    assert computer.config.monitor.interval_minutes == 44, "这段时间也要留着底"
    server.bring_back()
    step(server, 2)
    assert computer.running
    assert on_disk(computer) == "here"


def test_does_not_touch_a_newer_program(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.version, there.build = "99.0.0", "99.0.0-abc"
    server.link = "connecting"
    step(server)
    assert server.link == "newer"
    assert there.build == "99.0.0-abc"
    server.bring_back()  # 数据可能看不懂，先不搬
    step(server)
    assert on_disk(computer) == "there"
    assert server.link == "connecting", "还没有看过，不能说「上面的照常运行」"
    step(server)
    assert "请把这台电脑上的" in server.problem
    assert there.running
    assert not computer.running


@pytest.mark.parametrize(
    ("change", "link", "running"),
    [
        ({"running": False}, "newer", True),  # 停了就让它接着运行
        ({"move": "move-2"}, "taken", True),
        ({"running": False, "taken": "someone else"}, "taken", False),
    ],
)
def test_newer_program_surely_runs(
    change: dict[str, Any], link: str, running: bool, there: There, computer: Computer
) -> None:
    """页面上要说「上面的照常运行」，那就要真的是。"""
    server = moved(computer)
    there.version, there.build = "99.0.0", "99.0.0-abc"
    vars(there).update(change)
    server.link = "connecting"
    step(server)
    assert (server.link, there.running) == (link, running)


# ---- 转给那边的操作 ----


def test_relay(there: There, computer: Computer) -> None:
    server = Server(computer)
    with pytest.raises(ServerError, match="正在连接服务器"):
        server.relay("POST", "/api/check", timeout=1)
    server.move(record())
    with pytest.raises(ServerError, match="正在搬"):
        server.relay("POST", "/api/check", timeout=1)
    step(server, 2)
    assert server.relay("GET", "/api/settings", timeout=1).status == 200
    copies = there.done.count("export")
    server.relay("PUT", "/api/settings", b"{}", timeout=1)
    step(server)
    assert there.done.count("export") == copies + 1, "刚改过，马上留一份底"


def test_too_many_at_once(there: There, computer: Computer) -> None:
    """页面上点了好几个慢的，再点的要等一下；连接还是好的，也还在看着那边。"""
    server = moved(computer)
    answers: list[str] = []

    def pile_up() -> None:
        if len(answers) < controller.AT_ONCE - 1:
            answers.append("")
            there.trouble["/api/check"] = pile_up
            server.relay("POST", "/api/check", timeout=1)
            return
        with pytest.raises(ServerError, match="还没有做完"):
            server.relay("POST", "/api/seen", timeout=1)
        there.done.clear()
        assert server.latest()
        step(server)

    there.trouble["/api/check"] = pile_up
    server.relay("POST", "/api/check", timeout=1)
    assert "drop" not in there.done
    assert (server.link, server.problem) == ("ok", "")
    server.relay("POST", "/api/seen", timeout=1)


def test_only_so_many_notes(there: There, computer: Computer, balloons: list[Any]) -> None:
    there.panel["notes"] = [{"at": float(i), "title": str(i), "text": ""} for i in range(50)]
    moved(computer)
    assert len(balloons) <= controller.NOTES_AT_ONCE


def test_retry_answers_at_once(there: There, computer: Computer) -> None:
    """点了「再试」，页面马上就要看得出来正在试。"""
    server = moved(computer)
    there.trouble["/api/state"] = CUT
    step(server)
    assert server.view()["doing"] == ""
    server.retry()
    assert server.view()["doing"] == "正在连接服务器"
    step(server)
    assert (server.link, server.doing) == ("ok", "")


def test_what_the_icon_can_be_sure_of(there: There, computer: Computer) -> None:
    server = Server(computer)
    assert (server.running, server.plight) == (False, "")
    server.move(record())
    assert (server.running, server.plight) == (False, "正在搬到服务器上")
    step(server)
    assert (server.running, server.plight) == (False, "正在连接服务器")
    step(server)
    assert (server.running, server.plight) == (True, "")
    for link in ("lost", "down", "gone", "refused", "taken"):
        server.link = link
        assert not server.running, "说不准，或者已经停了"
        assert server.plight
    for link in ("older", "newer", "updating"):
        server.link = link
        assert server.running
        assert server.plight, "看不到最新的情况"
    server.bring_back()
    assert (server.running, server.plight) == (False, "正在搬回这台电脑")
    server.link = "taken"
    assert server.plight == "已经由另一台电脑接手", "那边的在运行"
    server.link = "ok"
    step(server)
    assert (server.running, server.plight) == (False, "")


def test_check_from_the_menu_without_contact(there: There, computer: Computer) -> None:
    server = moved(computer)
    there.trouble["/api/state"] = CUT
    step(server)
    computer.told.clear()
    server.check_soon()
    assert computer.told == [Result(Status.UNREACHABLE, str(CUT))]


def test_diagnosis_does_not_name_the_server(there: There, computer: Computer) -> None:
    """诊断的结果是要贴给别人看的。"""
    server = moved(computer)
    there.trouble["/api/doctor"] = Dropped(f"和 {HOST}:22 的连接断了")
    (found,) = server.diagnose()
    assert found["level"] == "failed"
    assert HOST not in found["detail"]


def test_record_that_cannot_be_read(computer: Computer) -> None:
    """不知道在哪里运行，就哪里都不能开始。"""
    (computer.config.home / place.RECORD).write_text("{", encoding="utf-8")
    with pytest.raises(StateError, match="不知道是不是正在服务器上运行"):
        Server(computer)


def test_data_from_an_incompatible_program(computer: Computer) -> None:
    before = computer.config.store().load()
    with pytest.raises(StateError, match="看不懂搬来的内容"):
        carry.unpack(computer.config, {"state": {"surprise": 1}, "picks": {}, "settings": {}})
    assert computer.config.store().load() == before


def test_settings_from_the_environment_win(computer: Computer) -> None:
    data = settings.pack(computer.config)
    data["monitor"]["interval_minutes"] = 55
    computer.config.read_only = True
    assert settings.unpack(computer.config, data) is computer.config


# ---- 第一次用 ----


class Setting:
    """装到服务器上的过程，由测试决定服务器怎么样。"""

    def __init__(self, server: Server, there: There) -> None:
        self.server, self.there = server, there
        self.identity = Key.generate()
        self.seen: dict[str, Any] = {}
        self.school: Exception | None = None

    def begin(self, fingerprint: str = "", password: str = "pass-word-1") -> None:
        fingerprint = fingerprint or self.identity.fingerprint
        self.server.set_up(Address(HOST, 22, "root"), fingerprint, password, None)

    def until(self, condition: Callable[[dict[str, Any] | None], Any]) -> dict[str, Any] | None:
        deadline = time.monotonic() + 10
        while True:
            view = self.server.setup.view() if self.server.setup else None
            if condition(view):
                return view
            assert time.monotonic() < deadline, view
            time.sleep(0.01)

    def end(self) -> dict[str, Any] | None:
        return self.until(lambda view: view is None or not view["running"])


@pytest.fixture
def setting(there: There, computer: Computer, monkeypatch: pytest.MonkeyPatch) -> Setting:
    setting = Setting(Server(computer), there)

    def connect(address: Address, host: Key, *, password: str = "", key: Key | None = None) -> Any:
        setting.seen[address.user] = password or key
        return SimpleNamespace(close=lambda: None, step=there.step, there=there)

    def install(connection: Any, machine: Any, report: Callable[[str], None]) -> None:
        with there.step("install"):
            report("正在安装组件（1/22）")
            there.installed = True

    def ask(connection: Any, command: str, *, build: str) -> dict[str, Any]:
        with there.step(command):
            if command == "status":
                return there.status({}, build)
            if setting.school:
                raise setting.school
            return {}

    monkeypatch.setattr(setup_job, "host_key", lambda _: setting.identity)
    monkeypatch.setattr(setup_job, "connect", connect)
    monkeypatch.setattr(deploy, "make_user", lambda *_: Address(HOST, 22, deploy.USER))
    monkeypatch.setattr(deploy, "install", install)
    monkeypatch.setattr(deploy, "ask", ask)
    return setting


def test_sets_up_a_new_server(setting: Setting, there: There, computer: Computer) -> None:
    setting.begin()
    assert setting.end() is None
    place = setting.server.place
    assert place and (place.phase, place.host, place.user) == ("moving", HOST, "ruc-score")
    assert setting.seen["root"] == "pass-word-1"
    assert isinstance(setting.seen["ruc-score"], Key)
    kept = (computer.config.home / "server.json").read_text(encoding="utf-8")
    assert "pass-word-1" not in kept
    assert "PRIVATE KEY" not in kept
    assert not computer.running


def test_someone_else_answers(
    setting: Setting, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    """看指纹和填密码之间，换了一台服务器来回答：密码不能交给它。"""
    setting.begin(fingerprint="SHA256:something-else")
    view = setting.end()
    assert view and "指纹和刚才不一样" in view["error"]
    assert setting.seen == {}
    assert computer.running
    assert balloons == [], "刚填完就看到了，不用再弹"


@pytest.mark.parametrize("at", ["install", "status", "school"])
def test_broken_off_while_installing(
    at: str, setting: Setting, there: There, computer: Computer
) -> None:
    there.trouble[at] = CUT
    setting.begin()
    view = setting.end()
    assert view and view["error"] == str(CUT)
    assert computer.running, "还没有搬，这边一直照常运行"
    assert on_disk(computer) == "left"
    assert not setting.server.away
    assert setting.server.view()["stopped"], "还没有开始运行过，不能说可能还在选课"
    step(setting.server)
    assert not there.installed
    assert on_disk(computer) == "here"
    setting.server.dismiss_setup()
    assert setting.server.setup is None


def test_server_that_cannot_reach_the_school(
    setting: Setting, there: There, computer: Computer, balloons: list[tuple[str, str]]
) -> None:
    setting.school = deploy.Refused("连不上 cas.ruc.edu.cn")
    setting.begin()
    view = setting.end()
    assert view and "打不开学校的网站" in view["error"]
    assert computer.running
    ((title, text),) = balloons  # 装了一两分钟，本人多半在做别的
    assert title == "没有装到服务器上"
    assert "打不开学校的网站" in text


def test_cancelling(setting: Setting, there: There, computer: Computer) -> None:
    there.trouble["install"] = lambda: setting.server.dismiss_setup()
    setting.begin()
    view = setting.end()
    assert view and view["error"] == "没有装，还在这台电脑上运行"
    assert computer.running
    step(setting.server)
    assert on_disk(computer) == "here"


def test_only_one_at_a_time(setting: Setting, there: There, computer: Computer) -> None:
    there.installed, there.data = True, {"state": State(owner="2024200001").to_dict()}
    setting.begin()
    setting.until(lambda view: view and view["question"])
    with pytest.raises(ServerError, match="前一次还没有做完"):
        setting.begin()
    setting.server.dismiss_setup()
    setting.end()
    with pytest.raises(ServerError, match="还没有删掉"):
        setting.begin()


@pytest.mark.parametrize("choice", ["theirs", "mine"])
def test_there_is_one_already(
    choice: str,
    setting: Setting,
    there: There,
    computer: Computer,
    balloons: list[tuple[str, str]],
) -> None:
    theirs = State(owner="2024200001", session=Session(name="林知夏", token="there"))
    there.data, there.move = {"state": theirs.to_dict(), "picks": Picks().to_dict()}, "move-0"
    there.data["settings"] = settings.pack(computer.config)
    there.installed = there.running = True
    setting.begin()
    view = setting.until(lambda view: view and view["question"])
    assert view and [one["key"] for one in view["question"]["choices"]] == ["theirs", "mine"]
    assert "1 个班要在那边重新加" in view["question"]["text"]
    assert [title for title, _ in balloons] == ["装到服务器上，还差一步"]
    assert computer.running
    setting.server.answer("neither")  # 不认识的答案不算
    assert setting.server.setup and setting.server.setup.question
    setting.server.answer(choice)
    assert setting.end() is None
    step(setting.server, 2)
    assert setting.server.link == "ok"
    assert there.data["state"]["session"]["token"] == ("there" if choice == "theirs" else "jwt")
    kept = computer.config.store().load().session
    assert kept is None or not kept.token


@pytest.mark.parametrize("taken", ["", "someone else"])
def test_agreed_to_replace_exactly_this_one(
    taken: str, setting: Setting, there: There, computer: Computer
) -> None:
    """记下同意换掉的是哪一份；已经搬走、还没删掉的那种不用问，也要记。"""
    there.data, there.move = {"state": State(owner="2024200001").to_dict()}, "move-0"
    there.installed, there.taken = True, taken
    setting.begin()
    if not taken:
        setting.until(lambda view: view and view["question"])
        setting.server.answer("mine")
    assert setting.end() is None
    assert setting.server.place
    assert setting.server.place.over == "move-0"
    step(setting.server)
    assert there.move == setting.server.place.move


def test_somebody_elses_is_not_offered(setting: Setting, there: There, computer: Computer) -> None:
    there.installed, there.data = True, {"state": State(owner="2023299999").to_dict()}
    setting.begin()
    view = setting.until(lambda view: view and view["question"])
    assert view and [one["key"] for one in view["question"]["choices"]] == ["mine"]
    assert "不是同一个账号" in view["question"]["text"]
    setting.server.dismiss_setup()
    setting.end()
