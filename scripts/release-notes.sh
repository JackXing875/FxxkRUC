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
echo "$notes"
