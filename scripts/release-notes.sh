#!/usr/bin/env bash
# 输出某个版本的更新日志，供 .github/workflows/release.yml 使用。
# 标签、代码里的版本号和 CHANGELOG.md 对不上就失败。
set -euo pipefail

version=${1#v}
if ! grep -qxF "__version__ = \"$version\"" src/ruc_score/__init__.py; then
  echo "::error::标签 $1 与 src/ruc_score/__init__.py 里的版本号不一致" >&2
  exit 1
fi
notes=$(awk -v heading="## $version" '$0 == heading { on = 1; next } /^## / { on = 0 } on' CHANGELOG.md)
if [ -z "$notes" ]; then
  echo "::error::CHANGELOG.md 里没有 $version 的内容" >&2
  exit 1
fi
cat <<'EOF'
Windows 上请下载 **RUC-Score-Setup.exe**，双击安装。系统拦下来的话，点「更多信息」，再点「仍要运行」，原因见[安装说明](https://github.com/JackXing875/FxxkRUC#安装)。装过旧版的，在程序里点「更新」（2.4.0 起才有），或者直接安装，成绩和设置都会保留。

EOF
echo "$notes"
