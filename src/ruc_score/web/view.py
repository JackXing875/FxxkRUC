"""把保存的状态整理成页面要显示的样子。"""

from __future__ import annotations

import re
from dataclasses import asdict
from typing import Any

from ruc_score import __version__
from ruc_score.diff import Change
from ruc_score.grading import SCALE, letter, summarize
from ruc_score.models import Course, Snapshot
from ruc_score.monitor import Monitor, Status
from ruc_score.storage import HistoryEntry, State

HISTORY_SHOWN = 60


def build(monitor: Monitor, *, demo: bool) -> dict[str, Any]:
    state = monitor.store.load()
    return {
        "version": __version__,
        "demo": demo,
        "scale": SCALE,
        "account": _account(state),
        "monitor": _monitor(monitor, state),
        "grades": _grades(state.snapshot) if state.snapshot else None,
        "history": [_entry(e, state.seen_at) for e in reversed(state.history[-HISTORY_SHOWN:])],
    }


def _account(state: State) -> dict[str, Any] | None:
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
    totals, terms = summarize(snapshot.courses), snapshot.terms()
    return {
        "fetched_at": snapshot.fetched_at,
        "student": snapshot.student.id,
        "gpa": snapshot.gpa,
        "gpa_credits": sum(term.gpa_credits for term in terms),
        "points": sum(term.points for term in terms),
        "average": totals.average,
        "credits": totals.credits,
        "rank": asdict(snapshot.rank) if snapshot.rank else None,
        "evaluation_pending": snapshot.evaluation_pending,
        "semesters": semesters(snapshot),
        "courses": [_course(course) for course in snapshot.courses],
    }


def _course(course: Course) -> dict[str, Any]:
    return {**asdict(course), "letter": letter(course.score), "term": short_name(course.semester)}


def _entry(entry: HistoryEntry, seen_at: float) -> dict[str, Any]:
    return {
        "at": entry.at,
        "unseen": entry.at > seen_at,
        "gpa_before": entry.gpa_before,
        "gpa_after": entry.gpa_after,
        "changes": [_change(change) for change in entry.changes],
    }


def _change(change: Change) -> dict[str, Any]:
    fields = [asdict(field) for field in change.fields]
    return {"kind": change.kind, "course": _course(change.course), "fields": fields}


def semesters(snapshot: Snapshot) -> list[dict[str, Any]]:
    """每学期一行，按时间先后；``cumulative`` 是到该学期为止的总绩点。"""
    rows = []
    credits = points = 0.0
    for term in snapshot.terms():
        totals = summarize(term.courses)
        credits += term.gpa_credits
        points += term.points
        if not term.courses:
            continue
        rows.append(
            {
                "name": term.name,
                "short": short_name(term.name),
                "gpa": term.points / term.gpa_credits if term.gpa_credits else None,
                "cumulative": points / credits if credits else None,
                "average": totals.average,
                "credits": totals.credits,
                "courses": len(term.courses),
                "released": sum(course.released for course in term.courses),
            }
        )
    return rows


def short_name(semester: str) -> str:
    """``2025-2026学年秋季学期`` → ``25 秋``；春季和夏季学期属于后一个年份。"""
    match = re.match(r"\d\d(\d\d)-\d\d(\d\d)学年(.)", semester)
    if not match:
        return semester
    first, second, season = match.groups()
    return f"{first if season == '秋' else second} {season}"
