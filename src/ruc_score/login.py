"""人工登录流程，命令行、网页面板和后台监控共用。"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from threading import Event

from ruc_score.client import LoginPage, RucClient, Session, WeChatLogin
from ruc_score.config import Config
from ruc_score.errors import (
    AccountMismatch,
    ApiError,
    LoginFailed,
    LoginRequired,
    NetworkError,
    StateError,
)
from ruc_score.homework import notebook_store
from ruc_score.remote.place import insist_here, runs_on
from ruc_score.storage import Credentials, State, StateStore, import_session


class LoginService:
    def __init__(self, config: Config, store: StateStore) -> None:
        self.config = config
        self.store = store

    def client(self, state: State | None = None) -> RucClient:
        """用已保存的登录态创建客户端；不传 ``state`` 则是一个全新的会话。"""
        insist_here(self.config.home)
        return RucClient(
            state.session if state else None,
            cas_url=self.config.cas_url,
            jw_url=self.config.jw_url,
            paths=state.paths if state else None,
            items=state.items if state else None,
        )

    def start_wechat(self, *, switch: bool = False) -> PendingWeChat:
        client = self.client()
        return PendingWeChat(self, client, client.cas.start_wechat(), switch)

    def start_password(self, *, switch: bool = False) -> PendingPassword:
        client = self.client()
        return PendingPassword(self, client, client.cas.open_login_page(), switch)

    def use_token(self, token: str, *, switch: bool = False) -> Session:
        """直接使用从浏览器里复制出来的教务 token。"""
        return self.finish(self.client(), token.strip().strip('"'), "token", switch)

    def forget_password(self) -> None:
        insist_here(self.config.home)
        with self.store.update() as state:
            state.credentials = None

    def logout(self) -> None:
        """清除保存的登录态和密码，成绩记录保留。"""
        insist_here(self.config.home)
        with self.store.update() as state:
            state.session = state.credentials = None

    def finish(self, client: RucClient, token: str, method: str, switch: bool = False) -> Session:
        insist_here(self.config.home)  # 登录到一半，可能已经搬到服务器上去了
        client.adopt(token, method)
        session = client.export()
        with self.store.update() as state:
            if not state.owner:
                self._claim_homework(session.username)
            if state.owner and session.username != state.owner:
                if not switch:  # 这句话会进公开的 Actions 日志，不能写出学号
                    raise AccountMismatch(
                        "刚才登录的不是这里绑定的账号。"
                        "确实要换账号的话，请运行 `ruc-score login --switch`（会清空现有记录）"
                    )
                state.__dict__.update(State().__dict__)
            state.session = session
            state.owner = session.username
            state.login_prompted_at = None
            state.renewal_notified = False
            state.last_error = ""
            state.busy_until = 0.0
        return session

    def _claim_homework(self, owner: str) -> None:
        """第一次登录前手记的作业跟着第一个账号，之后换人不能再看。"""
        store = notebook_store(self.config)
        if store.path.exists():
            try:
                with store.update() as notebook:
                    for item in notebook.mine(""):
                        item.owner = owner
            except (OSError, StateError):
                logging.getLogger(__name__).warning("未能关联登录前的作业")

    def adopt_exported(self) -> bool:
        """采用环境变量里的会话，前提是它比已保存的更新。"""
        if not self.config.session or runs_on(self.config.home):
            return False
        session, owner = import_session(self.store.vault, self.config.session)
        with self.store.update() as state:
            if state.session and state.session.login_at >= session.login_at:
                return False
            if state.owner and owner != state.owner:
                raise StateError("RUC_SCORE_SESSION 属于另一个学号，与现有记录不一致")
            if not state.owner:
                self._claim_homework(owner)
            state.session, state.owner = session, owner
            state.login_prompted_at = None
            state.renewal_notified = False
        return True


class PendingWeChat:
    """等待在微信中确认的登录。"""

    def __init__(
        self, service: LoginService, client: RucClient, login: WeChatLogin, switch: bool
    ) -> None:
        self._service = service
        self._client = client
        self._login = login
        self._switch = switch

    @property
    def link(self) -> str:
        return self._login.link

    @property
    def image(self) -> bytes:
        return self._login.image

    @property
    def confirmed(self) -> bool:
        """本人已经在微信里点了确认。"""
        return self._login.confirmed

    def poll(self) -> Session | None:
        """查询一次；还没有确认时返回 ``None``。"""
        token = self._client.cas.poll_wechat(self._login)
        if not token:
            return None
        return self._service.finish(self._client, token, "wechat", self._switch)

    def wait(
        self,
        timeout: float,
        *,
        cancel: Event | None = None,
        interval: float = 2,
        on_tick: Callable[[float], None] | None = None,
    ) -> Session:
        """等到本人确认为止；超时或被取消时抛 :class:`LoginRequired`。

        网络或学校的网站一时出错不要紧，在时限内接着试。尤其是本人已经确认过了的时候，
        不能让那一次确认白费。
        """
        cancel = cancel or Event()
        deadline = time.monotonic() + timeout
        problem: Exception | None = None
        while (left := deadline - time.monotonic()) > 0:
            try:
                session, problem = self.poll(), None
            except (ApiError, NetworkError) as exc:
                session, problem = None, exc
            if session:
                return session
            if on_tick:
                on_tick(left)
            if cancel.wait(min(interval, max(left, 0))):
                break
        raise problem or LoginRequired("没有等到微信确认")


class PendingPassword:
    """等待输入密码和验证码的登录。

    验证码总是由本人填写。密码默认只在提交的瞬间经过内存，本人要求保存时才加密存下来。
    """

    def __init__(
        self, service: LoginService, client: RucClient, page: LoginPage, switch: bool
    ) -> None:
        self._service = service
        self._client = client
        self._page = page
        self._switch = switch
        self.saved = None if switch else service.store.load().credentials
        """保存过的学工号和密码；换账号时用不上。"""

    @property
    def needs_captcha(self) -> bool:
        return self._page.needs_captcha

    def captcha(self) -> bytes:
        return self._client.cas.fetch_captcha()

    def submit_saved(self, captcha: str) -> Session:
        """用保存的学工号和密码登录。"""
        if not self.saved:
            raise LoginFailed("没有保存过密码，请输入学工号和密码")
        return self._submit(self.saved.username, self.saved.password, captcha)

    def submit(
        self, username: str, password: str, captcha: str, *, remember: bool = False
    ) -> Session:
        """``remember``：登录成功后保存学工号和密码；不要求保存时，以前存的也删掉。"""
        session = self._submit(username, password, captcha)
        with self._service.store.update() as state:
            state.credentials = Credentials(username, password) if remember else None
        return session

    def _submit(self, username: str, password: str, captcha: str) -> Session:
        try:
            token = self._client.cas.login_with_password(self._page, username, password, captcha)
        except LoginFailed:
            # 失败后页面上的一次性参数已经作废，换一份新的才能再试
            self._page = self._client.cas.open_login_page()
            raise
        return self._service.finish(self._client, token, "password", self._switch)
