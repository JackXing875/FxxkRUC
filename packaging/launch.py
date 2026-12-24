"""RUC-Score.exe 从这里开始。不带参数就是打开桌面版，也认得命令行版的那些命令。"""

import os
import sys

from ruc_score.config import default_home
from ruc_score.wake import wake

if len(sys.argv) == 1:
    if wake(default_home(os.environ)):
        sys.exit()
    sys.argv.append("app")

from ruc_score.cli import main  # 载入它要一秒多，用不上就不载入

main()
