"""加密的状态文件。

登录态和成绩都是敏感数据，而 GitHub Actions 模式要把它们存进仓库分支，
所以状态只有加密这一种落盘形式。
"""

from __future__ import annotations

import base64
import contextlib
import errno
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
import zlib
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any, Generic, Protocol, TypeVar

from cryptography.fernet import Fernet, InvalidToken

from ruc_score.client import Session
from ruc_score.diff import Change
from ruc_score.errors import ConfigError, StateError
from ruc_score.models import Snapshot

MAGIC = b"RUCSCORE1"
MIN_KEY_LENGTH = 16
HISTORY_LIMIT = 200
LOCK_SECONDS = 10


def generate_key() -> str:
    return secrets.token_urlsafe(32)


class Vault:
    """用口令加解密字节串：scrypt 派生密钥，Fernet（AES-128-CBC + HMAC）加密。"""

    def __init__(self, key: str) -> None:
        if len(key) < MIN_KEY_LENGTH:
            raise ConfigError(
                f"RUC_SCORE_KEY 至少要 {MIN_KEY_LENGTH} 个字符，可以用 `ruc-score keygen` 生成"
            )
        self._key = key.encode()
        self._salt = secrets.token_bytes(16)
        self._cache: dict[bytes, Fernet] = {}

    def _fernet(self, salt: bytes) -> Fernet:
        if salt not in self._cache:
            if len(self._cache) >= 8:  # 别的进程每写一次文件都会换盐，别无限攒下去
                self._cache.clear()
            derived = hashlib.scrypt(self._key, salt=salt, n=2**14, r=8, p=1, dklen=32)
            self._cache[salt] = Fernet(base64.urlsafe_b64encode(derived))
        return self._cache[salt]

    def seal(self, data: bytes) -> bytes:
        return MAGIC + self._salt + self._fernet(self._salt).encrypt(zlib.compress(data))

    def open(self, blob: bytes) -> bytes:
        if not blob.startswith(MAGIC):
            raise StateError("状态文件格式不对，可能不是本程序生成的")
        salt, token = blob[len(MAGIC) : len(MAGIC) + 16], blob[len(MAGIC) + 16 :]
        try:
            return zlib.decompress(self._fernet(salt).decrypt(token))
        except (InvalidToken, zlib.error):
            raise StateError(
                "状态文件解密失败：RUC_SCORE_KEY 与加密时用的不一致，或文件已损坏"
            ) from None


@dataclass
class HistoryEntry:
    """一次成绩变动。"""

    at: float
    changes: list[Change]
    gpa_before: float | None = None
    gpa_after: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "changes": [c.to_dict() for c in self.changes],
            "gpa_before": self.gpa_before,
            "gpa_after": self.gpa_after,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HistoryEntry:
        changes = [Change.from_dict(c) for c in data["changes"]]
        return cls(data["at"], changes, data["gpa_before"], data["gpa_after"])


@dataclass(frozen=True)
class Credentials:
    """本人同意保存的学工号和密码。只存在状态文件里，不写日志，也不随会话导出。"""

    username: str
    password: str = field(repr=False)


@dataclass
class State:
    session: Session | None = None
    owner: str = ""
    """绑定的学号。登录链接会推送到手机上，绑定后别人点了链接也登录不进来。"""
    credentials: Credentials | None = None
    snapshot: Snapshot | None = None
    history: list[HistoryEntry] = field(default_factory=list)
    seen_at: float = 0.0
    """在面板里点"已阅"的时间，之后的变动显示为新消息。"""
    items: dict[str, str] = field(default_factory=dict)
    """分项成绩的名称表缓存。"""
    paths: dict[str, str] = field(default_factory=dict)
    """与内置值不同的接口地址。"""
    missing: dict[str, int] = field(default_factory=dict)
    """课程连续多少次没有出现在成绩列表里。"""
    last_check_at: float | None = None
    last_success_at: float | None = None
    last_error: str = ""
    failures: int = 0
    outage_notified: bool = False
    login_prompted_at: float | None = None
    renewal_notified: bool = False
    """这次登录快到期时，已经提醒过续期。"""
    evaluation_notified: bool = False
    busy_until: float = 0.0
    """本人正在使用教务系统，在此之前不要抢登录。"""
    unsent: dict[str, list[Change]] = field(default_factory=dict)
    """各渠道没能送达的变动，下次检查时补发。键和 :attr:`Notifier.channels` 的一致。"""

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data["history"] = [h.to_dict() for h in self.history[-HISTORY_LIMIT:]]
        data["unsent"] = {k: [c.to_dict() for c in v] for k, v in self.unsent.items()}
        data["session"] = self.session.to_dict() if self.session else None
        data["credentials"] = asdict(self.credentials) if self.credentials else None
        data["snapshot"] = self.snapshot.to_dict() if self.snapshot else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> State:
        data = dict(data)
        session, snapshot = data.pop("session"), data.pop("snapshot")
        credentials = data.pop("credentials", None)
        history = [HistoryEntry.from_dict(h) for h in data.pop("history")]
        unsent = {k: [Change.from_dict(c) for c in v] for k, v in data.pop("unsent").items()}
        return cls(
            session=Session.from_dict(session) if session else None,
            credentials=Credentials(**credentials) if credentials else None,
            snapshot=Snapshot.from_dict(snapshot) if snapshot else None,
            history=history,
            unsent=unsent,
            **data,
        )


class Storable(Protocol):
    def to_dict(self) -> dict[str, Any]: ...

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Any: ...


T = TypeVar("T", bound=Storable)


class SealedStore(Generic[T]):
    """一个加密的文件。还没有这个文件时，读出来的是空的。"""

    def __init__(self, path: Path, key: str, kind: type[T]) -> None:
        self.path = path
        self.vault = Vault(key)
        self._kind = kind
        self._threads = RLock()
        self._locked = False

    def load(self) -> T:
        with self._exclusive():
            try:
                blob = self.path.read_bytes()
            except FileNotFoundError:
                return self._kind()
            try:
                loaded: T = self._kind.from_dict(json.loads(self.vault.open(blob)))
                return loaded
            except (KeyError, TypeError, ValueError) as exc:
                raise StateError(f"{self.path.name} 的内容无法识别：{exc!r}") from exc

    def clear(self) -> None:
        with self._exclusive():
            delete(self.path)

    def save(self, content: T) -> None:
        data = json.dumps(content.to_dict(), ensure_ascii=False, separators=(",", ":"))
        with self._exclusive():
            write_private(self.path, self.vault.seal(data.encode()))

    @contextlib.contextmanager
    def update(self) -> Iterator[T]:
        """在锁内完成"读-改-写"。后台监控和网页操作会并发修改状态。"""
        with self._exclusive():
            state = self.load()
            yield state
            self.save(state)

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        """同一时刻只有一个线程、一个进程能碰这个文件。

        面板在后台运行时，本人还可能在终端里登录或查分，两边改的是同一个文件。
        """
        with self._threads:
            if self._locked:
                yield
                return
            with file_lock(self.path.with_name(f"{self.path.name}.lock")):
                self._locked = True
                try:
                    yield
                finally:
                    self._locked = False


class StateStore(SealedStore[State]):
    def __init__(self, path: Path, key: str) -> None:
        super().__init__(path, key, State)


@contextlib.contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """进程之间的锁。锁跟着打开的文件走，进程意外退出时系统会自动放开。"""
    try:
        handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:  # 目录还没建，或者是只读的：不会有人同时在写
        yield
        return
    try:
        deadline = time.monotonic() + LOCK_SECONDS
        while not _try_lock(handle):
            if time.monotonic() > deadline:
                raise StateError("状态文件一直被另一个 RUC-Score 占用，请稍后再试")
            time.sleep(0.02)
        yield
    finally:
        os.close(handle)


@contextlib.contextmanager
def claim(path: Path) -> Iterator[bool]:
    """占住一个文件，直到离开。已经被别的进程占着就给出 ``False``，不等。"""
    private_dir(path.parent)
    handle = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        yield _try_lock(handle)
    finally:
        os.close(handle)


def _try_lock(handle: int) -> bool:
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        # 有的网络硬盘不支持加锁，那就不加
        return exc.errno not in {errno.EACCES, errno.EAGAIN}
    return True


def write_private(path: Path, data: bytes) -> None:
    """先写临时文件再替换，避免中途断电留下半个文件；权限仅限本人。"""
    private_dir(path.parent)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())  # 不等它真的写进硬盘就替换，断电后留下的可能是空文件
        rename(Path(temp), path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temp).unlink()
        raise


def private_dir(path: Path) -> None:
    """数据目录。里面有日志和通知渠道的密钥，不让同一台机器上的其他人进来。"""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def rename(path: Path, target: Path) -> None:
    """改名，``target`` 原来的内容就没有了。"""
    _patiently(lambda: path.replace(target))


def delete(path: Path) -> None:
    """删掉文件，本来就没有也不要紧。"""
    _patiently(lambda: path.unlink(missing_ok=True))


def _patiently(action: Callable[[], object]) -> None:
    """Windows 上，正被杀毒或同步软件读取的文件不能替换，也不能删，通常等一下就好。"""
    for wait in (0.05, 0.1, 0.2, 0.4, 0.8):
        with contextlib.suppress(PermissionError):
            action()
            return
        time.sleep(wait)
    action()


# ---- 会话的导出与导入：本地登录，云端使用 ----


def export_session(vault: Vault, session: Session, owner: str) -> str:
    carried = session.to_dict()
    del carried["silent_at"]  # 只和这台电脑有关，云端的程序版本旧一些的话还不认识它
    data = json.dumps({"session": carried, "owner": owner}).encode()
    return base64.urlsafe_b64encode(vault.seal(data)).decode()


def import_session(vault: Vault, text: str) -> tuple[Session, str]:
    try:
        blob = base64.urlsafe_b64decode("".join(text.split()))
    except ValueError:
        raise StateError("会话内容不完整，请重新导出并完整复制") from None
    data = json.loads(vault.open(blob))
    return Session.from_dict(data["session"]), data["owner"]
