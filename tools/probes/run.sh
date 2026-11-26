#!/usr/bin/env bash
# =====================================================================
# tools/probes/run.sh —— 几何/交互探针的统一入口
# =====================================================================
# 这不是 CI 门禁。tools/check.sh 是纯静态检查（6 个 python + 1 次 node smoke，
# 秒级、进 CI），它**看不到渲染结果**：泳道带画到哪、锁定层拖不拖得动、
# 机台有没有被画成工序 —— 这些只有真浏览器能量。
# 所以这一套是「手动、分钟级、要起服务」的复核，与 check.sh 分工，不互相替代。
#
# 前置（缺一样就在真跑之前先说清楚，不让你读到一个假失败）：
#   1) .venv 存在（.venv/Scripts/python.exe 或 .venv/bin/python）—— 只有"本脚本自己起实例"时才需要
#   2) playwright 可用：仓库根 `npm i playwright && npx playwright install chromium`
#      （或机器上已有：用 NODE_PATH 指过去；找不到时 lib.mjs 会列出三种装法，不会静默跳过）
#   3) 一个能进后台的 staff 账号（--user/--pass）。**不写死任何账号**：
#      猜一个登不进去的账号，报错会指向功能，而实际是凭据问题。
#   4) 跑 gis-audience 需要 twin_samples/clean/BoxTextured.glb（不进 git，可重抓）
#
# 端口纪律（为什么不能指 8000）：
#   8000 是开发服务，用户在用它。探针会登录、会截图、会连点按钮 ——
#   在别人正在看的实例上干这些事，等于把验收变成干扰。
#   所以：不传 --base-url 时，本脚本自己挑一个 8800+ 的空闲端口起临时实例，
#   跑完就停；传了 8000 直接拒绝（探针内部也各拦一遍，防有人绕过 run.sh 直调）。
#
# 用法：
#   bash tools/probes/run.sh --user U --pass P            # 自己起临时实例，跑全部
#   bash tools/probes/run.sh --user U --pass P --only m1-pool    # 只跑一个（离线，不需要服务）
#   bash tools/probes/run.sh --base-url http://127.0.0.1:8801 --user U --pass P   # 复用已有实例
#   bash tools/probes/run.sh --list      # 有哪几个探针
#   bash tools/probes/run.sh --help
#
# 退出码：0 = 全 PASS；1 = 有 FAIL；2 = 环境/参数问题（没跑起来，别读成「功能坏了」）；
#         3 = 该探针**跳过**（没有真库/缺场景）—— 跳过 ≠ 通过，见该段的 [跳过] 行
# =====================================================================
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT" || exit 2

BASE_URL=""
USER_NAME="${PROBE_USER:-}"
USER_PASS="${PROBE_PASS:-}"
STORAGE_STATE="${PROBE_STORAGE_STATE:-}"
PAYLOAD=""
ONLY=""
KEEP_SERVER=0
SETTINGS_MODULE=""    # 可选：给临时实例换一套 settings（隔离库用）

die() { echo "⛔ $*" >&2; exit 2; }

usage() {
  cat <<'EOF'
用法：
  bash tools/probes/run.sh --user U --pass P          自己起 8800+ 临时实例，跑全部五个探针
  bash tools/probes/run.sh --user U --pass P --only m1-pool     只跑一个
  bash tools/probes/run.sh --base-url http://127.0.0.1:8801 --user U --pass P
                                                     复用已在跑的实例（不许 8000）
  可选：--storage-state F（已登录的 playwright 状态，省掉每次登录）
        --payload F     route9 夹具，默认 tools/probes/fixtures/route9-config-graph.json
        --keep-server   跑完不停临时实例（调试用，会打印怎么停）
        --settings M    只对"自己起的临时实例"生效：用 DJANGO_SETTINGS_MODULE=M 启动。
                        会新建/写入数据的探针（如 asrs-twin-appearance）必须配这个，
                        否则写的是主库 db.sqlite3。
        --list / --help
退出码：0 = 全 PASS；1 = 有 FAIL；2 = 环境/参数问题
EOF
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    --base-url)      BASE_URL="${2:-}"; shift 2 || die "--base-url 后面缺值" ;;
    --user)          USER_NAME="${2:-}"; shift 2 || die "--user 后面缺值" ;;
    --pass)          USER_PASS="${2:-}"; shift 2 || die "--pass 后面缺值" ;;
    --storage-state) STORAGE_STATE="${2:-}"; shift 2 || die "--storage-state 后面缺值" ;;
    --payload)       PAYLOAD="${2:-}"; shift 2 || die "--payload 后面缺值" ;;
    --only)          ONLY="${2:-}"; shift 2 || die "--only 后面缺值" ;;
    --keep-server)   KEEP_SERVER=1; shift ;;
    --settings)      SETTINGS_MODULE="${2:-}"; shift 2 || die "--settings 后面缺值" ;;
    --list)
      echo "m1-layers     图层三开关 / 事件级锁定 / 删层迁移 / 重排 / 性能（离线）"
      echo "m1-pool       泳道节距 A/B/C + 池列位 + 中缝切分（离线）"
      echo "m1-machine    机台节点三分派 + rank + 泳道包住（离线）"
      echo "topo-screen   大屏拓扑：真库夹具 + audience 判据 + 暂停 + 200 节点（需服务）"
      echo "gis-audience  3D 场景「显示图层」按 audience 判定 + rAF 闸门（需服务）"
      echo "twin-flow-drawer 右栏物料流：字段名不漏 / null≠0 / 诊断↔下拉同源（需服务）"
      echo "asrs-twin-appearance 立库：新建立库直达 / 实时摘要 / 外观写库级 / 两个预览出口（需服务 + 隔离库，见脚本头）"
      echo "role-perms-drawer 角色权限：编辑入口 / 抽屉勾选菜单与权限 / 保存回读 / 新增角色（需服务 + 隔离库）"
      echo "dept-template 部门默认角色：新建用户选部门自动带角色 / 编辑态不覆盖 / 组织页设置落库（需服务 + 隔离库）"
      exit 0 ;;
    -h|--help) usage ;;
    *) die "不认识的参数 $1（--help 看用法）" ;;
  esac
done

case "$BASE_URL" in
  *:8000|*:8000/) die "拒绝探测 ${BASE_URL}：8000 是开发服务，用户在用它。
   不传 --base-url，让本脚本自己起一个 8800+ 的临时实例。" ;;
esac

# ---- 探针清单：名字:是否需要真服务 ----
PROBES="m1-layers:off m1-pool:off m1-machine:off topo-screen:on gis-audience:on twin-flow-drawer:on asrs-twin-appearance:on role-perms-drawer:on dept-template:on"

selected() {
  [ -z "$ONLY" ] && return 0
  local want
  for want in $(echo "$ONLY" | tr ',' ' '); do
    [ "$want" = "$1" ] && return 0
  done
  return 1
}

# --only 里写了不存在的名字：必须报错，不能"匹配到 0 个"却打绿灯
if [ -n "$ONLY" ]; then
  for want in $(echo "$ONLY" | tr ',' ' '); do
    found=0
    for item in $PROBES; do [ "${item%%:*}" = "$want" ] && found=1; done
    [ "$found" = "0" ] && die "--only 里的 ${want} 不存在（--list 看名字）"
  done
fi

need_online=0
for item in $PROBES; do
  selected "${item%%:*}" || continue
  [ "${item##*:}" = "on" ] && need_online=1
done

if [ "$need_online" = "1" ] && [ -z "$STORAGE_STATE" ] && { [ -z "$USER_NAME" ] || [ -z "$USER_PASS" ]; }; then
  die "需要登录凭据：--user/--pass（或 --storage-state 指向已登录状态）。
   不给也能跑，但 topo-screen / gis-audience 会当场失败 —— 那属于「跑不起来」，不是「功能坏了」，
   所以这里先停下来讲清楚。只想跑离线三个：加 --only m1-pool 这类。"
fi

# ---- 端口工具 ----
port_free() {
  netstat -ano 2>/dev/null | grep -E "127\.0\.0\.1:$1[[:space:]]" | grep -q LISTENING && return 1
  netstat -ano 2>/dev/null | grep -E "0\.0\.0\.0:$1[[:space:]]" | grep -q LISTENING && return 1
  return 0
}

SERVER_PID=""
PORT=""
STARTED_SERVER=0

cleanup() {
  local rc=$?
  if [ "$STARTED_SERVER" = "1" ] && [ -n "$SERVER_PID" ]; then
    if [ "$KEEP_SERVER" = "1" ]; then
      echo ""
      echo "→ 临时实例保留在 http://127.0.0.1:${PORT}（PID=${SERVER_PID}，--keep-server）"
      echo "  停它：taskkill //PID ${SERVER_PID} //F   （或 kill ${SERVER_PID}）"
      exit $rc
    fi
    echo ""
    echo "→ 停临时实例（PID=${SERVER_PID}）"
    taskkill //PID "$SERVER_PID" //F >/dev/null 2>&1 || kill -9 "$SERVER_PID" 2>/dev/null || true
    # --noreload 只有一个进程，但端口释放有延迟；等它真的空出来再走
    for _ in $(seq 1 20); do
      port_free "$PORT" && break
      sleep 0.3
    done
    if port_free "$PORT"; then
      echo "✅ 端口 ${PORT} 已释放"
    else
      echo "⚠ 端口 ${PORT} 可能还有残留监听，复查：netstat -ano | grep :${PORT}"
    fi
    rm -f "$ROOT/.run/probes-${PORT}.pid"
  fi
  exit $rc
}
trap cleanup EXIT

if [ -n "$BASE_URL" ]; then
  BASE_URL="${BASE_URL%/}"
  echo "==== 复用已在跑的实例：${BASE_URL} ===="
  CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "${BASE_URL}/login/" 2>/dev/null || echo 000)"
  [ "$CODE" = "000" ] && die "${BASE_URL} 没有应答（LOGIN_HTTP=000）—— 服务没起来，跑出来的失败测的不是功能。"
else
  # 自己起实例才需要 python：只跑离线探针时不该被 .venv 卡住
  PY="$ROOT/.venv/Scripts/python.exe"
  [ -x "$PY" ] || PY="$ROOT/.venv/bin/python"
  [ -x "$PY" ] || die "找不到 .venv 里的 python（找过 .venv/Scripts/python.exe 与 .venv/bin/python）。
   它用来起临时实例。只跑离线探针可以显式 --base-url 复用一个已在跑的实例。"
  for p in $(seq 8800 8899); do
    if port_free "$p"; then PORT="$p"; break; fi
  done
  [ -z "$PORT" ] && die "8800-8899 全被占了。先清一下，或显式 --base-url 指向别的实例（不许 8000）。"
  mkdir -p "$ROOT/.run"
  echo "==== 起临时实例 127.0.0.1:${PORT}（--noreload：只有一个进程，能精确停掉）===="
  if [ -n "$SETTINGS_MODULE" ]; then
    echo "        settings=${SETTINGS_MODULE}（隔离库）"
    DJANGO_SETTINGS_MODULE="$SETTINGS_MODULE" "$PY" manage.py runserver "127.0.0.1:${PORT}" --noreload > "$ROOT/.run/probes-${PORT}.log" 2>&1 &
  else
    "$PY" manage.py runserver "127.0.0.1:${PORT}" --noreload > "$ROOT/.run/probes-${PORT}.log" 2>&1 &
  fi
  SERVER_PID=$!
  STARTED_SERVER=1
  echo "$SERVER_PID" > "$ROOT/.run/probes-${PORT}.pid"
  CODE="000"
  for _ in $(seq 1 60); do
    CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${PORT}/login/" 2>/dev/null || echo 000)"
    if [ "$CODE" = "200" ] || [ "$CODE" = "302" ]; then break; fi
    sleep 0.5
  done
  if [ "$CODE" = "000" ] || [ "${CODE#5}" != "$CODE" ]; then
    echo "⛔ 临时实例没起来（LOGIN_HTTP=${CODE}），日志尾部：" >&2
    tail -20 "$ROOT/.run/probes-${PORT}.log" >&2
    exit 2
  fi
  BASE_URL="http://127.0.0.1:${PORT}"
  echo "✅ 临时实例可用（LOGIN_HTTP=${CODE}）HEAD=$(git rev-parse --short HEAD 2>/dev/null || echo 'no-git')"
fi

command -v node >/dev/null 2>&1 || die "找不到 node —— 探针是 node 脚本。"

COMMON=(--base-url "$BASE_URL" --out "$ROOT/tmp/probes-out")
[ -n "$PAYLOAD" ] && COMMON+=(--payload "$PAYLOAD")
if [ -n "$STORAGE_STATE" ]; then
  COMMON+=(--storage-state "$STORAGE_STATE")
else
  COMMON+=(--user "$USER_NAME" --pass "$USER_PASS")
fi

echo ""
echo "=============================================================="
RESULTS=""
FAILED=0
SKIPPED=0
for item in $PROBES; do
  name="${item%%:*}"
  kind="${item##*:}"
  selected "$name" || continue
  echo ""
  if [ "$kind" = "on" ]; then
    echo "########## ${name}（真服务：${BASE_URL}）##########"
  else
    echo "########## ${name}（离线：page.route 兜底 + /static 读磁盘，与上面的实例无关）##########"
  fi
  node "$ROOT/tools/probes/${name}.mjs" "${COMMON[@]}"
  rc=$?
  # 三种结局，不是两种：0 = 全绿；1 = 有失败；3 = 跳过（没有真库 / 数据里缺场景）
  # 为什么单独一档：跳过如果记成 PASS，"这些守卫今天没跑"就在输出里彻底消失了，
  # 那和死测试一个性质。条数与原因由探针自己在该段的 [跳过] 行里报。
  if [ $rc -eq 0 ]; then
    RESULTS="${RESULTS}PASS  ${name}\n"
  elif [ $rc -eq 3 ]; then
    RESULTS="${RESULTS}SKIP  ${name}（跳过 ≠ 通过；条数与原因见该段的 [跳过] 行）\n"
    SKIPPED=$((SKIPPED + 1))
  else
    RESULTS="${RESULTS}FAIL  ${name}（exit ${rc}）\n"
    FAILED=$((FAILED + 1))
  fi
done

echo ""
echo "=============================================================="
printf "%b" "$RESULTS"
echo "--------------------------------------------------------------"
if [ "$FAILED" -eq 0 ]; then
  if [ "${SKIPPED:-0}" -gt 0 ]; then
    echo "⚠ ${SKIPPED} 个探针**跳过**（不是通过）—— 上面每个 SKIP 行都写了条数与原因。"
    echo "  被跳过的守卫没有任何断言被执行；在有数据的演示环境里重跑才作数。"
  fi
  echo "✅ 没有 FAIL（探针不是门禁，是复核；这次量到的数字在上面各段，也落盘在 tmp/probes-out/）"
  exit 0
fi
echo "⛔ ${FAILED} 个探针有 FAIL —— 每段都列了失败明细与实测值"
echo "   改的是渲染/几何/图层契约吗？先看那个探针守的那条不变量，别先怀疑浏览器。"
exit 1
