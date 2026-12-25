"""本机校园网凭据和自动重连。与教务登录、可迁移的设置和查分状态分开。"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any

from ruc_score.client import campus
from ruc_score.config import Config
from ruc_score.errors import ConfigError, NetworkError, StateError
from ruc_score.storage import Credentials, SealedStore, claim

RETRY = (60, 300)
WINDOW = 30 * 60
MAX_SUBMISSIONS = 3
DAMAGED = "校园网凭据无法读取。请检查本机密钥，或删除后重新添加"
BUSY = "正在处理校园网认证，请稍后再试"


@dataclass
class Saved:
    credentials: Credentials | None = field(default=None, repr=False)
    enabled: bool = False
    attempts: list[float] = field(default_factory=list)
    failures: int = 0
    rejected: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Saved:
        fields = dict(data)
        account = fields.pop("credentials")
        return cls(credentials=Credentials(**account) if account else None, **fields)

    @property
    def pause(self) -> str:
        if self.rejected:
            return "认证被拒绝，自动登录已暂停。请在官网检查账号后修改凭据"
        if self.failures >= MAX_SUBMISSIONS:
            return "连续三次未能确认登录，自动登录已暂停。请先到官网手动登录"
        return ""

    @property
    def retry_at(self) -> float:
        if not self.attempts:
            return 0
        # 短时间内反复掉线，即使每次都成功，也要限速。
        wait = RETRY[0] if self.failures < 2 else RETRY[1]
        cap = (
            self.attempts[-MAX_SUBMISSIONS] + WINDOW if len(self.attempts) >= MAX_SUBMISSIONS else 0
        )
        return max(self.attempts[-1] + wait, cap)


class CampusAccess:
    """面板只展示脱敏账号和状态。每次认证从加密文件读取并核对开关和次数。"""

    def __init__(self, config: Config, clock: Callable[[], float] = time.time):
        self._store = SealedStore(config.home / "campus.enc", config.resolve_key(), Saved)
        self._clock = clock
        self._status = "idle"
        self._checked = 0.0
        self._problem = ""

    @contextmanager
    def _claim(self) -> Iterator[None]:
        # 两个程序发现同一条连接掉线时，只允许一个程序处理。改密码和删除也用这把锁。
        with claim(self._store.path.with_suffix(".auth.lock")) as acquired:
            if not acquired:
                raise ConfigError(BUSY)
            yield

    def _read(self) -> Saved | None:
        try:
            return self._store.load()
        except (StateError, OSError):
            return None

    def view(self) -> dict[str, Any]:
        saved = self._read()
        account = saved and saved.credentials
        username = account.username if account else ""
        retry_at = saved.retry_at if saved and saved.enabled and not saved.pause else 0
        return {
            "saved": bool(account),
            "account": ("••••" + username[-3:] if len(username) > 4 else "••••") if account else "",
            "enabled": bool(saved and saved.enabled),
            "damaged": saved is None,
            "pause": saved.pause if saved else DAMAGED,
            "status": self._status,
            "problem": self._problem,
            "checked_at": self._checked,
            "retry_at": retry_at if self._status == "offline" and retry_at > self._clock() else 0,
            "page": campus.PAGE + campus.LOGIN,
        }

    def configure(self, data: dict[str, Any] | None) -> None:
        """None 表示删除。只改开关不会重置失败记录，密码不允许用占位符回填。"""
        try:
            with self._claim():
                if data is None:
                    self._store.clear()
                else:
                    saved = self._read()
                    if saved is None:
                        raise ConfigError(DAMAGED)
                    self._edit(saved, data)
                    self._store.save(saved)
        except (OSError, StateError):
            raise ConfigError("无法修改本机的校园网凭据，请检查文件权限") from None
        self._problem, self._status, self._checked = "", "idle", 0.0

    def _edit(self, saved: Saved, data: dict[str, Any]) -> None:
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            raise ConfigError("请选择是否开启校园网自动登录")
        if "username" in data or "password" in data:
            name = data.get("username")
            password = data.get("password")
            if (
                not isinstance(name, str)
                or not 1 <= len(name.strip()) <= 128
                or any(c.isspace() or not c.isprintable() for c in name.strip())
            ):
                raise ConfigError("请填写校园网账号")
            if not isinstance(password, str) or not password.strip() or len(password) > 256:
                raise ConfigError("请填写校园网密码")
            try:
                password.encode()
            except UnicodeError:
                raise ConfigError("校园网密码包含无效字符") from None
            if data.get("remember") is not True:
                raise ConfigError("请确认将校园网凭据加密保存在这台电脑上")
            credentials = Credentials(name.strip(), password)
            if credentials != saved.credentials:
                saved.failures, saved.rejected = 0, False
                saved.credentials = credentials
        if not saved.credentials:
            raise ConfigError("请先填写校园网账号和密码")
        saved.enabled = enabled

    def check(self, watch: bool, stopped: Callable[[], bool]) -> campus.Usage | None:
        saved = self._read()
        account = saved.credentials if saved and saved.enabled else None
        if not watch and not account:
            self._status, self._problem = "idle", ""
            return None
        try:
            usage = self._check(account, stopped)
        except campus.OtherAccount as exc:
            self._status, self._problem = "other", str(exc)
            raise
        except campus.Offline as exc:
            self._status, self._problem = "offline", str(exc)
            raise
        except (ConfigError, StateError, OSError):
            self._status, self._problem = "unknown", "校园网凭据被占用或无法保存，未继续认证"
            raise NetworkError(self._problem) from None
        except NetworkError as exc:
            self._status, self._problem = "unknown", str(exc)
            raise
        else:
            self._status, self._problem = "online", ""
            return usage
        finally:
            self._checked = self._clock()

    def _check(self, account: Credentials | None, stopped: Callable[[], bool]) -> campus.Usage:
        try:
            usage = campus.traffic(account.username if account else "")
        except campus.Offline:
            if not account or stopped():
                raise
            return self._reconnect(account, stopped)
        # 延迟上线或本人在官网完成认证后，才清除连续失败次数。明确的密码拒绝需要修改凭据。
        if account:
            current = self._read()
            if current and current.failures and not current.rejected:
                with self._claim():
                    current = self._store.load()
                    if current.credentials == account and not current.rejected:
                        current.failures = 0
                        self._store.save(current)
        return usage

    def _reconnect(self, account: Credentials, stopped: Callable[[], bool]) -> campus.Usage:
        with self._claim():
            saved = self._store.load()
            if not saved.enabled or saved.credentials != account or stopped():
                raise campus.Offline("校园网账号或自动登录设置已更改")
            if saved.pause or self._clock() < saved.retry_at:
                raise campus.Offline("这台电脑还没有登录校园网")
            self._status, self._problem = "connecting", ""

            def reserve() -> None:
                if stopped():
                    raise campus.Offline("自动登录已停止")
                # 先记再发。程序退出、超时或系统重启都不能绕过次数限制。
                saved.attempts = [*saved.attempts, self._clock()][-MAX_SUBMISSIONS:]
                saved.failures += 1
                self._store.save(saved)

            try:
                usage = campus.reconnect(account.username, account.password, reserve)
            except campus.Rejected:
                saved.rejected = True
                self._store.save(saved)
                raise campus.Offline(saved.pause) from None
            saved.failures = 0
            self._store.save(saved)
            return usage
