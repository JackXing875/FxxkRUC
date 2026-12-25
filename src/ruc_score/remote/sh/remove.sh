# 停下来，把装的东西都删掉。装到一半的也能删，重复运行也没有关系。
# 别的电脑搬来的不能动，只收回这台电脑的钥匙；别的电脑也在用的，本人说了才删
set -eu
export LC_ALL=C # 公钥的注释不一定是 UTF-8，不这样的话 grep 会漏掉那几行
move=$1 key=$2 who=$(printf %s "$3" | tr / _) everyone=$4
HOME=$(getent passwd "$(id -u)" | cut -d : -f 6)
cd "$HOME"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
base=.local/share/ruc-score
unit=.config/systemd/user/ruc-score.service
keys=.ssh/authorized_keys

# 去掉符合的几把钥匙。先写好完整的一份再换上去，硬盘满了也不会把别人的弄丢
forget_keys() {
  [ -e "$keys" ] || return 0
  file=$(readlink -f "$keys")
  new=$(mktemp "$file.XXXXXX")
  code=0
  grep -a -v "$@" "$file" >"$new" || code=$? # -a：里面有空字节也当文字看，不然会全丢掉
  if [ "$code" -gt 1 ]; then # 1 是一行也没有剩，也算成功
    rm -f "$new"
    exit 1
  fi
  chmod --reference="$file" "$new"
  mv -f "$new" "$file"
}

there=$(cat "$base/data/move-id" 2>/dev/null || true)
taken=$(cat "$base/data/taken-by" 2>/dev/null | tr / _ || true)
if [ -n "$there" ] && [ "$there" != "$move" ]; then
  forget_keys -F -e "$key"
  [ -n "$taken" ] || echo another
  exit 0
fi
# 每台连着的电脑，隔一阵就会在这里留下记号
others=$(find "$base/data/computers" -type f ! -name "$who" -mtime -7 2>/dev/null || true)
if [ -n "$others" ] && [ "$taken" != "$who" ]; then
  rm -f "$base/data/computers/$who" # 那台电脑哪天也不用了，就不用再等这台
  if [ -n "$taken" ]; then          # 已经被那台电脑停掉、搬走了，剩下的归它删
    forget_keys -F -e "$key"
    exit 0
  elif [ -z "$everyone" ]; then # 还在运行。钥匙先留着，本人可能还要停掉它
    echo shared
    exit 0
  fi
fi

if [ -e "$unit" ]; then
  systemctl --user disable --now ruc-score.service >&2
  if systemctl --user is-active --quiet ruc-score.service; then
    echo "没能停下来" >&2
    exit 1
  fi
  rm -f "$unit"
  systemctl --user daemon-reload >&2 || true
fi
# 不登录也运行的那个设置，是我们打开的就关掉。专用的用户没有别的用处
if [ -e "$base/linger" ] || [ "$(id -un)" = ruc-score ]; then
  timeout 5 loginctl disable-linger >&2 || true # 管权限的服务坏了的话，会等很久
fi
# 装到一半不装了的话，那边可能还没有停下来。一边装一边删，会剩下半份
if [ -e "$base/installing" ] && command -v flock >/dev/null; then
  flock -w 40 "$base/installing" true || {
    echo "安装还没有停下来" >&2
    exit 1
  }
fi
rm -rf "$base/data/computers" "$base" # 先删记号：要是断在中间，下次不会以为还有别的电脑连着
# 最后才删钥匙：前面要是断了，下次还能进来接着删
forget_keys -e "^restrict .* RUC-Score-[0-9]*\$"
