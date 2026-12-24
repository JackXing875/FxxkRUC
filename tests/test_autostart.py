from __future__ import annotations

import plistlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ruc_score import autostart
from ruc_score.errors import RucScoreError

ARGS = ["-m", "ruc_score", "web", "--no-browser"]


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[list[str]]:
    """不真的执行系统命令，也不碰真实的用户目录。"""
    recorded: list[list[str]] = []

    def run(args: tuple[str, ...], **_: Any) -> subprocess.CompletedProcess[str]:
        recorded.append(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", lambda args, **_: recorded.append(list(args)))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return recorded


def test_linux(calls: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    autostart.enable(tmp_path / "ruc-score.log")
    unit = tmp_path / ".config/systemd/user/ruc-score.service"
    assert '"-m" "ruc_score" "web" "--no-browser"' in unit.read_text(encoding="utf-8")
    assert calls[-1] == ["systemctl", "--user", "restart", "ruc-score.service"]
    assert autostart.disable()
    assert not unit.exists()
    assert not autostart.disable()


def test_macos(calls: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    autostart.enable(tmp_path / "logs/ruc-score.log")
    (path,) = (tmp_path / "Library/LaunchAgents").iterdir()
    agent = plistlib.loads(path.read_bytes())
    assert agent["ProgramArguments"][1:] == ARGS
    assert agent["RunAtLoad"] is True
    assert calls[-1] == ["launchctl", "load", "-w", str(path)]
    assert autostart.disable()
    assert not path.exists()


@pytest.fixture
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """换成测试用的注册表项，不动真的开机自启。给出「任务管理器」那一项的路径。"""
    if sys.platform != "win32":
        pytest.skip("注册表只有 Windows 才有")
    else:
        import winreg

        base = rf"Software\RUC-Score-Test-{tmp_path.name}"
        monkeypatch.setattr(autostart, "RUN_KEY", rf"{base}\Run")
        monkeypatch.setattr(autostart, "APPROVED_KEY", rf"{base}\Approved")
        for name in ("Run", "Approved"):
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{base}\{name}").Close()
        yield rf"{base}\Approved"
        for name in (r"\Run", r"\Approved", ""):
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + name)


def registered() -> str:
    if sys.platform == "win32":
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, autostart.NAME)[0])
    return ""


def test_windows(calls: list[list[str]], registry: str, tmp_path: Path) -> None:
    autostart.enable(tmp_path / "ruc-score.log")
    assert registered().endswith(" ".join(ARGS))
    assert calls == [autostart.command()]
    assert autostart.disable()
    assert not autostart.disable()


def test_packaged_program_starts_itself(
    calls: list[list[str]], registry: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Program Files\RUC-Score\RUC-Score.exe")
    autostart.enable(tmp_path / "ruc-score.log")
    assert calls == [[sys.executable, "app", "--hidden"]]
    assert registered() == f'"{sys.executable}" app --hidden'


def test_disabled_in_the_task_manager(registry: str) -> None:
    if sys.platform == "win32":
        import winreg

        def approve(first: int) -> None:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, registry) as key:
                state = bytes([first, *[0] * 11])
                winreg.SetValueEx(key, autostart.NAME, 0, winreg.REG_BINARY, state)

        assert not autostart.enabled()
        autostart.register()
        assert autostart.enabled()
        approve(2)
        assert autostart.enabled()
        approve(3)
        assert not autostart.enabled(), "在任务管理器里禁用了"
        autostart.register()
        assert autostart.enabled(), "重新打开以后，禁用要一起取消"


def test_failures_are_explained(
    calls: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")

    def refuse(args: Any, **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 1, "", "Failed to connect to bus\n")

    monkeypatch.setattr(subprocess, "run", refuse)
    with pytest.raises(RucScoreError, match="Failed to connect to bus"):
        autostart.enable(tmp_path / "ruc-score.log")

    def missing(*_: Any, **__: Any) -> None:
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(RucScoreError, match="没有 systemctl"):
        autostart.enable(tmp_path / "ruc-score.log")
