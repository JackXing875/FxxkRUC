"""把打好的安装程序走一遍：安装、开机自启、升级、卸载。只用标准库::

    python packaging/smoke.py

文件都装到临时的用户目录里。开机自启和卸载信息写在注册表里，那里没有第二份，
所以电脑上已经装了 RUC-Score 时不运行。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import winreg
from collections.abc import Callable
from pathlib import Path
from typing import Any

SETUP = Path(__file__).resolve().parent.parent / "dist/RUC-Score-Setup.exe"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\RUC-Score_is1"
QUIET = ("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")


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
    check("127.0.0.1:1" in answer.get("error", ""), f"连接服务器的组件不对：{answer}")

    step("正在运行时升级")
    run(SETUP, *QUIET)
    check(not (data / "panel.json").exists(), "旧的程序没有退出")

    step("再次启动，打开窗口")
    second = start(at_startup, data)
    run(program / "RUC-Score.exe")  # 等于双击图标
    print("  ", window(data))
    check(ask(second["url"], "GET", "/api/state")["version"] == state["version"], "版本变了")

    step("正在运行时卸载")
    run(program / "unins000.exe", *QUIET)
    wait(lambda: not program.exists(), "程序的文件夹还在")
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


def window(data: Path) -> str:
    """窗口打开了，或者没有 WebView2、改用了浏览器。"""
    found = "tasklist", "/FI", "WINDOWTITLE eq RUC-Score", "/FI", "IMAGENAME eq RUC-Score.exe"
    log = data / "ruc-score.log"

    def seen() -> str:
        listed = subprocess.run([*found, "/NH"], capture_output=True, check=True).stdout
        if b"RUC-Score.exe" in listed:
            return "窗口打开了"
        instead = "没有找到 WebView2" in log.read_text("utf-8")
        return "没有 WebView2，改用了浏览器" if instead else ""

    return str(wait(seen, "窗口没有打开"))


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
