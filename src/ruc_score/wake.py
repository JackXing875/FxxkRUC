"""桌面版已经在运行时，叫它打开窗口。

双击图标时先走这里。它只用标准库，不必等整个程序载入，窗口能快一秒多出来。
"""

from __future__ import annotations

import contextlib
import ctypes
import http.client
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit


def wake(home: Path, token: str = "") -> bool:
    """没有在运行，或者运行的是网页版，就返回 ``False``。"""
    if sys.platform == "win32":
        # 本人刚点的是我们，只有我们能把窗口放到最前面，得把这个机会让给正在运行的那个
        ctypes.WinDLL("user32").AllowSetForegroundWindow(-1)
    headers = {"X-RUC-Score": "1", "Cookie": f"ruc_score={token}"}
    try:
        panel = json.loads((home / "panel.json").read_text(encoding="utf-8"))
        address = urlsplit(panel["url"])
        line = http.client.HTTPConnection(address.hostname or "", address.port, timeout=3)
        with contextlib.closing(line):
            line.request("POST", "/api/app/show", headers=headers)
            return line.getresponse().status == 200
    except (http.client.HTTPException, KeyError, OSError, TypeError, ValueError):
        return False
