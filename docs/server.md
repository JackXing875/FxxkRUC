# 放在服务器、NAS 或 Docker 里

适合有一台机器一直开着的情况。

## Docker

```
git clone https://github.com/JackXing875/FxxkRUC.git
cd FxxkRUC
docker compose up -d --build
docker compose logs
```

日志里有面板的地址和访问口令。面板只开放给服务器自己，在你的电脑上用 SSH 转发过去：

```
ssh -L 8765:127.0.0.1:8765 用户名@服务器地址
```

保持这个窗口开着，在浏览器里打开 http://127.0.0.1:8765 ，输入访问口令，然后登录、添加通知渠道。之后就可以断开了，监控会一直在服务器上运行。

更新：

```
git pull
docker compose up -d --build
```

数据保存在名为 `data` 的卷里，更新和重启都不会丢。`docker compose down --volumes` 会把它一起删掉。

## 不用 Docker 的 Linux 服务器

Debian、Ubuntu 等系统不允许直接用 pip 装到系统里，用 [pipx](https://pipx.pypa.io/) 安装：

```
pipx install https://github.com/JackXing875/FxxkRUC/archive/HEAD.zip
ruc-score login
ruc-score autostart
sudo loginctl enable-linger $USER
```

`ruc-score login` 会在终端里显示二维码，用微信扫就行。最后一行让程序在你退出 SSH 之后继续运行。

打开面板的方法和上面一样，用 SSH 转发。访问口令在 `~/.ruc-score/web-token` 里。看运行日志：

```
journalctl --user -u ruc-score -f
```

不需要面板的话，可以用 `ruc-score watch` 代替，它只查分，不开网页，也不能选课。通知渠道写在 `~/.ruc-score/config.toml` 里，格式见 [config.example.toml](../config.example.toml)，写好后用 `ruc-score test-notify` 测试。

## 自动选课

和在自己的电脑上一样：打开面板，在「选课」页面把想选的班加进清单，然后断开就行。用之前先看 [README 里的说明](../README.md#自动选课)，另外还要注意：

- 登录以后，先在「设置」最下面点「诊断」，看看服务器连不连得上学校，「选课」那一行有没有报错。
- 服务器上弹不出桌面通知，要在「设置」里加一个手机能收到的渠道。
- 同一个账号不要在服务器和自己的电脑上同时运行，两边的登录会互相挤掉。

## 让手机也能打开面板

在同一个 Wi-Fi 里使用：把下面几行写进 `~/.ruc-score/config.toml`，重新启动面板。

```toml
[web]
host = "0.0.0.0"
```

启动时会显示访问口令，它也保存在 `~/.ruc-score/web-token` 里。在手机上打开 `http://电脑的局域网地址:8765`，输入口令即可。

用 Docker 的不用写这个文件：把 `docker-compose.yml` 里的 `127.0.0.1:8765:8765` 改成 `8765:8765`，再运行 `docker compose up -d`，访问口令在 `docker compose logs` 里。

> [!WARNING]
> 这样传输的内容没有加密，同一个网络里的人有可能看到。只在自己家里这样用，不要在校园网或公共 Wi-Fi 里用。

在外网使用，一定要套上 HTTPS。服务器在中国大陆的话，域名要先备案，不然打不开。以 [Caddy](https://caddyserver.com/) 为例，它会自动申请证书：

```
score.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

再给面板设一个自己的访问口令。设了口令，它就不会在端口被占用时自动换成别的：

```toml
[web]
token = "一个足够长的口令"
```
