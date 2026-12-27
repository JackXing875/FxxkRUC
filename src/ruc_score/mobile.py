"""可选的手机入口。配置只属于运行面板的机器，不随成绩和设置搬迁。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import ssl
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import click
import requests

from ruc_score.config import default_home
from ruc_score.errors import ConfigError
from ruc_score.storage import delete, file_lock, private_dir, write_private

FILE = "mobile.json"
DEVICES = "mobile-devices.enc"
DEVICES_LOCK = DEVICES + ".lock"
DEFAULT_PORT = 18765
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_SITE = re.compile(rf"https://({_LABEL}(?:\.{_LABEL})*)(?::([1-9][0-9]{{0,4}}))?/?")


def site(url: str) -> str:
    """只允许单个 HTTPS 站点根地址。这个值会原样写进 Caddyfile。"""
    match = _SITE.fullmatch(url.lower())
    if not match or len(match[1]) > 253:
        raise ConfigError("请填写完整的 HTTPS 地址，例如 https://score.example.com，不带路径或参数")
    port = int(match[2] or 443)
    if port > 65535:
        raise ConfigError("网址中的端口应在 1 到 65535 之间")
    return "https://" + match[1] + (f":{port}" if port != 443 else "")


def digest(code: str) -> str:
    # 口令固定由程序随机生成，不能使用人选的短密码。
    return hashlib.sha256(code.encode()).hexdigest()


@dataclass(frozen=True)
class Mobile:
    origin: str
    port: int
    gateway: str
    verifier: str

    @classmethod
    def load(cls, home: Path) -> Mobile | None:
        try:
            data = json.loads((home / FILE).read_text(encoding="utf-8"))
            item = cls(**data)
            if (
                site(item.origin) != item.origin
                or type(item.port) is not int
                or not 1024 <= item.port <= 65535
                or not re.fullmatch("[0-9a-f]{64}", item.gateway)
                or not re.fullmatch("[0-9a-f]{64}", item.verifier)
            ):
                raise ValueError
            return item
        except FileNotFoundError:
            return None
        except (OSError, TypeError, AttributeError, ValueError, ConfigError):
            raise ConfigError("手机访问配置损坏或无法读取，手机入口已关闭") from None

    @classmethod
    def new(cls, url: str, port: int) -> tuple[Mobile, str]:
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ConfigError("本机端口请填 1024 到 65535 之间的整数")
        code = secrets.token_urlsafe(24)
        return cls(site(url), port, secrets.token_hex(32), digest(code)), code

    def rotate(self) -> tuple[Mobile, str]:
        code = secrets.token_urlsafe(24)
        return replace(self, verifier=digest(code)), code

    def save(self, home: Path) -> None:
        with file_lock(home / DEVICES_LOCK):
            changed = self != Mobile.load(home)
            write_private(home / FILE, json.dumps(asdict(self)).encode())
            if changed:
                delete(home / DEVICES)

    def caddyfile(self) -> str:
        return f"""{self.origin} {{
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy 127.0.0.1:{self.port} {{
        header_up X-RUC-Gateway {self.gateway}
        header_up X-RUC-Scheme {{scheme}}
        header_up X-RUC-Client {{remote_host}}
    }}
}}
"""


def disable(home: Path) -> None:
    with file_lock(home / DEVICES_LOCK):
        delete(home / FILE)
        delete(home / DEVICES)


def forget_devices(home: Path) -> None:
    """搬迁时保留机器的代理配置，收回本机已授权的手机。"""
    with file_lock(home / DEVICES_LOCK):
        delete(home / DEVICES)


def certificate(response: requests.Response) -> dict[str, Any]:
    """只读取本次已由 requests 验证的 TLS 连接，不访问磁盘上的服务器私钥。"""
    connection = getattr(response.raw, "connection", None)
    sock = getattr(connection, "sock", None)
    if not sock or not (cert := sock.getpeercert()):
        return {}
    names = dict(pair for group in cert["issuer"] for pair in group)
    return {
        "issuer": names.get("commonName") or names.get("organizationName", ""),
        "expires": int(ssl.cert_time_to_seconds(cert["notAfter"])),
        "checked": int(time.time()),
    }


def check_site(item: Mobile, entrance: str = "") -> dict[str, Any]:
    # 不发口令，不跟随重定向。匿名请求应当被手机入口明确拒绝。
    try:
        with requests.Session() as http:
            http.trust_env = False
            with http.get(
                item.origin + "/api/state", allow_redirects=False, timeout=8, stream=True
            ) as response:
                if response.status_code == 401:
                    if entrance and response.headers.get("X-RUC-Entrance") != entrance:
                        raise ConfigError("网址没有连到当前面板，请检查 Caddy 转发的端口")
                    info = certificate(response)
                    data = bytearray()
                    for chunk in response.iter_content(4096):
                        data.extend(chunk)
                        if len(data) > 4096:
                            break
                    if len(data) <= 4096 and json.loads(data).get("code") == "mobile_auth":
                        return info
    except requests.exceptions.SSLError:
        raise ConfigError("HTTPS 证书验证失败，请核对域名和证书") from None
    except (requests.RequestException, ValueError, AttributeError):
        raise ConfigError("无法验证手机入口，请检查域名、Caddy 和面板是否已启动") from None
    raise ConfigError(f"没有收到手机入口的认证提示（HTTP {response.status_code}），请检查代理目标")


@click.command("mobile")
@click.argument(
    "action", type=click.Choice(["enable", "status", "caddyfile", "check", "rotate", "disable"])
)
@click.argument("url", required=False)
@click.option("--port", type=click.IntRange(1024, 65535), help="手机入口的本机端口，默认 18765。")
@click.option("--managed", is_flag=True, help="操作桌面版搬到服务器上的那份数据。")
def mobile(action: str, url: str | None, port: int | None, managed: bool) -> None:
    """配置手机访问。用 mobile enable https://你的域名 开启。

    \b
    status     查看地址和本机端口
    caddyfile  生成 HTTPS 站点配置（含代理密钥，请保护好）
    check      验证证书和未登录拦截
    rotate     更换手机口令并让所有设备退出
    disable    立即停用手机访问
    """
    home = default_home(os.environ)
    if managed:
        home = Path.home() / ".local/share/ruc-score/data"
        if not (home / "move-id").is_file() or (home / "taken-by").exists():
            raise ConfigError("请使用实际运行托管服务的用户，在搬到服务器之后执行")
    if action != "enable" and (url or port):
        raise click.UsageError("只有 enable 需要网址或端口")
    if action == "check":
        check_site(_required(home))
        click.echo("HTTPS 证书验证通过，未登录的请求已被手机入口拦截。")
        return
    private_dir(home)
    with file_lock(home / "mobile.lock"):
        if action == "disable":
            disable(home)
            click.echo("手机访问已停用。请移除 Caddy 中的站点，重启面板可释放本机端口。")
            return
        if action == "enable":
            if (home / FILE).exists():
                raise ConfigError("已经配置过手机入口。换口令请用 rotate，换地址请先 disable")
            item, code = Mobile.new(url or "", port or DEFAULT_PORT)
        else:
            item = _required(home)
            if action == "caddyfile":
                click.echo(item.caddyfile(), nl=False)
                return
            if action == "status":
                click.echo(f"已配置 {item.origin}，本机端口 {item.port}。用 check 检查连接。")
                return
            item, code = item.rotate()
        item.save(home)
        click.echo(f"手机地址 {item.origin}")
        click.echo(f"手机访问口令（只显示这一次） {code}")
        if action == "enable":
            click.echo("请保存口令，重启面板，再用 caddyfile 生成 HTTPS 配置。")
        else:
            click.echo("原口令和所有手机会话已失效，代理配置不变。")


def _required(home: Path) -> Mobile:
    item = Mobile.load(home)
    if not item:
        raise ConfigError("尚未开启手机访问，请先用 mobile enable 配置站点")
    return item
