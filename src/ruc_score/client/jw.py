"""教务系统（jw.ruc.edu.cn，强智）的查询接口。

接口名、参数和请求头都来自官网前端 ``/Njw2017/student/course-score-search/``，
整理后的说明见 docs/api.md。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from ruc_score.client.cas import JW_URL
from ruc_score.client.crypto import encode_conditions, jwt_claims
from ruc_score.client.http import Http
from ruc_score.errors import ApiError, NetworkError, SessionConflict, SessionExpired

log = logging.getLogger(__name__)

_XSD = "jw.xsd.xsdInfo.controller.CjglKccjckController"

GRADES = f"XSMH0526_{_XSD}.findKccjList"
GRADUATE_GRADES = f"XSMH0526_{_XSD}.findYjsKccjList"
EVALUATION_CHECK = f"XSMH0526_{_XSD}.pjxtCheck"
MINOR_PROGRAMS = f"XSMH0526_{_XSD}.getStudentFxxwOrZy"
SCORE_ITEMS = "XSMH0526_jw.cjgl.cjglInfo.controller.CjglCjzkglController.findCjxmInfo"
PROFILE = "XSMH0526_jwPublic.controller.UserIndexController.findUserDetailNew"
RANKING = f"XSMH0527_{_XSD}.professionalRankingQuery"
RANKING_TERMS = f"XSMH0527_{_XSD}.getStudentJczy013"
ROLES = "ZYGL08_framework.security.controller.SysUserController.roleList"
PROGRAM_TYPES = "ZYGL08_com.qzdatasoft.jwPublic.controller.JwPublicController.findPublicDic"

# 前端启动时会下载一份 5 MB 的接口表来查地址。这里只内置用得到的几条，
# 接口地址变更（404）时再去下载整张表自行纠正。
PATHS = {
    GRADES: "/jwxtpt/v1/xsd/cjgl_xsxdsq/findKccjList",
    GRADUATE_GRADES: "/jwxtpt/v1/xsd/cjgl_xsxdsq/findYjsKccjList",
    EVALUATION_CHECK: "/jwxtpt/v1/xsd/cjgl_xsxdsq/pjxtCheck",
    MINOR_PROGRAMS: "/jwxtpt/v1/xsd/cjgl_xsxdsq/getStudentFxxwOrZy",
    SCORE_ITEMS: "/jwxtpt/v1/cjgl/cjglInfo_cjglCjkzInfo/findCjxmInfo",
    PROFILE: "/jwxtpt/v1/jczy/userIndex/findUserDetailNew",
    RANKING: "/jwxtpt/v1/xsd/cjgl_xsxdsq/professionalRankingQuery",
    RANKING_TERMS: "/jwxtpt/v1/xsd/cjgl_xsxdsq/getStudentJczy013",
    ROLES: "/sys/v1/sys/user/role/list",
    PROGRAM_TYPES: "/jwxtpt/v1/jczy/jwPublic_dic/findPublicDic",
}

_EXPIRED = {"401", "security.httpstatu.401.1006", "security.httpstatu.401.1005"}
_CONFLICT = {"security.httpstatu.401.1004", "security.httpstatu.401.3021"}
_MESSAGES = {
    "security.httpstatu.401.1006": "登录已过期",
    "security.httpstatu.401.1004": "账号已在别处登录",
    "security.httpstatu.401.3021": "在线终端数过多",
    "security.httpstatu.401.3011": "在线人数过多",
    "HTTP_STATUS.429": "网络繁忙，请稍后再试",
}


class JwClient:
    def __init__(
        self,
        http: Http,
        token: str = "",
        *,
        jw_url: str = JW_URL,
        paths: dict[str, str] | None = None,
        role: str = "",
    ) -> None:
        self.http = http
        self.token = token
        self.role = role
        self.jw_url = jw_url.rstrip("/")
        self.paths = {**PATHS, **(paths or {})}

    # ---- 会话 ----

    def whoami(self) -> dict[str, Any]:
        """确认 token 仍然有效，返回 ``{"username": 学号, "name": 姓名}``。"""
        data = self._send(
            "GET",
            "/secService/assert.json",
            params={
                "resourceCode": "resourceCode",
                "apiCode": "framework.sign.controller.SignController.asserts",
                "t": int(time.time() * 1000),
            },
        )
        user = data.get("userInfo") or {}
        return {"username": str(data.get("authcode") or ""), "name": user.get("userName") or ""}

    def renew(self) -> None:
        """换一个新 token。官网页面开着的时候就是靠这个接口保持登录的。"""
        data = self._send(
            "POST",
            "/secService/kaptcha/renew",
            params={"resourceCode": "resourceCode", "t": int(time.time() * 1000)},
            body={},
        )
        if isinstance(data, str) and data:
            self.token = data

    @property
    def token_expires_at(self) -> float | None:
        value = jwt_claims(self.token).get("exp")
        return float(value) if isinstance(value, int | float) else None

    def select_student_role(self) -> None:
        """有多重身份（例如同时是助教）的账号，要带上学生角色才能访问成绩接口。"""
        data = self.call(ROLES)
        roles = [r for r in (data or {}).get("roleCode") or [] if isinstance(r, dict)]
        student = next((r for r in roles if "学生" in str(r.get("name") or "")), None)
        checked = (data or {}).get("checked") or {}
        self.role = str((student or {}).get("code") or checked.get("roleCode") or "")

    # ---- 查询 ----

    def call(self, api: str, body: dict[str, Any] | None = None) -> Any:
        """按接口代号调用；代号的格式是 ``资源号_接口名``，与前端一致。"""
        resource, _, name = api.partition("_")
        params = {"resourceCode": resource, "apiCode": name}
        for attempt in range(2):
            path = "/resService" + self.paths[api]
            try:
                return self._send("POST", path, params=params, body=body or {})
            except _NotFound:
                if attempt or not self._relocate(api):
                    raise
        raise AssertionError("unreachable")

    def query(self, api: str, custom: dict[str, Any], order_by: str = "jczy013id") -> Any:
        """列表类查询，分页与条件的编码方式同前端的 ``query.queryJSON``。"""
        page = {
            "pageIndex": 1,
            "pageSize": 500,
            "orderBy": json.dumps([{"field": order_by, "sortType": "asc"}], separators=(",", ":")),
            "conditions": encode_conditions({"conditionGroup": [{"link": "and", "condition": []}]}),
        }
        data = self.call(api, {**custom, "page": page})
        return data.get("items") if isinstance(data, dict) else data

    def api_table(self) -> dict[str, str]:
        """下载官网的完整接口表。"""
        data = self._send(
            "GET",
            "/resService/data/api.json",
            params={
                "resourceCode": "resourceCode",
                "apiCode": "framework.security.controller.SysUserController.api",
            },
        )
        return {
            code: "/" + url.split("?")[0].lstrip("/").replace("{version}", "v1")
            for code, url in data.items()
        }

    def _relocate(self, api: str) -> bool:
        """接口地址变了：查官网的接口表，找到新地址就记下来。"""
        log.warning("接口地址已变更，正在从官网接口表重新查找")
        path = self.api_table().get(api)
        if not path or path == self.paths[api]:
            return False
        self.paths[api] = path
        return True

    def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any],
        body: dict[str, Any] | None = None,
    ) -> Any:
        response = self.http.request(
            method,
            self.jw_url + path,
            params=params,
            json=body,
            headers={
                "Accept": "application/json, text/plain, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": self.jw_url,
                "Referer": f"{self.jw_url}/Njw2017/index.html",
                "app": "PCWEB",
                "locale": "zh_CN",
                "userAgent": "",
                "userRoleCode": self.role,
                "TOKEN": self.token,
            },
        )
        if response.status_code == 404:
            raise _NotFound(f"教务系统接口不存在：{path}")
        try:
            payload = response.json()
        except ValueError:
            raise NetworkError(
                f"教务系统没有返回数据（HTTP {response.status_code}），可能正在维护"
            ) from None
        code = str(payload.get("errorCode"))
        if code == "success":
            return payload.get("data")
        message = _MESSAGES.get(code) or payload.get("errorMessage") or "未知错误"
        if code in _EXPIRED or response.status_code == 401:
            raise SessionExpired(code, message)
        if code in _CONFLICT:
            raise SessionConflict(code, message)
        raise ApiError(code, message)


class _NotFound(NetworkError):
    pass
