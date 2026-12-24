# 用 GitHub Actions 定时查分

不需要服务器，电脑也不用开着，由 GitHub 的机器替你查分。先看看它适不适合你：

- 登录过期后，要等下一次运行才会给你发登录链接，你要在 10 分钟内点开确认。
- GitHub 的定时任务很不准，各个仓库差别也很大。2026 年 12 月在这个仓库里实测，设成白天每 20 分钟一次，实际平均 4 个多小时才运行一次，最长隔了 7 个半小时。出分以后，可能要过几个小时才收到通知。
- 只能查分，不能[自动选课](../README.md#自动选课)。选课要一直盯着名额，几个小时看一次没有用。
- [GitHub 的条款](https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features#actions)只允许用它的机器开发、测试、部署和发布仓库里的软件，违反的可能被停用 Actions，严重的会封号。2026 年 12 月这条规定又收紧过一次，也有定时提醒类的项目因此被停用过仓库。定时查分用得很少，但严格说也算不上这些用途，用不用请自己决定。不要为了多查几次，让任务在里面一直循环，或者用别的服务不停地触发它。
- GitHub 的机器在国外，学校的网站不一定一直连得上。

如果你有一台经常开着的电脑，[在本机运行](../README.md#安装)更及时，也更省心。

## 准备

先在自己的电脑上[用 Python 安装 RUC-Score](../README.md#用-python-安装)，然后用密码登录一次。密码登录可以勾选「7 天内自动登录」，比微信登录更适合放到云端：

```
ruc-score login --password
```

## 第一步：建一个私有仓库

打开[这个链接](https://github.com/new?template_owner=JackXing875&template_name=FxxkRUC&name=my-score&visibility=private)，确认模板是 `JackXing875/FxxkRUC`，可见性是 **Private**，然后创建。

也可以用公开仓库：成绩是加密保存的，运行日志里也没有成绩和学号。但加密后的文件谁都能下载，所以还是推荐私有。

## 第二步：填写 Secrets

在新仓库里打开 Settings → Secrets and variables → Actions，用「New repository secret」添加下面几项。

**`RUC_SCORE_KEY`**：加密用的密钥。在自己的电脑上生成一个，填进去，下一项还要用：

```
ruc-score keygen
```

**`RUC_SCORE_SESSION`**：你的登录状态，不含密码。运行下面的命令，按提示输入刚才的密钥，把输出的整段文字填进去：

```
ruc-score export-session
```

**通知渠道**：用哪个就填哪个，可以同时用几个。

| 渠道 | Secret |
| --- | --- |
| PushPlus | `PUSHPLUS_TOKEN` |
| Server 酱 | `SERVERCHAN_KEY` |
| 邮件 | `MAIL_USER`（邮箱）、`MAIL_PASS`（授权码），可选 `RECEIVER`（收件邮箱）、`MAIL_HOST` |
| 企业微信机器人 | `WECOM_WEBHOOK` |
| 飞书机器人 | `FEISHU_WEBHOOK`，可选 `FEISHU_SECRET` |
| 钉钉机器人 | `DINGTALK_WEBHOOK`，可选 `DINGTALK_SECRET` |
| Bark | `BARK_KEY` |
| Telegram | `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID` |
| ntfy | `NTFY_TOPIC` |
| 自定义 Webhook | `WEBHOOK_URL` |

想改其他设置，例如通知里不写分数，就再加一个 `RUC_SCORE_CONFIG`，内容写法参考 [config.example.toml](../config.example.toml)。

## 第三步：试运行

打开仓库的 Actions 页面，选左边的「查分」，点「Run workflow」。

第一次先勾选「只诊断网络、登录和配置，不查分」。日志里没有「失败」，说明 GitHub 能连上学校，登录状态也能用。然后不勾选，再运行一次，你会收到一条「成绩监控已开始运行」。

之后它会自动运行：每年 1、2、6、7、12 月，设定的是白天每 20 分钟查一次，夜里每小时维持一次登录，GitHub 实际给的次数会少很多。想马上查，就到 Actions 页面手动运行。想改时间，就编辑 [check.yml](../.github/workflows/check.yml) 里的 `cron`，注意那里写的是 UTC 时间，比北京时间晚 8 小时。

## 登录过期之后

你会收到一条「需要重新登录教务系统」，在微信里点开链接确认就行，不用动 GitHub。

没赶上的话，6 小时后会再发一次。不想等就到 Actions 页面手动运行一次，会立刻发一个新的链接，日志里也有二维码可以扫。

## 常见问题

**每个月的免费额度够用吗？**
公开仓库不限量。私有仓库每月大约有 2000 分钟，默认的频率一个月用 1700 多分钟。如果你的仓库还跑别的任务，把 `cron` 改成每 30 分钟一次。

**定时任务怎么不运行了？**
公开仓库连续 60 天没有提交，GitHub 会自动停掉定时任务。每个考试季开始前到 Actions 页面看一眼，停了就点「Enable workflow」。

**ruc-score-state 分支是什么？**
加密后的成绩和登录状态，每次运行后更新，只保留最新的一份。删掉它就会从头开始。

**换了 RUC_SCORE_KEY 之后报错？**
旧数据是用旧密钥加密的，新密钥解不开。删掉 `ruc-score-state` 分支，再用新密钥重新导出 `RUC_SCORE_SESSION`。

**我用过 1.x，旧的 Secrets 怎么办？**
`STUDENT_ID` 和 `PASSWORD` 不再需要，请删掉。`MAIL_USER`、`MAIL_PASS`、`MAIL_HOST` 和 `RECEIVER` 继续有效。
