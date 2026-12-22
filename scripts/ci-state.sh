#!/usr/bin/env bash
# 在单独的分支上存取加密的状态文件，供 .github/workflows/check.yml 使用。
#
# 每次都推送一个没有父提交的新提交，所以这个分支永远只有最新一份，不会留下历史。
set -euo pipefail

branch=ruc-score-state
file=state.enc
home=${RUC_SCORE_HOME:?需要设置 RUC_SCORE_HOME}

pull() {
  mkdir -p "$home"
  # 退出码 2 表示分支不存在；其他错误（比如网络不通）要报出来，
  # 否则会被当成第一次运行，把已有的状态覆盖掉。
  local status=0
  git ls-remote --exit-code origin "refs/heads/$branch" >/dev/null || status=$?
  if [ "$status" -eq 2 ]; then
    echo "还没有保存过状态"
    return
  elif [ "$status" -ne 0 ]; then
    echo "::error::取不到保存的状态，本次跳过" >&2
    return 1
  fi
  git fetch --quiet --depth=1 origin "refs/heads/$branch"
  git show "FETCH_HEAD:$file" >"$home/$file.tmp"
  mv "$home/$file.tmp" "$home/$file"
  echo "已取回上次的状态"
}

push() {
  if [ ! -f "$home/$file" ]; then
    echo "没有需要保存的状态"
    return
  fi
  local blob tree commit
  blob=$(git hash-object -w --no-filters "$home/$file")
  tree=$(printf '100644 blob %s\t%s\n' "$blob" "$file" | git mktree)
  commit=$(git -c user.name=ruc-score -c user.email=ruc-score@users.noreply.github.com \
    commit-tree "$tree" -m "加密的查分状态")
  git push --quiet --force origin "$commit:refs/heads/$branch"
  echo "状态已保存"
}

case "${1:-}" in
  pull | push) "$1" ;;
  *)
    echo "用法：$0 pull|push" >&2
    exit 2
    ;;
esac
