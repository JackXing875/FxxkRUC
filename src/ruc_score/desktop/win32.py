"""几个直接调用的 Windows 接口，WinForms 里没有对应的写法。"""

from __future__ import annotations

import contextlib
import ctypes
import sys
from ctypes import wintypes

assert sys.platform == "win32"  # noqa: S101  类型检查会跳过别的系统

WM_DPICHANGED = 0x02E0

_user = ctypes.WinDLL("user32")
_dwm = ctypes.WinDLL("dwmapi")
_shell = ctypes.WinDLL("comctl32")
_Procedure = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    ctypes.c_size_t,
    ctypes.c_size_t,
)
_user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, *[ctypes.c_int] * 4, wintypes.UINT]
_user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user.GetDpiForWindow.argtypes = [wintypes.HWND]
_user.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
_user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_dwm.DwmSetWindowAttribute.argtypes = [
    wintypes.HWND,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_shell.SetWindowSubclass.argtypes = [wintypes.HWND, _Procedure, ctypes.c_size_t, ctypes.c_size_t]
_shell.DefSubclassProc.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
_shell.DefSubclassProc.restype = ctypes.c_ssize_t


def be_sharp() -> None:
    """按每块屏幕自己的缩放比例显示。不声明的话，系统会把窗口当图片放大，字是糊的。"""
    _user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))


def scale_of(window: int) -> float:
    """窗口所在屏幕的缩放比例，1.5 就是 150%。"""
    return float(_user.GetDpiForWindow(window) or 96) / 96


def follow_scale(window: int) -> None:
    """拖到缩放比例不同的屏幕上时，按系统建议的大小调整窗口。"""
    _shell.SetWindowSubclass(window, _resize, 1, 0)


def _handle(window: int, message: int, first: int, second: int, *_: int) -> int:
    if message == WM_DPICHANGED:
        area = wintypes.RECT.from_address(second)
        width, height = area.right - area.left, area.bottom - area.top
        _user.SetWindowPos(window, None, area.left, area.top, width, height, 0x0014)
        return 0
    return int(_shell.DefSubclassProc(window, message, first, second))


_resize = _Procedure(_handle)  # 要一直留着，系统随时会调用它


def paint_title_bar(window: int, *, dark: bool, paper: str, ink: str) -> None:
    """让标题栏和页面同一个颜色。Windows 10 只认深浅，不认具体的颜色。"""
    for attribute, value in ((20, int(dark)), (35, _color(paper)), (36, _color(ink))):
        _dwm.DwmSetWindowAttribute(window, attribute, ctypes.byref(ctypes.c_int(value)), 4)


def _color(name: str) -> int:
    red, green, blue = bytes.fromhex(name.lstrip("#"))
    return red | green << 8 | blue << 16


def restore(window: int) -> None:
    """从任务栏还原窗口，原来是最大化的，还原以后也是。"""
    _user.ShowWindow(window, 9)


def allow_dark_menus() -> None:
    """系统是深色时，右键菜单也用深色。微软没有公开这个接口，但很多程序都这么用。"""
    if sys.getwindowsversion().build >= 18362:
        with contextlib.suppress(OSError, AttributeError):
            ctypes.WinDLL("uxtheme")[135](1)  # type: ignore[index]


def message_box(text: str) -> None:
    """没有窗口也没有终端时，用对话框说明出了什么错。"""
    _user.MessageBoxW(None, text, "RUC-Score", 0x0001_0010)
