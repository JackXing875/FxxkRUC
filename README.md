<h1 align="center">
  <img src="src/ruc_score/web/static/icon.svg" width="72" alt=""><br>
  RUC-Score
</h1>

<p align="center">
  人大期末成绩监控：出分后自动通知你，还能看绩点和排名。选课时替你盯着名额，空出来就选上。
</p>

<p align="center">
  <a href="https://github.com/JackXing875/FxxkRUC/releases/latest/download/RUC-Score-Setup.exe"><b>下载 Windows 版</b></a>
  &nbsp;|&nbsp;
  <a href="#用-python-安装">用 Python 安装</a>
  &nbsp;|&nbsp;
  <a href="CHANGELOG.md">更新日志</a>
</p>

<p align="center">
  <a href="https://github.com/JackXing875/FxxkRUC/actions/workflows/ci.yml"><img src="https://github.com/JackXing875/FxxkRUC/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776ab" alt="Python 3.10+">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/JackXing875/FxxkRUC" alt="MIT 许可证"></a>
</p>

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/window-dark.png">
    <img src="docs/images/window-light.png" alt="Windows 上的窗口：最上面写着「出分了，还差三门」，下面是新出的史料研读 89 分，右边是总绩点和排名，再往下是这学期其他的课">
  </picture>
</p>

2026 年暑假，学校把微人大换成了数智人大，旧版脚本因此失效。从 2.0 开始，针对新系统重写。

## 功能

- **桌面版**：Windows 上双击安装就能用。关掉窗口也在后台查分，出分时在屏幕右下角弹出通知。不想装的话，也可以只用浏览器打开。
- **出分通知**：有新成绩、成绩被更正或撤回时通知你，并附上总绩点和专业排名的变化。可以发到邮箱、微信、钉钉、飞书、手机推送等 [11 种渠道](#通知渠道)。
- **登录**：用微信扫码，或者点开链接确认。也可以用密码，勾上「记住密码」以后只填验证码，一次管 7 天，快到期时会提醒你续期。登录过期了会把新的登录链接发给你，在微信里点开确认就能继续。
- **成绩面板**：新出的成绩放在最前面，还能看总绩点、排名、绩点走势和等级分布。成绩单可以搜索、按类别筛选、导出 CSV。手机和深色模式都能用。
- **自动选课**：把想选的班加进清单，程序盯着名额，一空出来就替你选上，再通知你。用之前先看[说明](#自动选课)。
- **全天运行**：不想一直开着电脑的话，填上自己服务器的地址和密码，就能把查分和选课放到上面，电脑关着也照常运行。[怎么放](docs/server.md)
- **绩点模拟**：给没出分的课选上预期等级，看总绩点会变成多少；或者定个目标，算出之后的课平均要拿多少。
- **数据留在你手里**：成绩和登录信息加密保存在你自己的电脑或者服务器上。程序只和学校以及你设置的通知渠道通信，点「检查更新」时才会连一下 GitHub。

<p align="center">
  <img src="docs/images/mail.png" height="400" alt="邮件通知：两门课的成绩，总绩点和专业排名的变化">
  <img src="docs/images/phone.png" height="400" alt="在手机上打开的面板">
</p>

<p align="center">
  <img src="docs/images/charts.png" alt="总览页下面的两张图：每学期的绩点和累计绩点，以及 A、A-、B+、B 各有几门">
</p>

<p align="center">
  <img src="docs/images/simulator.png" alt="绩点模拟：给三门还没出分的课选上预期等级，右边显示预计总绩点 3.768，还能算出要达到 3.8 平均得拿多少">
</p>

## 安装

### Windows

1. 下载 [RUC-Score-Setup.exe](https://github.com/JackXing875/FxxkRUC/releases/latest/download/RUC-Score-Setup.exe)，双击安装。不需要管理员权限，也不用先装 Python。
2. 打开以后点「登录」，用微信扫码确认。

安装程序没有买代码签名证书，所以下载和安装时可能会被拦一下：Edge 提示「通常不会下载」时，点「…」再选「保留」；出现「Windows 已保护你的电脑」时，点「更多信息」，再点「仍要运行」。不放心的话，可以[核对它的来源](SECURITY.md#安装程序)。

登录之后每 10 分钟查一次成绩，出分时弹出通知。想发到微信、邮箱或者手机上，到「设置」里添加[通知渠道](#通知渠道)，点「发送测试」，收到了再点「保存」。

关掉窗口后，它还在后台查分。图标在任务栏右边，可能收在「^」里：点一下打开窗口；点右键可以立即检查、在浏览器中打开，或者退出。

适用于 64 位的 Windows 11 和 Windows 10（1809 或更新）。

### 用 Python 安装

这样装的没有窗口，用浏览器打开，功能是一样的，另外还能用[命令行](#命令行)。Windows 和 Linux 都可以，还没有正式支持 macOS。

需要 [Python](https://www.python.org/downloads/) 3.10 或更高版本。在 Windows 上安装时，记得勾选「Add python.exe to PATH」。

```
pip install https://github.com/JackXing875/FxxkRUC/archive/HEAD.zip
```

想先看看长什么样，可以打开演示。数据是虚构的，不需要登录：

```
ruc-score web --demo
```

正式使用：

```
ruc-score web
```

浏览器会自动打开面板。登录和设置通知的方法和上面一样，只是要自己添加至少一个通知渠道。

这个命令运行期间，每 10 分钟查一次成绩，关掉网页也没关系。想让它一直在后台运行，并且开机后自动启动：

```
ruc-score autostart
```

不想用了就运行 `ruc-score autostart --off`。

### 电脑不能一直开着

睡眠和关机时不会查分，唤醒后会马上补查一次。不想一直开着电脑的话，还有几种办法：

- [放到自己的服务器上](docs/server.md#从面板上放过去)：在「设置」里填上服务器的地址和密码，剩下的由程序来做。查分和自动选课都全天运行，成绩、设置和清单还是在这台电脑上看、在这台电脑上改，随时可以搬回来。
- [用 Docker，或者自己在服务器上安装](docs/server.md#docker)：适合 NAS，查分和自动选课也都能用。
- [用 GitHub Actions 定时运行](docs/github-actions.md)：免费，不需要服务器，但只能查分，而且可能几个小时才查一次。

## 通知渠道

推荐 PushPlus 或 Server 酱：消息直接发到微信，登录过期时点开里面的链接就能恢复。它们的注册要求和免费额度以各自官网为准。

| 渠道 | 需要准备 |
| --- | --- |
| PushPlus、Server 酱 | 微信扫码注册后得到的 token |
| 邮件 | 邮箱的授权码（QQ 邮箱、163 等） |
| 企业微信机器人、钉钉机器人、飞书机器人 | 群机器人的 Webhook 地址 |
| Bark（iOS） | App 首页显示的推送地址 |
| Telegram | 机器人的 token 和自己的 chat_id |
| ntfy | 一个别人猜不到的主题名 |
| 桌面通知 | 不用准备，在运行程序的电脑上弹出 |
| 自定义 Webhook | 一个能接收 JSON 的地址 |

都可以在面板的「设置」里添加，想手写配置文件就参考 [config.example.toml](config.example.toml)。如果某个渠道没发出去，下次检查时会补发，面板上也会写明原因。

通知会经过第三方服务器，不想让分数出现在上面，可以改成只写课程名，或者只提示有更新。

## 自动选课

在面板上打开「选课」，点「找课」，选好轮次和类别，把想选的班加进清单。之后每 30 秒看一次名额，空出来就立刻提交，选上了会通知你。清单里可以放好几个班，排在前面的先选，也可以设成选上几门就停。

<p align="center">
  <img src="docs/images/picks.png" alt="选课页面：清单里有三个班，一个已经选上，两个还在等名额，写着上课时间、地点和已选人数">
</p>

用之前要知道：

- **只适用于先到先得的阶段。** 要先报志愿的阶段，结束后由学校统一筛选，早报晚报都一样，请到官网上报。
- **只选课，从不退课。** 时间冲突的、同一门课已经选了别的班的，有名额时只提醒你，等你自己到官网退掉。学校有特别提示的课，加进清单时会先问你。
- **只支持常规选课。** 重修、补修，还有理论课要和实验课一起选的，请到官网上选。
- **电脑和 RUC-Score 都要开着。** 有了空名额，学校不会通知你，只能由程序不停地去看。夜里 23 点到早上 7 点不放名额，这段时间可以关机。不想开着电脑，就[放到服务器上](docs/server.md)。
- **笔记本请插着电源。** 这样等名额的时候不会自动睡眠，但合上盖子多半还是会睡。想合上，先打开控制面板的「电源选项 → 选择关闭笔记本计算机盖的功能」，把「接通电源」改成「不采取任何操作」。
- **别同时用官网。** 两边登录会互相挤掉。要用官网就先点「暂停」，用完再点「开始」。

选上以后，请到官网核对一次，以那里显示的为准。

## 命令行

用 Python 安装的才有这些命令。

| 命令 | 作用 |
| --- | --- |
| `ruc-score web` | 打开面板，并持续监控 |
| `ruc-score autostart` | 在后台运行，开机后自动启动 |
| `ruc-score login` | 在终端里扫码登录，`--password` 改用密码 |
| `ruc-score logout` | 退出登录，并删除保存的密码 |
| `ruc-score check` | 立刻查一次 |
| `ruc-score watch` | 只监控，不开面板 |
| `ruc-score show` | 在终端里显示成绩单 |
| `ruc-score export 成绩单.csv` | 导出成绩单，也可以是 .json |
| `ruc-score status` | 看登录和监控的状态 |
| `ruc-score test-notify` | 给所有渠道发一条测试通知 |
| `ruc-score doctor` | 逐项检查网络、学校接口、登录和配置 |

## 常见问题

**为什么不像旧版那样自动识别验证码？**
验证码是学校用来确认「操作的是本人」的，自动识别等于绕过这道检查，反复尝试还可能让账号被锁。所以验证码由你来填，其余的程序替你做：记住密码、自动续期、到期前提醒。

**多久要重新登录一次？**
程序开着的时候会自动续期，能续多久由学校决定。电脑睡眠或关机久了，登录会断，再开机时：

- 用密码登录的，7 天之内会自动恢复，这是学校登录页「7 天内自动登录」给的期限。到期前一天会提醒你，在面板上点「续期」，填一次验证码，又是 7 天。电脑一直开着、用不到自动恢复的话，就不提醒。
- 微信登录没有这个选项，能不能恢复由学校决定。

真的过期了也会通知你，面板上会写明这次维持了多久。

**记住密码安全吗？**
默认不保存。勾选之后，密码和成绩一样加密存在运行程序的电脑上，不会发给别人，也不会随登录状态导出到云端。但解密的密钥就在同一个文件夹里，能登录这台电脑的人可以解开，所以公用的电脑不要勾。退出登录时会一起删掉，也可以在面板的「设置」里单独删除。

**会不会把我在浏览器里的登录挤下线？**
如果教务系统提示账号正在别处登录，程序会暂停半小时，让你先用。正在等选课名额的话，只让 5 分钟；想多用一会儿官网，就在「选课」页面点「暂停」。

**会给学校的服务器添麻烦吗？**
默认 10 分钟查一次成绩，最快只能设成 3 分钟，每次只有几个请求。选课时默认 30 秒看一次名额，最快 15 秒，一类课只要一个请求；夜里学校不放名额，改成 10 分钟一次。学校的网站出故障，或者嫌太频繁时，会自动拉长间隔。

**有的课没有显示成绩？**
没有完成评教的课，教务系统会隐藏成绩。遇到这种情况，面板和通知都会提醒你。

**桌面版没有打开窗口，而是打开了浏览器？**
窗口用的是 Windows 自带的 WebView2，这台电脑上没有。用浏览器一样能用；想要窗口的话，到[微软的网站](https://developer.microsoft.com/microsoft-edge/webview2/consumer/)装上 WebView2，再重新打开 RUC-Score。

**提示被「智能应用控制」阻止，没有「仍要运行」？**
Windows 11 的这项设置不让没有签名的程序运行，也不能单独放行某一个。请改用 [Python 安装](#用-python-安装)。

**原来用 Python 装的，想换成桌面版？**
直接安装就行，登录、成绩和设置都接着用，原来在后台运行的那个会自动退出。没问题的话，运行 `pip uninstall ruc-score` 把旧的删掉。

**提示找不到 pip 或 ruc-score 命令？**
分别换成 `python -m pip` 和 `python -m ruc_score`，例如 `python -m ruc_score web`。

**怎么更新？**
在「设置」最下面点「检查更新」。成绩和设置都会保留。

- 桌面版：下载新的安装程序，直接安装。
- 用 Python 安装的：先运行 `pip uninstall ruc-score`，再运行一遍安装命令。如果开启了后台运行，再运行一次 `ruc-score autostart`，换成新版。

从面板上放到服务器上的，会跟着电脑上的一起更新。

**怎么彻底删除？**
放在服务器上的，先在「设置」里搬回这台电脑，那边的就删掉了。然后：

- 桌面版：在 Windows 的「设置 → 应用」里卸载，它会问要不要把成绩和设置一起删掉。
- 用 Python 安装的：依次运行 `ruc-score autostart --off` 和 `pip uninstall ruc-score`，再删掉用户目录下的 `.ruc-score` 文件夹。

**查不了成绩怎么办？**
在「设置」最下面点「诊断」，或者运行 `ruc-score doctor`，它会指出是网络、登录还是学校的接口出了问题。解决不了就[提交 issue](https://github.com/JackXing875/FxxkRUC/issues/new/choose)。

## 隐私

所有数据都在用户目录下的 `.ruc-score` 文件夹里：

| 文件 | 内容 |
| --- | --- |
| `state.enc` | 成绩和登录状态，已加密。勾选过「记住密码」的话，密码也在里面 |
| `picks.enc` | 选课清单，已加密 |
| `key` | 解密用的密钥 |
| `config.toml` | 设置。通知渠道的密钥是明文，不要发给别人 |
| `server.json` | 放到服务器上之后才有：服务器的地址，和登录它的钥匙。钥匙已加密 |
| `webview`、`desktop.json` | 桌面版窗口的缓存，和窗口上次的位置 |

放到服务器上之后，登录就只在服务器上，这里留一份成绩、清单和设置。

密钥和数据放在一起，所以加密防的是误传和误同步，防不住能登录你这台电脑的人。面板默认只能从本机打开。更多细节和报告漏洞的方式见 [SECURITY.md](SECURITY.md)。

## 参与开发

欢迎提 issue 和 PR，先看 [CONTRIBUTING.md](CONTRIBUTING.md)。教务系统和统一身份认证的接口整理在 [docs/api.md](docs/api.md)。

## 声明

这是学生自制的非官方工具，与中国人民大学没有关系，只能用你自己的账号查成绩、选课。成绩和选课结果以教务系统显示的为准，用它选课的后果由你自己承担。

最早的版本参考了 [ruc-spider](https://github.com/Meteors27/ruc-spider)，在此致谢。

代码以 [MIT 许可证](LICENSE) 发布。面板用的 [Poppins](https://github.com/itfoundry/Poppins) 字体遵循 [SIL 开源字体许可证](src/ruc_score/web/static/fonts/OFL.txt)。安装程序里还带有 Python、WebView2 SDK 等组件，许可证在安装文件夹的 `LICENSES.txt` 里。
