# 手机远程访问

手机使用同一份成绩、课表、作业和选课清单。手机口令与教务系统、校园网和原电脑面板的口令相互独立。**只在一台机器上运行 RUC-Score**，无需为手机再启动一套监控。

## 开始之前

1. 运行面板的那台机器需要包含此功能的版本。开发期间请使用 `mobile-pwa` 分支，在终端运行 `python -m ruc_score mobile --help` 可以确认。旧版的安装程序没有这条命令。
2. 准备自己管理的服务器和专用域名。把下文的 `score.example.com` 换成实际域名，让 DNS 指向这台服务器。已有网站时请使用单独的子域名，面板需要整个站点根路径。
3. 对外只开放 Caddy 需要的 TCP 80 和 443，保留原来的 SSH 管理通道。**不要转发或公开 8765 和 18765**，不要把原面板改成公网监听。只在本人控制的主机上使用，同一台机器上的管理员有能力访问数据和代理配置。
4. 选择下面与你现有安装方式匹配的一种。Caddy 为公网域名申请和续订证书，HTTP 请求会转到 HTTPS。域名和端口要求见 [Caddy 自动 HTTPS 说明](https://caddyserver.com/docs/automatic-https)。

## 通过 SSH 一键部署

已经使用「在哪里运行 → 放到服务器上」的桌面用户可以直接走这条流程。电脑和托管端都需要当前版本。请先完成上面的域名解析和云防火墙设置。

1. 打开电脑「设置 → 手机访问 → 配置手机访问」。填写专用域名，通常保留本机端口 `18765`。点击「检测并部署 HTTPS」。已有手机入口的用户可直接点「部署 HTTPS」，原口令和设备会话保持不变。
2. 程序先通过原 SSH 通道读取域名解析、TCP 80 / 443、UDP 443、本机端口和 Caddy 状态。这一步不需要管理员密码。域名的所有 A 和 AAAA 记录都应指向服务器网卡或实际 SSH 连接的公网地址。检查未通过时请先修正解析或端口占用。使用 CDN、跳板机或非标准 HTTPS 端口时可以改用下方手动流程。
3. 核对目标服务器和执行方式。使用 `root` 或允许免密 `sudo` 的管理员账号，填写一次 SSH 密码或选择私钥，点「确认并一键部署」。账号只在此次部署中使用。无需给日常运行的 `ruc-score` 用户新增管理员权限。
4. 等待证书签发，保持电脑联网。电脑先验证 HTTPS 证书、代理目标与匿名访问拦截。服务器上的手机入口还会独立核对。成功后页面直接显示两分钟有效的二维码，用手机扫码并点「配对此设备」。
5. 「手机访问」显示上次核验的证书签发者、到期日和剩余天数。点击「检查连接」更新结果。服务重启后请重新检查。再用手机蜂窝网络确认实际可达性。

### 部署会修改哪些内容

- 需要 Linux、系统 Python 3.10 或更新版本、systemd。独立服务使用 [systemd 的 LoadCredential](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#LoadCredential=)，需要 systemd 247 或更新版本。推荐 Ubuntu 22.04 及以上或 Debian 12 及以上。
- **没有运行中的 Caddy** 时，使用现有 Caddy 2 程序。找不到时从 [Caddy 官方发布页](https://github.com/caddyserver/caddy/releases/tag/v2.11.9)下载固定版本的 Linux amd64 或 arm64 包，核对 SHA-256 后安装到 `/usr/local/bin/ruc-score-caddy`。独立服务 `ruc-score-caddy.service` 以动态用户运行，站点文件在 `/etc/ruc-score-caddy/Caddyfile`，证书数据在 `/var/lib/ruc-score-caddy`。已有其他服务占用端口时不会强行停止它们。
- **已有标准 Caddy 服务** 时，支持 `caddy.service`、用户 `caddy`、`/usr/bin/caddy` 和 `/etc/caddy/Caddyfile`。添加一行 `import /etc/ruc-score-caddy/Caddyfile`，单独保存受限权限的手机站点。先运行 [Caddy 配置检查](https://caddyserver.com/docs/command-line#caddy-validate)，通过后[重载现有服务](https://caddyserver.com/docs/running)。请先确认其他站点的变更已写入原 Caddyfile 并生效，使用 API 动态管理、多实例或自定义 unit 时请手动部署。
- 两种方式都不会更改 DNS、云安全组、防火墙或原来的 SSH 配置。端口检测查看主机上的监听情况，无法直接检查云安全组。证书签发和续订由 Caddy 负责。独立安装的 Caddy 程序版本需要管理员维护。

### 失败与恢复

部署期间会保留原配置和服务状态。校验、启动或 HTTPS 核验失败，以及等待确认时 SSH 中断或超时，都会尝试恢复。电脑对 HTTPS 的等待约为 90 秒，服务器最多等待 150 秒接收确认。新启用的手机入口也会尝试关闭。遇到「回滚未完成」或未收到部署结果时，请核对服务、站点文件和桌面显示的入口状态，避免重复申请证书。

- 运行 `sudo systemctl status ruc-score-caddy.service` 检查独立服务。使用已有服务时检查 `caddy.service`。不要把站点文件、二维码、密钥或未脱敏日志发给别人。
- 回滚时如果检测到有其他人改过文件，会停止覆盖并提示手动核对。机器突然断电、管理员强制终止部署进程时，内存中的备份可能丢失。不会删除证书存储或撤销已经签发的证书。
- 要完全停用，请先点「关闭手机访问」。独立部署再执行 `sudo systemctl disable --now ruc-score-caddy.service`。共用原服务时，只移除上面添加的 import 行，校验并重载原服务。确认不再使用后，由管理员清理对应的手机站点配置。切勿停掉共用服务或删除其他站点。

## 从桌面设置开启

适用于桌面版、只监听本机的网页面板，以及已经使用「搬到服务器」的桌面版。电脑和托管服务器都要更新到本分支的版本。演示面板、手机入口和对局域网开放的面板不能管理设备。Docker Compose 使用下方命令行步骤。

如果要手动管理 Caddy，可以按以下步骤只开启手机入口。

1. 在电脑打开「设置 → 手机访问 → 配置手机访问」。确认界面显示的运行位置。搬到服务器后，电脑通过原来的 SSH 通道配置服务器，不需要再安装一份程序。
2. 填写专用域名，例如 `score.example.com`。本机端口默认 `18765`，只给同机的 Caddy 使用。点「开启入口」，已托管时点「仅开启入口」。如果端口已被占用，换一个未使用的端口即可。看到「端口已就绪」说明程序已在本机启动，无需重启查分服务。
3. 点「查看 Caddy 配置」，将完整内容通过安全通道保存为运行面板那台机器上的 `Caddyfile.mobile`，限制文件读取权限。按下方[配置主机上的 Caddy](#配置主机上的-caddy)安装、校验和重载。桌面版不会修改 DNS、防火墙或系统服务。
4. 回到同一设置页点「检查连接」。面板会从运行服务的机器访问配置的网址，检查证书、代理目标和未登录拦截。检查成功后[扫码配对](#在手机上使用)。另外用手机蜂窝网络试一次，验证外部网络也能访问。

已经用命令行配置过的站点会自动显示在这里。看到「未启动」时，排除端口冲突后点「启动入口」。如果已部署好 HTTPS，可直接点「生成配对码」，每次生成前都会再次检查连接。

## 从命令行开启

已经从桌面设置开启的用户无需重复执行下面的开启命令。命令行开启时会显示一次独立的手机口令，适合不使用桌面面板的用户。

### Docker Compose

在 [Docker 部署](server.md#docker)的项目目录中执行。已经有面板时，沿用原来的目录和数据卷。这里假设本机没有别的服务占用 80 和 443。

```sh
docker compose up -d --build
docker compose exec ruc-score ruc-score mobile enable https://score.example.com
```

**立即把终端显示的手机口令保存到密码管理器。** 原文只显示这一次。接着生成配置并启用 [HTTPS 部署文件](../docker-compose.mobile.yml)。

```sh
umask 077
docker compose exec -T ruc-score ruc-score mobile caddyfile > Caddyfile.mobile
docker compose -f docker-compose.yml -f docker-compose.mobile.yml up -d
docker compose -f docker-compose.yml -f docker-compose.mobile.yml exec ruc-score ruc-score mobile check
```

Caddy 和面板共用网络，Caddy 通过容器里的 `127.0.0.1:18765` 连接，原管理面板只映射到宿主机回环地址。以后更新时也带上两个 `-f` 参数，再加 `--build`。请保持证书卷和数据卷，切勿用 `down --volumes` 升级。参见 [Compose 网络设置](https://docs.docker.com/reference/compose-file/services/#network_mode)。

### 桌面版已经搬到服务器

先让包含本功能的桌面版连上服务器，等服务器端同步更新。通过 SSH 登录服务器。下面假设安装时创建了专用用户 `ruc-score`。如果安装在已有用户的主目录里，就将第一行换成实际的服务用户名。以下命令在同一个终端中执行。

```sh
service_user=ruc-score
service_home=$(getent passwd "$service_user" | cut -d: -f6)
runtime=/run/user/$(id -u "$service_user")
score_mobile() {
    sudo -H -u "$service_user" "$service_home/.local/share/ruc-score/current/bin/python" -I -m ruc_score mobile --managed "$@"
}
score_mobile enable https://score.example.com
```

保存手机口令。等本轮查分和选课结束后重启原服务，生成代理配置。

```sh
sudo -H -u "$service_user" env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" systemctl --user restart ruc-score.service
umask 077
score_mobile caddyfile > Caddyfile.mobile
```

接下来按[配置主机上的 Caddy](#配置主机上的-caddy)操作。托管服务保留原来的 SSH 通道。不要在同一台服务器上另外执行 `ruc-score web` 或安装第二份面板。

### 自行安装的 Linux 面板

在运行面板的用户下操作。若设置过 `RUC_SCORE_HOME`，请使用同一个数据目录。

```sh
score_mobile() { ruc-score mobile "$@"; }
score_mobile enable https://score.example.com
```

保存手机口令。使用 `ruc-score autostart` 的用户执行下面的重启命令。如果是手动运行面板，结束原进程后按原方式重新启动即可。

```sh
systemctl --user restart ruc-score.service
umask 077
score_mobile caddyfile > Caddyfile.mobile
```

### 配置主机上的 Caddy

Docker Compose 用户直接跳到下一节。使用 Linux 主机时，先按[官方安装说明](https://caddyserver.com/docs/install)在同一台主机安装 Caddy 2。以下以服务用户组为 `caddy`、配置目录为 `/etc/caddy` 的 Linux 安装为例。

1. 确认 `Caddyfile.mobile` 已成功生成且非空。文件里有代理专用密钥，不要提交、截图或贴到日志中。将它单独安装到 Caddy 的配置目录。

   ```sh
   test -s Caddyfile.mobile && sudo install -o root -g caddy -m 0640 Caddyfile.mobile /etc/caddy/Caddyfile.mobile
   ```

2. 在 `/etc/caddy/Caddyfile` 的站点块之外加入下面一行。保留其他站点，同一个域名只配一次。参见 [Caddy import](https://caddyserver.com/docs/caddyfile/directives/import)。

   ```caddyfile
   import /etc/caddy/Caddyfile.mobile
   ```

3. 校验配置，通过后再重新加载。等证书签发完成后，在桌面点「检查连接」，命令行用户运行 `score_mobile check`。

   ```sh
   sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && sudo systemctl reload caddy
   ```

## 在手机上使用

1. 在电脑「设置 → 手机访问」点「生成配对码」。用自己的手机相机扫码，核对域名，在打开的页面点「配对此设备」。**二维码有效期两分钟，只能用一次。** 点「取消配对」或「换一张」可以让原码失效。不要转发二维码或把图片上传给扫码网站。
2. 电脑会显示新设备。用手机查看课表或记录一项作业，确认两端同步。手机具有查看及导出成绩、管理作业、操作选课、按原流程登录教务系统的权限。手机可以管理本设备的系统通知。其他通知渠道、换账号、校园网凭据和服务器管理留在电脑端。
3. iPhone 可以在 Safari 中点「共享 → 添加到主屏幕」。如果主屏幕窗口单独要求登录，可以使用手机访问口令。手机浏览器和主屏幕窗口可能各占一条设备记录。
4. 只有手机口令时，直接打开 HTTPS 网址，看到「访问我的面板」后输入口令。不要填写教务系统密码。如果出现证书警告、未登录就能看到数据，或提示读取电脑端 `web-token`，请先停用入口并核对代理配置。

### 已登录设备

在电脑「设置 → 手机访问」可以看登录方式、登录时间、最近使用时间和预计退出时间。每个浏览器会话单独显示，设备名称是根据浏览器提供的信息推测的，可点「改名」帮助区分。设备名只用于辨认，不能证明设备身份。

| 需要做什么 | 操作 |
| --- | --- |
| 只退出当前手机 | 手机「设置 → 退出此设备」。 |
| 移除某次登录 | 电脑找到对应设备，点「退出」。该会话下一次请求会被拒绝，其他设备不受影响。 |
| 清理所有登录 | 点「全部退出」，同时取消待用二维码。已有手机口令仍能再次登录。 |
| 需要手动登录，或怀疑口令泄露 | 电脑点「重置手机口令」。新口令仅显示一次，请存入密码管理器。旧口令、所有设备登录和待用二维码失效，无需更改 Caddy。 |
| 关闭入口或更换域名 | 点「关闭手机访问」，移除原 Caddy 站点并重载。如需重新开启，请按新配置更新 Caddy，旧代理密钥无法复用。 |

### 重启后保持登录

**同一台电脑或服务器重启面板后，手机会保留登录和通知订阅。** 不用再次扫码或打开页面。设备名称、两端通知选择、上次推送状态和限流时间也会恢复。未使用的配对二维码随重启作废。

- 从旧版首次升级时，旧设备记录只在原进程里，无法带到新版本。升级后请重新登录一次，需要推送的设备再点一次「开启手机通知」。以后升级请保留原数据目录和密钥，Docker 部署请保留数据卷。
- 设备会话最多 16 条。连续 7 天没有访问或登录满 30 天时，需要重新配对或输入口令。停机时间也计算在内，收到推送不会延长登录。手机设置里可查看本次登录的最晚到期时间。
- 登录、订阅和权限变更立即保存。为减少磁盘写入，最近使用时间合并保存，正常关停时再保存一次。突然断电最多可能少记录约一分钟的活动。
- 清除浏览器数据、更换浏览器或重新安装主屏幕应用可能使原登录和订阅失效。可在电脑上退出原设备后重新配对。搬迁时原机器会退出已登录的手机，设备记录不会跟随成绩迁移。
- 手机登录与教务系统登录各自独立。退出手机不会退出教务系统，也不会停止后台查分和提醒。

## 手机系统通知

使用 Web Push 后，关闭手机页面也能接收提醒。请让运行面板的电脑或服务器保持在线。桌面和托管端需要更新到同一版本，已有 HTTPS 站点无需重新部署 Caddy。

1. 按上面的步骤登录手机入口。iPhone 和 iPad 需要系统 16.4 或更新版本，先通过 Safari 添加到主屏幕，再从图标打开。安卓设备请使用支持推送的浏览器。[WebKit 的主屏幕推送说明](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/)
2. 手机打开「设置 → 手机系统通知」，点「开启手机通知」，同意系统授权。初次订阅默认选择全部五类。取消不想收到的提醒，点「保存提醒选择」。
3. 电脑打开「设置 → 手机访问 → 已登录设备」，在对应设备旁点「通知权限」。选择允许的类型并保存。**只有两端都选中的类型才会发送**。电脑无法代替手机同意系统授权，也不会读取手机的系统设置。
4. 在手机上点「发送测试通知」，或在电脑的「通知权限」中给选定的设备发送测试通知。每台设备每 30 秒可测试一次。看到提交成功后，请再检查手机通知中心。推送服务接受请求不代表手机已经显示，可能受系统设置、专注模式和网络影响。

| 提醒 | 什么时候发 |
| --- | --- |
| 新成绩及成绩变动 | 首次检查记录基准，之后有出分、更正或撤回时提醒。 |
| 作业截止前 1 天 | 截止前 24 小时。登记时已经错过该时间的作业跳过本次提醒。 |
| 作业截止前 1 小时 | 截止前 60 分钟。完成、删除或已过期的作业不再发送。两次都错过时，恢复运行后只补最近一次尚未截止的提醒。 |
| 校园网低流量 | 在电脑上设置大于 0 的提醒阈值。校内电脑需要运行 RUC-Score 并能查询流量。托管时电脑通过原有 SSH 连接向服务器发出低流量信号，连接恢复后会在下次检查时重试。 |
| 教务系统登录失效 | 后台在查分时段内发现登录失效时提醒，按登录提醒间隔控制重复发送。点通知回到设置重新登录。主动退出教务系统不会触发这条提醒。 |

### 暂停或关闭

- 只想暂停时，可在任一端取消全部勾选并保存。电脑重新允许后仍然尊重手机原来的选择。
- 手机「关闭手机通知」会停止面板投递，并请求浏览器取消订阅。电脑「移除订阅」只删除面板一侧的订阅。两种操作都保留设备登录。已提交的消息可能仍会到达。
- 订阅跟随此次手机登录。退出、撤销设备、重置口令、停用入口或会话到期后，原订阅不再接收新消息。重新登录后，请在手机上再次点「开启手机通知」。如果手机丢失，请退出该设备并重置口令。

### 没收到通知时

- 重启后先看电脑「已登录设备」是否仍有这台手机。在通知权限里发送测试通知，手机无需重新打开面板。电脑或服务器关机期间无法产生新推送。
- 设备记录保存在入口机器的 `mobile-devices.enc`。如果提示无法验证，先检查数据目录和加密密钥。确认无法恢复时，在电脑上重置手机口令，再点「启动入口」，重新配对。重置会清除所有设备授权。
- 如果只有推送签名密钥 `webpush.enc` 缺失或更换，手机登录保留，原订阅停止使用。请检查签名密钥，再按手机页面提示清除旧订阅并重新开启。
- 系统权限关闭时，先到手机的系统通知设置或浏览器的网站设置中允许通知，再回到面板点「重新检查」。iPhone 请确认当前是主屏幕窗口，电脑上的设备记录与这个窗口对应。
- 证书必须受浏览器信任。反向代理要允许浏览器从同一站点根路径读取 `/push-worker.js`。这个脚本只展示通知和打开本站页面，不缓存成绩或接管网页请求。
- 出站网络需要能通过 HTTPS 访问当前浏览器的推送服务。支持 Apple、Google、Mozilla 和 Microsoft 的常用推送地址。Apple 设备的网络要求见 [Apple Web Push 文档](https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers)。
- 返回 404 或 410 时，面板自动移除失效订阅。按页面提示清除旧订阅并重新开启。遇到 429 时，该设备暂停发送 5 分钟。
- Web Push 只发送加密的提醒类型，锁屏上不含分数、课程名、作业内容、具体截止时间或登录链接。要收详细内容或保留备用渠道，可以另行配置[其他通知渠道](../README.md#通知渠道)。

## 管理和排错

以下命令沿用安装时的 `score_mobile` 函数。Docker 用户将 `score_mobile` 换成 `docker compose -f docker-compose.yml -f docker-compose.mobile.yml exec ruc-score ruc-score mobile`。

| 操作 | 命令和效果 |
| --- | --- |
| 看地址 | `score_mobile status` 查看配置，不显示口令。电脑面板「设置」也会显示已启动的入口地址。 |
| 检查 | `score_mobile check` 验证证书并确认匿名访问被拒绝。还要从手机试一次，确认公网 DNS 和防火墙正常。 |
| 忘记口令或设备丢失 | `score_mobile rotate` 生成新口令，旧口令和所有手机会话立即失效。无需重启或改 Caddy。 |
| 关闭 | `score_mobile disable` 立即拒绝访问。主机安装移除上面的 import、校验并重载 Caddy，重启面板释放端口。Docker 用户执行 `docker compose -f docker-compose.yml -f docker-compose.mobile.yml down`，再执行 `docker compose up -d`，保留原数据卷。 |
| 更换域名或端口 | 先停用原入口，再按新地址重新开启、重启和生成代理配置。本机端口被占用时可在 enable 后加 `--port 18766`。 |

- 电脑检查失败时，确认运行面板的机器也能解析和访问该 HTTPS 域名。自签名证书、跳转到其他站点、代理指向另一套面板都会阻止生成配对码。
- 看到 502 时检查面板是否已启动、端口是否被占用。403 通常表示站点、HTTPS 或代理密钥不匹配。请使用原命令生成完整站点，不要只复制 `reverse_proxy` 一行。
- 同一来源 5 分钟内输错 5 次会暂时限制登录。已登录设备仍可使用。
- 搬回电脑、重装或者换服务器前，先关闭原手机入口并移除对应的 Caddy 站点。入口配置不会随成绩和作业搬迁。
