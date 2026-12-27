"""面板的 HTTP 接口。

面板能看到成绩、能登录教务系统，所以默认只听本机，并且：

* 检查 Host，防止恶意网页通过 DNS 重绑定访问本机端口；
* 修改类请求必须带自定义请求头，跨站页面发不出来；
* 在多人共用的服务器上，或者开放给其他设备时，必须先输入访问口令。
"""

from __future__ import annotations

import mimetypes
import secrets
from dataclasses import asdict
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request

from ruc_score.errors import AccountMismatch, ConfigError, RucScoreError
from ruc_score.export import to_csv, to_json
from ruc_score.web import elsewhere, view
from ruc_score.web.mobile import MobileGate
from ruc_score.web.panel import Panel, wait_a_moment

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
HEADER = "X-RUC-Score"
COOKIE = "ruc_score"
_OPEN = {"/api/auth", "/api/panel"}
_POLICY = "default-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'"


def create_app(panel: Panel, *, mobile: MobileGate | None = None) -> Flask:
    # Windows 上，这几种类型是从注册表里读的，可能被别的软件改坏，那样浏览器会拒绝运行脚本
    for kind, suffix in (
        ("text/javascript", ".js"),
        ("text/css", ".css"),
        ("image/svg+xml", ".svg"),
        ("image/png", ".png"),
        ("application/manifest+json", ".webmanifest"),
        ("font/woff2", ".woff2"),
    ):
        mimetypes.add_type(kind, suffix)

    app = Flask(__name__)
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0  # 升级之后页面要立刻换成新的
    app.config["MAX_CONTENT_LENGTH"] = 256 * 1024

    def authorized() -> bool:
        given = request.cookies.get(COOKIE, "")
        return not panel.token or secrets.compare_digest(given.encode(), panel.token.encode())

    @app.before_request
    def guard() -> tuple[Response, int] | None:
        if request.method not in {"GET", "HEAD"} and request.headers.get(HEADER) != "1":
            return _error("请在面板页面里操作", 403)
        if mobile:
            if panel.away:
                return _error("面板已搬到服务器，请使用服务器上的入口", 403, "mobile_closed")
            denied = mobile.guard()
            if denied:
                return denied
            if request.endpoint in {"start_wechat", "start_password"} and _body().get("switch"):
                return _error("切换账号会清空记录，请在电脑端操作", 403)
            return None
        if "X-RUC-Gateway" in request.headers:
            return _error("请将代理指向专用的手机入口", 403)
        host = urlsplit(f"//{request.host}").hostname
        if not panel.token and host not in LOCAL_HOSTS:
            return _error("面板只接受来自本机的访问", 403)
        needs_token = request.path.startswith("/api/") and request.path not in _OPEN
        if needs_token and not authorized():
            return _error("请输入访问口令", 401)
        # 先在电脑上验证，再允许经 SSH 转给托管面板的专用套接字。
        if request.endpoint in {"manage_mobile", "configure_https", "notify_low_traffic"} and (
            panel.demo
            or (not panel.outbox and panel.config.web.host not in LOCAL_HOSTS)
            or request.remote_addr not in LOCAL_HOSTS
            or host not in LOCAL_HOSTS
            or request.headers.get("Origin") not in {None, request.host_url.rstrip("/")}
            or any(
                name in request.headers
                for name in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host")
            )
        ):
            return _error("请在只对本机开放的电脑面板中管理手机访问", 403)
        if (
            request.endpoint == "manage_mobile"
            and panel.server
            and panel.server.https.busy
            and _body().get("action") != "status"
        ):
            return _error("请等待 HTTPS 部署结束后再修改手机入口", 409)
        return None

    @app.before_request
    def pass_on() -> Response | tuple[Response, int] | None:
        return elsewhere.relay(panel.server, request) if panel.server and panel.away else None

    @app.after_request
    def harden(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = _POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        if request.path.startswith("/api/") or (mobile and request.endpoint != "static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(RucScoreError)
    def explain(exc: RucScoreError) -> tuple[Response, int]:
        return _error(str(exc), 400, "account_mismatch" if isinstance(exc, AccountMismatch) else "")

    @app.get("/")
    def index() -> Response:
        return app.send_static_file("index.html")

    @app.post("/api/auth")
    def auth() -> Response | tuple[Response, int]:
        body = _body()
        given = str(body.get("token", ""))
        if mobile:
            if "pair_code" in body:
                return mobile.login(str(body["pair_code"]), manual=True)
            if "pair" in body:
                return mobile.login(str(body["pair"]), pair=True)
            return mobile.login(given)
        if not panel.token or not secrets.compare_digest(given.encode(), panel.token.encode()):
            wait_a_moment()
            return _error("口令不对", 401)
        response = jsonify(ok=True)
        response.set_cookie(
            COOKIE,
            panel.token,
            max_age=90 * 86400,
            httponly=True,
            samesite="Strict",
            secure=request.is_secure,
        )
        return response

    @app.post("/api/mobile/https")
    def configure_https() -> Response | tuple[Response, int]:
        if panel.outbox or not panel.server or not panel.away:
            return _error("仅可从电脑管理当前托管服务器的 HTTPS", 403)
        return jsonify(panel.server.configure_https(_body()))

    @app.post("/api/mobile/manage")
    def manage_mobile() -> Response:
        body = _body()
        data = panel.phones.manage(body)
        if body.get("action") == "push_rules":
            panel.reminder.hurry()
        return jsonify(data)

    @app.get("/push-worker.js")
    def push_worker() -> Response | tuple[Response, int]:
        return app.send_static_file("push-worker.js") if mobile else _error("只在手机入口启用", 404)

    @app.post("/api/mobile/push")
    def phone_push() -> Response | tuple[Response, int]:
        if not mobile:
            return _error("请在手机上设置通知", 404)
        body = _body()
        data = mobile.push(body)
        if body.get("action") in {"subscribe", "topics", "unsubscribe"}:
            panel.reminder.hurry()
        return jsonify(data)

    @app.post("/api/mobile/receipt")
    def phone_receipt() -> Response | tuple[Response, int]:
        if not mobile:
            return _error("仅手机入口接受测试回执", 403)
        mobile.receipt(_body().get("receipt"))
        return jsonify(ok=True)

    @app.post("/api/mobile/traffic")
    def notify_low_traffic() -> Response | tuple[Response, int]:
        if not panel.outbox or mobile:
            return _error("仅接收托管电脑的低流量提醒", 403)
        return jsonify(ok=panel.push_traffic(_body().get("event", "")))

    @app.post("/api/mobile/logout")
    def end_mobile() -> Response | tuple[Response, int]:
        return mobile.logout() if mobile else _error("这里没有手机会话", 404)

    @app.get("/api/panel")
    def identify() -> Response:
        return Response(panel.id, mimetype="text/plain")

    # ---- 查看 ----

    @app.get("/api/state")
    def state() -> Response:
        if mobile:
            # 不能因为手机在看，就把桌面通知也当作已送达。
            return jsonify(mobile.view(panel.view(collect=False), managed=panel.outbox is not None))
        data = panel.view()
        if not panel.away and (origin := panel.phones.origin()):
            data["mobile_origin"] = origin
        return jsonify(data)

    @app.post("/api/check")
    def check() -> Response:
        panel.monitor.check_soon()
        return jsonify(ok=True)

    @app.post("/api/quit")
    def leave() -> Response:
        panel.leaving.set()
        return jsonify(ok=True)

    @app.post("/api/seen")
    def seen() -> Response:
        panel.mark_seen(_body().get("until"))
        return jsonify(ok=True)

    @app.get("/api/export.<kind>")
    def export(kind: str) -> Response | tuple[Response, int]:
        snapshot = panel.monitor.store.load().snapshot
        if snapshot is None or kind not in {"csv", "json"}:
            return _error("还没有成绩可以导出", 404)
        body = to_csv(snapshot) if kind == "csv" else to_json(snapshot)
        return elsewhere.attachment(body, kind)

    # ---- 选课 ----

    @app.get("/api/courses/rounds")
    def rounds() -> Response:
        return jsonify([asdict(found) for found in panel.picker.rounds()])

    @app.get("/api/courses/categories")
    def categories() -> Response:
        found = panel.picker.categories(request.args.get("round", ""))
        return jsonify([{"key": category.key, "name": category.name} for category in found])

    @app.get("/api/courses/sections")
    def sections() -> Response:
        place = (request.args.get("round", ""), request.args.get("category", ""))
        return jsonify([view.section(found) for found in panel.picker.sections(*place)])

    @app.post("/api/picks")
    def add_pick() -> Response:
        body = _body()
        round, category, section = (str(body.get(k)) for k in ("round", "category", "section"))
        questions = panel.picker.add(round, category, section, body.get("agreed") or ())
        return jsonify(questions=[asdict(question) for question in questions])

    @app.delete("/api/picks")
    def remove_pick() -> Response:
        panel.picker.remove(str(_body().get("id")))
        return jsonify(ok=True)

    @app.post("/api/picks/again")
    def wait_again() -> Response:
        panel.picker.again(str(_body().get("id")))
        return jsonify(ok=True)

    @app.post("/api/picks/now")
    def look_now() -> Response:
        panel.picker.hurry()
        return jsonify(ok=True)

    @app.put("/api/picks")
    def change_picks() -> Response:
        body = _body()
        interval, limit = body.get("interval"), body.get("limit")
        if any(not isinstance(number, int | None) for number in (interval, limit)):
            raise ConfigError("秒数和门数都要填整数")
        on = bool(body["on"]) if "on" in body else None
        panel.picker.change(on=on, interval=interval, limit=limit)
        return jsonify(ok=True)

    # ---- 课表和作业 ----

    @app.get("/api/timetable")
    def timetable() -> Response:
        return jsonify(panel.schedule.view(request.args.get("semester", "")))

    @app.post("/api/timetable")
    def refresh_timetable() -> Response:
        insist = _body().get("insist") is True
        return jsonify(panel.schedule.refresh(**_texts("semester"), insist=insist))

    @app.post("/api/homework")
    def add_homework() -> Response:
        panel.reminder.add(**_assignment(adding=True))
        return jsonify(ok=True)

    @app.put("/api/homework")
    def change_homework() -> Response:
        body = _body()
        done = body.get("done")
        if "done" in body and not isinstance(done, bool):
            raise ConfigError("完成状态只能是 true 或 false")
        panel.reminder.change(str(body.get("id")), **_assignment(), done=done)
        return jsonify(ok=True)

    @app.delete("/api/homework")
    def remove_homework() -> Response:
        panel.reminder.remove(str(_body().get("id")))
        return jsonify(ok=True)

    # ---- 登录 ----

    @app.post("/api/login/wechat")
    def start_wechat() -> Response:
        return jsonify(panel.start_wechat(bool(_body().get("switch"))))

    @app.get("/api/login/wechat")
    def poll_wechat() -> Response:
        return jsonify(panel.poll_wechat())

    @app.post("/api/login/password/start")
    def start_password() -> Response:
        return jsonify(panel.start_password(bool(_body().get("switch"))))

    @app.post("/api/login/captcha")
    def captcha() -> Response:
        return jsonify(panel.refresh_captcha())

    @app.post("/api/login/password")
    def submit_password() -> Response:
        body = _body()
        fields = (str(body.get(name, "")) for name in ("username", "password", "captcha"))
        return jsonify(panel.submit_password(*fields, remember=bool(body.get("remember"))))

    @app.post("/api/login/saved")
    def submit_saved() -> Response:
        return jsonify(panel.submit_saved(str(_body().get("captcha", ""))))

    @app.delete("/api/login/saved")
    def forget_password() -> Response:
        panel.monitor.login.forget_password()
        return jsonify(ok=True)

    @app.post("/api/logout")
    def logout() -> Response:
        panel.logout()
        return jsonify(ok=True)

    # ---- 放到服务器上运行 ----

    @app.before_request
    def private() -> tuple[Response, int] | None:
        """服务器的密码只能在这台电脑上打开的面板里填，不能经过局域网。"""
        if not request.path.startswith("/api/server"):
            return None
        if panel.demo or panel.outbox:
            return _error("这里不能再放到服务器上", 400)
        asks_password = request.path in {"/api/server", "/api/server/look"}
        if asks_password and panel.config.web.host not in LOCAL_HOSTS:
            hint = "面板开放给了别的设备，在这里填服务器的密码不安全，请先改回只给本机用"
            return _error(hint, 400)
        return None

    @app.post("/api/server/look")
    def look_at_server() -> Response:
        return jsonify(panel.look_at_server(**_texts("address", "port", "user")))

    @app.post("/api/server")
    def set_up_server() -> Response:
        fields = ("address", "port", "user", "fingerprint", "password", "key", "passphrase")
        panel.set_up_server(**_texts(*fields), with_password=_body().get("with_password") is True)
        return jsonify(ok=True)

    @app.post("/api/server/<action>")
    def act_on_server(action: str) -> Response | tuple[Response, int]:
        server = panel.the_server()
        actions = {
            "answer": lambda: server.answer(str(_body().get("choice"))),
            "dismiss": server.dismiss_setup,
            "retry": server.retry,
            "back": server.bring_back,
            "stay": server.stay,
            "give-up": server.give_up,
            "remove": server.remove_anyway,
            "forget": server.forget,
        }
        if action not in actions:
            return _error("没有这个地址", 404)
        actions[action]()
        return jsonify(ok=True)

    # ---- 程序本身 ----

    @app.post("/api/app/show")
    def show() -> Response | tuple[Response, int]:
        if not panel.shell:
            return _error("这是网页版，没有窗口", 404)
        panel.shell.show()
        return jsonify(ok=True)

    @app.put("/api/app/autostart")
    def start_with_system() -> Response:
        panel.start_with_system(bool(_body().get("on")))
        return jsonify(ok=True)

    @app.post("/api/update")
    def newer_version() -> Response:
        return jsonify(panel.newer_version())

    @app.post("/api/app/update")
    def install_update() -> Response:
        panel.install_update()
        return jsonify(ok=True)

    @app.post("/api/doctor")
    def diagnose() -> Response:
        return jsonify(panel.diagnose())

    # ---- 设置 ----

    @app.post("/api/campus/check")
    def check_campus() -> Response | tuple[Response, int]:
        if not panel.meter or not panel.meter.access:
            return _error("这里不能检测本机校园网", 403)
        panel.meter.detect()
        return jsonify(ok=True)

    @app.route("/api/campus", methods=["PUT", "DELETE"])
    def campus_credentials() -> Response | tuple[Response, int]:
        meter = panel.meter
        if not meter or not meter.access:
            return _error("演示和托管服务不保存校园网账号", 403)
        if not request.is_secure and (
            request.remote_addr not in LOCAL_HOSTS
            or urlsplit(f"//{request.host}").hostname not in LOCAL_HOSTS
        ):
            return _error("请在本机面板或受信任的 HTTPS 连接中操作", 403)
        meter.access.configure(None if request.method == "DELETE" else _body())
        meter.hurry()
        return jsonify(meter.access.view())

    @app.get("/api/settings")
    def settings() -> Response:
        return jsonify(panel.settings())

    @app.put("/api/settings")
    def save_settings() -> Response:
        return jsonify(panel.save_settings(_body()))

    @app.post("/api/notify/test")
    def test_channel() -> Response:
        panel.test_channel(_body())
        return jsonify(ok=True)

    return app


def _body() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _texts(*names: str) -> dict[str, str]:
    body = _body()
    return {name: str(body.get(name) or "") for name in names}


def _assignment(*, adding: bool = False) -> dict[str, str]:
    body = _body()
    result = {}
    for name in ("course", "what", "due"):
        if adding or name in body:
            value = body.get(name, "")
            if not isinstance(value, str):
                raise ConfigError("课程、作业内容和截止时间请用文字填写")
            result[name] = value
    return result


def _error(message: str, status: int, code: str = "") -> tuple[Response, int]:
    return jsonify(error=message, code=code), status
