"""等名额的时候，不让电脑自动睡着。"""

from __future__ import annotations

import sys


def hold(on: bool) -> None:
    """只拦自动睡眠，屏幕照常熄灭；设成合上盖子就睡的，还有自己点的睡眠，都拦不住。

    新式待机的笔记本用电池时也拦不久：过了睡眠时间 5 分钟，Windows 就不再理会。

    只对调用它的线程有效，线程结束就失效。目前只有 Windows 上有用。
    """
    if sys.platform == "win32":
        import ctypes

        continuous, system_required = 0x8000_0000, 0x0000_0001
        ctypes.windll.kernel32.SetThreadExecutionState(continuous | (system_required if on else 0))
