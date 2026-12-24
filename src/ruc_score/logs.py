"""日志写到哪里、写多少。"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ruc_score.storage import private_dir

FILE = "ruc-score.log"


def to_file(home: Path) -> logging.Handler:
    """没有终端的时候，写到数据目录里。"""
    private_dir(home)
    handler = RotatingFileHandler(home / FILE, maxBytes=512 * 1024, backupCount=1, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    return handler


def configure(handler: logging.Handler, level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(message)s", datefmt="%H:%M:%S", handlers=[handler])
    logging.getLogger("urllib3").setLevel(logging.INFO)  # 它的调试日志里有带密钥的地址
