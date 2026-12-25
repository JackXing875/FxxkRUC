"""打包和发布用的文件要和程序对得上。打包本身由 GitHub Actions 检查，见 windows.yml。"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest
import tomlkit
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from ruc_score import __version__, autostart, update
from test_ci_state import BASH

ROOT = Path(__file__).parents[1]
WINDOWS = {"sys_platform": "win32", "python_version": "3.13", "extra": ""}


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_installer_and_program_agree() -> None:
    """安装程序里可以打开开机自启，卸载时要能关掉在程序里打开的，两边必须是同一处。"""
    installer = read("packaging/installer.iss")
    defined = dict(re.findall(r'^#define (\w+) "(.+)"$', installer, flags=re.M))
    assert defined["Name"] == autostart.NAME
    assert defined["RunKey"] == autostart.RUN_KEY
    assert defined["ApprovedKey"] == autostart.APPROVED_KEY
    command = rf'""{{app}}\{{#Name}}.exe"" {" ".join(autostart.DESKTOP)}'
    assert f'ValueData: "{command}"' in installer


def test_locked_versions_fit() -> None:
    """改了 pyproject.toml 里的依赖，要重新锁定打包用的版本，命令在 requirements.in 里。"""
    project = tomlkit.parse(read("pyproject.toml")).unwrap()["project"]
    locked = dict(re.findall(r"^([\w.-]+)==(\S+)", read("packaging/requirements.txt"), flags=re.M))
    for line in [*project["dependencies"], *project["optional-dependencies"]["desktop"]]:
        needed = Requirement(line)
        if needed.marker is None or needed.marker.evaluate(WINDOWS):
            assert locked[canonicalize_name(needed.name)] in needed.specifier, line


def test_download_links_match_the_installer() -> None:
    installer = read("packaging/installer.iss")
    assert "OutputBaseFilename={#Name}-Setup\n" in installer
    assert f"{autostart.NAME}-Setup.exe" == update.SETUP
    links = re.findall(r"https://\S+/releases/latest/\S+?(?=[\"\)])", read("README.md"))
    assert set(links) == {f"{update.RELEASES}/download/{update.SETUP}"}


def test_program_can_update_itself() -> None:
    """程序认得发布页上的校验值，安装程序认得是从程序里点的「更新」。"""
    assert f"sha256sum {update.SETUP} >{update.CHECKSUM}\n" in read(".github/workflows/release.yml")
    assert "{param:update|no}" in read("packaging/installer.iss")


@pytest.mark.skipif(BASH is None, reason="需要 git 和 bash")
def test_release_notes() -> None:
    def notes(tag: str) -> subprocess.CompletedProcess[str]:
        command = [str(BASH), "scripts/release-notes.sh", tag]
        return subprocess.run(command, cwd=ROOT, capture_output=True, encoding="utf-8", check=False)

    done = notes(f"v{__version__}")
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("Windows 上请下载 **RUC-Score-Setup.exe**")
    assert "\n## " not in done.stdout, "只要这一版的"
    assert notes("v0.0.1").returncode == 1


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 上才有打包好的程序")
def test_launcher_goes_the_short_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """已经在运行时，双击图标不用载入整个程序。"""
    import runpy

    from ruc_score import wake

    monkeypatch.setattr(sys, "argv", ["RUC-Score.exe"])
    monkeypatch.setattr(wake, "wake", lambda _: True)
    monkeypatch.setitem(sys.modules, "ruc_score.cli", None)
    with pytest.raises(SystemExit) as left:
        runpy.run_path(str(ROOT / "packaging/launch.py"))
    assert not left.value.code
