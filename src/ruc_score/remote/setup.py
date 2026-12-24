"""在服务器上运行：把一个版本装好。

只用标准库，因为这时服务器上只有一个刚下载的 Python。这个文件的内容直接交给它运行，
程序本身从标准输入收。
"""

import os
import shutil
import subprocess
import sys
import tarfile
import venv
from pathlib import Path

if sys.platform != "win32":
    import fcntl

INDEXES = (
    "https://mirrors.aliyun.com/pypi/simple/",
    "https://mirrors.cloud.tencent.com/pypi/simple/",
    "https://pypi.tuna.tsinghua.edu.cn/simple/",
    "https://pypi.org/simple/",
)
"""挨个试两轮。每个组件的内容都要和清单里的校验值对上，所以从哪里下载都一样。"""


def main(name: str) -> None:
    os.umask(0o077)
    place = Path.home() / ".local/share/ruc-score" / name
    with place.with_name("installing").open("w") as file:
        if sys.platform != "win32":  # 断线以后又来一次的时候，上一次的可能还没有装完
            fcntl.flock(file, fcntl.LOCK_EX)
        if (place / "ready").exists():
            return
        print("正在安装组件", flush=True)
        shutil.rmtree(place, ignore_errors=True)
        venv.create(place, symlinks=True)
        packages = next(place.glob("lib/python*/site-packages"))
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|gz") as archive:
            archive.extractall(packages, filter="data")
        install(place, packages / "ruc_score/remote/requirements.txt")
        (place / "ready").touch()


def install(place: Path, wanted: Path) -> None:
    total = sum(line[0].isalpha() for line in wanted.read_text(encoding="utf-8").splitlines())
    env = {
        key: value for key, value in os.environ.items() if not key.startswith(("PIP_", "PYTHON"))
    }
    command = [
        *(sys.executable, "-I", "-m", "pip", "--python", str(place / "bin/python"), "install"),
        *("--no-deps", "--require-hashes", "--only-binary", ":all:", "--no-cache-dir"),
        *("--no-input", "--disable-pip-version-check", "--progress-bar", "off"),
        *("--timeout", "15", "--retries", "1", "--requirement", str(wanted)),
    ]
    problem = ""
    for index in INDEXES * 2:
        with subprocess.Popen(  # noqa: S603
            [*command, "--index-url", index],
            env={**env, "PIP_CONFIG_FILE": os.devnull},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        ) as pip:
            done = 0
            for line in pip.stdout or ():
                if line.startswith("Collecting "):
                    done += 1
                    print(f"正在安装组件（{done}/{total}）", flush=True)
                elif line.startswith("ERROR: "):
                    problem = line.removeprefix("ERROR: ").strip()
        if pip.returncode == 0:
            return
    sys.exit(f"组件下载不下来。服务器的网络可能不太好，过一会儿再试（{problem}）")


if __name__ == "__main__":
    main(sys.argv[1])
