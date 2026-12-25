"""往服务器上装：看看合不合适，准备用户，装什么上去。脚本本身由 test_server_live.py 检查。"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import tomlkit

from ruc_score import __version__
from ruc_score.errors import ServerError
from ruc_score.remote import MARK, agent, deploy
from ruc_score.remote.deploy import Machine
from ruc_score.remote.ssh import Address, Done, Key, LoginRefused

ROOT = Path(__file__).parents[1]
GOOD = {
    "system": "Linux",
    "machine": "x86_64",
    "name": "Ubuntu 24.04.2 LTS",
    "uid": "0",
    "glibc": "2.39",
    "systemd": "255",
    "space": "20000",
    "curl": "/usr/bin/curl",
    "tar": "/usr/bin/tar",
    "gzip": "/usr/bin/gzip",
    "sha256sum": "/usr/bin/sha256sum",
    "loginctl": "/usr/bin/loginctl",
}


class Wire:
    """记下运行了什么，按准备好的回答。"""

    def __init__(self, *answers: Done, user: str = "root") -> None:
        self.address = Address("203.0.113.7", 22, user)
        self.commands: list[tuple[str, ...]] = []
        self.data: list[bytes] = []
        self._answers = list(answers)

    def run(
        self,
        *command: str,
        data: bytes = b"",
        timeout: float = 60,
        on_line: Callable[[str], None] | None = None,
    ) -> Done:
        self.commands.append(command)
        self.data.append(data)
        return self._answers.pop(0) if self._answers else Done(0, b"", "")


def probe(**changes: str) -> Wire:
    found = {**GOOD, **changes}
    text = "".join(f"{name}={value}\n" for name, value in found.items())
    return Wire(Done(0, text.encode(), ""))


def test_suitable_servers() -> None:
    assert deploy.examine(probe()) == Machine("Ubuntu 24.04.2 LTS", "x86_64", ())
    sudo = deploy.examine(probe(uid="1000", sudo="yes", machine="aarch64"))
    assert (sudo.arch, sudo.admin) == ("aarch64", ("sudo", "-n"))
    assert deploy.examine(probe(uid="1000", sudo="")).admin is None
    assert deploy.examine(probe(curl="", python3="/usr/bin/python3"))
    assert deploy.examine(probe(space="120", ready="yes")), "已经装好的，不用再占地方"


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"system": "FreeBSD"}, "只能放到 Linux"),
        ({"machine": "i686"}, "处理器（i686）"),
        ({"systemd": "219", "name": "CentOS Linux 7"}, "太旧了.*CentOS Linux 7"),
        ({"systemd": ""}, "太旧了"),
        ({"glibc": "2.17"}, "太旧了"),
        ({"glibc": ""}, "太旧了"),
        ({"curl": ""}, "缺少 curl"),
        ({"gzip": ""}, "缺少 gzip"),
        ({"space": "120"}, "硬盘快满了"),
        ({"existing": "/root/.config/systemd/user/ruc-score.service"}, "autostart --off"),
    ],
)
def test_unsuitable_servers(changes: dict[str, str], problem: str) -> None:
    with pytest.raises(deploy.Refused, match=problem):  # 连得上，和连不上不是一回事
        deploy.examine(probe(**changes))


@pytest.mark.skipif(sys.platform == "win32", reason="要在 Linux 上运行脚本")
@pytest.mark.parametrize(
    ("unit", "found"),
    [
        ("", False),
        ("[Service]\nExecStart=/home/me/.local/bin/ruc-score web --no-browser\n", True),
        (agent.UNIT_TEXT, False),
    ],
)
def test_copy_that_the_user_installed(unit: str, found: bool, tmp_path: Path) -> None:
    """本人自己装的那份要先停掉。我们装的不算，哪怕手动删的时候落下了这个文件。"""
    path = tmp_path / ".config/systemd/user/ruc-score.service"
    path.parent.mkdir(parents=True)
    if unit:
        path.write_text(unit, encoding="utf-8")
    script = (ROOT / "src/ruc_score/remote/sh/probe.sh").read_bytes()
    env = {**os.environ, "HOME": str(tmp_path)}
    done = subprocess.run(["sh", "-s", "--", "x"], input=script, env=env, stdout=subprocess.PIPE)
    lines = done.stdout.decode().splitlines()
    assert done.returncode == 0
    assert "system=Linux" in lines or sys.platform != "linux"
    assert (f"existing={path}" in lines) == found


@pytest.fixture
def logins(monkeypatch: pytest.MonkeyPatch) -> list[Address]:
    """用新的钥匙登录过哪些用户。"""
    tried: list[Address] = []

    class Session:
        def close(self) -> None: ...

    def connect(address: Address, host: Key, *, key: Key) -> Session:
        tried.append(address)
        return Session()

    monkeypatch.setattr(deploy, "connect", connect)
    return tried


@pytest.mark.parametrize("admin", [(), ("sudo", "-n")])
def test_a_user_of_its_own(admin: tuple[str, ...], logins: list[Address]) -> None:
    key, wire = Key.generate(), Wire()
    address = deploy.make_user(wire, Machine("", "x86_64", admin), key, key)
    assert address.user == "ruc-score"
    assert logins == [address], "新的登录要试一遍才算数"
    prepare, authorize = wire.commands
    assert prepare == (*admin, "sh", "-s", "--", "ruc-score")
    assert authorize == (
        *(*admin, "runuser", "-u", "ruc-score", "--"),
        *("sh", "-s", "--", key.line),
    )


def test_without_the_right_to_add_users(logins: list[Address]) -> None:
    key, wire = Key.generate(), Wire(user="student")
    assert deploy.make_user(wire, Machine("", "x86_64", None), key, key).user == "student"
    assert wire.commands == [("sh", "-s", "--", key.line)]
    wire = Wire(Done(9, b"", ""), user="student")
    with pytest.raises(ServerError, match="sudo loginctl enable-linger student"):
        deploy.make_user(wire, Machine("", "x86_64", None), key, key)


def test_server_that_limits_who_may_log_in(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise LoginRefused("不让登录")

    monkeypatch.setattr(deploy, "connect", refuse)
    key = Key.generate()
    with pytest.raises(ServerError, match=r"AllowUsers.*ruc-score"):
        deploy.make_user(Wire(), Machine("", "x86_64", ()), key, key)


def test_install() -> None:
    wire = Wire()
    deploy.install(wire, Machine("", "x86_64", ()), lambda _: None)
    python, setup = wire.commands
    assert deploy.CHECKSUMS["x86_64"] in python
    assert [text.split("/")[2] for text in python if text.startswith("https://")] == [
        "registry.npmmirror.com",
        "mirror.nju.edu.cn",
        "github.com",
    ]
    assert setup[-1] == deploy.package()[0]
    assert wire.data[-1] == deploy.package()[1]


def test_problems_are_passed_on() -> None:
    wire = Wire(Done(1, "正在下载 Python（0 / 32 MB）\n".encode(), "下载不下来。过一会儿再试"))
    with pytest.raises(deploy.Refused, match="没能装上 Python：下载不下来"):
        deploy.install(wire, Machine("", "x86_64", ()), lambda _: None)


# ---- 让它做事 ----


def answer(text: str, before: str = "") -> Done:
    return Done(0, f"{before}{MARK}\n{text}\n".encode(), "")


def test_asking() -> None:
    wire = Wire(answer('{"version": "1"}'))
    assert deploy.ask(wire, "status") == {"version": "1"}
    assert wire.commands[0][0].endswith("/current/bin/python")
    assert wire.commands[0][1] == "-I", "主目录里要是有个 random.py，不能用到它"
    deploy.ask(wire := Wire(answer("{}")), "begin", {"move": "x"}, build="2.3.0-abc")
    assert wire.commands[0][0].endswith("/2.3.0-abc/bin/python")
    assert json.loads(wire.data[0]) == {"move": "x"}


def test_server_that_greets_everyone() -> None:
    """有的人让服务器一登录就显示几句话，里面可能也有像是回答的东西。"""
    greeting = 'Welcome!\n{"version": "0"}\n'
    wire = Wire(answer('{"version": "1"}', before=greeting))
    assert deploy.ask(wire, "status") == {"version": "1"}


@pytest.mark.parametrize(
    ("done", "expected"),
    [
        (answer('{"error": "why"}'), deploy.Refused),
        (answer('{"error": "why", "taken": true}'), deploy.Taken),
        (Done(127, b"", "sh: 1: .local/share/ruc-score/current: not found"), deploy.NotInstalled),
        (Done(1, b"", "MemoryError"), ServerError),
        (Done(0, b"Welcome!", ""), ServerError),
    ],
)
def test_bad_answers(done: Done, expected: type[Exception]) -> None:
    with pytest.raises(expected) as caught:
        deploy.ask(Wire(done), "status")
    assert type(caught.value) is expected


def test_removing_says_what_is_left() -> None:
    wire, key = Wire(), Key.generate()
    assert deploy.remove(wire, "move-1", key)
    assert wire.commands == [("sh", "-s", "--", "move-1", key.line, key.fingerprint, "")]
    assert deploy.remove(Wire(Done(0, b"on a shared or another computer\n", "")), "move-1", key)
    assert not deploy.remove(Wire(Done(0, b"Welcome!\nanother\n", "")), "move-1", key)
    with pytest.raises(deploy.Shared, match="另一台电脑也连过它"):
        deploy.remove(Wire(Done(0, b"Welcome!\nshared\n", "")), "move-1", key)
    deploy.remove(wire, "move-1", key, everyone=True)
    assert wire.commands[-1][-1] == "everyone"


MINE = "restrict ssh-ed25519 AAAAmine RUC-Score-20261225"
THEIRS = "restrict ssh-ed25519 AAAAtheirs RUC-Score-20261224"
OWN = [b"ssh-rsa AAAAown me@laptop", "ssh-rsa AAAAold 我的旧电脑".encode("gbk"), b"\0\0\0"]
"""本人自己的钥匙，怎么样都不能少。断过电的话，文件里可能有一段空的。"""

ON_LINUX = pytest.mark.skipif(sys.platform == "win32", reason="要在 Linux 上运行脚本")


def run_remove(home: Path, *order: str) -> subprocess.CompletedProcess[bytes]:
    """真的运行 remove.sh，不过是在一个临时的目录里。"""
    script = (ROOT / "src/ruc_score/remote/sh/remove.sh").read_text(encoding="utf-8")
    find_home = 'HOME=$(getent passwd "$(id -u)" | cut -d : -f 6)\n'
    assert script.count("HOME=") == script.count(find_home) == 1, "不能动到真的家目录"
    for name, text in {
        "systemctl": '#!/bin/sh\n[ "$2" != is-active ]\n',
        "loginctl": "#!/bin/sh\n",
    }.items():
        path = home / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{home}/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
    return subprocess.run(
        ["sh", "-s", "--", *order],
        input=script.replace(find_home, "").encode(),
        env=env,
        cwd=home,
        capture_output=True,
    )


@ON_LINUX
@pytest.mark.parametrize(
    ("move", "taken", "everyone", "said", "left"),
    [
        ("move-1", "", "", "shared", [MINE, THEIRS]),  # 钥匙留着，本人可能还要停掉它
        ("move-1", "", "everyone", "", []),
        ("move-1", "SHA256:mine/1", "", "", []),  # 从这台电脑上好好地搬回来的
        ("move-1", "SHA256:theirs", "", "", [THEIRS]),  # 已经停了，剩下的归那台电脑删
        ("move-1", "SHA256:theirs", "everyone", "", [THEIRS]),
        ("move-2", "", "", "another", [THEIRS]),
        ("move-2", "SHA256:theirs", "", "", [THEIRS]),
    ],
)
def test_what_is_removed(
    move: str, taken: str, everyone: str, said: str, left: list[str], tmp_path: Path
) -> None:
    data, keys = tmp_path / ".local/share/ruc-score/data", tmp_path / ".ssh/authorized_keys"
    for name, text in {
        ".local/share/ruc-score/data/move-id": move,
        ".local/share/ruc-score/data/taken-by": taken,
        ".local/share/ruc-score/data/computers/SHA256:mine_1": "",
        ".local/share/ruc-score/data/computers/SHA256:theirs": "",
        ".config/systemd/user/ruc-score.service": "",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    keys.parent.mkdir()
    keys.write_bytes(b"\n".join([OWN[0], MINE.encode(), *OWN[1:], THEIRS.encode(), b""]))
    done = run_remove(tmp_path, "move-1", MINE.removeprefix("restrict "), "SHA256:mine/1", everyone)
    assert (done.returncode, done.stdout.decode().strip()) == (0, said), done.stderr.decode()
    found = keys.read_bytes().splitlines()
    assert [line for line in found if b"RUC-Score" not in line] == OWN
    assert [line.decode() for line in found if b"RUC-Score" in line] == left
    assert data.exists() == (left != [])
    if said == "shared":
        assert [path.name for path in (data / "computers").iterdir()] == ["SHA256:theirs"]


@ON_LINUX
def test_removing_waits_for_the_installation_to_stop(tmp_path: Path) -> None:
    """装到一半不装了，那边可能还在装。一边装一边删会剩下半份，下次还以为已经装好了。"""
    base = tmp_path / ".local/share/ruc-score"
    base.mkdir(parents=True)
    rest = f"echo; sleep 1; mkdir -p {base}/2.3.0; touch {base}/2.3.0/ready"
    installing = ["flock", str(base / "installing"), "sh", "-c", rest]
    with subprocess.Popen(installing, stdout=subprocess.PIPE) as other:
        assert other.stdout
        other.stdout.readline()
        done = run_remove(tmp_path, "move-1", "ssh-ed25519 AAAAmine", "SHA256:mine/1", "")
    assert done.returncode == 0, done.stderr.decode()
    assert not base.exists()


# ---- 装上去的内容 ----


def test_package() -> None:
    build, archive = deploy.package()
    assert build.startswith(f"{__version__}-")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as packed:
        names = packed.getnames()
        setup = packed.extractfile("ruc_score/remote/sh/remove.sh")
        assert setup and b"\r" not in setup.read()
        icon = "ruc_score/web/static/apple-touch-icon.png"
        image = packed.extractfile(icon)
        assert image and image.read() == (ROOT / "src" / icon).read_bytes()
    for needed in ("remote/agent.py", "remote/requirements.txt", "web/static/index.html"):
        assert f"ruc_score/{needed}" in names
    assert not [name for name in names if name.endswith(".pyc") or "/desktop/" in name]
    assert len(archive) < 2_000_000


def test_same_package_from_a_checkout_with_other_line_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """两台电脑装的是同一个版本，就不该互相把服务器上的更新来更新去。"""
    results = []
    for end in (b"\n", b"\r\n"):
        root = tmp_path / str(len(results)) / "ruc_score"
        (root / "__pycache__").mkdir(parents=True)
        (root / "__init__.py").write_bytes(end.join([b"a = 1", b"b = 2", b""]))
        (root / "__pycache__" / f"{len(results)}.pyc").write_bytes(b"x")
        monkeypatch.setattr(deploy.ruc_score, "__file__", str(root / "__init__.py"))
        deploy.package.cache_clear()
        results.append(deploy.package())
    deploy.package.cache_clear()
    assert results[0] == results[1]


def test_scripts_are_plain_shell() -> None:
    """服务器上的 sh 不一定是 bash。"""
    for script in (ROOT / "src/ruc_score/remote/sh").glob("*.sh"):
        text = script.read_text(encoding="utf-8")
        assert not re.search(r"\[\[|^\s*(local|function) |<<<|\$'", text, re.M), script.name


def test_locked_components() -> None:
    """服务器上装的组件和桌面版的是同样的版本，直接用到的一个不少。"""
    ours = (ROOT / "src/ruc_score/remote/requirements.txt").read_text(encoding="utf-8")
    locked = (ROOT / "packaging/requirements.txt").read_text(encoding="utf-8")
    entry = re.compile(r"^(?:([\w.-]+)==\S+ \\\n(?:    --hash=\S+(?: \\)?\n)+)", re.M)
    everything = {found[0] for found in entry.finditer(locked)}
    chosen = {found[1]: found[0] for found in entry.finditer(ours)}
    assert set(chosen.values()) <= everything, "改过 requirements.txt 以后要运行 server_lock.py"
    project = tomlkit.parse((ROOT / "pyproject.toml").read_text(encoding="utf-8")).unwrap()
    direct = {
        re.split(r"[\[<>=!~; ]", line)[0].lower()
        for line in project["project"]["dependencies"]
        if "python_version" not in line and "win32" not in line
    }
    assert direct - {"asyncssh"} <= {name.lower() for name in chosen}
    assert "asyncssh" not in chosen
