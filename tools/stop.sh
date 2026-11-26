#!/usr/bin/env bash
# 停掉某个端口上的开发服务器（autoreload 是父子两个进程，两个都要杀）。
#
# 为什么要有这个脚本：
#   人记不住"这个端口上挂了几个进程"。2026-10-19 早上 8000 挂了 4 个，
#   其中一个父进程（不带端口参数）+ 三个子进程，看起来像三个不同的服务。
#   所以停止这件事不能靠"我记得杀过"，要按端口把**所有**占用的 PID 一次杀干净。
#
# 用法：
#   bash tools/stop.sh 8000
#
# 判据：脚本退出后 `netstat | grep :8000` 必须为空。脚本自己会复验并报结果。

set -uo pipefail

PORT="${1:-8000}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIDFILE="$ROOT/.run/serve-$PORT.pid"

collect_pids() {
  # 监听该端口的 + PID 文件里记的父进程，去重
  {
    netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" \
      | grep LISTENING | awk '{print $NF}'
    [ -f "$PIDFILE" ] && cat "$PIDFILE"
  } | grep -E '^[0-9]+$' | sort -u
}

PIDS="$(collect_pids | tr '\n' ' ')"
if [ -z "${PIDS// /}" ]; then
  echo "端口 ${PORT} 上没有本脚本认识的进程，无需停止"
  rm -f "$PIDFILE"
  exit 0
fi

echo "将停止 PID=${PIDS}（端口 ${PORT}）"

# ---------- 第一步：先杀父进程（PID 文件里那个）----------
# 为什么必须先杀父：autoreload 的父进程是 watcher，它发现子进程没了会**再起一个新的**。
# 2026-10-19 实测：只按快照杀一遍，杀完复查端口上换了个新 PID（47800）还在监听 ——
# 「杀过一遍」不等于「停下来了」。
if [ -f "$PIDFILE" ]; then
  PARENT_PID="$(cat "$PIDFILE" 2>/dev/null)"
  if [ -n "${PARENT_PID// /}" ]; then
    echo "  先杀父进程 PID=${PARENT_PID}（watcher，不杀它会重启子进程）"
    taskkill //PID "$PARENT_PID" //F >/dev/null 2>&1 \
      || kill -9 "$PARENT_PID" 2>/dev/null || true
    sleep 1
  fi
fi

# ---------- 第二步：循环杀监听进程，直到端口为空（最多 6 轮）----------
# 用循环而不是杀一遍：杀的时候可能正好赶上 autoreload 重启，
# 快照里的 PID 已经过期。判据只看"端口最后是不是空的"。
ATTEMPT=0
while [ "$ATTEMPT" -lt 6 ]; do
  LEFT_PIDS="$(netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" \
               | grep LISTENING | awk '{print $NF}' | sort -u | tr '\n' ' ')"
  [ -z "${LEFT_PIDS// /}" ] && break
  for pid in $LEFT_PIDS; do
    echo "  杀 PID=${pid}（第 $((ATTEMPT + 1)) 轮）"
    taskkill //PID "$pid" //F >/dev/null 2>&1 || kill -9 "$pid" 2>/dev/null || true
  done
  sleep 1
  ATTEMPT=$((ATTEMPT + 1))
done

rm -f "$PIDFILE"

LEFT="$(netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" | grep -c LISTENING)"
if [ "$LEFT" = "0" ]; then
  echo "✅ 端口 ${PORT} 已完全释放（LISTEN_LINES=0，共杀了 ${ATTEMPT} 轮）"
  exit 0
fi
echo "⛔ 端口 ${PORT} 仍有 ${LEFT} 行监听，未清干净："
netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" | grep LISTENING
exit 1
