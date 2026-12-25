from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import pytest

from conftest import KEY, Clock, Inbox, sign_in
from fake_center import section
from fake_ruc import FakeRuc, course, summary
from ruc_score import cli, web
from ruc_score.config import Config, MonitorConfig
from ruc_score.login import LoginService
from ruc_score.monitor import Monitor
from ruc_score.remote.place import Place
from ruc_score.storage import State, Vault, import_session


@pytest.fixture
def run(ruc: FakeRuc, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """像在终端里那样运行命令，返回 ``(退出码, 输出)``。"""
    # 不管几点跑测试，都算在查分时段里
    monkeypatch.setattr(MonitorConfig, "is_active", lambda *_: True)
    monkeypatch.setenv("RUC_SCORE_KEY", KEY)
    monkeypatch.setenv("RUC_SCORE_CAS_URL", ruc.cas_url)
    monkeypatch.setenv("RUC_SCORE_JW_URL", ruc.base)
    monkeypatch.setenv("COLUMNS", "160")
    ruc.rows = [course("数据结构", "92", jd=4.0, cjxm1="95"), course("=1+1", "87"), summary()]

    def invoke(*args: str) -> tuple[int, str]:
        monkeypatch.setattr("sys.argv", ["ruc-score", *args])
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = int(exc.code or 0)
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return invoke


@pytest.fixture
def signed_in(ruc: FakeRuc, config: Config) -> LoginService:
    service = LoginService(config, config.store())
    sign_in(ruc, service)
    return service


def test_before_login(run) -> None:
    assert run("check") == (3, "还没有登录\n")
    code, output = run("show")
    assert (code, "ruc-score login" in output) == (1, True)
    code, output = run("status")
    assert (code, "未登录" in output) == (0, True)
    assert run("export-session")[0] == 3


def test_wechat_login_shows_a_scannable_link(run, ruc: FakeRuc, monkeypatch) -> None:
    show = cli.show_qrcode

    def scan(pending) -> None:
        show(pending)
        ruc.confirm(pending.link)

    monkeypatch.setattr(cli, "show_qrcode", scan)
    code, output = run("login")
    assert code == 0
    assert "weChatServiceCASLogin?service=" in output
    assert f"登录成功：{ruc.name}（{ruc.username}）" in output


def test_password_login_can_be_remembered(run, ruc: FakeRuc, config: Config, monkeypatch) -> None:
    def answer(*answers: str | bool) -> None:
        coming = iter(answers)
        for question in ("prompt", "confirm"):
            monkeypatch.setattr(cli.click, question, lambda *_, **__: next(coming))

    opened: list[Path] = []
    monkeypatch.setattr(cli.click, "launch", lambda path: opened.append(Path(path)))

    answer(ruc.username, ruc.password, True, "8333")  # 学工号、密码、要记住、验证码
    assert f"登录成功：{ruc.name}" in run("login", "--password")[1]
    answer(True, "8333")  # 用保存的密码、验证码
    assert f"登录成功：{ruc.name}" in run("login", "--password")[1]
    assert "重新登录只用填验证码" in run("status")[1]
    answer(False, ruc.username, ruc.password, False, "8333")  # 重新输入，不再记住
    assert run("login", "--password")[0] == 0
    assert config.store().load().credentials is None
    assert [path.exists() or path.parent.exists() for path in opened] == [False] * 3


def test_logout(run, signed_in: LoginService) -> None:
    run("check")
    assert run("logout") == (0, "已退出登录，成绩记录还在\n")
    assert "未登录" in run("status")[1]
    assert run("show")[0] == 0


def test_check_show_and_export(run, signed_in: LoginService, tmp_path: Path) -> None:
    assert run("check") == (0, "首次运行，已记录 2 门课程\n")
    output = run("show")[1]
    assert "数据结构" in output
    assert "总绩点 3.700" in output
    code, output = run("show", "-s", "1999")
    assert (code, "没有找到" in output) == (1, True)
    assert json.loads(run("show", "--json")[1])["student"]["name"] == "测试同学"

    target = tmp_path / "成绩.csv"
    assert run("export", str(target))[0] == 0
    rows = list(csv.DictReader(target.read_text(encoding="utf-8-sig").splitlines()))
    assert (rows[0]["课程"], rows[0]["平时"], rows[0]["等级"]) == ("数据结构", "95", "A")
    assert rows[1]["课程"] == "'=1+1"  # 不能被表格软件当成公式
    assert run("export", str(tmp_path / "x.pdf"))[0] == 1


def test_export_session_for_the_cloud(run, signed_in: LoginService, ruc: FakeRuc) -> None:
    code, output = run("export-session")
    assert code == 0
    assert import_session(Vault(KEY), output)[1] == ruc.username


def test_commands_while_running_on_a_server(run, signed_in: LoginService, config: Config) -> None:
    run("check")
    where = ("203.0.113.7", 22, "ruc-score", "ssh-ed25519 A")
    Place("there", "move-1", 1.0, *where, secret="00").save(config.home)
    for command in ("check", "watch", "login", "logout", "export-session"):
        code, output = run(command)
        assert (code, "现在在服务器上运行" in output) == (2, True), command
    code, output = run("status")
    assert (code, "服务器 203.0.113.7" in output) == (0, True)
    assert "数据结构" in run("show")[1], "留的底还能看"
    assert "不受影响" in run("web", "--stop")[1]
    Place("moving", "move-1", 1.0, *where, secret="00").save(config.home)
    assert "搬到一半" in run("web", "--stop")[1]


def test_errors_do_not_mix_with_piped_output(
    run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """导出的登录态常被重定向到文件或剪贴板，里面不能混进报错。"""
    monkeypatch.setattr("sys.argv", ["ruc-score", "export-session"])
    with pytest.raises(SystemExit):
        cli.main()
    captured = capsys.readouterr()
    assert (captured.out, "还没有登录" in captured.err) == ("", True)


def test_watch_until_interrupted(run, signed_in, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(Monitor, "_sleep", interrupt)
    code, output = run("watch")
    assert (code, "首次运行，已记录 2 门课程" in output, "监控已停止" in output) == (0, True, True)


def test_watch_refuses_to_start_with_a_wrong_key(run, signed_in, monkeypatch) -> None:
    monkeypatch.setenv("RUC_SCORE_KEY", "not-the-same-key-as-before")
    code, output = run("watch")
    assert (code, "解密失败" in output) == (2, True)


@pytest.mark.parametrize("started", [True, False])
def test_autostart_reports_whether_the_panel_is_up(run, monkeypatch, started: bool) -> None:
    monkeypatch.setattr(cli.autostart, "enable", lambda _: None)
    monkeypatch.setattr(web, "wait_until_running", lambda _: started)
    code, output = run("autostart")
    assert (code == 0, "已开启" in output, "原因见" in output) == (started, started, not started)


def test_doctor_before_login(run) -> None:
    code, output = run("doctor")
    assert "课表" in output
    assert (code, output.count("待办"), output.count("失败")) == (0, 4, 0)


def test_doctor_in_the_cloud(run, signed_in: LoginService, ruc: FakeRuc, monkeypatch) -> None:
    monkeypatch.setenv("RUC_SCORE_SESSION", run("export-session")[1])
    signed_in.store.save(State())
    output = run("doctor")[1]
    assert "正常 登录状态：有效" in output
    assert ruc.username not in output


def test_doctor(run, signed_in: LoginService, ruc: FakeRuc) -> None:
    code, output = run("doctor")
    assert code == 0, output
    assert "接口全部一致" in output
    ruc.expire_everything()
    code, output = run("doctor")
    assert (code, output.count("失败")) == (1, 1)


def test_doctor_reads_everything_selection_needs(
    run, signed_in: LoginService, ruc: FakeRuc
) -> None:
    def about_selection() -> str:
        return re.search(r"(\w+ 选课：.+)", run("doctor")[1])[1]

    ruc.center.rows["15"] = [section("史学概论"), section("目录学")]
    assert about_selection() == "正常 选课：先到先得，2 类课，通识课有 2 个班"
    read = [call.rpartition("/")[2] for call in ruc.calls]
    assert {"getUserKb", "findXkResList", "findZxKcByXxkc"} <= {*read}
    assert ruc.center.orders == []
    ruc.center.menu = {}
    assert about_selection().startswith("失败 选课：看不懂学校返回的课程类别")
    ruc.center.kinds = []
    assert about_selection().startswith("正常 选课：这一轮没有常规选课")
    ruc.center.listed = False
    assert about_selection() == "正常 选课：现在没有能进入的选课"


def test_bad_config_is_a_readable_error(run, monkeypatch) -> None:
    monkeypatch.setenv("RUC_SCORE_CONFIG", "[monitor]\ninterval = 5\n")
    code, output = run("status")
    assert (code, "是不是想写 monitor.interval_minutes" in output) == (2, True)


def test_keygen(run) -> None:
    first, second = run("keygen")[1].strip(), run("keygen")[1].strip()
    assert first != second
    Vault(first)


def test_test_notify(run, inbox: Inbox, monkeypatch) -> None:
    assert run("test-notify")[0] == 2
    monkeypatch.setenv("WEBHOOK_URL", "http://inbox.test")
    assert run("test-notify") == (0, "已发送 自定义 Webhook\n")
    inbox.broken = True
    assert run("test-notify")[0] == 1


# ---- GitHub Actions ----


@pytest.fixture
def ci(run, monkeypatch, inbox: Inbox):
    monkeypatch.setenv("WEBHOOK_URL", "http://inbox.test")
    return lambda: run("check", "--ci")


def test_ci_without_secrets_does_nothing(run, monkeypatch) -> None:
    monkeypatch.delenv("RUC_SCORE_KEY")
    code, output = run("check", "--ci")
    assert (code, output.startswith("::notice::")) == (0, True)


def test_ci_needs_a_channel(run) -> None:
    assert run("check", "--ci")[0] == 2


def test_ci_logs_never_contain_grades(
    ci, ruc: FakeRuc, signed_in: LoginService, inbox: Inbox
) -> None:
    ci()
    ruc.rows.append(course("微观经济学", "61"))
    code, output = ci()
    assert (code, output) == (0, "发现 1 条成绩动态\n")
    assert inbox.titles[-1] == "出分了：微观经济学 61"


def test_ci_first_run_pushes_the_login_link(ci, ruc: FakeRuc, inbox: Inbox, monkeypatch) -> None:
    plain = cli.render_plain

    def scan(code) -> str:
        ruc.confirm(inbox[0].url)
        return plain(code)

    monkeypatch.setattr(cli, "render_plain", scan)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    code, output = ci()
    assert code == 0
    assert "首次运行，已记录 2 门课程" in output
    assert inbox.titles == ["需要重新登录教务系统", "成绩监控已开始运行"]


def test_public_logs_never_reveal_student_numbers(
    ci, ruc: FakeRuc, signed_in: LoginService, inbox: Inbox, monkeypatch, caplog
) -> None:
    """公开仓库的日志谁都能看，也谁都能扫日志里的二维码。"""
    ci()
    ruc.expire_everything()
    plain, stranger = cli.render_plain, "2023999999"

    def scan(code) -> str:
        ruc.confirm(inbox[-1].url, stranger)
        return plain(code)

    monkeypatch.setattr(cli, "render_plain", scan)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    log = ci()[1] + caplog.text
    assert "不是这里绑定的账号" in log
    assert ruc.username not in log
    assert stranger not in log
    assert signed_in.store.load().owner == ruc.username


def test_scheduled_runs_do_not_print_the_qrcode(ci, inbox: Inbox, monkeypatch) -> None:
    monkeypatch.setenv("RUC_SCORE_CONFIG", "[login]\nwait_minutes = 0\n")
    assert "█" not in ci()[1]
    assert inbox.titles == ["需要重新登录教务系统"]
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert "█" in ci()[1]


def test_ci_only_keeps_the_login_alive_at_night(
    ci, ruc: FakeRuc, signed_in: LoginService, monkeypatch
) -> None:
    monkeypatch.setattr(MonitorConfig, "is_active", lambda *_: False)
    assert ci() == (0, "不在查分时段，已维持登录\n")
    assert ruc.count("findKccjList") == 0
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert "已记录 2 门课程" in ci()[1]


def test_ci_stays_green_during_outages(ci, ruc: FakeRuc, signed_in: LoginService) -> None:
    ruc.broken.add("findKccjList")
    code, output = ci()
    assert (code, output.startswith("::warning::")) == (0, True)


def test_ci_adopts_the_exported_session(ci, ruc: FakeRuc, signed_in, monkeypatch, run) -> None:
    monkeypatch.setenv("RUC_SCORE_SESSION", run("export-session")[1])
    signed_in.store.save(State())
    assert "已采用 RUC_SCORE_SESSION" in ci()[1]


def test_manual_run_may_push_the_link_again(
    ci, config: Config, inbox: Inbox, monkeypatch, clock: Clock
) -> None:
    monkeypatch.setenv("RUC_SCORE_CONFIG", "[login]\nwait_minutes = 0\n")
    monkeypatch.setattr("ruc_score.config.MonitorConfig.is_active", lambda *_: True)
    ci()
    ci()
    assert len(inbox) == 1
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    ci()
    assert len(inbox) == 2
