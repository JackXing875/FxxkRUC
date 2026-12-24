# 由管理员运行：准备一个专用的用户。它没有管理员权限，也没有密码，只能用钥匙登录
set -eu
user=$1

if ! id "$user" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/sh --comment RUC-Score "$user"
elif [ "$(getent passwd "$user" | cut -d : -f 5)" != RUC-Score ]; then
  echo "已经有一个叫 $user 的用户，它不是这个程序建的，请先给它改名" >&2
  exit 1
fi
# 「*」是没有密码；默认的「!」是锁定，有的服务器不让锁定的用户登录
usermod --password '*' "$user"
# 有的系统规定密码几十天就过期，那样到时候它就登录不了、也启动不了了
chage --mindays 0 --maxdays -1 --inactive -1 --expiredate -1 "$user"
# 没有人登录的时候，它的程序也能运行；开机后自动启动
loginctl enable-linger "$user"
