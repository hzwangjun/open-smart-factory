#!/usr/bin/env bash
# 起开发服务器（autoreload 版）—— 单实例保证 + 就绪自证。
#
# 为什么不直接敲 `manage.py runserver`：
#   autoreload 天生是**父进程（watcher）+ 子进程（真正监听端口的 server）**两个进程。
#   只要有人多敲一次、或者上次没停干净，同一个端口就会挂上多个子进程，
#   请求随机落到其中一个 —— 于是"刷新十次看到两个版本"这种灵异现象就出现了。
#   2026-10-19 早上 8000 端口就同时挂了 4 个进程（10:48 的旧代码），
#   用户以为看的是最新版，其实看的是三分钟前的代码。
#
# 用法：
#   bash tools/serve.sh 8000        # 前台阻塞（配合受管后台任务使用）
#
# 判据（报告"服务正常"时必须能贴出这三行）：
#   LISTEN_LINES=1   ← 端口只有一行监听，多一行就是多实例
#   PY_PROCS=2       ← 父 + 子；不是 2 说明有残留
#   LOGIN_HTTP=200/302
#
# LOGIN_HTTP=000 或 5xx → 服务没起来，**不要往下跑任何验收**。

set -uo pipefail

PORT="${1:-8000}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY=".venv/Scripts/python.exe"
[ -x "$PY" ] || PY=".venv/bin/python"
PIDFILE="$ROOT/.run/serve-$PORT.pid"
mkdir -p "$ROOT/.run"

HEAD_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo 'no-git')"
HEAD_TIME="$(git log -1 --format=%cd --date=format:'%H:%M:%S' 2>/dev/null || echo '-')"
DIRTY="$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
echo "HEAD=${HEAD_SHA}  commit_time=${HEAD_TIME}  dirty_files=${DIRTY}"
echo "START_AT=$(date +%H:%M:%S)  PORT=${PORT}  MODE=autoreload  CWD=$ROOT"
[ "$DIRTY" -gt 0 ] && echo "NOTE=dirty>0：服务跑的是'磁盘当前内容'，不是 HEAD"

# ---------- 前置守卫 1：端口必须干净（fail-closed，不自动清理）----------
# 为什么不自动杀：杀错进程比启动失败更贵 —— 那个进程可能是同事的、或者是另一个项目。
# 发现占用就停下来，把 PID 和"怎么停"都告诉人，由人决定。
EXISTING="$(netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" \
            | grep LISTENING | awk '{print $NF}' | sort -u | tr '\n' ' ')"
if [ -n "${EXISTING// /}" ]; then
  echo "⛔ 端口 ${PORT} 已被占用：PID=${EXISTING}"
  echo "   先停掉它们：bash tools/stop.sh ${PORT}"
  echo "   （也可能是别的程序占着这个端口，那就换个端口起）"
  exit 1
fi

# ---------- 起服务 ----------
"$PY" manage.py runserver "127.0.0.1:${PORT}" &
PARENT=$!
echo "$PARENT" > "$PIDFILE"

# ---------- 等就绪 ----------
LOGIN_URL="http://127.0.0.1:${PORT}/login/"
CODE="000"
for _ in $(seq 1 40); do
  CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$LOGIN_URL" 2>/dev/null || echo 000)"
  case "$CODE" in 200|302) break ;; esac
  sleep 0.5
done

# ---------- 就绪后自证：三个数一起打 ----------
sleep 1
LISTEN_LINES="$(netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" \
                | grep -c LISTENING)"
# 父+子两个 python 进程；用 wmic 不通，退化为按 PID 文件 + 端口 PID 统计
PORT_PIDS="$(netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:${PORT}[[:space:]]" \
             | grep LISTENING | awk '{print $NF}' | sort -u | wc -l | tr -d ' ')"

echo "PARENT_PID=${PARENT}  PIDFILE=${PIDFILE}"
echo "LISTEN_LINES=${LISTEN_LINES}  LISTEN_PIDS=${PORT_PIDS}  LOGIN_HTTP=${CODE}"

if [ "$CODE" = "000" ] || [ "${CODE#5}" != "$CODE" ]; then
  echo "⛔ 服务没起来（LOGIN_HTTP=${CODE}）—— 不要用它做任何验收"
  kill "$PARENT" 2>/dev/null
  exit 1
fi
if [ "$LISTEN_LINES" != "1" ]; then
  echo "⛔ 端口 ${PORT} 有 ${LISTEN_LINES} 行监听（应为 1）—— 多实例，停下来处理"
  exit 1
fi
echo "✅ 服务可用（autoreload 模式；改代码自动重启，不用手动重启进程）"
cat <<'TIP'
   提示：autoreload **只监视 .py**。
         · 改 .py            → 自动重启，直接刷新浏览器
         · 改 .js / .css     → 不用重启（静态资源带 ?v= 版本戳，刷新生效）
         · 改 .html / 模板   → **必须重启**（Django 模板加载器无条件缓存，不看 debug）
           重启命令：bash tools/stop.sh <port> && bash tools/serve.sh <port>
         分不清就记住一句：模板改动是唯一要手动重启的一类。
TIP

# ---------- 前台阻塞，让本任务的生命周期 = 服务的生命周期 ----------
wait "$PARENT"
