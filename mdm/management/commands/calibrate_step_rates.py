"""按实测流水标定工序节拍（`ProcessStep.std_rate`，件/小时）。

## 为什么需要它

时长公式（`mes/scheduling.py`）是：

    工序时长 = std_hours × 60（每批准备） + plan_qty / std_rate × 60（运行）

演示库有 **5 道「制袋」工序 std_rate 与 std_hours 都是 0**（5 条路线各一道），
于是这几道工序排不出时长，相关工单整单被 `excluded`（原因 `missing_std_time`）。
产能也只能算到"机时"，换算不到"件"。

## 口径（三条，都为了不产出假数）

1. **只用实测**：单条派工单的实测节拍 = `done_qty ÷ (实际时长 - 准备工时)`。
   准备工时取该工序已有的 `std_hours`；它为 0 时按 0 处理**并在输出里标注**——
   那意味着算出来的节拍被准备时间摊薄，小批量会偏慢。
2. **中位数，不用平均**：一条异常单（中途停机、返工）能把平均值拉偏几十个点，
   而中位数不受影响。同时打印 P10~P90，让人看出波动有多大。
3. **样本不足就不写**：默认门槛 5 条。不够就只报"还差几条"，**不猜一个数填进去** ——
   一个编出来的节拍会让排产给出一个看起来精确的工期，比排不出来更糟。

## ⚠ 演示数据不能用来标定

`seed_sim_demo` 的时长是按**理论节拍表正推**的，拿它标定等于用答案验证答案。
所以默认排除 `WO-SIM-` 前缀；`--source demo` 只是为了**验算法**，**强制不写库**。

用法：
    python manage.py calibrate_step_rates                  # 只读，看缺哪几道、差多少样本
    python manage.py calibrate_step_rates --apply          # 达标才写
    python manage.py calibrate_step_rates --source demo    # 用演示数据验算法（不写库）

    # 现场抽样：秒表测 3 台 × 20 分钟 × 3 个班，回填 CSV（表头见下），再标定
    python manage.py calibrate_step_rates --csv samples.csv --apply

CSV 表头（必须四个字段）：
    step_id, qty, minutes, machine_code
    step_id      工序主键（也可写 route_code#seq，如 PR-P-LT-001#4）
    qty          这批的完成量（件）
    minutes      这批的实际加工时长（分钟，人工计时）
    machine_code 机台编号（留空也行，写上是方便回溯是哪台机测的）

为什么给 CSV 而不是让人在后台手填 std_rate：
台账改数字没有**样本**，事后无法复核这个节拍是怎么来的；
CSV 保留了每条观测，中位数与 P10~P90 都能重算 —— 这是"可重放"的最低要求。
"""

import csv
from collections import defaultdict
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.utils import timezone

from mdm.models import ProcessStep
from mes.models import DispatchList

SIM_PREFIX = "WO-SIM-"


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    mid = n // 2
    return xs[mid] if n % 2 else (xs[mid - 1] + xs[mid]) / 2.0


def _percentile(xs, p):
    """线性插值分位数（P10/P90 用）。样本少于 2 条时返回该值本身。"""
    xs = sorted(xs)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    pos = (len(xs) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


class Command(BaseCommand):
    help = "按实测流水标定工序节拍 std_rate（件/小时）；样本不足只报告不写入"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真正写库（默认只读）")
        parser.add_argument("--min-samples", type=int, default=5,
                            help="每道工序至少几条有效样本才允许标定（默认 5）")
        parser.add_argument("--min-duration-sec", type=int, default=60,
                            help="单条派工单时长下限（秒），低于此视为造数/异常（默认 60）")
        parser.add_argument("--source", choices=["measured", "demo"], default="measured",
                            help="measured=真实流水（默认）；demo=演示数据，仅验算法且不写库")
        parser.add_argument("--all-steps", action="store_true",
                            help="也评估已有节拍的工序（默认只处理 std_rate=0 的）")
        parser.add_argument("--csv", dest="csv_path", default="",
                            help="现场抽样 CSV（step_id/route_code#seq, qty, minutes[, machine_code]）")

    def handle(self, *args, **opts):
        apply_ = opts["apply"]
        min_n = opts["min_samples"]
        min_sec = opts["min_duration_sec"]
        source = opts["source"]

        if source == "demo" and apply_:
            self.stderr.write(self.style.ERROR(
                "演示数据只能验算法，不能写库（那是用生成的答案验证假设）"))
            return

        qs = DispatchList.objects.filter(
            actual_start__isnull=False, actual_end__isnull=False, done_qty__gt=0)
        if source == "demo":
            qs = qs.filter(work_order__wo_no__startswith=SIM_PREFIX)
        else:
            qs = qs.exclude(work_order__wo_no__startswith=SIM_PREFIX)

        buckets = defaultdict(list)      # step_id -> [(qty, minutes)]
        skipped_short = 0
        for step_id, qty, a, b in qs.values_list("step_id", "done_qty",
                                                 "actual_start", "actual_end"):
            if step_id is None:
                continue
            minutes = (b - a).total_seconds() / 60.0
            if minutes * 60 < min_sec:
                skipped_short += 1
                continue
            buckets[step_id].append((float(qty), minutes))

        # ---- 现场抽样 CSV（人工计时）----
        manual_rows = 0
        if opts["csv_path"]:
            manual_rows = self._load_csv(opts["csv_path"], buckets)

        targets = ProcessStep.objects.all() if opts["all_steps"] else \
            ProcessStep.objects.filter(std_rate__lt=0.01)
        targets = list(targets.order_by("route__code", "seq"))

        src_label = {"demo": "演示数据（不写库）", "measured": "真实流水"}[source]
        if manual_rows:
            src_label += f" + 现场抽样 CSV {manual_rows} 条"
        self.stdout.write(f"来源={src_label}  "
                          f"门槛=每工序 ≥{min_n} 条  有效时长下限={min_sec}s  "
                          f"因时长过短跳过 {skipped_short} 条\n")
        head = f"{'工序':<26}{'车间':<10}{'样本':>5}{'中位(件/h)':>12}{'P10~P90':>16}{'现节拍':>9}{'状态':>10}"
        self.stdout.write(head)
        self.stdout.write("-" * len(head))

        writable = []
        for st in targets:
            rows = buckets.get(st.id, [])
            # 准备工时：已有则扣掉，没有就按 0（并标注，避免让人以为已含准备）
            setup_min = float(st.std_hours) * 60.0
            rates = []
            diluted = False
            for qty, minutes in rows:
                run_min = minutes - setup_min
                if run_min <= 0:
                    diluted = True
                    continue
                rates.append(qty / (run_min / 60.0))
            n = len(rates)
            med = _median(rates)
            p10, p90 = _percentile(rates, 0.10), _percentile(rates, 0.90)
            label = f"{st.route.code} #{st.seq} {st.name}"
            if n < min_n or med is None:
                status = f"缺样本({n}/{min_n})"
                p10s = p90s = "-"
                meds = "-"
            else:
                meds = f"{med:.2f}"
                p10s, p90s = f"{p10:.2f}", f"{p90:.2f}"
                status = "可标定"
                writable.append((st, med))
            self.stdout.write(
                f"{label:<26}{st.workshop or '-':<10}{n:>5}{meds:>12}"
                f"{(p10s + '~' + p90s):>16}{float(st.std_rate):>9.2f}{status:>10}"
                + ("  ⚠准备工时未标定(按0计)" if diluted or (st.std_hours == 0 and n) else ""))

        if not writable:
            self.stdout.write(self.style.WARNING(
                "\n没有可标定的工序 —— 缺口是**现场抽样**，不是算法。"
                f"每道工序需要 ≥{min_n} 条有效派工记录（时长≥{min_sec}s、有完成量）。"))
            return

        self.stdout.write(f"\n可标定 {len(writable)} 道：")
        for st, med in writable:
            self.stdout.write(f"  {st.route.code} #{st.seq} {st.name}: "
                              f"std_rate {float(st.std_rate):.2f} → {med:.2f} 件/h")

        if not apply_:
            self.stdout.write(self.style.WARNING(
                "\n以上为**只读报告**，未写库。确认后加 --apply。"))
            return

        now = timezone.now()
        for st, med in writable:
            old = st.std_rate
            st.std_rate = Decimal(f"{med:.2f}")
            # 审计留痕：谁在什么时候把节拍从多少改到多少，事后要能追——
            # 节拍直接决定工期，改一次就可能让排产结论翻转。
            note = (f"节拍标定 {now:%Y-%m-%d}：{float(old):.2f}→{st.std_rate} 件/h"
                    f"（实测中位数，n≥{min_n}）")
            st.remark = (f"{st.remark} | {note}" if st.remark else note)[:256]
            st.save(update_fields=["std_rate", "remark"])
        self.stdout.write(self.style.SUCCESS(f"已写入 {len(writable)} 道工序的 std_rate"))

    # ---------------- 内部 ----------------
    def _load_csv(self, path, buckets):
        """读现场抽样 CSV，解析成 step_id -> [(qty, minutes)]。

        支持两种 step 写法：主键（数字）或 `route_code#seq`（人读友好，如 PR-P-LT-001#4）。
        解析不了的**直接报错退出**，不做"跳过坏行继续"——
        坏行被静默跳过时，样本数会少于你以为的，而中位数照样算得出来，
        于是没人会发现少了几条（这类"静默少数"是本项目反复在治的病）。
        """
        import os
        if not os.path.exists(path):
            self.stderr.write(self.style.ERROR(f"CSV 不存在：{path}"))
            raise SystemExit(2)
        loaded = 0
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for lineno, row in enumerate(csv.DictReader(fh), start=2):
                raw = (row.get("step_id") or "").strip()
                if not raw:
                    self.stderr.write(self.style.ERROR(f"第 {lineno} 行缺 step_id"))
                    raise SystemExit(2)
                st = None
                if "#" in raw:
                    route_code, seq = raw.split("#", 1)
                    st = ProcessStep.objects.filter(
                        route__code=route_code.strip(), seq=int(seq)).first()
                else:
                    st = ProcessStep.objects.filter(pk=int(raw)).first()
                if st is None:
                    self.stderr.write(self.style.ERROR(
                        f"第 {lineno} 行找不到工序：{raw}"))
                    raise SystemExit(2)
                try:
                    qty = float(row.get("qty") or 0)
                    minutes = float(row.get("minutes") or 0)
                except ValueError:
                    self.stderr.write(self.style.ERROR(
                        f"第 {lineno} 行 qty/minutes 不是数字"))
                    raise SystemExit(2)
                if qty <= 0 or minutes <= 0:
                    self.stderr.write(self.style.ERROR(
                        f"第 {lineno} 行 qty/minutes 必须大于 0"))
                    raise SystemExit(2)
                buckets[st.id].append((qty, minutes))
                loaded += 1
        return loaded
