"""在这台电脑和服务器之间搬东西：登录状态、成绩记录、选课清单、作业、课表和设置。

两边的文件各用各的密钥加密，所以搬的是内容，不是文件。路上由 SSH 加密。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from ruc_score import settings
from ruc_score.client import Session
from ruc_score.config import Config
from ruc_score.errors import StateError
from ruc_score.homework import Notebook, notebook_store
from ruc_score.notify import Notifier
from ruc_score.picks import Picks
from ruc_score.schedule import Shelf, on_shelf, shelf_store
from ruc_score.storage import SealedStore, State


def pick_store(config: Config) -> SealedStore[Picks]:
    return SealedStore(config.home / "picks.enc", config.resolve_key(), Picks)


def pack(config: Config, *, login: bool, password: bool = False) -> dict[str, Any]:
    """``login`` 是登录状态要不要一起带上；不带的话，只留下是谁、什么时候登录的，用来显示。"""
    state = config.store().load()
    if not login:
        state.session = _without_secrets(state.session)
    if not password:
        state.credentials = None
    shelf = on_shelf(shelf_store(config))
    mine = notebook_store(config).load().mine(state.owner)
    return {
        "state": state.to_dict(),
        "picks": pick_store(config).load().to_dict(),
        "homework": Notebook(mine).to_dict(),
        "timetable": (shelf if shelf.owner == state.owner else Shelf()).to_dict(),
        "settings": settings.pack(config),
    }


def unpack(config: Config, data: dict[str, Any]) -> Config:
    """换成搬来的内容，原来的就没有了。看不懂的话什么也不改。

    那边是旧版本的话，没有作业和课表，这边的就留着。
    """
    try:
        state, picks = State.from_dict(data["state"]), Picks.from_dict(data["picks"])
        notebook = Notebook.from_dict(data["homework"]) if "homework" in data else None
        shelf = Shelf.from_dict(data["timetable"]) if "timetable" in data else None
        Notifier(data["settings"]["notify"])
    except (KeyError, TypeError, ValueError) as exc:
        raise StateError(
            f"看不懂搬来的内容（{type(exc).__name__}），两边的版本可能不一样"
        ) from None
    config = settings.unpack(config, data["settings"])
    config.store().save(state)
    pick_store(config).save(picks)
    if notebook:
        store = notebook_store(config)
        with store.update() as local:
            others = [item for item in local.items if item.owner != state.owner]
            local.items = others + notebook.mine(state.owner)
    if shelf:
        shelf_store(config).save(shelf)
    return config


def leave_login(config: Config) -> None:
    """登录状态已经搬走了，这边的不再用，也不留着。"""
    with config.store().update() as state:
        state.session = _without_secrets(state.session)
        state.credentials = None


def _without_secrets(session: Session | None) -> Session | None:
    return replace(session, token="", cookies=[]) if session else None
