"""本机桌面通知：在自己电脑上常驻运行时，不用注册任何服务就能收到提醒。"""

from __future__ import annotations

import base64
import json
import platform
import shutil
import subprocess
from collections.abc import Callable

from ruc_score.errors import NotifyError
from ruc_score.notify.base import TIMEOUT, Channel, Message

# 借用 PowerShell 自带的应用标识来弹出 Windows 通知，内容以 JSON 传入，不拼接脚本
_WINDOWS = """
$ErrorActionPreference = 'Stop'
$data = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}')) | ConvertFrom-Json
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$kind = [Windows.UI.Notifications.ToastTemplateType]::ToastText02
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent($kind)
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode($data.title))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($data.text))
if ($data.url) {{
  $xml.DocumentElement.SetAttribute('activationType', 'protocol')
  $xml.DocumentElement.SetAttribute('launch', $data.url)
}}
$app = '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe'
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""  # noqa: E501


_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
"""面板在后台运行时没有终端，不加这个标志的话，每次通知都会闪出一个黑窗口。"""


present: Callable[[Message], None] | None = None
"""桌面版开着的时候，由它用自己的图标弹出通知，不必借用别的程序。"""


def brief(message: Message) -> str:
    """弹出来的通知地方小，最多显示四行。"""
    if message.image:  # 别的渠道里写的是怎么用微信点开登录链接
        return "教务系统的登录已过期，暂时不能查分和选课。点这里重新登录。"
    return "\n".join(line for line in message.text.splitlines() if line)[:240]


class Desktop(Channel):
    type = "desktop"
    label = "桌面通知"
    guide = "无需配置，适合在自己的电脑上常驻运行"
    options = ()

    def send(self, message: Message) -> None:
        if present:
            present(message)
            return
        text = message.text[:240]
        try:
            done = subprocess.run(  # noqa: S603
                _command(message.title, text, message.url),
                capture_output=True,
                timeout=TIMEOUT,
                check=False,
                creationflags=_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise NotifyError(f"桌面通知：{type(exc).__name__}") from None
        if done.returncode:
            raise NotifyError("桌面通知：系统拒绝了请求，请检查通知权限")


def _command(title: str, text: str, url: str) -> list[str]:
    system = platform.system()
    if system == "Windows":
        payload = json.dumps({"title": title, "text": text, "url": url}).encode()
        script = _WINDOWS.format(payload=base64.b64encode(payload).decode())
        encoded = base64.b64encode(script.encode("utf-16-le")).decode()
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    if system == "Darwin":
        script = (
            "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend"
        )
        return ["/usr/bin/osascript", "-e", script, title, text]
    program = shutil.which("notify-send")
    if not program:
        raise NotifyError("桌面通知：没有找到 notify-send，请安装 libnotify")
    return [program, "--app-name=RUC-Score", "--", title, text]
