"""把打好的安装程序走一遍：安装、开机自启、升级、在程序里更新、卸载。在打包的环境里运行::

    python packaging/smoke.py

文件都装到临时的用户目录里。开机自启和卸载信息写在注册表里，那里没有第二份，
所以电脑上已经装了 RUC-Score 时不运行。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import winreg
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

SETUP = Path(__file__).resolve().parent.parent / "dist/RUC-Score-Setup.exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\RUC-Score_is1"
QUIET = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
LONG_AGO = 978_307_200
"""2001 年。更新之前把程序的修改时间改成它，更新以后就认得出是不是原来那一份。"""


def main() -> None:
    if registered(RUN_KEY, "RUC-Score") or registered(UNINSTALL_KEY, "UninstallString"):
        sys.exit("这台电脑上已经装了 RUC-Score，先卸载再检查")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        profile = Path(folder).resolve()
        os.environ["USERPROFILE"] = str(profile)  # 桌面、开始菜单、程序和数据都跟着它走
        os.environ.pop("RUC_SCORE_HOME", None)
        program = profile / "AppData/Local/Programs/RUC-Score"
        try:
            walk(profile, program)
        finally:
            uninstaller = program / "unins000.exe"
            if uninstaller.exists():
                subprocess.run([str(uninstaller), *QUIET], timeout=180)


def walk(profile: Path, program: Path) -> None:
    data = profile / ".ruc-score"
    shortcuts = [
        profile / "Desktop/RUC-Score.lnk",
        profile / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/RUC-Score.lnk",
    ]

    step("安装")
    run(SETUP, *QUIET)
    for path in (program / "RUC-Score.exe", program / "LICENSES.txt", *shortcuts):
        check(path.exists(), f"没有 {path}")
    at_startup = registered(RUN_KEY, "RUC-Score")
    check(str(program).lower() in at_startup.lower(), f"开机自启的命令不对：{at_startup!r}")

    step("开机后在后台启动")
    first = start(at_startup, data)
    state = ask(first["url"], "GET", "/api/state")
    check(state["autostart"], "设置里显示没有开机自启")
    print("  版本", state["version"])
    check((data / "config.toml").exists(), "第一次启动没有写好默认设置")
    # 这个端口上什么也没有，能说清楚连不上，就说明连接服务器要用的组件都在
    nobody = {"address": "127.0.0.1", "port": "1", "user": "root"}
    answer = ask(first["url"], "POST", "/api/server/look", nobody)
    check("端口上没有 SSH" in answer.get("error", ""), f"连接服务器的组件不对：{answer}")

    step("正在运行时升级")
    mark(program)
    run(SETUP, *QUIET)
    check(not (data / "panel.json").exists(), "旧的程序没有退出")
    check(replaced(program), "没有换成新的")

    step("再次启动，打开窗口")
    second = start(at_startup, data)
    run(program / "RUC-Score.exe")  # 等于双击图标
    print("  ", window(data))
    check(ask(second["url"], "GET", "/api/state")["version"] == state["version"], "版本变了")

    with github(profile):
        step("在程序里更新")
        run(program / "RUC-Score.exe", "web", "--stop")
        mark(program)
        check(update(start(at_startup, data), data), "安装日志里没有说装好了")
        check(replaced(program), "没有换成新的")

        step("更新到一半出了问题")
        mark(program)
        blocked = program / "LICENSES.txt"
        blocked.unlink()
        blocked.mkdir()  # 换成同名的文件夹，安装程序写到这里就会失败
        check(not update(json.loads((data / "panel.json").read_text("utf-8")), data), "本该失败")
        check(not replaced(program), "没有换回原来的")

    step("上次更新到一半断了电，这次又没装上")
    run(program / "RUC-Score.exe", "web", "--stop")
    cut_short(program)
    check(subprocess.run([str(SETUP), *QUIET], timeout=180).returncode, "本该失败")
    check(not replaced(program), "没有换回原来的")

    step("又断了一次电，这次装上了")
    cut_short(program)
    blocked.rmdir()
    run(SETUP, *QUIET)
    check(replaced(program), "没有换成新的")
    start(at_startup, data)

    step("正在运行时卸载")
    run(program / "unins000.exe", *QUIET)
    # 干活的是它复制出来的那一份，它自己早早就退出了。删掉文件夹以后，那边也还差几步
    wait(lambda: not running("_unins.tmp"), "卸载程序没有退出")
    check(not program.exists(), "程序的文件夹还在")
    for path in shortcuts:
        check(not path.exists(), f"{path} 还在")
    check(not registered(RUN_KEY, "RUC-Score"), "开机自启还在")
    check(not registered(UNINSTALL_KEY, "UninstallString"), "卸载信息还在")
    check((data / "config.toml").exists(), "没有问就删掉了数据")
    print("都没问题")


def start(command: str, data: Path) -> dict[str, Any]:
    """按注册表里的命令启动，返回面板的地址这些信息。"""
    began = time.monotonic()
    subprocess.Popen(command)
    panel: dict[str, Any] = wait(lambda: json.loads((data / "panel.json").read_text("utf-8")))
    print(f"  {time.monotonic() - began:.1f} 秒后可以用了")
    return panel


def update(panel: dict[str, Any], data: Path) -> bool:
    """在正在运行的程序里点「更新」，等它重新打开。返回有没有装上。"""
    url = panel["url"]
    wait(lambda: ask(url, "GET", "/api/state")["update"], "程序不能自己更新")
    print("  找到新版本", ask(url, "POST", "/api/update")["version"])

    def ready() -> bool:
        return bool(ask(url, "GET", "/api/state")["update"]["phase"] == "ready")

    wait(ready, "没有下载好")
    ask(url, "POST", "/api/app/update")
    began = time.monotonic()

    def reopened() -> Any:
        found = json.loads((data / "panel.json").read_text("utf-8"))
        return found if found["pid"] != panel["pid"] else None

    again = wait(reopened, "没有重新打开")
    print(f"  {time.monotonic() - began:.1f} 秒后重新打开了")
    check(ask(again["url"], "GET", "/api/state")["version"], "重新打开以后不能用")
    log = max((data / "update").glob("install-*.log"), key=lambda one: one.stat().st_mtime)
    return "Installation process succeeded." in log.read_text("utf-8", "replace")


def mark(program: Path) -> None:
    """给现在的文件做上记号。新旧两份的内容一样，不做记号就分不出来。"""
    os.utime(program / "RUC-Score.exe", (LONG_AGO, LONG_AGO))
    (program / "_internal/marked").touch()


def replaced(program: Path) -> bool:
    """做了记号的文件有没有换成新的。不管换没换，都要是完整的一份，也只有这一份。"""
    check(not list(program.glob("*.old")), "挪到一边的文件还在")
    check((program / "_internal/python313.dll").exists(), "程序不完整")
    new = (program / "RUC-Score.exe").stat().st_mtime != LONG_AGO
    check(new != (program / "_internal/marked").exists(), "程序一半新一半旧")
    return new


def cut_short(program: Path) -> None:
    """弄成更新到一半断了电的样子：旧的挪到了一边，新的才写了一点。"""
    for path in (program / "RUC-Score.exe", program / "_internal"):
        wait(partial(path.rename, f"{path}.old"), "程序没有退出")
    (program / "RUC-Score.exe").write_bytes(b"MZ")
    (program / "_internal").mkdir()


@contextlib.contextmanager
def github(folder: Path) -> Iterator[None]:
    """冒充 GitHub，把刚打好的安装程序说成是新版本。

    程序里的地址改不了，所以让它经过代理连到这里，再让它信任这里临时签发的证书。
    """
    setup = SETUP.read_bytes()
    address = f"/JackXing875/FxxkRUC/releases/download/v99.0.0/{SETUP.name}"
    checksum = f"{hashlib.sha256(setup).hexdigest()}  {SETUP.name}\n"
    found = {address: setup, f"{address}.sha256": checksum.encode()}
    trusted = folder / "github.pem"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate(trusted))

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_CONNECT(self) -> None:
            if self.path != "github.com:443":
                self.send_error(403)
                return
            self.send_response(200)
            self.end_headers()
            self.connection = context.wrap_socket(self.connection, server_side=True)
            self.rfile, self.wfile = (self.connection.makefile(mode) for mode in ("rb", "wb"))

        def do_HEAD(self) -> None:
            self.send_response(302 if self.path.endswith("/latest") else 200)
            self.send_header("Location", "/JackXing875/FxxkRUC/releases/tag/v99.0.0")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            body = found.get(self.path, b"")
            self.send_response(200 if body else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    settings = {
        "HTTPS_PROXY": f"http://127.0.0.1:{server.server_port}",
        "REQUESTS_CA_BUNDLE": str(trusted),
    }
    os.environ.update(settings)
    try:
        yield
    finally:
        for name in settings:
            del os.environ[name]
        server.shutdown()


def certificate(path: Path) -> Path:
    """给 github.com 签一张只在这里有用的证书，和私钥放在一个文件里。"""
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "github.com")])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("github.com")]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path.write_bytes(made.public_bytes(serialization.Encoding.PEM) + private)
    return path


def window(data: Path) -> str:
    """窗口打开了，或者没有 WebView2、改用了浏览器。"""
    log = data / "ruc-score.log"

    def seen() -> str:
        if running("RUC-Score.exe", "/FI", "WINDOWTITLE eq RUC-Score"):
            return "窗口打开了"
        instead = "没有找到 WebView2" in log.read_text("utf-8")
        return "没有 WebView2，改用了浏览器" if instead else ""

    return str(wait(seen, "窗口没有打开"))


def running(name: str, *more: str) -> bool:
    """有没有叫这个名字的程序在运行。"""
    command = ["tasklist", "/NH", "/FI", f"IMAGENAME eq {name}", *more]
    return name.encode() in subprocess.run(command, capture_output=True, check=True).stdout


def ask(url: str, method: str, path: str, body: dict[str, str] | None = None) -> Any:
    """面板的回答。它说做不了的话，返回的是原因。"""
    headers = {"X-RUC-Score": "1", "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body else None
    request = urllib.request.Request(url + path, data, headers, method=method)
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with direct.open(request, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        if exc.code != 400:
            raise
        return json.load(exc)


def registered(key: str, name: str) -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as opened:
            return str(winreg.QueryValueEx(opened, name)[0])
    except OSError:
        return ""


def wait(ready: Callable[[], Any], problem: str = "等了 60 秒，程序没有启动") -> Any:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if result := ready():
                return result
        except (OSError, ValueError):
            pass
        time.sleep(0.1)
    sys.exit(problem)


def run(*command: str | Path) -> None:
    code = subprocess.run([str(part) for part in command], timeout=180).returncode
    check(code == 0, f"{Path(command[0]).name} 退出码 {code}")


def check(right: object, problem: str) -> None:
    if not right:
        sys.exit(problem)


def step(name: str) -> None:
    print(name, flush=True)


if __name__ == "__main__":
    main()
