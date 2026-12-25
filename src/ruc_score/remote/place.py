"""查分和选课现在在哪里运行：这台电脑上，还是服务器上。

同一个账号只能在一个地方登录，两处同时运行会互相挤掉，还会各选各的课。所以这台电脑上的
每个 RUC-Score，不管是面板还是命令，用登录态之前都要先看这里。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from ruc_score.errors import Elsewhere, StateError
from ruc_score.storage import delete, write_private

RECORD = "server.json"

Phase = Literal["moving", "there", "leaving", "left"]
"""
``moving``   正在搬过去，那边可能已经开始运行了
``there``    在服务器上运行
``leaving``  正在搬回来，那边可能还没有停
``left``     已经在这台电脑上运行了，但那边的程序还没能停掉、删掉
"""


@dataclass(frozen=True)
class Place:
    phase: Phase
    move: str
    """这一次搬家的编号。断在中间再接着搬时，服务器靠它知道是不是已经收到了。"""
    since: float
    host: str
    port: int
    user: str
    host_key: str
    """服务器的身份。对不上就不连。"""
    secret: str
    """登录服务器用的私钥，加密过的。"""
    with_password: bool = False
    """保存在这台电脑上的学校密码，本人让不让一起搬过去。"""
    over: str = ""
    """搬去的时候那边已经有一份，本人同意换掉的是哪一次搬来的。"""
    removing: bool = False
    """已经让那边全部删掉，还没有删完。钥匙是最后删的，所以之后要是登录不了，就是删完了。"""
    everyone: bool = False
    """别的电脑也连着的话，本人还是要停掉、删掉。"""
    stopped: bool = False
    """确定那边没有在运行，只是还没有删掉。"""

    @property
    def away(self) -> bool:
        """这台电脑上不能运行。只有确定那边没有在运行，或者本人确认过，才算在这边。"""
        return self.phase != "left"

    @classmethod
    def load(cls, home: Path) -> Place | None:
        """没有放到服务器上就是 ``None``。"""
        path = home / RECORD
        try:
            return cls(**json.loads(path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError):
            raise StateError(
                f"{path} 读不出来，不知道是不是正在服务器上运行。"
                "确定没有的话，删掉这个文件就能在这台电脑上用"
            ) from None

    def save(self, home: Path) -> Place:
        write_private(home / RECORD, json.dumps(asdict(self)).encode())
        return self

    def turn(self, phase: Phase, home: Path) -> Place:
        return replace(self, phase=phase, removing=False).save(home)


def forget(home: Path) -> None:
    delete(home / RECORD)


def insist_here(home: Path) -> None:
    """正在服务器上运行的话，这台电脑上就不能用登录态。"""
    if runs_on(home):
        raise Elsewhere(
            "查分和选课现在在服务器上运行，请打开面板操作。"
            "想在这台电脑上用命令，要先在面板的「设置」里搬回来"
        )


def runs_on(home: Path) -> str:
    """现在在哪台服务器上运行。在这台电脑上就是空的。"""
    place = Place.load(home)
    return place.host if place and place.away else ""
