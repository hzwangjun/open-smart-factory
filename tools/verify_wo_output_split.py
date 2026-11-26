"""末道产出（`counts_for_wo_output`）拆分校验 —— **只读、只打印、不写库**。

## 为什么要有这个脚本

同一个数（末道 41 条的拆分）在 2026-11-18 一天内出过四个版本：41 / 29 / 25 / 324 / 232。
四次都不是算错，而是**没先说清按哪个字段数** —— 这套库里"工序"有两个字段：

  · A = 派工单的工序（`dispatch.step`）            ← **业务归属以此为准**
  · B = 报工自带的工序名（`ReportRecord.step_name`） ← 冗余副本，实测 12/41 为空

光在文档里写"以本表为准"挡不住下一次争论，跑一次就行。

## 输出约定（改脚本前先读）

1. 每一行**同时给条数与良品** —— 只给条数就会出现"29 还是 35"这种歧义；
2. A / B 两套口径**并排打印**，并打印两者不一致的行（就是那 12 条）；
3. **只读**：本脚本只做 SELECT，不 update / 不 delete / 不写快照。

用法：
    .venv/Scripts/python.exe tools/verify_wo_output_split.py
"""

import collections
import os
import sys

import django

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()

from django.db.models import Sum  # noqa: E402

from mdm.models import ProcessStep  # noqa: E402
from mes.models import ReportRecord, WorkOrder  # noqa: E402
from mes.services import counts_for_wo_output  # noqa: E402


def _context():
    """一次取回判定所需的三张映射，避免循环里查库。"""
    last_step = {}
    for s in sorted(ProcessStep.objects.values("id", "route_id", "seq"),
                    key=lambda x: (x["route_id"], -x["seq"])):
        last_step.setdefault(s["route_id"], s["id"])
    route_of = dict(WorkOrder.objects.values_list("id", "route_id"))
    step_name_of = dict(ProcessStep.objects.values_list("id", "name"))
    return last_step, route_of, step_name_of


def _last_step_rows():
    last_step, route_of, step_name_of = _context()
    rows = list(ReportRecord.objects.values(
        "work_order_id", "work_order__wo_no", "dispatch_id",
        "dispatch__step_id", "step_name", "qty", "good_qty", "scrap_qty"))
    out = [r for r in rows
           if counts_for_wo_output(last_step.get(route_of.get(r["work_order_id"])),
                                   r["dispatch__step_id"],
                                   bool(r["dispatch_id"]))]
    return out, step_name_of


def _group(rows, key):
    count, good = collections.Counter(), collections.defaultdict(float)
    for r in rows:
        k = key(r)
        count[k] += 1
        good[k] += float(r["good_qty"] or 0)
    return count, good


def main():
    out, step_name_of = _last_step_rows()
    total_good = sum(float(r["good_qty"] or 0) for r in out)
    total_scrap = sum(float(r["scrap_qty"] or 0) for r in out)

    print("末道条数 = %d   良品合计 = %.2f   报废合计 = %.2f\n"
          % (len(out), total_good, total_scrap))

    print("=== A. 按派工单的工序（dispatch.step，业务归属以此为准）===")
    cA, gA = _group(out, lambda r: step_name_of.get(r["dispatch__step_id"], "(无工序)"))
    for k, v in cA.most_common():
        print("  %-16s 条数=%2d  良品=%10.2f" % (k, v, gA[k]))

    print("\n=== B. 按报工自带的工序名（step_name，冗余副本）===")
    cB, gB = _group(out, lambda r: r["step_name"] or "(空串)")
    for k, v in cB.most_common():
        print("  %-16s 条数=%2d  良品=%10.2f" % (k, v, gB[k]))

    print("\n=== 两个字段不一致的行（归 A 后这些不是‘未归属’，是‘副本没填’）===")
    diff = [r for r in out
            if step_name_of.get(r["dispatch__step_id"], "(无工序)") != (r["step_name"] or "(空串)")]
    for r in diff:
        print("  %-28s 派工工序=%-12s 副本=%-8s 良品=%8.2f"
              % (r["work_order__wo_no"],
                 step_name_of.get(r["dispatch__step_id"], "(无工序)"),
                 r["step_name"] or "(空串)",
                 float(r["good_qty"] or 0)))
    print("  合计 %d 条 / 良品 %.2f" % (len(diff), sum(float(r["good_qty"] or 0) for r in diff)))

    print("\n=== 校验（两个口径的条数必须都等于末道总条数）===")
    print("  末道总条数 = %d" % len(out))
    print("  A 合计条数 = %d  %s" % (sum(cA.values()), "OK" if sum(cA.values()) == len(out) else "不一致"))
    print("  B 合计条数 = %d  %s" % (sum(cB.values()), "OK" if sum(cB.values()) == len(out) else "不一致"))


if __name__ == "__main__":
    main()
