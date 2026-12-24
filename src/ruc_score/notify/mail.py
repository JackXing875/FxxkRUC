"""邮件。唯一能完整展示成绩卡片、也能直接附上登录二维码的渠道。"""

from __future__ import annotations

import contextlib
import logging
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

import certifi

from ruc_score.errors import ConfigError, NotifyError
from ruc_score.notify.base import TIMEOUT, Channel, Message, Option

# 常见邮箱的 SMTP 服务器：465 是 SSL，587 是 STARTTLS
SERVERS = {
    "qq.com": ("smtp.qq.com", 465),
    "vip.qq.com": ("smtp.qq.com", 465),
    "foxmail.com": ("smtp.qq.com", 465),
    "163.com": ("smtp.163.com", 465),
    "126.com": ("smtp.126.com", 465),
    "yeah.net": ("smtp.yeah.net", 465),
    "sina.com": ("smtp.sina.com", 465),
    "gmail.com": ("smtp.gmail.com", 465),
    "outlook.com": ("smtp-mail.outlook.com", 587),
    "hotmail.com": ("smtp-mail.outlook.com", 587),
    "icloud.com": ("smtp.mail.me.com", 587),
}

log = logging.getLogger(__name__)


class Email(Channel):
    type = "email"
    label = "邮件"
    guide = "以 QQ 邮箱为例：设置 → 账号 → 开启 POP3/SMTP 服务，得到授权码"
    options = (
        Option("user", "发件邮箱", placeholder="123456@qq.com"),
        Option("password", "授权码", "不是邮箱登录密码", secret=True),
        Option("to", "收件邮箱", "多个用逗号分隔，留空就发给自己", required=False),
        Option("host", "SMTP 服务器", "常见邮箱会自动识别", required=False),
        Option("port", "端口", "465 为 SSL，587 为 STARTTLS", required=False, default=0),
    )

    def send(self, message: Message) -> None:
        host, port = self._server()
        user = self.values["user"]
        mail = self._compose(message, user)
        context = ssl.create_default_context()
        context.load_verify_locations(certifi.where())  # 有的 Linux 系统，自带的证书不在默认的位置
        smtp: smtplib.SMTP
        try:
            if port == 465:
                smtp = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=context)
            else:
                smtp = smtplib.SMTP(host, port, timeout=TIMEOUT)
            with contextlib.closing(smtp):
                if port != 465:
                    smtp.starttls(context=context)
                smtp.login(user, self.values["password"])
                refused = smtp.send_message(mail)
                # 信已经交给服务器了。有的邮箱对道别的答复不合规范，不能因此当成没发出去
                with contextlib.suppress(smtplib.SMTPException, OSError):
                    smtp.quit()
        except smtplib.SMTPAuthenticationError:
            raise NotifyError("邮件：登录失败，请检查授权码（不是邮箱登录密码）") from None
        except (smtplib.SMTPException, OSError) as exc:
            raise NotifyError(f"邮件：发送失败（{_reason(exc)}）") from None
        if refused:
            log.warning("邮件：有 %d 个收件地址被服务器拒绝，其他的已送达", len(refused))

    def _server(self) -> tuple[str, int]:
        domain = self.values["user"].rpartition("@")[2].lower()
        host, port = SERVERS.get(domain, ("", 465))
        host, port = self.values["host"] or host, self.values["port"] or port
        if not host:
            raise ConfigError(f"不认识 {domain} 的邮箱，请填写 SMTP 服务器（host）和端口（port）")
        return host, port

    def _compose(self, message: Message, user: str) -> EmailMessage:
        to = self.values["to"] or user
        mail = EmailMessage()
        mail["Subject"] = message.title
        mail["From"] = formataddr(("人大成绩监控", user))
        mail["To"] = ", ".join(to) if isinstance(to, list) else to.replace("，", ",")
        mail["Date"] = formatdate(localtime=True)
        mail["Message-ID"] = make_msgid(domain=user.rpartition("@")[2])
        mail.set_content(message.text)
        body = message.html
        if message.image:
            cid = make_msgid(domain="ruc-score")
            body = body.replace("cid:qrcode", f"cid:{cid[1:-1]}")
        mail.add_alternative(body, subtype="html")
        if message.image:
            page = mail.get_payload()[1]  # type: ignore[index]
            page.add_related(message.image, "image", "png", cid=cid)  # type: ignore[union-attr]
        return mail


def _reason(exc: Exception) -> str:
    """服务器的原话，遮住其中的邮箱地址。

    这句话会写进日志，而 Actions 的日志可能是公开的，学校邮箱的地址里就有学号。
    """
    reason = str(exc) or type(exc).__name__
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        exc = smtplib.SMTPResponseException(*next(iter(exc.recipients.values())))
    if isinstance(exc, smtplib.SMTPResponseException):
        words = exc.smtp_error
        text = words.decode(errors="replace") if isinstance(words, bytes) else words
        reason = f"{exc.smtp_code} {text}"
    return re.sub(r"[^\s@<>'\"]+@[^\s@<>'\"]+", "***", reason)
