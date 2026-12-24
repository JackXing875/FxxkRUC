# 安全

## 报告漏洞

请不要公开提 issue。打开仓库的 Security 页面，点「Report a vulnerability」私下告诉维护者。

## 数据怎么保存

| 数据 | 位置 | 保护 |
| --- | --- | --- |
| 成绩、登录状态 | `state.enc` | 用 scrypt 从密钥派生，再用 Fernet（AES-128-CBC 加 HMAC-SHA256）加密 |
| 选课清单 | `picks.enc` | 同上 |
| 密钥 | 本机是 `key` 文件，云端是 Secret `RUC_SCORE_KEY` | 文件只有当前用户能读（Windows 上由用户目录的权限保护） |
| 通知渠道的密钥 | `config.toml` 或 Secrets | 明文，同上 |
| 学校的密码 | 默认不保存，只在提交登录的那一刻经过内存。勾选「记住密码」后存进 `state.enc` | 和成绩一样加密。退出登录、换账号时删除 |

在本机，密钥和数据放在一起，所以能登录你这台电脑的人可以看到成绩，也可以解开保存的密码。这个密码通常也是学校其他系统的密码，公用的电脑上不要保存。

保存的密码只会提交给 `cas.ruc.edu.cn`。面板的接口不会返回它，日志里没有它，`ruc-score export-session` 导出的内容里也没有它。

## 安装程序

`RUC-Score-Setup.exe` 由 GitHub Actions 直接从这个仓库的代码打包，[过程](.github/workflows/windows.yml)公开可查，用到的组件都锁定了版本和哈希值。它没有代码签名证书，Windows 认不出是谁发布的，所以会提醒。请只从这个仓库的 [Releases](https://github.com/JackXing875/FxxkRUC/releases) 下载。

想确认下载的文件没有被改过，可以算出它的 SHA-256，和发布页面上显示的对比：

```powershell
Get-FileHash RUC-Score-Setup.exe
```

装了 [GitHub CLI](https://cli.github.com/) 2.49 或更新的版本，还能核对它确实是这个仓库的 Actions 构建的：

```
gh attestation verify RUC-Score-Setup.exe --repo JackXing875/FxxkRUC
```

它只装在当前用户的目录里，不需要管理员权限，也不安装驱动和系统服务。

## 面板

- 默认只监听 `127.0.0.1`，并检查请求的 Host，防止恶意网页通过 DNS 重绑定来访问。
- 所有修改操作都要求带自定义请求头，别的网站发不出这样的请求。
- 在 Linux 上（服务器常常多人共用），或者允许其他设备访问时，必须输入访问口令。面板本身是 HTTP，暴露到外网时一定要套上 HTTPS，见 [docs/server.md](docs/server.md)。
- 桌面版的窗口里显示的就是这个面板，由 Windows 自带的 WebView2 打开。窗口只能打开面板自己的页面，别的链接都交给默认浏览器。WebView2 本身的更新由微软负责。
- 点「检查更新」时会访问一次 `github.com`，看最新的版本号是多少。程序不会自己去查，也不会自动下载和安装。

## 自动选课

- 只提交你亲手加进清单的班。时间冲突，或者学校有你没同意过的提示时，不提交，只提醒你。
- 从不退课，也不改动已经选好的课。
- 清单只属于加进它的那个学号，换账号登录后会清空。

## 登录链接

登录过期时，通知里会有一个登录链接。谁点开并确认，登录的就是谁的账号，所以链接泄露不会让别人看到你的成绩。程序绑定了第一次登录的学号，别人的账号会被拒绝。

反过来，不要确认来历不明的登录链接：确认之后，发链接的人就登录了你的账号。只确认你自己的 RUC-Score 发来的。

## GitHub Actions

- 运行日志里没有成绩、学号和登录信息。
- 状态保存在 `ruc-score-state` 分支，内容是加密的。如果仓库是公开的，任何人都能下载这份密文，所以请使用 `ruc-score keygen` 生成的密钥，不要自己编一个短的。
