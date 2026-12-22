from __future__ import annotations

from pathlib import Path

import pytest

from ruc_score.config import build_config, load_config
from ruc_score.errors import ConfigError

HOME = Path("home")
MIDNIGHT = 1_790_006_400  # 北京时间 2026-09-22 00:00


def test_defaults(tmp_path: Path) -> None:
    config = load_config({"RUC_SCORE_HOME": str(tmp_path)})
    assert (config.monitor.interval_minutes, config.privacy.detail) == (10, "full")
    assert config.notify == []
    assert config.web.host == "127.0.0.1"


def test_file_and_whole_config_in_a_variable(tmp_path: Path) -> None:
    text = '[monitor]\ninterval_minutes = 20\n\n[[notify]]\ntype = "bark"\nkey = "k"\n'
    (tmp_path / "config.toml").write_text("\ufeff" + text, encoding="utf-8")  # 记事本会加 BOM
    env = {"RUC_SCORE_HOME": str(tmp_path)}
    assert load_config(env).monitor.interval_minutes == 20
    env["RUC_SCORE_CONFIG"] = "[monitor]\ninterval_minutes = 30\n"
    config = load_config(env)
    assert (config.monitor.interval_minutes, config.notify) == (30, [])


def test_secrets_of_the_old_version_still_work(tmp_path: Path) -> None:
    env = {"RUC_SCORE_HOME": str(tmp_path), "MAIL_USER": "a@qq.com", "MAIL_PASS": "x"}
    env |= {"RECEIVER": "b@qq.com", "PUSHPLUS_TOKEN": "t", "MAIL_HOST": ""}
    assert load_config(env).notify == [
        {"type": "email", "user": "a@qq.com", "password": "x", "to": "b@qq.com"},
        {"type": "pushplus", "token": "t"},
    ]
    env["RUC_SCORE_CONFIG"] = '[[notify]]\ntype = "email"\nuser = "c@qq.com"\npassword = "y"\n'
    assert [c.get("user") for c in load_config(env).notify] == ["c@qq.com", None]


@pytest.mark.parametrize(
    ("raw", "hint"),
    [
        ({"monitor": {"interval": 5}}, "interval_minutes"),
        ({"moniter": {}}, "monitor"),
        ({"monitor": {"interval_minutes": 1}}, "不能小于"),
        ({"monitor": {"interval_minutes": "10"}}, "类型"),
        ({"monitor": {"interval_minutes": True}}, "类型"),
        ({"monitor": {"ranking": 1}}, "类型"),
        ({"monitor": {"active_hours": "7-24"}}, "07:00-24:00"),
        ({"monitor": {"active_hours": "07:00-25:00"}}, "07:00-24:00"),
        ({"monitor": 3}, "配置段"),
        ({"privacy": {"detail": "all"}}, "full / course / minimal"),
        ({"notify": {"type": "email"}}, "两层方括号"),
        ({"notify": [{"key": "x"}]}, "缺少 type"),
    ],
)
def test_mistakes_are_explained(raw: dict[str, object], hint: str) -> None:
    with pytest.raises(ConfigError, match=hint):
        build_config(raw, HOME)


def test_broken_toml_is_reported(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text("[monitor\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"config\.toml"):
        load_config({"RUC_SCORE_HOME": str(tmp_path)})


@pytest.mark.parametrize(
    ("hours", "at", "wait"),
    [
        ("07:00-24:00", 6.5, 0.5),
        ("07:00-24:00", 7, 0),
        ("07:00-24:00", 23.9, 0),
        ("00:00-24:00", 3, 0),
        ("20:00-02:00", 1, 0),
        ("20:00-02:00", 2, 18),
    ],
)
def test_active_hours(hours: str, at: float, wait: float) -> None:
    monitor = build_config({"monitor": {"active_hours": hours}}, HOME).monitor
    now = MIDNIGHT + at * 3600
    assert monitor.seconds_until_active(now) == pytest.approx(wait * 3600)
    assert monitor.is_active(now) == (wait == 0)


def test_key_is_created_once_and_never_silently_replaced(tmp_path: Path) -> None:
    config = load_config({"RUC_SCORE_HOME": str(tmp_path)})
    key = config.resolve_key()
    assert config.resolve_key() == key
    config.key_path.unlink()
    config.state_path.write_bytes(b"x")
    with pytest.raises(ConfigError, match="缺少密钥"):
        config.resolve_key()
