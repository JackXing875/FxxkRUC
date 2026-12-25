"""一个够用的"假人大"：统一身份认证 + 教务系统。

行为照着真实站点写：跳转链路、一次性的 execution、验证码、二维码确认、
JWT、错误码、只认 Referer 的静态文件。测试因此可以不碰学校的服务器。
"""

from __future__ import annotations

import base64
import io
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import segno
from flask import Flask, Response, jsonify, redirect, request
from werkzeug.serving import WSGIRequestHandler, make_server

from fake_center import FakeCenter, Refused
from ruc_score.client.jw import PATHS

EXPIRED = "security.httpstatu.401.1006"
KICKED = "security.httpstatu.401.1004"

LOGIN_PAGE = """<!DOCTYPE html><html><head><title>统一身份认证平台</title>
<link href="/cas/themes/sudy_renda/css/pc/index.css" rel="stylesheet">{script}</head><body>
<!-- <div id="msg9" class="errors">注释里的内容不算</div> -->
<form id="fm1" action="{action}" method="post">
<span class="form-tab-nav" id="swiSpan1">{error}</span>
<input id="username" name="username" type="text"/>
<input id="password" name="password" type="hidden"/>
<input id="authcode" name="authcode" type="text"/><img src="/cas/captcha.jpg"/>
<input type="hidden" name="execution"
       value="{execution}"/>
<input type="hidden" id="encrypted" name="encrypted" value="true"/>
<input type="hidden" name="_eventId" value="submit"/>
<input type="hidden" name="loginType" value="1"/></form>
<script>var qrCodeUrl = "/cas/generateQRCode?loginLT={lt}";</script></body></html>"""


@dataclass
class FakeRuc:
    username: str = "2023200001"
    name: str = "测试同学"
    password: str = "correct-horse"
    rows: list[dict[str, Any]] = field(default_factory=list)
    graduate_rows: list[dict[str, Any]] = field(default_factory=list)
    minor_rows: list[dict[str, Any]] = field(default_factory=list)
    programs: list[dict[str, str]] = field(
        default_factory=lambda: [{"id": "1", "name": "主修"}, {"id": "2", "name": "辅修"}]
    )
    semesters: list[dict[str, Any]] = field(
        default_factory=lambda: [{"id": "T1", "name": "2026秋", "sfdqxqcode": "1"}]
    )
    modes: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {
                "id": "M1",
                "jczy013id": "T1",
                "sfxscxdycode": "1",
                "pkgl00201List": [{"zyxjs": "1,2", "idjkssj": 800, "idjjssj": 930}],
            }
        ]
    )
    lessons: list[dict[str, Any]] = field(default_factory=list)
    calendar: list[dict[str, Any]] = field(default_factory=list)
    can_view: bool = True
    token_ttl: float = 1800
    page_encrypts: bool = False
    ranking: list[dict[str, Any]] = field(default_factory=lambda: [{"pm": 12, "bjpm": 3}])
    relocated: dict[str, str] = field(default_factory=dict)
    """接口搬家：{接口代号: 新地址}，旧地址返回 404。"""
    failures: list[int] = field(default_factory=list)
    """接下来几个教务请求直接返回这些 HTTP 状态码。"""
    broken: set[str] = field(default_factory=set)
    """这些接口（末段名称）返回业务错误。"""
    kicked: bool = False
    limited: bool = False
    stale: set[str] = field(default_factory=set)
    """这些浏览器会话里的登录链接没有续上，失效了。重新请求一次二维码就又能用。"""
    forgotten: set[str] = field(default_factory=set)
    """隔得太久，连登录页也不记得了。"""

    executions: set[str] = field(default_factory=set)
    tickets: dict[str, str] = field(default_factory=dict)
    """浏览器会话 → 已确认但还没发 TGC 的用户。"""
    pending: dict[str, str] = field(default_factory=dict)
    """loginLT → 浏览器会话。"""
    tgcs: dict[str, str] = field(default_factory=dict)
    codes: dict[str, str] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)
    captchas: dict[str, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)
    bodies: dict[str, Any] = field(default_factory=dict)
    logins: list[dict[str, str]] = field(default_factory=list)
    base: str = ""
    center: FakeCenter = field(default_factory=FakeCenter)

    # ---- 测试用的"上帝之手" ----

    def confirm(self, link: str, username: str | None = None) -> None:
        """相当于在微信里点了确认。"""
        login_lt = link.rpartition("%3D")[2]
        self.tickets[self.pending[login_lt]] = username or self.username

    def neglect_links(self, *, too_long: bool = False) -> None:
        """登录链接一直没有人续。"""
        self.stale.update(self.pending.values())
        if too_long:
            self.forgotten.update(self.pending.values())

    def expire_tokens(self) -> None:
        self.tokens.clear()

    def expire_everything(self) -> None:
        self.tokens.clear()
        self.tgcs.clear()

    def count(self, name: str) -> int:
        return sum(call.endswith(name) for call in self.calls)

    @property
    def cas_url(self) -> str:
        return self.base.replace("127.0.0.1", "localhost") + "/cas"

    # ---- 服务器 ----

    def app(self) -> Flask:
        app = Flask("fake-ruc")
        self._cas(app)
        self._jw(app)
        return app

    def _cas(self, app: Flask) -> None:
        def browser() -> str:
            return request.cookies.get("SESSION") or secrets.token_hex(8)

        def page(error: str = "") -> Response:
            who, execution, lt = browser(), secrets.token_hex(8), secrets.token_hex(12)
            self.executions.add(execution)
            self.pending[lt] = who
            script = '<script src="/cas/js/security.js"></script>' if self.page_encrypts else ""
            text = LOGIN_PAGE.format(
                action=request.full_path,
                script=script,
                error=f'<span id="msg2" class="errors">{error}</span>' if error else "",
                execution=execution,
                lt=lt,
            )
            response = Response(text, mimetype="text/html")
            response.set_cookie("SESSION", who, path="/cas", httponly=True)
            return response

        def grant(username: str, *, remember: bool) -> Response:
            tgc = secrets.token_hex(12)
            self.tgcs[tgc] = username
            target = request.args.get("service", "/")
            response = redirect(f"{target}?ticket=ST-{tgc}")
            age = 7 * 86400 if remember else None
            response.set_cookie("TGC", tgc, path="/cas", max_age=age, httponly=True)
            return response

        @app.get("/cas/oauth2.0/authorize")
        def authorize() -> Response:
            return redirect(f"{self.cas_url}/login?service={self.cas_url}/oauth2.0/callback")

        @app.get("/cas/login")
        def login_page() -> Response:
            if (tgc := request.cookies.get("TGC", "")) in self.tgcs:
                return redirect(f"{request.args['service']}?ticket=ST-{tgc}")
            if user := self.tickets.pop(browser(), ""):
                return grant(user, remember=False)
            return page()

        @app.post("/cas/login")
        def login_submit() -> Response:
            form = request.form
            self.logins.append(form.to_dict())
            if form["execution"] not in self.executions:
                return page("页面已过期")
            self.executions.discard(form["execution"])
            if form["authcode"] != self.captchas.pop(browser(), None):
                return page("验证码错误")
            if (form["username"], form["password"]) != (self.username, self.password):
                return page("用户名或密码错误")
            return grant(self.username, remember=form.get("rememberMe") == "true")

        @app.get("/cas/oauth2.0/callback")
        def callback() -> Response:
            tgc = request.args["ticket"].removeprefix("ST-")
            code = secrets.token_hex(8)
            self.codes[code] = self.tgcs[tgc]
            return redirect(f"{self.base}/secService/oauthlogin2?code={code}")

        @app.get("/cas/captcha.jpg")
        def captcha() -> Response:
            who = browser()
            self.captchas[who] = "8333"
            response = Response(b"\xff\xd8fake-jpeg", mimetype="image/jpeg")
            response.set_cookie("SESSION", who, path="/cas")
            return response

        @app.get("/cas/generateQRCode")
        def qrcode() -> Response:
            self.calls.append("generateQRCode")
            if request.args["loginLT"] not in self.pending:
                return Response("无权限访问", mimetype="text/html")
            self.stale.discard(browser())
            out = io.BytesIO()
            segno.make("test").save(out, kind="png")
            return Response(out.getvalue())

        @app.post("/cas/analogLogin")
        def poll() -> str | Response:
            self.calls.append("analogLogin")
            if browser() in self.forgotten:
                return Response("<!DOCTYPE html>", status=401, mimetype="text/html")
            if self.limited:
                return "userlimit"
            if browser() in self.stale:
                return "expired"
            return "success" if browser() in self.tickets else ""

    def _jw(self, app: Flask) -> None:
        def ok(data: Any) -> Response:
            return jsonify(errorCode="success", errorMessage="success", data=data)

        def fail(code: str) -> Response:
            return jsonify(errorCode=code, errorMessage=code, data=None)

        def issue(username: str) -> str:
            claims = {"sub": username, "exp": int(time.time() + self.token_ttl)}
            body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
            token = f"eyJhbGciOiJub25lIn0.{body}.{secrets.token_hex(8)}"
            self.tokens[token] = username
            return token

        @app.before_request
        def gate() -> Response | None:
            if request.path.startswith("/cas") or "oauthlogin" in request.path:
                return None
            self.calls.append(request.path)
            if self.failures:
                return Response("bad gateway", status=self.failures.pop(0))
            if request.path.startswith("/Njw2017"):
                return None
            if request.path.startswith("/resService/data"):
                allowed = "Njw2017" in request.headers.get("Referer", "")
                return None if allowed else Response("403 Forbidden", status=403)
            token = request.headers.get("TOKEN", "")
            if self.kicked and token:
                return fail(KICKED)
            if token not in self.tokens:
                return fail(EXPIRED)
            name = request.path.rpartition("/")[2]
            return fail("test.broken") if name in self.broken else None

        @app.get("/secService/oauthlogin")
        def enter() -> Response:
            return redirect(f"{self.cas_url}/oauth2.0/authorize?client_id=test")

        @app.get("/secService/oauthlogin2")
        def exchanged() -> Response:
            self.kicked = False
            response = redirect("/Njw2017/index.html")
            response.set_cookie("token", issue(self.codes.pop(request.args["code"])))
            return response

        @app.get("/Njw2017/index.html")
        def index() -> str:
            return "<title>人民大学</title>"

        @app.get("/secService/assert.json")
        def whoami() -> Response:
            username = self.tokens[request.headers["TOKEN"]]
            name = self.name if username == self.username else "另一位同学"
            return ok({"authcode": username, "userInfo": {"userName": name, "userType": "2"}})

        @app.post("/secService/kaptcha/renew")
        def renew() -> Response:
            return ok(issue(self.tokens.pop(request.headers["TOKEN"])))

        @app.get("/resService/data/api.json")
        def api_table() -> Response:
            urls = {**PATHS, **self.relocated}
            data = {code: url.replace("/v1/", "/{version}/", 1) for code, url in urls.items()}
            return ok({code: f"{url}?resourceCode=x&apiCode=y" for code, url in data.items()})

        @app.post("/resService/<path:path>")
        def service(path: str) -> Response:
            moved_away = {PATHS[api].lstrip("/") for api in self.relocated}
            if path in moved_away:
                return Response("not found", status=404)
            name = path.rpartition("/")[2]
            body = request.get_json()
            self.bodies[name] = body
            answers = {
                "pjxtCheck": lambda: {
                    "sfckcjcode": "1" if self.can_view else "0",
                    "kthList": [] if self.can_view else ["KT001"],
                },
                "findKccjList": lambda: self.rows if body["pyfa007id"] == "1" else self.minor_rows,
                "findYjsKccjList": lambda: {"items": self.graduate_rows, "rowCount": 1},
                "findCjxmInfo": lambda: [
                    {"cjxmbh": 1, "cjxm_name": "平时成绩"},
                    {"cjxmbh": 3, "cjxm_name": "期末成绩"},
                ],
                "findUserDetailNew": lambda: {
                    "xsInfo": {
                        "xh": self.username,
                        "xs_name": self.name,
                        "skdw_name": "哲学院",
                        "zychmz": "哲学",
                        "dqszj": "2024",
                    }
                },
                "findPublicDic": lambda: (
                    {"JwPublicXnxq": self.semesters}
                    if "JwPublicXnxq" in body
                    else {"JwPublicFalb": self.programs}
                ),
                "searchPkgl002List": lambda: self.modes,
                "searchOneXskbList": lambda: self.lessons,
                "findWeekCalendarList": lambda: {"jxzllist": self.calendar},
                "getStudentFxxwOrZy": lambda: [{"id": "FX01", "name1": "经济学"}],
                "getStudentJczy013": lambda: [{"id": "T1", "name": "2025秋"}],
                "professionalRankingQuery": lambda: self.ranking,
                "list": lambda: {
                    "roleCode": [{"code": "ta", "name": "助教"}, {"code": "stu", "name": "学生"}],
                    "checked": {"roleCode": "ta", "agent": ""},
                },
            }
            moved = {url.rpartition("/")[2]: api for api, url in self.relocated.items()}
            if name in moved:
                name = PATHS[moved[name]].rpartition("/")[2]
            if name in answers:
                return ok(answers[name]())
            try:
                return ok(self.center.answer(name, body, request.headers["TOKEN"]))
            except ConnectionError:
                return Response("bad gateway", status=502)
            except Refused as no:
                data = {"errorCode": no.code, "errorMessage": no.message or no.code}
                return jsonify(**data, errorMessageParam=no.params, data=None)


class QuietHandler(WSGIRequestHandler):
    """和真实服务器一样保持长连接：否则每个请求占一个本地端口，并行跑几轮测试就会用光。"""

    protocol_version = "HTTP/1.1"

    def log(self, type: str, message: str, *args: Any) -> None:
        pass


class Running:
    """在后台线程里运行 :class:`FakeRuc`。"""

    def __init__(self, fake: FakeRuc) -> None:
        self._server = make_server(
            "127.0.0.1", 0, fake.app(), threaded=True, request_handler=QuietHandler
        )
        fake.base = f"http://127.0.0.1:{self._server.server_port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, args=(0.02,), daemon=True
        )

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._thread.join()
        self._server.server_close()


def course(name: str, score: str = "", **extra: Any) -> dict[str, Any]:
    """教务系统返回的一行课程，字段与真实接口一致。"""
    row = {
        "cjgl016id": f"id-{name}",
        "kcname": name,
        "jsname": "张老师",
        "kclbname": "专业核心课",
        "kcmk": "部类核心",
        "xf": 3,
        "xnxq": "2025-2026学年秋季学期",
        "zcjname1": score or None,
        "cjxm1": None,
        "cjxm3": None,
        "jd": None,
        "cjbzname": None,
        "cjgl037id": None,
    }
    return {**row, **extra}


def summary(semester: str = "2025-2026学年秋季学期", **extra: Any) -> dict[str, Any]:
    row = {"kcname": None, "xnxq": semester, "zxf": 6, "sumjd": 22.2, "pjxfjd": 3.7}
    return {**row, "sumxf": 6, "sumxfjd": 22.2, **extra}
