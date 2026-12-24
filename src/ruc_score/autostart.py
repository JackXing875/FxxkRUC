"""开机自启：登录系统后，自动在后台运行。

三个系统各用自己的标准做法，都只影响当前用户，也都能在系统设置里看到和关掉。
"""

from __future__ import annotations

import contextlib
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Any

from ruc_score.errors import RucScoreError
from ruc_score.storage import private_dir

NAME = "RUC-Score"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
"""在任务管理器里禁用了哪些，记在这里。"""
AGENT = "io.github.jackxing875.ruc-score"
UNIT = "ruc-score.service"

PANEL = ("web", "--no-browser")
DESKTOP = ("app", "--hidden")


def command(arguments: tuple[str, ...] = PANEL) -> list[str]:
    """在后台运行本程序的命令。"""
    if getattr(sys, "frozen", False):  # 打包好的桌面版，自己就是一个程序
        return [sys.executable, *arguments]
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    if windowless.exists():  # 没有黑窗口的解释器，只有 Windows 才有
        python = windowless
    return [str(python), "-m", "ruc_score", *arguments]


def enable(log_file: Path) -> None:
    """登记开机自启，并立即在后台启动面板。"""
    if sys.platform == "win32":
        arguments = DESKTOP if getattr(sys, "frozen", False) else PANEL
        register(arguments)
        subprocess.Popen(  # noqa: S603
            command(arguments),
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
    elif sys.platform == "darwin":
        agent = {
            "Label": AGENT,
            "ProgramArguments": command(),
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},
            "StandardOutPath": str(log_file),
            "StandardErrorPath": str(log_file),
        }
        path = _agent_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        private_dir(log_file.parent)
        path.write_bytes(plistlib.dumps(agent))
        _run("launchctl", "unload", str(path), check=False)
        _run("launchctl", "load", "-w", str(path))
    else:
        path = _unit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_unit(), encoding="utf-8")
        _run("systemctl", "--user", "daemon-reload")
        _run("systemctl", "--user", "enable", UNIT)
        _run("systemctl", "--user", "restart", UNIT)


def register(arguments: tuple[str, ...] = DESKTOP) -> None:
    """只登记，不启动。桌面版自己已经在运行了。"""
    if sys.platform == "win32":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            line = subprocess.list2cmdline(command(arguments))
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, line)
        # 在任务管理器里禁用过的，光登记不会生效
        with (
            contextlib.suppress(FileNotFoundError),
            winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, APPROVED_KEY, access=winreg.KEY_SET_VALUE
            ) as key,
        ):
            winreg.DeleteValue(key, NAME)


def enabled() -> bool:
    """开机时会不会自动启动。在任务管理器里禁用了，就不算。"""
    on = False
    if sys.platform == "win32":
        import winreg

        def read(path: str) -> Any:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                    return winreg.QueryValueEx(key, NAME)[0]
            except FileNotFoundError:
                return None

        approved = read(APPROVED_KEY)
        on = read(RUN_KEY) is not None and not (approved and approved[0] & 1)
    return on


def disable() -> bool:
    """取消开机自启；原本就没有开启时返回 ``False``。"""
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY, access=winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, NAME)
        except FileNotFoundError:
            return False
        return True
    elif sys.platform == "darwin":
        return _remove(_agent_path(), "launchctl", "unload", "-w", str(_agent_path()))
    else:
        return _remove(_unit_path(), "systemctl", "--user", "disable", "--now", UNIT)


def _remove(path: Path, *deactivate: str) -> bool:
    if not path.exists():
        return False
    _run(*deactivate, check=False)
    path.unlink()
    return True


def _agent_path() -> Path:
    return Path.home() / "Library/LaunchAgents" / f"{AGENT}.plist"


def _unit_path() -> Path:
    return Path.home() / ".config/systemd/user" / UNIT


def _unit() -> str:
    quoted = " ".join('"' + part.replace("%", "%%") + '"' for part in command())
    return f"""\
[Unit]
Description=RUC-Score 成绩监控

[Service]
ExecStart={quoted}
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
"""


def _run(*args: str, check: bool = True) -> None:
    try:
        done = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
    except FileNotFoundError:
        raise RucScoreError(f"这个系统没有 {args[0]}，请自行安排开机启动") from None
    if check and done.returncode:
        raise RucScoreError(f"{args[0]} 执行失败：{(done.stderr or done.stdout).strip()}")
