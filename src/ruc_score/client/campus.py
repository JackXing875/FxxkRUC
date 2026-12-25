"""校园网的自助页面（go.ruc.edu.cn）：还剩多少流量。

它不用登录，看请求从哪里来，就知道是哪个账号在上网。所以只有连着校园网的电脑才查得到。
回答里还有姓名、学号、电话和余额，这里只取流量的几项。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests

from ruc_score.client.http import USER_AGENT
from ruc_score.errors import NetworkError
from ruc_score.models import CHINA

PAGE = "https://go.ruc.edu.cn/"
GB = 1000**3
"""和自助页面一样，按 1000 进位。"""
UNLIMITED = -999999


@dataclass(frozen=True)
class Usage:
    left: float
    """可用流量，单位是字节。余额里的钱还能买的也算在里面，不限量的是无穷大。"""
    bought: float
    """其中有多少要花余额里的钱。"""
    used: float
    renews_at: float
    """什么时候重新计算，0 是不知道。"""
    plan: str
    """套餐的说明，例如每月免费多少。"""

    @property
    def paid(self) -> str:
        """有多少要花钱，一点都不用就是空的。"""
        if not self.bought or self.left == float("inf"):
            return ""
        whole = self.bought >= self.left
        return "都要花余额里的钱" if whole else f"其中 {size(self.bought)} 要花余额里的钱"

    @property
    def spent(self) -> str:
        words = f"这个月用了 {size(self.used)}"
        if not self.renews_at:
            return words
        at = datetime.fromtimestamp(self.renews_at, CHINA)
        return f"{words}，{at.month}月{at.day}日重新计算"


def size(count: float) -> str:
    return f"{count / GB:.1f} GB" if count >= GB else f"{count / 1000**2:.0f} MB"


def traffic() -> Usage:
    """现在的用量。没有连校园网的话，会抛出 :class:`NetworkError`。"""
    with requests.Session() as http:
        http.trust_env = False  # 系统代理多半在校外，从那里绕过来就认不出是谁了
        http.headers["User-Agent"] = USER_AGENT
        try:
            address, asked = f"{PAGE}cgi-bin/rad_user_info", {"callback": "ruc"}
            reply = http.get(address, params=asked, timeout=(5, 10))
            reply.raise_for_status()
        except requests.RequestException:
            raise NetworkError("打不开校园网的自助页面，可能没有连校园网") from None
        return _parse(reply.content.decode("utf-8", "replace"))


def _parse(text: str) -> Usage:
    try:
        found: dict[str, Any] = json.loads(text.partition("(")[2].rpartition(")")[0])
        if found["error"] != "ok":
            raise NetworkError("这台电脑还没有登录校园网")
        left, renews_at = float(found["remain_bytes"]), float(found["checkout_date"])
        if renews_at > 1e11:  # 官网的页面说，有时候是毫秒
            renews_at /= 1000
        return Usage(
            left=float("inf") if left == UNLIMITED else max(left, 0),
            bought=max(left - float(found["package_remain_bytes"]), 0),
            used=float(found["sum_bytes"]),
            renews_at=renews_at if 1e9 < renews_at < 1e10 else 0,
            plan=str(found.get("products_name") or ""),
        )
    except (KeyError, TypeError, ValueError):
        raise NetworkError("看不懂校园网自助页面的回答，它可能改版了") from None
