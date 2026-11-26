"""按工艺路线重建派工单（幂等数据操作，不是迁移）。

现状（2026-10-18 实测）：41 张工单里 24 张 `route` 为空、75 张派工单里 70 张
`step` 为空 —— 全是早先手工/seed 造的数据。代码已经能"转单即按工序派工"，
但库里是旧数据，所以界面上看不出效果。这个命令把旧数据对齐到新口径。

三步，每步都可重跑：

1. **回填工单的路线**：`route` 为空的工单，取该产品**唯一的那条启用路线**填上。
   （实测这 24 张的产品 100% 都有且只有一条启用路线，所以**不需要新建路线** ——
   新建会造出第二条同产品路线，自动派工按 `code` 取第一条，从此两边不一致。）

2. **删掉没有任何引用的历史派工单**：删前把原值导出成 JSON。
   有引用的一律保留 —— 报工是 PROTECT 外键（删不掉），领料单是**字符串**
   `source_no`（删得掉，但领料就找不到派工单了，追溯断链）。

3. **按工序补齐**：每道工序一张派工单。已经有派工单能对上工序的（`step` 已填，
   或该工单路线里**同车间只有一道工序**）就**复用**它、把 `step` 补上，
   不重复造行；对不上的旧行**保留并报告**，绝不为了凑数把有领料追溯的行删掉。

> 派工单模型上**没有 `seq` 字段**：工序顺序由 `step.seq` 决定，不需要加列。
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import ProcessRoute
from mes.models import DispatchList, ReportRecord, WorkOrder
from mds.models import MaterialDispatch

# 历史遗留派工的标记（team-lead 2026-10-18 裁决的原文口径）。
# 它同时是幂等锚点：同一句话只写一次，否则每跑一次 remark 就长一截。
MARK = "历史遗留：工艺重配（2026-10-18）前的派工，不与当前工序对齐"
WO_MARK = "含历史遗留派工：工艺重配（2026-10-18）前的派工未与当前工序对齐"
# 旧版本写过的前缀，重跑时先剔掉再写新句（否则会叠两段意思重复的话）
STALE_MARKS = ("历史派工（有领料记录故保留）", "历史遗留：工艺重配")


class Command(BaseCommand):
    help = "按工艺路线重建派工单（幂等）：回填路线 → 删无引用旧行 → 按工序补齐"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只报告将发生的改动，不写库")
        parser.add_argument("--export", default="_deleted_dispatches.json",
                            help="删除前导出原值的文件路径")

    def handle(self, *args, **opts):
        self.dry = opts["dry_run"]
        self.export_path = Path(opts["export"])
        self.routes_filled = []
        self.deleted = []
        self.created = 0
        self.remapped = 0
        self.leftovers = []          # (wo_no, dispatch_no, workshop, 原因)
        self.annotated = 0           # 写了"为什么还留着"备注的旧行数

        self.referenced = self._referenced_ids()

        with transaction.atomic():
            self._backfill_routes()
            self._delete_unreferenced()
            self._rebuild()
            if self.dry:
                transaction.set_rollback(True)

        self._report()

    # ---------- 引用集合 ----------
    def _referenced_ids(self):
        """有引用的派工单 id：报工（外键）+ 领料单（字符串单号）。"""
        by_report = set(ReportRecord.objects.exclude(dispatch__isnull=True)
                        .values_list("dispatch_id", flat=True))
        codes = set(MaterialDispatch.objects.exclude(source_no="")
                    .values_list("source_no", flat=True))
        by_issue = set(DispatchList.objects.filter(dispatch_no__in=codes)
                       .values_list("id", flat=True))
        return by_report | by_issue

    # ---------- 1. 回填工单路线 ----------
    def _backfill_routes(self):
        for wo in WorkOrder.objects.filter(route__isnull=True):
            routes = list(ProcessRoute.objects.filter(product=wo.product,
                                                      is_active=True))
            if len(routes) != 1:
                self.leftovers.append(
                    (wo.wo_no, "-", "-",
                     f"产品有 {len(routes)} 条启用路线，不敢猜用哪条，工单路线仍为空"))
                continue
            if not self.dry:
                wo.route = routes[0]
                wo.save(update_fields=["route"])
            self.routes_filled.append((wo.wo_no, wo.product.code, routes[0].code))

    # ---------- 2. 删无引用的旧行 ----------
    def _delete_unreferenced(self):
        """只删"重跑也不会再变成正确"的行。

        判据（两条都要满足，缺一条就会在重跑时把刚建好的行删掉重建 ——
        那正是"重跑三次结果不同"的来源）：
          ① 没有任何报工/领料引用；
          ② 没挂工序，或挂的工序不属于该工单当前路线的工序。
        正确建出来的行**永远**满足"挂了本路线的工序"，所以第二次跑不会命中。
        """
        route_steps = {}
        for wo in WorkOrder.objects.select_related("route"):
            route = self._effective_route(wo)
            route_steps[wo.pk] = set(
                route.steps.values_list("pk", flat=True)) if route else set()

        def is_stale(d):
            steps = route_steps.get(d.work_order_id, set())
            return d.step_id is None or d.step_id not in steps

        stale = [d for d in DispatchList.objects.exclude(id__in=self.referenced)
                 .select_related("step", "work_order", "work_order__product")
                 if is_stale(d)]
        for d in stale:
            self.deleted.append({
                "id": d.pk, "dispatch_no": d.dispatch_no,
                "work_order": d.work_order.wo_no,
                "product": d.work_order.product.code,
                "step": d.step.name if d.step else None,
                "workshop": d.workshop, "plan_qty": str(d.plan_qty),
                "status": d.status, "done_qty": str(d.done_qty),
                "remark": d.remark,
            })
            if not self.dry:
                d.delete()
        if self.deleted and not self.dry:
            self.export_path.write_text(
                json.dumps(self.deleted, ensure_ascii=False, indent=2),
                encoding="utf-8")

    # ---------- 3. 按工序补齐 ----------
    def _effective_route(self, wo):
        """工单实际该用的路线。

        为什么要这个兜底：`--dry-run` 里第 1 步的回填是回滚的，再查库拿到的
        `wo.route` 还是空的 —— 于是 dry-run 会报"24 张工单没有路线"，
        和真实执行结果完全不同。dry-run 说假话比没有 dry-run 更糟。
        """
        if wo.route_id:
            return wo.route
        routes = list(ProcessRoute.objects.filter(product=wo.product,
                                                  is_active=True))
        return routes[0] if len(routes) == 1 else None

    def _rebuild(self):
        marked_wos = set()
        for wo in WorkOrder.objects.select_related("route", "product"):
            route = self._effective_route(wo)
            steps = list(route.steps.order_by("seq")) if route else []
            if not steps:
                self.leftovers.append(
                    (wo.wo_no, "-", "-", "工单没有路线或路线没有工序，未建派工单"))
                continue
            step_ids = {s.pk for s in steps}
            existing = list(wo.dispatches.select_related("step"))

            # ① 已有派工单先认领工序：step 已填且属于本路线 → 原样；
            #    否则按"同车间唯一工序"补 step（这是**唯一**能自动判定的情形）
            covered = set()
            # 先把"step 已填且属于本路线"的认掉
            pending = []
            for d in existing:
                if d.step_id in step_ids:
                    covered.add(d.step_id)
                else:
                    pending.append(d)

            # 其余按车间配对：同车间的旧行按顺序认领同车间的工序。
            # 只在"该车间的行数 ≤ 该车间的工序数"时才配（配得上才有意义）；
            # 多出来的行不硬塞 —— 硬塞等于替现场编一个工序，而它可能是错的。
            from collections import defaultdict
            steps_by_ws = defaultdict(list)
            for s in steps:
                if s.pk not in covered:
                    steps_by_ws[s.workshop].append(s)
            rows_by_ws = defaultdict(list)
            for d in pending:
                rows_by_ws[d.workshop].append(d)

            for ws, rows in rows_by_ws.items():
                avail = steps_by_ws.get(ws, [])
                for d, step in zip(rows, avail):
                    if not self.dry:
                        d.step = step
                        d.save(update_fields=["step"])
                    covered.add(step.pk)
                    self.remapped += 1
                for d in rows[len(avail):]:
                    # 保留，但在备注里写清"为什么它在这张工单上显得多余" ——
                    # 否则界面上就是"3 道工序配了 4 张派工单"，看着像系统坏了。
                    if not avail:
                        why = (f"车间 {ws or '（空）'} 不在当前工艺路线内"
                               f"（2026-10-18 工艺重配前数据）")
                    else:
                        why = (f"车间 {ws} 在路线里只有 {len(avail)} 道工序，"
                               f"对应的派工单已另行生成，这条是重配前的重复派工")
                    note = f"{MARK}：{why}"
                    if not self.dry:
                        new_remark = self._with_mark(d.remark)
                        if new_remark != (d.remark or ""):
                            d.remark = new_remark
                            d.save(update_fields=["remark"])
                            self.annotated += 1
                    if wo.pk not in marked_wos:
                        marked_wos.add(wo.pk)
                        if not self.dry:
                            wo_remark = self._with_mark(wo.remark, WO_MARK)
                            if wo_remark != (wo.remark or ""):
                                wo.remark = wo_remark
                                wo.save(update_fields=["remark"])
                    self.leftovers.append(
                        (wo.wo_no, d.dispatch_no, ws, note))

            # ② 还缺的工序补建
            for step in steps:
                if step.pk in covered:
                    continue
                if not self.dry:
                    DispatchList.dispatch_from_work_order(
                        wo, [{"step_id": step.pk, "workshop": step.workshop,
                              "plan_qty": wo.plan_qty}],
                        actor="system:rebuild")
                self.created += 1
                covered.add(step.pk)

    @staticmethod
    def _with_mark(remark, mark=MARK):
        """把标记句写进备注：先剔掉旧标记段，再追加。天然幂等。"""
        segs = [x for x in (remark or "").split("；")
                if x and not x.startswith(STALE_MARKS)]
        if mark in segs:
            return "；".join(segs)
        return "；".join(segs + [mark])[:2000]

    # ---------- 报告 + 断言 ----------
    def _report(self):
        prefix = "[dry-run] " if self.dry else ""
        self.stdout.write(f"{prefix}回填工单路线 {len(self.routes_filled)} 张")
        for wo_no, pcode, rcode in self.routes_filled[:5]:
            self.stdout.write(f"  {wo_no} ({pcode}) → {rcode}")
        if len(self.routes_filled) > 5:
            self.stdout.write(f"  …共 {len(self.routes_filled)} 张")
        self.stdout.write(
            f"{prefix}删除无引用派工单 {len(self.deleted)} 张"
            + (f"（原值已导出 {self.export_path}）"
               if self.deleted and not self.dry else ""))
        self.stdout.write(f"{prefix}补建派工单 {self.created} 张；"
                          f"旧行补挂工序 {self.remapped} 张；"
                          f"旧行写明保留原因 {self.annotated} 张")
        if self.leftovers:
            self.stdout.write(f"{prefix}需人工看 {len(self.leftovers)} 条：")
            for item in self.leftovers:
                self.stdout.write(f"  ⚠ {item[0]} / {item[1]} 车间={item[2]}：{item[3]}")

        # ---- 断言（三段口径，见 team-lead 2026-10-18 裁决）----
        # 为什么要分段：6 张历史工单注定对不上（旧派工有领料引用不能删），
        # 硬追"41/41"的唯一办法是**猜**那 12 行属于哪道工序 ——
        # 那是用猜出来的数据换一个绿的数字。分段报才是真话。
        wos = list(WorkOrder.objects.select_related("route"))
        clean = hist = 0
        clean_ok = 0
        hist_wos = []
        for wo in wos:
            route = self._effective_route(wo)
            steps = route.steps.count() if route else 0
            n = wo.dispatches.count()
            if WO_MARK in (wo.remark or ""):
                hist += 1
                hist_wos.append((wo.wo_no, steps, n))
            elif steps:
                clean += 1
                if n == steps:
                    clean_ok += 1

        total_ds = DispatchList.objects.count()
        null_step = DispatchList.objects.filter(step__isnull=True).count()
        kept = DispatchList.objects.filter(id__in=self.referenced).count()
        from om.models import SalesOrder

        orders = SalesOrder.objects.filter(
            work_orders__isnull=False).distinct().count()
        self.stdout.write(
            f"① 可对齐工单：派工单数 == 路线工序数  {clean_ok} / {clean}")
        self.stdout.write(
            f"② 历史遗留工单：{hist} 张（派工数比工序多，已标备注）"
            + ("" if not hist_wos else
               "：" + "、".join(f"{w}(工序{s}/派工{n})" for w, s, n in hist_wos)))
        self.stdout.write(
            f"③ 被报工/领料引用的派工单保留 {kept} 张；"
            f"工序非空 {total_ds - null_step} / {total_ds}")
        self.stdout.write(f"④ 订单 {orders} : 工单 {len(wos)}")
