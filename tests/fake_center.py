"""假的选课中心，装在 :class:`fake_ruc.FakeRuc` 里。请求和字段照着官网的页面写。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ruc_score.models import CHINA

FULL = "eywxt.save.xkrsDyPkrs.error"
CLASH = "eywxt.save.kbCt.error"


class Refused(Exception):
    """教务系统返回业务错误码。"""

    def __init__(self, code: str, *params: str, message: str = "") -> None:
        super().__init__(code)
        self.code, self.params, self.message = code, params, message


def moment(at: float) -> str:
    return datetime.fromtimestamp(at, CHINA).strftime("%Y-%m-%d %H:%M:%S")


def section(name: str, **extra: Any) -> dict[str, Any]:
    """列表里的一个教学班，默认是满的。"""
    row = {
        "id": f"K-{name}",
        "jczy010id": f"C-{name}",
        "kcbh": f"NO-{name}",
        "kth": "001",
        "kcmc_name": name,
        "ktmc_name": f"{name}01班",
        "rdxbyq_name": None,
        "skls_name": "沈怀瑾,陆鸣",
        "zxf": 2.0,
        "zxs": 32,
        "xxrs": 60,
        "xkrs": 60,
        "xktgrs": 0,
        "kkdw_name": "历史学院",
        "kkdwbh": "08",
        "kkdwid": "U8",
        "xq_name": "中关村校区",
        "kbinfo": "1-16@1,2,3@20304@@教二2304@1000@1130@1@中关村校区",
        "kclbcode": "12",
        "kcxz_name": "必修",
        "kcxzcode": "1",
        "tzdlb_name": None,
        "isyxqtkc": "0",
        "isymkc": "1",
        "ctkc": None,
        "llsjbdh": None,
        "cfbs": None,
    }
    return {**row, **extra}


@dataclass
class FakeCenter:
    opens: float = 0
    closes: float = 4e9
    hours: tuple[str, str] = ("", "")
    listed: bool = True
    """这一轮还在不在列表里。"""
    rules: dict[str, Any] = field(default_factory=dict)
    kinds: list[str] = field(default_factory=lambda: ["16", "17"])
    menu: dict[str, Any] = field(
        default_factory=lambda: {
            "xfyqMap": {
                "xkgl011011List": [
                    {
                        "xklbbh": "16",
                        "xkgl011021List": [
                            {"kclbcode": "12", "kclb_name": "专业选修课", "ms": 3, "sfxkcode": "1"},
                            {"kclbcode": "15", "kclb_name": "通识课", "ms": 2, "sfxkcode": "1"},
                        ],
                    }
                ]
            },
            "jczy016ids": "2-2",
            "kclbMap": {},
        }
    )
    rows: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {"12": [], "15": []})
    """{类别: 教学班}"""
    families: dict[str, list[str]] = field(default_factory=dict)
    timetable: list[dict[str, Any]] = field(default_factory=list)
    results: list[dict[str, Any]] = field(default_factory=list)
    remark: str = ""
    companions: list[dict[str, Any]] = field(default_factory=list)
    refusals: list[Refused] = field(default_factory=list)
    """接下来几次提交，各因为什么被拒绝。"""
    swallow: list[str] = field(default_factory=list)
    """接下来几次提交不回复：``done`` 其实办成了，``lost`` 没有办。"""
    orders: list[dict[str, Any]] = field(default_factory=list)
    """收到的提交。"""
    entered: set[str] = field(default_factory=set)
    """进入过选课的 token。没进入就查，学校不认。"""

    def free(self, name: str, seats: int = 1) -> None:
        """空出名额。"""
        row = self.find(f"K-{name}")
        row["xkrs"] = row["xxrs"] - seats

    def find(self, section_id: str) -> dict[str, Any]:
        return next(row for rows in self.rows.values() for row in rows if row["id"] == section_id)

    def enroll(self, section_id: str) -> None:
        row = self.find(section_id)
        row["xkrs"] += 1
        self.results.append({"id": f"R{len(self.results)}", "kcbh": row["kcbh"], "kth": row["kth"]})
        for rows in self.rows.values():
            for other in rows:
                if other["jczy010id"] == row["jczy010id"]:
                    other["isyxqtkc"] = "1"

    @property
    def submitted(self) -> list[str]:
        return [order["kcmc_name"] for order in self.orders]

    def answer(self, name: str, body: dict[str, Any], token: str) -> Any:
        if name == "findXsxkjdList":
            return {"resRmd": {"items": [self._round()] if self.listed else [], "rowCount": 1}}
        if name == "findZxxkByEntry":
            self.entered.add(token)
            return self._door()
        if token not in self.entered:
            raise Refused("eywxt.query.keyisnotExists.error")
        if name == "findXsxkjdByOne":
            return self.menu
        if name == "findKcInfoByflByRmdx":
            rows = [dict(row) for row in self.rows[body["kclbCodeMapper"]]]
            return {"showKclist": rows, "sfjcxskbcode": "1", "subClaas": self.families}
        if name == "getUserKb":
            return {"resList": self.timetable}
        if name == "findLlsjXkByRmdx":
            return self.companions
        if name == "findZxKcByXxkc":
            return {"returnMsg": self.remark or None}
        if name == "findXkResList":
            return {"kcCahe": self.results, "noPassKcCache": []}
        assert name == "saveStuXkByRmdx", name
        return self._save(body)

    def _save(self, order: dict[str, Any]) -> None:
        self.orders.append(order)
        if self.refusals:
            raise self.refusals.pop(0)
        lost = self.swallow.pop(0) if self.swallow else ""
        row = self.find(order["id"])
        if lost != "lost":
            if row["isyxqtkc"] == "1":
                raise Refused("eywxt.query.stuExists.error")
            if row["xkrs"] >= row["xxrs"]:
                raise Refused(FULL)
            self.enroll(order["id"])
        if lost:
            raise ConnectionError

    def _round(self) -> dict[str, Any]:
        return {
            "id": "R1",
            "jczy013id": "2026-2027-2",
            "xkgl017id": "P1",
            "xnxq_name": "2026-2027学年春季学期",
            "hd_name": "本科生选课",
            "xkkssj": moment(self.opens),
            "xkjssj": moment(self.closes),
            "mtkssj": self.hours[0] or None,
            "mtjssj": self.hours[1] or None,
            "xkfs_name": "先到先得",
            "isShow": "1",
        }

    def _door(self) -> dict[str, Any]:
        rules = {
            "xkcscode7": "0",
            "xkcscode10": "1",
            "xkcscode12": "0",
            "xkcscode23": "0",
            "xkfs_name": "先到先得",
            "xkfscode": "3",
            "xkgl017id": "P1",
        }
        return {
            "xkkzMap": {**rules, **self.rules},
            "showXklbList": [{"xklbbh": kind, "xklb_name": "选课"} for kind in self.kinds],
            "bllsList": [{"jczy005id": "Z1", "name": "历史学"}],
            "isTqxd": "0",
        }
