"""桌面端的 HTTPS 部署。普通连接负责读状态，系统管理只使用本次单独登录的连接。"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from importlib.resources import files
from typing import TYPE_CHECKING, Any

from ruc_score.errors import RucScoreError, ServerError
from ruc_score.mobile import Mobile, check_site, site
from ruc_score.remote import caddy_host as host
from ruc_score.remote import ssh

if TYPE_CHECKING:
    from ruc_score.remote.link import Link
    from ruc_score.remote.place import Place
    from ruc_score.remote.server import Server

CONTROL = "/api/mobile/manage"
WAIT = 92
RETRY = 4


def execute(
    connection: ssh.Connection,
    plan: dict[str, Any],
    *,
    note: Callable[[str], None] | None = None,
    verify: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    # 只运行桌面程序自带的代码。管理员不会执行托管用户目录里的脚本、解释器或命令。
    script = files("ruc_score.remote").joinpath("caddy_host.py").read_text(encoding="utf-8")
    sudo = ("sudo", "-n", "--") if verify and connection.address.user != "root" else ()

    def read(line: str) -> None:
        if note and line.startswith(host.STATUS):
            note(line.removeprefix(host.STATUS)[:100])

    result = connection.run(
        *sudo,
        "/usr/bin/python3",
        "-I",
        "-S",
        "-c",
        script,
        data=json.dumps(plan).encode() + b"\n",
        timeout=350 if verify else 30,
        on_line=read,
        decision=(host.VERIFY, verify) if verify else None,
    )
    try:
        answer = json.loads(result.output.rpartition(host.RESULT)[2])
    except ValueError:
        answer = None
    if not result.ok or not isinstance(answer, dict):
        if verify:
            raise ServerError("未收到部署结果，请核对 root 或免密 sudo 权限和站点状态")
        raise ServerError("无法检测，请确认服务器装有系统 Python 3 和 systemd")
    if answer.get("error"):
        raise ServerError(str(answer["error"]))
    return answer


def administrator(place: Place, body: dict[str, Any]) -> ssh.Connection:
    # 地址、端口和服务器公钥均取自搬迁记录，不接受网页另行指定。
    user = str(body.get("user", "")).strip()
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,62}", user):
        raise ServerError("请填写管理员用户名")
    password, key, phrase = (str(body.get(k) or "") for k in ("password", "key", "passphrase"))
    if bool(password) == bool(key) or len(key) > 65536:
        raise ServerError("请提供一种登录方式，私钥文件不超过 64 KB")
    private = ssh.Key.private(key, phrase) if key else None
    return ssh.connect(
        ssh.Address(place.host, place.port, user),
        ssh.Key.public(place.host_key),
        password=password,
        key=private,
    )


def settings(body: dict[str, Any], status: dict[str, Any]) -> tuple[str, int]:
    if (
        not status.get("target")
        or status.get("target") != body.get("target")
        or status.get("broken")
    ):
        raise ServerError("手机入口已变更，请刷新设置")
    origin = site(str(body.get("origin", "")))
    domain = origin.removeprefix("https://")
    if ":" in domain or "." not in domain or domain.rsplit(".", 1)[-1].isdigit():
        raise ServerError("自动部署使用专用域名和标准 HTTPS 端口，请勿填写 IP 或自定义端口")
    port = body.get("port")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ServerError("本机端口请填 1024 到 65535 之间的整数")
    if status.get("origin") and (
        origin != status["origin"] or port != status["port"] or not status.get("listening")
    ):
        raise ServerError("请核对手机访问地址并启动已有入口")
    return domain, port


def validated_config(config: dict[str, Any], domain: str, port: int) -> Mobile:
    """只接受绑定本站的标准模板，避免把托管用户提供的任意配置交给高权限服务。"""
    text = str(config.get("caddyfile", ""))
    match = re.search(r"header_up X-RUC-Gateway ([a-f0-9]{64})\n", text)
    if match:
        item = Mobile("https://" + domain, port, match[1], "")
        if item.caddyfile() == text and re.fullmatch(
            "[a-f0-9]{32}", str(config.get("entrance", ""))
        ):
            return item
    raise ServerError("无法核对服务器上的手机配置，请更新托管服务并重新检查")


class HTTPS:
    def __init__(self, server: Server):
        self.server = server
        self.busy = False
        self.note = ""

    def _note(self, text: str) -> None:
        self.note = text

    def _mobile(self, action: str, **fields: Any) -> dict[str, Any]:
        data = json.dumps(dict(action=action, **fields)).encode()
        reply = self.server.relay("POST", CONTROL, data, timeout=18)
        try:
            result = json.loads(reply.body)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            raise ServerError("无法读取手机入口状态，请更新托管服务")
        if reply.status != 200:
            raise ServerError(str(result.get("error") or "手机入口操作失败"))
        return result

    def request(self, place: Place, link: Link, body: dict[str, Any]) -> dict[str, Any]:
        status = self._mobile("status")
        domain, port = settings(body, status)
        line = link.connection()
        plan = {
            "domain": domain,
            "port": port,
            "peer": line.peer,
            "live": bool(status.get("listening")),
        }
        self._note("正在核对域名、端口和 Caddy")
        report = execute(line, plan)
        if body.get("action") == "inspect":
            return {
                k: report[k]
                for k in ("records", "matched", "ports", "mode", "installed", "problems")
            }
        if body.get("action") != "deploy" or body.get("confirmed") is not True:
            raise ServerError("请先核对检测结果并确认部署")
        if report["problems"]:
            raise ServerError("；".join(report["problems"]))
        if body.get("mode") != report["mode"]:
            raise ServerError("Caddy 状态已改变，请重新检测")
        self._note("正在用管理员身份连接已核对指纹的服务器")
        admin = administrator(place, body)
        try:
            return self._deploy(admin, status, plan, report["mode"])
        finally:
            admin.close()

    def _deploy(
        self, admin: ssh.Connection, status: dict[str, Any], plan: dict[str, Any], mode: str
    ) -> dict[str, Any]:
        target = status["target"]
        created = False
        paired: dict[str, Any] = {}
        failed = ""
        try:
            if not status.get("origin"):
                self._note("正在启动手机入口")
                live = self._mobile(
                    "provision",
                    target=target,
                    origin="https://" + plan["domain"],
                    port=plan["port"],
                )
                target = live["target"]
                created = True
            config = self._mobile("config", target=target)
            item = validated_config(config, plan["domain"], plan["port"])
            plan.update(live=True, mode=mode, config=item.caddyfile())

            def verify() -> bool:
                nonlocal failed
                deadline = time.monotonic() + WAIT
                while self.busy and time.monotonic() < deadline:
                    try:
                        # 电脑从外部验证目标，托管面板还要独立检查一次才签发配对码。
                        certificate = check_site(item, config["entrance"])
                        if not certificate:
                            raise ServerError("无法读取 HTTPS 证书有效期")
                    except RucScoreError as exc:
                        failed = str(exc)
                        self._note("正在等待可信证书和正确的代理响应")
                        time.sleep(RETRY)
                        continue
                    self._note("证书已验证，正在签发一次性配对码")
                    try:
                        paired.update(self._mobile("pair", target=target))
                        if not paired.get("pending") or not paired.get("qr"):
                            raise ServerError("没有收到配对码")
                        paired["certificate"] = certificate
                        return True
                    except RucScoreError as exc:
                        failed = str(exc)
                        return False
                return False

            result = execute(admin, plan, note=self._note, verify=verify)
            if result.get("ok") is not True or not paired.get("qr"):
                raise ServerError("无法确认部署结果，请重新检查站点状态")
            return paired
        except Exception as exc:
            problem = str(exc) if isinstance(exc, RucScoreError) else "部署中断，请重新检测"
            try:
                if created:
                    self._mobile("disable", target=target)
                elif paired.get("pending"):
                    self._mobile("cancel", target=target, id=paired["pending"])
            except RucScoreError:
                problem += "。无法确认入口状态，恢复连接后请核对"
            raise ServerError("。".join(filter(None, (failed, problem)))) from None
