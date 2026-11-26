#!/usr/bin/env bash
# 跑测试，**保住真实退出码**；绿的时候不留垃圾，红的时候给完整日志的路径。
#
# 为什么需要它：`manage.py test ... | grep ...` 的退出码是 **grep 的**，不是测试的。
# grep 找到 "Ran 200 tests" 就返回 0 —— **哪怕结果是 FAILED**；
# 而 `&&` 只看最后一条命令的退出码。真发生过一次：提交里带着一条红测试，
# 而提交脚本显示成功。
#
# 结论：**只要键盘上还会打出 `|`，就得靠脚本兜住。**
#
# 2026-10-19 扩：**把前端 smoke 也纳进来**。
# 起因：那天一条 `c is not defined` 让全站深链失效了一整轮 —— 而 1900+ 条
# 前端断言当时只在"有人手动敲 node static/smoke.test.js"时才跑。
# 写了守卫没人跑 = 在流水线里等于不存在。
#
# 2026-11-02 改（重要）：无参数时**按 app 分批跑**，不再一个进程跑完全部。
# ---------------------------------------------------------------------------
# 起因是一个假信号：单进程跑全量要 13 分钟，而跑它的工具有 10 分钟硬超时，
# 于是这个门禁**从来没真正跑完过**。被掐的进程不会打末行状态行，所以
# 「没跑完」和「跑完了」在输出里长得几乎一样：都没有 OK、都非 0 退出、
# 都只剩半截日志。而这两种情况要采取的动作完全相反 ——
#   · 没跑完 → 加时间/重跑，代码可能一行都没错；
#   · 真失败 → 去改代码。
# 分不清就等于没有门禁，而且比没有更糟：人会照着"红"去改没坏的代码。
#
# 分批后的判据（这是本脚本的核心，改之前想清楚）：
#   1) **每一批必须自己留下末行状态行** —— Django 是 `OK`/`FAILED`，
#      前端 smoke 是 `断言总数 N 条：通过 P / 失败 F`。没有状态行 = 这批
#      没有结论 = **不算通过**（判 NO_VERDICT，与 PASS 严格区分）。
#   2) **结论逐批追加落盘** 到 $GATE_DIR/progress.tsv。父进程被外面杀掉时，
#      已落盘的批次仍然有效 —— 能看出"跑到哪一批、还差哪几批"。
#      不落盘的话，进程一死就只剩"不知道跑到哪"，等于又要从头来一遍。
#   3) 收尾做**计划/实际对账**：计划 12 批、实际落了 11 行 → 明确报出缺哪批。
#      只打"✅ 全部通过"而不对数，就是第 1 条要防的那种假绿。
#
# ⚠ 分批是**串行**的，不要改成并行：每批都会建一个测试库（SQLite 测试库名
#   固定），并行会互相抢同一个库。串行多花的是每批一次 migrate 的固定开销
#   （实测约 10s × 11 批），换的是"每批独立、失败能定位到 app"。
#
# 用法：
#   tools/test.sh                # Django 按 app 分批 + 前端 smoke（完整门禁）
#   tools/test.sh wms wcs        # 只跑指定 Django 模块（快速迭代，不跑 smoke）
#   tools/test.sh wms.tests.XyzTests.test_one
#
# 环境变量：
#   BATCH_TIMEOUT=420   单批超时秒数（默认 420 = 7 分钟，是最大单批实测 118s
#                       的 3.5 倍；同时低于外部工具的 10 分钟硬超时）
#   PY=<解释器>         覆盖 Python（默认 .venv 里的那个）
#
# 退出码：0 = 全绿；非 0 = 有任何失败或**任何一批没留下结论**（可直接接 `&& git commit`）。
#         两种套件**任一红就整体非 0**，不会因为"先跑完的那个绿了"而掩盖后面的红。
#
# ⚠ 交付前另跑 `tools/check_repo.sh`（**这里只提示，不执行**）。
#   那条查的是"交付态"：HEAD 快照能否 migrate / 有没有未提交的迁移 /
#   未跟踪迁移能不能单提。和本脚本查的东西**不是一回事**：
#     · 本脚本红 → 去改代码；
#     · check_repo.sh 红 → 去提交文件。
#   曾经把两者混在一起的结果：看到红就去读代码，读完发现是别人的迁移没提交。
#   故意不并进来 —— 同一件事两处实现会长出两套判据。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

PY="${PY:-.venv/Scripts/python.exe}"
[ -x "$PY" ] || PY=".venv/bin/python"

# 项目自有的 11 个 app（顺序与 config/settings.py 的 INSTALLED_APPS 一致）。
# 为什么写死而不是从 settings 动态读：这份清单同时是**对账的基准**，
# 动态读的话"少了一个 app"会静默变成"计划里本来就没有它"—— 那正是假绿的来源。
# 新增 app 时这里必须一起改；改漏的表现是"那个 app 的测试从未进过门禁"，
# 所以检查清单这一件事本身也值得人工确认一次。
DJANGO_APPS="common mdm om mes wms wcs twin mds pm openplatform dashboard"

# 单批超时。用 GNU timeout 兜底：它红了说明**这批卡住了**（死锁/无限重试），
# 与"跑完但失败"要分开报 —— 卡住的批要去看它卡在哪，不是去改断言。
BATCH_TIMEOUT="${BATCH_TIMEOUT:-420}"

STAMP=$(date +%Y%m%d_%H%M%S)
GATE_DIR="tmp/gate_$STAMP"
mkdir -p "$GATE_DIR"
# 清掉 7 天前的批次日志。tmp/ 已在 .gitignore 里，但每次跑都留一份日志，
# 一天跑十几次就是十几 MB —— 攒着没人会想起来删。
# 只删 gate_* 目录，不碰 tmp/ 下的其他东西（那里有调试样本和截图）。
find tmp -maxdepth 1 -name 'gate_*' -type d -mtime +7 -exec rm -rf {} + 2>/dev/null || true
PROGRESS="$GATE_DIR/progress.tsv"
: > "$PROGRESS"

PLANNED=0
FAILED_BATCHES=""

# ---------------------------------------------------------------------------
# 跑一批，并把**结论**（不是退出码）落盘
# ---------------------------------------------------------------------------
# 参数：<标签> <判定模式 django|node> <日志文件名> <命令...>
# 判定模式决定"末行状态行"长什么样 —— 两种套件的收尾格式不同，
# 用同一套正则去匹配就会有一边永远 NO_VERDICT（永远红 = 会被当噪声绕过）。
run_batch() {
    local label="$1" kind="$2" logname="$3"
    shift 3
    local log="$GATE_DIR/$logname"
    local t0 t1 dur rc ran status_line verdict skip_n
    local -a matched

    t0=$(date +%s)
    timeout "$BATCH_TIMEOUT" "$@" > "$log" 2>&1
    rc=$?
    t1=$(date +%s)
    dur=$((t1 - t0))

    ran=""
    status_line=""
    verdict=""

    if [ "$kind" = "django" ]; then
        # `Ran N tests in Xs` 是 Django 的收尾行，`OK`/`FAILED` 是状态行。
        # 两者都要：只有 Ran 没有 OK = 打完条数后被中断（可能正好是被掐）。
        ran=$(grep -oE '^Ran [0-9]+ tests?' "$log" | tail -1 | grep -oE '[0-9]+')
        status_line=$(grep -E '^(OK|FAILED)\b' "$log" | tail -1)
    else
        # 前端 smoke 的收尾行：`断言总数 N 条：通过 P / 失败 F`
        # （finish() 在 static/smoke.test.js 末尾打印）。用"条数"这一行当锚点，
        # 而不是"全部通过"：后者只在零失败时出现，拿它当唯一锚点的话，
        # 一旦出现失败就分不清"失败"和"没跑完"。
        status_line=$(grep -E '^断言总数 [0-9]+ 条：通过 [0-9]+ / 失败 [0-9]+' "$log" | tail -1)
        ran=$(printf '%s' "$status_line" | grep -oE '断言总数 [0-9]+' | grep -oE '[0-9]+')
    fi

    if [ "$rc" -eq 124 ]; then
        verdict="TIMEOUT"
    elif [ "$rc" -eq 0 ] && [ -n "$status_line" ]; then
        # ---- 通过路径 ----
        # ⚠ 这一段**不许**再看日志正文里有没有 "No module named"。
        # 2026-11-02 实测踩过：mes 有一条测试故意验证「ortools 缺失时回 503」
        # （也就是 OPTIONAL_DEPS 那套降级机制的健康输出），日志里就有
        # `No module named 'ortools'`，而它 324 条全过、收尾是 `OK`。
        # 拿正文关键字判"清单写错"，会把一批**通过**的说成红 —— 假红和假绿
        # 一样害人：人会照着红去改没坏的东西。
        if [ "$kind" = "django" ]; then
            # skipTest / 条件 skip 会把"测试没跑"伪装成"测试通过"，
            # 而 rc 只看 OK/FAILED —— "OK (skipped=3)" 是**绿的**。
            # 实锤过一次（2026-10-26）：test_job_row_exposes_time_fields 被
            # `if ver is None: skipTest` 静默跳了不知多少轮，它身后藏着的生产 500
            # （GET /api/v1/twin/jobs/ 报 AttributeError）就一直绿着没人知道。
            # 假绿守卫比没有守卫更糟：所以缺席必须响。
            skip_n=$(printf '%s' "$status_line" | grep -oE 'skipped=[0-9]+' | grep -oE '[0-9]+')
            if [ -n "$skip_n" ] && [ "$skip_n" -gt 0 ]; then
                verdict="SKIPPED"
            else
                verdict="PASS"
            fi
        else
            verdict="PASS"
        fi
    else
        # ---- 没通过的路径：原因要分清，因为处置完全不同 ----
        if grep -qE 'ModuleNotFoundError|No module named' "$log" \
           && ! grep -qE '^(ERROR|FAIL): test_' "$log"; then
            # 标签写错了（DJANGO_APPS 手写清单里一个字母打错就会这样）。
            # 单独判一类，是因为处置和"测试挂了"完全不同：不是去改代码，
            # 是去改 tools/test.sh 里那份清单 —— 而这里最容易发生的后果不是报错，
            # 是**那个 app 从此悄悄没进过门禁**（循环照跑、少跑一个、全绿）。
            #
            # ⚠ 后半段否定条件不能删：某个测试**故意**测"import 失败降级"时，
            # 日志里同样有 `No module named`。判据是 Django 渲染错误的方式不同：
            #   · 标签层失败 → `ERROR: nosuchapp (unittest.loader._FailedTest.nosuchapp)`
            #   · 测试内部失败 → `ERROR: test_xxx (app.tests.Class.test_xxx)`
            # 只认"没有 test_ 开头的错误行"，才说明坏在加载、不在用例。
            verdict="MODULE_ERROR"
        elif [ -z "$status_line" ]; then
            # 没有状态行：进程崩了 / 被外面杀了 / 根本没跑到收尾。
            # 这三种都**不能**算通过 —— 我们不知道测了什么。
            verdict="NO_VERDICT"
        else
            verdict="FAIL"
        fi
    fi

    printf '%s\t%s\t%s\t%s\t%s\n' "$label" "$verdict" "${ran:-0}" "$dur" "$rc" >> "$PROGRESS"

    case "$verdict" in
        PASS)
            printf '  ✅ %-16s %4s 条  %5ss\n' "$label" "${ran:-0}" "$dur"
            ;;
        FAIL)
            printf '  ⛔ %-16s %4s 条  %5ss  —— 有失败\n' "$label" "${ran:-0}" "$dur"
            grep -E '^(FAIL|ERROR):' "$log" | head -8 | sed 's/^/       /'
            FAILED_BATCHES="$FAILED_BATCHES $label(FAIL)"
            ;;
        SKIPPED)
            printf '  ⛔ %-16s %4s 条  %5ss  —— 有跳过（skip=%s）\n' "$label" "${ran:-0}" "$dur" "$skip_n"
            FAILED_BATCHES="$FAILED_BATCHES $label(SKIP:$skip_n)"
            ;;
        TIMEOUT)
            printf '  ⛔ %-16s %4s 条  %5ss  —— 超时（>%ss）\n' \
                   "$label" "${ran:-?}" "$dur" "$BATCH_TIMEOUT"
            echo "       先分清两种，处置完全不同："
            echo "       · 真卡住（死锁 / 无限重试）—— 重跑一次仍然超时，是它；"
            echo "       · 机器忙（同一批实测有 1.6 倍波动）—— 用 BATCH_TIMEOUT=900 重跑这批。"
            echo "       别拿超时当「测试挂了」去改断言：那是两条不同的路。"
            FAILED_BATCHES="$FAILED_BATCHES $label(TIMEOUT)"
            ;;
        MODULE_ERROR)
            printf '  ⛔ %-16s %4s 条  %5ss  —— **模块不存在**（批次名写错了）\n' \
                   "$label" "${ran:-?}" "$dur"
            echo "       去改 tools/test.sh 里的 DJANGO_APPS 清单，别去改测试。"
            grep -E 'ModuleNotFoundError|No module named' "$log" | head -3 | sed 's/^/       /'
            FAILED_BATCHES="$FAILED_BATCHES $label(MODULE_ERROR)"
            ;;
        NO_VERDICT)
            printf '  ⛔ %-16s %4s 条  %5ss  —— **没有结论**（无收尾行，rc=%s）\n' \
                   "$label" "${ran:-?}" "$dur" "$rc"
            # 把最后几行贴出来：没有收尾行时，答案通常在崩溃栈的最后几行里。
            tail -8 "$log" | sed 's/^/       /'
            FAILED_BATCHES="$FAILED_BATCHES $label(NO_VERDICT)"
            ;;
    esac
}

# ---------- 0) 清单自检：DJANGO_APPS 必须与 settings.INSTALLED_APPS 的自有 app 一致 ----------
# 为什么这条要跑在测试之前：上面那份清单是**手写**的，而它写错/写漏最可能的
# 后果不是报错，是**某个 app 从此悄悄没进过门禁** —— 循环照跑、少跑一个、
# 最后打一行 ✅。MODULE_ERROR 只能抓住"写了个不存在的名字"，
# 抓不住"漏掉了一个真实存在的 app"（后者连错都没有，就是没跑）。
# 所以做双向比对：
#   · settings 有、清单没有 → 漏了（这个 app 的测试从此不进流水线）
#   · 清单有、settings 没有 → 写错了（MODULE_ERROR 也会抓，这里提前到秒级）
# 只比集合不比顺序：顺序另有含义（模板查找按 INSTALLED_APPS 顺序），
# 但那件事该由 settings 自己的注释守，不归门禁管。
OWN_APPS=$("$PY" -c "
import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()
from django.conf import settings
# 排除第三方与 Django 内置：它们没有本项目的 tests*.py，不需要单独起批。
THIRD_PARTY = ('django.', 'unfold', 'rest_framework', 'corsheaders')
own = [a for a in settings.INSTALLED_APPS if not a.startswith(THIRD_PARTY)]
print(' '.join(own))
" 2>/dev/null)
rc_own=$?
if [ $rc_own -ne 0 ] || [ -z "$OWN_APPS" ]; then
    echo "⛔ 读不到 settings.INSTALLED_APPS 的自有 app 清单（rc=$rc_own）。"
    echo "   清单自检本身失效了，不能当作通过 —— 先修它。"
    exit 1
fi
LIST_MISSING=$(comm -23 <(printf '%s\n' $OWN_APPS | sort) <(printf '%s\n' $DJANGO_APPS | sort))
LIST_EXTRA=$(comm -13 <(printf '%s\n' $OWN_APPS | sort) <(printf '%s\n' $DJANGO_APPS | sort))
if [ -n "$LIST_MISSING" ] || [ -n "$LIST_EXTRA" ]; then
    echo "⛔ tools/test.sh 里的 DJANGO_APPS 清单与 settings.INSTALLED_APPS 不一致："
    [ -n "$LIST_MISSING" ] && echo "   漏掉了（这些 app 的测试不会跑）：$LIST_MISSING"
    [ -n "$LIST_EXTRA" ]   && echo "   多写了（settings 里没有）：$LIST_EXTRA"
    echo "   去改 tools/test.sh 顶部的 DJANGO_APPS，别改 settings。"
    exit 1
fi

# ---------- 0.5) 启动自检（秒级，先跑）----------
# 为什么放在最前面：`config/urls.py` 会一次性导入所有 app 的 views，
# 任何一个 app 里出现 import 级错误（少一个 import、写错模块名、语法错），
# **整个项目起不来**（所有页面 500），而 `manage.py test` 要到"收集用例"阶段
# 才炸 —— 那时已经等了好几分钟。`check` 是秒级，能在等待之前就红。
#
# 为什么**无参数/带模块参数都跑**：import 错误影响的是整个项目，
# 和"我只测 wms"无关 —— 你改的是 wms，崩的可能是别人负责的配置。
#
# 为什么不合并进对账而是直接退出：已经知道后面必然全红，
# 让它跑完只是浪费 7 分钟，而且几千行输出会把这条真正的错因淹掉。
CLOG="$GATE_DIR/check.log"
"$PY" manage.py check > "$CLOG" 2>&1
rc_check=$?
if [ $rc_check -ne 0 ]; then
    tail -30 "$CLOG"
    echo
    echo "⛔ 启动自检失败（manage.py check）：import / 配置级错误。"
    echo "   这一类错误会让**整个项目**起不来，Django 测试必然全红，故直接停下。"
    echo "   完整输出: $CLOG （失败时保留）"
    exit 1
fi

# ---------- 0.6) 自检类判据（只跑 --self-test，**不跑裸体检**）----------
# 判据（team-lead 2026-10-20 定）：
#   **CI 守"我们的代码有没有坏"，不守"客户的数据有没有脏"。**
# `--self-test` 会在事务里造脏数据、验证判据还活着、然后回滚 —— 它红了永远是代码问题
# （守卫没响 / 回滚不干净 / 判据被删），该拦 merge。
# 裸体检红了是**业务事件**（比如新盖一个区还没装机），不该阻断无关改动，
# 否则迟早被人加 `|| true` 彻底废掉。
#
# ⚠ 退出码必须**避开管道**：`cmd | tail` 的 $? 是 tail 的，不是 cmd 的。
ALOG="$GATE_DIR/audit.log"
"$PY" manage.py twin_audit --self-test > "$ALOG" 2>&1
rc_audit=$?
PLANNED=$((PLANNED + 1))
if [ $rc_audit -ne 0 ]; then
    tail -20 "$ALOG"
    echo
    echo "⛔ twin_audit --self-test 失败：这是**判据/回滚**坏了，属代码回归。"
    echo "   完整输出: $ALOG （失败时保留）"
    printf 'twin_audit\tFAIL\t0\t0\t%s\n' "$rc_audit" >> "$PROGRESS"
    FAILED_BATCHES="$FAILED_BATCHES twin_audit(FAIL)"
else
    printf 'twin_audit\tPASS\t0\t0\t0\n' >> "$PROGRESS"
    echo "  ✅ twin_audit --self-test"
fi

# ---------- 1) Django 测试 ----------
# 无参数 = 按 app 分批；带参数 = 照旧只跑指定的（快速迭代通道）。
# 为什么带参数时不逐 app 轮询：用户已经点名了要跑哪些，再拆只是多花 migrate。
if [ $# -gt 0 ]; then
    echo "==== Django 测试（仅指定模块：$*）===="
    PLANNED=$((PLANNED + 1))
    run_batch "custom" django "custom.log" "$PY" manage.py test "$@"
else
    echo "==== Django 测试（按 app 分批，$BATCH_TIMEOUT s/批）===="
    for app in $DJANGO_APPS; do
        PLANNED=$((PLANNED + 1))
        run_batch "$app" django "$app.log" "$PY" manage.py test "$app"
    done
fi

# ---------- 2) 前端 smoke（只在"无参数 = 完整门禁"时跑）----------
# 为什么带参数时不跑：`tools/test.sh wms` 是"我在改后端、要快速反馈"，
# 前端红了会让人以为是自己刚改坏的。要单独跑前端用 `tools/check.sh`。
if [ $# -eq 0 ]; then
    NODE_BIN="${NODE_BIN:-node}"
    if ! command -v "$NODE_BIN" >/dev/null 2>&1; then
        # **不许静默跳过**：跳过等于把这些守卫关掉，而且没人会知道。
        echo "⛔ 找不到 node（$NODE_BIN）—— 前端断言无法运行。"
        echo "   这本身就是要报的失败：装 node，或用 NODE_BIN=<路径> tools/test.sh 指定。"
        exit 1
    fi
    echo "==== 前端 smoke ===="
    PLANNED=$((PLANNED + 1))
    run_batch "smoke" node "smoke.log" "$NODE_BIN" static/smoke.test.js
fi

# ---------- 3) 对账：计划 vs 实际 ----------
# 为什么这一步不能省：上面的循环如果因任何原因提前结束（外部杀进程、
# 某个 app 名写错导致循环体没进、以后有人加 `|| break`），"少跑了几批"
# 这件事在输出里不会自己冒出来 —— 只会看到一条 ✅ 和 0 退出码。
# 对数就是为了让"少跑了"变成一行红字。
RECORDED=$(wc -l < "$PROGRESS" | tr -d ' ')
echo
echo "==== 分批对账 ===="
echo "计划 $PLANNED 批 / 已有结论 $RECORDED 批"

MISSING=""
# 对账基准必须**跟模式走**：带参数时只计划了 twin_audit + custom 两批，
# 若还拿"11 个 app + smoke"去对，会稳定报一堆"没留下结论"——
# 那种永远红的对账比没有对账更糟（人会学会无视它）。
if [ $# -gt 0 ]; then
    EXPECTED="twin_audit custom"
else
    EXPECTED="twin_audit $DJANGO_APPS smoke"
fi
for want in $EXPECTED; do
    # 用 [[:space:]] 而不是字面 tab：progress.tsv 是 tab 分隔，但这里写成
    # tab 会变成"看不见的字符"，以后有人用空格重排这一行就静默失效。
    if ! grep -qE "^${want}[[:space:]]" "$PROGRESS"; then
        MISSING="$MISSING $want"
    fi
done

rc_total=0
if [ -n "$MISSING" ]; then
    echo "⛔ 这些批次没有留下任何结论：$MISSING"
    echo "   「没跑」不等于「通过」—— 它们没写进 progress.tsv，说明根本没收尾。"
    echo "   逐批日志在: $GATE_DIR/"
    rc_total=1
fi
if [ -n "$FAILED_BATCHES" ]; then
    echo "⛔ 不通过的批次：$FAILED_BATCHES"
    echo "   逐批日志在: $GATE_DIR/"
    rc_total=1
fi
if [ "$RECORDED" -ne "$PLANNED" ] && [ $rc_total -eq 0 ]; then
    # 走到这里说明"每批都有结论"但"行数和计划不等" —— 只可能是 EXPECTED
    # 清单与循环用的清单不一致（有人改了一边没改另一边）。这本身是要修的。
    echo "⛔ 结论行数（$RECORDED）与计划批数（$PLANNED）不一致。"
    echo "   EXPECTED 清单和实际循环的清单漂了，先对齐 tools/test.sh 里的两份清单。"
    rc_total=1
fi

if [ $rc_total -eq 0 ]; then
    echo
    echo "✅ 全部通过（$RECORDED 批均有结论${1:+；仅指定模块，未跑前端 smoke}）"
    # 全绿才清理日志：红的时候日志是唯一证据，不能删。
    rm -rf "$GATE_DIR"
else
    echo
    echo "完整日志目录: $GATE_DIR/ （失败时保留）"
fi
exit $rc_total
