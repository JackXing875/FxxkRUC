from __future__ import annotations

import contextlib
import json
import mimetypes
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urljoin

import pytest
import requests
from flask.testing import FlaskClient

import ruc_score.web as web
from conftest import Clock, Inbox, sign_in
from fake_center import section
from fake_ruc import FakeRuc, course, summary
from ruc_score import settings
from ruc_score.client import Session
from ruc_score.config import Config, load_config
from ruc_score.errors import ConfigError
from ruc_score.models import Course, Semester, Snapshot, Student
from ruc_score.monitor import Monitor, Status
from ruc_score.storage import write_private
from ruc_score.web import app as web_app
from ruc_score.web import view
from ruc_score.web.app import create_app
from ruc_score.web.demo import DemoClient, demo_monitor
from ruc_score.web.panel import Panel

STATIC = Path(web.__file__).parent / "static"
HEADERS = {"X-RUC-Score": "1"}


@pytest.fixture
def panel(ruc: FakeRuc, monitor: Monitor) -> Panel:
    monitor.attended = True
    ruc.rows = [course("逻辑学导论", "92", jd=4.0, cjxm1="95"), course("微观经济学"), summary()]
    return Panel(monitor)


@pytest.fixture
def client(panel: Panel) -> FlaskClient:
    return create_app(panel).test_client()


def scan(client: FlaskClient, ruc: FakeRuc, *, switch: bool = False, user: str = "") -> Any:
    started = client.post("/api/login/wechat", headers=HEADERS, json={"switch": switch})
    assert started.status_code == 200, started.json
    assert client.get("/api/login/wechat").json == {"done": False}
    ruc.confirm(started.json["link"], user or None)
    return client.get("/api/login/wechat")


# ---- 页面文件 ----


def test_page_only_refers_to_files_that_exist(client: FlaskClient) -> None:
    with client.get("/") as page:
        urls = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
    with client.get("/static/style.css") as styles:
        fonts = re.findall(r"url\('(fonts/[^']+)'\)", styles.text)
    assert len(urls) >= 3
    assert fonts
    for url in [*urls, *(f"/static/{font}" for font in fonts)]:
        with client.get(url) as file:
            assert file.status_code == 200, url


def test_home_screen_assets_before_authentication(panel: Panel) -> None:
    """安装入口公开且固定，主屏幕图标不随成绩变化，数据仍然要先验证口令。"""
    panel.token = "test-panel-password"
    mimetypes.add_type("text/plain", ".webmanifest")
    client = create_app(panel).test_client()
    with client.get("/") as page:
        assert 'rel="manifest" href="/static/manifest.webmanifest"' in page.text
        assert 'rel="apple-touch-icon"' in page.text
        assert 'href="/static/apple-touch-icon.png"' in page.text
    url = "/static/manifest.webmanifest"
    with client.get(url) as response:
        assert response.mimetype == "application/manifest+json"
        manifest = response.json
    assert manifest["id"] == manifest["start_url"] == manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    icons = {(i.get("purpose", "any"), i["sizes"]): i["src"] for i in manifest["icons"]}
    for purpose, size in [("any", 192), ("any", 512), ("maskable", 512), ("apple", 180)]:
        src = "apple-touch-icon.png" if purpose == "apple" else icons[purpose, f"{size}x{size}"]
        with client.get(urljoin(url, src)) as png:
            assert png.mimetype == "image/png"
            assert png.data.startswith(b"\x89PNG\r\n\x1a\n")
            assert struct.unpack(">II", png.data[16:24]) == (size, size)
            if purpose in {"apple", "maskable"}:
                assert png.data[25] == 2  # RGB，系统会裁掉圆角
    assert client.get("/api/state").status_code == 401


def test_scripts_only_import_names_that_exist() -> None:
    """没有打包工具，拼错的导入要到浏览器里才会报错，所以在这里先查一遍。"""
    for script in STATIC.rglob("*.js"):
        source = script.read_text(encoding="utf-8")
        for names, target in re.findall(r"import (.+?) from '(\..+?)'", source, re.S):
            module = (script.parent / target).resolve().read_text(encoding="utf-8")
            braces = re.search(r"\{(.+)\}", names, re.S)
            for name in braces[1].split(",") if braces else ():
                if name := name.split(" as ")[0].strip():
                    exported = rf"export (?:async )?(?:function|const|class) {name}\b"
                    assert re.search(exported, module), f"{script.name} → {target}: {name}"
            if not braces:
                assert "export default" in module, f"{script.name} → {target}"


def test_scripts_load_even_if_another_program_broke_the_file_types(panel: Panel) -> None:
    """Windows 从注册表读文件类型，有的软件会把 .js 登记成纯文本，浏览器就拒绝执行了。"""
    mimetypes.add_type("text/plain", ".js")
    with create_app(panel).test_client().get("/static/app.js") as script:
        assert script.mimetype == "text/javascript"


def test_responses_forbid_embedding_and_foreign_code(client: FlaskClient) -> None:
    headers = client.get("/api/state").headers
    assert "default-src 'self'" in headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"


# ---- 谁能访问 ----


def test_other_host_names_are_refused(client: FlaskClient) -> None:
    """DNS 重绑定：恶意网页让自己的域名指向 127.0.0.1。"""
    assert client.get("/api/state", headers={"Host": "evil.test"}).status_code == 403
    assert client.get("/api/state", headers={"Host": "127.0.0.1:8765"}).status_code == 200


@pytest.mark.parametrize(
    "path",
    ["check", "seen", "logout", "login/wechat", "login/saved", "notify/test", "picks", "picks/now"],
)
def test_changes_need_the_panel_header(client: FlaskClient, path: str) -> None:
    assert client.post(f"/api/{path}", json={}).status_code == 403
    assert client.delete(f"/api/{path}").status_code == 403


def test_exposed_panel_asks_for_a_token(monitor: Monitor, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web_app, "wait_a_moment", lambda: None)
    client = create_app(Panel(monitor, token="open-sesame")).test_client()
    host = {"Host": "192.168.1.9:8765"}
    with client.get("/", headers=host) as page:
        assert page.status_code == 200
    assert client.get("/api/state", headers=host).status_code == 401
    wrong = client.post("/api/auth", headers=HEADERS, json={"token": "guess"})
    assert (wrong.status_code, wrong.json["error"]) == (401, "口令不对")
    assert client.get("/api/state").status_code == 401
    right = client.post("/api/auth", headers=HEADERS, json={"token": "open-sesame"})
    cookie = right.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    assert client.get("/api/state").status_code == 200


@pytest.mark.parametrize(
    ("platform", "host", "needed"),
    [
        ("win32", "127.0.0.1", False),
        ("darwin", "localhost", False),
        ("linux", "127.0.0.1", True),  # 服务器常常多人共用
        ("win32", "0.0.0.0", True),
    ],
)
def test_when_a_token_is_needed(
    config: Config, monkeypatch: pytest.MonkeyPatch, platform: str, host: str, needed: bool
) -> None:
    monkeypatch.setattr(web, "sys", SimpleNamespace(platform=platform))
    config.web.host = host
    token = web.token_for(config)
    assert (len(token) >= 20) == needed
    assert web.token_for(config) == token, "生成之后要记住"
    config.web.token = "mine"
    assert web.token_for(config) == "mine", "自己设置的口令总是生效"


# ---- 登录 ----


def test_wechat_login_then_grades_appear(client: FlaskClient, ruc: FakeRuc, panel: Panel) -> None:
    before = client.get("/api/state").json
    assert (before["account"], before["grades"]) == (None, None)
    assert scan(client, ruc).json == {"done": True, "name": "测试同学"}
    assert panel.monitor.check().status is Status.STARTED

    state = client.get("/api/state").json
    assert state["account"]["major"] == "哲学"
    assert state["monitor"]["status"] == "started"
    assert [c["name"] for c in state["grades"]["courses"]] == ["逻辑学导论", "微观经济学"]
    assert state["grades"]["courses"][0]["letter"] == "A"
    assert state["grades"]["rank"]["major"] == "12"
    assert (state["grades"]["gpa_credits"], state["grades"]["points"]) == (6, 22.2)


def test_password_login(client: FlaskClient, ruc: FakeRuc, panel: Panel) -> None:
    def submit(password: str, captcha: str) -> Any:
        body = {"username": ruc.username, "password": password, "captcha": captcha}
        return client.post("/api/login/password", headers=HEADERS, json=body)

    assert submit("x", "x").json["error"] == "登录页已经失效，请重新打开登录窗口"
    started = client.post("/api/login/password/start", headers=HEADERS, json={})
    assert started.json["captcha"].startswith("data:image/jpeg;base64,")
    assert submit(ruc.password, "0000").json["error"] == "验证码错误"
    assert client.post("/api/login/captcha", headers=HEADERS).json["captcha"]
    assert submit("wrong", "8333").json["error"] == "用户名或密码错误"
    assert client.post("/api/login/captcha", headers=HEADERS).json["captcha"]
    assert submit(ruc.password, "8333").json == {"done": True, "name": "测试同学"}

    state = panel.monitor.store.load()
    assert state.session and state.session.method == "password"
    assert ruc.password not in json.dumps(state.to_dict())


def test_saved_password_leaves_only_the_captcha(
    client: FlaskClient, ruc: FakeRuc, panel: Panel
) -> None:
    replies: list[Any] = []

    def call(path: str, body: dict[str, Any] | None = None, method: str = "POST") -> Any:
        reply = client.open(f"/api/{path}", method=method, headers=HEADERS, json=body or {})
        replies.append(reply.text)
        return reply.json

    def account() -> Any:
        return call("state", method="GET")["account"]

    assert call("login/password/start")["saved"] == ""
    typed = {"username": ruc.username, "password": ruc.password, "captcha": "8333"}
    assert call("login/password", {**typed, "remember": "on"})["done"]
    assert (account()["password_saved"], account()["expiring"]) == (True, False)

    assert call("login/password/start")["saved"] == ruc.username
    assert call("login/saved", {"captcha": "0000"})["error"] == "验证码错误"
    call("login/captcha")
    assert call("login/saved", {"captcha": "8333"}) == {"done": True, "name": "测试同学"}
    assert len(ruc.logins) == 3
    assert not any(ruc.password in text for text in replies), "密码只进不出"

    assert call("login/saved", method="DELETE") == {"ok": True}
    assert (account()["password_saved"], account()["method"]) == (False, "password")
    call("login/password/start")
    assert "没有保存过密码" in call("login/saved", {"captcha": "8333"})["error"]


def test_panel_offers_to_renew_a_login_that_is_running_out(
    client: FlaskClient, panel: Panel, clock: Clock
) -> None:
    cookie = {"name": "TGC", "expires": clock.now + 25 * 3600}
    with panel.monitor.store.update() as state:
        state.session = Session(cookies=[cookie], method="password", silent_at=clock.now)
    offers = []
    for _ in range(3):  # 还有 25 小时、还有 5 小时、过了 15 小时
        offers.append(client.get("/api/state").json["account"]["expiring"])
        clock.forward(20 * 3600)
    assert offers == [False, True, True]


def test_another_account_needs_confirmation(
    client: FlaskClient, ruc: FakeRuc, panel: Panel
) -> None:
    scan(client, ruc)
    panel.monitor.check()
    refused = scan(client, ruc, user="2023200002")
    assert (refused.status_code, refused.json["code"]) == (400, "account_mismatch")
    assert panel.monitor.store.load().owner == ruc.username

    assert scan(client, ruc, switch=True, user="2023200002").json["done"]
    state = panel.monitor.store.load()
    assert (state.owner, state.snapshot) == ("2023200002", None)


def test_logout_keeps_the_grades(client: FlaskClient, ruc: FakeRuc, panel: Panel) -> None:
    scan(client, ruc)
    panel.monitor.check()
    panel.monitor.invitation = panel.monitor.login.start_wechat()
    assert client.post("/api/logout", headers=HEADERS).status_code == 200
    assert panel.monitor.invitation is None  # 推送出去的登录链接也不用等了
    state = client.get("/api/state").json
    assert state["account"] is None
    assert len(state["grades"]["courses"]) == 2


# ---- 新成绩 ----


def test_new_grade_stays_unseen_until_acknowledged(
    client: FlaskClient, ruc: FakeRuc, panel: Panel, clock: Clock, inbox: Inbox
) -> None:
    scan(client, ruc)
    panel.monitor.check()
    ruc.rows[1] = course("微观经济学", "87", jd=3.7, cjxm3="85")
    clock.forward(600)
    panel.monitor.check()

    (entry,) = client.get("/api/state").json["history"]
    assert entry["unseen"]
    assert (entry["changes"][0]["kind"], entry["changes"][0]["course"]["score"]) == ("new", "87")
    assert inbox.titles[-1] == "出分了：微观经济学 87"

    def seen(**until: float) -> bool:
        client.post("/api/seen", headers=HEADERS, json=until)
        return not client.get("/api/state").json["history"][0]["unseen"]

    clock.forward(5)
    assert not seen(until=entry["at"] - 1)  # 页面上还没有这一条，不能算看过
    assert seen(until=entry["at"])
    assert seen(until=entry["at"] + 9000)  # 钟快的时候记下的，会比现在还晚
    assert seen(until=entry["at"] - 1)  # 另一个窗口还没刷新，也不会退回去

    ruc.rows[1] = course("微观经济学", "89", jd=3.7, cjxm3="85")
    clock.forward(600)
    panel.monitor.check()
    assert not seen(until=entry["at"])
    assert seen()  # 没写到哪一条，就是全都看过了


def test_history_follows_a_course_whose_record_was_reentered(
    client: FlaskClient, ruc: FakeRuc, panel: Panel, clock: Clock
) -> None:
    """页面靠编号认课。重新录入换了编号以后，动态里的旧编号也要跟着换。"""
    scan(client, ruc)
    panel.monitor.check()
    for number, score in (("91", "87"), ("92", "89")):
        ruc.rows[1] = {**course("微观经济学", score, jd=3.7), "cjgl016id": number}
        clock.forward(600)
        panel.monitor.check()
    state = client.get("/api/state").json
    ids = [change["course"]["id"] for entry in state["history"] for change in entry["changes"]]
    assert ids == ["92", "92"]
    assert "92" in [one["id"] for one in state["grades"]["courses"]]


def test_two_records_of_one_course_are_kept_apart(
    client: FlaskClient, ruc: FakeRuc, panel: Panel
) -> None:
    """同一门课先多录了一条，再删掉原来那条。两条各是各的，编号不能混。"""
    scan(client, ruc)
    panel.monitor.check()
    ruc.rows[1] = course("微观经济学", "87", jd=3.7)
    panel.monitor.check()
    ruc.rows.append({**course("微观经济学", "91", jd=4.0), "cjgl016id": "91"})
    panel.monitor.check()
    del ruc.rows[1]
    for _ in range(3):
        panel.monitor.check()
    history = client.get("/api/state").json["history"]
    changes = [(one["kind"], one["course"]["id"]) for entry in history for one in entry["changes"]]
    assert changes == [("removed", "id-微观经济学"), ("new", "91"), ("new", "id-微观经济学")]


def test_export(client: FlaskClient, ruc: FakeRuc, panel: Panel) -> None:
    assert client.get("/api/export.csv").status_code == 404
    scan(client, ruc)
    panel.monitor.check()
    table = client.get("/api/export.csv")
    assert "attachment" in table.headers["Content-Disposition"]
    assert "逻辑学导论" in table.data.decode("utf-8-sig")
    assert json.loads(client.get("/api/export.json").data)["courses"][0]["name"] == "逻辑学导论"
    assert client.get("/api/export.exe").status_code == 404


# ---- 后台监控 ----


def test_monitoring_runs_in_the_background(client: FlaskClient, ruc: FakeRuc, panel: Panel) -> None:
    panel.start()
    try:
        assert client.get("/api/state").json["account"] is None
        scan(client, ruc)  # 登录之后不用等到下一轮，马上就查
        until(lambda: client.get("/api/state").json["grades"])
        ruc.rows[1] = course("微观经济学", "87", jd=3.7)
        client.post("/api/check", headers=HEADERS)
        until(lambda: client.get("/api/state").json["history"])
    finally:
        panel.stop()


def test_page_keeps_waiting_when_the_school_site_hiccups(client: FlaskClient, ruc: FakeRuc) -> None:
    link = client.post("/api/login/wechat", headers=HEADERS, json={}).json["link"]
    ruc.confirm(link)
    ruc.broken.add("assert.json")
    waiting = client.get("/api/login/wechat")
    assert waiting.status_code == 200
    assert waiting.json["done"] is False and "教务系统返回错误" in waiting.json["problem"]
    ruc.broken.clear()
    assert client.get("/api/login/wechat").json["done"] is True


def test_trouble_is_shown_and_can_be_retried(
    client: FlaskClient, ruc: FakeRuc, panel: Panel, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_: Any) -> None:
        raise RuntimeError("成绩 100 分")

    scan(client, ruc)
    with monkeypatch.context() as patch:
        patch.setattr(panel.monitor, "_check", explode)
        panel.start()
        until(lambda: client.get("/api/state").json["monitor"]["problem"])
        monitor = client.get("/api/state").json["monitor"]
        assert "RuntimeError" in monitor["problem"] and "100" not in monitor["problem"]
        assert monitor["status"] == "unreachable" and monitor["next_at"]
    try:
        client.post("/api/check", headers=HEADERS)  # 不用重启面板
        until(lambda: client.get("/api/state").json["grades"])
        assert client.get("/api/state").json["monitor"]["problem"] == ""
    finally:
        panel.stop()


def until(condition: Callable[[], Any], timeout: float = 8) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "等待超时"
        time.sleep(0.02)


# ---- 设置 ----

CONFIG = """\
# 我的配置
[monitor]
interval_minutes = 15  # 别太频繁

[[notify]]
type = "email"
user = "me@example.com"
password = "mail-secret"

[[notify]]
type = "wecom"  # 班级群
webhook = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=robot-secret"
"""


@pytest.fixture
def stored(tmp_path: Path) -> Config:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(CONFIG, encoding="utf-8")
    return load_config({"RUC_SCORE_HOME": str(home)})


@pytest.fixture
def editor(stored: Config) -> FlaskClient:
    return create_app(Panel(Monitor(stored))).test_client()


def put(client: FlaskClient, data: Any) -> Any:
    return client.put("/api/settings", headers=HEADERS, json=data)


def test_secrets_never_reach_the_page(editor: FlaskClient) -> None:
    response = editor.get("/api/settings")
    assert "mail-secret" not in response.text and "robot-secret" not in response.text
    mail, robot = response.json["channels"]
    assert mail["values"]["user"] == "me@example.com"
    assert mail["values"]["password"] == settings.HIDDEN
    assert robot["type"] == "wecom"


def test_saving_without_changes_leaves_the_file_alone(editor: FlaskClient, stored: Config) -> None:
    assert put(editor, editor.get("/api/settings").json).status_code == 200
    assert stored.path.read_text(encoding="utf-8") == CONFIG


def test_saving_keeps_comments_and_secrets(editor: FlaskClient, stored: Config) -> None:
    data = editor.get("/api/settings").json
    data["monitor"]["interval_minutes"] = 20
    data["privacy"]["detail"] = "course"
    del data["channels"][0]
    data["channels"].append({"id": None, "type": "bark", "detail": "", "values": {"key": "abc"}})
    saved = put(editor, data)
    assert [c["type"] for c in saved.json["channels"]] == ["wecom", "bark"]

    text = stored.path.read_text(encoding="utf-8")
    assert "# 我的配置" in text and "# 别太频繁" in text and "# 班级群" in text
    assert "robot-secret" in text and "mail-secret" not in text
    fresh = load_config({"RUC_SCORE_HOME": str(stored.home)})
    assert (fresh.monitor.interval_minutes, fresh.privacy.detail) == (20, "course")


def test_saved_settings_apply_at_once(stored: Config) -> None:
    panel = Panel(Monitor(stored))
    data = json.loads(json.dumps(panel.settings()))
    data["monitor"]["interval_minutes"] = 30
    data["channels"] = data["channels"][:1]
    panel.save_settings(data)
    assert panel.monitor.config.monitor.interval_minutes == 30
    assert list(panel.monitor.notifier.channels) == ["email"]


@pytest.mark.parametrize(
    ("change", "complaint"),
    [
        (lambda d: d["monitor"].update(interval_minutes=0), "interval_minutes"),
        (lambda d: d["monitor"].update(active_hours="late"), "active_hours"),
        (lambda d: d["privacy"].update(detail="everything"), "detail"),
        (lambda d: d["channels"][1]["values"].update(webhook=""), "企业微信"),
        (lambda d: d["channels"][1].update(type="pigeon"), "pigeon"),
        (lambda d: d["channels"][1].update(id=0), "刷新页面"),
        (lambda d: d["channels"].append("email"), "刷新页面"),
        (lambda d: d.pop("channels"), "刷新页面"),
        (lambda d: d.pop("login"), "刷新页面"),
    ],
)
def test_invalid_settings_are_refused(
    editor: FlaskClient, stored: Config, change: Callable[[Any], object], complaint: str
) -> None:
    data = editor.get("/api/settings").json
    change(data)
    refused = put(editor, data)
    assert refused.status_code == 400
    assert complaint in refused.json["error"]
    assert stored.path.read_text(encoding="utf-8") == CONFIG


def test_settings_from_the_environment_are_read_only(tmp_path: Path) -> None:
    config = load_config({"RUC_SCORE_HOME": str(tmp_path), "RUC_SCORE_CONFIG": CONFIG})
    client = create_app(Panel(Monitor(config))).test_client()
    data = client.get("/api/settings").json
    assert data["read_only"] and data["monitor"]["interval_minutes"] == 15
    assert "RUC_SCORE_CONFIG" in put(client, data).json["error"]
    assert not config.path.exists()


def test_channel_can_be_tried_before_saving(
    client: FlaskClient, inbox: Inbox, config: Config
) -> None:
    channel = {"id": None, "type": "webhook", "detail": "", "values": {"url": "http://x.test"}}
    assert client.post("/api/notify/test", headers=HEADERS, json=channel).json == {"ok": True}
    assert len(inbox) == 1
    inbox.broken = True
    failed = client.post("/api/notify/test", headers=HEADERS, json=channel)
    assert (failed.status_code, failed.json["error"]) == (400, "自定义 Webhook：HTTP 500")
    assert client.post("/api/notify/test", headers=HEADERS, json={}).status_code == 400
    assert not config.path.exists()


def test_undelivered_notification_is_pointed_out(
    client: FlaskClient, ruc: FakeRuc, panel: Panel, inbox: Inbox
) -> None:
    def undelivered() -> str:
        return str(client.get("/api/state").json["monitor"]["undelivered"])

    inbox.broken = True
    scan(client, ruc)
    panel.monitor.check()
    assert undelivered() == "自定义 Webhook：HTTP 500"
    inbox.broken = False
    channel = {"id": None, "type": "webhook", "detail": "", "values": {"url": "http://x.test"}}
    client.post("/api/notify/test", headers=HEADERS, json=channel)
    assert undelivered() == ""


def test_restore_refuses_to_mix_up_secrets() -> None:
    stored = [{"type": "bark", "key": "k1"}]
    hidden = {"type": "bark", "id": 0, "values": {"key": settings.HIDDEN}}
    assert settings.restore(hidden, stored)["key"] == "k1"
    with pytest.raises(ConfigError):
        settings.restore({**hidden, "id": 3}, stored)


# ---- 数据整理 ----


def test_semesters_prefer_official_totals_and_accumulate() -> None:
    snapshot = Snapshot(
        fetched_at=0,
        student=Student(),
        courses=(
            Course("1", "A", "一", credit=2, score="95", point=4.0),
            Course("2", "B", "二", credit=2, score="85", point=3.3),
            Course("3", "C", "二", credit=3),
            Course("4", "D", "二", credit=9, score="60", point=1.0, program="辅修"),
        ),
        semesters=(Semester("一", gpa_credits=4.0, points=14.0),),
    )
    first, second = view.semesters(snapshot)
    assert (first["gpa"], first["cumulative"]) == (3.5, 3.5)
    assert second["gpa"] == pytest.approx(3.3)
    assert second["cumulative"] == pytest.approx((14 + 6.6) / 6)
    assert second["credits"] == 2
    assert (second["courses"], second["released"]) == (3, 2)
    grades = view._grades(snapshot)  # 均分、学分和总绩点算的是同一批课，不含辅修
    assert (grades["average"], grades["credits"]) == (90, 4)


def test_every_program_counts_towards_the_latest_semester() -> None:
    """读研以后主修不再有新课，最近的学期得从研究生课程里看出来。"""
    autumn, spring = "2026-2027学年秋季学期", "2025-2026学年春季学期"
    snapshot = Snapshot(
        fetched_at=0,
        courses=(
            Course("1", "专业英语", autumn, credit=2, program="研究生课程"),
            Course("2", "论文写作", spring, credit=2, score="90", point=4.0),
        ),
    )
    first, last = view.semesters(snapshot)
    assert (first["name"], first["gpa"], first["courses"]) == (spring, 4.0, 1)
    assert (last["name"], last["gpa"], last["cumulative"]) == (autumn, None, 4.0)
    assert (last["courses"], last["released"]) == (1, 0)
    assert [one["id"] for one in view._grades(snapshot)["courses"]] == ["2", "1"]


# ---- 选课 ----


@pytest.fixture
def chooser(client: FlaskClient, ruc: FakeRuc, panel: Panel) -> FlaskClient:
    """登录好了，有两个班可以选。"""
    sign_in(ruc, panel.monitor.login)
    ruc.center.rows["12"] = [section("史学概论"), section("目录学", xkrs=58, kbinfo=None)]
    return client


def pick(client: FlaskClient, section_id: str, **extra: Any) -> Any:
    place = {"round": "R1", "category": "12///", "section": section_id}
    return client.post("/api/picks", headers=HEADERS, json={**place, **extra}).json


def test_from_finding_a_class_to_selecting_it(
    chooser: FlaskClient, panel: Panel, ruc: FakeRuc
) -> None:
    (round,) = chooser.get("/api/courses/rounds").json
    assert (round["id"], round["name"], round["enterable"]) == ("R1", "本科生选课", True)
    categories = chooser.get("/api/courses/categories?round=R1").json
    assert categories[0] == {"key": "12///", "name": "专业选修课"}
    full, vacant = chooser.get("/api/courses/sections?round=R1&category=12///").json
    assert (full["name"], full["free"], vacant["name"], vacant["free"]) == (
        "史学概论",
        0,
        "目录学",
        2,
    )
    assert "row" not in full

    assert pick(chooser, full["id"]) == {"questions": []}
    (question,) = pick(chooser, vacant["id"])["questions"]
    assert "2 个名额" in question["text"]
    assert len(chooser.get("/api/state").json["picks"]["targets"]) == 1
    assert pick(chooser, vacant["id"], agreed=[question["key"]]) == {"questions": []}

    panel.picker.step()
    picks = chooser.get("/api/state").json["picks"]
    assert [(one["name"], one["status"]) for one in picks["targets"]] == [
        ("史学概论", "waiting"),
        ("目录学", "selected"),
    ]
    assert picks["phase"] == "watching"
    assert [event["text"] for event in picks["events"]] == ["选上了"]
    assert ruc.center.submitted == ["目录学"]


def test_changing_the_list(chooser: FlaskClient, panel: Panel) -> None:
    def change(**body: Any) -> str:
        return chooser.put("/api/picks", headers=HEADERS, json=body).json.get("error", "")

    pick(chooser, "K-史学概论")
    assert change(on=False, interval=60) == ""
    assert change(limit=1) == ""
    picks = chooser.get("/api/state").json["picks"]
    assert (picks["on"], picks["interval"], picks["limit"]) == (False, 60, 1)
    assert "最快 15 秒" in change(interval=5)
    assert "填整数" in change(interval="60")
    assert "填整数" in change(limit=1.5)

    with panel.picker.store.update() as stored:
        stored.targets[0].settle("stopped", "保存失败", 0)
    assert chooser.post("/api/picks/again", headers=HEADERS, json={"id": "K-史学概论"}).json["ok"]
    assert chooser.get("/api/state").json["picks"]["targets"][0]["status"] == "waiting"
    assert chooser.post("/api/picks/now", headers=HEADERS).json == {"ok": True}
    assert chooser.delete("/api/picks", headers=HEADERS, json={"id": "K-史学概论"}).json["ok"]
    assert chooser.get("/api/state").json["picks"]["targets"] == []


def test_school_refusals_reach_the_page(chooser: FlaskClient, ruc: FakeRuc) -> None:
    ruc.center.rules = {"xkcscode12": "1"}
    answer = chooser.get("/api/courses/categories?round=R1")
    assert answer.status_code == 400
    assert "先报志愿" in answer.json["error"]


def test_damaged_list_does_not_hide_the_grades(chooser: FlaskClient, panel: Panel) -> None:
    (panel.monitor.config.home / "picks.enc").write_bytes(b"broken")
    state = chooser.get("/api/state").json
    assert state["account"]["name"] == "测试同学"
    assert state["picks"]["phase"] == "trouble"
    assert "picks.enc 可以重新开始" in state["picks"]["problem"]


# ---- 演示与启动 ----


def test_demo_releases_one_grade_per_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(DemoClient, "ensure", lambda *_, **__: None)
    with demo_monitor() as monitor:
        client = create_app(Panel(monitor, demo=True)).test_client()
        assert monitor.check().status is Status.UNCHANGED
        assert client.get("/api/state").json["history"][0]["unseen"] is False
        for name in ("史料研读", "博物馆学概论", "全球史导论", "学年论文"):
            assert [c.course.name for c in monitor.check().changes] == [name]
        assert monitor.check().status is Status.UNCHANGED
        login = client.post("/api/login/wechat", headers=HEADERS, json={})
        assert "ruc-score web --demo" in login.json["error"]


def test_demo_selects_a_class_when_a_seat_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(DemoClient, "ensure", lambda *_, **__: None)
    with demo_monitor() as monitor:
        panel = Panel(monitor, demo=True)
        picker = panel.picker
        (round,) = picker.rounds()
        found = {
            section.id: (round.id, category.key, section.id)
            for category in picker.categories(round.id)
            for section in picker.sections(round.id, category.key)
        }
        assert len(found) == 11
        assert picker.add(*found["敦煌文献导读/01班"]) == []
        assert "时间冲突" in picker.add(*found["西方史学名著选读/01班"])[0].text
        assert len(picker.add(*found["数字人文方法/01班"])) == 2
        picker.step()
        assert picker.phase == "watching"
        now = time.time()
        monkeypatch.setattr("ruc_score.web.demo.time", SimpleNamespace(time=lambda: now + 100))
        picker.step()
        (target,) = view.build(monitor, picker, panel.reminder)["picks"]["targets"]
        assert (target["name"], target["status"], target["taken"]) == (
            "敦煌文献导读",
            "selected",
            24,
        )


@contextlib.contextmanager
def serving(config: Config) -> Iterator[str]:
    """真的起一个面板服务，给出它的地址。"""
    options = {"open_browser": False}
    thread = threading.Thread(target=web.serve, args=(config,), kwargs=options, daemon=True)
    thread.start()
    assert web.wait_until_running(config, 8)
    record = web._running(config)
    assert record
    try:
        yield record["url"]
    finally:
        web.stop(config)
        thread.join(5)
        assert not thread.is_alive()


@pytest.fixture
def running(config: Config, inbox: Inbox, request: pytest.FixtureRequest) -> Iterator[str]:
    """参数是访问口令。"""
    config.web.token = getattr(request, "param", "")
    config.web.port = free_port()
    with serving(config) as url:
        yield url


def test_second_launch_opens_the_running_panel(
    running: str, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(web.webbrowser, "open", opened.append)
    assert running == f"http://127.0.0.1:{config.web.port}"
    config.web.port = free_port()  # 即使这次指定了别的端口，也不会再起一个
    web.serve(config)
    assert opened == [running]


def test_panel_is_found_behind_a_system_proxy(
    running: str, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY")
    assert web.stop(config)


@pytest.mark.parametrize("running", ["", "open-sesame"], indirect=True)
def test_panel_stops_even_while_a_page_is_open(running: str, config: Config) -> None:
    with requests.Session() as page:
        page.get(f"{running}/api/state", timeout=5)  # 连接一直开着
        assert requests.post(f"{running}/api/quit", timeout=5).status_code == 403
        assert web.stop(config)
    assert not web.stop(config)


def test_two_people_on_one_server(running: str, config: Config, tmp_path: Path) -> None:
    """别人的面板占着默认端口：换一个端口照常运行，也不会把别人的面板当成自己的。"""
    mine = replace(config, home=tmp_path / "another", web=replace(config.web))
    with serving(mine) as url:
        assert url != running
    # 我的面板意外退出后，端口又被别人的占了
    write_private(mine.home / web.RECORD, json.dumps({"url": running, "id": "x"}).encode())
    assert not web.stop(mine)
    assert web._running(config)


@pytest.mark.parametrize("running", ["open-sesame"], indirect=True)
def test_port_does_not_move_behind_a_proxy(running: str, config: Config, tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=f"无法监听端口 {config.web.port}"):
        web.serve(replace(config, home=tmp_path / "another"), open_browser=False)


@pytest.mark.skipif(sys.platform != "win32", reason="别的系统可以替换正在运行的程序")
def test_stop_waits_until_the_process_has_ended() -> None:
    """安装程序先让正在运行的退出，马上就要替换它的文件。"""
    command = [sys.executable, "-m", "ruc_score", "web", "--no-browser", "--port", "0"]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    config = load_config()
    assert web.wait_until_running(config)
    with web._watching(web._running(config)["pid"]) as ended:
        assert not ended()
        assert web.stop(config)
        assert ended()
    assert process.wait(5) == 0


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 没有 SIGTERM")
def test_sigterm_is_a_normal_exit(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "ruc_score", "web", "--demo", "--no-browser", "--port", "0"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, encoding="utf-8")
    assert process.stdout
    assert "面板地址" in process.stdout.readline()
    process.terminate()
    output, _ = process.communicate(timeout=10)
    assert (process.returncode, "面板已停止" in output) == (0, True)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port
