"""等名额的时候，不让电脑自动睡着。"""

from __future__ import annotations

import sys


def hold(on: bool) -> None:
    """只拦自动睡眠，屏幕照常熄灭；合上盖子、自己点的睡眠也拦不住。

    只对调用它的线程有效，线程结束就失效。目前只有 Windows 上有用。
    """
    if sys.platform == "win32":
        import ctypes

        continuous, system_required = 0x8000_0000, 0x0000_0001
        ctypes.windll.kernel32.SetThreadExecutionState(continuous | (system_required if on else 0))
