"""看看 GitHub 上有没有新版本，把新的安装程序下载下来。

网页版只在本人点「检查更新」时才联网；桌面版每天看一次，见 ``desktop/updater.py``。
"""

from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Callable
from pathlib import Path

import requests

from ruc_score import __version__
from ruc_score.errors import NetworkError
from ruc_score.storage import delete, private_dir, rename

PROJECT = "https://github.com/JackXing875/FxxkRUC"
RELEASES = f"{PROJECT}/releases/latest"
SETUP = "RUC-Score-Setup.exe"
CHECKSUM = f"{SETUP}.sha256"
"""安装程序的 SHA-256，发布时和它放在一起，见 .github/workflows/release.yml。"""
PIECE = 128 * 1024
ROOM = 100 * 1024 * 1024
"""硬盘上至少要空着这么多：安装程序 20 MB，装的时候还要放一份 44 MB 的新文件。"""

UNREACHABLE = "连不上 GitHub，过一会儿再试"


class Unfit(NetworkError):
    """马上再下一遍也没有用：下载下来的不是发布的那一份，或者硬盘放不下。"""


def newer_version() -> str:
    """比现在新的版本号；已经是最新的就是空字符串。"""
    try:
        # 这个地址会跳转到最新一版的页面。GitHub 的接口按网络出口限次数，校园网里容易用完
        reply = requests.head(f"{PROJECT}/releases/latest", allow_redirects=False, timeout=15)
    except requests.RequestException:
        raise NetworkError(UNREACHABLE) from None
    found = re.search(r"/tag/v([\d.]+)$", reply.headers.get("Location", ""))
    if not found:
        raise NetworkError(f"GitHub 没有说最新版是哪个（HTTP {reply.status_code}），过一会儿再试")
    return found[1] if _numbers(found[1]) > _numbers(__version__) else ""


def _numbers(version: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", version)]


def expected_sum(version: str) -> str:
    """发布页上写的，这一版安装程序的 SHA-256。"""
    try:
        reply = requests.get(_address(version, CHECKSUM), timeout=30)
    except requests.RequestException:
        raise NetworkError(UNREACHABLE) from None
    found = re.match(r"[0-9a-f]{64}\b", reply.text) if reply.ok else None
    if not found:
        raise NetworkError(f"发布页上没有这一版的校验值（HTTP {reply.status_code}）")
    return found[0]


def actual_sum(path: Path) -> str:
    found = hashlib.sha256()
    with path.open("rb") as file:
        while piece := file.read(PIECE):
            found.update(piece)
    return found.hexdigest()


def download(
    version: str, expected: str, folder: Path, report: Callable[[float], None] = lambda _: None
) -> Path:
    """下载这一版的安装程序，返回它在哪里。断了的话，下次接着下。

    和发布页上的校验值对不上就不要：可能没有下完整，也可能被改动过。``report`` 随时知道
    下了几成，它抛出的异常会中断下载。
    """
    private_dir(folder)
    done, part = folder / f"RUC-Score-Setup-{version}.exe", folder / f"{version}.part"
    if done.exists() and actual_sum(done) == expected:
        return done
    if shutil.disk_usage(folder).free < ROOM:  # 占光了最后一点空间，成绩和登录也会存不下
        raise Unfit("硬盘快满了，存不下安装程序")
    try:
        _fetch(_address(version, SETUP), part, report)
    except requests.RequestException:
        raise NetworkError("和 GitHub 的连接断了，过一会儿接着下载") from None
    if actual_sum(part) != expected:
        delete(part)
        raise Unfit("下载下来的安装程序和发布页上的对不上，没有用它")
    rename(part, done)
    return done


def _address(version: str, name: str) -> str:
    return f"{PROJECT}/releases/download/v{version}/{name}"


def _fetch(address: str, part: Path, report: Callable[[float], None]) -> None:
    have = part.stat().st_size if part.exists() else 0
    wanted = {"Accept-Encoding": "identity"} | ({"Range": f"bytes={have}-"} if have else {})
    with requests.get(address, headers=wanted, stream=True, timeout=(15, 30)) as reply:
        if reply.status_code == 416:  # 上次已经下完了，只是没来得及核对
            return
        if reply.status_code not in {200, 206}:
            raise NetworkError(f"GitHub 不让下载（HTTP {reply.status_code}），过一会儿再试")
        if reply.status_code == 200:  # 它不肯接着上次的给，就从头来
            have = 0
        total = have + int(reply.headers.get("Content-Length") or 0)
        with part.open("r+b" if have else "wb") as file:
            file.seek(have)
            for piece in reply.iter_content(PIECE):
                have += file.write(piece)
                report(min(have / total, 1) if total else 0)
