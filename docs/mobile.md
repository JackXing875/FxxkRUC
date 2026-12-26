# 手机远程访问

手机使用同一份成绩、课表、作业和选课清单。手机口令与教务系统、校园网和原电脑面板的口令相互独立。**只在一台机器上运行 RUC-Score**，无需为手机再启动一套监控。

## 开始之前

1. 运行面板的那台机器需要包含此功能的版本。开发期间请使用 `mobile-pwa` 分支，在终端运行 `python -m ruc_score mobile --help` 可以确认。旧版的安装程序没有这条命令。
2. 准备自己管理的服务器和专用域名。把下文的 `score.example.com` 换成实际域名，让 DNS 指向这台服务器。已有网站时请使用单独的子域名，面板需要整个站点根路径。
3. 对外只开放 Caddy 需要的 TCP 80 和 443，保留原来的 SSH 管理通道。**不要转发或公开 8765 和 18765**，不要把原面板改成公网监听。只在本人控制的主机上使用，同一台机器上的管理员有能力访问数据和代理配置。
4. 选择下面与你现有安装方式匹配的一种。Caddy 为公网域名申请和续订证书，HTTP 请求会转到 HTTPS。域名和端口要求见 [Caddy 自动 HTTPS 说明](https://caddyserver.com/docs/automatic-https)。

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

Docker Compose 用户直接跳到下一节。其他两种方式先按[官方安装说明](https://caddyserver.com/docs/install)在同一台主机安装 Caddy 2。以下以服务用户组为 `caddy`、配置目录为 `/etc/caddy` 的 Linux 安装为例。

1. 确认 `Caddyfile.mobile` 已成功生成且非空。文件里有代理专用密钥，不要提交、截图或贴到日志中。将它单独安装到 Caddy 的配置目录。

   ```sh
   test -s Caddyfile.mobile && sudo install -o root -g caddy -m 0640 Caddyfile.mobile /etc/caddy/Caddyfile.mobile
   ```

2. 在 `/etc/caddy/Caddyfile` 的站点块之外加入下面一行。保留其他站点，同一个域名只配一次。参见 [Caddy import](https://caddyserver.com/docs/caddyfile/directives/import)。

   ```caddyfile
   import /etc/caddy/Caddyfile.mobile
   ```

3. 校验配置，通过后再重新加载。等证书签发完成后检查入口。

   ```sh
   sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && sudo systemctl reload caddy
   score_mobile check
   ```

## 在手机上使用

1. 用手机切到蜂窝网络，访问刚才配置的 HTTPS 网址。应看到「访问我的面板」。如果出现证书警告、直接显示数据或提示读取电脑端 `web-token`，先停止输入，检查代理是否指向生成的专用端口。
2. 输入独立手机口令，试着查看课表、记一项作业，并在电脑端确认同步。iPhone 可以在 Safari 中点「共享」→「添加到主屏幕」。主屏幕窗口如果再次要求口令，用同一手机口令即可。
3. 「设置」→「退出此设备」只结束当前浏览器会话。教务系统的登录、后台查分和作业提醒继续运行。手机能查看及导出成绩、管理作业和选课、按原流程登录教务系统。通知配置、换账号、校园网凭据和服务器管理留在电脑端。
4. 手机口令授予包括选课在内的实际操作权限，请勿分享。会话 7 天无请求、登录满 30 天，或面板重启后需重新输入。教务系统的登录有效期单独计算。

## 管理和排错

以下命令沿用安装时的 `score_mobile` 函数。Docker 用户将 `score_mobile` 换成 `docker compose -f docker-compose.yml -f docker-compose.mobile.yml exec ruc-score ruc-score mobile`。

| 操作 | 命令和效果 |
| --- | --- |
| 看地址 | `score_mobile status` 查看配置，不显示口令。电脑面板「设置」也会显示已启动的入口地址。 |
| 检查 | `score_mobile check` 验证证书并确认匿名访问被拒绝。还要从手机试一次，确认公网 DNS 和防火墙正常。 |
| 忘记口令或设备丢失 | `score_mobile rotate` 生成新口令，旧口令和所有手机会话立即失效。无需重启或改 Caddy。 |
| 关闭 | `score_mobile disable` 立即拒绝访问。主机安装移除上面的 import、校验并重载 Caddy，重启面板释放端口。Docker 用户执行 `docker compose -f docker-compose.yml -f docker-compose.mobile.yml down`，再执行 `docker compose up -d`，保留原数据卷。 |
| 更换域名或端口 | 先停用原入口，再按新地址重新开启、重启和生成代理配置。本机端口被占用时可在 enable 后加 `--port 18766`。 |

- 看到 502 时检查面板是否重启、端口是否被占用。403 通常表示站点、HTTPS 或代理密钥不匹配。请使用原命令生成完整站点，不要只复制 `reverse_proxy` 一行。
- 同一来源 5 分钟内输错 5 次会暂时限制登录。已登录设备仍可使用。
- 搬回电脑、重装或者换服务器前，先关闭原手机入口并移除对应的 Caddy 站点。入口配置不会随成绩和作业搬迁。
