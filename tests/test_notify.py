from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
from dataclasses import replace
from email.message import EmailMessage
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from ruc_score import messages
from ruc_score.diff import Change, FieldChange
from ruc_score.errors import ConfigError, NotifyError
from ruc_score.models import Course, Rank, Snapshot
from ruc_score.notify import CHANNELS, Message, Notifier, create_channel, desktop, mail
from ruc_score.notify.base import truncate_utf8

PNG = b"\x89PNG\r\n\x1a\nfake"
MATH = Course(
    "1", "数学 <1>", "秋", "张老师", credit=4, score="92", point=4.0, items={"平时": "95"}
)
CHANGE = Change("new", MATH)
CLEARED = Change(
    "changed", replace(MATH, score="", point=None), (FieldChange("最终成绩", "92", ""),)
)
BEFORE = Snapshot(0, courses=(Course("0", "语文", credit=4, score="80", point=3.0),))
AFTER = Snapshot(0, courses=(*BEFORE.courses, MATH), rank=Rank("12"))


class Wire:
    """替身：记下发出去的请求，并返回预设的应答。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.status = 200
        self.reply: object = {"code": 0, "errcode": 0, "ok": True}

    def post(self, url: str, **kwargs: Any) -> requests.Response:
        self.sent.append((url, kwargs))
        response = requests.Response()
        response.status_code = self.status
        response._content = json.dumps(self.reply).encode()
        return response


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire()
    monkeypatch.setattr(requests, "post", wire.post)
    return wire


def grade() -> Message:
    return messages.grades_changed([CHANGE], BEFORE, AFTER)("full")


def login() -> Message:
    return messages.login_needed("https://cas.test/x?a=1&b=2", PNG, "请在 10 分钟内点。")("full")


# ---- 内容 ----


def test_privacy_levels() -> None:
    compose = messages.grades_changed([CHANGE], BEFORE, AFTER)
    full, course, minimal = (compose(level) for level in ("full", "course", "minimal"))
    assert full.title == "出分了：数学 <1> 92"
    assert "总绩点：3.000 → 3.500" in full.text
    assert "专业排名：12" in full.text
    for body in (course.title, course.text, course.markdown, course.html):
        assert "92" not in body
        assert "3.500" not in body
    assert "数学" in course.title
    for body in (minimal.title, minimal.text, minimal.markdown, minimal.html):
        assert "数学" not in body


def test_titles() -> None:
    def title(*changes: Change) -> str:
        return messages.grades_changed(list(changes), BEFORE, AFTER)("full").title

    partial = Change("new", Course("2", "体育", items={"平时": "90"}))
    regrade = Change("changed", MATH, (FieldChange("最终成绩", "90", "92"),))
    assert title(partial, CHANGE) == "出分了：数学 <1> 等 2 门"
    assert title(partial) == "分项成绩已公布：体育"
    assert title(partial, partial) == "分项成绩已公布：体育 等 2 门"
    assert title(regrade) == "成绩有变动：数学 <1>"
    assert title(regrade, CHANGE) == "成绩更新：数学 <1> 等 2 门"
    assert title(Change("removed", MATH)) == title(CLEARED) == "成绩被撤回：数学 <1>"
    assert title(CLEARED, Change("removed", MATH)) == "成绩被撤回：数学 <1> 等 2 门"
    assert title(CLEARED, CHANGE) == "成绩更新：数学 <1> 等 2 门"

    # 早就在列表里的课，只出了分项
    listed = replace(MATH, score="", point=None)
    midterm = Change("changed", listed, (FieldChange("平时", "", "95"),))
    assert title(midterm) == "分项成绩已公布：数学 <1>"
    assert title(midterm, CHANGE) == "出分了：数学 <1> 等 2 门"
    assert title(Change("removed", listed), CHANGE) == "成绩更新：数学 <1> 等 2 门"
    corrected = Change("changed", listed, (FieldChange("平时", "91", "95"),))
    assert title(corrected) == "成绩有变动：数学 <1>"
    deferred = replace(listed, flag="缓考")
    assert title(Change("changed", deferred, (FieldChange("成绩标志", "", "缓考"),))) == (
        "成绩有变动：数学 <1>"
    )


def test_edits_show_the_old_value_only_when_there_was_one() -> None:
    fields = (FieldChange("最终成绩", "90", "92"), FieldChange("平时", "", "95"))
    change = Change("changed", MATH, fields)
    assert messages.describe_change(change) == ["· 数学 <1>：最终成绩 90 → 92，平时 95"]
    assert messages.grades_changed([change], BEFORE, AFTER)("full").html.count("<s>") == 1
    assert messages.describe_change(CLEARED) == ["· 数学 <1>：最终成绩 92 → 无"]


@pytest.mark.parametrize(
    ("snapshot", "words"),
    [(AFTER, ("现有的 2 门", "总绩点", "3.50")), (Snapshot(0), ("还没有出分的课",))],
)
def test_first_message_says_what_is_known(snapshot: Snapshot, words: tuple[str, ...]) -> None:
    message = messages.monitoring_started(snapshot)("full")
    assert all(word in message.html for word in words)


def test_failed_scores_are_not_highlighted_in_mail() -> None:
    def highlighted(score: str, point: float | None) -> bool:
        change = Change("new", replace(MATH, score=score, point=point))
        html = messages.grades_changed([change], BEFORE, AFTER)("full").html
        assert f">{score}</td>" in html
        return f'color:#a74d30;">{score}</td>' in html

    assert highlighted("92", 4.0)
    assert not highlighted("50", 0.0)
    assert not highlighted("不合格", None)


def test_html_is_escaped() -> None:
    html = grade().html
    assert "数学 &lt;1&gt;" in html
    assert "<1>" not in html
    assert "a=1&amp;b=2" in login().html


def test_backticks_around_commands_are_only_for_markdown() -> None:
    message = messages.monitoring_broken("KeyError", "运行 `ruc-score doctor`")("full")
    assert "`ruc-score doctor`" in message.markdown
    assert "ruc-score doctor" in message.text and "`" not in message.text
    assert "ruc-score doctor" in message.html and "`" not in message.html


def test_login_link_can_be_copied_from_the_mail() -> None:
    """信里说「把链接发给文件传输助手」，所以链接本身要看得见，不能只藏在按钮后面。"""
    assert ">https://cas.test/x?a=1&amp;b=2</p>" in login().html
    assert f">{messages.SCORE_PAGE}<" not in grade().html


# ---- 各渠道的报文 ----


def test_serverchan(wire: Wire) -> None:
    create_channel({"type": "serverchan", "key": "SCT1"}).send(grade())
    create_channel({"type": "serverchan", "key": "sctp123tabc"}).send(grade())
    assert [url for url, _ in wire.sent] == [
        "https://sctapi.ftqq.com/SCT1.send",
        "https://123.push.ft07.com/send/sctp123tabc.send",
    ]


def test_pushplus(wire: Wire) -> None:
    wire.reply = {"code": 200}
    create_channel({"type": "pushplus", "token": " t "}).send(login())
    body = wire.sent[0][1]["json"]
    assert body["token"] == "t"
    assert "(https://cas.test/x?a=1&b=2)" in body["content"]
    assert "topic" not in body


def test_wecom_sends_the_qrcode_as_a_second_message(wire: Wire) -> None:
    create_channel({"type": "wecom", "webhook": "KEY"}).send(login())
    (url, text), (_, image) = wire.sent
    assert url.endswith("/webhook/send?key=KEY")
    assert text["json"]["msgtype"] == "markdown"
    assert image["json"]["image"]["md5"] == hashlib.md5(PNG).hexdigest()
    assert base64.b64decode(image["json"]["image"]["base64"]) == PNG


@pytest.mark.parametrize(
    "channel",
    [{"type": "wecom", "webhook": "K"}, {"type": "telegram", "token": "T", "chat_id": "1"}],
)
def test_lost_qrcode_does_not_void_the_link(
    channel: dict[str, Any], wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """文字里的登录链接已经送到了，图片没发出去不算失败。"""

    def post(url: str, **kwargs: Any) -> requests.Response:
        if wire.sent:
            raise requests.ConnectionError
        return wire.post(url, **kwargs)

    monkeypatch.setattr(requests, "post", post)
    create_channel(channel).send(login())
    assert "https://cas.test/x?a=1&b=2" in json.dumps(wire.sent[0][1])


def test_dingtalk_signature(wire: Wire) -> None:
    create_channel({"type": "dingtalk", "webhook": "T", "secret": "SECx"}).send(grade())
    query = parse_qs(urlsplit(wire.sent[0][0]).query)
    text = f"{query['timestamp'][0]}\nSECx".encode()
    expected = base64.b64encode(hmac.digest(b"SECx", text, "sha256")).decode()
    assert (query["access_token"], query["sign"]) == (["T"], [expected])


def test_feishu_signature_and_button(wire: Wire) -> None:
    create_channel({"type": "feishu", "webhook": "https://f.test/h", "secret": "s"}).send(login())
    url, body = wire.sent[0][0], wire.sent[0][1]["json"]
    assert url == "https://f.test/h"
    digest = hmac.digest(f"{body['timestamp']}\ns".encode(), b"", "sha256")
    assert body["sign"] == base64.b64encode(digest).decode()
    assert body["card"]["elements"][1]["actions"][0]["url"] == "https://cas.test/x?a=1&b=2"


@pytest.mark.parametrize("key", ["abc", "https://bark.test/abc/", "https://bark.test/abc?x=1"])
def test_bark_accepts_key_or_address(wire: Wire, key: str) -> None:
    wire.reply = {"code": 200}
    create_channel({"type": "bark", "key": key}).send(login())
    url, body = wire.sent[0][0], wire.sent[0][1]["json"]
    assert url == ("https://api.day.app/push" if key == "abc" else "https://bark.test/push")
    assert (body["device_key"], body["level"]) == ("abc", "timeSensitive")


def test_telegram_sends_photo(wire: Wire) -> None:
    create_channel({"type": "telegram", "token": "T", "chat_id": 42}).send(login())
    assert [url.rpartition("/")[2] for url, _ in wire.sent] == ["sendMessage", "sendPhoto"]
    assert wire.sent[0][1]["json"]["chat_id"] == "42"


def test_ntfy_and_webhook(wire: Wire) -> None:
    create_channel({"type": "ntfy", "topic": "t", "token": "k"}).send(login())
    create_channel({"type": "webhook", "url": "https://hook.test/"}).send(grade())
    (url, ntfy), (hook, custom) = wire.sent
    assert (url, ntfy["json"]["click"]) == ("https://ntfy.sh", "https://cas.test/x?a=1&b=2")
    assert ntfy["headers"] == {"Authorization": "Bearer k"}
    assert (hook, custom["json"]["title"]) == ("https://hook.test/", "出分了：数学 <1> 92")


def test_errors_never_leak_secrets(wire: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = create_channel({"type": "serverchan", "key": "SCTSECRET"})
    wire.reply = {"code": 40001, "message": "错误的 Key"}
    with pytest.raises(NotifyError, match="错误的 Key"):
        channel.send(grade())
    wire.status, wire.reply = 500, None
    with pytest.raises(NotifyError, match="HTTP 500"):
        channel.send(grade())

    def fail(url: str, **_: Any) -> None:
        raise requests.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(requests, "post", fail)
    with pytest.raises(NotifyError) as caught:
        channel.send(grade())
    assert "SCTSECRET" not in str(caught.value)
    assert caught.value.__suppress_context__


# ---- 邮件 ----


class FakeSmtp:
    log: list[tuple[Any, ...]] = []  # noqa: RUF012

    def __init__(self, host: str, port: int, **_: Any) -> None:
        self.log.append(("connect", host, port))

    def quit(self) -> None: ...

    def close(self) -> None: ...

    def starttls(self, **_: Any) -> None:
        self.log.append(("starttls",))

    def login(self, user: str, password: str) -> None:
        self.log.append(("login", user, password))

    def send_message(self, message: EmailMessage) -> dict[str, tuple[int, bytes]]:
        self.log.append(("send", message))
        return {}


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSmtp)
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSmtp)
    monkeypatch.setattr(FakeSmtp, "log", [])
    return FakeSmtp.log


def test_email_with_qrcode(smtp: list[tuple[Any, ...]]) -> None:
    values = {"type": "email", "user": "a@qq.com", "password": "x", "to": "b@ruc.edu.cn，c@qq.com"}
    create_channel(values).send(login())
    connect, auth, (_, message) = smtp
    assert connect == ("connect", "smtp.qq.com", 465)
    assert auth == ("login", "a@qq.com", "x")
    assert message["To"] == "b@ruc.edu.cn, c@qq.com"
    raw = message.as_bytes()
    assert b"multipart/related" in raw
    html = message.get_body(("related", "html"))
    image = next(part for part in message.walk() if part.get_content_type() == "image/png")
    assert image.get_content() == PNG
    page = next(part for part in message.walk() if part.get_content_type() == "text/html")
    assert f"cid:{image['Content-ID'][1:-1]}" in page.get_content()
    assert html is not None


def test_email_defaults_and_custom_server(smtp: list[tuple[Any, ...]]) -> None:
    create_channel({"type": "email", "user": "a@outlook.com", "password": "x"}).send(grade())
    assert [entry[0] for entry in smtp] == ["connect", "starttls", "login", "send"]
    assert smtp[-1][1]["To"] == "a@outlook.com"
    values = {"type": "email", "user": "a@ruc.test", "password": "x"}
    with pytest.raises(ConfigError, match="host"):
        create_channel(values).send(grade())
    create_channel({**values, "host": "smtp.test", "port": 25}).send(grade())
    assert ("connect", "smtp.test", 25) in smtp


def test_mail_is_sent_once_the_server_accepts_it(
    smtp: list[tuple[Any, ...]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """有的邮箱收下信之后，对 QUIT 的答复是乱码。这不算失败，否则同一封信会反复发送。"""

    def garbled(_: FakeSmtp) -> None:
        raise smtplib.SMTPResponseException(-1, b"\x00\x00\x00")

    monkeypatch.setattr(FakeSmtp, "quit", garbled)
    create_channel({"type": "email", "user": "a@qq.com", "password": "x"}).send(grade())
    assert smtp[-1][0] == "send"


def test_mail_errors_do_not_reveal_addresses(
    smtp: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """人大邮箱的地址里就有学号，而出错原因会写进公开的 Actions 日志。"""
    reply = (550, b"<2023200001@ruc.edu.cn>: user unknown")
    channel = create_channel({"type": "email", "user": "a@qq.com", "password": "x"})

    def refuse(*_: Any) -> None:
        raise smtplib.SMTPRecipientsRefused({"2023200001@ruc.edu.cn": reply})

    with monkeypatch.context() as patch, pytest.raises(NotifyError) as caught:
        patch.setattr(FakeSmtp, "send_message", refuse)
        channel.send(grade())
    assert str(caught.value) == "邮件：发送失败（550 <***>: user unknown）"

    accepted_partly = {"2023200001@ruc.edu.cn": reply}
    monkeypatch.setattr(FakeSmtp, "send_message", lambda *_: accepted_partly)
    channel.send(grade())  # 其他收件人收到了
    assert "1 个收件地址被服务器拒绝" in caplog.text
    assert "2023200001" not in caplog.text


# ---- 桌面 ----


@pytest.mark.parametrize("system", ["Windows", "Darwin", "Linux"])
def test_desktop_command_does_not_splice_text_into_scripts(
    system: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desktop.platform, "system", lambda: system)
    monkeypatch.setattr(desktop.shutil, "which", lambda name: f"/usr/bin/{name}")
    nasty = "'; Remove-Item C:\\ ; '\" $(rm -rf /)"
    command = desktop._command(nasty, "text", "")
    if system == "Windows":
        script = base64.b64decode(command[-1]).decode("utf-16-le")
        assert "Remove-Item" not in script
    else:
        assert nasty in command  # 作为独立参数传入，不经过 shell


def test_text_is_never_an_option(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop.platform, "system", lambda: "Linux")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: f"/usr/bin/{name}")
    command = desktop._command("--icon=/etc/passwd", "text", "")
    assert command[-3:] == ["--", "--icon=/etc/passwd", "text"]


# ---- 分发 ----


def test_sending_to_some_channels_only(wire: Wire) -> None:
    """同一类型可以有几个，各有各的名字，这样补发时不会打扰已经收到的那个。"""
    hooks = [{"type": "webhook", "url": f"https://hook.test/{name}"} for name in ("a", "b")]
    notifier = Notifier([{"type": "ntfy", "topic": "t"}, *hooks])
    assert list(notifier.channels) == ["ntfy", "webhook", "webhook-2"]
    sent = notifier.send({"webhook-2": lambda _: grade(), "已经删掉的渠道": lambda _: grade()})
    assert [(key, item.ok) for key, item in sent.items()] == [("webhook-2", True)]
    assert [url for url, _ in wire.sent] == ["https://hook.test/b"]
    assert notifier.send({}) == {}


def test_one_failing_channel_does_not_stop_the_others(wire: Wire) -> None:
    channels = [
        {"type": "pushplus", "token": "t"},  # 期待 code 200，会失败
        {"type": "webhook", "url": "https://hook.test/", "detail": "minimal"},
    ]
    results = Notifier(channels).send(messages.grades_changed([CHANGE], BEFORE, AFTER))
    assert [item.ok for item in results.values()] == [False, True]
    hook = next(kwargs["json"] for url, kwargs in wire.sent if url == "https://hook.test/")
    assert "数学" not in json.dumps(hook, ensure_ascii=False)  # 渠道可以有自己的隐私级别


def test_unexpected_errors_stay_out_of_the_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def crash(*_: Any, **__: Any) -> None:
        raise RuntimeError("https://hook.test/secret-key")

    monkeypatch.setattr(requests, "post", crash)
    with caplog.at_level("INFO"):
        notifier = Notifier([{"type": "webhook", "url": "https://hook.test/secret-key"}])
        result = notifier.send(messages.test_message())["webhook"]
    assert not result.ok
    assert "RuntimeError" in caplog.text
    assert "secret-key" not in caplog.text + result.error


@pytest.mark.parametrize(
    ("values", "hint"),
    [
        ({"type": "sms"}, "sms"),
        ({"type": "bark"}, "key"),
        ({"type": "bark", "key": "k", "sound": "x"}, "sound"),
        ({"type": "bark", "key": "k", "detail": "all"}, "full"),
        ({"type": "email", "user": "u", "password": "p", "port": "abc"}, "整数"),
    ],
)
def test_channel_mistakes_are_explained(values: dict[str, Any], hint: str) -> None:
    with pytest.raises(ConfigError, match=hint):
        create_channel(values)


def test_every_channel_describes_itself() -> None:
    for name, kind in CHANNELS.items():
        assert (kind.type, bool(kind.label), bool(kind.guide)) == (name, True, True)


def test_truncation_keeps_characters_whole() -> None:
    assert truncate_utf8("成绩", 6) == "成绩"
    assert truncate_utf8("成绩单", 8) == "成…"
