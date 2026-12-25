"""在服务器上安装：看看合不合适，准备一个专用的用户，再把程序装进去。

到这里为止都不碰登录状态和成绩，也不影响正在这台电脑上运行的查分和选课。
"""

from __future__ import annotations

import functools
import gzip
import hashlib
import io
import json
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

import ruc_score
from ruc_score import __version__
from ruc_score.errors import ServerError
from ruc_score.remote import MARK
from ruc_score.remote.ssh import Address, Connection, Done, Key, LoginRefused, connect

USER = "ruc-score"
"""在服务器上专门运行它的用户。"""
BASE = ".local/share/ruc-score"
PYTHON = "cpython-3.13.18+20261215-{}-unknown-linux-gnu-install_only_stripped"
SOURCES = (
    "https://registry.npmmirror.com/-/binary/python-build-standalone/20261215",
    "https://mirror.nju.edu.cn/github-release/astral-sh/python-build-standalone/20261215",
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261215",
)
"""挨个试，内容都要和下面的校验值对上，所以从哪里下载都一样。"""
CHECKSUMS = {
    "x86_64": "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
    "aarch64": "6ba18019c976442543df14609e3c8d32943a85dff417900cea3fc9290a61748d",
}
SPACE_MB = 500
"""装一个版本要留出的地方。装好就用不了这么多了。"""
TOO_OLD = "这台服务器的系统太旧了，请在云控制台里重装成 Ubuntu 22.04、24.04 或者 Debian 12"

Report = Callable[[str], None]


@dataclass(frozen=True)
class Machine:
    name: str
    """系统的名字，例如 Ubuntu 22.04.5 LTS。"""
    arch: str
    admin: tuple[str, ...] | None
    """用管理员身份运行命令时，前面要加什么。没有这个权限是 ``None``。"""


def examine(connection: Connection) -> Machine:
    """看看服务器是什么样的。不合适就说明原因，这时还什么都没有改。"""
    done = _script(connection, "probe.sh", package()[0])
    found = dict(line.split("=", 1) for line in done.output.splitlines() if "=" in line)
    if found.get("system") != "Linux":
        raise Refused("只能放到 Linux 服务器上")
    if found.get("machine") not in CHECKSUMS:
        raise Refused(f"不支持这台服务器的处理器（{found.get('machine')}）")
    if _version(found.get("systemd")) < (239,) or _version(found.get("glibc")) < (2, 28):
        name = found.get("name")
        raise Refused(f"{TOO_OLD}。现在是 {name}" if name else TOO_OLD)
    missing = [tool for tool in ("tar", "gzip", "sha256sum", "loginctl") if not found.get(tool)]
    if missing or not any(found.get(tool) for tool in ("curl", "wget", "python3")):
        raise Refused(f"这台服务器上缺少 {'、'.join(missing) or 'curl'}，请先装上")
    if not found.get("ready") and int(found.get("space") or 0) < SPACE_MB:
        raise Refused(f"服务器的硬盘快满了，至少要空出 {SPACE_MB} MB")
    if found.get("existing"):
        raise Refused(
            f"服务器上的 {connection.address.user} 自己装过一份 RUC-Score，两份会互相挤掉登录。"
            "请先在那边运行 ruc-score autostart --off"
        )
    admin = () if found.get("uid") == "0" else ("sudo", "-n") if found.get("sudo") else None
    return Machine(found.get("name", ""), found["machine"], admin)


def make_user(connection: Connection, machine: Machine, key: Key, host: Key) -> Address:
    """让这台电脑的钥匙可以登录，返回以后用哪个用户登录。

    有管理员权限的话，准备一个专用的用户；没有的话，就用本人给的这个。
    新的登录试通之前，原来的连接不能断：万一登录不了，还要靠它收拾。
    """
    address = connection.address
    if machine.admin is None:
        done = _script(connection, "authorize.sh", key.line)
        if done.code == 9:
            raise ServerError(
                f"还差一步：请让管理员在服务器上运行 sudo loginctl enable-linger {address.user}，"
                "程序才能在你退出登录以后接着运行，然后再试一次"
            )
        _insist(done, "没能把钥匙放到服务器上")
    else:
        address = Address(address.host, address.port, USER)
        _insist(_script(connection, "prepare.sh", USER, admin=machine.admin), "没能新建用户")
        as_user = (*machine.admin, "runuser", "-u", USER, "--")
        done = _script(connection, "authorize.sh", key.line, admin=as_user)
        _insist(done, "没能把钥匙放到服务器上")
    try:
        connect(address, host, key=key).close()
    except LoginRefused:
        raise ServerError(
            f"服务器不让 {address.user} 登录。多半是 /etc/ssh/sshd_config 里用 AllowUsers 或者 "
            f"AllowGroups 限定了哪些用户能登录，请把 {address.user} 加进去再试"
        ) from None
    return address


def install(connection: Connection, machine: Machine, report: Report) -> None:
    """装好这个版本，还不启动。装过的就不用再装。"""
    python = PYTHON.format(machine.arch)
    sources = [f"{place}/{python}.tar.gz" for place in SOURCES]
    checksum = CHECKSUMS[machine.arch]
    fetch = _script(
        connection, "python.sh", python, checksum, *sources, timeout=1800, on_line=report
    )
    _insist(fetch, "没能装上 Python")
    build, archive = package()
    done = connection.run(
        *(f"{BASE}/{python}/bin/python3", "-I", "-c", _text("setup.py"), build),
        data=archive,
        timeout=900,
        on_line=report,
    )
    _insist(done, "没能装上程序")


def remove(connection: Connection, move: str, key: Key, *, everyone: bool = False) -> bool:
    """停下来，全部删掉，这台电脑的钥匙也不能再登录。

    别的电脑也连着的，要本人说了 ``everyone`` 才删，不然抛出 :class:`Shared`。
    从别的电脑搬来的不会动，只收回钥匙；它要是还在运行，就返回 ``False``。
    """
    also = "everyone" if everyone else ""
    done = _script(connection, "remove.sh", move, key.line, key.fingerprint, also)
    _insist(done, "没能删掉服务器上的程序")
    said = done.output.splitlines()
    if "shared" in said:
        raise Shared(
            "服务器上的没有删，还在运行，因为最近一周里另一台电脑也连过它（重装以前的这台也算）。"
            "两边都运行会互相挤掉登录，也可能各选各的课，最好只留一边"
        )
    return "another" not in said


def ask(
    connection: Connection, command: str, order: dict[str, Any] | None = None, *, build: str = ""
) -> dict[str, Any]:
    """让服务器上的程序做一件事，见 ``agent.py``。``build`` 不写就是正在用的那个版本。"""
    python = f"{BASE}/{build or 'current'}/bin/python"
    data = json.dumps(order or {}).encode()
    module = ("-I", "-m", "ruc_score.remote.agent")  # -I：那个目录里别的 .py 文件不算数
    limit = 60 if command == "status" else 240  # 别的可能要等查分停下，或者等新的启动
    done = connection.run(python, *module, command, data=data, timeout=limit)
    try:
        answer: dict[str, Any] = json.loads(done.output.rpartition(f"{MARK}\n")[2])
    except ValueError:
        if done.code in {126, 127}:
            raise NotInstalled("服务器上的程序不见了") from None
        raise ServerError(f"服务器上的程序出错了：{done.reason}") from None
    if "error" in answer:
        raise (Taken if answer.get("taken") else Refused)(answer["error"])
    return answer


class Refused(ServerError):
    """连得上服务器，但是要它做的事做不了，已经说明了原因。"""


class Taken(ServerError):
    """查分和选课已经由另一台电脑接手了。"""


class Shared(ServerError):
    """另一台电脑也连着服务器上的这一份，所以没有删。"""


class NotInstalled(ServerError):
    """服务器上没有装，或者已经删掉了。"""


@functools.cache
def package() -> tuple[str, bytes]:
    """这个程序自己，打包成服务器上能用的样子。返回版本目录的名字和压缩包。"""
    root = Path(ruc_score.__file__).parent
    digest, packed = hashlib.sha256(), io.BytesIO()
    with (
        gzip.GzipFile(fileobj=packed, mode="wb", mtime=0) as zipped,
        tarfile.open(fileobj=zipped, mode="w") as archive,
    ):
        for path in sorted(root.rglob("*")):
            name = path.relative_to(root.parent).as_posix()
            if not path.is_file() or path.suffix == ".pyc" or name.startswith("ruc_score/desktop/"):
                continue
            content = path.read_bytes()
            # 只统一文本文件的换行。PNG 的文件头本身就含有 CRLF。
            if path.suffix not in {".woff2", ".png"}:
                content = content.replace(b"\r\n", b"\n")
            digest.update(f"{name}\0{len(content)}\0".encode() + content)
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
    return f"{__version__}-{digest.hexdigest()[:10]}", packed.getvalue()


def _script(
    connection: Connection,
    name: str,
    *arguments: str,
    admin: tuple[str, ...] = (),
    timeout: float = 60,
    on_line: Report | None = None,
) -> Done:
    """在服务器上运行 ``sh`` 目录里的一个脚本。"""
    return connection.run(
        *(*admin, "sh", "-s", "--", *arguments),
        data=_text(f"sh/{name}").encode(),
        timeout=timeout,
        on_line=on_line,
    )


def _text(name: str) -> str:
    text = files("ruc_score.remote").joinpath(name).read_text(encoding="utf-8")
    return text.replace("\r\n", "\n")


def _insist(done: Done, problem: str) -> None:
    if not done.ok:
        raise Refused(f"{problem}：{done.reason}")


def _version(text: str | None) -> tuple[int, ...]:
    return tuple(int(part) for part in (text or "").split(".") if part.isdigit())
