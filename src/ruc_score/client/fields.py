"""从教务系统返回的数据里取东西。

学校的字段可能是空的、数字写成了文字，也可能哪天换了格式，所以每一项都从这里取。
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Callable
from datetime import datetime
from typing import Any, TypeVar

from ruc_score.errors import NetworkError
from ruc_score.models import CHINA

log = logging.getLogger(__name__)
T = TypeVar("T")


def read(what: str, data: Any, parse: Callable[[Any], T]) -> T:
    """解析学校返回的数据。格式没见过的话，把字段名记进日志，内容不记。"""
    try:
        return parse(data)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        where = traceback.extract_tb(exc.__traceback__)[-1].lineno
        problem = f"{type(exc).__name__}，第 {where} 行"
        log.warning("看不懂学校返回的%s（%s），它的结构是 %s", what, problem, outline(data))
        raise NetworkError(f"看不懂学校返回的{what}，可能需要更新 RUC-Score") from None


def outline(data: Any, depth: int = 5) -> Any:
    if isinstance(data, dict) and depth:
        return {key: outline(value, depth - 1) for key, value in [*data.items()][:60]}
    if isinstance(data, list) and depth:
        return [outline(item, depth - 1) for item in data[:1]]
    return type(data).__name__


def text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def number(value: Any) -> int | float | None:
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    return int(found) if found.is_integer() else found


def moment(value: Any) -> float | None:
    written = text(value).replace("/", "-")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(written, pattern).replace(tzinfo=CHINA).timestamp()
        except ValueError:
            continue
    return None


def date(value: Any) -> str:
    """日期，写成 ``2026-09-07``。带时区的，还有从 1970 年起的毫秒数，都换算成北京时间。"""
    written = text(value).replace("/", "-")
    if re.fullmatch(r"\d{10}", written):
        return datetime.fromtimestamp(int(written), CHINA).strftime("%Y-%m-%d")
    if re.fullmatch(r"\d{12,13}", written):
        return datetime.fromtimestamp(int(written) / 1000, CHINA).strftime("%Y-%m-%d")
    for pattern in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(written, pattern).astimezone(CHINA).strftime("%Y-%m-%d")
        except ValueError:
            continue
    digits = re.match(r"(\d{4})-?(\d\d?)-?(\d\d?)(?!\d)", written)
    if not digits:
        raise ValueError("不是日期")
    year, month, day = map(int, digits.groups())
    return datetime(year, month, day, tzinfo=CHINA).strftime("%Y-%m-%d")
