"""手机设备属于当前入口。仅持久化 Cookie 摘要，配对码和请求凭据不落盘。"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ruc_score.config import Config
from ruc_score.errors import ConfigError, StateError
from ruc_score.mobile import DEVICES, DEVICES_LOCK, Mobile, digest
from ruc_score.notify.webpush import Preferences, PushCheck, Sender, Subscription, topics
from ruc_score.storage import Vault, delete, file_lock, write_private

LIMIT = 16
LIFETIME = 30 * 86400
IDLE = 7 * 86400


def _stamp(value: Any) -> float:
    if type(value) not in (float, int) or not math.isfinite(value):
        raise ValueError
    return float(value)


@dataclass
class Device:
    id: str
    name: str
    start: float
    last: float
    paired: bool
    push: Preferences = field(default_factory=Preferences)
    manual: bool = False

    def live(self, now: float) -> bool:
        return now - self.start < LIFETIME and now - self.last < IDLE

    def dump(self, epoch: float) -> dict[str, Any]:
        pref = self.push
        return {
            "id": self.id,
            "name": self.name,
            "start": self.start + epoch,
            "last": self.last + epoch,
            "paired": self.paired,
            "manual": self.manual,
            "allowed": pref.allowed,
            "wanted": pref.wanted,
            "subscription": pref.subscription.record() if pref.subscription else None,
            "sent": pref.sent,
            "problem": pref.problem,
            "check": asdict(pref.check) if pref.check else None,
            "next_test": epoch + pref.next_test if pref.next_test else 0,
            "retry_at": epoch + pref.retry_at if pref.retry_at else 0,
        }

    @classmethod
    def read(cls, data: dict[str, Any], epoch: float) -> Device:
        start, last = _stamp(data["start"]), _stamp(data["last"])
        name = data["name"]
        manual = data.get("manual", False)
        if (
            not re.fullmatch("[0-9a-f]{24}", data["id"])
            or not isinstance(name, str)
            or not name.isprintable()
            or not 1 <= len(name) <= 32
            or type(data["paired"]) is not bool
            or type(manual) is not bool
            or (manual and not data["paired"])
            or last < start
            or type(data["sent"]) is not int
            or not isinstance(data["problem"], str)
        ):
            raise ValueError
        sub = data["subscription"]
        pref = Preferences(
            subscription=Subscription.read(sub) if sub is not None else None,
            allowed=topics(data["allowed"]),
            wanted=topics(data["wanted"]),
            problem=data["problem"],
            check=PushCheck(**data["check"]) if data.get("check") and sub else None,
            sent=data["sent"],
            next_test=max(0, _stamp(data["next_test"]) - epoch),
            retry_at=max(0, _stamp(data["retry_at"]) - epoch),
        )
        return cls(data["id"], name, start - epoch, last - epoch, data["paired"], pref, manual)


def _scope(settings: Mobile) -> str:
    return digest(json.dumps(asdict(settings), sort_keys=True))


class DeviceStore:
    """运行时使用单调时钟，磁盘上存绝对时间，停机时间计入闲置和总期限。"""

    def __init__(self, config: Config, epoch: float):
        self.path = config.home / DEVICES
        self.lock = config.home / DEVICES_LOCK
        self.epoch = epoch
        self.vault = Vault(config.resolve_key())
        self.previous: bytes | None = None
        self.pruned = False

    def _blob(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def load(self, settings: Mobile, now: float) -> tuple[dict[str, Device], str]:
        try:
            with file_lock(self.lock):
                self.previous = self._blob()
            if self.previous is None:
                return {}, ""
            data = json.loads(self.vault.open(self.previous))
            if data["version"] != 1 or data["scope"] != _scope(settings):
                raise ValueError
            records = data["devices"]
            if not isinstance(records, dict) or len(records) > LIMIT:
                raise ValueError
            devices = {}
            ids, endpoints = set(), set()
            for key, item in records.items():
                if not re.fullmatch("[0-9a-f]{64}", key):
                    raise ValueError
                device = Device.read(item, self.epoch)
                # 时钟倒退或停机期间过期都不能延长授权。
                if device.last > now + 1 or not device.live(now):
                    self.pruned = True
                    continue
                sub = device.push.subscription
                if device.id in ids or (sub and sub.endpoint in endpoints):
                    raise ValueError
                ids.add(device.id)
                if sub:
                    endpoints.add(sub.endpoint)
                devices[key] = device
            if endpoints and not re.fullmatch("[A-Za-z0-9_-]{87}", data["public"]):
                raise ValueError
            return devices, data["public"] if endpoints else ""
        except (ConfigError, StateError, OSError, ValueError, TypeError, KeyError, OverflowError):
            raise ConfigError(
                "无法验证手机设备记录，请检查数据目录和密钥，或重置手机口令后再启动入口"
            ) from None

    def save(self, settings: Mobile, devices: dict[str, Device], sender: Sender | None) -> None:
        data = {
            "version": 1,
            "scope": _scope(settings),
            "public": sender.public if sender else "",
            "devices": {k: d.dump(self.epoch) for k, d in devices.items()},
        }
        try:
            with file_lock(self.lock):
                # 防止旧进程、延迟到达的请求在重置或撤销后重新写回旧设备。
                if Mobile.load(self.path.parent) != settings or self._blob() != self.previous:
                    raise ConfigError("手机设备记录已变更，请重新启动手机入口")
                if devices:
                    blob = self.vault.seal(json.dumps(data, ensure_ascii=False).encode())
                    write_private(self.path, blob)
                    self.previous = blob
                else:
                    delete(self.path)
                    self.previous = None
        except (OSError, StateError):
            raise ConfigError("未能保存手机设备变更，请检查目录权限，重新启动入口后重试") from None
