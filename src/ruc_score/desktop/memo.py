"""桌面版要记住的小事：窗口上次放在哪里、是深色还是浅色。丢了也不要紧。"""

from __future__ import annotations

import contextlib
import json
import logging
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

from ruc_score.storage import write_private

THEME = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"

log = logging.getLogger(__name__)


def system_is_dark() -> bool:
    if sys.platform == "win32":
        import winreg

        with (
            contextlib.suppress(OSError),
            winreg.OpenKey(winreg.HKEY_CURRENT_USER, THEME) as key,
        ):
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0)
    return False


@dataclass
class Memo:
    path: Path
    window: list[int] = field(default_factory=list)
    """窗口的左、上、宽、高，单位是屏幕上的像素。"""
    scale: float = 0
    """当时屏幕的缩放比例。变了的话，记下的大小就不能用了。"""
    maximized: bool = False
    dark: bool = field(default_factory=system_is_dark)
    """窗口先涂成这个颜色，等页面画出来，免得闪一下。"""
    noticed: bool = False
    """已经说过一次「关掉窗口后还在后台运行」。"""
    offered: str = ""
    """已经说过一次可以更新到哪个版本。"""

    @classmethod
    def load(cls, path: Path) -> Memo:
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
            known = {one.name for one in fields(cls)} - {"path"}
            memo = cls(path, **{name: stored[name] for name in known & stored.keys()})
            memo.window = [int(number) for number in memo.window]
            return memo if len(memo.window) in {0, 4} else cls(path)
        except (AttributeError, OSError, TypeError, ValueError):
            return cls(path)

    def save(self) -> None:
        content = {one.name: getattr(self, one.name) for one in fields(self) if one.name != "path"}
        try:
            write_private(self.path, json.dumps(content).encode())
        except OSError as exc:
            log.warning("没能记下窗口的位置：%s", exc.strerror)
