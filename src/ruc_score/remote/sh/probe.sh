# 看看这台服务器是什么样的，什么也不改。每行一项：名字=内容
build=$1
export LC_ALL=C
item() { printf '%s=%s\n' "$1" "$2"; }

item system "$(uname -s)"
item machine "$(uname -m)"
item name "$(. /etc/os-release 2>/dev/null; printf %s "${PRETTY_NAME:-}")"
item uid "$(id -u)"
item glibc "$(getconf GNU_LIBC_VERSION 2>/dev/null | cut -d ' ' -f 2)"
if [ -d /run/systemd/system ]; then
  item systemd "$(systemctl --version | sed -n '1s/^systemd \([0-9]*\).*/\1/p')"
fi
item space "$(df -Pk "$HOME" | awk 'NR == 2 { print int($4 / 1024) }')"
item ready "$(ls "$HOME/.local/share/ruc-score/$build/ready" 2>/dev/null)" # 装过了就不用再占地方
# 专用的用户肯定没有管理员权限，去试的话，服务器的日志里会记一条警告
[ "$(id -un)" = ruc-score ] || item sudo "$(sudo -n true 2>/dev/null && echo yes)"
# 本人以前自己装的，和我们要装的会互相挤掉登录。我们装的，从启动的命令上认得出来
item existing "$(grep -L /.local/share/ruc-score/current/ "$HOME/.config/systemd/user/ruc-score.service" 2>/dev/null)"
for tool in curl wget python3 tar gzip sha256sum loginctl; do
  item "$tool" "$(command -v "$tool")"
done
