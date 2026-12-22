"""通知渠道的公共部分。

每个渠道声明自己需要哪些选项（:class:`Option`），配置校验、网页设置表单和文档都由此生成。
新增渠道只需要写一个 :class:`Channel` 子类，再加进 ``notify/__init__.py`` 的列表。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, ClassVar

import requests

from ruc_score.config import check_detail
from ruc_score.errors import ConfigError, NotifyError

TIMEOUT = 20


@dataclass(frozen=True)
class Message:
    """同一条通知的几种写法，渠道挑自己支持的用。"""

    title: str
    text: str
    markdown: str
    html: str
    url: str = ""
    """点开通知后跳转的地址。"""
    urgent: bool = False
    image: bytes = b""
    """登录二维码（PNG），只有需要登录时才有。"""


@dataclass(frozen=True)
class Option:
    name: str
    label: str
    help: str = ""
    required: bool = True
    secret: bool = False
    default: str | int = ""
    placeholder: str = ""


class Channel(ABC):
    type: ClassVar[str]
    label: ClassVar[str]
    guide: ClassVar[str]
    """一句话说明去哪里拿到所需的参数。"""
    options: ClassVar[tuple[Option, ...]]

    def __init__(self, values: dict[str, Any]) -> None:
        values = dict(values)
        values.pop("type", None)
        detail = values.pop("detail", None)
        self.detail = check_detail(detail, f"{self.type}.detail") if detail else ""
        """只对本渠道生效的隐私级别，空字符串表示跟随全局。"""
        known = {option.name: option for option in self.options}
        if unknown := [name for name in values if name not in known]:
            raise ConfigError(
                f"{self.label}不认识选项 {unknown[0]}，可用的有：{'、'.join(known)}、detail"
            )
        self.values: dict[str, Any] = {}
        for name, option in known.items():
            value = values.get(name, option.default)
            if isinstance(option.default, int):
                value = _to_int(value, f"{self.type}.{name}")
            elif isinstance(value, str):
                value = value.strip()
            if option.required and value in ("", [], None):
                raise ConfigError(f"{self.label}缺少 {name}（{option.label}）")
            self.values[name] = value

    @abstractmethod
    def send(self, message: Message) -> None:
        """发送一条通知；失败时抛 :class:`NotifyError`。"""

    # ---- 给子类用 ----

    def _post(self, url: str, **kwargs: Any) -> Any:
        """POST 并返回 JSON。错误信息里绝不带 URL，因为多数渠道的密钥就在 URL 里。"""
        try:
            response = requests.post(url, timeout=TIMEOUT, **kwargs)
        except requests.RequestException as exc:
            raise NotifyError(f"{self.label}：网络错误（{type(exc).__name__}）") from None
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code >= 400:
            reason = _reason(payload) or f"HTTP {response.status_code}"
            raise NotifyError(f"{self.label}：{reason}")
        return payload

    def _expect(self, payload: Any, key: str, wanted: int) -> None:
        """国内各家都是 HTTP 200 加业务码，业务码不对就是没发出去。"""
        if not isinstance(payload, dict) or payload.get(key) != wanted:
            raise NotifyError(f"{self.label}：{_reason(payload) or '返回了无法识别的内容'}")


def truncate_utf8(text: str, limit: int) -> str:
    """按字节数截断，不切坏多字节字符。"""
    raw = text.encode()
    if len(raw) <= limit:
        return text
    return raw[: limit - 3].decode(errors="ignore") + "…"


def _reason(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    for key in ("errmsg", "msg", "message", "description", "error"):
        if payload.get(key):
            return str(payload[key])[:200]
    return ""


def _to_int(value: Any, where: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where} 应当是整数，现在是 {value!r}") from None
