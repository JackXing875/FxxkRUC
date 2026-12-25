"""统一身份认证（cas.ruc.edu.cn）登录。

登录页改版后有图形验证码。验证码的用途就是确认对面是人，所以这里不做自动识别，
而是把"人"这一步做得足够轻：

* **微信确认**：和登录页右侧的二维码是同一套流程。二维码里只是一个链接，
  既可以扫，也可以直接在微信里点开。
* **密码**：由本人输入验证码，勾选"7 天内自动登录"。密码可以保存，这样只剩验证码要填。

登录一次之后靠 CAS 的登录态静默换取教务 token。
"""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import requests

from ruc_score.client.crypto import RSA_MODULUS, rsa_encrypt
from ruc_score.client.http import Http
from ruc_score.errors import (
    AccountLimited,
    LinkExpired,
    LoginFailed,
    LoginRequired,
    NetworkError,
)

CAS_URL = "https://cas.ruc.edu.cn/cas"
JW_URL = "https://jw.ruc.edu.cn"

_JWT = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")


@dataclass(frozen=True)
class LoginPage:
    """登录页里后续步骤要用到的东西。"""

    url: str
    execution: str
    login_lt: str
    theme: str
    needs_captcha: bool
    encrypts_password: bool
    error: str


@dataclass
class WeChatLogin:
    """一次等待确认的微信登录。"""

    page_url: str
    login_lt: str
    link: str
    image: bytes
    ttl: float = 180
    confirmed: bool = False
    reloads: int = 0
    refreshed_at: float = field(default_factory=time.monotonic)


class CasClient:
    def __init__(self, http: Http, cas_url: str = CAS_URL, jw_url: str = JW_URL) -> None:
        self.http = http
        self.cas_url = cas_url.rstrip("/")
        self.jw_url = jw_url.rstrip("/")

    # ---- 换取教务 token ----

    def exchange(self) -> str:
        """用现有的 CAS 登录态静默换取教务 token；登录态失效时抛 :class:`LoginRequired`。"""
        token, page = self._enter()
        if page is not None:
            raise LoginRequired("登录已过期，需要重新登录")
        return token

    def open_login_page(self) -> LoginPage:
        """打开登录页。若此时其实还处于登录状态，先丢掉旧的 CAS 会话再打开。"""
        _, page = self._enter()
        if page is None:
            self.forget()
            _, page = self._enter()
        if page is None:
            raise LoginFailed("打不开登录页，学校的登录流程可能又调整了")
        return page

    def forget(self) -> None:
        """丢弃本地的 CAS 会话，不影响本人在浏览器里的登录。"""
        host = urlsplit(self.cas_url).netloc
        for name in {item.name for item in self.http.cookies()}:
            self.http.drop_cookie(name, host)

    def _enter(self) -> tuple[str, LoginPage | None]:
        """从教务系统入口走一遍 OAuth 跳转：要么拿到 token，要么停在登录页。"""
        self.http.drop_cookie("token", urlsplit(self.jw_url).netloc)
        response = self.http.get(f"{self.jw_url}/secService/oauthlogin")
        return self._settle(response)

    def _settle(self, response: requests.Response) -> tuple[str, LoginPage | None]:
        token = self._find_token(response)
        if token:
            return token, None
        if self._is_login_page(response):
            return "", parse_login_page(response.url, response.text)
        if response.status_code >= 500:
            raise NetworkError(f"登录时学校的网站出错了：{_describe(response)}")
        raise LoginFailed(
            f"登录跳转停在了意料之外的页面：{_describe(response)}。"
            "可能是学校要求额外验证，请先在浏览器里登录一次教务系统看看提示"
        )

    def _find_token(self, response: requests.Response) -> str:
        token = self.http.cookie("token", urlsplit(self.jw_url).netloc)
        if token:
            return token
        # 目前 token 走 cookie；顺带兼容放在跳转地址里的情况
        for hop in (*response.history, response):
            found = _JWT.search(hop.headers.get("Location", "") + " " + hop.url)
            if found:
                return found.group()
        return ""

    def _is_login_page(self, response: requests.Response) -> bool:
        return response.url.startswith(f"{self.cas_url}/login") and 'name="execution"' in (
            response.text
        )

    # ---- 微信 ----

    def start_wechat(self) -> WeChatLogin:
        page = self.open_login_page()
        if not page.login_lt:
            raise LoginFailed("登录页上没有找到二维码，可以改用 `ruc-score login --password`")
        confirm = f"{self.cas_url}/_mobile/scanlogin/{page.theme}/confirm.jsp"
        confirm += f"?loginLT={page.login_lt}"
        login = WeChatLogin(
            page_url=page.url,
            login_lt=page.login_lt,
            link=f"{self.cas_url}/weChatServiceCASLogin?service={quote(confirm, safe='')}",
            image=b"",
        )
        self.refresh_wechat(login)
        return login

    def refresh_wechat(self, login: WeChatLogin) -> None:
        """重新请求同一个二维码，让它在服务端再有效几分钟；登录页自己也是这么做的。

        只要一直续着，链接就一直能用。过了期才来续，也能救回来。
        """
        response = self.http.get(
            f"{self.cas_url}/generateQRCode",
            params={"loginLT": login.login_lt},
            headers={"Referer": login.page_url},
        )
        if not response.content.startswith(b"\x89PNG"):
            raise LoginFailed(f"获取登录二维码失败：{_describe(response)}")
        login.image = response.content
        login.refreshed_at = time.monotonic()

    def poll_wechat(self, login: WeChatLogin) -> str:
        """查询一次确认状态。确认后返回教务 token，仍在等待则返回空字符串。

        已经确认、但之后的跳转出错时，再调用一次会接着往下走，不用本人重新确认。
        """
        if not login.confirmed:
            if time.monotonic() - login.refreshed_at > login.ttl * 2 / 3:
                self.refresh_wechat(login)
            status = self._ask_wechat(login)
            if status == "expired":  # 断网或者睡眠过，没来得及续
                self.refresh_wechat(login)
                status = self._ask_wechat(login)
            if status == "userlimit":
                raise AccountLimited(
                    "该微信对应多个账号或账号受限，请改用 `ruc-score login --password`"
                )
            if status in {"expired", "lost"}:
                raise LinkExpired("这个二维码已经失效，请重新获取")
            if status not in {"success", "refresh"}:
                return ""
            login.confirmed = status == "success"
        token, page = self._settle(self.http.get(login.page_url))
        if page is not None:
            login.reloads += 1
            if not login.confirmed and login.reloads < 3:  # 要求刷新页面，但还没有人确认
                return ""
            raise LoginFailed(page.error or "微信已确认，但统一身份认证没有放行，请重试")
        return token

    def _ask_wechat(self, login: WeChatLogin) -> str:
        response = self.http.post(
            f"{self.cas_url}/analogLogin",
            headers={"Referer": login.page_url, "X-Requested-With": "XMLHttpRequest"},
        )
        # 隔得太久，学校已经不记得这个登录页了，续也没有用
        return "lost" if response.status_code == 401 else response.text.strip()

    # ---- 密码 ----

    def fetch_captcha(self) -> bytes:
        response = self.http.get(
            f"{self.cas_url}/captcha.jpg",
            params={"tt": str(time.time())},
            headers={"Referer": f"{self.cas_url}/login"},
        )
        if not response.headers.get("Content-Type", "").startswith("image/"):
            raise LoginFailed(f"获取验证码失败：{_describe(response)}")
        return response.content

    def login_with_password(
        self, page: LoginPage, username: str, password: str, captcha: str
    ) -> str:
        """提交账号、密码和本人填的验证码。绝不自动重试，以免误触账号锁定。"""
        # 线上登录页并没有加载 security.js，浏览器此时提交的是明文（走 HTTPS）。
        # 这里跟随页面的实际行为：页面加密我们才加密。
        secret = rsa_encrypt(password, RSA_MODULUS) if page.encrypts_password else password
        response = self.http.post(
            page.url,
            data={
                "username": username,
                "password": secret,
                "authcode": captcha,
                "rememberMe": "true",
                "execution": page.execution,
                "encrypted": "true",
                "_eventId": "submit",
                "loginType": "1",
                "submit": "登 录",
            },
            headers={"Referer": page.url},
            retry=False,
        )
        token, failed = self._settle(response)
        if failed is not None:
            raise LoginFailed(failed.error or "登录失败：账号、密码或验证码不正确")
        return token


def parse_login_page(url: str, text: str) -> LoginPage:
    def first(pattern: str, default: str = "") -> str:
        match = re.search(pattern, text)
        return html.unescape(match.group(1)) if match else default

    return LoginPage(
        url=url,
        execution=first(r'name="execution"\s+value="([^"]+)"'),
        login_lt=first(r"generateQRCode\?loginLT=([\w-]+)"),
        theme=first(r"/cas/themes/([\w-]+)/", "sudy_renda"),
        needs_captcha='name="authcode"' in text,
        encrypts_password="security.js" in text,
        error=_error_text(text),
    )


def _error_text(text: str) -> str:
    """登录失败时，服务端会把原因渲染进 id 为 msg* 或 class 含 errors 的元素。"""
    text = re.sub(r"<!--.*?-->|<script.*?</script>", "", text, flags=re.S)
    marker = r"""(?:id=["']msg\d*["']|class=["'][^"']*\berrors\b[^"']*["'])"""
    for match in re.finditer(rf"<(\w+)[^>]*{marker}[^>]*>(.*?)</\1>", text, flags=re.S):
        message = html.unescape(re.sub(r"<[^>]+>", " ", match.group(2)))
        if message.strip():
            return " ".join(message.split())
    return ""


def _describe(response: requests.Response) -> str:
    title = re.search(r"<title>([^<]*)</title>", response.text or "")
    where = urlsplit(response.url)
    label = f"「{title.group(1).strip()}」" if title and title.group(1).strip() else ""
    return f"{where.netloc}{where.path}{label}（HTTP {response.status_code}）"
