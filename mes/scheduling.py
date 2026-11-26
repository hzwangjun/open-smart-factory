"""自动排产求解器（OR-Tools CP-SAT）。

## 这个文件负责什么

把库里的「工单 + 工艺路线 + 工序 + 机台」翻译成一个**车间调度问题**，
交给 CP-SAT 求解，再把解翻译回"哪张工单的哪道工序、在哪台机、几点到几点"。

**它不写任何派工单**。求解结果只返回给调用方（`mes/views.py`）存进
`ScheduleRun(status="preview")`；用户点"应用"才真正改计划。
这是用户明确要求的口径：先预览、再确认。

## 问题类型与为什么选 CP-SAT

本项目是 **Flexible Job Shop（柔性作业车间）**：
  · 每张工单要按工艺路线走若干道工序（有先后顺序 = job shop）
  · 每道工序可以在**同车间的多台机台**里任选一台（= flexible）
  · 目标是最小化交期延误（= total tardiness）

这是 NP-hard 问题，精确解不能靠贪心。CP-SAT 是 Google 的约束规划求解器，
特点是**带时限的最优性**：给定时间（策略里的 `time_limit_sec`），
能做到就证最优，做不到就返回当前最好解并告诉你"这是 FEASIBLE 不是 OPTIMAL"。
这个区分很重要 —— 界面必须能说清"这是最优排法"还是"这是 10 秒内的最好排法"。

## 加工时间口径（最容易搞错的地方）

`ProcessStep` 上有两个字段，语义不同、**不能二选一**：
  · `std_hours`  = 每批的**准备工时**（换型、调机、试模），跟数量无关
  · `std_rate`   = **标准节拍**（件/小时），跟数量成正比
所以一道工序的时长 = `std_hours*60 + plan_qty/std_rate*60` 分钟。

只取其一都会算错：
  · 只用节拍 → 忽略换型，小批量订单被排得过快，现场开机就要 2 小时；
  · 只用工时 → 大单小单一样长，产能完全失真。

⚠ 实测：有 **5 道**工序这两个字段**都是 0**，全部是「制袋」（分布在 5 条不同路线上；
演示库共 64 道工序）。另有 1 道工序 `std_rate=0` 但 `std_hours>0` ——
那道**能排**（只是没有节拍、只有准备工时），不要把它算进"缺工时"清单。
这种工序**不参与排产**，并在结果里明确列出"因缺工时未排"
（`skipped[].reason_code == "missing_std_time"`，见 `collect_jobs`）。
给它一个猜出来的时长会让整张排产看起来正常、实际无法执行 ——
那比"少排一道工序"危险得多。
"""

import logging
import sys
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import (DispatchList, ScheduleObjective, ScheduleRun,
                     SchedulingPolicy, WoStatus)

logger = logging.getLogger(__name__)


# ============================================================
# 求解器依赖：装不上时必须**说出来**，不能变成「服务器内部错误」
# ============================================================
# 2026-10-26 事故：用户点「排产预览」收到"服务器内部错误"，查了半天代码 ——
# 而真实原因只是 **8000 端口那个服务用的解释器里没装 ortools**。
#
# 这个项目**同时存在两套 Python 环境**（见 PROJECT_STATE：
# 用户手工跑 `C:\Python314\python.exe`、agent 跑 `.venv`），
# 装依赖只装了其中一边，功能就在另一边静默失效。
#
# 裸 `from ortools... import` 抛出的 ModuleNotFoundError 会被
# `common/api.py` 的统一兜底吞掉，只回一句"请联系管理员" ——
# **最该给的信息（哪个包没装、装在哪个解释器下）恰好被抹掉了**。
# 所以这里把它翻译成一个带修复指引的领域异常，由视图回 503。
class SolverUnavailable(RuntimeError):
    """排产求解器（OR-Tools）在当前解释器下不可用。

    视图层必须捕获它并回 **503 + 可操作文案**，不要让它继续冒泡成 500：
    这不是"系统出 bug"，是"环境缺件"，两者的处理动作完全不同
    （前者要开发排查，后者一条 pip 命令就好）。
    """


#: 修复指引。刻意带**版本号**：requirements.txt 锁了 ortools==9.15.6755，
#: 不锁版本时 pip 会装最新版，而 absl-py / protobuf 的大版本跳跃
#: 曾经破坏过 ortools 的 python 绑定（requirements 里已写明这个坑）。
SOLVER_INSTALL_HINT = (
    'pip install "ortools==9.15.6755"'
)


def load_cp_model():
    """导入并返回 ``ortools.sat.python.cp_model``，失败时抛 :class:`SolverUnavailable`。

    为什么收成一个函数而不是在两处各写一遍 try/except：
    `mes/views.py::_solver_available()`（体检探针）和 `solve_schedule()`（真正求解）
    必须**用同一套判据**。两处各写一份的后果是"探针说可用、求解却炸"，
    而那正是最难查的一类不一致。
    """
    try:
        from ortools.sat.python import cp_model
    except ImportError as exc:
        # 日志里记**解释器绝对路径** —— 这条信息是本项目排障的关键：
        # 同一个功能在 .venv 下正常、在 C:\Python314 下失效，靠它一眼分辨。
        logger.error(
            "排产求解器不可用：当前解释器 %s 下导入 ortools 失败（%s）。"
            "请在该解释器下执行：%s",
            sys.executable, exc, SOLVER_INSTALL_HINT)
        raise SolverUnavailable(
            f"排产求解器（OR-Tools）未安装，无法排产。"
            f"请在**运行本服务的那个 Python** 下执行：{SOLVER_INSTALL_HINT}"
        ) from exc
    return cp_model

# 排产视界：从现在起往后排多少分钟。
# 为什么要个上限：CP-SAT 的变量都有定义域，不设上界时求解器要搜一个无穷区间。
# 30 天对"未开始的工单"是合理量级（超过一个月还没排的活，本来就该重新评审订单）。
HORIZON_MIN = 30 * 24 * 60

# 每道工序的机台候选上限。
# 制袋车间有 80 台机，一张工单的每道工序都开 80 个可选 interval 会让
# 模型规模爆炸（80 × 工序数 × 工单数）。取前 N 台（排序口径见
# `mes/views.py::_machines_by_workshop` 的 docstring —— 按 code，不按节拍），
# 留 8 台是为了给"前几台被占满"留余地。
#
# ⚠ 这个上限是**静默截断**，别把它当成"已经设计好的"：
#   · 实测 bag 车间 80 台可用机台，只有 8 台进模型 = 10% 产能；
#   · 另外 72 台在模型里**根本不存在**，模型会把那 8 台排满 ——
#     所以排出来的交期只会**偏悲观，不会偏乐观**
#     （"排产说做不完"要打折看，"排产说能做完"是可信的）；
#   · 截断选谁由候选池排序决定（现在按 code），与节拍/负荷无关。
# 偏差**只在节拍不同时**构成：同车间、同机型、同节拍的机台在模型里就是等价的，
# 截掉它们不影响任何数字，排到哪台也不影响结果。
# 「模型看到的比车间少」这件事由 `workshop_ambiguity()` 的
# `capacity_truncated` 字段对外陈述（见下）——之所以要陈述，
# 是因为静默截断会让交期偏悲观而**没有任何地方能解释为什么**。
MAX_MACHINE_CANDIDATES = 8

# ---------- 机台等价性：三个必须跟着结果一起走的字段 ----------
# 一句话理由（**别删**，删了三个月后有人会把 `capacity_truncated` 当噪声清掉）：
#   排产口径从「车间等质」改成「车间 × 机型」之后，**没有节拍数据时机台在模型内是等价的**，
#   等价就轮到编码顺序决定选哪台 —— 界面上看着一样的两台机，现实产能可能差一倍。
MACHINE_DEPENDENT = "machine_dependent"
ARBITRARY_STABLE = "arbitrary_stable"


def machine_assignment_basis():
    """机台分配的依据等级：``machine_dependent`` / ``arbitrary_stable``。

    判据只有一条：**时长模型里有没有 machine 参数**。

      · ``op_minutes(step, plan_qty)`` 现在**没有** machine 参数 → 同一道工序在候选池
        任意一台机上算出来的分钟数完全相同 → CP-SAT 对"选哪台"没有任何偏好，
        求解器只是按变量创建顺序挑一个；固定 seed + 单线程让它**每次都挑同一个**
        → 这就是 ``arbitrary_stable``：分配**没有依据**，只是**每次都一样**。
      · 将来某台机的节拍一旦进入时长（机台级节拍 / 工序×机型技能矩阵），
        这里必须改成 ``machine_dependent``。**改时长模型的人要同时改这里** ——
        改漏了，这个字段就会对外说谎，而字段说谎比没有字段更糟。

    为什么**不用** ``deterministic``：那个词会被读成"分配有依据、且可复现"。
    真实含义是"没有依据、只是每次结果相同"。一字之差，读的人的结论完全相反。
    """
    return ARBITRARY_STABLE


def _pairs(n):
    """n 台机两两配对的组合数（n < 2 时为 0）。"""
    return n * (n - 1) // 2


def _speed(machine):
    """节拍取 float 用于比较：Decimal('6000.00') 与 Decimal('6000') 必须算同一个节拍。"""
    return _dec(getattr(machine, "rated_speed", 0))


def workshop_ambiguity(machines_by_workshop, limit=MAX_MACHINE_CANDIDATES):
    """车间级的「同机型、异节拍」歧义与候选截断事实。

    返回 ``(workshop_ambiguous, capacity_truncated)``：

    ``workshop_ambiguous`` = [{workshop, machine_count, same_pair_ratio}]
        ``same_pair_ratio`` = 同(车间, 机型)但节拍不同的配对数 / 同(车间, 机型)总配对数。
        它衡量"在这个车间里，模型内等价的两台机，现实中是不是真的一样"：
          · 0.0  → 同机型的机台节拍全都一样，模型内的等价与现实的等价一致，无害；
          · > 0  → 有"模型内等价、现实不同"的机台对，排到哪台会真的影响产能。
        **分母为 0（同机型凑不齐一对）时给 ``None``，不给 0.0**：
        0.0 的含义是"观测到没有差异"，而这里真实情况是"**没有观测**"。
        把"未观测"写成 0.0，等于替现场保证了一件我们没看过的事 ——
        这是本仓库反复踩过的那个坑（缺失值伪装成零）。

        ⚠ 未填机型的机台**不进配对统计**：机型未知时谈不上"同机型"，
        把它们算成一个组会把一堆无关机台说成"同型号"。它们会让分母变小甚至为 0
        —— 那正是"未观测"，如实给 None。

        只列 ``ratio is None`` 或 ``ratio > 0`` 的车间；``0.0`` 的车间是**可证的**无害，
        列出来只会让这一栏变成噪声。

    ``capacity_truncated`` = bool
        车间可用机台超过 ``limit``，且**被截掉的机台里存在"与保留机台同机型、节拍不同"**的
        → True。只截掉未标注机型的**不计入**（机型未知，说不了"同机型"）。

        三条边界（写在这里，不是只写在验收文档里）：
        1. 这**不是错误**，是"模型看到的比车间少"的**事实陈述** → 展示成 warning，
           **不许因此拒绝排产**（拒绝等于把"产能偏悲观"升级成"排不出来"）；
        2. 机型不同、或节拍相同的截断**不算偏差**：机型不同说明本来就是不同的机器，
           节拍相同说明模型内等价与现实的等价一致；
        3. 它的存在理由是让交期偏悲观这件事**有地方可查** —— 而不是被当成噪声删掉。
    """
    ambiguous = []
    truncated = False

    for ws, pool in (machines_by_workshop or {}).items():
        pool = list(pool or [])
        if not pool:
            continue

        # ---------- 同机型异节拍配对比例 ----------
        by_type = defaultdict(list)
        for m in pool:
            mtype = (getattr(m, "machine_type", "") or "").strip()
            if mtype:                      # 未填机型不进统计（见 docstring）
                by_type[mtype].append(m)
        total_pairs = sum(_pairs(len(g)) for g in by_type.values())
        same_speed_pairs = 0
        for group in by_type.values():
            speeds = defaultdict(int)
            for m in group:
                speeds[_speed(m)] += 1
            same_speed_pairs += sum(_pairs(c) for c in speeds.values())
        ratio = (None if total_pairs == 0
                 else (total_pairs - same_speed_pairs) / total_pairs)

        if ratio is None or ratio > 0:
            ambiguous.append({
                "workshop": ws,
                "machine_count": len(pool),
                "same_pair_ratio": ratio,
            })

        # ---------- 候选截断 ----------
        if len(pool) > limit:
            kept, dropped = pool[:limit], pool[limit:]
            for d in dropped:
                dtype = (getattr(d, "machine_type", "") or "").strip()
                if not dtype:
                    continue               # 只截未标注机型的不计入
                if any((getattr(k, "machine_type", "") or "").strip() == dtype
                       and _speed(k) != _speed(d) for k in kept):
                    truncated = True
                    break

    return ambiguous, truncated


# ---------- 未排原因的结构化枚举 ----------
# 为什么要有 reason_code，而不是只给一句中文
# ------------------------------------------
# 用户的原话是"看到『已应用』就以为排完了"。原来的 `skipped` 只有一行
# `reason` 中文，前端能显示、但**程序分不清**"缺工时"和"没机台"：
# 想做个"去补工时"的按钮，只能去匹配中文字符串 —— 改一个字就静默失效。
# 所以这里拆成机器可判的码 + 人可读的文案两层。
#
# 加新码的规则：**只允许新增，不允许改语义**。`reason` 是给人看的，可以改措辞；
# `reason_code` 是给程序判的，一旦发出去就得一直代表同一件事。
SKIP_NO_ROUTE = "no_route"                       # 没有工艺路线 / 路线里没工序
SKIP_MISSING_STD_TIME = "missing_std_time"       # 工序缺标准工时与节拍
SKIP_NO_MACHINE_IN_WORKSHOP = "no_machine_in_workshop"   # 车间没有可用机台

#: reason_code -> 人话标签（汇总文案用）
SKIP_REASON_LABEL = {
    SKIP_NO_ROUTE: "没有工艺路线",
    SKIP_MISSING_STD_TIME: "缺标准工时",
    SKIP_NO_MACHINE_IN_WORKSHOP: "车间没有可用机台",
}


def _skip(wo, code, reason, step_name=""):
    """统一的 skipped 条目形状。

    四件东西缺一不可：
      · ``wo_no``     —— 是哪张工单（前端/对账都靠它）
      · ``reason_code`` —— 机器可判的原因枚举
      · ``reason``    —— 人可读的完整文案（前端弹窗原样显示）
      · ``step_name`` —— 卡在哪道工序（没有工序级归因时为空串）
    后加的字段一律**追加**在后面，不改 `wo_no` / `reason` 的位置与含义：
    前端 `templates/app/base.html` 的未排清单就是读这两个键拼文案的。
    """
    return {"wo_no": wo.wo_no, "reason_code": code,
            "step_name": step_name or "", "reason": reason}


def summarize_skipped(skipped):
    """把 skipped 聚成一句人话：「3 张工单未参与排产：缺「制袋」标准工时（3 张）」。

    为什么要单独一个汇总字段：逐条列出来在 20 张单的时候没人看，
    而"排产跑完了"和"排产跑完了但少排了 3 张"在界面上长得一样 ——
    这正是本次缺陷里"看到已应用就以为排完了"的成因。
    """
    if not skipped:
        return ""
    groups = defaultdict(int)
    for s in skipped:
        groups[(s.get("reason_code") or "", s.get("step_name") or "")] += 1
    parts = []
    for (code, step), n in sorted(groups.items(),
                                  key=lambda kv: (-kv[1], kv[0])):
        label = SKIP_REASON_LABEL.get(code, "其它原因")
        # 卡在某道工序上时把工序名带上：只说"缺工时"，用户还得自己去找是哪道
        if step:
            label = (f"缺「{step}」标准工时" if code == SKIP_MISSING_STD_TIME
                     else f"「{step}」{label}")
        parts.append(f"{label}（{n} 张）")
    return f"{len(skipped)} 张工单未参与排产：" + "、".join(parts)


def _dec(v):
    """Decimal / None -> float（建模里一律用 float 分钟）。"""
    if v is None:
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def op_minutes(step, plan_qty):
    """一道工序的加工时长（分钟）。口径见文件头。

    返回 0 表示"缺少工时可排" —— 调用方负责把它排除并报告，
    不要在这里编一个默认值。
    """
    qty = _dec(plan_qty)
    setup = _dec(step.std_hours) * 60.0          # 每批准备
    rate = _dec(step.std_rate)                    # 件/小时
    run = (qty / rate * 60.0) if rate > 0 else 0.0
    total = setup + run
    if total <= 0:
        return 0
    # 至少 1 分钟：CP-SAT 的 interval 允许时长为 0，但 0 时长的任务
    # 会在甘特图上变成一条看不见的线，而且"瞬时完成"在车间不存在。
    return max(1, int(round(total)))


def collect_jobs(workorders, machines_by_workshop):
    """把工单展开成 [(workorder, step, minutes, [候选机台...])]。

    全部在内存里算完再建模：建模过程中再去查库会变成 N+1，
    而且 CP-SAT 的构建阶段本来就不该碰 IO。

    ``skipped`` 的每一条都是 `_skip()` 造的四字段结构
    （wo_no / reason_code / step_name / reason）。**不要**在这里只追加一句
    中文就完事 —— 缺工时那一条必须是 `missing_std_time`，否则"排产少排了 3 张"
    在程序里就无法与"没有工艺路线"区分开（见 SKIP_* 的注释）。
    """
    jobs, skipped = [], []
    for wo in workorders:
        steps = list(wo.route.steps.order_by("seq")) if wo.route_id else []
        if not steps:
            skipped.append(_skip(wo, SKIP_NO_ROUTE, "没有工艺路线或工序"))
            continue
        ops = []
        bad = None
        for st in steps:
            minutes = op_minutes(st, wo.plan_qty)
            if minutes <= 0:
                bad = _skip(wo, SKIP_MISSING_STD_TIME,
                            f"工序「{st.name}」缺标准工时/节拍", st.name)
                break
            cands = machines_by_workshop.get(st.workshop or wo.workshop, [])
            if not cands:
                bad = _skip(
                    wo, SKIP_NO_MACHINE_IN_WORKSHOP,
                    f"工序「{st.name}」所属车间（{st.workshop or '未指定'}）"
                    f"没有可用机台", st.name)
                break
            ops.append({
                "step": st,
                "minutes": minutes,
                "machines": cands[:MAX_MACHINE_CANDIDATES],
            })
        if bad:
            skipped.append(bad)
            continue
        jobs.append({"wo": wo, "ops": ops})
    return jobs, skipped


def solve_schedule(*, policy, workorders, machines_by_workshop,
                   release_min=0, horizon=HORIZON_MIN):
    """建模并求解。返回 dict（不落库、不碰派工单）。

    返回：
        {"rows": [...], "objective": "total_tardiness", "value": 1234.0,
         "status": "OPTIMAL"|"FEASIBLE"|"INFEASIBLE"|"MODEL_INVALID",
         "solve_ms": 812, "wo_count": 24, "op_count": 71,
         "skipped": [...], "skipped_summary": "...", "note": "",
         "machine_assignment_basis": "arbitrary_stable",
         "workshop_ambiguous": [{workshop, machine_count, same_pair_ratio}],
         "capacity_truncated": False}

    后三个是**机台等价性**字段（口径见 `machine_assignment_basis()` 与
    `workshop_ambiguity()` 的 docstring）。它们每一条 return 分支都带 ——
    包括"没排出解"那条，因为那正是最需要解释"为什么"的时刻。

    rows 的每一项：
        {wo_id, wo_no, step_seq, step_name, machine_id, machine_code,
         workshop, start, end, minutes}
        start/end 是**相对 now 的分钟偏移**（不是绝对时间）——
        绝对时间留到展示/应用时再换算，避免"求解用了 10 秒，
        整张表的时间基准漂了 10 秒"这种小偏差累积。

    可能抛 :class:`SolverUnavailable`（当前解释器没装 ortools）——
    调用方要接住它并回可操作的提示，别让它变成笼统的 500。
    """
    cp_model = load_cp_model()

    # 机台等价性的三个字段：一次算好，**所有** return 分支都带上。
    # 为什么不放在每个 return 里现算：漏掉一个分支就等于"有时候不说实话"，
    # 而漏的往往是"没排出解"那条分支 —— 恰恰是最需要解释的时候。
    ambiguous, truncated = workshop_ambiguity(machines_by_workshop)
    equiv = {
        "machine_assignment_basis": machine_assignment_basis(),
        "workshop_ambiguous": ambiguous,
        "capacity_truncated": truncated,
    }

    jobs, skipped = collect_jobs(workorders, machines_by_workshop)
    if not jobs:
        summary = summarize_skipped(skipped)
        return {
            **equiv,
            "rows": [], "objective": policy.objective, "value": 0.0,
            "status": "INFEASIBLE", "solve_ms": 0, "wo_count": 0,
            "op_count": 0, "skipped": skipped,
            "skipped_summary": summary,
            # note 里带上**具体归因**，不写"全部缺工艺路线/工时/机台"这种三选一的
            # 排比句：三种原因的补数动作完全不同（补路线 / 补工时 / 配机台），
            # 而它进的是排产记录列表 —— 用户扫一眼就该知道该去补什么。
            "note": f"没有可排的工单 —— {summary}" if summary
                    else "没有可排的工单（没有待排对象）",
        }

    from .route_signature import route_signature
    route_signatures = {
        job['wo'].id: route_signature([op['step'] for op in job['ops']])
        for job in jobs
    }
    model = cp_model.CpModel()

    # 机台上的 interval 列表：同一台机同一时刻只能做一件事
    machine_ivs = defaultdict(list)
    # 每张工单的最后完工时刻（用于交期类目标）
    job_end = {}
    # 记下每个 (op, machine) 的解码信息
    op_vars = []          # [{wo, step, minutes, choices:[(idx, lit, s, e, m)]}]

    for job in jobs:
        wo = job["wo"]
        prev_end = None
        for op_i, op in enumerate(job["ops"]):
            st = op["step"]
            dur = op["minutes"]
            choices = []
            for m_idx, machine in enumerate(op["machines"]):
                suf = f"_{wo.id}_{op_i}_{m_idx}"
                s = model.NewIntVar(0, horizon, "s" + suf)
                e = model.NewIntVar(0, horizon, "e" + suf)
                lit = model.NewBoolVar("x" + suf)
                # 从 release 起算（已经开工的工单不该被排到过去）
                model.Add(s >= release_min).OnlyEnforceIf(lit)
                iv = model.NewOptionalIntervalVar(
                    s, dur, e, lit, "iv" + suf)
                machine_ivs[machine.id].append(iv)
                choices.append({"lit": lit, "s": s, "e": e,
                                "machine": machine})
            # 每道工序**恰好**选一台机（不能一台都不选，也不能选两台）
            model.AddExactlyOne([c["lit"] for c in choices])

            # 工序级 start/end：由选中的那台决定
            op_s = model.NewIntVar(0, horizon, f"ops_{wo.id}_{op_i}")
            op_e = model.NewIntVar(0, horizon, f"ope_{wo.id}_{op_i}")
            for c in choices:
                model.Add(op_s == c["s"]).OnlyEnforceIf(c["lit"])
                model.Add(op_e == c["e"]).OnlyEnforceIf(c["lit"])

            # 工艺顺序：上一道做完才能开始下一道
            if prev_end is not None:
                model.Add(op_s >= prev_end)
            prev_end = op_e
            op_vars.append({"wo": wo, "step": st, "minutes": dur,
                            "start": op_s, "end": op_e, "choices": choices})
        job_end[wo.id] = prev_end

    # 一台机同一时刻只能做一件事
    for m_id, ivs in machine_ivs.items():
        if len(ivs) > 1:
            model.AddNoOverlap(ivs)

    # ---------- 目标函数 ----------
    # 交期用**分钟偏移**：从 now 到 delivery_date 当天 23:59 的分钟数。
    # 用 23:59 而不是 00:00：交期是"那天交"，当天做完不算迟。
    now = timezone.localtime()
    due_min = {}
    for job in jobs:
        wo = job["wo"]
        due = getattr(wo.sales_order, "delivery_date", None)
        if not due:
            continue
        end_of_day = timezone.make_aware(
            timezone.datetime(due.year, due.month, due.day, 23, 59))
        due_min[wo.id] = max(0, int((end_of_day - now).total_seconds() // 60))

    obj = policy.objective
    if obj == ScheduleObjective.MAKESPAN:
        makespan = model.NewIntVar(0, horizon, "makespan")
        for end in job_end.values():
            model.Add(makespan >= end)
        model.Minimize(makespan)
        value_var = makespan

    elif obj == ScheduleObjective.TOTAL_TARDINESS:
        tards = []
        for wo_id, end in job_end.items():
            if wo_id not in due_min:
                continue          # 没交期的单不参与拖期（不编一个假交期）
            t = model.NewIntVar(0, horizon, f"tard_{wo_id}")
            model.Add(t >= end - due_min[wo_id])
            model.Add(t >= 0)
            tards.append(t)
        total = model.NewIntVar(0, horizon * 100, "total_tard")
        model.Add(total == sum(tards) if tards else 0)
        model.Minimize(total)
        value_var = total

    elif obj == ScheduleObjective.NUM_TARDY:
        lates = []
        for wo_id, end in job_end.items():
            if wo_id not in due_min:
                continue
            late = model.NewBoolVar(f"late_{wo_id}")
            model.Add(end > due_min[wo_id]).OnlyEnforceIf(late)
            model.Add(end <= due_min[wo_id]).OnlyEnforceIf(late.Not())
            lates.append(late)
        cnt = model.NewIntVar(0, len(lates) + 1, "n_tardy")
        model.Add(cnt == sum(lates) if lates else 0)
        model.Minimize(cnt)
        value_var = cnt

    elif obj == ScheduleObjective.MAX_TARDINESS:
        tards = []
        for wo_id, end in job_end.items():
            if wo_id not in due_min:
                continue
            t = model.NewIntVar(0, horizon, f"mt_{wo_id}")
            model.Add(t >= end - due_min[wo_id])
            model.Add(t >= 0)
            tards.append(t)
        mx = model.NewIntVar(0, horizon, "max_tard")
        if tards:
            for t in tards:
                model.Add(mx >= t)
        else:
            model.Add(mx == 0)
        model.Minimize(mx)
        value_var = mx

    else:  # TOTAL_FLOW_TIME
        flows = []
        for wo_id, end in job_end.items():
            f = model.NewIntVar(0, horizon, f"flow_{wo_id}")
            model.Add(f == end - release_min)
            flows.append(f)
        total = model.NewIntVar(0, horizon * 100, "total_flow")
        model.Add(total == sum(flows))
        model.Minimize(total)
        value_var = total

    # ---------- 求解 ----------
    # 单线程 + 固定随机种子：同样的输入必须得到同样的排产结果。
    # 多线程会让每次求解结果不同 —— 而排产是"要跟现场对账"的东西，
    # 两次跑出两个答案会让人无法信任（也导致测试不可重放）。
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(policy.time_limit_sec or 10)
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 42

    status_code = solver.Solve(model)
    status = solver.StatusName(status_code)
    solve_ms = int((solver.WallTime() or 0) * 1000)

    if status not in ("OPTIMAL", "FEASIBLE"):
        return {
            **equiv,
            "rows": [], "objective": obj, "value": 0.0, "status": status,
            "solve_ms": solve_ms, "wo_count": len(jobs),
            "op_count": len(op_vars), "skipped": skipped,
            "skipped_summary": summarize_skipped(skipped),
            "note": f"求解未得到可行解（{status}）。"
                    f"常见原因：交期早于现在、或某车间的机台全被占满。",
        }

    # ---------- 解码 ----------
    rows = []
    for item in op_vars:
        chosen = None
        for c in item["choices"]:
            # 用求解器里的布尔值取"选了哪台"
            if solver.Value(c["lit"]) == 1:
                chosen = c
                break
        if chosen is None:
            continue          # 理论上不会发生（AddExactlyOne 保证了）
        rows.append({
            "wo_id": item["wo"].id,
            "wo_no": item["wo"].wo_no,
            "step_seq": item["step"].seq,
            "step_name": item["step"].name,
            "route_signature": route_signatures[item["wo"].id],
            "machine_id": chosen["machine"].id,
            "machine_code": chosen["machine"].code,
            # 机台状态（运行/待机）随结果一起下发（2026-10-19）：
            # 候选机台只从 running/standby 里取，所以这里必然是这两种之一 ——
            # 把"用的是一个状态正常的机台"这件事显示出来，
            # 用户才不用凭信任接受排产结果。
            "machine_status": chosen["machine"].status,
            "machine_status_display": chosen["machine"].get_status_display(),
            "workshop": item["step"].workshop or "",
            "start": int(solver.Value(item["start"])) - release_min,
            "end": int(solver.Value(item["end"])) - release_min,
            "minutes": item["minutes"],
        })
    rows.sort(key=lambda r: (r["wo_no"], r["step_seq"]))

    return {
        **equiv,
        "rows": rows,
        "objective": obj,
        "value": float(solver.Value(value_var)) if value_var is not None else 0.0,
        "status": status,
        "solve_ms": solve_ms,
        "wo_count": len(jobs),
        "op_count": len(rows),
        "skipped": skipped,
        "skipped_summary": summarize_skipped(skipped),
        "note": "",
    }


def run_preview(*, policy, workorders, machines_by_workshop, operator="",
                equivalence_extra=None):
    """求解并**只存预览记录**，返回 ScheduleRun（status=preview）。

    ``note`` 用 `summarize_skipped()` 的汇总（"3 张工单未参与排产：缺「制袋」标准工时"）
    而不是原来的"逐张列 reason"：
      · 原来的写法在 14 张单的时候是一大坨，概览列表里根本读不完；
      · 汇总保留了**全部**归因（按原因 + 工序分组计数），只是去掉了重复的工单号；
      · 逐张明细本来就在响应的 `skipped` 里，一条不少。

    ``equivalence_extra``：由**调用方**（`mes/views.py`）算好、随快照一起落库的
    机台等价性字段（当前是 `machine_type_polluted` + `workshop_majority`）。
    为什么由调用方给：这两项依赖"候选池是怎么过滤出来的"，而过滤发生在 views 里 ——
    在这里重算一遍等于让同一件事有两个实现，两边一旦分叉，快照就会与响应不一致。
    """
    t0 = timezone.now()
    res = solve_schedule(policy=policy, workorders=workorders,
                         machines_by_workshop=machines_by_workshop)
    equivalence = {
        "machine_assignment_basis": res["machine_assignment_basis"],
        "workshop_ambiguous": res["workshop_ambiguous"],
        "capacity_truncated": res["capacity_truncated"],
    }
    if equivalence_extra:
        equivalence.update(equivalence_extra)
    run = ScheduleRun.objects.create(
        policy=policy,
        status="preview",
        objective=res["objective"],
        objective_value=res["value"],
        solver_status=res["status"],
        solve_ms=res["solve_ms"],
        wo_count=res["wo_count"],
        op_count=res["op_count"],
        result=res["rows"],
        # 机台等价性**随快照落库**（不是只在响应里给）：主数据事后补了节拍、
        # 换了机型，重算就会给出另一个答案。三个月后翻这条 run 问
        # "当时为什么排到这台机"，只能靠这份快照，不能靠现在重算。
        equivalence=equivalence,
        note=res["note"] or res["skipped_summary"],
        created_by=operator,
    )
    # 也回填进 res：调用方要保证"响应里的值 == 落库的值"，
    # 各拼一份是两者不一致的经典来源。
    res["equivalence"] = equivalence
    logger.info("排产预览 #%s 策略=%s 目标=%s 值=%s 状态=%s 耗时=%sms",
                run.pk, policy.name, res["objective"], res["value"],
                res["status"], res["solve_ms"])
    return run, res
