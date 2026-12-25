"""把事件写成通知。每条通知同时生成纯文本、Markdown 和 HTML 三个版本。"""

from __future__ import annotations

from datetime import datetime
from functools import lru_cache
from typing import Any

from jinja2 import Environment, PackageLoader

from ruc_score.client import campus
from ruc_score.client.courses import WEEKDAYS, Section
from ruc_score.diff import Change, FieldChange
from ruc_score.grading import format_point, letter
from ruc_score.homework import HOUR, Homework
from ruc_score.models import CHINA, Course, Snapshot, short_name
from ruc_score.notify import Compose, Message

SCORE_PAGE = "https://jw.ruc.edu.cn/Njw2017/index.html#/student/course-score-search/"
COURSE_PAGE = "https://jw.ruc.edu.cn/Njw2017/index.html#/student/student-choice-center/"


def grades_changed(changes: list[Change], before: Snapshot, after: Snapshot) -> Compose:
    def compose(detail: str) -> Message:
        title = _headline(changes, detail)
        if detail == "minimal":
            return _message(title, ["登录教务系统查看详情。"], url=SCORE_PAGE, urgent=True)
        full = detail == "full"
        lines = [line for change in changes for line in describe_change(change, full)]
        facts = _facts(before, after) if full else []
        return _message(
            title,
            lines + ([""] + [f"{label}：{value}" for label, value in facts] if facts else []),
            url=SCORE_PAGE,
            urgent=True,
            changes=[_change_view(change, full) for change in changes],
            facts=facts,
        )

    return compose


def monitoring_started(snapshot: Snapshot) -> Compose:
    def compose(detail: str) -> Message:
        released = sum(course.released for course in snapshot.courses)
        lines = [
            f"已记录现有的 {released} 门课程成绩，之后有变动会第一时间通知你。"
            if released
            else "现在还没有出分的课，一出分就通知你。"
        ]
        facts = [("总绩点", f"{snapshot.gpa:.2f}")] if detail == "full" and snapshot.gpa else []
        return _message("成绩监控已开始运行", lines, facts=facts)

    return compose


def login_needed(link: str, image: bytes, limit: str, refused: str = "") -> Compose:
    """``limit`` 说明多久之内有效；``refused`` 是刚才那次没能登录的原因。"""
    lines = [
        refused or "教务系统的登录已过期，暂时不能查分和选课。",
        f"在微信里打开下面的链接，点「登录」就能接着用。{limit}",
        link,
        "如果不是在微信里看到这条消息，把链接发给「文件传输助手」再点开。",
    ]
    markdown = "\n\n".join([lines[0], lines[1], f"[点这里登录]({link})", lines[3]])
    return lambda _: _message(
        "需要重新登录教务系统",
        lines,
        markdown=markdown,
        url=link,
        urgent=True,
        image=image,
    )


def login_expiring(until: float, how: str) -> Compose:
    at = datetime.fromtimestamp(until, CHINA)
    return lambda _: _message(
        "教务系统的登录快到期了",
        [
            f"自动登录 {at.month}月{at.day}日 {at:%H:%M} 到期，"
            "之后程序停得久了，比如睡眠、关机，就要重新登录。",
            how,
        ],
    )


def login_expired_hint(how: str) -> Compose:
    return lambda _: _message(
        "需要重新登录教务系统",
        ["教务系统的登录已过期，暂时不能查分和选课。", how],
        urgent=True,
    )


def evaluation_pending() -> Compose:
    return lambda _: _message(
        "有课程还没有评教",
        ["教务系统会隐藏未评教课程的成绩。完成评教之后，这些成绩才会显示出来。"],
        url=SCORE_PAGE,
    )


def outage(reason: str, failures: int) -> Compose:
    return lambda _: _message(
        "暂时查不了成绩",
        [f"已连续 {failures} 次查询失败：{reason}", "会继续自动重试，恢复后照常提醒，无需处理。"],
    )


def monitoring_broken(reason: str, how: str) -> Compose:
    return lambda _: _message(
        "成绩监控出错了",
        [
            f"程序连续几次出错：{reason}",
            f"它会继续重试。请{how}，看看是哪里的问题。",
        ],
    )


# ---- 自动选课 ----


def seat_taken(section: Section, notes: list[str]) -> Compose:
    return _picking(f"选上了：{section.name}", [*_about(section), *notes])


def seat_blocked(section: Section, hurdle: str) -> Compose:
    title = f"有名额，但没有替你选：{section.name}"
    return _picking(title, [*_about(section), f"剩 {section.free} 个名额。{hurdle}。"])


def pick_stopped(section: Section, reason: str) -> Compose:
    return _picking(f"不再等名额了：{section.name}", [*_about(section), f"{reason}。"])


def picking_over(won: list[str], missed: list[str]) -> Compose:
    lines = [f"选上了：{'、'.join(won)}。" if won else "", f"没等到：{'、'.join(missed)}。"]
    return _picking("这一轮选课结束了", [line for line in lines if line])


def picking_stuck(reason: str) -> Compose:
    lines = [f"已经十分钟没能查到名额：{reason}", "还在继续试。着急的话，先到官网上看看。"]
    return _picking("自动选课暂时停了", lines)


def _picking(title: str, lines: list[str]) -> Compose:
    def compose(detail: str) -> Message:
        if detail == "minimal":
            return _message(
                "自动选课有新消息", ["打开面板查看详情。"], url=COURSE_PAGE, urgent=True
            )
        return _message(title, lines, url=COURSE_PAGE, urgent=True)

    return compose


def _about(section: Section) -> list[str]:
    about = "，".join(filter(None, [section.title, section.teacher, *section.times]))
    return [f"{about}。"] if about else []


# ---- 作业 ----


def homework_due(items: list[Homework], now: float) -> Compose:
    """``items`` 里先截止的在前。"""
    first = items[0]
    title = f"还有 {_time_left(first.due - now)}截止：{first.course}"
    if len(items) > 1:
        title = f"有 {len(items)} 项作业快截止了"
    urgent = first.due - now <= HOUR

    def compose(detail: str) -> Message:
        if detail == "minimal":
            return _message("有作业快截止了", ["打开面板查看详情。"], urgent=urgent)
        lines = []
        for item in items:
            parts = [item.course if len(items) > 1 else "", item.what if detail == "full" else ""]
            about = "，".join(filter(None, [*parts, _date(item.due)]))
            if len(items) > 1:
                lines.append(f"· {about} 截止，还有 {_time_left(item.due - now)}")
            else:
                lines.append(f"{about} 截止。")
        return _message(title, lines, urgent=urgent)

    return compose


def _date(at: float) -> str:
    """``12月28日（周一）23:59``"""
    day = datetime.fromtimestamp(at, CHINA)
    return f"{day.month}月{day.day}日（周{WEEKDAYS[day.weekday()]}）{day:%H:%M}"


def _time_left(seconds: float) -> str:
    """「1 天」「5 小时」「1 小时 20 分钟」。发得晚了几分钟的，也还是说「1 天」。"""
    minutes = max(round(seconds / 60), 1)
    if minutes > 23.5 * 60:
        return "1 天"
    hours, rest = divmod(minutes, 60)
    parts = [f"{hours} 小时" if hours else "", f"{rest} 分钟" if rest else ""]
    return " ".join(part for part in parts if part)


# ---- 校园网 ----


def traffic_low(usage: campus.Usage, limit: float) -> Compose:
    left = f"还剩 {campus.size(usage.left)}" if usage.left else "用完了"
    lines = [
        "，".join(filter(None, [f"可用流量少于你设的 {limit:g} GB 了", usage.paid])) + "。",
        f"{usage.spent}。",
        f"套餐是「{usage.plan}」。" if usage.plan else "",
    ]
    return lambda _: _message(
        f"校园网流量{left}",
        [line for line in lines if line],
        url=campus.PAGE,
        action="打开校园网的自助页面",
    )


# ---- 测试 ----


def moved_in() -> Compose:
    lines = ["查分和选课搬到服务器上了，以后从那里发通知。电脑关着也会接着查。"]
    return lambda _: _message("已经在服务器上运行", lines)


def test_message() -> Compose:
    now = datetime.now(CHINA).strftime("%m-%d %H:%M")
    return lambda _: _message("测试通知", [f"收到这条消息，说明通知渠道配置正确。（{now}）"])


# ---- 内容 ----


def _headline(changes: list[Change], detail: str) -> str:
    if detail == "minimal":
        return "有新的成绩动态"
    released = [c for c in changes if c.kind == "new" and c.course.score]
    parts = [c for c in changes if _only_items(c)]
    first = changes[0]
    if all(_withdrawn(change) for change in changes):
        title = "成绩被撤回"
    elif len(released) + len(parts) == len(changes):
        title = "出分了" if released else "分项成绩已公布"
        first = (released or parts)[0]
    else:
        title = "成绩有变动" if len(changes) == 1 else "成绩更新"
    if len(changes) > 1:
        return f"{title}：{first.course.name} 等 {len(changes)} 门"
    score = f" {first.course.score}" if released and detail == "full" else ""
    return f"{title}：{first.course.name}{score}"


def _withdrawn(change: Change) -> bool:
    """整门课没了，或者课还在、最终成绩被清空了。"""
    return change.kind == "removed" or any(
        field.label == "最终成绩" and not field.new for field in change.fields
    )


def _only_items(change: Change) -> bool:
    """总评还没出，只多了几项平时、期末这样的分数。"""
    course = change.course
    return (
        change.kind != "removed"
        and not course.score
        and all(field.label in course.items and not field.old for field in change.fields)
    )


def describe_change(change: Change, full: bool = True) -> list[str]:
    """把一条变动写成一两行文字。"""
    course = change.course
    if not full:
        return [f"· {course.name}"]
    if change.kind == "removed":
        before = f"，原来是 {course.score}" if course.score else ""
        return [f"· {course.name}：成绩被撤回{before}"]
    if change.kind == "changed":
        return [f"· {course.name}：{'，'.join(map(_edit, change.fields))}"]
    lines = [f"· {course.name}：{_score_text(course)}"]
    if course.items:
        lines.append("  " + "，".join(f"{name} {value}" for name, value in course.items.items()))
    return lines


def _edit(field: FieldChange) -> str:
    now = field.new or "无"
    return f"{field.label} {field.old} → {now}" if field.old else f"{field.label} {now}"


def _score_text(course: Course) -> str:
    if not course.score:
        return "总评未公布"
    notes = _score_notes(course)
    return course.score + (f"（{'，'.join(notes)}）" if notes else "")


def _score_notes(course: Course) -> list[str]:
    """分数旁边要说的：等级、绩点、学分，还有重修、缓考这样的标志。"""
    if not course.score:
        return []
    notes = [letter(course.score)]
    if course.point is not None:
        notes.append(f"绩点 {format_point(course.point)}")
    if course.credit:
        notes.append(f"{course.credit:g} 学分")
    if course.flag and course.flag not in {"正常", "初修"}:
        notes.append(course.flag)
    return [note for note in notes if note]


def _facts(before: Snapshot, after: Snapshot) -> list[tuple[str, str]]:
    facts = []
    if after.gpa is not None:
        old = f"{before.gpa:.3f}" if before.gpa is not None else ""
        new = f"{after.gpa:.3f}"
        facts.append(("总绩点", f"{old} → {new}" if old and old != new else new))
    if after.rank and after.rank.major:
        old = before.rank.major if before.rank else ""
        new = after.rank.major
        facts.append(("专业排名", f"{old} → {new}" if old and old != new else new))
    return facts


def _change_view(change: Change, full: bool) -> dict[str, Any]:
    course = change.course
    meta = [short_name(course.semester), course.teacher]
    if full:
        meta = [*_score_notes(course), *meta]
    return {
        "kind": change.kind,
        "name": course.name,
        "meta": "，".join(filter(None, meta)),
        "score": course.score if full else "",
        "failed": course.failed,
        "items": list(course.items.items()) if full else [],
        "fields": list(change.fields) if full and change.kind == "changed" else [],
    }


# ---- 排版 ----


def _message(
    title: str,
    lines: list[str],
    *,
    markdown: str = "",
    url: str = "",
    urgent: bool = False,
    action: str = "打开教务系统",
    image: bytes = b"",
    changes: list[dict[str, Any]] | None = None,
    facts: list[tuple[str, str]] | None = None,
) -> Message:
    plain = [line.replace("`", "") for line in lines]  # 命令两边的反引号只有 Markdown 认得
    return Message(
        title=title,
        text="\n".join(plain),
        markdown=markdown or "\n\n".join(line for line in lines if line),
        html=_template().render(
            title=title,
            lines=[] if changes else [line for line in plain if line != url],
            changes=changes or [],
            facts=facts or [],
            url=url,
            action="在微信中确认登录" if image else action,
            has_qrcode=bool(image),
            sent_at=datetime.now(CHINA).strftime("%Y-%m-%d %H:%M"),
        ),
        url=url,
        urgent=urgent,
        image=image,
    )


@lru_cache(maxsize=1)
def _template() -> Any:
    env = Environment(loader=PackageLoader("ruc_score", "templates"), autoescape=True)
    return env.get_template("message.html")
