from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from fake_ruc import FakeRuc, Running
from ruc_score.client import campus
from ruc_score.client.http import Http
from ruc_score.config import _ENV_CHANNELS, Config, build_config
from ruc_score.login import LoginService
from ruc_score.monitor import Monitor
from ruc_score.notify import Message
from ruc_score.notify.push import Webhook

KEY = "unit-test-key-0123456789"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """测试不碰真实的用户目录，不受环境变量影响，也不因为重试而真的等待。"""
    for name in [*os.environ]:
        if name in _ENV_CHANNELS or name.startswith(("RUC_SCORE_", "GITHUB_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("RUC_SCORE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(campus, "PAGE", "http://127.0.0.1:9/")  # 没有连校园网
    # 假的学校网站只监听 IPv4。Windows 会先试 localhost 的 IPv6 地址，每次连接都要白等两秒
    monkeypatch.setattr("urllib3.util.connection.HAS_IPV6", False)
    monkeypatch.setattr(
        Http.__init__, "__kwdefaults__", {**Http.__init__.__kwdefaults__, "sleep": lambda _: None}
    )


@pytest.fixture
def ruc() -> Iterator[FakeRuc]:
    fake = FakeRuc()
    with Running(fake):
        yield fake


@pytest.fixture
def config(ruc: FakeRuc, tmp_path: Path) -> Config:
    channel = {"type": "webhook", "url": "http://inbox.test"}
    config = build_config({"notify": [channel]}, tmp_path / "home")
    config.monitor.active_hours = "00:00-24:00"
    config.monitor.__post_init__()
    config.key = KEY
    config.cas_url, config.jw_url = ruc.cas_url, ruc.base
    return config


class Inbox(list[Message]):
    """收到的通知；``broken`` 时发送失败。"""

    broken = False

    @property
    def titles(self) -> list[str]:
        return [message.title for message in self]


@pytest.fixture
def inbox(monkeypatch: pytest.MonkeyPatch) -> Inbox:
    from ruc_score.errors import NotifyError

    received = Inbox()

    def send(_: Webhook, message: Message) -> None:
        if received.broken:
            raise NotifyError("自定义 Webhook：HTTP 500")
        received.append(message)

    monkeypatch.setattr(Webhook, "send", send)
    return received


class Clock:
    def __init__(self) -> None:
        self.now = 1_790_000_000.0

    def __call__(self) -> float:
        return self.now

    def forward(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def monitor(config: Config, inbox: Inbox, clock: Clock) -> Monitor:
    return Monitor(config, clock=clock)


def sign_in(ruc: FakeRuc, service: LoginService) -> None:
    """走一遍微信登录。"""
    pending = service.start_wechat()
    ruc.confirm(pending.link)
    assert pending.poll() is not None
