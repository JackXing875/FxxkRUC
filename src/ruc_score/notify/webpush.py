"""Web Push 投递。只发提醒类型和测试用回执码，不传教务数据、口令或登录链接。"""

from __future__ import annotations

import base64
import json
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Any
from urllib.parse import urlsplit

import http_ece
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid02

from ruc_score.config import Config
from ruc_score.errors import ConfigError, NotifyError, StateError
from ruc_score.mobile import digest, site
from ruc_score.storage import Vault, file_lock, write_private

TOPICS = ("grades", "day", "hour", "traffic", "login")
# 订阅由浏览器提供。仅允许已知推送服务的 HTTPS 地址，拒绝任意主机、端口和重定向。
_PROVIDER = re.compile(
    r"https://(?:fcm\.googleapis\.com|updates\.push\.services\.mozilla\.com"
    r"|[a-z0-9-]+\.push\.apple\.com|(?:[a-z0-9-]+\.)+notify\.windows\.com)"
    r"/[a-zA-Z0-9_~.:%?&=+/-]+"
)


def _decode(text: str, length: int) -> bytes:
    if not isinstance(text, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,90}={0,2}", text):
        raise ValueError
    data = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    if len(data) != length:
        raise ValueError
    return data


@dataclass(frozen=True, repr=False)
class Subscription:
    endpoint: str
    dh: bytes
    auth: bytes

    def record(self) -> dict[str, Any]:
        """只用于加密的本机设备文件，恢复时和新订阅走相同的校验。"""
        return {
            "endpoint": self.endpoint,
            "keys": {
                "p256dh": base64.urlsafe_b64encode(self.dh).decode(),
                "auth": base64.urlsafe_b64encode(self.auth).decode(),
            },
        }

    @classmethod
    def read(cls, data: Any) -> Subscription:
        try:
            endpoint, keys = data["endpoint"], data["keys"]
            if (
                not isinstance(endpoint, str)
                or len(endpoint) > 4096
                or not _PROVIDER.fullmatch(endpoint)
            ):
                raise ConfigError(
                    "不支持这个浏览器的推送服务，请使用 Safari、Chrome、Edge 或 Firefox"
                )
            public = _decode(keys["p256dh"], 65)
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
            return cls(endpoint, public, _decode(keys["auth"], 16))
        except (KeyError, TypeError, ValueError):
            raise ConfigError("手机订阅数据无效，请关闭通知后重新开启") from None


class Sender:
    """签名私钥只保存在运行手机入口的这台机器。签发的令牌按推送服务复用。"""

    def __init__(self, config: Config, origin: str, *, create: bool = True):
        path = config.home / "webpush.enc"
        vault = Vault(config.resolve_key())
        try:
            with file_lock(config.home / "webpush.lock"):
                if not create or path.exists():
                    key = serialization.load_der_private_key(vault.open(path.read_bytes()), None)
                    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(
                        key.curve, ec.SECP256R1
                    ):
                        raise ValueError
                else:
                    key = ec.generate_private_key(ec.SECP256R1())
                    data = key.private_bytes(
                        serialization.Encoding.DER,
                        serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption(),
                    )
                    write_private(path, vault.seal(data))
        except (OSError, ValueError, TypeError, StateError):
            raise ConfigError("无法读写手机通知密钥，请在电脑端检查数据目录和密钥") from None
        self.public = (
            base64.urlsafe_b64encode(
                key.public_key().public_bytes(
                    serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
                )
            )
            .decode()
            .rstrip("=")
        )
        # py-vapid 默认的联系人检查不接受带端口的 HTTPS 地址，用面板的站点校验。
        self._origin = site(origin)
        self._signer = Vapid02(key, conf={"no-strict": True})
        self._tokens: dict[str, tuple[int, str]] = {}
        self._lock = Lock()

    def _token(self, provider: str) -> str:
        with self._lock:
            now = int(time.time())
            until, token = self._tokens.get(provider, (0, ""))
            if now >= until or until > now + 6 * 3600:
                headers = self._signer.sign(
                    {"aud": provider, "exp": now + 12 * 3600, "sub": self._origin}
                )
                token = str(headers["Authorization"])
                self._tokens[provider] = now + 6 * 3600, token
            return token

    def deliver(self, sub: Subscription, topic: str, ttl: int, receipt: str = "") -> int:
        try:
            message = {"topic": topic}
            if topic == "test" and receipt:
                message["receipt"] = receipt
            body = http_ece.encrypt(
                json.dumps(message).encode(),
                private_key=ec.generate_private_key(ec.SECP256R1()),
                dh=sub.dh,
                auth_secret=sub.auth,
                version="aes128gcm",
            )
            headers = {
                "Authorization": self._token("https://" + urlsplit(sub.endpoint).netloc),
                "Content-Encoding": "aes128gcm",
                "Content-Type": "application/octet-stream",
                "TTL": str(ttl),
                "Urgency": "high" if topic in {"grades", "hour", "test"} else "normal",
            }
            with requests.Session() as session:
                session.trust_env = False
                with session.post(
                    sub.endpoint,
                    data=body,
                    headers=headers,
                    allow_redirects=False,
                    timeout=(4, 7),
                    stream=True,
                ) as response:
                    return response.status_code
        except requests.RequestException:
            raise NotifyError("手机推送服务暂时无法连接") from None
        except Exception:
            # 不将推送地址、签名或订阅密钥带进通知和日志。
            raise NotifyError("手机推送加密或签名失败，请检查通知密钥") from None


def topics(value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or len(value) > len(TOPICS)
        or any(t not in TOPICS for t in value)
    ):
        raise ConfigError("请选择有效的手机通知类型")
    return tuple(t for t in TOPICS if t in value)


@dataclass
class PushCheck:
    """仅测试推送带一次性回执。浏览器完成通知展示请求后确认，不跟踪点击。"""

    started: int
    verifier: str = field(repr=False)
    confirmed: int = 0

    def __post_init__(self) -> None:
        if (
            type(self.started) is not int
            or type(self.confirmed) is not int
            or not re.fullmatch("[a-f0-9]{64}", self.verifier)
        ):
            raise ValueError

    def waiting(self) -> bool:
        return not self.confirmed and 0 <= time.time() - self.started < 120

    def confirm(self, code: Any) -> bool:
        if (
            not self.waiting()
            or not isinstance(code, str)
            or not re.fullmatch("[a-f0-9]{32}", code)
            or not secrets.compare_digest(self.verifier, digest(code))
        ):
            return False
        self.confirmed = int(time.time())
        return True

    def view(self) -> dict[str, Any]:
        return {"started": self.started, "confirmed": self.confirmed, "waiting": self.waiting()}


@dataclass
class Preferences:
    subscription: Subscription | None = field(default=None, repr=False)
    allowed: tuple[str, ...] = TOPICS
    wanted: tuple[str, ...] = TOPICS
    problem: str = ""
    sent: int = 0
    next_test: float = 0
    retry_at: float = 0
    check: PushCheck | None = None

    def replace(self, subscription: Subscription | None, problem: str = "") -> None:
        self.subscription = subscription
        self.check = None
        self.sent, self.problem = 0, problem

    def accepts(self, topic: str) -> bool:
        return bool(self.subscription and topic in self.allowed and topic in self.wanted)

    def view(self) -> dict[str, Any]:
        return {
            "subscribed": self.subscription is not None,
            "allowed": list(self.allowed),
            "wanted": list(self.wanted),
            "problem": self.problem,
            "sent": self.sent,
            "check": self.check.view() if self.check else None,
        }


class PhoneChannel:
    """跟随设备会话动态加入本次投递，不写入 config.toml。"""

    label = "手机系统通知"

    def __init__(self, send: Callable[[int], None]):
        self._send = send
        self.ttl = 3600

    def send(self) -> None:
        self._send(self.ttl)
