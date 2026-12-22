"""scripts/ci-state.sh：GitHub Actions 里状态文件的存取。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "ci-state.sh"
BRANCH = "refs/heads/ruc-score-state"


def find_bash() -> str | None:
    git = shutil.which("git")
    if sys.platform != "win32" or not git:
        return shutil.which("bash") if git else None
    # Windows 自带的 bash 是 WSL，要用 Git 附带的那个
    candidates = (folder / "bin" / "bash.exe" for folder in Path(git).parents)
    return next((str(bash) for bash in candidates if bash.exists()), None)


BASH = find_bash()
pytestmark = pytest.mark.skipif(BASH is None, reason="需要 git 和 bash")


class Checkout:
    def __init__(self, folder: Path) -> None:
        self.remote = folder / "remote.git"
        self.work = folder / "work"
        self.home = folder / "state"
        self.git("init", "--quiet", "--bare", str(self.remote), cwd=folder)
        self.git("init", "--quiet", str(self.work), cwd=folder)
        self.git("remote", "add", "origin", self.remote.as_uri())

    @property
    def state(self) -> Path:
        return self.home / "state.enc"

    def git(self, *args: str, cwd: Path | None = None) -> str:
        done = subprocess.run(
            ["git", *args], cwd=cwd or self.work, check=True, capture_output=True, encoding="utf-8"
        )
        return done.stdout.strip()

    def run(self, action: str) -> tuple[int, str]:
        assert BASH
        done = subprocess.run(
            [BASH, SCRIPT.as_posix(), action],
            cwd=self.work,
            env={**os.environ, "RUC_SCORE_HOME": self.home.as_posix()},
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        return done.returncode, done.stdout + done.stderr


@pytest.fixture
def checkout(tmp_path: Path) -> Checkout:
    return Checkout(tmp_path)


def test_state_survives_between_runs(checkout: Checkout) -> None:
    assert checkout.run("pull") == (0, "还没有保存过状态\n")
    assert checkout.run("push") == (0, "没有需要保存的状态\n")
    for content in (b"\x00first\r\n", b"\xffsecond\n"):
        checkout.state.write_bytes(content)
        assert checkout.run("push") == (0, "状态已保存\n")
        checkout.state.unlink()
        assert checkout.run("pull") == (0, "已取回上次的状态\n")
        assert checkout.state.read_bytes() == content
    log = checkout.git("log", "--format=%an %s", BRANCH, cwd=checkout.remote)
    assert log == "ruc-score 加密的查分状态", "只应保留最新一份，不留历史"


def test_unreachable_remote_is_not_mistaken_for_a_first_run(checkout: Checkout) -> None:
    """否则已有的登录态和成绩记录会被一份空的覆盖掉。"""
    checkout.git("remote", "set-url", "origin", (checkout.work / "missing.git").as_uri())
    code, output = checkout.run("pull")
    assert code != 0
    assert "取不到保存的状态" in output
