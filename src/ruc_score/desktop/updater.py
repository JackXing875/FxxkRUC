"""桌面版自己更新：GitHub 上有了新版本就先下载好，等本人点「更新」再装。

装的时候安装程序会请这个程序退出，换好文件再打开，见 ``packaging/installer.iss``。
没装上的话，它会把原来的放回去、重新打开，所以不管成没成，查分都会接着运行。
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, Thread
from typing import Literal

from ruc_score import update
from ruc_score.errors import ConfigError, NetworkError
from ruc_score.monitor import nap
from ruc_score.storage import delete, write_private

FIRST_SECONDS = 60
"""启动后先等一会儿，刚开机时可能还没有联网。"""
EVERY_SECONDS = 24 * 3600
RETRY_SECONDS = (5 * 60, 30 * 60, 3 * 3600)
"""连不上 GitHub，或者下载到一半断了，隔多久再试。"""
MARK = "installing"
"""正在装哪个版本，记在这个文件里。重新打开以后，靠它知道装上了没有。"""

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Progress:
    """新版本准备到哪一步了，显示在页面上。"""

    version: str = ""
    """空的就是没有新版本。"""
    phase: Literal["waiting", "downloading", "ready", "installing"] = "waiting"
    done: float = 0.0
    """下载了几成。"""
    problem: str = ""


class Stopped(Exception):
    """程序要退出了，不下载了。"""


class Updater:
    def __init__(self, folder: Path, changed: Callable[[], None] = lambda: None) -> None:
        self.progress = Progress()
        self._folder = folder
        self._changed = changed
        """准备到了下一步，或者出了问题。下载了多少不算。"""
        self._setup, self._checksum = Path(), ""
        """下载好的安装程序，和它应该是多少的校验值。准备好了才有。"""
        self._due = 0.0
        self._failures = 0
        self._wake = Event()
        self._stopping = Event()

    @staticmethod
    def fits() -> bool:
        """是用安装程序装的，才能替本人更新。"""
        installed = Path(sys.executable).with_name("unins000.exe").exists()
        return sys.platform == "win32" and getattr(sys, "frozen", False) and installed

    def attempted(self) -> str:
        """上次点「更新」要装的是哪个版本，没点过就是空的。和现在的版本不一样，就是没装上。"""
        mark = self._folder / MARK
        if not mark.exists():
            return ""
        version = mark.read_text(encoding="utf-8")
        delete(mark)
        return version

    # ---- 找新版本，下载 ----

    def run(self) -> None:
        """每天看一次，直到 :meth:`stop`。"""
        self._due = time.time() + FIRST_SECONDS
        while not self._stopping.is_set():
            nap(lambda: self._due, self._wake, time.time)
            self._wake.clear()
            if not self._stopping.is_set():
                self._due = time.time() + self.look()

    def hurry(self, version: str) -> None:
        """看到了这个新版本，不用等到明天，现在就下载。"""
        if not self._settled(version):
            self._become(Progress(version, "downloading"))
            self._wake.set()

    def stop(self) -> None:
        self._stopping.set()
        self._wake.set()

    def look(self) -> float:
        """看一次有没有新版本，有就下载好。返回过多久再来看。"""
        problem, again = "", RETRY_SECONDS[min(self._failures, len(RETRY_SECONDS) - 1)]
        try:
            version = update.newer_version()
            if not self._settled(version):
                self._prepare(version)
        except Stopped:
            return EVERY_SECONDS
        except update.Unfit as exc:  # 再下一遍多半还是这样，明天再说，别白费流量
            problem, again = str(exc), EVERY_SECONDS
        except NetworkError as exc:
            problem = str(exc)
        except OSError as exc:
            problem = f"存不下安装程序（{exc.strerror}）"
        if not problem:
            self._failures = 0
            return EVERY_SECONDS
        log.info("没有准备好新版本：%s", problem)
        self._failures += 1
        if self.progress.phase not in {"ready", "installing"}:
            self._become(replace(self.progress, phase="waiting", problem=problem))
        return again

    def _settled(self, version: str) -> bool:
        """这个版本已经下载好了，或者正在安装，不用再管。"""
        now = self.progress
        return now.phase == "installing" or (now.phase, now.version) == ("ready", version)

    def _prepare(self, version: str) -> None:
        self._tidy(version)
        if not version:
            self._become(Progress())
            return
        self._become(Progress(version, "downloading"))
        self._checksum = update.expected_sum(version)
        self._setup = update.download(version, self._checksum, self._folder, self._report)
        log.info("新版本 %s 下载好了", version)
        self._become(Progress(version, "ready", 1))

    def _report(self, done: float) -> None:
        if self._stopping.is_set():
            raise Stopped
        self.progress = replace(self.progress, done=done)

    def _become(self, progress: Progress) -> None:
        self.progress = progress
        self._changed()

    def _tidy(self, keep: str) -> None:
        """只留下这个版本的文件，别的都删掉。"""
        for one in self._folder.glob("*"):
            if not keep or keep not in one.name:
                try:
                    delete(one)
                except OSError:  # 刚装完，安装程序自己可能还没有退干净，下次再删
                    log.debug("还删不掉 %s", one.name)

    # ---- 安装 ----

    def install(self) -> None:
        """运行下载好的安装程序。它会请这个程序退出，装好以后再打开。"""
        found = self.progress
        if found.phase != "ready":
            raise ConfigError("正在更新" if found.phase == "installing" else "新版本还没有准备好")
        # 可能下载好以后隔了几天才点
        if not self._setup.is_file() or update.actual_sum(self._setup) != self._checksum:
            self._become(Progress(found.version, "downloading"))
            self._wake.set()
            raise ConfigError("下载好的安装程序不见了，或者被改动过，正在重新下载")
        self._become(replace(found, phase="installing", problem=""))
        Thread(target=self._install, args=(found.version,), name="install", daemon=True).start()

    def _install(self, version: str) -> None:
        """装上的话，这个程序会被请走，等不到结果。能等到的，就是没装上。"""
        mark = self._folder / MARK
        try:
            write_private(mark, version.encode())
            problem = f"安装程序中途退出了，代码 {self._launch(version)}"
        except OSError as exc:  # 例如被 Windows 的「智能应用控制」拦下
            problem = f"安装程序运行不了，{exc.strerror}"
        log.error("没有更新到 %s：%s", version, problem)
        delete(mark)
        self._become(Progress(version, "ready", 1, problem))

    def _launch(self, version: str) -> int:
        """运行安装程序，等它结束。"""
        command = [
            *(str(self._setup), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/update=yes"),
            f"/DIR={Path(sys.executable).parent}",
            f"/LOG={self._folder / f'install-{version}.log'}",
        ]
        # 新版本由它打开，环境变量会一路带过去。打包工具留给这个程序自己看的，不能带
        clean = {name: value for name, value in os.environ.items() if not name.startswith("_PYI_")}
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        return subprocess.Popen(command, env=clean, creationflags=flags).wait()  # noqa: S603
