"""校园网的流量：读自助页面，不多了提醒一次。"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from flask import Flask, Response, request

from conftest import Clock, Inbox
from fake_ruc import Running
from ruc_score import desktop, messages, settings, web
from ruc_score.cli import cli
from ruc_score.client import campus
from ruc_score.client.campus import GB
from ruc_score.config import Config, TrafficConfig, build_config
from ruc_score.errors import ConfigError, NetworkError
from ruc_score.monitor import Monitor
from ruc_score.notify import Compose
from ruc_score.remote.outbox import Outbox
from ruc_score.traffic import EVERY_SECONDS, NEAR_SECONDS, RETRY_SECONDS, Meter
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel
from test_desktop import HEADERS, FakeUi

JANUARY, FEBRUARY = 1_798_732_800, 1_801_411_200
"""2027 年 1 月 1 日和 2 月 1 日的零点。"""


class Portal:
    """假的自助页面。真的会带上姓名、学号这些，这里也带上，看看有没有漏出去。"""

    base = ""

    def __init__(self) -> None:
        self.asked = 0
        self.answer: str | None = None
        """不照平常的样子回答。"""
        self.info: dict[str, Any] = {
            "error": "ok",
            "user_name": "2024200000",
            "real_name": "林知夏",
            "phone": "13800000000",
            "user_balance": 7.5,
            "products_name": "每月免费 100G，超出部分 0.5 元/G",
            "checkout_date": JANUARY,
        }
        self.has(36.2)

    def has(self, left: float, *, bought: float = 0) -> None:
        """还剩多少 GB，其中有多少要花钱。"""
        self.info["remain_bytes"] = int(left * GB)
        self.info["package_remain_bytes"] = int((left - bought) * GB)
        self.info["sum_bytes"] = int((100 + bought - left) * GB)

    def app(self) -> Flask:
        app = Flask("fake-portal")

        @app.get("/cgi-bin/rad_user_info")
        def info() -> Response:
            self.asked += 1
            text = f"{request.args['callback']}({json.dumps(self.info)})"
            return Response(self.answer or text, mimetype="text/plain")

        return app


@pytest.fixture
def portal(monkeypatch: pytest.MonkeyPatch) -> Iterator[Portal]:
    fake = Portal()
    with Running(fake):
        monkeypatch.setattr(campus, "PAGE", f"{fake.base}/")
        yield fake


# ---- 读 ----


def test_reads_only_the_traffic(portal: Portal, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")  # 从代理绕过去，就认不出是谁了
    monkeypatch.delenv("NO_PROXY")
    usage = campus.traffic()
    assert (campus.size(usage.left), usage.paid) == ("36.2 GB", "")
    assert usage.spent == "这个月用了 63.8 GB，1月1日重新计算"
    for private in ("林知夏", "2024200000", "13800000000", "7.5"):
        assert private not in repr(usage)


def test_part_of_it_costs_money(portal: Portal) -> None:
    portal.has(20, bought=15)
    assert campus.traffic().paid == "其中 15.0 GB 要花余额里的钱"
    portal.has(0.45, bought=0.45)
    usage = campus.traffic()
    assert (campus.size(usage.left), usage.paid) == ("450 MB", "都要花余额里的钱")


def test_unusual_answers(portal: Portal) -> None:
    portal.info |= {"remain_bytes": -999999, "checkout_date": JANUARY * 1000}
    usage = campus.traffic()
    assert (usage.left, usage.paid, usage.renews_at) == (float("inf"), "", JANUARY)
    portal.info |= {"checkout_date": 0, "products_name": None}
    assert "重新计算" not in campus.traffic().spent


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ('ruc({"error": "not_online_error"})', "还没有登录校园网"),
        ("<html>系统维护</html>", "可能改版了"),
        ('ruc({"error": "ok"})', "可能改版了"),
        ("ruc([])", "可能改版了"),
    ],
)
def test_no_figures(portal: Portal, answer: str, reason: str) -> None:
    portal.answer = answer
    with pytest.raises(NetworkError, match=reason):
        campus.traffic()


def test_outside_the_campus() -> None:
    with pytest.raises(NetworkError, match="可能没有连校园网"):
        campus.traffic()


# ---- 提醒 ----


class Reminders(list[str]):
    """收到的提醒，只留标题。``broken`` 时发不出去。"""

    broken = False

    def tell(self, compose: Compose) -> bool:
        if not self.broken:
            self.append(compose("full").title)
        return not self.broken


@pytest.fixture
def told() -> Reminders:
    return Reminders()


@pytest.fixture
def limit() -> dict[str, float]:
    return {"at": 5}


@pytest.fixture
def start(
    tmp_path: Path, told: Reminders, limit: dict[str, float], clock: Clock
) -> Callable[[], Meter]:
    return lambda: Meter(tmp_path / "reminded", lambda: limit["at"], told.tell, clock=clock)


def test_reminds_once(portal: Portal, start: Callable[[], Meter], told: Reminders) -> None:
    meter = start()
    assert meter.look() == EVERY_SECONDS
    assert meter.left == "36.2 GB"
    portal.has(8)
    assert meter.look() == NEAR_SECONDS, "快到了就看得勤一点"
    assert told == []
    portal.has(4.9)
    assert meter.look() == NEAR_SECONDS
    portal.has(2)
    meter.look()
    start().look()
    assert told == ["校园网流量还剩 4.9 GB"], "重新启动以后也不再说"


def test_reminds_again_after_a_refill(
    portal: Portal, start: Callable[[], Meter], told: Reminders
) -> None:
    portal.has(3)
    start().look()
    portal.has(13, bought=10)
    start().look()
    portal.has(4, bought=4)
    start().look()
    portal.info["checkout_date"] = FEBRUARY  # 上个月也是用到剩这么多，程序一直没有开着
    start().look()
    portal.has(0)
    portal.info["checkout_date"] = JANUARY
    start().look()
    assert told == [
        "校园网流量还剩 3.0 GB",
        "校园网流量还剩 4.0 GB",
        "校园网流量还剩 4.0 GB",
        "校园网流量用完了",
    ]


def test_tries_again_when_it_could_not_be_sent(
    portal: Portal, start: Callable[[], Meter], told: Reminders
) -> None:
    portal.has(3)
    told.broken = True
    meter = start()
    assert meter.look() == RETRY_SECONDS[-1], "发不出去，就别一直发"
    told.broken = False
    meter.look()
    meter.look()
    assert len(told) == 1


def test_reminds_once_even_if_it_cannot_be_written_down(
    portal: Portal, start: Callable[[], Meter], told: Reminders, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_: object) -> None:
        raise OSError(28, "磁盘空间不足")

    monkeypatch.setattr("ruc_score.traffic.write_private", full)
    portal.has(3)
    meter = start()
    with pytest.raises(OSError, match="磁盘空间不足"):
        meter.look()
    portal.has(2)
    meter.look()
    assert (meter.left, len(told)) == ("2.0 GB", 1)


def test_limit_can_be_changed(
    portal: Portal, start: Callable[[], Meter], told: Reminders, limit: dict[str, float]
) -> None:
    portal.has(4)
    meter = start()
    meter.look()
    limit["at"] = 3
    meter.look()
    assert len(told) == 1
    portal.has(2.5)
    meter.look()
    assert len(told) == 2
    asked, limit["at"] = portal.asked, 0
    meter.look()
    assert (portal.asked, meter.view(), meter.left) == (asked, None, "")


def test_unlimited_is_never_low(
    portal: Portal, start: Callable[[], Meter], told: Reminders
) -> None:
    portal.info["remain_bytes"] = -999999
    meter = start()
    assert meter.look() == EVERY_SECONDS
    view = meter.view()
    assert view
    assert (view["left"], view["low"], told) == ("", False, [])


def test_leaves_and_comes_back(
    portal: Portal, start: Callable[[], Meter], monkeypatch: pytest.MonkeyPatch
) -> None:
    meter = start()
    meter.look()
    home, page = "http://127.0.0.1:9/", campus.PAGE
    monkeypatch.setattr(campus, "PAGE", home)
    assert [meter.look() for _ in range(5)] == [*RETRY_SECONDS, RETRY_SECONDS[-1]]
    assert meter.left == ""
    assert "没有连校园网" in meter.problem
    monkeypatch.setattr(campus, "PAGE", page)
    meter.look()
    assert (meter.left, meter.problem) == ("36.2 GB", "")


def test_message() -> None:
    usage = campus.Usage(4.8 * GB, 1.2 * GB, 96.4 * GB, JANUARY, "每月免费 100G")
    message = messages.traffic_low(usage, 5)("minimal")
    assert message.text.splitlines() == [
        "可用流量少于你设的 5 GB 了，其中 1.2 GB 要花余额里的钱。",
        "这个月用了 96.4 GB，1月1日重新计算。",
        "套餐是「每月免费 100G」。",
    ]
    assert "打开校园网的自助页面" in message.html


# ---- 面板、图标和命令行 ----


def until(ready: Callable[[], Any]) -> None:
    deadline = time.monotonic() + 8
    while not ready():
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_watches_while_the_panel_runs(portal: Portal, config: Config, inbox: Inbox) -> None:
    portal.has(8)
    config.web.port = 0
    with web.hosting(config) as (_, panel):
        client = create_app(panel).test_client()
        client.post("/api/auth", headers=HEADERS, json={"token": panel.token})
        until(lambda: panel.meter.usage)
        assert client.get("/api/state").json["traffic"] == {
            "left": "8.0 GB",
            "low": False,
            "paid": "",
            "spent": "这个月用了 92.0 GB，1月1日重新计算",
            "plan": "每月免费 100G，超出部分 0.5 元/G",
            "problem": "",
            "page": campus.PAGE,
        }
        draft = client.get("/api/settings").json
        assert draft["traffic"] == {"remind_below": 5}
        draft["traffic"]["remind_below"] = 10
        draft["channels"] = [{"type": "webhook", "values": {"url": "http://inbox.test"}}]
        assert client.put("/api/settings", headers=HEADERS, json=draft).status_code == 200
        until(lambda: "校园网流量还剩 8.0 GB" in inbox.titles)
        assert client.get("/api/state").json["traffic"]["low"]


def test_not_on_a_server(portal: Portal, monitor: Monitor) -> None:
    panel = Panel(monitor, outbox=Outbox("move"))
    assert panel.meter is None
    assert panel.view()["traffic"] is None


def test_demo(portal: Portal, config: Config) -> None:
    config.web.port = 0
    with web.hosting(config, demo=True) as (_, panel):
        assert panel.view()["traffic"]["left"] == "36.2 GB"
    assert portal.asked == 0


def test_settings_from_an_older_server(config: Config) -> None:
    """那边的程序还没有这一项，不能把这边设好的弄没了。"""
    config = settings.unpack(config, settings.pack(config) | {"traffic": {"remind_below": 3}})
    carried = settings.pack(config)
    del carried["traffic"]
    assert settings.unpack(config, carried).traffic == TrafficConfig(3)


def test_negative_limit(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="不需要提醒就写 0"):
        build_config({"traffic": {"remind_below": -1}}, tmp_path)


def test_shown_on_the_icon(portal: Portal, config: Config, monitor: Monitor) -> None:
    app = desktop.App(config, FakeUi)
    app._panel = Panel(monitor, shell=app)
    app.refresh()
    assert app._ui.tip == "RUC-Score：还没有登录"
    app._panel.meter.look()
    assert app._ui.tip == "RUC-Score：还没有登录\n校园网可用流量 36.2 GB"


def test_on_the_command_line(portal: Portal) -> None:
    portal.has(20, bought=15)
    found = CliRunner().invoke(cli, ["traffic"])
    assert found.output.splitlines() == [
        "可用流量还剩 20.0 GB，其中 15.0 GB 要花余额里的钱",
        "这个月用了 95.0 GB，1月1日重新计算",
        "每月免费 100G，超出部分 0.5 元/G",
    ]
