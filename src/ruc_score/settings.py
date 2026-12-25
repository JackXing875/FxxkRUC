"""在面板里修改设置：读写 config.toml，保留其中的注释；密钥不给页面看。"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any

import tomlkit

from ruc_score.config import (
    Config,
    LoginConfig,
    MonitorConfig,
    PrivacyConfig,
    TrafficConfig,
    build_config,
    merge_channels,
    parse_toml,
)
from ruc_score.errors import ConfigError
from ruc_score.notify import CHANNELS, Notifier
from ruc_score.storage import write_private

HIDDEN = "••••••••"
"""密钥在页面上的样子。原样交回来就表示不修改。"""

STALE = "设置已经在别处改过，请刷新页面后再试"

_SECTIONS = {
    "monitor": MonitorConfig,
    "login": LoginConfig,
    "privacy": PrivacyConfig,
    "traffic": TrafficConfig,
}


def describe(config: Config) -> dict[str, Any]:
    """页面需要的全部设置，不含任何密钥。"""
    stored = config.notify if config.read_only else _read(config).unwrap().get("notify", [])
    own = {channel["type"] for channel in stored}
    return {
        "path": str(config.path),
        "read_only": config.read_only,
        **{name: asdict(getattr(config, name)) for name in _SECTIONS},
        "channels": [_hide(index, channel) for index, channel in enumerate(stored)],
        "env_channels": [
            CHANNELS[channel["type"]].label
            for channel in config.env_notify
            if channel["type"] not in own
        ],
        "catalog": [
            {
                "type": kind.type,
                "label": kind.label,
                "guide": kind.guide,
                "options": [asdict(option) for option in kind.options],
            }
            for kind in CHANNELS.values()
        ],
    }


def save(config: Config, data: dict[str, Any]) -> Config:
    """校验后写入文件，返回新的配置。校验不通过时文件保持原样。"""
    if config.read_only:
        raise ConfigError("配置来自环境变量 RUC_SCORE_CONFIG，请到那里修改")
    submitted = data.get("channels")
    sections = {name: data[name] for name in _SECTIONS if isinstance(data.get(name), dict)}
    if not isinstance(submitted, list) or len(sections) < len(_SECTIONS):
        raise ConfigError(STALE)
    stored = stored_channels(config)
    return _write(config, sections, [restore(channel, stored) for channel in submitted])


def pack(config: Config) -> dict[str, Any]:
    """正在用的全部设置，搬到另一台机器上用。面板的地址和口令各是各的，不搬。"""
    return {
        **{name: asdict(getattr(config, name)) for name in _SECTIONS},
        "notify": config.notify,
    }


def unpack(config: Config, data: dict[str, Any]) -> Config:
    """换成从另一台机器搬来的设置。配置来自环境变量的话，还是以那里的为准。"""
    if config.read_only:
        return config
    own = pack(config)
    channels = [channel for channel in data["notify"] if channel not in config.env_notify]
    # 那边的程序旧一些的话，会少几段，还用这边的
    return _write(config, {name: data.get(name) or own[name] for name in _SECTIONS}, channels)


def _write(config: Config, sections: dict[str, Any], channels: list[dict[str, Any]]) -> Config:
    doc = _read(config)
    for name, kind in _SECTIONS.items():
        _merge_section(doc, name, sections[name], asdict(kind()))
    _replace_channels(doc, channels)

    fresh = build_config(doc.unwrap(), config.home)
    Notifier(fresh.notify)
    text = tomlkit.dumps(doc).encode()
    if not config.path.exists() or config.path.read_bytes() != text:
        write_private(config.path, text)
    return replace(
        config,
        monitor=fresh.monitor,
        login=fresh.login,
        privacy=fresh.privacy,
        traffic=fresh.traffic,
        notify=merge_channels(fresh.notify, config.env_notify),
    )


def stored_channels(config: Config) -> list[dict[str, Any]]:
    return list(_read(config).unwrap().get("notify", []))


def restore(channel: Any, stored: list[dict[str, Any]]) -> dict[str, Any]:
    """页面交回来的渠道 → 可以写进文件的样子，没动过的密钥换回原值。"""
    if not isinstance(channel, dict) or not isinstance(channel.get("values"), dict):
        raise ConfigError(STALE)
    kind = CHANNELS.get(str(channel.get("type")))
    if kind is None:
        raise ConfigError(f"没有名为 {channel.get('type')!r} 的通知渠道")
    values = {k: v for k, v in channel["values"].items() if v not in ("", None)}
    for option in kind.options:
        value = values.get(option.name)
        if value == HIDDEN:
            index = channel.get("id")
            original = stored[index] if isinstance(index, int) and index < len(stored) else {}
            if original.get("type") != kind.type or option.name not in original:
                raise ConfigError(STALE)
            values[option.name] = original[option.name]
        elif isinstance(option.default, int) and str(value or "").isdigit():
            values[option.name] = int(str(value))
    detail = {"detail": channel["detail"]} if channel.get("detail") else {}
    return {"type": kind.type, **values, **detail}


def _read(config: Config) -> tomlkit.TOMLDocument:
    if not config.path.exists():
        return tomlkit.document()
    return parse_toml(config.path.read_text(encoding="utf-8-sig"), str(config.path))


def _hide(index: int, channel: dict[str, Any]) -> dict[str, Any]:
    values = {}
    for option in CHANNELS[channel["type"]].options:
        value = channel.get(option.name, "")
        if isinstance(value, list):
            value = ", ".join(value)
        values[option.name] = HIDDEN if option.secret and value else str(value)
    return {
        "id": index,
        "type": channel["type"],
        "detail": channel.get("detail", ""),
        "values": values,
    }


def _merge_section(
    doc: tomlkit.TOMLDocument, name: str, values: dict[str, Any], defaults: dict[str, Any]
) -> None:
    """只写入与现状不同的值，没提到的选项和注释都不动。"""
    current = {**defaults, **doc.unwrap().get(name, {})}
    changed = {k: v for k, v in values.items() if k not in current or current[k] != v}
    if changed:
        doc.setdefault(name, tomlkit.table()).update(changed)


def _replace_channels(doc: tomlkit.TOMLDocument, channels: list[dict[str, Any]]) -> None:
    before = list(doc.get("notify", []))
    if [table.unwrap() for table in before] == channels:
        return
    tables = tomlkit.aot()
    for channel in channels:
        same = next((table for table in before if table.unwrap() == channel), None)
        if same is None:
            same = tomlkit.table()
            same.update(channel)
        tables.append(same)
    doc.pop("notify", None)
    if channels:
        doc["notify"] = tables
