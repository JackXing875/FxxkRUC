"""配置：``config.toml``、一个装着整份 TOML 的环境变量，或者零散的环境变量。

GitHub Actions 里推荐把整份 TOML 放进名为 ``RUC_SCORE_CONFIG`` 的 Secret；
只用一两个通知渠道时，单独设置 ``PUSHPLUS_TOKEN`` 这类变量更省事。
"""

from __future__ import annotations

import difflib
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError

from ruc_score.client.cas import CAS_URL, JW_URL
from ruc_score.errors import ConfigError
from ruc_score.models import CHINA
from ruc_score.storage import StateStore, file_lock, generate_key, private_dir, write_private

MIN_INTERVAL = 3
DETAILS = ("full", "course", "minimal")

# 旧版和常见的环境变量写法 → (渠道, 选项名)
_ENV_CHANNELS: dict[str, tuple[str, str]] = {
    "MAIL_USER": ("email", "user"),
    "MAIL_PASS": ("email", "password"),
    "MAIL_HOST": ("email", "host"),
    "RECEIVER": ("email", "to"),
    "SERVERCHAN_KEY": ("serverchan", "key"),
    "PUSHPLUS_TOKEN": ("pushplus", "token"),
    "WECOM_WEBHOOK": ("wecom", "webhook"),
    "DINGTALK_WEBHOOK": ("dingtalk", "webhook"),
    "DINGTALK_SECRET": ("dingtalk", "secret"),
    "FEISHU_WEBHOOK": ("feishu", "webhook"),
    "FEISHU_SECRET": ("feishu", "secret"),
    "BARK_KEY": ("bark", "key"),
    "TELEGRAM_BOT_TOKEN": ("telegram", "token"),
    "TELEGRAM_CHAT_ID": ("telegram", "chat_id"),
    "NTFY_TOPIC": ("ntfy", "topic"),
    "WEBHOOK_URL": ("webhook", "url"),
}


@dataclass
class MonitorConfig:
    interval_minutes: float = 10.0
    active_hours: str = "07:00-24:00"
    """只在这个时段（北京时间）查分，其余时间仅维持登录。"""
    ranking: bool = True
    include_minor: bool = False
    include_graduate: bool = False

    def __post_init__(self) -> None:
        if self.interval_minutes < MIN_INTERVAL:
            raise ConfigError(
                f"monitor.interval_minutes 不能小于 {MIN_INTERVAL}，请对学校的服务器友善一点"
            )
        self.window = parse_window(self.active_hours)

    def is_active(self, at: float) -> bool:
        return self.seconds_until_active(at) == 0

    def seconds_until_active(self, at: float) -> float:
        return seconds_until(self.window, at)


@dataclass
class LoginConfig:
    wait_minutes: float = 10.0
    """推送登录链接后等多久。只用于查一次就结束的，例如 GitHub Actions。"""
    cooldown_hours: float = 6.0
    """登录链接过多久还没点，就再发一次。"""


@dataclass
class PrivacyConfig:
    detail: str = "full"
    """通知里写多少内容：full 含分数；course 只写课程名；minimal 只说有更新。"""

    def __post_init__(self) -> None:
        check_detail(self.detail, "privacy.detail")


@dataclass
class TrafficConfig:
    remind_below: float = 5.0
    """校园网的可用流量少于几 GB 时提醒，0 是不查也不提醒。"""

    def __post_init__(self) -> None:
        if self.remind_below < 0:
            raise ConfigError("traffic.remind_below 不能小于 0，不需要提醒就写 0")


@dataclass
class WebConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    token: str = ""
    """访问口令。设置了就一定要输；没设置时，在 Linux 上或开放给其他设备时会自动生成。"""


@dataclass
class Config:
    home: Path
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    login: LoginConfig = field(default_factory=LoginConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    traffic: TrafficConfig = field(default_factory=TrafficConfig)
    web: WebConfig = field(default_factory=WebConfig)
    notify: list[dict[str, Any]] = field(default_factory=list)
    env_notify: list[dict[str, Any]] = field(default_factory=list)
    """来自环境变量的渠道，已经并入 ``notify``。"""
    read_only: bool = False
    """整份配置来自环境变量 RUC_SCORE_CONFIG，不能在面板里修改。"""
    key: str = ""
    session: str = ""
    """本地导出、供云端使用的会话（环境变量 RUC_SCORE_SESSION）。"""
    cas_url: str = CAS_URL
    jw_url: str = JW_URL

    @property
    def path(self) -> Path:
        return self.home / "config.toml"

    @property
    def state_path(self) -> Path:
        return self.home / "state.enc"

    @property
    def key_path(self) -> Path:
        return self.home / "key"

    def store(self) -> StateStore:
        return StateStore(self.state_path, self.resolve_key())

    def resolve_key(self) -> str:
        """环境变量里的密钥优先；本地使用时自动生成并保存在用户目录。"""
        if self.key:
            return self.key
        private_dir(self.home)
        with file_lock(self.home / "key.lock"):  # 两个进程同时首次启动，也只能生成一个
            return self._stored_key()

    def _stored_key(self) -> str:
        if self.key_path.exists():
            return self.key_path.read_text(encoding="utf-8").strip()
        if self.state_path.exists():
            raise ConfigError(
                f"找到了状态文件，但缺少密钥：请设置 RUC_SCORE_KEY 或恢复 {self.key_path}"
            )
        key = generate_key()
        write_private(self.key_path, key.encode())
        return key


def default_home(env: Mapping[str, str]) -> Path:
    custom = env.get("RUC_SCORE_HOME")
    return Path(custom).expanduser() if custom else Path.home() / ".ruc-score"


def load_config(env: Mapping[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    home = default_home(env)
    path = home / "config.toml"
    text = env.get("RUC_SCORE_CONFIG", "").strip()
    if text:
        raw = parse_toml(text, "环境变量 RUC_SCORE_CONFIG").unwrap()
    elif path.exists():
        raw = parse_toml(path.read_text(encoding="utf-8-sig"), str(path)).unwrap()
    else:
        raw = {}
    config = build_config(raw, home)
    config.read_only = bool(text)
    config.env_notify = _channels_from_env(env)
    config.notify = merge_channels(config.notify, config.env_notify)
    config.key = env.get("RUC_SCORE_KEY", "").strip()
    config.session = env.get("RUC_SCORE_SESSION", "").strip()
    config.web.token = env.get("RUC_SCORE_WEB_TOKEN", "").strip() or config.web.token
    config.cas_url = env.get("RUC_SCORE_CAS_URL") or CAS_URL
    config.jw_url = env.get("RUC_SCORE_JW_URL") or JW_URL
    return config


def build_config(raw: dict[str, Any], home: Path) -> Config:
    sections = {
        "monitor": MonitorConfig,
        "login": LoginConfig,
        "privacy": PrivacyConfig,
        "traffic": TrafficConfig,
        "web": WebConfig,
    }
    _reject_unknown(raw, [*sections, "notify"], "")
    built = {name: _section(kind, raw.get(name, {}), name) for name, kind in sections.items()}
    channels = raw.get("notify", [])
    if not isinstance(channels, list) or not all(isinstance(c, dict) for c in channels):
        raise ConfigError("通知渠道要写成 [[notify]]，注意是两层方括号")
    for index, channel in enumerate(channels, 1):
        if "type" not in channel:
            raise ConfigError(f'第 {index} 个 [[notify]] 缺少 type，例如 type = "email"')
    return Config(home=home, notify=[dict(c) for c in channels], **built)


def check_detail(value: object, where: str) -> str:
    if value not in DETAILS:
        raise ConfigError(f"{where} 只能是 {' / '.join(DETAILS)}，现在是 {value!r}")
    return str(value)


def merge_channels(
    configured: list[dict[str, Any]], from_env: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """同一种渠道以配置文件里的为准。"""
    kinds = {channel["type"] for channel in configured}
    return configured + [channel for channel in from_env if channel["type"] not in kinds]


def parse_toml(text: str, source: str) -> tomlkit.TOMLDocument:
    try:
        return tomlkit.parse(text)
    except TOMLKitError as exc:
        raise ConfigError(f"{source} 不是合法的 TOML：{exc}") from exc


def _section(kind: type[Any], raw: Any, name: str) -> Any:
    if not isinstance(raw, dict):
        raise ConfigError(f"[{name}] 应当是一个配置段")
    known = {f.name: f for f in fields(kind)}
    _reject_unknown(raw, list(known), f"{name}.")
    for key, value in raw.items():
        default = known[key].default
        expected = (int, float) if isinstance(default, float) else type(default)
        wrong_bool = isinstance(value, bool) and expected is not bool
        if not isinstance(value, expected) or wrong_bool:
            raise ConfigError(f"{name}.{key} 的类型不对：{value!r}，默认值是 {default!r}")
    return kind(**raw)


def _reject_unknown(raw: Mapping[str, Any], known: list[str], prefix: str) -> None:
    for key in raw:
        if key not in known:
            close = difflib.get_close_matches(key, known, n=1)
            hint = f"是不是想写 {prefix}{close[0]}？" if close else f"可用的有：{'、'.join(known)}"
            raise ConfigError(f"不认识的配置项 {prefix}{key}，{hint}")


def _channels_from_env(env: Mapping[str, str]) -> list[dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for name, (kind, option) in _ENV_CHANNELS.items():
        value = env.get(name, "").strip()
        if value:
            found.setdefault(kind, {"type": kind})[option] = value
    return list(found.values())


def seconds_until(window: tuple[int, int], at: float) -> float:
    """离每天的这个时段还有多少秒，已经在里面就是 0。时段的写法是从零点起的分钟数。"""
    start, end = window
    now = datetime.fromtimestamp(at, CHINA)
    minute = now.hour * 60 + now.minute + now.second / 60
    inside = start <= minute < end if start < end else minute >= start or minute < end
    return 0 if inside else ((start - minute) % 1440) * 60


def parse_window(text: str) -> tuple[int, int]:
    try:
        start, end = (_minutes(part) for part in text.split("-"))
    except ValueError:
        raise ConfigError(
            f"monitor.active_hours 要写成 07:00-24:00 这样，现在是 {text!r}"
        ) from None
    return start, end


def _minutes(text: str) -> int:
    hour, minute = (int(part) for part in text.strip().split(":"))
    if not (0 <= hour <= 24 and 0 <= minute < 60 and hour * 60 + minute <= 1440):
        raise ValueError(text)
    return hour * 60 + minute
