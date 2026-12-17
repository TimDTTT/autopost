#!/usr/bin/env bash
# 自动更新：GitHub 上 main 有新提交、而且测试通过，就更新代码并重启。
# 新版本起不来会自动退回旧版本，并且不再重试这个提交。
# 由 cron 每 5 分钟运行一次（安装方法见 README“自动更新”）。
set -euo pipefail
cd "$(dirname "$0")/.."

exec 9>/tmp/autopost-update.lock
flock -n 9 || exit 0                       # 上一次还没跑完

git fetch -q origin main
OLD=$(git rev-parse HEAD)
NEW=$(git rev-parse origin/main)
[ "$OLD" = "$NEW" ] && exit 0
[ "$(cat .deploy-failed 2>/dev/null)" = "$NEW" ] && exit 0   # 这个提交上次部署失败过

# 只部署 GitHub 上测试全部通过的提交（公开仓库，不需要 token）
REPO=$(git remote get-url origin | sed -E 's#^(git@github\.com:|https://github\.com/)##; s#\.git$##')
STATE=$(curl -fsS "https://api.github.com/repos/$REPO/commits/$NEW/check-runs" | python3 -c '
import json, sys
runs = json.load(sys.stdin).get("check_runs", [])
done = runs and all(r["status"] == "completed" for r in runs)
print("ok" if done and all(r["conclusion"] in ("success", "skipped") for r in runs) else "failed" if done else "wait")')
if [ "$STATE" = wait ]; then exit 0; fi
if [ "$STATE" = failed ]; then
  echo "$(date '+%F %T') 跳过 ${NEW:0:7}：GitHub 测试没通过"
  echo "$NEW" > .deploy-failed
  exit 0
fi

echo "$(date '+%F %T') 更新 ${OLD:0:7} -> ${NEW:0:7}"
git merge -q --ff-only origin/main
docker compose up -d --build

healthy() {
  for _ in $(seq 1 24); do                 # 最多等 2 分钟
    sleep 5
    curl -fsS -o /dev/null http://127.0.0.1:8000/static/style.css && return 0
  done
  return 1
}
if healthy; then
  echo "$(date '+%F %T') 完成 ${NEW:0:7}"
  docker image prune -f >/dev/null
else
  echo "$(date '+%F %T') ${NEW:0:7} 启动失败，退回 ${OLD:0:7}"
  echo "$NEW" > .deploy-failed
  git reset -q --hard "$OLD"
  docker compose up -d --build
  exit 1
fi
