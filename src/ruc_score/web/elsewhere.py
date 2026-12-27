"""查分和选课在服务器上运行时，把页面上的操作转给那边的面板。

只转表里列出来的这些，地址也用表里的，不用请求里带来的。那边的回答只取数据，自己重新包装：
服务器万一被别人控制了，也不能借它在这台电脑的页面里运行脚本。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from flask import Request, Response, jsonify

from ruc_score.errors import ServerError
from ruc_score.export import to_csv, to_json
from ruc_score.models import Snapshot

if TYPE_CHECKING:
    from ruc_score.remote.server import Server

QUICK = 20.0
SLOW = 150.0
"""要等学校的网站回应的，最慢要这么久。"""

EXPORT = "/api/export.json"
TIMETABLE = "/api/timetable"

RELAYED: dict[tuple[str, str], float] = {
    ("POST", "/api/check"): QUICK,
    ("POST", "/api/mobile/manage"): QUICK,
    ("POST", "/api/seen"): QUICK,
    ("GET", EXPORT): QUICK,
    ("GET", "/api/export.csv"): QUICK,
    ("GET", "/api/courses/rounds"): SLOW,
    ("GET", "/api/courses/categories"): SLOW,
    ("GET", "/api/courses/sections"): SLOW,
    ("POST", "/api/picks"): SLOW,
    ("PUT", "/api/picks"): QUICK,
    ("DELETE", "/api/picks"): QUICK,
    ("POST", "/api/picks/again"): QUICK,
    ("POST", "/api/picks/now"): QUICK,
    ("GET", TIMETABLE): QUICK,
    ("POST", TIMETABLE): SLOW,
    ("POST", "/api/homework"): QUICK,
    ("PUT", "/api/homework"): QUICK,
    ("DELETE", "/api/homework"): QUICK,
    ("POST", "/api/login/wechat"): SLOW,
    ("GET", "/api/login/wechat"): SLOW,
    ("POST", "/api/login/password/start"): SLOW,
    ("POST", "/api/login/captcha"): SLOW,
    ("POST", "/api/login/password"): SLOW,
    ("POST", "/api/login/saved"): SLOW,
    ("DELETE", "/api/login/saved"): QUICK,
    ("POST", "/api/logout"): QUICK,
    ("GET", "/api/settings"): QUICK,
    ("PUT", "/api/settings"): QUICK,
    ("POST", "/api/notify/test"): 60.0,
}
ASKED = ("round", "category", "semester")
"""地址后面可以带的。"""
HERE = (
    "/api/app/",
    "/api/auth",
    "/api/campus",
    "/api/doctor",
    "/api/mobile/logout",
    "/api/mobile/push",  # 只在手机入口接受当前设备的订阅
    "/api/mobile/receipt",  # 回执和订阅一样，必须由同一手机会话提交
    "/api/mobile/traffic",  # 只能由校内电脑的流量监控经 SSH 发送
    "/api/mobile/https",  # 临时管理员凭据不转给托管面板
    "/api/panel",
    "/api/quit",
    "/api/server",
    "/api/state",
    "/api/update",
)
"""由这台电脑上的程序自己回答的。"""


def relay(server: Server, request: Request) -> Response | tuple[Response, int] | None:
    """返回那边的回答；要由这台电脑自己回答的，返回 ``None``。"""
    path = request.path
    if not path.startswith("/api/") or path.startswith(HERE):
        return None
    found = next((item for item in RELAYED.items() if item[0] == (request.method, path)), None)
    if found is None:
        return jsonify(error="没有这个地址", code=""), 404
    (method, target), timeout = found
    kind = target.partition("/api/export.")[2]
    kept = kind or (method, target) == ("GET", TIMETABLE)
    if kept and not server.reachable:
        return None  # 页面上显示的是这台电脑留的底，导出的和课表也用它
    asked = {name: request.args[name] for name in ASKED if name in request.args}
    body = json.dumps(request.get_json(silent=True)).encode() if method != "GET" else b""
    if asked:
        target += f"?{urlencode(asked)}"
    reply = server.relay(method, EXPORT if kind else target, body, timeout=timeout)
    try:
        data: Any = json.loads(reply.body)
        if kind and reply.status == 200:
            snapshot = Snapshot.from_dict(data)
            return attachment(to_csv(snapshot) if kind == "csv" else to_json(snapshot), kind)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ServerError("看不懂服务器的回答") from None
    return jsonify(data), 200 if reply.status == 200 else 400


def attachment(body: bytes, kind: str) -> Response:
    """下载的成绩单。"""
    response = Response(body, mimetype="text/csv" if kind == "csv" else "application/json")
    response.headers["Content-Disposition"] = f"attachment; filename=ruc-score.{kind}"
    return response
