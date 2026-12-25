"""桌面版：自己的窗口，加上任务栏右边的图标。

窗口里显示的就是网页面板，所以两个版本的功能一样。关掉窗口后会继续在后台查分，
出分时弹出通知；要退出，就在图标上点右键。
"""

from __future__ import annotations

import contextlib
import logging
import sys
import webbrowser
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Thread
from typing import Protocol

from ruc_score import __version__, autostart, web
from ruc_score.config import Config
from ruc_score.desktop.memo import Memo
from ruc_score.desktop.updater import Updater
from ruc_score.errors import ConfigError, RucScoreError
from ruc_score.monitor import Result, Status
from ruc_score.notify import Message, desktop
from ruc_score.storage import claim, write_private
from ruc_score.wake import wake
from ruc_score.web.panel import Panel

TIP = 63
"""鼠标停在图标上时显示的字，还有通知的标题，Windows 最多收这么多个。"""

log = logging.getLogger(__name__)


def run(config: Config, *, hidden: bool = False, demo: bool = False) -> None:
    """运行桌面版，直到本人退出。``hidden`` 表示先不打开窗口，用于开机自启。"""
    start = _interface()
    if demo:
        App(config, start).run(hidden=hidden, demo=True)
        return
    with claim(config.home / "app.lock") as alone:
        if not alone:  # 已经在运行了，让它打开窗口就行
            if web.wait_until_running(config) and not hidden:
                wake(config.home, web.token_for(config))
            return
        web.stop(config)  # 网页版在后台开着就接过来，两个一起查没有意义
        _first_time(config)
        App(config, start).run(hidden=hidden)


@contextlib.contextmanager
def explaining() -> Iterator[None]:
    """没有终端可以显示错误时，用对话框说明。"""
    try:
        yield
    except RucScoreError as exc:
        if sys.platform == "win32" and sys.stderr is None:
            from ruc_score.desktop import win32

            win32.message_box(f"RUC-Score 没能启动。\n\n{exc}")
        raise


class Ui(Protocol):
    """窗口和图标。每个系统各写各的，Windows 的在 ``winforms.py``。

    除了 ``post`` 和 ``close``，都只能在界面自己的线程里调用。
    """

    def post(self, action: Callable[[], None]) -> None:
        """让界面的线程去做，不等它做完。"""

    def close(self) -> None:
        """收起窗口和图标，结束界面的线程。"""

    def status(self, *, news: bool, tip: str) -> None:
        """图标的样子，以及鼠标停在上面时显示的字。"""

    def balloon(self, title: str, text: str) -> None:
        """弹出通知，点了就打开窗口。"""

    def open(self, url: str, profile: Path) -> None:
        """打开窗口，已经开着就放到最前面。"""


class App:
    """把窗口、图标和面板接在一起，见 :class:`ruc_score.web.panel.Shell`。"""

    def __init__(self, config: Config, start: Callable[[App], Ui]) -> None:
        self._config = config
        self._panel: Panel | None = None
        self._url = ""
        self._asked = False
        """在图标的菜单里点过「立即检查」，有了结果要说一声。"""
        self.memo = Memo.load(config.home / "desktop.json")
        self.updater: Updater | None = None
        self._ui = start(self)

    def run(self, *, hidden: bool = False, demo: bool = False) -> None:
        desktop.present = self._notify
        try:
            with web.hosting(self._config, demo=demo, shell=self) as (self._url, self._panel):
                self.refresh()
                if not hidden:
                    self.show()
                if Updater.fits() and not demo:
                    self._keep_up_to_date()
                web.wait(self._panel)
        finally:
            desktop.present = None
            if self.updater:
                self.updater.stop()
            self._ui.close()
        log.info("已退出")

    # ---- 面板告诉我们的 ----

    def show(self) -> None:
        profile = self._config.home / "webview"
        self._ui.post(lambda: self._ui.open(self._url, profile))

    def refresh(self, result: Result | None = None) -> None:
        panel = self._panel
        if panel is None:  # 还在启动，启动好了会再来一次
            return
        news = panel.unseen()
        tip = self._tip(panel, news)
        self._ui.post(lambda: self._ui.status(news=news > 0, tip=tip))
        if result and self._asked:
            self._asked = False
            self._answer(result)

    # ---- 界面上点的 ----

    def check(self) -> None:
        if self._panel:
            self._asked = True
            Thread(target=self._panel.check_soon, daemon=True).start()  # 在服务器上的话要等一下

    def browse(self) -> None:
        webbrowser.open(self._url)

    def update(self) -> None:
        if self._panel:
            try:
                self._panel.install_update()
            except RucScoreError as exc:
                self._say("现在还不能更新", str(exc))

    def quit(self) -> None:
        if self._panel:
            self._panel.leaving.set()

    @property
    def newer(self) -> str:
        """下载好了、随时可以装的新版本。"""
        found = self.updater.progress if self.updater else None
        return found.version if found and found.phase == "ready" else ""

    @property
    def continues(self) -> bool:
        """退出以后，查分和选课还在服务器上运行。"""
        server = self._panel.server if self._panel else None
        return server is not None and server.running

    def starts_with_windows(self) -> bool:
        return autostart.enabled()

    def start_with_windows(self, on: bool) -> None:
        autostart.register() if on else autostart.disable()

    def window_closed(self) -> None:
        if self._panel is None or self._panel.leaving.is_set() or self.memo.noticed:
            return
        self.memo.noticed = True
        self.memo.save()
        self._ui.balloon(
            "RUC-Score 还在后台运行",
            "再打开或者退出，都点任务栏右边的这个图标，它可能收在「^」里。",
        )

    # ---- 更新 ----

    def _keep_up_to_date(self) -> None:
        self.updater = updater = Updater(self._config.home / "update", self._offer)
        wanted = updater.attempted()
        if wanted == __version__:
            self._say(f"已经更新到 {wanted}", "查分和选课接着进行。")
        elif wanted:
            self._say(f"没有更新到 {wanted}", f"现在还是 {__version__}，可以过一会儿再试。")
        Thread(target=updater.run, name="updater", daemon=True).start()

    def _offer(self) -> None:
        """新版本下载好了，说一声，一个版本只说一次。"""
        found = self.updater.progress if self.updater else None
        if not found or found.phase != "ready":
            return
        if found.problem:
            self._say(f"没有更新到 {found.version}", f"{found.problem}。")
        elif self.memo.offered != found.version:
            self.memo.offered = found.version
            self.memo.save()
            self._say(f"RUC-Score {found.version} 可以更新了", "点这里打开窗口，再点「更新」。")

    # ---- 说些什么 ----

    def _notify(self, message: Message) -> None:
        self._say(message.title, desktop.brief(message))

    def _say(self, title: str, text: str) -> None:
        self._ui.post(lambda: self._ui.balloon(title, text))

    def _answer(self, result: Result) -> None:
        if result.status is Status.LOGIN_REQUIRED:
            self._say("要先登录教务系统", "点这里打开窗口。")
        elif not result.ok:
            self._say("这次没查成", result.message)
        elif result.status is not Status.UPDATED:
            self._say("没有新成绩", "")
        elif self._panel and "desktop" not in self._panel.monitor.notifier.channels:
            self._say("有新成绩", "点这里打开看看。")

    def _tip(self, panel: Panel, news: int) -> str:
        found = f"{news} 门新成绩" if news else "没有新成绩"
        words = {
            "signed_out": "还没有登录",
            "expired": "登录过期了，查分停着",
            "unsure": panel.server.plight if panel.server else "",
            "ok": f"{found}，在服务器上运行" if panel.away else found,
        }
        tip = f"RUC-Score：{words[panel.standing()]}"
        left = panel.meter.left if panel.meter else ""
        both = f"{tip}\n校园网可用流量 {left}"
        return both if left and len(both) <= TIP else tip


def _interface() -> Callable[[App], Ui]:
    if sys.platform == "win32":
        try:
            from ruc_score.desktop import winforms
        except ImportError:
            raise ConfigError(
                "还缺桌面版要用的组件，请运行 "
                '`pip install "ruc-score[desktop] @ '
                'https://github.com/JackXing875/FxxkRUC/archive/HEAD.zip"`'
            ) from None
        except RuntimeError as exc:
            raise ConfigError(f"Windows 自带的 .NET 组件用不了：{exc}") from None
        return winforms.Ui
    else:
        raise ConfigError("桌面版目前只支持 Windows，请用 `ruc-score web`")


def _first_time(config: Config) -> None:
    """从没设置过的话，默认在电脑上弹出通知，装好登录完就能用。"""
    if config.notify or config.read_only or config.path.exists():
        return
    write_private(config.path, b'[[notify]]\ntype = "desktop"\n')
    config.notify = [{"type": "desktop"}]
