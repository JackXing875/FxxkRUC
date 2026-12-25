"""校园网的自助页面（go.ruc.edu.cn）：还剩多少流量。

在线状态按请求的来源地址判断。只有自助页明确报告离线时才允许本机尝试认证。
回答里还有姓名、学号、电话和余额，这里只取流量的几项。
"""

from __future__ import annotations

import json
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from ipaddress import IPv4Address
from typing import Any

import requests

from ruc_score.client.http import USER_AGENT
from ruc_score.client.srun import login_params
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


class Offline(NetworkError):
    """仅在自助接口明确回答本机未认证时抛出。"""


class Rejected(NetworkError):
    """身份、策略或验证要求需要本人处理，不要反复尝试。"""


class OtherAccount(NetworkError):
    """本机已有别的账号在线，不替它下线。"""


UNRECOGNIZED = "看不懂校园网自助页面的回答，它可能改版了"
UNREACHABLE = "打不开校园网的自助页面，可能没有连校园网"
LOGIN = "srun_portal_pc?ac_id=1&theme=ruc"


def _session() -> requests.Session:
    http = requests.Session()
    http.trust_env = False
    http.headers["User-Agent"] = USER_AGENT
    return http


def _get(http: requests.Session, path: str, params: dict[str, str] | None = None) -> str:
    # 只访问固定 HTTPS 来源，不能把认证参数跟随重定向送走。错误对象也可能含完整地址。
    try:
        reply = http.get(PAGE + path, params=params, timeout=(5, 10), allow_redirects=False)
    except requests.RequestException:
        raise NetworkError(UNREACHABLE) from None
    if path in {"cgi-bin/srun_portal", "cgi-bin/get_challenge"} and reply.status_code in {
        401,
        403,
        429,
    }:
        raise Rejected("校园网拒绝请求或限制了尝试次数")
    if reply.status_code != 200:
        raise NetworkError(UNREACHABLE)
    return reply.content.decode("utf-8", "replace")


def _api(http: requests.Session, endpoint: str, **params: str) -> dict[str, Any]:
    text = _get(http, "cgi-bin/" + endpoint, {"callback": "ruc", **params})
    body = re.fullmatch(r"\s*ruc\((.*)\);?\s*", text, re.DOTALL)
    if body:
        try:
            result = json.loads(body[1])
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(result, dict) and isinstance(result.get("error"), str):
                return result
    raise NetworkError(UNRECOGNIZED)


def traffic(username: str = "") -> Usage:
    """以本机 IP 查在线状态，不传账号或登录 cookie。指定账号时必须核对身份。"""
    with _session() as http:
        found = _api(http, "rad_user_info")
    if found["error"] == "not_online_error":
        raise Offline("这台电脑还没有登录校园网")
    if found["error"] != "ok":
        raise NetworkError(UNRECOGNIZED)
    if username and found.get("user_name") != username:
        raise OtherAccount("本机已有其他账号在线或无法核对账号，不会切换账号")
    try:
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
        raise NetworkError(UNRECOGNIZED) from None


def _on_this_device(ip: str) -> bool:
    """只认本机地址。代理、热点或另一台机器的认证页不能作为自动登录依据。"""
    try:
        address = IPv4Address(ip)
    except ValueError:
        return False
    if (
        address.is_loopback
        or address.is_multicast
        or address.is_unspecified
        or address.is_link_local
    ):
        return False
    # 虚拟网卡可能接管默认路由，先核对本机所有可解析的接口地址。
    try:
        if any(
            ip == addr[4][0]
            for addr in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        ):
            return True
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("go.ruc.edu.cn", 443))  # 只查路由选用的源地址，不发数据包
            return bool(probe.getsockname()[0] == ip)
    except OSError:
        return False


def _address(http: requests.Session) -> str:
    page = _get(http, LOGIN)
    block = re.search(r"\bCONFIG\s*=\s*\{(.*?)\}\s*;\s*</script>", page, re.DOTALL)
    address = block and re.search(r'\bip\s*:\s*"([0-9.]+)"', block[1])
    if not address or not _on_this_device(address[1]):
        raise NetworkError("尚未确认本机直连校园网，未提交登录")
    if not all(f'id="{field}"' in page for field in ("login-account", "password", "remember")):
        raise NetworkError(UNRECOGNIZED)
    if re.search(r'<input\b[^>]*\b(?:name|id)=["\'](?:captcha|otp|verifycode)["\']', page, re.I):
        raise Rejected("校园网需要本人验证")
    return str(address[1])


def reconnect(username: str, password: str, reserve: Callable[[], None]) -> Usage:
    """调用者已发现离线。提交前再确认一次，提交后另开无 cookie 会话核验。"""
    with _session() as http:
        ip = _address(http)
        answer = _api(http, "get_challenge", username=username, ip=ip)
        token = answer.get("challenge")
        if answer["error"] != "ok":
            raise Rejected("校园网拒绝认证请求，请先到官网检查账号")
        if (
            not isinstance(token, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", token)
            or answer.get("client_ip") != ip
        ):
            raise NetworkError("校园网认证信息不匹配，未提交登录")
        params = login_params(username, password, ip, token)
        try:
            return traffic(username)
        except Offline:
            pass
        if not _on_this_device(ip):
            raise NetworkError("本机网络发生变化，未提交登录")
        reserve()
        try:
            result = _api(http, "srun_portal", **params)
        except Rejected:
            raise
        except NetworkError:
            # 请求超时也可能已经成功。只做一次只读核验，绝不在同一轮重发。
            return traffic(username)
    if result["error"] != "ok":
        if (
            result.get("error_msg") == "IpAlreadyOnlineError"
            or result["error"] == "ip_already_online_error"
        ):
            return traffic(username)
        raise Rejected("认证未通过，已暂停自动登录。请到官网检查密码、验证码或账号限制")
    return traffic(username)
