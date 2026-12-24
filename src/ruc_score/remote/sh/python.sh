# 下载一份单独的 Python。不用系统自带的：可能太旧，可能缺东西，系统升级时还会变
set -eu
umask 077
name=$1 sum=$2
shift 2
mkdir -p "$HOME/.local/share/ruc-score"
cd "$HOME/.local/share/ruc-score"
[ ! -x "$name/bin/python3" ] || exit 0

# 断线以后又来一次的时候，上一次的可能还在下，所以各用各的文件
part=$name.part.$$ unpacked=unpacked.$$ job=
trap 'kill $job 2>/dev/null || true; rm -rf "$part" "$unpacked"' EXIT
trap 'exit 1' HUP PIPE TERM

fetch() {
  if command -v curl >/dev/null; then
    # 断在中间就接着下，几个地方的文件是一样的
    exec curl --fail --silent --show-error --location --connect-timeout 10 \
      --speed-limit 20000 --speed-time 20 --continue-at - --output "$part" "$1"
  elif command -v wget >/dev/null; then
    exec wget --no-verbose --timeout=20 --tries=1 --output-document="$part" "$1"
  else
    exec python3 -c 'import sys, urllib.request as r; r.urlretrieve(*sys.argv[1:])' "$1" "$part"
  fi
}

for address in "$@" "$@" "$@"; do
  fetch "$address" &
  job=$!
  while kill -0 $job 2>/dev/null; do
    size=$({ wc -c <"$part"; } 2>/dev/null || echo 0)
    echo "正在下载 Python（$((size / 1000000)) / 32 MB）"
    sleep 1
  done
  if wait $job; then
    if echo "$sum  $part" | sha256sum -c - >/dev/null 2>&1; then
      echo "正在解压 Python"
      mkdir "$unpacked"
      tar -xzf "$part" -C "$unpacked"
      mv -T "$unpacked/python" "$name" || [ -x "$name/bin/python3" ]
      exit 0
    fi
    rm -f "$part" # 内容不对，从头下
  fi
done
echo "下载不下来。服务器的网络可能不太好，过一会儿再试" >&2
exit 1
