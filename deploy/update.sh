#!/usr/bin/env bash
# 自动更新：GitHub 上 main 有新提交、而且测试通过，就更新代码并重启。
# 新版本起不来会自动退回旧版本，并且不再重试这个提交。
# 由 cron 每 5 分钟运行一次（安装方法见 README“自动更新”）。
#
# 两种运行方式都支持，自动识别：
#   systemd：有名为 $AUTOPOST_SERVICE（默认 autopost）的服务。Python 环境和端口从服务的启动命令里读出来
#   Docker ：没有这个服务、但装了 docker，就用 docker compose
# 端口读不出来时用 AUTOPOST_PORT 指定，例如 crontab 里写 AUTOPOST_PORT=3900 /opt/autopost/deploy/update.sh
set -euo pipefail
# cron 的 PATH 很短（没有 /usr/sbin，runuser 在那里），这里补全，手动跑和 cron 跑环境一致
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")/.."

SERVICE=${AUTOPOST_SERVICE:-autopost}
log() { echo "$(date '+%F %T') $*"; }

exec 9>/tmp/autopost-update.lock
flock -n 9 || exit 0                       # 上一次还没跑完

# git 用代码目录的主人来跑（例如 autopost 用户），文件归属不变，也避免 git 的 dubious ownership；
# 只有重启服务用 root
OWNER=$(stat -c %U .)
OWNER_HOME=$(getent passwd "$OWNER" | cut -d: -f6)
if [ "$(id -un)" != "$OWNER" ]; then AS=(runuser -u "$OWNER" --); else AS=(); fi
as_owner() { "${AS[@]}" env HOME="$OWNER_HOME" "$@"; }
# pip 用 Python 环境（venv）的主人来跑：venv 可能和代码目录不是同一个主人（例如 root 建的）
as_venv_owner() {
  local u; u=$(stat -c %U "$BIN/..")
  if [ "$(id -un)" = "$u" ]; then env HOME="$(getent passwd "$u" | cut -d: -f6)" "$@"
  else runuser -u "$u" -- env HOME="$(getent passwd "$u" | cut -d: -f6)" "$@"; fi
}
git() { as_owner git "$@"; }

# ---------- 运行方式 ----------
if systemctl cat "$SERVICE" >/dev/null 2>&1; then
  MODE=systemd
  EXEC=$(systemctl show -p ExecStart --value "$SERVICE")
  BIN=$(dirname "$(sed -nE 's/.*path=([^ ;]+).*/\1/p' <<<"$EXEC")")
  PORT=${AUTOPOST_PORT:-$(grep -oE -- '--port[= ]+[0-9]+|--bind[= ]+[^ ;]*:[0-9]+|-b +[^ ;]*:[0-9]+' <<<"$EXEC" | grep -oE '[0-9]+$' | head -1 || true)}
elif command -v docker >/dev/null 2>&1; then
  MODE=docker
  PORT=${AUTOPOST_PORT:-8000}
else
  log "找不到 systemd 服务 $SERVICE，也没有 docker，不知道怎么重启"; exit 1
fi
PORT=${PORT:-8000}

install_deps() {                           # requirements.txt 变了才装依赖（只在 systemd 方式需要）
  [ "$MODE" = systemd ] || return 0
  git diff --quiet "$1" "$2" -- requirements.txt && return 0
  if [ -x "$BIN/pip" ]; then
    as_venv_owner "$BIN/pip" install -q --no-cache-dir -r requirements.txt || {
      log "安装依赖失败（用户 $(stat -c %U "$BIN/..")）。venv 里的文件主人不一致时，统一一下：sudo chown -R $(stat -c %U "$BIN/.."): $(dirname "$BIN")"
      return 1; }
  else
    log "requirements.txt 变了，但 $BIN 里没有 pip，请手动安装依赖"
  fi
}

restart() {
  if [ "$MODE" = systemd ]; then
    systemctl restart "$SERVICE" || { log "重启服务失败"; return 1; }
  else
    docker compose up -d --build || { log "docker compose 失败"; return 1; }
  fi
}

healthy() {
  for _ in $(seq 1 24); do                 # 最多等 2 分钟
    sleep 5
    curl -fsS -o /dev/null "http://127.0.0.1:$PORT/static/style.css" && return 0
  done
  log "启动后 2 分钟内打不开 http://127.0.0.1:$PORT/"
  if [ "$MODE" = systemd ]; then
    journalctl -u "$SERVICE" -n 20 --no-pager 2>&1 | sed 's/^/    /' || true
  fi
  return 1
}

# ---------- 有没有新版本 ----------
git fetch -q origin main
OLD=$(git rev-parse HEAD)
NEW=$(git rev-parse origin/main)
[ "$OLD" = "$NEW" ] && exit 0
[ "$(cat /var/tmp/autopost-deploy-failed 2>/dev/null)" = "$NEW" ] && exit 0   # 这个提交上次部署失败过

# 只部署 GitHub 上测试全部通过的提交（公开仓库，不需要 token）
REPO=$(git remote get-url origin | sed -E 's#^(git@github\.com:|https://github\.com/)##; s#\.git$##')
STATE=$(curl -fsS "https://api.github.com/repos/$REPO/commits/$NEW/check-runs" | python3 -c '
import json, sys
runs = json.load(sys.stdin).get("check_runs", [])
done = runs and all(r["status"] == "completed" for r in runs)
print("ok" if done and all(r["conclusion"] in ("success", "skipped") for r in runs) else "failed" if done else "wait")')
if [ "$STATE" = wait ]; then exit 0; fi
if [ "$STATE" = failed ]; then
  log "跳过 ${NEW:0:7}：GitHub 测试没通过"
  echo "$NEW" > /var/tmp/autopost-deploy-failed
  exit 0
fi

# ---------- 更新 ----------
log "更新 ${OLD:0:7} -> ${NEW:0:7}（$MODE，端口 $PORT）"
git merge -q --ff-only origin/main
if install_deps "$OLD" "$NEW" && restart && healthy; then
  log "完成 ${NEW:0:7}"
  [ "$MODE" = docker ] && docker image prune -f >/dev/null
  exit 0
fi

log "${NEW:0:7} 启动失败，退回 ${OLD:0:7}"
echo "$NEW" > /var/tmp/autopost-deploy-failed
git reset -q --hard "$OLD"
install_deps "$NEW" "$OLD" || true
restart
healthy && log "已退回 ${OLD:0:7}" || log "退回后仍然起不来，请人工检查：journalctl -u $SERVICE -n 50"
exit 1
