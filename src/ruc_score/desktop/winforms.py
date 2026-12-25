"""窗口和任务栏右边的图标，用 Windows 自带的 WinForms 和 WebView2 搭成。

界面全在同一个线程里，别的线程通过 :meth:`Ui.post` 托它办事。
"""

# ruff: noqa: E402  要先载入 .NET 的组件，才能从里面导入
from __future__ import annotations

import ctypes
import functools
import importlib.util
import logging
import sys
import sysconfig
import webbrowser
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread
from typing import TYPE_CHECKING, Any

assert sys.platform == "win32"  # noqa: S101  类型检查会跳过别的系统

import clr

from ruc_score.desktop import TIP, win32
from ruc_score.desktop.memo import Memo
from ruc_score.errors import ConfigError

if TYPE_CHECKING:
    from ruc_score.desktop import App


def _components() -> Path:
    """WebView2 的组件。平时用 pywebview 里带的那份，打包时会一起放进程序的文件夹。"""
    if bundled := getattr(sys, "_MEIPASS", ""):
        return Path(bundled) / "webview2"
    package = importlib.util.find_spec("webview")
    if package is None or not package.origin:
        raise ImportError("缺少 pywebview")
    return Path(package.origin).parent / "lib"


def _load() -> None:
    folder = _components()
    kind = {"win32": "win-x86", "win-arm64": "win-arm64"}.get(sysconfig.get_platform(), "win-x64")
    loader = folder / "runtimes" / kind / "native" / "WebView2Loader.dll"
    ctypes.WinDLL(str(loader))  # 先载入，组件自己找的话只认程序所在的文件夹
    for name in ("Core", "WinForms"):
        clr.AddReference(str(folder / f"Microsoft.Web.WebView2.{name}.dll"))
    for name in ("System.Windows.Forms", "System.Drawing", "System.Threading"):
        clr.AddReference(name)


_load()

from Microsoft.Web.WebView2.Core import CoreWebView2Environment, CoreWebView2ProcessFailedKind
from Microsoft.Web.WebView2.WinForms import CoreWebView2CreationProperties, WebView2
from System import Action, String, Uri
from System.Drawing import ColorTranslator, Icon, Rectangle, Size
from System.Threading import ApartmentState, ThreadStart
from System.Threading import Thread as NetThread
from System.Threading.Tasks import Task, TaskScheduler
from System.Windows.Forms import (
    Application,
    CloseReason,
    ContextMenu,
    Control,
    DockStyle,
    Form,
    FormStartPosition,
    FormWindowState,
    MenuItem,
    MouseButtons,
    NotifyIcon,
    Screen,
    SystemInformation,
    Timer,
    ToolTipIcon,
)

HERE = Path(__file__).parent
NAME = "RUC-Score"
PAPER = {False: ("#faf9f5", "#282722"), True: ("#252522", "#efede5")}
"""标题栏的底色和字色，和页面一致。键是「深色」。"""
MENU_KEPT = {"undo", "redo", "cut", "copy", "paste", "selectAll"}
"""右键菜单里留下的几项。后退、另存为这些是给浏览器用的。"""

log = logging.getLogger(__name__)


def guarded(action: Callable[..., None]) -> Callable[..., None]:
    """界面线程里出的错不能往外抛，否则 .NET 会弹出一个看不懂的对话框。"""

    @functools.wraps(action)
    def run(*args: Any) -> None:
        try:
            action(*args)
        except Exception:
            log.exception("界面出错")

    return run


class Ui:
    def __init__(self, app: App) -> None:
        self._app = app
        self._ready = Event()
        self._window: Window | None = None
        self._icons: dict[bool, Any] = {}
        self._failure: Exception | None = None
        thread = NetThread(ThreadStart(self._run))
        thread.SetApartmentState(ApartmentState.STA)
        thread.IsBackground = True
        thread.Name = "ui"
        thread.Start()
        self._thread = thread
        self._ready.wait()
        if self._failure:
            raise ConfigError(f"桌面版的界面打不开（{self._failure}），请先用 `ruc-score web`")

    def post(self, action: Callable[[], None]) -> None:
        """让界面线程去做，不等它做完。"""
        self._desk.BeginInvoke(Action(guarded(action)))

    def close(self) -> None:
        self.post(self._stop)
        self._thread.Join(5000)

    # ---- 以下都在界面线程里 ----

    def _run(self) -> None:
        try:
            self._build()
        except Exception as exc:
            log.exception("界面没能启动")
            self._failure = exc
            return
        finally:
            self._ready.set()
        Application.Run()

    def _build(self) -> None:
        win32.be_sharp()
        win32.allow_dark_menus()
        Application.EnableVisualStyles()
        self._desk = Control()
        self._desk.CreateControl()  # 看不见的控件，只用来把事情排进这个线程
        for news, name in ((False, "app.ico"), (True, "news.ico")):
            self._icons[news] = Icon(str(HERE / name), SystemInformation.SmallIconSize)
        self._tray = NotifyIcon()
        self._tray.ContextMenu = self._menu()
        self._tray.MouseClick += guarded(self._clicked)
        self._tray.BalloonTipClicked += guarded(lambda *_: self._app.show())

    def _menu(self) -> Any:
        app = self._app
        newer, startup, leave = MenuItem("更新"), MenuItem("开机自动启动"), MenuItem("退出")
        entries = [
            (MenuItem(f"打开 {NAME}"), app.show),
            (MenuItem("立即检查"), app.check),
            (MenuItem("在浏览器中打开"), app.browse),
            (MenuItem("-"), None),
            (newer, app.update),
            (startup, lambda: app.start_with_windows(not startup.Checked)),
            (MenuItem("-"), None),
            (leave, app.quit),
        ]
        menu = ContextMenu()
        for item, action in entries:
            if action:
                item.Click += guarded(lambda *_, action=action: action())
            menu.MenuItems.Add(item)
        entries[0][0].DefaultItem = True

        def opening(*_: Any) -> None:
            newer.Visible = bool(app.newer)
            newer.Text = f"更新到 {app.newer}"
            startup.Checked = app.starts_with_windows()
            leave.Text = "退出，服务器上照常运行" if app.continues else "退出"

        menu.Popup += guarded(opening)
        return menu

    def _clicked(self, _: Any, event: Any) -> None:
        if event.Button == MouseButtons.Left:
            self._app.show()

    def _stop(self) -> None:
        self._tray.Visible = False
        self._tray.Dispose()
        if self._window:
            self._window.close()
        Application.ExitThread()

    def status(self, *, news: bool, tip: str) -> None:
        self._tray.Icon = self._icons[news]
        self._tray.Text = tip[:TIP]
        self._tray.Visible = True

    def balloon(self, title: str, text: str) -> None:
        self._tray.Visible = True
        self._tray.ShowBalloonTip(10_000, title[:TIP], text or " ", getattr(ToolTipIcon, "None"))

    def open(self, url: str, profile: Path) -> None:
        """打开窗口，已经开着就放到最前面。没有 WebView2 就用浏览器。"""
        if self._window:
            self._window.raise_()
            return
        try:
            CoreWebView2Environment.GetAvailableBrowserVersionString(None)
        except Exception:
            log.warning("没有找到 WebView2，改用浏览器打开")
            browse(url)
            return
        self._window = Window(url, profile, self._app.memo, self._forget)

    def _forget(self) -> None:
        self._window = None
        self._app.window_closed()


class Window:
    """显示面板的窗口。关掉之后内存全部释放，下次要用再建一个。"""

    def __init__(self, url: str, profile: Path, memo: Memo, on_closed: Callable[[], None]) -> None:
        self._url = url
        self._profile = profile
        self._memo = memo
        self._on_closed = on_closed
        self._tries = 0
        self._sure = False
        """不用再问页面能不能关。"""
        self._asking = False

        form = self._form = Form()
        window = form.Handle.ToInt64()
        scale = win32.scale_of(window)
        form.Text = NAME
        form.Icon = Icon(str(HERE / "app.ico"))
        form.StartPosition = FormStartPosition.Manual
        form.MinimumSize = Size(int(400 * scale), int(520 * scale))
        form.Bounds = self._place(scale)
        if memo.maximized:
            form.WindowState = FormWindowState.Maximized
        form.FormClosing += guarded(self._closing)
        form.FormClosed += guarded(self._closed)
        win32.follow_scale(window)

        self._load()
        form.Show()
        self.raise_()

    def _load(self) -> None:
        view = self._view = WebView2()
        properties = CoreWebView2CreationProperties()
        properties.UserDataFolder = str(self._profile)
        properties.Language = "zh-CN"
        view.CreationProperties = properties
        view.Dock = DockStyle.Fill
        view.CoreWebView2InitializationCompleted += guarded(self._started)
        self._form.Controls.Add(view)
        self._paint(self._memo.dark)
        view.Source = Uri(self._url)

    def raise_(self) -> None:
        if self._form.WindowState == FormWindowState.Minimized:
            win32.restore(self._form.Handle.ToInt64())
        self._form.Activate()

    def close(self) -> None:
        self._sure = True
        self._form.Close()

    def _place(self, scale: float) -> Any:
        """上次的位置。屏幕换了，或者缩放比例变了，就放在屏幕中间。"""
        if self._memo.window and self._memo.scale == scale:
            left, top, width, height = self._memo.window
            title = Rectangle(left + 40, top, max(width - 80, 1), int(30 * scale))
            if any(screen.WorkingArea.Contains(title) for screen in Screen.AllScreens):
                return Rectangle(left, top, width, height)
        area = Screen.PrimaryScreen.WorkingArea
        width = min(int(1120 * scale), area.Width)
        height = min(int(800 * scale), area.Height)
        left = area.X + (area.Width - width) // 2
        return Rectangle(left, area.Y + (area.Height - height) // 2, width, height)

    def _paint(self, dark: bool) -> None:
        paper, ink = PAPER[dark]
        self._form.BackColor = ColorTranslator.FromHtml(paper)
        self._view.DefaultBackgroundColor = self._form.BackColor
        win32.paint_title_bar(self._form.Handle.ToInt64(), dark=dark, paper=paper, ink=ink)

    # ---- 网页 ----

    def _started(self, view: Any, event: Any) -> None:
        if not event.IsSuccess:
            self._retry(event.InitializationException.Message)
            return
        core = view.CoreWebView2
        for name in (
            "AreBrowserAcceleratorKeysEnabled",
            "AreDevToolsEnabled",
            "AreHostObjectsAllowed",
            "IsGeneralAutofillEnabled",
            "IsPasswordAutosaveEnabled",
            "IsReputationCheckingRequired",  # 只打开自己的页面，不用把地址交给微软检查
            "IsStatusBarEnabled",
            "IsSwipeNavigationEnabled",
        ):
            guarded(setattr)(core.Settings, name, False)
        core.NavigationStarting += guarded(self._navigating)
        core.NewWindowRequested += guarded(self._opening_link)
        core.ContextMenuRequested += guarded(_trim_menu)
        core.WebMessageReceived += guarded(self._told)
        core.ProcessFailed += guarded(self._crashed)

    def _retry(self, reason: str) -> None:
        """刚更新完就打开时，旧版的 WebView2 可能还没退干净，等一会儿就好。"""
        self._tries += 1
        if self._tries > 4:
            log.error("WebView2 没能启动，改用浏览器打开：%s", reason)
            browse(self._url)
            self.close()
            return
        self._view.Dispose()
        timer = Timer()
        timer.Interval = 1000

        def again(*_: Any) -> None:
            timer.Dispose()
            if not self._form.IsDisposed:
                self._load()

        timer.Tick += guarded(again)
        timer.Start()

    def _navigating(self, _: Any, event: Any) -> None:
        if not str(event.Uri).startswith(f"{self._url}/"):
            event.Cancel = True
            browse(event.Uri)

    def _opening_link(self, _: Any, event: Any) -> None:
        event.Handled = True
        browse(event.Uri)

    def _told(self, _: Any, event: Any) -> None:
        """页面说它现在是深色还是浅色。"""
        self._memo.dark = event.TryGetWebMessageAsString() == "dark"
        self._paint(self._memo.dark)

    def _crashed(self, view: Any, event: Any) -> None:
        kind = event.ProcessFailedKind
        log.warning("WebView2 出了问题：%s", kind)
        if kind == CoreWebView2ProcessFailedKind.BrowserProcessExited:
            self.close()
        elif kind == CoreWebView2ProcessFailedKind.RenderProcessExited:
            view.Reload()

    # ---- 关闭 ----

    def _closing(self, _: Any, event: Any) -> None:
        core = self._view.CoreWebView2
        shutting_down = event.CloseReason == CloseReason.WindowsShutDown
        if core and not (shutting_down or self._sure or self._asking):
            # 先问页面，设置里有没保存的改动时它会拦一次。它卡住了答不上来的话，再点就直接关
            event.Cancel = True
            self._asking = True
            asked = core.ExecuteScriptAsync("window.mayClose?.() !== false")
            here = TaskScheduler.FromCurrentSynchronizationContext()
            asked.ContinueWith(Action[Task[String]](guarded(self._answered)), here)
            return
        form = self._form
        self._memo.maximized = form.WindowState == FormWindowState.Maximized
        area = form.Bounds if form.WindowState == FormWindowState.Normal else form.RestoreBounds
        self._memo.window = [area.X, area.Y, area.Width, area.Height]
        self._memo.scale = win32.scale_of(form.Handle.ToInt64())
        self._memo.save()

    def _answered(self, asked: Any) -> None:
        self._asking = False
        if asked.IsFaulted or asked.Result != "false":
            self.close()

    def _closed(self, *_: Any) -> None:
        self._view.Dispose()
        self._form.Dispose()
        self._on_closed()


def _trim_menu(_: Any, event: Any) -> None:
    """右键菜单只留剪切、复制、粘贴这些，没有能用的就不弹。"""
    items = event.MenuItems
    for index in reversed(range(items.Count)):
        if items[index].Name not in MENU_KEPT:
            items.RemoveAt(index)
    event.Handled = not any(item.IsEnabled for item in items)


def browse(address: Any) -> None:
    """用默认浏览器打开。另起一个线程，免得窗口跟着卡住。"""
    if str(address).startswith(("https://", "http://")):
        Thread(target=webbrowser.open, args=(str(address),), daemon=True).start()
