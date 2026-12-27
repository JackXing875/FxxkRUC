"""在真的 Linux 服务器上从头走到尾：安装、搬过去、更新失败退回来、搬回来、删干净。

平时跳过。需要一台可以随便折腾的服务器，用 root 登录，或者用有免密 sudo 的用户::

    export RUC_SCORE_TEST_SERVER=root@192.0.2.1:22
    export RUC_SCORE_TEST_KEY=私钥文件  # 或者 RUC_SCORE_TEST_PASSWORD=密码
    pytest tests/test_server_live.py

CI 里用的是运行测试的那台虚拟机自己。

假的教务系统开在运行测试的电脑上，服务器经过 SSH 的端口转发连到它。
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import socket
import tarfile
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import asyncssh
import pytest
import requests

from conftest import sign_in
from fake_center import section
from fake_ruc import FakeRuc, course, summary
from ruc_score.config import Config
from ruc_score.errors import ServerError
from ruc_score.login import LoginService
from ruc_score.models import CHINA
from ruc_score.monitor import Monitor
from ruc_score.remote import deploy, https, ssh
from ruc_score.remote.ssh import Address, Connection, Key
from ruc_score.web.app import create_app
from ruc_score.web.panel import Panel
from test_webpush import Browser

# 测试夹具会清理 GITHUB_* 环境变量，和 SSH 测试地址一样要在收集用例时读取。
HOSTED = (
    os.environ.get("GITHUB_ACTIONS") == "true"
    and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
)
SERVER = os.environ.get("RUC_SCORE_TEST_SERVER", "")
PASSWORD = os.environ.get("RUC_SCORE_TEST_PASSWORD", "")
KEY_FILE = os.environ.get("RUC_SCORE_TEST_KEY", "")
HEADERS = {"X-RUC-Score": "1"}
HOME = "~ruc-score"

pytestmark = pytest.mark.skipif(not SERVER, reason="没有指定测试用的服务器")


class Admin:
    """以管理员的身份，看看服务器上是什么样的。"""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self._sudo = () if connection.address.user == "root" else ("sudo", "-n")

    def sh(self, script: str) -> str:
        done = self.connection.run(*self._sudo, "sh", "-eu", data=script.encode())
        assert done.ok, done.reason
        return done.output.strip()

    def lend(self, port: int) -> None:
        """让服务器访问自己的这个端口，就等于访问这台电脑上的。"""
        raw = self.connection._raw
        with contextlib.suppress(asyncssh.ChannelListenError):  # 服务器就是这台电脑
            job = raw.forward_remote_port("127.0.0.1", port, "127.0.0.1", port)
            ssh._wait(job, 10, self.connection.address)


@pytest.fixture
def admin(ruc: FakeRuc) -> Iterator[Admin]:
    address = Address.parse(SERVER, "22", "root")
    key = Key.private(Path(KEY_FILE).read_text(encoding="utf-8")) if KEY_FILE else None
    connection = ssh.connect(address, ssh.host_key(address), password=PASSWORD, key=key)
    admin = Admin(connection)
    if admin.sh("id ruc-score 2>/dev/null || true"):
        pytest.fail("这台服务器上装过 RUC-Score，不能拿来测试")
    port = int(ruc.base.rsplit(":", 1)[1])
    admin.lend(port)
    # 服务器上的程序只认得假的教务系统
    lines = f"RUC_SCORE_CAS_URL={ruc.cas_url}\\nRUC_SCORE_JW_URL={ruc.base}\\n"
    mark = "/etc/environment.d/99-ruc-score-test.conf"
    admin.sh(f"mkdir -p /etc/environment.d; printf '{lines}' | tee -a /etc/environment >{mark}")
    yield admin
    admin.sh(f"rm {mark}; sed -i '/:{port}/d' /etc/environment")
    if admin.sh("id ruc-score 2>/dev/null || true"):
        admin.sh(_by_hand())
    left = admin.sh("getent passwd ruc-score || true; ls -d /home/ruc-score 2>/dev/null || true")
    assert left == "", "照说明书做，应该什么也不剩"
    connection.close()


def _by_hand() -> str:
    """说明书里教人直接在服务器上停掉的那几行。测试完就用它收拾，正好看看管不管用。"""
    guide = (Path(__file__).parents[1] / "docs/server.md").read_text(encoding="utf-8")
    found = re.search(r"```\n(sudo loginctl disable-linger .*?)```", guide, re.S)
    assert found
    return found[1].replace("sudo ", "")


class Computer:
    """装了 RUC-Score 的电脑，像页面那样操作它。"""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.turn_on()

    def turn_on(self) -> None:
        self.panel = Panel(Monitor(self.config, attended=True))
        self._client = create_app(self.panel).test_client()
        self.panel.start()

    def turn_off(self) -> None:
        self.panel.stop()

    def ask(self, path: str) -> Any:
        return self._client.get(f"/api/{path}").json

    def do(self, path: str, body: dict[str, Any] | None = None, method: str = "POST") -> Any:
        url = f"/api/{path}"
        return self._client.open(url, method=method, headers=HEADERS, json=body or {}).json

    def where(self) -> str:
        """现在在哪里运行，连得上连不上。装的时候出了错就直接报出来。"""
        state = self.ask("state")
        assert not (state["setup"] or {}).get("error"), state["setup"]
        return "{phase} {link}".format(**{"phase": "here", "link": "", **(state["server"] or {})})


def until(condition: Callable[[], Any], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "等得太久了"
        time.sleep(0.3)


def _subscribe_paused(computer: Computer, target: str, origin: str, cert: Path) -> None:
    """只在一次性本机 HTTPS 站点注册。先关闭全部通知，虚拟订阅不访问推送服务。"""
    path = "mobile/manage"
    code = computer.do(path, {"action": "rotate", "target": target})["code"]
    with requests.Session() as phone:
        phone.trust_env = False
        phone.verify = str(cert)
        phone.headers.update({**HEADERS, "Origin": "https://score.example.com"})
        assert phone.post(origin + "/api/auth", json={"token": code}, timeout=5).ok

        def push(action: str, **fields: Any) -> dict[str, Any]:
            reply = phone.post(
                origin + "/api/mobile/push", json={"action": action, **fields}, timeout=5
            )
            assert reply.ok
            return dict(reply.json())

        key = push("status")["key"]
        assert push("topics", topics=[])["wanted"] == []
        assert push("subscribe", key=key, subscription=Browser().data)["subscribed"]
    (device,) = computer.do(path, {"action": "status"})["devices"]
    computer.do(
        path, {"action": "push_rules", "target": target, "id": device["id"], "topics": ["hour"]}
    )


def _check_local_caddy(
    admin: Admin, computer: Computer, target: str, monkeypatch: pytest.MonkeyPatch, tmp: Path
) -> None:
    """仅限 GitHub 的一次性本机虚拟机。绑定回环高端口，签发临时内网证书，拒绝提交以验证回滚。"""
    if not HOSTED or admin.connection.address.host != "127.0.0.1":
        return
    admin.sh(
        "test ! -e /etc/ruc-score-caddy && test ! -e /etc/systemd/system/ruc-score-caddy.service"
    )
    config = computer.do("mobile/manage", {"action": "config", "target": target})
    with socket.socket() as bank:
        bank.bind(("127.0.0.1", 0))
        port = bank.getsockname()[1]
    origin = f"https://127.0.0.1:{port}"
    snippet = config["caddyfile"].replace(
        "https://score.example.com {", origin + " {\n    bind 127.0.0.1\n    tls internal"
    )
    snippet = snippet.replace(
        "header_up X-RUC-Gateway",
        "header_up Host score.example.com\n        header_up X-RUC-Gateway",
    )
    assert "bind 127.0.0.1" in snippet and "tls internal" in snippet
    plan = {
        "live": True,
        "port": 18765,
        "domain": "score.example.com",
        "peer": "127.0.0.1",
        "config": snippet,
        "mode": "dedicated",
    }
    # GitHub 的 /usr/local/bin 可由 runner 写入。只在这台临时虚拟机上把二进制放到
    # 安装程序新建的 root 专属目录，仍检查每级目录权限，回滚后该目录也必须消失。
    source = Path(https.host.__file__).read_text(encoding="utf8")
    source = source.replace(
        'BINARY = Path("/usr/local/bin/ruc-score-caddy")', 'BINARY = BASE / "ruc-score-caddy"'
    )
    assert 'BINARY = BASE / "ruc-score-caddy"' in source
    # 免公网 DNS 检查、自动信任和 HTTP 重定向。仍用生产的安装、验证和回滚程序。
    source = source.replace(
        'records, matched = addresses(domain, plan["peer"])', "records, matched = [], True"
    )
    source = source.replace(
        r"persist_config off\n",
        r"persist_config off\n    skip_install_trust\n    auto_https disable_redirects\n",
    )
    assert "skip_install_trust" in source
    (tmp / "caddy_host.py").write_text(source, encoding="utf8")
    ca = "/var/lib/ruc-score-caddy/caddy/pki/authorities/local/root.crt"
    cert = tmp / "ca.pem"
    received = []
    progress: list[str] = []

    def reject() -> bool:
        stage = "未找到临时根证书"
        for _ in range(30):
            try:
                pem = admin.sh(f"if test -f {ca}; then cat {ca}; fi")
                if pem:
                    cert.write_text(pem + "\n", encoding="ascii")
                    with requests.Session() as http:
                        http.trust_env = False
                        reply = http.get(origin + "/api/state", verify=str(cert), timeout=2)
                        stage = f"面板 HTTP {reply.status_code}"
                        if reply.status_code == 401:
                            worker = http.get(
                                origin + "/push-worker.js", verify=str(cert), timeout=2
                            )
                            assert worker.ok and b"showNotification" in worker.content
                            received.append(reply.headers.get("X-RUC-Entrance"))
                            break
            except requests.RequestException as exc:
                stage = type(exc).__name__
                if isinstance(exc, requests.exceptions.SSLError):
                    stage += " " + str(exc)[:180]
            time.sleep(0.5)
        if received:
            _subscribe_paused(computer, target, origin, cert)
        else:
            # 只读服务状态和固定错误关键词，不打印站点配置、请求头和日志原文。
            progress.append(stage)
            progress.append(
                admin.sh(
                    "systemctl show ruc-score-caddy.service "
                    "-p ActiveState -p SubState -p Result -p ExecMainStatus -p NRestarts; "
                    "journalctl -u ruc-score-caddy.service -o cat -n 30 --no-pager | "
                    "grep -Eio 'permission denied|no such file|read-only file system|"
                    "address already in use|failed to set up|unknown directive|"
                    "certificate obtained successfully|server running|failed to load|"
                    "unable to open|invalid argument|operation not permitted' "
                    "| sort -u || true"
                )
            )
        return False

    with monkeypatch.context() as patch:
        patch.setattr(https, "files", lambda _: tmp)
        with pytest.raises(ServerError) as rejected:
            https.execute(admin.connection, plan, note=progress.append, verify=reject)
    # 必须是主动拒绝成功运行的站点。下载、配置和启动阶段提前失败也会回滚。
    outcome = "\n".join(progress)
    assert "未通过 HTTPS 和配对验证，已回滚本次更改" in str(rejected.value), outcome
    assert received == [config["entrance"]], outcome
    admin.sh(
        "test ! -e /etc/ruc-score-caddy && test ! -e /etc/systemd/system/ruc-score-caddy.service"
    )


def test_from_start_to_end(
    admin: Admin, ruc: FakeRuc, config: Config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ruc.rows = [course("数据结构", "92", jd=4.0), course("操作系统"), summary()]
    ruc.center.rows["12"] = [section("史学概论"), section("目录学")]
    sign_in(ruc, LoginService(config, config.store()))
    computer = Computer(config)
    try:
        for name in ("史学概论", "目录学"):
            place = {"round": "R1", "category": "12///", "section": f"K-{name}"}
            assert computer.do("picks", place) == {"questions": []}
        computer.do("picks", {"interval": 15}, "PUT")

        ruc.lessons = [{"kc_name": "数据结构", "pksj": "10102"}]
        assert computer.do("timetable")["lessons"][0]["name"] == "数据结构"
        due = (datetime.now(CHINA) + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
        assert computer.do("homework", {"course": "数据结构", "due": due})["ok"]
        (task,) = computer.ask("state")["homework"]["items"]

        # 装好，搬过去
        address = admin.connection.address
        form = {"address": address.host, "port": str(address.port), "user": address.user}
        form["fingerprint"] = computer.do("server/look", form)["fingerprint"]
        form |= {"password": PASSWORD, "key": Path(KEY_FILE).read_text("utf-8") if KEY_FILE else ""}
        assert computer.do("server", form) == {"ok": True}
        until(lambda: computer.where() == "there ok", 300)
        session = config.store().load().session
        assert session and session.token == "", "登录跟着走了，这边不留"
        assert computer.ask("timetable?semester=T1")["lessons"][0]["name"] == "数据结构"
        assert computer.ask("state")["homework"]["items"] == [task]
        assert computer.do("homework", {"id": task["id"], "done": True}, "PUT")["ok"]
        ruc.lessons[0]["js_name"] = "教二2304"
        assert computer.do("timetable")["lessons"][0]["place"] == "教二2304"
        assert admin.sh(f"stat -c %a {HOME}/.local/share/ruc-score/data") == "700"

        # 电脑面板通过原 SSH 通道管理服务器上的入口，无需重启或在本地另开一个。
        path = "mobile/manage"
        current = computer.do(path, {"action": "status"})
        # 通过已经建立的专用 SSH 连接读取真实 Linux 监听表；保留域名不签发公网证书。
        inspection = computer.do(
            "mobile/https",
            {
                "action": "inspect",
                "target": current["target"],
                "origin": "https://mobile.invalid",
                "port": 18765,
            },
        )
        assert "80" in inspection["ports"] and "443" in inspection["ports"]
        assert not inspection["matched"] and inspection["problems"]
        enabled = computer.do(
            path,
            {
                "action": "enable",
                "target": current["target"],
                "origin": "https://score.example.com",
            },
        )
        assert enabled["listening"] and not (config.home / "mobile.json").exists()
        assert admin.sh(f"stat -c %a {HOME}/.local/share/ruc-score/data/mobile.json") == "600"
        assert computer.panel.push_traffic("a" * 24)
        disabled = computer.do(path, {"action": "disable", "target": enabled["target"]})
        assert disabled["target"] == current["target"] and "origin" not in disabled

        # 使用托管版自带的 Python 开启入口。下一次服务启动时读取，不另外启动监控。
        mobile = (
            f"runuser -u ruc-score -- {HOME}/.local/share/ruc-score/current/bin/python "
            "-I -m ruc_score mobile --managed"
        )
        admin.sh(f"{mobile} enable https://score.example.com >/dev/null")
        assert admin.sh(f"stat -c %a {HOME}/.local/share/ruc-score/data/mobile.json") == "600"

        saved = None
        if HOSTED and address.host == "127.0.0.1":
            target = computer.do(path, {"action": "status"})["target"]
            assert computer.do(path, {"action": "start", "target": target})["listening"]
            _check_local_caddy(admin, computer, target, monkeypatch, tmp_path)
            (saved,) = computer.do(path, {"action": "status"})["devices"]
            assert saved["push"]["subscribed"] and saved["push"]["wanted"] == []
            assert saved["push"]["allowed"] == ["hour"]
            record = f"{HOME}/.local/share/ruc-score/data/mobile-devices.enc"
            assert admin.sh(f"stat -c %a {record}") == "600"
            assert not (config.home / "mobile-devices.enc").exists()

        # 电脑关了，它自己也会选课。意外退出了会自动重新启动，一启动就看一次名额，不用等：
        # 夜里要隔 10 分钟才看
        computer.turn_off()
        ruc.center.free("史学概论")
        ruc.rows[1] = course("操作系统", "88", jd=3.7)
        admin.sh("pkill -KILL -u ruc-score -f ruc_score.remote.agent")
        until(lambda: ruc.center.submitted == ["史学概论"], 60)
        computer.turn_on()
        until(lambda: computer.where() == "there ok", 60)
        assert computer.ask("state").get("mobile_origin") == "https://score.example.com"
        if saved:
            restored = computer.do(path, {"action": "status"})
            assert restored["devices"] == [saved]
            removed = computer.do(
                path, {"action": "revoke", "target": restored["target"], "id": saved["id"]}
            )
            assert removed["devices"] == []
            admin.sh(f"test ! -e {record}")
        admin.sh(f"{mobile} disable >/dev/null")
        assert not computer.ask("state").get("mobile_origin")
        computer.do("check")
        until(lambda: _score(computer, "操作系统") == "88", 30)

        # 电脑上换成一个在服务器上起不来的版本：会换回原来的，照常运行
        computer.turn_off()
        with monkeypatch.context() as patch:
            broken = _broken_package()
            patch.setattr(deploy, "package", lambda: broken)
            computer.turn_on()
            until(lambda: computer.where() == "there older", 200)
            assert (
                "没能更新：新版本没能启动，已经换回原来的"
                in computer.ask("state")["server"]["problem"]
            )
        computer.do("server/retry")
        until(lambda: computer.where() == "there ok", 60)
        assert _score(computer, "操作系统") == "88"

        # 搬回来，那边什么也不留
        computer.do("server/back")
        until(lambda: computer.where().startswith("here"), 90)
        session = config.store().load().session
        assert session and session.token
        assert _score(computer, "操作系统") == "88"
        assert computer.ask("timetable")["lessons"][0]["place"] == "教二2304"
        assert computer.ask("state")["homework"]["items"][0]["done"] is True
        picks = computer.ask("state")["picks"]
        assert picks["interval"] == 15
        assert {one["name"]: one["status"] for one in picks["targets"]} == {
            "史学概论": "selected",
            "目录学": "waiting",
        }
        assert admin.sh(f"ls -A {HOME}/.local/share {HOME}/.config/systemd/user") == (
            _expand(admin, f"{HOME}/.config/systemd/user:\n\n{HOME}/.local/share:")
        )
        assert admin.sh(f"cat {HOME}/.ssh/authorized_keys") == ""
        assert admin.sh("pgrep -u ruc-score -f ruc_score || true") == ""
    finally:
        computer.turn_off()


def test_command_that_hangs(admin: Admin) -> None:
    """OpenSSH 要等命令结束了才关上，这边不能跟着一直等。"""
    began = time.monotonic()
    with pytest.raises(ServerError, match="太久没有回应"):
        admin.connection.run("sleep", "30", timeout=1)
    assert time.monotonic() - began < 10
    assert admin.sh("echo 好的") == "好的", "连接还能接着用"


def _score(computer: Computer, name: str) -> str:
    courses = computer.ask("state")["grades"]["courses"]
    return next(str(one["score"]) for one in courses if one["name"] == name)


def _expand(admin: Admin, text: str) -> str:
    return text.replace(HOME, admin.sh(f"echo {HOME}"))


def _broken_package() -> tuple[str, bytes]:
    """和现在的一样，只是启动不了。"""
    _, archive = deploy.package()
    packed = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(archive)) as before,
        tarfile.open(fileobj=packed, mode="w:gz") as after,
    ):
        for entry in before:
            file = before.extractfile(entry)
            assert file
            content = file.read()
            if entry.name.endswith("/agent.py"):
                content = content.replace(b"START_SECONDS = 60", b"START_SECONDS = 15")
                content = content.replace(
                    b"def serve() -> None:", b"def serve() -> None:\n    sys.exit(1)"
                )
                entry.size = len(content)
            after.addfile(entry, io.BytesIO(content))
    return f"{ssh.KEY_NAME}-broken", packed.getvalue()
