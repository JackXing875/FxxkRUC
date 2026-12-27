"""通知渠道的注册表与分发。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from ruc_score.errors import ConfigError, RucScoreError
from ruc_score.notify.base import Channel, Message, Option
from ruc_score.notify.desktop import Desktop
from ruc_score.notify.mail import Email
from ruc_score.notify.push import (
    Bark,
    DingTalk,
    Feishu,
    Ntfy,
    PushPlus,
    ServerChan,
    Telegram,
    Webhook,
    WeCom,
)
from ruc_score.notify.webpush import PhoneChannel

__all__ = ["CHANNELS", "Channel", "Delivery", "Message", "Notifier", "Option", "create_channel"]

log = logging.getLogger(__name__)

CHANNELS: dict[str, type[Channel]] = {
    kind.type: kind
    for kind in (
        Email,
        PushPlus,
        ServerChan,
        WeCom,
        Feishu,
        DingTalk,
        Bark,
        Telegram,
        Ntfy,
        Webhook,
        Desktop,
    )
}


def create_channel(values: dict[str, Any]) -> Channel:
    kind = CHANNELS.get(str(values.get("type")))
    if kind is None:
        raise ConfigError(
            f"没有名为 {values.get('type')!r} 的通知渠道，可用的有：{'、'.join(CHANNELS)}"
        )
    return kind(values)


Compose = Callable[[str], Message]
"""按隐私级别生成通知内容，因为各渠道的级别可以不同。"""


@dataclass(frozen=True)
class Delivery:
    channel: str
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error


class Notifier:
    def __init__(self, channels: Iterable[dict[str, Any]], detail: str = "full") -> None:
        self.channels: dict[str, Channel] = {}
        """键是渠道类型。同一类型有几个时，从第二个起带上序号，如 ``webhook-2``。"""
        self.detail = detail
        for values in channels:
            channel = create_channel(values)
            nth = sum(other.type == channel.type for other in self.channels.values()) + 1
            self.channels[channel.type if nth == 1 else f"{channel.type}-{nth}"] = channel

    @property
    def reaches_phone(self) -> bool:
        """不在电脑旁边也收得到。"""
        return any(channel.type != "desktop" for channel in self.channels.values())

    def __bool__(self) -> bool:
        return bool(self.channels)

    def send(
        self,
        compose: Compose | Mapping[str, Compose],
        *,
        extra: Mapping[str, PhoneChannel] | None = None,
    ) -> dict[str, Delivery]:
        """并行发往所有渠道；传入 ``{渠道: compose}`` 时，只发往提到的那些。"""
        if not isinstance(compose, Mapping):
            compose = dict.fromkeys(self.channels, compose)
        chosen = {key: channel for key, channel in self.channels.items() if key in compose}
        phones = extra or {}
        if not chosen and not phones:
            return {}
        with ThreadPoolExecutor(max_workers=len(chosen) + len(phones)) as pool:
            jobs = {k: pool.submit(self._deliver, c, compose[k]) for k, c in chosen.items()}
            jobs.update({k: pool.submit(self._deliver, phone) for k, phone in phones.items()})
            return {key: job.result() for key, job in jobs.items()}

    def _deliver(self, channel: Channel | PhoneChannel, compose: Compose | None = None) -> Delivery:
        try:
            if isinstance(channel, PhoneChannel):
                channel.send()
            elif compose:
                channel.send(compose(channel.detail or self.detail))
        except RucScoreError as exc:
            log.warning("通知发送失败：%s", exc)
            return Delivery(channel.label, str(exc))
        except Exception as exc:  # 一个渠道出错不能连累其他渠道
            # 异常内容可能带着密钥，只写进调试日志
            log.debug("%s 发送时发生意外错误", channel.label, exc_info=True)
            log.warning("通知发送失败：%s（%s）", channel.label, type(exc).__name__)
            return Delivery(channel.label, f"{channel.label}：{type(exc).__name__}")
        log.info("通知已发送：%s", channel.label)
        return Delivery(channel.label)
