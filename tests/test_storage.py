from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from ruc_score import storage
from ruc_score.client import Session
from ruc_score.config import Config
from ruc_score.diff import Change, FieldChange
from ruc_score.errors import ConfigError, StateError
from ruc_score.models import Course, Rank, Snapshot
from ruc_score.storage import (
    Credentials,
    HistoryEntry,
    State,
    StateStore,
    Vault,
    delete,
    export_session,
    file_lock,
    import_session,
    write_private,
)

KEY = "unit-test-key-0123456789"


@pytest.fixture
def store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "deep" / "state.enc", KEY)


def test_state_round_trip(store: StateStore) -> None:
    course = Course("1", "数学", score="90", items={"平时": "88"})
    change = Change("changed", course, (FieldChange("最终成绩", "80", "90"),))
    state = State(
        session=Session(cookies=[{"name": "TGC", "expires": 5}], token="t", username="42"),
        owner="42",
        credentials=Credentials("42", "hunter2"),
        snapshot=Snapshot(1.0, courses=(course,), rank=Rank("12")),
        history=[HistoryEntry(1.0, [change], 3.5, 3.6)],
        unsent={"pushplus": [change]},
        missing={"1": 2},
    )
    store.save(state)
    assert store.load() == state


def test_missing_file_is_an_empty_state(store: StateStore) -> None:
    assert store.load() == State()


def test_nothing_readable_reaches_the_disk(store: StateStore) -> None:
    secret = Credentials("2023200001", "hunter2")
    store.save(State(owner="2023200001", credentials=secret, last_error="数学 90"))
    blob = store.path.read_bytes()
    assert b"2023200001" not in blob
    assert b"hunter2" not in blob
    assert "数学".encode() not in blob
    if os.name == "posix":
        assert store.path.stat().st_mode & 0o077 == 0


def test_wrong_key_and_damaged_file(store: StateStore) -> None:
    store.save(State(owner="42"))
    with pytest.raises(StateError, match="RUC_SCORE_KEY"):
        StateStore(store.path, "another-key-0123456789").load()
    store.path.write_bytes(store.path.read_bytes()[:-9])
    with pytest.raises(StateError):
        store.load()
    store.path.write_bytes(b"hello")
    with pytest.raises(StateError, match="格式"):
        store.load()


def test_weak_key_is_rejected() -> None:
    with pytest.raises(ConfigError, match="16"):
        Vault("short")


def test_concurrent_updates_are_not_lost(store: StateStore) -> None:
    def bump() -> None:
        for _ in range(3):
            with store.update() as state:
                state.failures += 1

    threads = [threading.Thread(target=bump) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert store.load().failures == 12


def test_other_processes_wait_their_turn(store: StateStore) -> None:
    """面板在后台运行的同时，本人在终端里登录。"""
    store.save(State())
    code = """
import sys, pathlib
from ruc_score.storage import StateStore
store = StateStore(pathlib.Path(sys.argv[1]), sys.argv[2])
for _ in range(5):
    with store.update() as state:
        state.failures += 1
"""
    command = [sys.executable, "-c", code, str(store.path), KEY]
    others = [subprocess.Popen(command) for _ in range(3)]
    while any(other.poll() is None for other in others):
        with store.update() as state:
            state.outage_notified = True
    assert [other.returncode for other in others] == [0, 0, 0]
    assert store.load().failures == 15


def test_a_stuck_process_does_not_block_forever(
    store: StateStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save(State())
    monkeypatch.setattr(storage, "LOCK_SECONDS", 0.1)
    with (
        file_lock(store.path.with_name("state.enc.lock")),
        pytest.raises(StateError, match="占用"),
    ):
        store.load()
    store.load()


@pytest.mark.parametrize("deleting", [False, True])
def test_file_being_read_can_still_be_replaced(deleting: bool, tmp_path: Path) -> None:
    """杀毒软件扫描时会短暂占用文件，Windows 上这时不能替换，也不能删。"""
    path = tmp_path / "file"
    path.write_bytes(b"old")

    def scan() -> None:
        with path.open("rb"):
            opened.set()
            time.sleep(0.3)

    opened = threading.Event()
    scanner = threading.Thread(target=scan)
    scanner.start()
    opened.wait()
    delete(path) if deleting else write_private(path, b"new")
    scanner.join()
    assert path.exists() != deleting
    assert deleting or path.read_bytes() == b"new"


def test_key_is_generated_only_once(tmp_path: Path) -> None:
    keys: list[str] = []
    start = threading.Barrier(6)

    def first_run() -> None:
        config = Config(home=tmp_path / "home")
        start.wait()
        keys.append(config.resolve_key())

    threads = [threading.Thread(target=first_run) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(keys) == 6 and len(set(keys)) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 的用户目录本来就只有本人能进")
def test_other_users_cannot_look_inside(store: StateStore) -> None:
    store.save(State())
    assert store.path.parent.stat().st_mode & 0o077 == 0
    assert store.path.stat().st_mode & 0o077 == 0


def test_failed_update_changes_nothing(store: StateStore) -> None:
    store.save(State(owner="42"))
    with pytest.raises(RuntimeError), store.update() as state:
        state.owner = "7"
        raise RuntimeError
    assert store.load().owner == "42"
    assert {p.name for p in store.path.parent.iterdir()} == {"state.enc", "state.enc.lock"}


def test_session_can_be_carried_to_the_cloud() -> None:
    session = Session(token="t", username="42", login_at=3.0)
    text = export_session(Vault(KEY), session, "42")
    wrapped = "\n".join(text[i : i + 60] for i in range(0, len(text), 60))  # 复制时常被折行
    assert import_session(Vault(KEY), wrapped) == (session, "42")
    with pytest.raises(StateError):
        import_session(Vault("another-key-0123456789"), text)
    with pytest.raises(StateError):
        import_session(Vault(KEY), text[:-7])


def test_exported_session_suits_older_versions() -> None:
    """云端的程序可能是早些时候的版本，遇到不认识的字段会出错。"""
    text = export_session(Vault(KEY), Session(silent_at=5.0), "42")
    data = json.loads(Vault(KEY).open(base64.urlsafe_b64decode(text)))
    assert "silent_at" not in data["session"]
