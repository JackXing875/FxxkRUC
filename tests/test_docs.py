"""文档要和程序对得上：命令、链接、配置样例、Secrets。"""

from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

import click
import pytest
import tomlkit

from ruc_score import __version__
from ruc_score.cli import cli
from ruc_score.client.jw import PATHS
from ruc_score.config import _ENV_CHANNELS, Config, build_config
from ruc_score.notify import CHANNELS, create_channel

ROOT = Path(__file__).parents[1]
PAGES = [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md")]
SOURCES = [*ROOT.glob("src/**/*.py"), *ROOT.glob("src/**/*.js"), *ROOT.glob(".github/**/*.yml")]


def read(path: str | Path) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def name(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


# ---- 配置样例 ----


def test_example_config_shows_the_defaults() -> None:
    raw = tomlkit.parse(read("config.example.toml")).unwrap()
    assert build_config(raw, ROOT) == Config(home=ROOT)
    for section in raw.values():
        assert section, "每个配置段都应当列出默认值"


def test_example_config_covers_every_channel_and_option() -> None:
    samples = read("config.example.toml").partition("# ---- 通知渠道 ----")[2]
    enabled = re.sub(r"^# (?=\[\[notify\]\]|\w+ = )", "", samples, flags=re.M)
    channels = build_config(tomlkit.parse(enabled).unwrap(), ROOT).notify
    assert {channel["type"] for channel in channels} == set(CHANNELS)
    for values in channels:
        create_channel(values)
        assert set(values) - {"type"} == {o.name for o in CHANNELS[values["type"]].options}


# ---- 命令 ----


def mentioned_commands(text: str) -> set[str]:
    return {
        *re.findall(r"`(ruc-score [^`]+)`", text),
        *re.findall(r"^\s*(?:- )?(?:run: )?(ruc-score .+?)(?: &)?$", text, flags=re.M),
    }


@pytest.mark.parametrize("path", [*PAGES, *SOURCES], ids=name)
def test_mentioned_commands_exist(path: Path) -> None:
    for line in mentioned_commands(read(path)):
        words = [w for w in shlex.split(line)[1:] if not w.startswith(("$", "<", "{", "'"))]
        if not words or words == ["--version"] or not re.match(r"[a-z-]+$", words[0]):
            continue
        command = cli.commands.get(words[0])
        assert command, f"{line!r} 不存在"
        options = {o for p in command.params for o in (*p.opts, *p.secondary_opts)}
        flags = [w for w in words[1:] if w.startswith("-")]
        assert set(flags) <= options, f"{line!r} 里有不存在的选项"
        takes_argument = any(isinstance(p, click.Argument) for p in command.params)
        assert takes_argument or len(words) == 1 + len(flags), f"{line!r} 多了参数"


def test_readme_lists_the_channels() -> None:
    readme = read("README.md")
    assert f"{len(CHANNELS)} 种渠道" in readme
    assert [kind.label for kind in CHANNELS.values() if kind.label not in readme] == []


# ---- 链接 ----


def anchors(path: Path) -> set[str]:
    """GitHub 给标题生成的锚点。"""
    titles = re.findall(r"^#+ (.+)$", read(path), flags=re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in titles}


@pytest.mark.parametrize("path", PAGES, ids=name)
def test_relative_links_work(path: Path) -> None:
    text = read(path)
    links = re.findall(r"\]\(([^)\s]+)\)", text) + re.findall(
        r'(?:src|srcset|href)="([^"]+)"', text
    )
    for link in links:
        if re.match(r"https?:", link):
            continue
        file, _, anchor = link.partition("#")
        target = (path.parent / file).resolve() if file else path
        assert target.exists(), f"{link} 不存在"
        assert not anchor or anchor in anchors(target), f"{link} 没有这个标题"


# ---- GitHub Actions 与发布 ----


def test_workflow_passes_every_supported_secret() -> None:
    workflow = read(".github/workflows/check.yml")
    passed = dict(re.findall(r"^\s+(\w+): \$\{\{ secrets\.(\w+) \}\}$", workflow, flags=re.M))
    assert all(key == value for key, value in passed.items())
    assert set(passed) == {*_ENV_CHANNELS, "RUC_SCORE_KEY", "RUC_SCORE_SESSION", "RUC_SCORE_CONFIG"}
    guide = read("docs/github-actions.md")
    assert [secret for secret in passed if f"`{secret}`" not in guide] == []


def test_api_notes_match_the_code() -> None:
    documented = set(re.findall(r"`(/jwxtpt/[^`]+)`", read("docs/api.md")))
    assert documented <= set(PATHS.values())


def test_changelog_covers_this_version() -> None:
    assert f"\n## {__version__}\n" in read("CHANGELOG.md")


def test_only_fictional_data_is_committed() -> None:
    """截图和测试数据里不能混进真实的状态文件或密钥。"""
    done = subprocess.run(
        ["git", "ls-files", "--others", "--cached", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    private = {
        "state.enc",
        "picks.enc",
        "homework.enc",
        "timetable.enc",
        "campus.enc",
        "key",
        "config.toml",
        "web-token",
        "mobile.json",
        "mobile-devices.enc",
        "webpush.enc",
        "Caddyfile.mobile",
        "server.json",
    }
    assert [f for f in done.stdout.splitlines() if Path(f).name in private] == []
