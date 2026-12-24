"""把保存的状态整理成页面要显示的样子。"""

from __future__ import annotations

from dataclasses import asdict, replace
from typing import Any

from ruc_score import __version__
from ruc_score.diff import Change
from ruc_score.grading import SCALE, letter, summarize
from ruc_score.models import Course, Snapshot, Term, in_order, short_name
from ruc_score.monitor import Monitor, Status
from ruc_score.storage import HistoryEntry, State

HISTORY_SHOWN = 60


def build(monitor: Monitor, *, demo: bool, autostart: bool | None = None) -> dict[str, Any]:
    """``autostart`` 是桌面版开机时会不会自动启动，网页版没有这一项。"""
    state = monitor.store.load()
    return {
        "version": __version__,
        "demo": demo,
        "autostart": autostart,
        "scale": SCALE,
        "account": _account(state, monitor.now()),
        "monitor": _monitor(monitor, state),
        "grades": _grades(state.snapshot) if state.snapshot else None,
        "history": [_entry(entry, state) for entry in reversed(state.history[-HISTORY_SHOWN:])],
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
        "undelivered": monitor.undelivered,
    }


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
