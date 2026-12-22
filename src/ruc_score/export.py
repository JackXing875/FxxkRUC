"""导出成绩单。"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from ruc_score.grading import letter
from ruc_score.models import Snapshot


def to_json(snapshot: Snapshot) -> bytes:
    return json.dumps(snapshot.to_dict(), ensure_ascii=False, indent=2).encode()


def to_csv(snapshot: Snapshot) -> bytes:
    names = list(dict.fromkeys(name for c in snapshot.courses for name in c.items))
    rows: list[list[Any]] = [
        ["学期", "课程", "教师", "类别", "模块", "学分", *names, "最终成绩", "等级", "绩点", "标志"]
    ]
    for c in snapshot.courses:
        details = [c.items.get(name, "") for name in names]
        row = [c.semester, c.name, c.teacher, c.category, c.module, c.credit, *details]
        rows.append([*row, c.score, letter(c.score), c.point, c.flag])
    text = io.StringIO(newline="")
    csv.writer(text).writerows([_safe_cell(value) for value in row] for row in rows)
    return text.getvalue().encode("utf-8-sig")  # 带 BOM，Excel 才能认出是 UTF-8


def _safe_cell(value: Any) -> Any:
    """防止以 = + - @ 开头的文字被表格软件当成公式执行。"""
    if isinstance(value, str) and value[:1] in {"=", "+", "-", "@"}:
        return "'" + value
    return "" if value is None else value
