"""打包 Windows 安装程序，得到 ``dist/RUC-Score-Setup.exe``。

需要 Windows、Python 3.13 和 Inno Setup 6.7 以上，最好在新建的虚拟环境里::

    pip install --no-deps --require-hashes -r packaging/requirements.txt
    python packaging/build.py
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import tomlkit
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
BORROWED = {"pywebview"}
"""只取其中 WebView2 的组件，它自己的代码和依赖都不打包。"""


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    (BUILD / "LICENSES.txt").write_text(licenses(), encoding="utf-8-sig")
    run(
        *(sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN"),
        *("--distpath", BUILD / "app", "--workpath", BUILD / "work"),
        ROOT / "packaging/ruc-score.spec",
    )
    run(compiler(), "/Qp", f"/DVersion={version()}", ROOT / "packaging/installer.iss")
    print(ROOT / "dist/RUC-Score-Setup.exe")


def version() -> str:
    text = (ROOT / "src/ruc_score/__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "(.+)"', text)
    if not found:
        sys.exit("src/ruc_score/__init__.py 里没有版本号")
    return found[1]


def compiler() -> str:
    folder = Path(os.environ.get("PROGRAMFILES(X86)", "C:/")) / "Inno Setup 6"
    found = os.environ.get("ISCC") or shutil.which("ISCC", path=f"{folder};{os.environ['PATH']}")
    return found or sys.exit("没有找到 Inno Setup，请从 https://jrsoftware.org/isdl.php 安装")


def run(*command: str | Path) -> None:
    subprocess.run([str(part) for part in command], check=True)


# ---- 许可证 ----


def licenses() -> str:
    """随程序一起分发的软件，以及它们的许可证。"""
    entries = [("RUC-Score", (ROOT / "LICENSE").read_text(encoding="utf-8")), python()]
    webview2 = ROOT / "packaging/webview2-license.txt"
    entries.append(("Microsoft Edge WebView2 SDK", webview2.read_text(encoding="utf-8")))
    fonts = ROOT / "src/ruc_score/web/static/fonts/OFL.txt"
    entries.append(("Poppins", fonts.read_text(encoding="utf-8")))
    for name in sorted(bundled(), key=str.lower):
        found = metadata.distribution(name)
        source = f"源代码：https://pypi.org/project/{found.name}/{found.version}/"
        entries.append((f"{found.name} {found.version}", f"{source}\n\n{license_of(found)}"))
    rule = "=" * 72
    return "\n\n".join(f"{rule}\n{name}\n{rule}\n\n{text.strip()}" for name, text in entries) + "\n"


def bundled() -> set[str]:
    """用到的 Python 包：本项目的依赖，以及依赖的依赖。"""
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    project = tomlkit.parse(text).unwrap()["project"]
    direct = [*project["dependencies"], *project["optional-dependencies"]["desktop"]]
    waiting = needed(direct, set())
    found: set[str] = set()
    while waiting:
        one = waiting.pop()
        name = canonicalize_name(one.name)
        if name not in found | BORROWED:
            found.add(name)
            waiting += needed(metadata.requires(name) or [], one.extras)
    return found


def needed(lines: list[str], extras: set[str]) -> list[Requirement]:
    """在这台电脑上用得到的。``extras`` 是另外要的可选组件，例如 ``asyncssh[bcrypt]`` 里的。"""
    wanted = [Requirement(line) for line in lines]
    return [
        one
        for one in wanted
        if one.marker is None or any(one.marker.evaluate({"extra": e}) for e in ("", *extras))
    ]


def license_of(package: metadata.Distribution) -> str:
    names = ("LICENSE", "LICENCE", "COPYING", "NOTICE")
    files = [one for one in package.files or [] if one.name.upper().startswith(names)]
    texts = [Path(str(one.locate())).read_text(encoding="utf-8") for one in sorted(files)]
    if not texts:
        sys.exit(f"{package.name} 没有附带许可证")
    return "\n\n".join(texts)


def python() -> tuple[str, str]:
    for name in ("LICENSE.txt", "LICENSE_PYTHON.txt"):
        path = Path(sys.base_prefix) / name
        if path.exists():
            return f"Python {sys.version.split()[0]}", path.read_text(encoding="utf-8")
    sys.exit(f"{sys.base_prefix} 里没有 Python 的许可证")


if __name__ == "__main__":
    main()
