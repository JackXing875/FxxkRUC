# 停下来，把装的东西都删掉。装到一半的也能删，重复运行也没有关系。
# 后来换成了别的电脑搬来的，就不能动它，只收回这台电脑的钥匙
set -eu
move=$1 key=$2
HOME=$(getent passwd "$(id -u)" | cut -d : -f 6)
cd "$HOME"
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
base=.local/share/ruc-score
unit=.config/systemd/user/ruc-score.service
keys=.ssh/authorized_keys

there=$(cat "$base/data/move-id" 2>/dev/null || true)
if [ -n "$there" ] && [ "$there" != "$move" ]; then
  grep -vF -- "$key" "$keys" >"$keys.new" || true
  cat "$keys.new" >"$keys"
  rm -f "$keys.new"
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
[ ! -e "$base/linger" ] || loginctl disable-linger >&2 || true
rm -rf "$base"
# 最后才删钥匙：前面要是断了，下次还能进来接着删
[ ! -e "$keys" ] || sed -i '/^restrict .* RUC-Score-[0-9]*$/d' "$keys"
