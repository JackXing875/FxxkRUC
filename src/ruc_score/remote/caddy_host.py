"""由桌面发给同一台 Linux 机器的系统 Python。只用标准库。

计划和代理密钥从标准输入读。部署后等待电脑确认，拒绝、超时或连接关闭都回滚。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import ipaddress
import json
import os
import platform
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if sys.platform != "win32":
    import fcntl
    import pwd

VERSION = "2.11.9"
ARCHIVES = {
    "x86_64": ("amd64", "5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb"),
    "aarch64": ("arm64", "5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165"),
}
BASE = Path("/etc/ruc-score-caddy")
SITE = BASE / "Caddyfile"
MAIN = Path("/etc/caddy/Caddyfile")
BINARY = Path("/usr/local/bin/ruc-score-caddy")
UNIT = Path("/etc/systemd/system/ruc-score-caddy.service")
SHARED = "caddy.service"
MARK = "# Managed by RUC-Score"
IMPORT = f"import {SITE}"
VERIFY = "RUC-SCORE-VERIFY"
LIMIT = 40 * 1024 * 1024
STATUS = "RUC-SCORE-STATUS "
RESULT = "RUC-SCORE-RESULT "


class Refused(Exception):
    """只把固定提示发给电脑，不转发可能带有密钥的工具输出。"""


def run(*args: str, optional: bool = False) -> str:
    try:
        result = subprocess.run(  # noqa: S603
            args, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if optional:
        # 查询未安装的 unit 时，有的 systemd 会同时返回 inactive 和非零状态。
        return result.stdout.decode("utf-8", "replace").strip() if result else ""
    if not result or result.returncode:
        raise Refused(f"{Path(args[0]).name} 没有执行成功，请检查服务状态和权限")
    return result.stdout.decode("utf-8", "replace").strip()


def service(unit: str, field: str) -> str:
    return run("systemctl", "show", "--value", "-p", field, unit, optional=True)


def addresses(domain: str, peer: str) -> tuple[list[str], bool]:
    """兼容公网地址经过 NAT 的 SSH 主机，也核对本机所有网卡。"""
    try:
        found = {
            ipaddress.ip_address(str(a[4][0]))
            for a in socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
        }
    except (OSError, ValueError):
        return [], False
    local = {peer}
    for line in run("ip", "-o", "addr", "show", optional=True).splitlines():
        parts = line.split()
        if len(parts) > 3 and parts[2] in {"inet", "inet6"}:
            local.add(parts[3].split("/")[0])
    match = all(a.is_global and not a.is_multicast and str(a) in local for a in found)
    return sorted(map(str, found)), bool(found) and match


def ports(local: int, pid: str) -> dict[str, str]:
    """读取主机自己的监听表。部署前用管理员权限核对所有者。"""
    owners: set[str] = set()
    if pid:
        with contextlib.suppress(OSError):
            for entry in Path(f"/proc/{int(pid)}/fd").iterdir():
                with contextlib.suppress(OSError):
                    owners.add(str(entry.readlink()))
    state = {"80": "free", "443": "free", "443/udp": "free", str(local): "free"}
    for protocol in ("tcp", "tcp6", "udp", "udp6"):
        table = Path("/proc/net") / protocol
        if not table.exists() and protocol.endswith("6"):
            continue
        tcp = protocol.startswith("tcp")
        for line in table.read_text().splitlines()[1:]:
            cols = line.split()
            if cols[3] != ("0A" if tcp else "07"):
                continue
            host, port = cols[1].split(":")
            number = str(int(port, 16)) + ("" if tcp else "/udp")
            if number not in state or state[number] == "busy":
                continue
            if number == str(local) and host not in {"0100007F", "00000000", "0" * 32}:
                continue
            if pid and not owners and (sys.platform == "win32" or os.geteuid() != 0):
                state[number] = "verify"
            else:
                state[number] = "caddy" if f"socket:[{cols[9]}]" in owners else "busy"
    return state


def inspect(plan: dict[str, Any]) -> dict[str, Any]:
    domain, local = plan["domain"], plan["port"]
    if (
        not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{0,62}", domain)
        or type(local) is not int
        or not 1024 <= local <= 65535
    ):
        raise Refused("请使用专用域名和有效的本机端口")
    records, matched = addresses(domain, plan["peer"])
    own = service(UNIT.name, "ActiveState")
    existing = service(SHARED, "ActiveState")
    shared = existing == "active"
    unit = SHARED if shared else UNIT.name
    pid = service(unit, "MainPID") if "active" in (own, existing) else ""
    mode = "shared" if shared else "dedicated"
    binary = next(
        (
            str(p)
            for p in (BINARY, Path("/usr/bin/caddy"), Path("/usr/local/bin/caddy"))
            if p.is_file()
        ),
        "",
    )
    if shared:
        binary = "/usr/bin/caddy"
    listeners = ports(local, pid)
    problems = []
    if not matched:
        problems.append("域名没有解析到这台服务器，请检查 A 和 AAAA 记录，关闭 CDN 代理")
    if not Path("/run/systemd/system").is_dir():
        problems.append("需要正在运行的 systemd")
    elif not shared:
        # 独立服务通过 LoadCredential 把站点文件交给动态用户。
        version = run("systemctl", "--version", optional=True).split()
        if len(version) < 2 or not version[1].isdigit() or int(version[1]) < 247:
            problems.append("独立 Caddy 服务需要 systemd 247 或更新版本")
    if own == existing == "active" or any(
        a not in {"active", "inactive", "failed"} for a in (own, existing)
    ):
        problems.append("Caddy 服务状态不明确，请先检查服务器")
    if shared and (
        service(SHARED, "User") != "caddy" or str(MAIN) not in service(SHARED, "ExecStart")
    ):
        problems.append("现有 Caddy 使用自定义配置，请改用手动部署")
    if not shared and not binary and platform.machine() not in ARCHIVES:
        problems.append("没有适合该处理器的 Caddy 安装包")
    for port, use in listeners.items():
        if port == str(local):
            if not plan["live"] and use != "free":
                problems.append(f"手机入口端口 {port} 被占用")
            if plan["live"] and use == "free":
                problems.append("手机入口没有在指定端口运行")
        elif use == "busy":
            problems.append(f"{port} 端口被其他服务占用")
    return {
        "records": records,
        "matched": matched,
        "ports": listeners,
        "mode": mode,
        "installed": bool(binary),
        "binary": binary,
        "problems": problems,
    }


def download() -> bytes:
    arch, checksum = ARCHIVES[platform.machine()]
    url = (
        f"https://github.com/caddyserver/caddy/releases/download/v{VERSION}/"
        f"caddy_{VERSION}_linux_{arch}.tar.gz"
    )
    try:
        with urllib.request.urlopen(url, timeout=35) as response:
            data = response.read(LIMIT + 1)
        if len(data) > LIMIT or hashlib.sha256(data).hexdigest() != checksum:
            raise Refused("Caddy 安装包校验失败，未安装")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            member = archive.getmember("caddy")
            stream = archive.extractfile(member)
            if member.isfile() and stream and 0 < member.size <= 4 * LIMIT:
                return stream.read()
    except (OSError, KeyError, tarfile.TarError, ValueError):
        pass
    raise Refused("无法下载并核对 Caddy 官方安装包，请检查服务器到 GitHub 的连接")


def unit_file(binary: str) -> bytes:
    return f"""{MARK}
[Unit]
Description=RUC-Score HTTPS
After=network-online.target
Wants=network-online.target

[Service]
DynamicUser=yes
StateDirectory=ruc-score-caddy
StateDirectoryMode=0700
Environment=XDG_DATA_HOME=/var/lib/ruc-score-caddy
Environment=XDG_CONFIG_HOME=/var/lib/ruc-score-caddy
LoadCredential=site:{SITE}
ExecStart={binary} run --adapter caddyfile --config ${{CREDENTIALS_DIRECTORY}}/site
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
Restart=on-failure
RestartSec=5s

[Install]
WantedBy=multi-user.target
""".encode()


@dataclass
class Snapshot:
    content: bytes
    mode: int
    group: int

    @classmethod
    def read(cls, path: Path) -> Snapshot | None:
        if path.is_symlink():
            raise Refused("目标配置是符号链接，请改用手动部署")
        if not path.exists():
            return None
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid or st.st_mode & 0o022 or st.st_nlink != 1:
            raise Refused("配置文件所有者或权限不安全，未覆盖")
        return cls(path.read_bytes(), stat.S_IMODE(st.st_mode), st.st_gid)

    def write(self, path: Path) -> None:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            name = Path(temp.name)
            try:
                temp.write(self.content)
                temp.flush()
                os.fsync(temp.fileno())
                if sys.platform != "win32":
                    os.chown(name, 0, self.group)
                name.chmod(self.mode)
                name.replace(path)
            finally:
                name.unlink(missing_ok=True)


def safe_directory(path: Path) -> None:
    for parent in (path, *path.parents):
        st = parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode & 0o022:
            raise Refused("配置目录的所有者或权限不安全，请改用手动部署")


def caddy_group() -> int:
    if sys.platform != "win32":
        return pwd.getpwnam("caddy").pw_gid
    raise Refused("需要 Linux")


def require_managed(snapshot: Snapshot | None) -> None:
    if snapshot and not snapshot.content.startswith((MARK + "\n").encode()):
        raise Refused("同名文件不属于 RUC-Score，未覆盖")


def notify(text: str) -> None:
    print(STATUS + text, flush=True)


def approval() -> bool:
    print(VERIFY, flush=True)
    ready, _, _ = select.select([sys.stdin], [], [], 150)
    return bool(ready) and sys.stdin.readline().strip() == "commit"


class Changes:
    """每次只修改固定的站点和服务文件。回滚时不覆盖其他人刚改过的内容。"""

    def __init__(self, shared: bool) -> None:
        self.saved: dict[Path, tuple[Snapshot | None, Snapshot]] = {}
        self.shared = shared
        self.created = False
        self.reloaded = False
        self.activated = False
        self.enabled = False
        self.running = service(UNIT.name, "ActiveState") == "active"

    def put(self, path: Path, before: Snapshot | None, after: Snapshot) -> None:
        if before == after:
            return
        if Snapshot.read(path) != before:
            raise Refused("部署期间配置已被修改，已停止")
        after.write(path)
        self.saved[path] = (before, after)

    def restore(self) -> None:
        incomplete = False

        def recover(*args: str) -> None:
            nonlocal incomplete
            try:
                run("systemctl", *args)
            except Refused:
                incomplete = True

        if not self.shared:
            if self.activated and not self.running:
                recover("stop", UNIT.name)
            if self.enabled:
                recover("disable", UNIT.name)
        for path, (old, new) in reversed(self.saved.items()):
            if Snapshot.read(path) != new:
                raise Refused("配置已由其他人修改")
            if old:
                old.write(path)
            else:
                path.unlink()
        if self.created:
            BASE.rmdir()
        if self.shared and self.reloaded:
            recover("reload", SHARED)
        if not self.shared:
            if UNIT in self.saved:
                recover("daemon-reload")
            if self.activated and self.running:
                recover("restart", UNIT.name)
        if incomplete:
            raise Refused("服务状态未完全恢复")

    def install(self, plan: dict[str, Any], report: dict[str, Any]) -> None:
        binary = report["binary"]
        safe_directory(BASE.parent)
        if not BASE.exists():
            BASE.mkdir(mode=0o755)
            self.created = True
        safe_directory(BASE)
        previous = Snapshot.read(SITE)
        require_managed(previous)
        if previous and not previous.content.startswith(f"{MARK}\n# {plan['domain']}\n".encode()):
            raise Refused("已有另一个域名的手机站点，请先手动核对")
        if binary:
            exe = Path(binary)
            safe_directory(exe.parent)
            info = exe.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise Refused("Caddy 程序权限不安全，请检查安装")
        else:
            notify("正在下载并校验 Caddy")
            safe_directory(BINARY.parent)
            self.put(BINARY, None, Snapshot(download(), 0o755, 0))
            binary = str(BINARY)
        if not run(binary, "version").startswith("v2."):
            raise Refused("需要 Caddy 2，请先核对版本")
        notify("正在校验站点配置")
        header = f"{MARK}\n# {plan['domain']}\n"
        snippet = plan["config"]
        if self.shared:
            safe_directory(MAIN.parent)
            before = Snapshot.read(MAIN)
            if not before:
                raise Refused("未找到现有 Caddyfile")
            if UNIT.exists():
                raise Refused("检测到原有的独立手机服务，请先核对")
            if IMPORT.encode() not in before.content.splitlines():
                if (
                    str(SITE).encode() in before.content
                    or plan["domain"].encode() in before.content
                ):
                    raise Refused("已有同名站点或自定义导入，请先核对 Caddyfile")
                updated = before.content + b"\n" + IMPORT.encode() + b"\n"
                self.put(MAIN, before, Snapshot(updated, before.mode, before.group))
            elif not previous:
                raise Refused("已有同名导入，缺少原手机配置")
            group = caddy_group()
            self.put(SITE, previous, Snapshot((header + snippet).encode(), 0o640, group))
            run(
                "runuser",
                "-u",
                "caddy",
                "--",
                binary,
                "validate",
                "--adapter",
                "caddyfile",
                "--config",
                str(MAIN),
            )
            notify("正在重载 Caddy，保留原有站点")
            self.reloaded = True
            run("systemctl", "reload", SHARED)
        else:
            safe_directory(UNIT.parent)
            unit = Snapshot.read(UNIT)
            require_managed(unit)
            if not unit and (self.running or service(UNIT.name, "FragmentPath")):
                raise Refused("已有同名服务，请先检查")
            if MAIN.exists() and IMPORT.encode() in MAIN.read_bytes():
                raise Refused("已有 Caddy 站点导入，请先启动原服务")
            config = header + "{\n    admin off\n    persist_config off\n}\n" + snippet
            self.put(SITE, previous, Snapshot(config.encode(), 0o600, 0))
            run(binary, "validate", "--adapter", "caddyfile", "--config", str(SITE))
            self.put(UNIT, unit, Snapshot(unit_file(binary), 0o644, 0))
            notify("正在启动独立的 Caddy 服务")
            run("systemctl", "daemon-reload")
            if service(UNIT.name, "UnitFileState") != "enabled":
                self.enabled = True
                run("systemctl", "enable", UNIT.name)
            self.activated = True
            run("systemctl", "restart" if self.running else "start", UNIT.name)


def apply(plan: dict[str, Any]) -> dict[str, Any]:
    report = inspect(plan)
    if report["problems"]:
        raise Refused("；".join(report["problems"]))
    if plan["mode"] != report["mode"]:
        raise Refused("服务器上的 Caddy 状态已改变，请重新检测")
    changes = Changes(report["mode"] == "shared")
    try:
        changes.install(plan, report)
        notify("正在等待证书签发并验证手机入口")
        if not approval():
            raise Refused("未通过 HTTPS 和配对验证")
    except BaseException as error:
        reason = str(error) if isinstance(error, Refused) else "部署中断"
        try:
            changes.restore()
        except Exception:
            return {"error": reason + "，回滚未完成，请检查站点文件和服务状态", "rollback": False}
        return {"error": reason + "，已回滚本次更改", "rollback": True}
    return {"ok": True}


def main() -> None:
    os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
    os.umask(0o022)
    try:
        plan = json.loads(sys.stdin.readline())
        if not plan.get("config"):
            result = inspect(plan)
        elif sys.platform == "win32":
            raise Refused("只支持 Linux 服务器")
        else:
            if os.geteuid() != 0:
                raise Refused("部署需要管理员权限")
            signal.signal(signal.SIGHUP, signal.SIG_IGN)
            with Path("/run/ruc-score-caddy.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Refused("另一台电脑正在配置 HTTPS，请稍后再试") from None
                result = apply(plan)
    except Refused as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "无法检查 Linux 网络和服务状态，请核对系统工具及权限"}
    print(RESULT + json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
