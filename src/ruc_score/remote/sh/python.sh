# 下载一份单独的 Python。不用系统自带的：可能太旧，可能缺东西，系统升级时还会变
set -eu
umask 077
name=$1 sum=$2
shift 2
mkdir -p "$HOME/.local/share/ruc-score"
cd "$HOME/.local/share/ruc-score"
[ ! -x "$name/bin/python3" ] || exit 0

fetch() {
  if command -v curl >/dev/null; then
    curl --fail --silent --show-error --location --connect-timeout 10 \
      --speed-limit 20000 --speed-time 20 --output "$2" "$1"
  elif command -v wget >/dev/null; then
    wget --no-verbose --timeout=20 --tries=1 --output-document="$2" "$1"
  else
    python3 -c 'import sys, urllib.request as r; r.urlretrieve(*sys.argv[1:])' "$1" "$2"
  fi
}

for address in "$@"; do
  echo "正在下载 Python"
  if fetch "$address" "$name.part" && echo "$sum  $name.part" | sha256sum -c - >/dev/null; then
    echo "正在解压 Python"
    rm -rf unpacked
    mkdir unpacked
    tar -xzf "$name.part" -C unpacked
    mv unpacked/python "$name"
    rm -rf unpacked "$name.part"
    exit 0
  fi
done
rm -f "$name.part"
echo "没能下载 Python，这台服务器可能上不了外网" >&2
exit 1
