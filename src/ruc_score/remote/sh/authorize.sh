# 以要登录的那个用户的身份运行：让这台电脑的钥匙可以登录
set -eu
umask 077
# 管理员换成这个用户来运行时，HOME 可能还是管理员的
HOME=$(getent passwd "$(id -u)" | cut -d : -f 6)
cd "$HOME"
mkdir -p .ssh .local/share/ruc-score
keys=.ssh/authorized_keys
touch "$keys"
# 原来的最后一行可能没有换行，直接接在后面会把两把钥匙都弄坏
[ -z "$(tail -c 1 "$keys")" ] || echo >>"$keys"
printf 'restrict %s\n' "$1" >>"$keys" # 只能运行命令，不能转发端口之类的
if command -v restorecon >/dev/null; then restorecon -R .ssh; fi

# 退出登录以后也接着运行。专用的用户已经由管理员设好了
lingering() { [ "$(loginctl show-user "$(id -un)" --property=Linger 2>/dev/null)" = Linger=yes ]; }
if ! lingering; then
  loginctl enable-linger >&2 && lingering || exit 9
  : >.local/share/ruc-score/linger # 是我们打开的，删除程序时要关掉
fi
