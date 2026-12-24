"""从桌面版锁定的版本里，挑出放到服务器上运行时要用的，写进 remote/requirements.txt。

改动 requirements.txt 以后运行一次：python packaging/server_lock.py
"""

from __future__ import annotations

import re
from importlib.metadata import requires
from pathlib import Path

import tomlkit
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).parents[1]
TARGET = ROOT / "src/ruc_score/remote/requirements.txt"
SERVER = {"sys_platform": "linux", "platform_system": "Linux", "python_version": "3.13"}
NOT_THERE = {"asyncssh"}
"""只有电脑这一头才用。"""


def lock() -> str:
    project = tomlkit.parse((ROOT / "pyproject.toml").read_text(encoding="utf-8")).unwrap()
    waiting = [Requirement(line) for line in project["project"]["dependencies"]]
    chosen = set(NOT_THERE)
    while waiting:
        needed = waiting.pop()
        name = canonicalize_name(needed.name)
        if name in chosen or (
            needed.marker and not needed.marker.evaluate({**SERVER, "extra": ""})
        ):
            continue
        chosen.add(name)
        waiting += [Requirement(line) for line in requires(name) or ()]
    locked = (ROOT / "packaging/requirements.txt").read_text(encoding="utf-8")
    entries = re.findall(r"^(([\w.-]+)==\S+ \\\n(?:    --hash=\S+(?: \\)?\n)+)", locked, flags=re.M)
    kept = [entry for entry, name in entries if name in chosen - NOT_THERE]
    assert len(kept) == len(chosen - NOT_THERE), "requirements.txt 里还缺几个，先重新锁定版本"
    return "# 由 packaging/server_lock.py 生成\n" + "".join(kept)


if __name__ == "__main__":
    TARGET.write_text(lock(), encoding="utf-8", newline="\n")
