"""把登录态管理和查询包在一起：调用方只管要数据，续期和静默重登在内部完成。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, TypeVar

from ruc_score.client import jw as api
from ruc_score.client.cas import CAS_URL, JW_URL, CasClient
from ruc_score.client.courses import CourseCenter
from ruc_score.client.http import Http
from ruc_score.client.jw import JwClient
from ruc_score.client.timetable import Timetables
from ruc_score.errors import ApiError, LoginRequired, NetworkError, SessionExpired
from ruc_score.models import (
    DEFAULT_ITEMS,
    MAIN_PROGRAM,
    Rank,
    Snapshot,
    Student,
    parse_grades,
    parse_items,
)

log = logging.getLogger(__name__)
T = TypeVar("T")

RENEW_AFTER = 300
"""token 使用超过这么多秒就顺手续期。"""
RENEWAL_NOTICE = 24 * 3600
"""自动登录到期前多久提醒本人。"""


@dataclass
class Session:
    """可以落盘的登录态。"""

    cookies: list[dict[str, Any]] = field(default_factory=list)
    token: str = ""
    role: str = ""
    username: str = ""
    name: str = ""
    method: str = ""
    """人工登录的方式：wechat / password / token。"""
    login_at: float = 0.0
    """最近一次人工登录的时间。"""
    renewed_at: float = 0.0
    """最近一次续期或静默登录的时间。"""
    silent_at: float = 0.0
    """最近一次静默登录的时间；0 表示这次登录以来，教务 token 一直续得上，还没用到过。"""
    token_expires_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Session:
        return cls(**data)

    @property
    def cas_expires_at(self) -> float | None:
        """CAS 登录态的过期时间；会话级 cookie 没有明确期限，返回 ``None``。"""
        expires = [c["expires"] for c in self.cookies if "TGC" in c["name"] and c["expires"]]
        return float(max(expires)) if expires else None

    def needs_renewal(self, now: float) -> bool:
        """CAS 登录态快到期或者已经到期，而且用得着它。

        程序一直开着的话，教务 token 会不断续下去，用不到 CAS，也就不必打扰本人。
        关机或睡眠过就会断，之后全靠它。
        """
        expires = self.cas_expires_at
        return bool(self.silent_at and expires and expires - now <= RENEWAL_NOTICE)


class RucClient:
    def __init__(
        self,
        session: Session | None = None,
        *,
        cas_url: str = CAS_URL,
        jw_url: str = JW_URL,
        paths: dict[str, str] | None = None,
        items: dict[str, str] | None = None,
        clock: Callable[[], float] = time.time,
        http: Http | None = None,
    ) -> None:
        self.http = http or Http()
        self.session = session or Session()
        self.http.load_cookies(self.session.cookies)
        self.cas = CasClient(self.http, cas_url, jw_url)
        self.jw = JwClient(
            self.http, self.session.token, jw_url=jw_url, paths=paths, role=self.session.role
        )
        self.courses = CourseCenter(self.jw)
        self.timetables = Timetables(self.jw)
        self.items = dict(items or {})
        """分项成绩的编号与名称。"""
        self.on_renewal: Callable[[], None] = lambda: None
        """换了新 token，旧的可能马上就作废了，要赶紧存下来。"""
        self._clock = clock

    # ---- 登录态 ----

    def adopt(self, token: str, method: str) -> None:
        """人工登录成功后调用：验证 token，并记下这是谁。"""
        self.jw.token = token
        now = self._clock()
        self.session.method = method
        self.session.login_at = self.session.renewed_at = now
        self._identify()

    def signed_in(self, job: Callable[[], T], *, probe: bool = True) -> T:
        """登录好了再做一件事。做到一半 token 过期的话，重新登录，从头再做一遍。

        ``probe=False`` 时不先验证 token，省一次请求，适合隔几十秒就做一次的事。
        """
        for final in (False, True):
            self.ensure(probe=probe)
            try:
                return job()
            except SessionExpired:
                if final:
                    raise LoginRequired("登录后仍然无法查询，请重新登录") from None
                self.jw.token = ""
        raise AssertionError("unreachable")

    def ensure(self, *, probe: bool = True) -> None:
        """保证接下来的查询处于登录状态；需要本人介入时抛 :class:`LoginRequired`。"""
        if not self.jw.token and not self.session.cookies:
            raise LoginRequired("还没有登录")
        if self.jw.token:
            try:
                self._keep_alive(probe)
                return
            except SessionExpired:
                log.info("教务 token 已过期，尝试静默登录")
        self.jw.token = self.cas.exchange()
        self.session.renewed_at = self.session.silent_at = self._clock()
        self._identify()
        self.on_renewal()
        log.info("静默登录成功")

    def export(self) -> Session:
        self.session.cookies = self.http.dump_cookies()
        self.session.token = self.jw.token
        self.session.role = self.jw.role
        self.session.token_expires_at = self.jw.token_expires_at
        return self.session

    def _keep_alive(self, probe: bool) -> None:
        if self._clock() - self.session.renewed_at < RENEW_AFTER:
            if probe:
                self.jw.whoami()
            return
        try:
            self.jw.renew()
        except SessionExpired:
            raise
        except ApiError as exc:  # 续期接口异常不影响当前 token
            log.debug("续期失败：%s", exc)
            self.jw.whoami()
        else:
            self.session.renewed_at = self._clock()
            self.on_renewal()

    def _identify(self) -> None:
        me = self.jw.whoami()
        self.session.username, self.session.name = me["username"], me["name"]
        try:
            self.jw.select_student_role()
        except (ApiError, NetworkError) as exc:
            log.debug("获取角色失败，按默认角色继续：%s", exc)

    # ---- 查询 ----

    def fetch(self, *, rank: bool = True, minor: bool = False, graduate: bool = False) -> Snapshot:
        """抓取全部成绩。个人信息、排名这些附加内容拿不到时不影响结果。"""
        check = self.jw.call(api.EVALUATION_CHECK) or {}
        restricted = str(check.get("sfckcjcode")) != "1"
        custom: dict[str, Any] = {
            "pyfa007id": "1",
            "jczy013id": [],
            "fxjczy005id": "",
            "cjckflag": "xsdcjck",
        }
        if restricted:
            custom["kthList"] = check.get("kthList")
        rows = {MAIN_PROGRAM: self.jw.query(api.GRADES, custom) or []}
        if minor:
            rows |= self._minor(custom)
        if graduate:
            query = {"jczy013id": [], "type": "student"}
            rows["研究生课程"] = self.jw.query(api.GRADUATE_GRADES, query) or []
        self._learn_items([row for group in rows.values() for row in group])
        parsed = {name: parse_grades(group, self.items, name) for name, group in rows.items()}
        return Snapshot(
            fetched_at=self._clock(),
            student=self._optional(self._student, self._fallback_student()),
            courses=tuple(course for courses, _ in parsed.values() for course in courses),
            semesters=tuple(parsed[MAIN_PROGRAM][1]),
            rank=self._optional(self._rank, None) if rank else None,
            programs=tuple(rows),
            evaluation_pending=restricted,
        )

    def _learn_items(self, rows: list[dict[str, Any]]) -> None:
        """补全分项成绩的名称。

        名称一旦确定就不再改动：如果某次没查到就换成别的叫法，会被误当成成绩变动。
        """
        used = {
            key[4:]
            for row in rows
            for key, value in row.items()
            if key.startswith("cjxm") and key[4:].isdigit() and value not in (None, "")
        }
        if not self.items or used - self.items.keys():
            found = self._optional(lambda: parse_items(self.jw.call(api.SCORE_ITEMS)), {})
            self.items = {**DEFAULT_ITEMS, **found, **self.items}

    def _student(self) -> Student:
        info = (self.jw.call(api.PROFILE) or {}).get("xsInfo") or {}
        return Student(
            id=str(info.get("xh") or self.session.username),
            name=str(info.get("xs_name") or self.session.name),
            school=str(info.get("skdw_name") or ""),
            major=str(info.get("zychmz") or ""),
            grade=str(info.get("dqszj") or ""),
        )

    def _fallback_student(self) -> Student:
        return Student(id=self.session.username, name=self.session.name)

    def _rank(self) -> Rank | None:
        terms = [str(t["id"]) for t in self.jw.call(api.RANKING_TERMS) or []]
        if not terms:
            return None
        rows = self.jw.call(
            api.RANKING,
            {
                "jczy013id": ",".join(terms),
                "kclbcode": "",
                "jczy010id": [],
                "jczy013idList": [],  # 空列表表示全部学期
            },
        )
        if not rows:
            return None
        row = rows[0]
        gpa = row.get("pjxfjd")
        return Rank(
            major=str(row.get("pm") or ""),
            group=str(row.get("bjpm") or ""),
            gpa=float(gpa) if gpa not in (None, "") else None,
        )

    def _minor(self, custom: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """辅修、双学位等非主修方案的成绩，按方案类别分组。"""
        types = (self.jw.call(api.DICTIONARIES, {"JwPublicFalb": {}}) or {}).get("JwPublicFalb")
        if not types:  # 至少也有"主修"。当成没有辅修的话，这期间出的分就不会通知了
            raise NetworkError("没有查到辅修的培养方案，忽略这次结果")
        found: dict[str, list[dict[str, Any]]] = {}
        for kind in types:
            if str(kind["id"]) == "1":
                continue
            group = found.setdefault(str(kind["name"]), [])
            for program in self.jw.call(api.MINOR_PROGRAMS, {"pyfa007id": kind["id"]}) or []:
                query = {**custom, "pyfa007id": kind["id"], "fxjczy005id": program["id"]}
                group += self.jw.query(api.GRADES, query) or []
        return found

    def _optional(self, load: Callable[[], Any], default: Any) -> Any:
        """锦上添花的信息：接口没开放、字段变了都不该让查分失败。"""
        try:
            return load()
        except SessionExpired:
            raise
        except (ApiError, NetworkError, AttributeError, KeyError, TypeError, ValueError) as exc:
            log.debug("附加信息获取失败，已忽略：%r", exc)
            return default
