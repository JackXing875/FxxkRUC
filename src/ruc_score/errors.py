"""全部业务异常。消息直接面向用户，所以写中文，并尽量带上下一步该做什么。"""

from __future__ import annotations


class RucScoreError(Exception):
    """所有可预期错误的基类；``exit_code`` 是命令行的退出码。"""

    exit_code = 1


class ConfigError(RucScoreError):
    exit_code = 2


class StateError(RucScoreError):
    """状态文件损坏，或密钥不匹配。"""

    exit_code = 2


class LoginRequired(RucScoreError):
    """登录态彻底失效，必须由本人重新登录。"""

    exit_code = 3


class LoginFailed(RucScoreError):
    """登录过程中被拒绝，例如验证码错误、账号不一致。"""

    exit_code = 3


class AccountMismatch(LoginFailed):
    """登录成功了，但不是这里绑定的那个学号。"""


class AccountLimited(LoginFailed):
    """在微信里确认了，但是这个微信登录不了，只能用密码。"""


class LinkExpired(LoginFailed):
    """微信登录的二维码和链接失效了，续不回来，要换一个新的。"""


class NetworkError(RucScoreError):
    """学校服务器连不上，或返回了网关错误。通常过一会儿就好。"""

    exit_code = 4


class ApiError(RucScoreError):
    """教务系统返回了业务错误码。"""

    exit_code = 4

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"教务系统返回错误：{message}（{code}）")
        self.code = code
        self.reason = message
        """学校的原话，不带错误码。"""


class SessionExpired(ApiError):
    """教务 token 失效。客户端内部会先尝试静默续期，调用方一般见不到它。"""


class SessionConflict(ApiError):
    """同一账号正在别处使用。此时应当让路，而不是抢着登录把本人挤下线。"""


class EnrollError(RucScoreError):
    """这样选不了课，例如这一轮要先报志愿。消息里写明该怎么办。"""


class NotOpen(RucScoreError):
    """学校现在不让看，例如下学期的课表还没有公布。不是出错，过些日子再来。"""


class NotifyError(RucScoreError):
    """某个通知渠道发送失败。"""


class ServerError(RucScoreError):
    """本人用来部署的那台服务器出了问题。学校的服务器出问题是 :class:`NetworkError`。"""


class Elsewhere(RucScoreError):
    """查分和选课正在服务器上运行，这台电脑上不能再开一份，否则两边会互相挤掉登录。"""

    exit_code = 2
