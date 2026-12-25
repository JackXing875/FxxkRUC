"""作业和截止提醒。用可调的时钟和本机收件箱，不等真实的一天。"""

from __future__ import annotations

import json
from datetime import datetime
from threading import Event, Thread

import pytest

from conftest import Clock, Inbox, sign_in
from fake_ruc import FakeRuc
from ruc_score import messages
from ruc_score.errors import ConfigError, NotifyError, StateError
from ruc_score.homework import DAY, HOUR, Homework, Notebook
from ruc_score.models import CHINA
from ruc_score.monitor import Monitor
from ruc_score.notify import Notifier
from ruc_score.reminder import KEPT_SECONDS, RETRY_SECONDS, Reminder
from ruc_score.remote import carry
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel

HEADERS = {"X-RUC-Score": "1"}


def written(at: float) -> str:
    return datetime.fromtimestamp(at, CHINA).strftime("%Y-%m-%dT%H:%M")


@pytest.fixture
def book(monitor: Monitor) -> Reminder:
    return Reminder(monitor)


def add(book: Reminder, left: int = DAY + 2 * HOUR, name: str = "哲学") -> Homework:
    book.add(name, "读书笔记", written(book.monitor.now() + left))
    return next(item for item in book.items() if item.course == name)


def test_beijing_including_midnight(book: Reminder, clock: Clock) -> None:
    clock.now = datetime(2026, 12, 29, 16, 30, tzinfo=CHINA).timestamp()
    book.add(" 经济学 ", " 短评 ", "2027-01-01T00:05")
    (item,) = book.items()
    assert item.due == datetime(2027, 1, 1, 0, 5, tzinfo=CHINA).timestamp()
    assert (item.course, item.what, item.ahead) == ("经济学", "短评", [DAY, HOUR])
    assert "短评".encode() not in book.store.path.read_bytes()
    assert Notebook.from_dict(json.loads(json.dumps(Notebook([item]).to_dict()))) == Notebook(
        [item]
    )


@pytest.mark.parametrize(
    "due", ["", "2026-02-30T23:59", "2026-10-03", "2000-01-01T12:00", "2099-01-01T12:00"]
)
def test_invalid_deadline(book: Reminder, due: str) -> None:
    with pytest.raises(ConfigError):
        book.add("物理", "", due)
    assert not book.items()


def test_two_alerts_even_when_restarted(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    item = add(book)
    clock.now = item.due - DAY - 1
    assert book.look() == 1 and not inbox
    clock.forward(1)
    book.look()
    assert len(inbox) == 1 and not inbox[0].urgent
    assert "1 天" in inbox[0].title and item.course in inbox[0].title
    assert item.what in inbox[0].text
    again = Reminder(book.monitor)
    again.look()
    assert again.items()[0].ahead == [HOUR]
    clock.now = item.due - HOUR
    again.look()
    book.look()
    assert len(inbox) == 2 and inbox[1].urgent and "1 小时" in inbox[1].title
    assert not book.items()[0].ahead


def test_new_work_does_not_backfill(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    within_hour = add(book, HOUR - 60)
    tonight = add(book, 3 * HOUR, "高数")
    assert not within_hour.ahead and tonight.ahead == [HOUR]
    book.look()
    assert not inbox
    clock.now = tonight.due - HOUR
    book.look()
    assert len(inbox) == 1 and "高数" in inbox[0].title


def test_at_exact_boundary(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    clock.now -= clock.now % 60
    add(book, HOUR)
    book.look()
    assert len(inbox) == 1 and inbox[0].urgent


def test_reopening_at_the_same_minute_does_not_repeat(
    book: Reminder, clock: Clock, inbox: Inbox
) -> None:
    item = add(book)
    clock.now = item.due - DAY
    book.look()
    book.change(item.id, done=True)
    book.change(item.id, done=False)
    book.look()
    assert len(inbox) == 1 and book.items()[0].ahead == [HOUR]


def test_sleep_over_both_alerts_and_batch(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    later = add(book, DAY * 2, "英语")
    earlier = add(book, DAY * 2 - 600, "政治")
    clock.now = earlier.due - 900
    book.look()
    book.look()
    assert len(inbox) == 1
    assert "2 项" in inbox[0].title and inbox[0].urgent
    assert inbox[0].text.index(earlier.course) < inbox[0].text.index(later.course)
    assert "15 分钟" in inbox[0].text and "25 分钟" in inbox[0].text
    assert not any(item.ahead for item in book.items())


def test_done_reopen_reschedule_and_delete(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    item = add(book)
    book.change(item.id, done=True)
    clock.now = item.due - DAY
    book.look()
    assert not inbox and book.items()[0].done
    clock.forward(60)
    book.change(item.id, done=False)
    assert book.items()[0].ahead == [HOUR]
    clock.now = item.due - HOUR
    book.look()
    book.change(item.id, course="逻辑学", what="小测", due=written(item.due))
    assert book.items()[0].ahead == []
    book.change(item.id, due=written(item.due + 2 * DAY))
    assert book.items()[0].ahead == [DAY, HOUR]
    clock.forward(2 * DAY - 23 * HOUR)
    book.look()
    assert len(inbox) == 2 and "逻辑学" in inbox[1].title
    book.remove(item.id)
    clock.forward(23 * HOUR)
    book.look()
    assert len(inbox) == 2 and not book.items()


def test_past_due_never_sent(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    item = add(book)
    clock.now = item.due
    book.look()
    assert not inbox and book.items()
    clock.forward(KEPT_SECONDS)
    assert not book.items()


def test_retry_respects_nearer_alert(book: Reminder, clock: Clock, inbox: Inbox) -> None:
    item = add(book)
    add(book, DAY + 2 * HOUR + 60, "历史")
    clock.now = item.due - DAY + 45
    inbox.broken = True
    assert book.look() == 15
    clock.forward(15)
    assert book.look() == RETRY_SECONDS[1]
    inbox.broken = False
    clock.forward(120)
    book.look()
    assert len(inbox) == 1 and "2 项" in inbox[0].title


def test_channel_retries_survive_restart(
    book: Reminder, clock: Clock, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = add(book)
    channel = book.monitor.config.notify[0]
    book.monitor.notifier = Notifier([channel, channel])
    failed = book.monitor.notifier.channels["webhook-2"]

    def fail(*args: object) -> None:
        raise NotifyError("离线")

    clock.now = item.due - DAY
    with monkeypatch.context() as patch:
        patch.setattr(failed, "send", fail)
        assert book.look() == RETRY_SECONDS[0]
        assert len(inbox) == 1 and book.items()[0].delivered == {"webhook": DAY}
    Reminder(book.monitor).look()
    assert len(inbox) == 2
    assert book.items()[0].ahead == [HOUR] and not book.items()[0].delivered
    clock.now = item.due - HOUR
    book.look()
    assert len(inbox) == 4


def test_without_channels_and_file_failure(
    book: Reminder, clock: Clock, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = add(book)
    clock.now = item.due - DAY
    book.monitor.notifier = Notifier([])
    assert book.look() > 0 and not inbox
    book.monitor.reconfigure(book.monitor.config)

    def fail(_: Notebook) -> None:
        raise StateError("磁盘不可用")

    with monkeypatch.context() as patch:
        patch.setattr(book.store, "save", fail)
        with pytest.raises(StateError):
            book.look()
    book.look()
    assert len(inbox) == 1 and book.items()[0].ahead == [HOUR]


def test_rescheduled_while_sending(
    book: Reminder, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = add(book)
    clock.now = item.due - DAY
    channel = book.monitor.notifier.channels["webhook"]
    monkeypatch.setattr(
        channel, "send", lambda _: book.change(item.id, due=written(item.due + DAY))
    )
    book.look()
    assert book.items()[0].ahead == [DAY, HOUR]


def test_privacy_and_escaping(book: Reminder) -> None:
    item = add(book, name="<b>文学</b>")
    compose = messages.homework_due([item], item.due - DAY)
    assert item.course not in compose("full").html and "&lt;b&gt;" in compose("full").html
    assert item.what not in compose("course").text and item.course in compose("course").title
    assert "文学" not in compose("minimal").html and item.what not in compose("minimal").text


def test_owner_and_migration(ruc: FakeRuc, book: Reminder, clock: Clock, inbox: Inbox) -> None:
    monitor = book.monitor
    anonymous = add(book)
    sign_in(ruc, monitor.login)
    assert book.items()[0].owner == ruc.username
    monitor.login.logout()
    assert book.items()[0].id == anonymous.id
    with monitor.store.update() as state:
        state.owner = "another"
    assert not book.items()
    with pytest.raises(ConfigError):
        book.change(anonymous.id, done=True)
    book.remove(anonymous.id)
    clock.now = anonymous.due - DAY
    book.look()
    assert not inbox
    mine = add(book, name="我的课")
    packed = carry.pack(monitor.config, login=False)
    assert [one["id"] for one in packed["homework"]["items"]] == [mine.id]
    book.remove(mine.id)
    carry.unpack(monitor.config, packed)
    assert book.items() == [mine]
    del packed["homework"]
    del packed["timetable"]
    carry.unpack(monitor.config, packed)
    assert book.items() == [mine]
    assert book.store.load().mine(ruc.username)[0].id == anonymous.id


def test_web_crud_and_validation(monitor: Monitor, clock: Clock) -> None:
    client = create_app(Panel(monitor)).test_client()
    path = "/api/homework"
    body = {"course": "课堂", "due": written(clock.now + 3 * HOUR)}
    assert client.post(path, json=body).status_code == 403
    for invalid in (" ", None, ["text"]):
        assert (
            client.post(path, headers=HEADERS, json={**body, "course": invalid}).status_code == 400
        )
    assert client.post(path, headers=HEADERS, json=body).json["ok"]
    (item,) = client.get("/api/state").json["homework"]["items"]
    assert "owner" not in item and item["ahead"] == [HOUR]
    key = {"id": item["id"]}
    assert client.put(path, headers=HEADERS, json={**key, "done": "false"}).status_code == 400
    assert client.put(path, headers=HEADERS, json={**key, "done": True}).json["ok"]
    assert client.get("/api/state").json["homework"]["items"][0]["done"]
    assert client.delete(path, headers=HEADERS, json=key).json["ok"]
    assert client.get("/api/state").json["homework"]["items"] == []
    assert client.put(path, headers=HEADERS, json=key).status_code == 400


def test_running_thread_wakes_and_stops(book: Reminder, clock: Clock) -> None:
    sent = Event()
    book.monitor.notifier.channels["webhook"].send = lambda _: sent.set()
    thread = Thread(target=book.run, daemon=True)
    thread.start()
    try:
        item = add(book)
        clock.now = item.due - DAY
        book.hurry()
        assert sent.wait(3)
    finally:
        book.stop()
        thread.join(3)
    assert not thread.is_alive()
