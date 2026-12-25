"""把保存的状态整理成页面要显示的样子。"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any

from ruc_score.client.courses import Section
from ruc_score.diff import Change
from ruc_score.errors import StateError
from ruc_score.grading import SCALE, letter, summarize
from ruc_score.models import Course, Snapshot, Term, in_order, short_name
from ruc_score.monitor import Monitor, Status
from ruc_score.picker import MIN_INTERVAL, Picker
from ruc_score.picks import Picks, Target
from ruc_score.reminder import Reminder
from ruc_score.storage import HistoryEntry, State

HISTORY_SHOWN = 60


def build(
    monitor: Monitor, picker: Picker, reminder: Reminder, *, away: bool = False
) -> dict[str, Any]:
    """``away``：在服务器上运行，但是现在连不上，显示的是这台电脑上留的底。"""
    state, picks = monitor.store.load(), _picks(picker)
    watching = _monitor(monitor, state)
    if away:  # 现在到底怎么样，不知道
        watching.update(activity="idle", status="", problem="", undelivered="", next_at=0.0)
        picks.update(phase="unknown", problem="", next_at=0.0)
    return {
        "scale": SCALE,
        "account": _account(state, monitor.now()),
        "monitor": watching,
        "grades": _grades(state.snapshot) if state.snapshot else None,
        "history": [_entry(entry, state) for entry in reversed(state.history[-HISTORY_SHOWN:])],
        "picks": picks,
        "homework": _homework(reminder),
    }


def _account(state: State, now: float) -> dict[str, Any] | None:
    session = state.session
    if session is None:
        return None
    student = state.snapshot.student if state.snapshot else None
    return {
        "id": session.username,
        "name": session.name,
        "school": student.school if student else "",
        "major": student.major if student else "",
        "method": session.method,
        "login_at": session.login_at,
        "expires_at": session.cas_expires_at,
        "expiring": session.needs_renewal(now),
        "password_saved": state.credentials is not None,
    }


def _monitor(monitor: Monitor, state: State) -> dict[str, Any]:
    status = Status.UNREACHABLE if monitor.trouble else None
    if status is None and monitor.last_result:
        status = monitor.last_result.status
    return {
        "activity": monitor.activity,
        "status": status.value if status else "",
        "checked_at": state.last_check_at,
        "succeeded_at": state.last_success_at,
        "problem": monitor.trouble or state.last_error,
        "next_at": monitor.next_at,
        "active": monitor.config.monitor.is_active(monitor.now()),
        "active_hours": monitor.config.monitor.active_hours,
        "channels": len(monitor.notifier.channels),
        "desktop": "desktop" in monitor.notifier.channels,
        "undelivered": monitor.undelivered,
    }


def _picks(picker: Picker) -> dict[str, Any]:
    phase, problem = picker.phase, picker.problem
    try:
        picks = picker.store.load()
    except StateError as exc:  # 清单坏了，成绩还是要能看
        picks, phase = Picks(), "trouble"
        problem = f"清单读不出来，删掉 {picker.store.path} 可以重新开始。原因是{exc}"
    return {
        "on": picks.on,
        "interval": picks.interval,
        "min_interval": MIN_INTERVAL,
        "limit": picks.limit,
        "phase": phase,
        "problem": problem,
        "looked_at": picker.looked_at,
        "next_at": picker.next_at,
        "targets": [_target(target) for target in picks.targets],
        "events": [asdict(event) for event in reversed(picks.events)],
    }


def _target(target: Target) -> dict[str, Any]:
    return {
        **section(target.section),
        "status": target.status,
        "note": target.note,
        "at": target.at,
        "category": target.category.name,
        "closes": target.round.closes,
    }


def section(found: Section) -> dict[str, Any]:
    shown = {name: value for name, value in vars(found).items() if name != "row"}
    return {**shown, "free": found.free}


def _homework(reminder: Reminder) -> dict[str, Any]:
    try:
        items, problem = reminder.items(), ""
    except StateError as exc:
        path = reminder.store.path
        items, problem = [], f"作业读不出来，删掉 {path} 可以重新开始。原因是{exc}"
    shown = [
        {
            "id": item.id,
            "course": item.course,
            "what": item.what,
            "due": item.due,
            "done": item.done,
            "ahead": item.ahead,
            "retrying": bool(item.delivered) and not item.done,
        }
        for item in items
    ]
    return {"items": shown, "problem": problem}


def _grades(snapshot: Snapshot) -> dict[str, Any]:
    totals, terms, rows = summarize(snapshot.counted), snapshot.terms(), semesters(snapshot)
    order = [row["name"] for row in rows]
    courses = sorted(snapshot.courses, key=lambda course: order.index(course.semester))
    return {
        "student": snapshot.student.id,
        "gpa": snapshot.gpa,
        "gpa_credits": sum(term.gpa_credits for term in terms),
        "points": sum(term.points for term in terms),
        "average": totals.average,
        "credits": totals.credits,
        "rank": asdict(snapshot.rank) if snapshot.rank else None,
        "evaluation_pending": snapshot.evaluation_pending,
        "semesters": rows,
        "courses": [_course(course) for course in courses],
    }


def _course(course: Course) -> dict[str, Any]:
    return {
        **asdict(course),
        "failed": course.failed,
        "letter": letter(course.score),
        "term": short_name(course.semester),
    }


def _entry(entry: HistoryEntry, state: State) -> dict[str, Any]:
    courses = state.snapshot.courses if state.snapshot else ()
    # 撤回过的记录不换编号：同一门课可能还有别的记录，不能算到它头上
    courses += tuple(c.course for e in state.history for c in e.changes if c.kind == "removed")
    return {
        "at": entry.at,
        "unseen": entry.at > state.seen_at,
        "gpa_before": entry.gpa_before,
        "gpa_after": entry.gpa_after,
        "changes": [_change(change, courses) for change in entry.changes],
    }


def _change(change: Change, courses: tuple[Course, ...]) -> dict[str, Any]:
    course = _renumbered(change.course, courses)
    fields = [asdict(field) for field in change.fields]
    return {"kind": change.kind, "course": _course(course), "fields": fields}


def _renumbered(course: Course, courses: tuple[Course, ...]) -> Course:
    """动态里记的是当时的编号。重新录入后编号会变，换成现在的，页面才认得出是同一门课。"""
    if any(one.id == course.id for one in courses):
        return course
    now = next((one for one in courses if one.identity == course.identity), course)
    return replace(course, id=now.id)


def semesters(snapshot: Snapshot) -> list[dict[str, Any]]:
    """每学期一行，按时间先后；``cumulative`` 是到该学期为止的总绩点。

    绩点、均分和学分只包括算进总绩点的课，门数把别的课也算上：等成绩的人想知道一共还差几门。
    """
    terms = {term.name: term for term in snapshot.terms()}
    rows = []
    credits = points = 0.0
    for name in in_order([*terms, *(course.semester for course in snapshot.courses)]):
        term = terms.get(name, Term(name, (), 0, 0))
        courses = [course for course in snapshot.courses if course.semester == name]
        totals = summarize(term.courses)
        credits += term.gpa_credits
        points += term.points
        if not courses:
            continue
        rows.append(
            {
                "name": name,
                "short": short_name(name),
                "gpa": term.points / term.gpa_credits if term.gpa_credits else None,
                "cumulative": points / credits if credits else None,
                "average": totals.average,
                "credits": totals.credits,
                "courses": len(courses),
                "released": sum(course.released for course in courses),
            }
        )
    return rows
