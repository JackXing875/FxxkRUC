# 参与开发

## 准备环境

需要 Python 3.10 以上。

```
git clone https://github.com/JackXing875/FxxkRUC.git
cd FxxkRUC
python -m venv .venv
```

激活虚拟环境（Windows 用 `.venv\Scripts\activate`，其他系统用 `source .venv/bin/activate`），然后：

```
python -m pip install --upgrade pip
pip install --editable . --group dev
```

要改桌面版的话，在 Windows 上把上面最后一行换成 `pip install --editable ".[desktop]" --group dev`。

开发时不需要学校的账号：

- `ruc-score web --demo` 用虚构的数据打开面板，`ruc-score app --demo` 打开桌面版。
- 测试访问的是 [tests/fake_ruc.py](tests/fake_ruc.py)，一个假的学校服务器，登录、查询和选课的行为照着真的写。

## 提交之前

```
pytest -n auto
ruff check .
ruff format .
mypy
```

修改课表或手机总览时，用 Node.js 22.7 及以上版本运行 `node --test tests/agenda.test.mjs`。测试只用内置模块和虚构数据。

改了行为就加上测试，改了用法就同步修改文档。[tests/test_docs.py](tests/test_docs.py) 会检查文档里的命令、链接和配置样例还对不对得上。

改了 `src/ruc_score/remote/` 里的安装、搬家和更新，还要在真的 Linux 服务器上走一遍，用法写在 [tests/test_server_live.py](tests/test_server_live.py) 开头。没有服务器也没关系，推送以后 CI 会跑。

## 代码在哪里

| 位置 | 内容 |
| --- | --- |
| `src/ruc_score/client/` | 登录、查询、选课和校园网流量，和学校的网站打交道只在这里 |
| `src/ruc_score/models.py`、`grading.py` | 把学校返回的数据整理成课程、学期；绩点换算 |
| `src/ruc_score/diff.py` | 比较两次成绩，得出变动 |
| `src/ruc_score/monitor.py` | 什么时候查、失败了怎么办、登录过期怎么恢复 |
| `src/ruc_score/picker.py`、`picks.py` | 自动选课：什么时候看名额、什么情况下提交；想选的班的清单 |
| `src/ruc_score/client/timetable.py`、`schedule.py` | 解析本人课表、节次、校历和学期，保存加密缓存 |
| `src/ruc_score/homework.py`、`reminder.py` | 作业清单和按渠道发送的截止提醒 |
| `src/ruc_score/client/campus.py`、`client/srun.py` | 核对本机校园网状态、准备认证参数和读取流量 |
| `src/ruc_score/campus_auth.py`、`traffic.py` | 本机凭据、自动重连、失败退避和流量提醒 |
| `src/ruc_score/notify/`、`messages.py` | 通知渠道；通知的内容 |
| `src/ruc_score/storage.py` | 加密的文件 |
| `src/ruc_score/web/` | 面板。`static/` 里的文件由浏览器直接加载，没有构建步骤 |
| `src/ruc_score/remote/` | 放到服务器上：连接、安装、搬数据，以及在服务器上运行的那一头。各个文件做什么，写在 `__init__.py` 里 |
| `src/ruc_score/desktop/` | 桌面版的窗口、任务栏图标和自动更新。窗口里显示的就是面板，所以界面只写一份 |
| `packaging/` | 把桌面版打包成 Windows 安装程序 |

## 常见的改动

**加一个通知渠道**：在 `notify/push.py` 里写一个 `Channel` 的子类，声明它需要哪些选项，再加进 `notify/__init__.py` 的列表。设置页面和配置检查会自动支持。最后在 [config.example.toml](config.example.toml) 里补一段样例。

**学校的网站又改版了**：先运行 `ruc-score doctor`，看是哪一项失败。接口地址变了，程序会自己去学校的接口表里找；登录页或返回的数据变了，就对照 [docs/api.md](docs/api.md) 修改 `client/`，并同步修改 `tests/fake_ruc.py`。

**支持 macOS**：开机自启（`autostart.py`）和桌面通知（`notify/desktop.py`）已经写了 macOS 的做法，但没有在真的 Mac 上试过。先在 [ci.yml](.github/workflows/ci.yml) 的测试矩阵里加回 `macos-latest`，再在 Mac 上照着 README 走一遍。桌面版的界面只写了 Windows 的（`desktop/winforms.py`），Mac 上要另写一个同样用法的 `Ui`。

**换图标**：图标是 [packaging/icons.py](packaging/icons.py) 画的。改完运行它（需要 Pillow），网页、程序、托盘和安装界面用的图会一起更新。

## 打包桌面版

推送之后，GitHub Actions 会打包一份，在那次运行的页面最下面可以下载。要在自己的电脑上打包，需要 Windows、Python 3.13 和 [Inno Setup](https://jrsoftware.org/isdl.php) 6.7 以上，最好用一个新的虚拟环境：

```
pip install --no-deps --require-hashes -r packaging/requirements.txt
python packaging/build.py
python packaging/smoke.py
```

`build.py` 生成 `dist/RUC-Score-Setup.exe`，`smoke.py` 把安装、升级、在程序里更新和卸载走一遍，电脑上已经装了 RUC-Score 时不运行。改了 `pyproject.toml` 里的依赖，要重新锁定打包用的版本，命令写在 [packaging/requirements.in](packaging/requirements.in) 里；然后运行 `python packaging/server_lock.py`，服务器上装的也会换成同样的版本。

## 几条原则

- **不绕过验证码**。登录这一步必须由本人完成。
- **只选本人加进清单的班，从不退课**。拿不准的时候（时间冲突、学校有提示、看不懂返回的数据）不提交，说清楚原因，由本人决定。
- **密码只在本人勾选之后才保存**。只放在加密的状态文件里，不进日志、不随会话导出、不经面板的接口返回，也不在本人不知情时用它提交登录。
- **日志和报错里不能出现成绩、学号、token 和通知渠道的密钥**。公开仓库的 Actions 日志谁都能看。
- **同一时刻只在一个地方运行**。学校只让一个账号在一处登录，两边一起选课还会选重。不能确定服务器上的停了，电脑上就不开始。
- **不给学校的服务器添麻烦**。不要缩短查分和看名额的最小间隔，出错时要拉长间隔。
- **测试和截图里的数据必须是虚构的**。课表用 `tests/fake_ruc.py` 提供的接口，提醒用 `tests/conftest.py` 里的时钟和收件箱。网页演示可以直接打开 `#/timetable`，切换周次、添加作业、修改和勾选完成。

## 发布新版本

以下由维护者操作。第一次发布之前，先在仓库的 Settings 里打开 Private vulnerability reporting，[SECURITY.md](SECURITY.md) 里说的上报入口才会出现。

1. 修改 `src/ruc_score/__init__.py` 里的版本号，在 [CHANGELOG.md](CHANGELOG.md) 里写好这一版的内容。
2. 推送同名的标签，例如 `v2.1.1`。[release.yml](.github/workflows/release.yml) 会打包桌面版和 Python 包，发布到 GitHub Releases。README 里的下载链接总是指向最新的一版，不用改。

发布以后，装过的桌面版一天之内都会看到「更新」。它们靠的是 Release 里的 `RUC-Score-Setup.exe` 和 `RUC-Score-Setup.exe.sha256`，这两个文件不能少，也不能改名字。

想同时发布到 PyPI，先做一次设置：在 PyPI 上把这个仓库添加为 Trusted Publisher（工作流填 `release.yml`，环境填 `pypi`），再在仓库的 Settings → Secrets and variables → Actions → Variables 里添加 `PUBLISH_TO_PYPI`，值为 `true`。
