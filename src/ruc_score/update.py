"""看看 GitHub 上有没有新版本。只在本人点「检查更新」时才联网。"""

from __future__ import annotations

import re

import requests

from ruc_score import __version__
from ruc_score.errors import NetworkError

RELEASES = "https://github.com/JackXing875/FxxkRUC/releases/latest"


def newer_version() -> str:
    """比现在新的版本号；已经是最新的就是空字符串。"""
    try:
        # 这个地址会跳转到最新一版的页面。GitHub 的接口按网络出口限次数，校园网里容易用完
        reply = requests.head(RELEASES, allow_redirects=False, timeout=15)
    except requests.RequestException:
        raise NetworkError("连不上 GitHub，过一会儿再试") from None
    found = re.search(r"/tag/v([\d.]+)$", reply.headers.get("Location", ""))
    if not found:
        raise NetworkError(f"GitHub 没有说最新版是哪个（HTTP {reply.status_code}），过一会儿再试")
    return found[1] if _numbers(found[1]) > _numbers(__version__) else ""


def _numbers(version: str) -> list[int]:
    return [int(part) for part in re.findall(r"\d+", version)]
