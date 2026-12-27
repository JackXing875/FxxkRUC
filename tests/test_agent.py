"""服务器上的那一头。systemd 由假的代替，真的由 test_server_live.py 检查。"""

from __future__ import annotations

import errno
import io
import json
import shutil
import signal
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ruc_score import __version__, logs, settings
from ruc_score.client import Session
from ruc_score.config import build_config
from ruc_score.errors import NotifyError, RucScoreError
from ruc_score.notify import Message
from ruc_score.picks import Picks
from ruc_score.remote import MARK, agent, carry
from ruc_score.remote.outbox import Outbox
from ruc_score.storage import Credentials, State

ON_THE_SERVER = pytest.mark.skipif(sys.platform == "win32", reason="只在 Linux 服务器上运行")
ME = {"move": "move-1", "who": "SHA256:me/+", "over": ""}


class Systemd:
    """记下启动、停止了什么。"""

    def __init__(self) -> None:
        self.running = ""
        """正在运行的版本。"""
        self.broken: set[str] = set()
        self.log: list[str] = []


@pytest.fixture
def systemd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Systemd:
    systemd, base = Systemd(), tmp_path / "ruc-score"
    base.mkdir()
    monkeypatch.setattr(agent, "BASE", base)
    monkeypatch.setattr(agent, "DATA", base / "data")
    monkeypatch.setattr(agent, "CURRENT", base / "current")
    monkeypatch.setattr(agent, "_unit_path", lambda: tmp_path / "ruc-score.service")

    def launch(text: str = "") -> None:
        build = (base / "current").readlink().name
        (tmp_path / "ruc-score.service").write_text(text or agent.UNIT_TEXT, encoding="utf-8")
        systemd.log.append(f"启动 {build}")
        if build in systemd.broken:
            (base / "data/state.enc").write_bytes(b"spoiled")
            raise RucScoreError("服务器上的程序没能启动：内存不够")
        systemd.running = build

    def stop() -> None:
        systemd.log.append("停下")
        systemd.running = ""

    monkeypatch.setattr(agent, "_launch", launch)
    monkeypatch.setattr(agent, "_stop", stop)
    monkeypatch.setattr(agent, "_healthy", lambda: bool(systemd.running))
    monkeypatch.setattr(Path, "home", lambda: pytest.fail("测试不能碰真的主目录"))
    return systemd


def become(build: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """现在说话的是这个版本的程序。"""
    place = agent.BASE / build
    python = agent.BASE / "cpython-3.13" / "bin"
    python.mkdir(parents=True, exist_ok=True)
    (python / "python3").touch()
    (place / "bin").mkdir(parents=True, exist_ok=True)
    (place / "ready").touch()
    (place / "bin/python").unlink(missing_ok=True)
    (place / "bin/python").symlink_to(python / "python3")
    monkeypatch.setattr(sys, "prefix", str(place))


def luggage(tmp_path: Path, owner: str = "2024200001") -> dict[str, Any]:
    config = build_config({"monitor": {"interval_minutes": 33}}, tmp_path / f"home-{owner}")
    session = Session(token="jwt", username=owner, name="林知夏")
    credentials = Credentials(owner, "a secret")
    config.store().save(State(session=session, owner=owner, credentials=credentials))
    carry.pick_store(config).save(Picks(owner, interval=15))
    return carry.pack(config, login=True, password=True)


@ON_THE_SERVER
def test_moving_in(systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    become("2.3.0-a", monkeypatch)
    assert agent.status({})["owner"] == ""
    order = {**ME, "data": luggage(tmp_path)}
    agent.begin(order)
    assert systemd.running == "2.3.0-a"
    assert agent.status({}) == {
        "version": __version__,
        "build": "2.3.0-a",
        "move": "move-1",
        "owner": "2024200001",
        "name": "林知夏",
    }
    assert agent._config().monitor.interval_minutes == 33
    assert (agent.DATA / agent.HELLO).exists()
    # 断线以后又来了一次：这中间记下的新东西不能被盖掉
    with agent._config().store().update() as state:
        state.last_check_at = 5.0
    agent.begin(order)
    assert agent._config().store().load().last_check_at == 5.0


@ON_THE_SERVER
def test_luggage_that_makes_no_sense(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """换成另一台电脑的，但是内容看不懂：原来的照常运行。"""
    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    order = {**ME, "move": "move-2", "over": "move-1"}
    with pytest.raises(RucScoreError, match="看不懂"):
        agent.begin({**order, "data": {"state": {"x": 1}, "picks": {}, "settings": {}}})
    assert systemd.running == "2.3.0-a"
    assert agent.status({})["move"] == "move-1"


@ON_THE_SERVER
def test_moving_out(systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    copy = agent.export(ME)["data"]["state"]
    assert (copy["session"]["token"], copy["credentials"]) == ("", None)
    other = {**ME, "who": "SHA256:other"}
    devices = agent.DATA / "mobile-devices.enc"
    devices.write_bytes(b"only-on-the-server")
    data = agent.stop(ME)["data"]
    assert not devices.exists()
    assert "only-on-the-server" not in str(data)
    assert not systemd.running
    assert data["state"]["session"]["token"] == "jwt"
    assert data["state"]["credentials"]["password"] == "a secret"
    assert agent.stop(ME)["data"] == data, "回答没收到，再问一次"
    for command in (agent.start, agent.stop, agent.export, agent.switch):
        with pytest.raises(agent.Taken, match="另一台电脑把它搬走了"):
            command(other)
    assert not systemd.running
    assert agent.status({})["owner"] == "", "搬走了的，不算上面还有一份"
    agent.start(ME)  # 又不想搬了
    assert systemd.running
    agent.export(other)


@ON_THE_SERVER
def test_somebody_else_moved_in(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    become("2.3.0-a", monkeypatch)
    mine = {**ME, "data": luggage(tmp_path)}
    theirs = {"move": "move-2", "who": "x", "data": luggage(tmp_path, "2024200002")}
    agent.begin(mine)
    with pytest.raises(agent.Taken, match="从另一台电脑搬来的"):
        agent.begin({**theirs, "over": ""})  # 那时还没有我的，所以没有同意过要换掉
    assert agent.status({})["owner"] == "2024200001"
    agent.begin({**theirs, "over": "move-1"})
    for command in (agent.start, agent.stop, agent.export, agent.switch):
        with pytest.raises(agent.Taken, match="从另一台电脑搬来的"):
            command(ME)
    with pytest.raises(agent.Taken):
        agent.begin(mine)  # 搬到一半电脑关了，过几天才接着搬
    assert systemd.running
    assert agent.status({})["owner"] == "2024200002"


@ON_THE_SERVER
def test_moving_in_did_not_work(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """没能启动就停下来，不能让它自己反复地试：电脑上马上要接着运行了。"""
    become("2.3.0-a", monkeypatch)
    systemd.broken.add("2.3.0-a")
    order = {**ME, "data": luggage(tmp_path)}
    with pytest.raises(RucScoreError, match="内存不够"):
        agent.begin(order)
    assert systemd.log[-1] == "停下"
    assert (agent.DATA / agent.TAKEN).read_text(encoding="utf-8") == ME["who"]
    systemd.broken.clear()
    agent.begin(order)  # 说没有搬成的那句话，电脑没有收到
    assert systemd.running
    assert not (agent.DATA / agent.TAKEN).exists()


@ON_THE_SERVER
def test_who_is_using_it(systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """记下哪几台电脑连着，删除的时候要看（见 remove.sh）。"""
    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    agent.export(ME)
    agent.export({**ME, "who": "SHA256:other"})
    with pytest.raises(agent.Taken):
        agent.export({**ME, "who": "SHA256:stranger", "move": "move-0"})
    names = [place.name for place in (agent.DATA / agent.COMPUTERS).iterdir()]
    assert sorted(names) == ["SHA256:me_+", "SHA256:other"]


@ON_THE_SERVER
def test_starting_twice_does_not_interrupt(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    before = list(systemd.log)
    agent.start(ME)
    assert systemd.log == before
    systemd.running = ""
    agent.start(ME)
    assert systemd.running


@ON_THE_SERVER
def test_updating(systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for build in ("2.3.0-a", "2.4.0-b", "2.5.0-c"):
        become(build, monkeypatch)
        agent.begin({**ME, "data": luggage(tmp_path)}) if build[2] == "3" else agent.switch(ME)
        assert systemd.running == build
    kept = sorted(place.name for place in agent.BASE.iterdir() if (place / "ready").exists())
    assert kept == ["2.4.0-b", "2.5.0-c", "current"], "留着上一个版本，更早的删掉"
    assert (agent.BASE / "cpython-3.13").exists()
    assert not (agent.BASE / "data.before").exists(), "里面有登录和密码，用完就不能留着"


@ON_THE_SERVER
def test_update_that_does_not_start(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    agent._unit_path().write_text("old unit", encoding="utf-8")
    become("2.4.0-b", monkeypatch)
    systemd.broken.add("2.4.0-b")
    with pytest.raises(RucScoreError, match=r"已经换回原来的.*内存不够"):
        agent.switch(ME)
    assert systemd.running == "2.3.0-a"
    assert agent._unit_path().read_text(encoding="utf-8") == "old unit"
    assert agent.status({})["owner"] == "2024200001", "新版本弄坏的数据也换回来"


@ON_THE_SERVER
def test_no_room_for_a_backup(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    become("2.4.0-b", monkeypatch)
    monkeypatch.setattr(shutil, "copytree", full)
    with pytest.raises(RucScoreError, match="硬盘可能满了"):
        agent.switch(ME)
    assert systemd.running == "2.3.0-a", "停下来了，就要让它重新运行"


@ON_THE_SERVER
def test_broken_off_in_the_middle(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """服务器正好在换数据的时候重启了：原来的不能丢，留下的副本也不能一直留着。"""
    become("2.3.0-a", monkeypatch)
    agent.begin({**ME, "data": luggage(tmp_path)})
    agent.DATA.rename(agent.BASE / "data.old")
    for name in ("data.new", "data.before"):
        (agent.BASE / name).mkdir()
    with agent._alone():
        assert agent.status({})["owner"] == "2024200001"
    assert not list(agent.BASE.glob("data.*"))


def test_reason_is_from_this_start(systemd: Systemd) -> None:
    """日志里最后一行可能是很久以前写的，不能当成这次没能启动的原因。"""
    agent.DATA.mkdir()
    log = agent.DATA / "ruc-score.log"
    assert agent._last_words(agent._log_size()) == "没有留下日志"
    log.write_text("已启动，版本 2.3.0\n", encoding="utf-8")
    before = agent._log_size()
    assert agent._last_words(before) == "没有留下日志"
    with log.open("a", encoding="utf-8") as file:
        file.write("读不出状态文件\n")
    assert agent._last_words(before) == "读不出状态文件"


@pytest.mark.parametrize(
    ("mishap", "reason"),
    [(RucScoreError("读不出状态文件"), "读不出状态文件"), (MemoryError(), "MemoryError")],
)
def test_says_why_it_will_not_start(
    systemd: Systemd, monkeypatch: pytest.MonkeyPatch, mishap: Exception, reason: str
) -> None:
    """一启动就出错的话，电脑上要看得到原因。"""

    def fail(*_: Any, **__: Any) -> None:
        raise mishap

    monkeypatch.setattr(signal, "signal", lambda *_: None)
    monkeypatch.setattr(logs, "configure", agent.log.addHandler)
    monkeypatch.setattr(agent, "_socket", lambda: agent.BASE / "ruc-score.sock")
    monkeypatch.setattr(agent.web, "hosting", fail)
    try:
        with pytest.raises(type(mishap)):
            agent.serve()
    finally:
        for handler in agent.log.handlers[:]:
            agent.log.removeHandler(handler)
            handler.close()
    assert agent._last_words(0) == reason


@ON_THE_SERVER
def test_unused_python_is_cleaned_up(
    systemd: Systemd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """主目录可能是个链接，不能因为路径写法不一样，把正在用的也删了。"""
    link = tmp_path / "another-name"
    link.symlink_to(agent.BASE)
    monkeypatch.setattr(agent, "BASE", link)
    become("2.3.0-a", monkeypatch)
    (link / "cpython-3.12").mkdir()
    (link / "data").mkdir()
    agent._tidy("2.3.0-a")
    assert sorted(place.name for place in link.iterdir()) == ["2.3.0-a", "cpython-3.13", "data"]


@ON_THE_SERVER
def test_one_after_another(systemd: Systemd) -> None:
    order: list[str] = []

    def job(name: str) -> None:
        with agent._alone():
            order.append(f"{name} 开始")
            time.sleep(0.1)
            order.append(f"{name} 结束")

    threads = [threading.Thread(target=job, args=(name,)) for name in "甲乙"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [entry.split()[1] for entry in order] == ["开始", "结束"] * 2


@pytest.mark.parametrize(
    ("problem", "answer"),
    [
        (None, {"ok": 1}),
        (RucScoreError("原因"), {"error": "原因"}),
        (agent.Taken("搬走了"), {"error": "搬走了", "taken": True}),
        (OSError(errno.ENOSPC, "No space left on device"), {"error": "服务器的硬盘满了"}),
    ],
)
def test_answers_are_json(
    problem: Exception | None,
    answer: dict[str, Any],
    systemd: Systemd,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def job(order: dict[str, Any]) -> dict[str, Any]:
        assert order == {"move": "x"}
        if problem:
            raise problem
        return {"ok": 1}

    monkeypatch.setitem(agent.COMMANDS, "start", job)
    monkeypatch.setattr(sys, "argv", ["agent", "start"])
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b'{"move": "x"}')))
    agent.main()
    mark, text = capsys.readouterr().out.splitlines()
    assert (mark, json.loads(text)) == (MARK, answer)


def test_settings_of_the_server_itself_do_not_count(
    systemd: Systemd, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RUC_SCORE_INTERVAL_MINUTES", "3")
    monkeypatch.setenv("RUC_SCORE_JW_URL", "http://127.0.0.1:9")
    config = agent._config()
    assert config.home == agent.DATA
    assert not config.read_only
    assert config.jw_url == "http://127.0.0.1:9", "测试时要连假的学校"
    assert settings.pack(config)["notify"] == []


# ---- 要在电脑上弹出来的 ----


def test_outbox() -> None:
    now = [1000.0]
    outbox = Outbox("move-1", clock=lambda: now[0])
    outbox.put(Message("出分了", "史学概论\n\n95", "", ""))
    note = {"at": 1000.0, "title": "出分了", "text": "史学概论\n95"}
    assert outbox.collect() == [note]
    assert outbox.collect() == [note], "可能不止一台电脑来取"
    now[0] += 80
    outbox.put(Message("又出分了", "目录学 90", "", ""))
    now[0] += 11  # 很久没有电脑来取了
    with pytest.raises(NotifyError, match="没有电脑连着"):
        outbox.put(Message("弹不出来", "", "", ""))
    now[0] += 100
    assert [entry["title"] for entry in outbox.collect()] == ["又出分了"]
