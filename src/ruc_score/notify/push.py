"""手机推送与群机器人。"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import re
import time
from urllib.parse import quote_plus

import requests

from ruc_score.errors import ConfigError, NotifyError
from ruc_score.notify.base import TIMEOUT, Channel, Message, Option, truncate_utf8


class ServerChan(Channel):
    type = "serverchan"
    label = "Server 酱"
    guide = "在 sct.ftqq.com（或 sc3.ft07.com）微信扫码登录，复制 SendKey"
    options = (Option("key", "SendKey", secret=True, placeholder="SCT… 或 sctp…"),)

    def send(self, message: Message) -> None:
        key = self.values["key"]
        if match := re.match(r"sctp(\d+)t", key):
            url = f"https://{match.group(1)}.push.ft07.com/send/{key}.send"
        else:
            url = f"https://sctapi.ftqq.com/{key}.send"
        payload = self._post(url, json={"title": message.title[:32], "desp": message.markdown})
        self._expect(payload, "code", 0)


class PushPlus(Channel):
    type = "pushplus"
    label = "PushPlus"
    guide = "在 pushplus.plus 微信扫码登录，复制 token"
    options = (
        Option("token", "Token", secret=True),
        Option("topic", "群组编码", "一对多推送时填写", required=False),
    )

    def send(self, message: Message) -> None:
        body = {
            "token": self.values["token"],
            "title": message.title[:100],
            "content": message.markdown,
            "template": "markdown",
        }
        if self.values["topic"]:
            body["topic"] = self.values["topic"]
        self._expect(self._post("https://www.pushplus.plus/send", json=body), "code", 200)


class WeCom(Channel):
    type = "wecom"
    label = "企业微信机器人"
    guide = "群设置 → 群机器人 → 添加，复制 Webhook 地址"
    options = (Option("webhook", "Webhook 地址", secret=True),)

    def send(self, message: Message) -> None:
        prefix = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key="
        url = _webhook(self.values["webhook"], prefix)
        content = truncate_utf8(f"### {message.title}\n{message.markdown}", 4096)
        body = {"msgtype": "markdown", "markdown": {"content": content}}
        self._expect(self._post(url, json=body), "errcode", 0)
        if message.image:
            image = {
                "base64": base64.b64encode(message.image).decode(),
                "md5": hashlib.md5(message.image, usedforsecurity=False).hexdigest(),
            }
            with contextlib.suppress(NotifyError):  # 文字里已经有链接，图片没发出去不要紧
                self._post(url, json={"msgtype": "image", "image": image})


class DingTalk(Channel):
    type = "dingtalk"
    label = "钉钉机器人"
    guide = "群设置 → 机器人 → 自定义，安全设置选「加签」，复制 Webhook 和密钥"
    options = (
        Option("webhook", "Webhook 地址", secret=True),
        Option("secret", "加签密钥", "SEC 开头", required=False, secret=True),
    )

    def send(self, message: Message) -> None:
        prefix = "https://oapi.dingtalk.com/robot/send?access_token="
        url = _webhook(self.values["webhook"], prefix)
        if secret := self.values["secret"]:
            now = str(round(time.time() * 1000))
            digest = hmac.new(secret.encode(), f"{now}\n{secret}".encode(), hashlib.sha256).digest()
            url += f"&timestamp={now}&sign={quote_plus(base64.b64encode(digest))}"
        text = f"### {message.title}\n\n{message.markdown}"
        body = {"msgtype": "markdown", "markdown": {"title": message.title, "text": text}}
        self._expect(self._post(url, json=body), "errcode", 0)


class Feishu(Channel):
    type = "feishu"
    label = "飞书机器人"
    guide = "群设置 → 群机器人 → 自定义机器人，复制 Webhook；勾选「签名校验」时一并填写密钥"
    options = (
        Option("webhook", "Webhook 地址", secret=True),
        Option("secret", "签名密钥", required=False, secret=True),
    )

    def send(self, message: Message) -> None:
        url = _webhook(self.values["webhook"], "https://open.feishu.cn/open-apis/bot/v2/hook/")
        elements: list[dict[str, object]] = [{"tag": "markdown", "content": message.markdown}]
        if message.url:
            button = {
                "tag": "button",
                "type": "primary",
                "text": {"tag": "plain_text", "content": "打开"},
                "url": message.url,
            }
            elements.append({"tag": "action", "actions": [button]})
        body: dict[str, object] = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": message.title},
                    "template": "red" if message.urgent else "blue",
                },
                "elements": elements,
            },
        }
        if secret := self.values["secret"]:
            now = str(int(time.time()))
            digest = hmac.new(f"{now}\n{secret}".encode(), digestmod=hashlib.sha256).digest()
            body |= {"timestamp": now, "sign": base64.b64encode(digest).decode()}
        self._expect(self._post(url, json=body), "code", 0)


class Bark(Channel):
    type = "bark"
    label = "Bark（iOS）"
    guide = "App Store 安装 Bark，打开后复制首页那条 URL"
    options = (
        Option("key", "推送地址或 Key", secret=True, placeholder="https://api.day.app/你的Key/"),
        Option("server", "自建服务器", required=False, placeholder="https://api.day.app"),
    )

    def send(self, message: Message) -> None:
        server, key = self.values["server"] or "https://api.day.app", self.values["key"]
        if match := re.match(r"(https?://[^/]+)/([^/?]+)", key):
            server, key = match.groups()
        body = {
            "device_key": key,
            "title": message.title,
            "body": message.text,
            "group": "成绩",
            "level": "timeSensitive" if message.urgent else "active",
        }
        if message.url:
            body["url"] = message.url
        self._expect(self._post(f"{server.rstrip('/')}/push", json=body), "code", 200)


class Telegram(Channel):
    type = "telegram"
    label = "Telegram"
    guide = "找 BotFather 创建机器人并给它发条消息，再用 userinfobot 查自己的 chat_id"
    options = (
        Option("token", "Bot Token", secret=True),
        Option("chat_id", "Chat ID"),
        Option("server", "API 地址", "反向代理时填写", required=False),
    )

    def send(self, message: Message) -> None:
        server = (self.values["server"] or "https://api.telegram.org").rstrip("/")
        base = f"{server}/bot{self.values['token']}"
        chat = str(self.values["chat_id"])
        text = f"{message.title}\n\n{message.text}"
        body = {"chat_id": chat, "text": text[:4096], "disable_web_page_preview": True}
        self._post(f"{base}/sendMessage", json=body)
        if message.image:
            files = {"photo": ("login.png", message.image, "image/png")}
            with contextlib.suppress(NotifyError):  # 文字里已经有链接，图片没发出去不要紧
                self._post(f"{base}/sendPhoto", data={"chat_id": chat}, files=files)


class Ntfy(Channel):
    type = "ntfy"
    label = "ntfy"
    guide = "安装 ntfy 客户端并订阅一个别人猜不到的主题名。公共服务器上知道主题名就能看到内容"
    options = (
        Option("topic", "主题", secret=True),
        Option("server", "服务器", required=False, placeholder="https://ntfy.sh"),
        Option("token", "访问令牌", required=False, secret=True),
    )

    def send(self, message: Message) -> None:
        body: dict[str, object] = {
            "topic": self.values["topic"],
            "title": message.title,
            "message": message.text,
            "tags": ["mortar_board"],
            "priority": 4 if message.urgent else 3,
        }
        if message.url:
            body["click"] = message.url
        token = self.values["token"]
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        server = self.values["server"] or "https://ntfy.sh"
        self._post(server.rstrip("/"), json=body, headers=headers)


class Webhook(Channel):
    type = "webhook"
    label = "自定义 Webhook"
    guide = "任何能接收 JSON 的地址，用来接入列表里没有的服务"
    options = (
        Option("url", "地址", secret=True),
        Option("token", "Bearer 令牌", required=False, secret=True),
    )

    def send(self, message: Message) -> None:
        url = self.values["url"]
        if not url.startswith(("http://", "https://")):
            raise ConfigError("webhook.url 应当以 http:// 或 https:// 开头")
        body = {
            "title": message.title,
            "text": message.text,
            "markdown": message.markdown,
            "url": message.url,
            "urgent": message.urgent,
        }
        token = self.values["token"]
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            response = requests.post(url, json=body, headers=headers, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise NotifyError(f"{self.label}：网络错误（{type(exc).__name__}）") from None
        if response.status_code >= 400:
            raise NotifyError(f"{self.label}：HTTP {response.status_code}")


def _webhook(value: str, prefix: str) -> str:
    """允许只填 key，也允许粘贴完整地址。"""
    return value if value.startswith(("http://", "https://")) else prefix + value
