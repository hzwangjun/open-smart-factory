#!/usr/bin/env bash
# Dev server launcher —— 启动时把代码版本和**存活状态**一起打进横幅。
#
# 为什么需要这个脚本（两次教训叠出来的）：
#   ① 今天在"服务跑的是哪一版"上栽了三次（8790/8771/8791），症状都是"改了没生效"。
#      → 所以横幅里打 HEAD + commit_time + dirty_files。
#   ② 又在"服务是不是活着"上栽了五次，**其中三次是跑完失败才发现服务死了**，
#      于是把"服务死"误判成"功能坏"。
#      → 所以启动时**自己 curl 一次**，把 PID / 端口 / HTTP 码一起打出来。
#
# 用法：
#   bash tools/dev.sh 8792
#
# 判据：报告里说"服务正常"时，必须能贴出 LOGIN_HTTP=200/302 那一行。
#       贴不出来 = 服务状态未知，"我重启了"不作数。
#
# 判据：LOGIN_HTTP=000 或 5xx → 服务没起来，**不要往下跑任何验收**。
#       那种情况下跑出来的失败，测的不是功能。

set -uo pipefail

PORT="${1:-8792}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

HEAD_SHA="$(git rev-parse --short HEAD 2>/dev/null || echo 'no-git')"
HEAD_TIME="$(git log -1 --format=%cd --date=format:'%H:%M:%S' 2>/dev/null || echo '-')"
DIRTY="$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')"

# 先打代码版本 —— 即使服务起不来，这行也有用
echo "HEAD=${HEAD_SHA}  commit_time=${HEAD_TIME}  dirty_files=${DIRTY}"
echo "START_AT=$(date +%H:%M:%S)  PORT=${PORT}  CWD=$ROOT"
[ "$DIRTY" -gt 0 ] && echo "NOTE=dirty>0：服务跑的是'磁盘当前内容'，不是 HEAD"

# 起服务（后台），等它真的能应答，再打存活横幅
.venv/Scripts/python.exe manage.py runserver "127.0.0.1:${PORT}" --noreload &
SERVER_PID=$!

LOGIN_URL="http://127.0.0.1:${PORT}/login/"
CODE="000"
for _ in $(seq 1 40); do
    sleep 0.5
    CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "$LOGIN_URL" 2>/dev/null || echo 000)"
    # 200/302 = 活着（302 是跳登录后页，属正常）
    if [ "$CODE" = "200" ] || [ "$CODE" = "302" ]; then break; fi
done

echo "PID=${SERVER_PID}  PORT=${PORT}  LOGIN_HTTP=${CODE}"
if [ "$CODE" = "000" ] || [ "${CODE:0:1}" = "5" ]; then
    echo "⛔ 服务没起来（LOGIN_HTTP=${CODE}）—— 不要在这个状态下跑任何验收，测出来的不是功能"
else
    echo "✅ 服务可用（LOGIN_HTTP=${CODE}）"
fi

# 保持进程存活（前台等它，容器/后台任务都靠这个）
wait "$SERVER_PID"
