from __future__ import annotations

from threading import Event, Timer

import pytest

from conftest import sign_in
from fake_ruc import LOGIN_PAGE, FakeRuc
from ruc_score.client.cas import parse_login_page
from ruc_score.client.crypto import rsa_encrypt
from ruc_score.config import Config
from ruc_score.errors import ApiError, LinkExpired, LoginFailed, LoginRequired
from ruc_score.login import LoginService
from ruc_score.storage import State, Vault, export_session


@pytest.fixture
def service(config: Config) -> LoginService:
    return LoginService(config, config.store())


# ---- 微信 ----


def test_wechat_login(ruc: FakeRuc, service: LoginService) -> None:
    pending = service.start_wechat()
    assert pending.image.startswith(b"\x89PNG")
    assert pending.link.startswith(f"{ruc.cas_url}/weChatServiceCASLogin?service=http%3A%2F%2F")
    assert pending.poll() is None

    ruc.confirm(pending.link)
    session = pending.poll()
    assert session is not None
    assert (session.username, session.name, session.method) == (ruc.username, ruc.name, "wechat")
    assert session.role == "stu"  # 同时是助教，但查成绩必须用学生身份
    saved = service.store.load()
    assert saved.owner == ruc.username
    assert saved.session == session


def test_waiting_for_wechat(ruc: FakeRuc, service: LoginService) -> None:
    pending = service.start_wechat()
    Timer(0.2, ruc.confirm, [pending.link]).start()
    ticks: list[float] = []
    session = pending.wait(10, interval=0.05, on_tick=ticks.append)
    assert session.username == ruc.username
    assert ticks


def test_confirmation_is_not_wasted_by_a_hiccup(ruc: FakeRuc, service: LoginService) -> None:
    """本人已经在微信里点了确认，学校的网站这时出错，不能要求再确认一次。"""
    pending = service.start_wechat()
    ruc.confirm(pending.link)
    ruc.broken.add("assert.json")
    with pytest.raises(ApiError):
        pending.wait(0.3, interval=0.05)
    Timer(0.3, ruc.broken.clear).start()
    assert pending.wait(10, interval=0.05).username == ruc.username
    assert ruc.count("analogLogin") == 1


def test_waiting_can_time_out_or_be_cancelled(service: LoginService) -> None:
    pending = service.start_wechat()
    with pytest.raises(LoginRequired):
        pending.wait(0)
    cancel = Event()
    cancel.set()
    with pytest.raises(LoginRequired):
        pending.wait(60, cancel=cancel)


def test_qrcode_is_renewed_before_it_expires(ruc: FakeRuc, service: LoginService) -> None:
    pending = service.start_wechat()
    assert ruc.count("generateQRCode") == 1
    pending._login.refreshed_at -= 178
    pending.poll()
    assert ruc.count("generateQRCode") == 2


def test_neglected_link_is_brought_back(ruc: FakeRuc, service: LoginService) -> None:
    """电脑睡眠过，二维码没来得及续：重新请求一次就又能用了，不用本人换一个。"""
    pending = service.start_wechat()
    ruc.neglect_links()
    assert pending.poll() is None
    ruc.confirm(pending.link)
    assert pending.poll() is not None


def test_forgotten_link_is_noticed(ruc: FakeRuc, service: LoginService) -> None:
    """隔得太久，续不回来了：要说出来，不能一直等下去。"""
    pending = service.start_wechat()
    ruc.neglect_links(too_long=True)
    with pytest.raises(LinkExpired, match="已经失效"):
        pending.wait(10)


def test_restricted_wechat_account(ruc: FakeRuc, service: LoginService) -> None:
    ruc.limited = True
    with pytest.raises(LoginFailed, match="--password"):
        service.start_wechat().poll()


def test_someone_else_cannot_take_over(ruc: FakeRuc, service: LoginService) -> None:
    """登录链接会发到群里或手机上，别人点了也不能把监控对象换掉。"""
    sign_in(ruc, service)
    before = service.store.load()
    pending = service.start_wechat()
    ruc.confirm(pending.link, "2023209999")
    with pytest.raises(LoginFailed, match="不是这里绑定的账号"):
        pending.poll()
    assert service.store.load() == before


def test_switching_account_clears_records(ruc: FakeRuc, service: LoginService) -> None:
    sign_in(ruc, service)
    with service.store.update() as state:
        state.missing = {"1": 1}
    pending = service.start_wechat(switch=True)
    ruc.confirm(pending.link, "2023209999")
    pending.poll()
    state = service.store.load()
    assert (state.owner, state.missing) == ("2023209999", {})


# ---- 密码 ----


@pytest.mark.parametrize("encrypted", [False, True])
def test_password_login(ruc: FakeRuc, service: LoginService, encrypted: bool) -> None:
    ruc.page_encrypts = encrypted
    if encrypted:
        secret, ruc.password = ruc.password, rsa_encrypt(ruc.password)
    else:
        secret = ruc.password
    pending = service.start_password()
    assert pending.needs_captcha
    assert pending.captcha()
    session = pending.submit(ruc.username, secret, "8333")
    assert session.method == "password"
    assert session.cas_expires_at  # 勾选了 7 天内自动登录
    assert ruc.logins[-1]["rememberMe"] == "true"
    assert secret.encode() not in service.store.vault.open(service.store.path.read_bytes())


def test_wrong_password_shows_the_reason_and_allows_another_try(
    ruc: FakeRuc, service: LoginService
) -> None:
    pending = service.start_password()
    pending.captcha()
    with pytest.raises(LoginFailed, match="用户名或密码错误"):
        pending.submit(ruc.username, "wrong", "8333")
    with pytest.raises(LoginFailed, match="验证码错误"):
        pending.submit(ruc.username, ruc.password, "0000")
    assert len(ruc.logins) == 2  # 绝不自动重试，免得把账号锁住
    pending.captcha()
    assert pending.submit(ruc.username, ruc.password, "8333").username == ruc.username


# ---- 记住密码 ----


@pytest.fixture
def remembered(ruc: FakeRuc, service: LoginService) -> LoginService:
    """用密码登录过，并且勾选了记住密码。"""
    pending = service.start_password()
    pending.captcha()
    pending.submit(ruc.username, ruc.password, "8333", remember=True)
    return service


def test_remembered_password_only_needs_the_captcha(ruc: FakeRuc, remembered: LoginService) -> None:
    ruc.expire_everything()
    pending = remembered.start_password()
    assert pending.saved and pending.saved.username == ruc.username
    pending.captcha()
    with pytest.raises(LoginFailed, match="验证码错误"):
        pending.submit_saved("0000")
    pending.captcha()
    assert pending.submit_saved("8333").method == "password"
    assert ruc.logins[-1]["password"] == ruc.password
    state = remembered.store.load()
    assert state.credentials == pending.saved  # 填错过验证码，也还记着
    assert ruc.password not in repr(state)


@pytest.mark.parametrize("how", ["logout", "forget_password", "typed", "switched"])
def test_saved_password_is_deleted(ruc: FakeRuc, remembered: LoginService, how: str) -> None:
    if how == "typed":  # 重新输入了一遍，这次没有勾选
        pending = remembered.start_password()
        pending.captcha()
        pending.submit(ruc.username, ruc.password, "8333")
    elif how == "switched":
        wechat = remembered.start_wechat(switch=True)
        ruc.confirm(wechat.link, "2023209999")
        wechat.poll()
    else:
        getattr(remembered, how)()
    assert remembered.store.load().credentials is None
    with pytest.raises(LoginFailed, match="没有保存过密码"):
        remembered.start_password().submit_saved("8333")


def test_saved_password_is_not_offered_for_another_account(remembered: LoginService) -> None:
    assert remembered.start_password(switch=True).saved is None


def test_password_deleted_in_another_window_stays_deleted(remembered: LoginService) -> None:
    pending = remembered.start_password()
    pending.captcha()
    remembered.forget_password()
    pending.submit_saved("8333")
    assert remembered.store.load().credentials is None


# ---- 粘贴 token、导入会话 ----


def test_token_login(ruc: FakeRuc, service: LoginService) -> None:
    sign_in(ruc, service)
    token = next(iter(ruc.tokens))
    assert service.use_token(f' "{token}" ').method == "token"


def test_exported_session_is_adopted_only_when_newer(
    ruc: FakeRuc, config: Config, service: LoginService
) -> None:
    sign_in(ruc, service)
    exported = service.store.load().session
    assert exported is not None
    config.session = export_session(Vault(config.key), exported, ruc.username)
    assert not service.adopt_exported()  # 本地的就是这一份
    service.store.save(State())
    assert service.adopt_exported()
    assert service.store.load().owner == ruc.username


# ---- 登录态 ----


def test_silent_login_after_the_token_dies(ruc: FakeRuc, service: LoginService) -> None:
    sign_in(ruc, service)
    ruc.expire_tokens()
    client = service.client(service.store.load())
    client.ensure()
    assert client.jw.token in ruc.tokens


def test_login_is_required_after_everything_expires(ruc: FakeRuc, service: LoginService) -> None:
    sign_in(ruc, service)
    ruc.expire_everything()
    with pytest.raises(LoginRequired, match="过期"):
        service.client(service.store.load()).ensure()
    with pytest.raises(LoginRequired, match="还没有登录"):
        service.client().ensure()


def test_token_is_renewed_when_it_gets_old(ruc: FakeRuc, service: LoginService) -> None:
    sign_in(ruc, service)
    state = service.store.load()
    assert state.session is not None
    fresh = service.client(state)
    fresh.ensure()
    assert ruc.count("renew") == 0
    state.session.renewed_at -= 3600
    old = service.client(state)
    old.ensure()
    assert ruc.count("renew") == 1
    assert old.export().token in ruc.tokens


# ---- 页面解析 ----


def test_login_page_error_messages() -> None:
    def error(html: str) -> str:
        text = LOGIN_PAGE.format(action="", script="", error=html, execution="e", lt="LT-1")
        return parse_login_page("http://x", text).error

    assert error("") == ""
    assert error('<span id="msg2" class="errors"> 验证码 <b>错误</b> </span>') == "验证码 错误"
    assert error("<div id='msg'>&#36134;&#21495;被锁定</div>") == "账号被锁定"
