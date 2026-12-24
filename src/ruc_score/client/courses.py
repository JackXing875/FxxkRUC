"""选课中心：有哪几轮选课，每一类有哪些班、还剩多少名额，以及提交选课。

请求的内容和先后、能不能选的判断，都照着官网的页面写，见
``/Njw2017/student/student-choice-center/``。整理后的说明在 docs/api.md。
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, TypeVar

from ruc_score.client import jw as api
from ruc_score.client.jw import JwClient
from ruc_score.errors import ApiError, EnrollError, NetworkError
from ruc_score.models import CHINA

log = logging.getLogger(__name__)
T = TypeVar("T")

REGULAR = "16"
"""常规选课。重修、补修、数学分层改选各有各的页面，这里不支持。"""
WEEKDAYS = "一二三四五六日"

Verdict = Literal["full", "busy", "slow", "final", "unknown"]

_VERDICTS: dict[str, Verdict] = {
    "eywxt.save.xkrsDyPkrs.error": "full",
    "eywxt.save.stuLimit.error": "full",
    "eywxt.query.keyisnotExists.error": "busy",
    "eywxt.query.xkCacheCreate.error": "busy",
    "eywxt.save.xkCache.error": "busy",
    "HTTP_STATUS.409": "busy",
    "HTTP_STATUS.429": "slow",
    "security.httpstatu.401.3011": "busy",
}
# 没见过的错误码，按学校的说法来判断
_WORDING: tuple[tuple[str, Verdict], ...] = (
    (r"冲突|验证码", "final"),  # 要填验证码的话，只能本人来
    (r"频繁", "slow"),
    (r"人数|名额|容量", "full"),
    (r"未开始|未到|未开放|选课时间", "busy"),  # 刚开始的那一刻，两边的钟可能差几秒
    (r"学分|门数|范围|不符|不匹配|评教|注册|缴费|学籍|重复|已经?选|结束|关闭", "final"),
    (r"满", "full"),
    (r"稍[后候等]|繁忙|初始化|超时|正在", "busy"),
)

# 提交时照搬教学班里的这些字段：{提交的名字: 列表里的名字}，多数是一样的
_SAME = (
    "id", "kcbh", "kcmc_name", "ktmc_name", "xq_name", "zc", "jczy010id", "jczy007ids",
    "pyfa01201id", "kkdwbh", "kkdw_name", "kcxz_name", "tzdlb_name", "skfscode", "skfs_name",
    "yyBfb", "yyjf",
)  # fmt: skip
_COPIED = {name: name for name in _SAME} | {
    "jczy003id": "kkdwid",
    "kcxz": "kcxzcode",
    "kcdl": "kcdlcode",
    "kclb": "kclbcode",
    "khfs": "khfscode",
    "kkgl00401id": "xnkkgl00401id",
    "szkclb": "szkclbcode",
    "tzdlb": "tzdlbcode",
}


@dataclass(frozen=True)
class Round:
    """一轮选课。"""

    id: str
    scheme: str
    term: str
    name: str = ""
    stage: str = ""
    semester: str = ""
    opens: float | None = None
    closes: float | None = None
    hours: str = ""
    """每天几点到几点能选，例如 ``08:00-22:00``；空字符串表示全天。"""
    enterable: bool = True


@dataclass(frozen=True)
class Category:
    """官网左边那一栏里的一类课。"""

    name: str
    code: str
    sub: str = ""
    unit: str = ""
    mutual: str = ""
    """跨学科专业选修才有：``0`` 是双选认证，``1`` 是非双选认证。"""

    @property
    def key(self) -> str:
        return "/".join((self.code, self.sub, self.unit, self.mutual))


@dataclass(frozen=True)
class Section:
    """一个教学班。前面这些给人看，提交时用的是 ``row``，也就是学校给的原始数据。"""

    id: str
    course: str
    """课程的编号。同一门课开几个班，这个编号是一样的。"""
    name: str
    code: str = ""
    number: str = ""
    title: str = ""
    teacher: str = ""
    credit: float | None = None
    times: tuple[str, ...] = ()
    place: str = ""
    campus: str = ""
    capacity: int = 0
    taken: int = 0
    chosen: bool = False
    """这门课已经选过了，可能是这个班，也可能是别的班。"""
    clashing: bool = False
    row: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def free(self) -> int:
        return max(self.capacity - self.taken, 0)


@dataclass(frozen=True)
class Door:
    """进入一轮选课以后，学校给的规则。提交时要带上其中几项。"""

    round: Round
    rules: dict[str, Any] = field(repr=False)
    program: str = ""
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def immediate(self) -> bool:
        """有名额就能直接选上。否则是先报志愿，等这一轮结束再统一筛选。"""
        return _text(self.rules.get("xkcscode12")) in {"0", ""}

    @property
    def drop_only(self) -> bool:
        return _text(self.rules.get("xkcscode10")) == "3"


@dataclass(frozen=True)
class Listing:
    """一类课里的全部教学班。"""

    door: Door
    category: Category
    sections: tuple[Section, ...]
    checks_clashes: str = "1"
    families: tuple[tuple[str, ...], ...] = ()
    """要一起上的几个班（例如大班课和小班课），它们之间不算时间冲突。"""


class CourseCenter:
    def __init__(self, jw: JwClient) -> None:
        self._jw = jw

    # ---- 看 ----

    def rounds(self) -> list[Round]:
        data = self._jw.page(api.ROUNDS, {}, size=100, order_by="id")
        return _read("选课轮次", data, _rounds)

    def enter(self, round: Round) -> Door:
        query = {
            "jczy013id": round.term,
            "xkgl017id": round.scheme,
            "xkgl019id": round.id,
            "language": "zh",
        }
        return _read("选课规则", self._jw.call(api.ENTRANCE, query), lambda d: _door(d, round))

    def categories(self, round: Round) -> list[Category]:
        query = {"jczy013id": round.term, "xkgl017id": round.scheme, "id": round.id}
        return _read("课程类别", self._jw.call(api.CATEGORIES, query), _categories)

    def sections(self, door: Door, category: Category, *, fresh: bool = False) -> Listing:
        """``fresh`` 相当于官网上的「刷新已选人数」。"""
        custom: dict[str, Any] = {
            "jczy013id": door.round.term,
            "xkfl": [],
            "xklbbh": REGULAR,
            "xkgl017id": door.round.scheme,
            "xkgl019id": door.round.id,
            "bllsZyId": door.program,
            "kclbCodeMapper": category.code,
        }
        optional = {
            "xxklbcode": category.sub,
            "kkdwid": category.unit,
            "isSxrz": category.mutual,
            "isFresh": "1" if fresh else "",
        }
        custom |= {name: value for name, value in optional.items() if value}
        data = self._jw.page(api.SECTIONS, custom)
        return _read("教学班", data, lambda found: _listing(found, door, category))

    def has(self, round: Round, section: Section) -> bool:
        """这一轮的选课结果里有没有这个班。"""
        custom = {"xkgl017id": round.scheme, "xkgl019id": round.id, "jczy013id": round.term}
        data = self._jw.page(api.SELECTED, custom, size=500, order_by="id")
        rows: list[dict[str, Any]] = _read("选课结果", data, lambda found: [*found["kcCahe"]])
        return any(
            section.id in {_text(row.get("kkgl004id")), _text(row.get("id"))}
            or (_text(row.get("kcbh")), _text(row.get("kth"))) == (section.code, section.number)
            for row in rows
        )

    # ---- 选 ----

    def clash(self, listing: Listing, section: Section) -> str:
        """和课表上的哪门课时间冲突。不冲突，或者这一轮允许冲突，就是空字符串。"""
        if listing.checks_clashes != "1" or _text(listing.door.rules.get("xkcscode23")) != "0":
            return ""
        round = listing.door.round
        data = self._jw.call(api.TIMETABLE, {"xkgl019id": round.id, "jczy013id": round.term})
        family = next((ids for ids in listing.families if section.id in ids), ())
        for other in (data or {}).get("resList") or ():
            if _text(other.get("kkgl004id")) not in family and _overlaps(section, other):
                return _text(other.get("kc_name")) or "另一门课"
        return ""

    def remark(self, listing: Listing, section: Section) -> str:
        """选之前学校要提醒的话，本人同意了才能接着选。没有就是空字符串。"""
        order = self.order(listing, section)
        if not _bound(section):
            return _text((self._jw.call(api.REMARK, order) or {}).get("returnMsg"))
        if _text(listing.door.rules.get("xkcscode7")) != "0" or self._jw.call(
            api.COMPANIONS, order
        ):
            raise EnrollError("这门课要和实验课或小班课一起选，请到官网上选")
        return ""

    def select(self, listing: Listing, section: Section) -> None:
        """提交选课。学校没有接受时抛 :class:`ApiError`，原因用 :func:`verdict` 分辨。

        没有等到回复会抛 :class:`NetworkError`，这时不知道选上了没有，要用 :meth:`has` 去看。
        """
        self._jw.call(api.SELECT, self.order(listing, section), retry=False)

    @staticmethod
    def order(listing: Listing, section: Section) -> dict[str, Any]:
        """提交的内容，和在官网上点「选课」时一样。"""
        door, row = listing.door, section.row
        teachers = row.get("skls_name")
        order: dict[str, Any] = {
            **{name: row[source] for name, source in _COPIED.items() if source in row},
            **{
                name: door.rules[name]
                for name in ("xkcscode7", "xkcscode23", "xkfs_name")
                if name in door.rules
            },
            **door.extra,
            "xkfsid": door.rules.get("xkfscode"),
            "xkgl017id": door.rules.get("xkgl017id") or door.round.scheme,
            "xkgl019id": door.round.id,
            "jczy013id": door.round.term,
            "skls_name": {
                "jczy010id": row.get("jczy010id"),
                "jczy013id": door.round.term,
                "queryFlag": "2",
                "kkgl004id": row.get("id"),
                "name": teachers.split(",") if teachers else teachers,
            },
            "zxs": _as_text(row.get("zxs")),
            "zxf": _as_text(row.get("zxf")),
            "sksj": _sessions(row),
            "xkfl": [],
            "falb": "1",
            "xkzy": "",
            "trz": "",
            "xkcscode1": listing.checks_clashes,
            "sfglymkccode": False,
            "sfglctkccode": False,
            "xklbbh": REGULAR,
            "bllsZyId": door.program,
            "isSxrz": listing.category.mutual,
            "xxklbcode": listing.category.sub,
            "language": "zh",
        }
        if row.get("kclbMapper"):
            order["kclbMapper"] = row["kclbMapper"]
        if _bound(section):
            order |= {"jczy004id": "", "applytime": "1"}
        return order


def verdict(error: ApiError) -> Verdict:
    """学校为什么没接受：名额没了，暂时忙不过来，嫌太频繁，还是怎么试都没用。"""
    if error.code in _VERDICTS:
        return _VERDICTS[error.code]
    found = (kind for words, kind in _WORDING if re.search(words, error.reason))
    return next(found, "unknown")


# ---- 从学校的数据里取东西 ----


def _read(what: str, data: Any, parse: Callable[[Any], T]) -> T:
    """解析学校返回的数据。格式没见过的话，把字段名记进日志，内容不记。"""
    try:
        return parse(data)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        where = traceback.extract_tb(exc.__traceback__)[-1].lineno
        problem = f"{type(exc).__name__}，第 {where} 行"
        log.warning("看不懂学校返回的%s（%s），它的结构是 %s", what, problem, _outline(data))
        raise NetworkError(f"看不懂学校返回的{what}，可能需要更新 RUC-Score") from None


def _outline(data: Any, depth: int = 5) -> Any:
    if isinstance(data, dict) and depth:
        return {key: _outline(value, depth - 1) for key, value in [*data.items()][:60]}
    if isinstance(data, list) and depth:
        return [_outline(item, depth - 1) for item in data[:1]]
    return type(data).__name__


def _rounds(data: dict[str, Any]) -> list[Round]:
    return [
        Round(
            id=_text(row["id"]),
            scheme=_text(row["xkgl017id"]),
            term=_text(row["jczy013id"]),
            name=_text(row.get("hd_name")),
            stage=_text(row.get("xkfs_name")),
            semester=_text(row.get("xnxq_name")),
            opens=_moment(row.get("xkkssj")),
            closes=_moment(row.get("xkjssj")),
            hours=_hours(row.get("mtkssj"), row.get("mtjssj")),
            enterable=_text(row.get("isShow")) == "1",
        )
        for row in data["resRmd"]["items"] or ()
    ]


def _door(data: dict[str, Any], round: Round) -> Door:
    if REGULAR not in {_text(kind["xklbbh"]) for kind in data["showXklbList"]}:
        raise EnrollError("这一轮没有常规选课。重修、补修这几种，请到官网上选")
    programs = data.get("bllsList") or [{}]
    extra = {"isTqxd": data["isTqxd"]} if "isTqxd" in data else {}
    return Door(round, dict(data["xkkzMap"]), _text(programs[0].get("jczy005id")), extra)


def _categories(data: dict[str, Any]) -> list[Category]:
    groups = (data.get("xfyqMap") or data["xfyqNoXnxq"])["xkgl011011List"]
    regular = [group for group in groups if _text(group["xklbbh"]) == REGULAR]
    found: list[Category] = []
    for row in (row for group in regular for row in group["xkgl011021List"]):
        whole = Category(_text(row["kclb_name"]), _text(row["kclbcode"]))
        hidden = whole.code in {"154", "72"} and "2-2" not in _text(data.get("jczy016ids"))
        if _text(row.get("ms")) == "0" or _text(row.get("sfxkcode")) == "0" or hidden:
            continue
        found += _subdivided(whole, data) or [whole]
    return found


def _subdivided(whole: Category, data: dict[str, Any]) -> list[Category]:
    """官网上点开之后还分小类的，每一小类单独算一项。"""
    if whole.name == "跨学科专业选修":
        return [
            Category(f"{whole.name}：双选认证，{name}", whole.code, unit=code, mutual="0")
            for code, name in _pairs(data.get("sx_kkwdList"))
        ] + [
            Category(f"{whole.name}：非双选认证，{name}", whole.code, sub=code, mutual="1")
            for code, name in _pairs(data.get("fsx_xxklbList"))
        ]
    if whole.code in {"7", "107"}:
        return []
    return [
        Category(f"{whole.name}：{_text(row['xxklb_name'])}", whole.code, _text(row["xxklbcode"]))
        for row in (data.get("kclbMap") or {}).get(whole.code) or ()
    ]


def _pairs(items: Iterable[Any] | None) -> list[tuple[str, str]]:
    """``["12,哲学院", …]``。"""
    split = (_text(item).split(",") for item in items or ())
    return [(parts[0], parts[1]) for parts in split if len(parts) > 1]


def _listing(data: dict[str, Any], door: Door, category: Category) -> Listing:
    groups = data.get("subClaas") or {}
    return Listing(
        door=door,
        category=category,
        sections=tuple(_section(row) for row in data["showKclist"] or ()),
        checks_clashes=_text(data.get("sfjcxskbcode")),
        families=tuple(
            tuple(map(_text, ids))
            for ids in (groups.values() if isinstance(groups, dict) else groups)
        ),
    )


def _section(row: dict[str, Any]) -> Section:
    kind = _text(row.get("rdxbyq_name"))
    credit = _number(row.get("zxf"))
    pieces = _pieces(row)
    return Section(
        id=_text(row["id"]),
        course=_text(row.get("jczy010id") or row.get("kcbh")),
        name=_text(row["kcmc_name"]) + (f"（{kind}）" if kind else ""),
        code=_text(row.get("kcbh")),
        number=_text(row.get("kth")),
        title=_text(row.get("ktmc_name")),
        teacher="、".join(filter(None, _text(row.get("skls_name")).split(","))),
        credit=None if credit is None else float(credit),
        times=tuple(dict.fromkeys(map(_readable, _sessions(row)))),
        place="、".join(dict.fromkeys(piece[4] for piece in pieces if piece[4])),
        campus=_text(row.get("xq_name")),
        capacity=int(_number(row["xxrs"]) or 0),
        taken=int(_number(row["xkrs"]) or 0),
        chosen=_text(row.get("isyxqtkc")) == "1",
        clashing=bool(row.get("ctkc")),
        row=row,
    )


def _pieces(row: dict[str, Any]) -> list[list[str]]:
    """``kbinfo`` 里一次课一段，用 ``~`` 隔开；每段的各项用 ``@`` 隔开。"""
    pieces = [piece for piece in _text(row.get("kbinfo")).split("~") if piece]
    return [piece.split("@") + [""] * 7 for piece in pieces]


def _sessions(row: dict[str, Any]) -> list[dict[str, Any]]:
    """每次课是星期几、第几节、哪几周，写法和官网提交的一样。"""
    return [
        {
            "zc": weeks,
            "zcmx": detail,
            "kssj": _number(starts) if starts else "",
            "jssj": _number(ends) if ends else "",
            "xq": when[:1],
            "jc": when[1:],
            "name": f"{_weekday(when[:1])} {when[1:3]}-{when[-2:]}节 {weeks}周",
        }
        for weeks, detail, when, _, _, starts, ends, *_ in _pieces(row)
        if weeks and when[1:]
    ]


def _readable(session: dict[str, Any]) -> str:
    """「星期二 3-4 节，1-16 周」。"""
    first, last = session["jc"][:2].lstrip("0"), session["jc"][-2:].lstrip("0")
    periods = first if first == last else f"{first}-{last}"
    return f"{_weekday(session['xq'])} {periods} 节，{session['zc']} 周"


def _weekday(day: str) -> str:
    return f"星期{WEEKDAYS[int(day) - 1]}" if day in {*"1234567"} else ""


def _overlaps(section: Section, other: dict[str, Any]) -> bool:
    """官网页面上的判断：有共同的周次、同一天，而且时间有重叠。"""
    day = _text(other.get("pksj"))[:1]
    weeks = {*_text(other.get("pkzcmx")).split(",")} - {""}
    c, d = _number(other.get("idjkssj")), _number(other.get("idjjssj"))
    for one in _sessions(section.row):
        a, b = _number(one["kssj"]), _number(one["jssj"])
        if a is None or b is None or c is None or d is None:
            continue
        overlap = c <= a < d or c < b < d or a <= c < b or a < d < b
        if overlap and day in one["xq"] and weeks & {*one["zcmx"].split(",")}:
            return True
    return False


def _bound(section: Section) -> bool:
    """理论课带实验课、大班课带小班课，要几个班一起选。"""
    return bool(section.row.get("llsjbdh") or section.row.get("cfbs"))


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(value: Any) -> int | float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def _as_text(value: Any) -> str:
    """和页面上的 ``toString`` 一样：2.0 写成 2，没有或者是 0 就是空的。"""
    return str(value if isinstance(value, str) else _number(value) or "")


def _moment(value: Any) -> float | None:
    text = _text(value).replace("/", "-")
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=CHINA).timestamp()
        except ValueError:
            continue
    return None


def _hours(starts: Any, ends: Any) -> str:
    clock = r"(?:[01]?\d|2[0-3]):[0-5]\d|24:00"
    found = [re.match(clock, _text(value)) for value in (starts, ends)]
    times = [match[0].zfill(5) for match in found if match]
    return "-".join(times) if len(times) == 2 else ""
