# 停下来，把装的东西都删掉。装到一半的也能删，重复运行也没有关系。
# 别的电脑搬来的，或者别的电脑也在用的，就不能动，只收回这台电脑的钥匙
set -eu
move=$1 key=$2 who=$(printf %s "$3" | tr / _)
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
  grep -v "$@" "$file" >"$new" || code=$?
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
  exit 0
fi
# 每台连着的电脑，隔一阵就会在这里留下记号
others=$(find "$base/data/computers" -type f ! -name "$who" -mtime -7 2>/dev/null || true)
if [ -n "$others" ] && [ "$taken" != "$who" ]; then
  forget_keys -F -e "$key"
  rm -f "$base/data/computers/$who"
  echo shared
  exit 0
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
rm -rf "$base"
# 最后才删钥匙：前面要是断了，下次还能进来接着删
forget_keys -e "^restrict .* RUC-Score-[0-9]*\$"
