"""带重试的 HTTP 会话，以及 cookie 的序列化。"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterable
from http.cookiejar import Cookie
from typing import Any, cast
from urllib.parse import urlsplit

import requests
from requests.cookies import create_cookie

from ruc_score import __version__
from ruc_score.errors import NetworkError

log = logging.getLogger(__name__)

# 前半段保证学校网关按普通浏览器处理，末尾如实标明自己是谁。
# CAS 可能把登录态绑定到 User-Agent 上，所以这个值在同一次登录期间不能变。
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    f"Chrome/143.0.0.0 Safari/537.36 RUC-Score/{__version__.split('.')[0]}"
)

_TRANSIENT = frozenset({429, 500, 502, 503, 504})


class Http:
    def __init__(
        self,
        *,
        timeout: tuple[float, float] = (10, 25),
        retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9"})
        self._timeout = timeout
        self._retries = retries
        self._sleep = sleep

    def get(self, url: str, **kwargs: Any) -> requests.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> requests.Response:
        return self.request("POST", url, **kwargs)

    def request(
        self, method: str, url: str, *, retry: bool = True, **kwargs: Any
    ) -> requests.Response:
        """发送请求；连接失败和网关错误会退避重试。

        提交密码之类不能重放的请求必须传 ``retry=False``。
        """
        host = urlsplit(url).netloc
        attempts = self._retries + 1 if retry else 1
        error = NetworkError(f"无法访问 {host}")
        for attempt in range(attempts):
            if attempt:
                self._sleep(2 ** (attempt - 1) + random.random())  # noqa: S311
            try:
                response = self.session.request(method, url, timeout=self._timeout, **kwargs)
            except requests.RequestException as exc:
                error = NetworkError(f"无法连接 {host}（{_reason(exc)}）")
            else:
                if response.status_code not in _TRANSIENT or _is_json(response):
                    return response
                error = NetworkError(f"{host} 返回 HTTP {response.status_code}")
            log.debug("%s %s 第 %d 次失败：%s", method, host, attempt + 1, error)
        raise error

    # ---- cookie ----

    def cookies(self) -> list[Cookie]:
        return list(cast("Iterable[Cookie]", self.session.cookies))

    def cookie(self, name: str, host: str) -> str | None:
        """取某个站点的 cookie。不同域可能同名，所以不能直接用 ``cookies[name]``。"""
        for item in self.cookies():
            if item.name == name and item.value and _domain_match(host, item.domain):
                return item.value
        return None

    def drop_cookie(self, name: str, host: str) -> None:
        for item in self.cookies():
            if item.name == name and _domain_match(host, item.domain):
                self.session.cookies.clear(item.domain, item.path, item.name)

    def dump_cookies(self) -> list[dict[str, Any]]:
        return [
            {
                "name": item.name,
                "value": item.value,
                "domain": item.domain,
                "path": item.path,
                "secure": item.secure,
                "expires": item.expires,
            }
            for item in self.cookies()
        ]

    def load_cookies(self, items: list[dict[str, Any]]) -> None:
        for item in items:
            self.session.cookies.set_cookie(create_cookie(**item))  # type: ignore[no-untyped-call]


def _domain_match(host: str, domain: str) -> bool:
    host = host.split(":")[0]
    bare = domain.lstrip(".")
    return host == bare or host.endswith("." + bare) or domain == f"{host}.local"


def _is_json(response: requests.Response) -> bool:
    return "json" in response.headers.get("Content-Type", "")


def _reason(exc: requests.RequestException) -> str:
    if isinstance(exc, requests.exceptions.SSLError):
        return "TLS 握手失败"
    if isinstance(exc, requests.exceptions.ProxyError):
        return "代理不可用"
    if isinstance(exc, requests.Timeout):
        return "超时"
    if isinstance(exc, requests.ConnectionError):
        return "连接失败"
    return type(exc).__name__
