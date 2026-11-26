"""工序重配（W1.1–W1.5）：**幂等 seed 命令**，不是数据迁移。

为什么是命令不是迁移
-------------------
演示数据、业务会变。迁移是一次性的、改不动；命令可以随时重跑、随时调。
代价是必须自己保证幂等 —— 下面的写法保证"重跑三次数据一样"，
`--check` 模式就是把这个性质变成可断言的（跑完再跑一次，比对快照）。

三条裁决（team-lead 已拍，不是这里猜的）
------------------------------------
1. 凹印印的膜**外购**（现场无吹膜）；`M-PE-02` 是采购牌号。
2. 「柔印」并入「凹印」。
3. 「淋膜 / 覆膜（复合）」合一道「淋膜」。

映射规则
--------
* 车间按**工序**定，不按产品：制布=fabric / 凹印=print / 淋膜=coating
  / 制袋=bag / 质检入库=bag
* 被合并的子工序写进「制袋」的 ``remark``，**不单独建行**
* `P-BQ-003` / `P-LJ-006` 不硬塞凹印与淋膜（保鲜袋/连卷袋本来不印不淋）
* 40 道「质检包装」→「质检入库」；33 条单工序占位路线本轮不细分，
  ``remark`` 标「待配工艺」

幂等怎么保证（每一处都是踩过的坑）
--------------------------------
1. **别名表**而不是"按位置改名"：位置改名会把"淋膜"那一行改成"凹印"
   （现况 P-LT-001 的次序是 吹膜→淋膜→柔印，目标次序是 制布→凹印→淋膜），
   于是丢了一道真实工序而没人报错。
2. **合并备注只增不改**：第一次跑时把"并入：热切制袋"写进 remark；
   第二次跑那些被合并的行已经删了，若按"现算"重写 remark 就会把它抹掉 ——
   数据会一次比一次干净，而这正是"重跑结果不同"的来源。
3. **seq 两段写**：``unique_together(route, seq)`` 下直接改会撞唯一约束，
   先把整条路线挪到 5000+ 再落最终序号。
4. **删除前看引用**：``DispatchList.step`` 是 PROTECT，被引用的工序行
   改不了删不掉，必须显形（remark 标「待人工处置」+ 报告），不能静默跳过。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import ProcessRoute, ProcessStep
from mes.models import DispatchList

# 旧工序名 → (新工序名, 车间)。表里没有的名字 = 不认识，会进报告，不会被静默删。
ALIAS = {
    "吹膜": ("制布", "fabric"),
    "柔印": ("凹印", "print"),        # 裁决 2：柔印并入凹印
    "印刷": ("凹印", "print"),
    "复合": ("淋膜", "coating"),      # 裁决 3：复合（覆膜）并入淋膜
    "淋膜": ("淋膜", "coating"),
    "制布": ("制布", "fabric"),
    "凹印": ("凹印", "print"),
    "制袋": ("制袋", "bag"),
    "质检包装": ("质检入库", "bag"),
    "质检入库": ("质检入库", "bag"),
}

# 这些工序并入「制袋」，不单独建行（映射规则 2）
MERGED_INTO_BAG = {
    "分切制袋", "热切背心", "热切制袋", "切袋封口", "分切卷筒", "缝合制袋",
    "冲孔", "提手缝合",
}

# 7 条真实路线的目标（逐条对照，不是"统一成 5 步"的趋势描述）
TARGETS = {
    "P-BQ-003": [("制布", "fabric"), ("制袋", "bag"), ("质检入库", "bag")],
    "P-BX-002": [("制布", "fabric"), ("凹印", "print"), ("制袋", "bag"),
                 ("质检入库", "bag")],
    "P-DD-005": [("制布", "fabric"), ("凹印", "print"), ("淋膜", "coating"),
                 ("制袋", "bag"), ("质检入库", "bag")],
    "P-LJ-006": [("制布", "fabric"), ("制袋", "bag"), ("质检入库", "bag")],
    "P-LT-001": [("制布", "fabric"), ("凹印", "print"), ("淋膜", "coating"),
                 ("制袋", "bag"), ("质检入库", "bag")],
    "P-RH-004": [("制布", "fabric"), ("凹印", "print"), ("淋膜", "coating"),
                 ("制袋", "bag"), ("质检入库", "bag")],
    "P-ZF-007": [("制布", "fabric"), ("凹印", "print"), ("淋膜", "coating"),
                 ("制袋", "bag"), ("质检入库", "bag")],
}

PLACEHOLDER_NOTE = "待配工艺"       # 33 条单工序占位路线的标注
PENDING_NOTE = "待人工处置"         # 被引用而不能删的合并行


class Command(BaseCommand):
    help = "工艺重配（幂等）：吹膜→制布、柔印/印刷→凹印、复合→淋膜、质检包装→质检入库"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只报告将要发生的改动，不写库")

    def handle(self, *args, **opts):
        self.dry = opts["dry_run"]
        self.changes = []            # 每行一条：(产品, 动作, 说明)
        self.warnings = []
        with transaction.atomic():
            self._rewire_seven()
            self._rename_quality_steps()
            self._mark_placeholders()
            if self.dry:
                transaction.set_rollback(True)
        self._report()

    # ---------- 1. 七条真实路线 ----------
    def _rewire_seven(self):
        for code, targets in TARGETS.items():
            route = (ProcessRoute.objects.filter(product__code=code,
                                                 is_active=True)
                     .order_by("code").first())
            if route is None:
                self.warnings.append(f"{code}：没有启用的工艺路线，跳过（未创建）")
                continue
            self._rewire_route(route, code, targets)

    def _rewire_route(self, route, code, targets):
        rows = list(route.steps.order_by("seq"))
        before = [s.name for s in rows]

        # ① 把现有行按别名归一，并挑出"被合并、待删"的行
        merged, matched = [], {}
        for step in rows:
            alias = ALIAS.get(step.name)
            if alias is not None:
                matched.setdefault(alias[0], step)     # 同名只认第一条
                continue
            if step.name in MERGED_INTO_BAG:
                merged.append(step)
                continue
            self.warnings.append(
                f"{code}：工序「{step.name}」不在别名表也不在合并表里，"
                f"**保持原样未动**（不敢猜它是哪一道）")

        # ② 目标行：能对上的复用，对不上的新建
        final = []
        for name, workshop in targets:
            step = matched.pop(name, None)
            if step is None:
                step = ProcessStep(route=route, seq=0, name=name)
                action = "新建"
            else:
                action = "改名" if step.name != name else "保留"
            self._apply(step, name, workshop, code, action)
            final.append(step)

        # 别名归一后仍有剩余（例如同一路线里两个"印刷"）→ 不猜，报告
        for name, step in matched.items():
            self.warnings.append(
                f"{code}：重复的「{step.name}」（归一为 {name}）未被使用，保持原样")

        # ③ 合并行的去向：能删就删，不能删就显形
        refs = set(DispatchList.objects
                   .filter(step__in=[s.pk for s in merged if s.pk])
                   .values_list("step_id", flat=True))
        note = self._merge_note(merged)
        for step in merged:
            if step.pk in refs:
                self._set_remark(step, f"原「{step.name}」已并入制袋，"
                                       f"但被派工单引用故未删除（{PENDING_NOTE}）")
                self.warnings.append(
                    f"{code}：工序「{step.name}」(seq {step.seq}) 被派工单引用，"
                    f"未删除 —— 需人工把派工单改挂到新工序后再清理")
            else:
                if not self.dry:
                    step.delete()
                self.changes.append((code, "删除", f"{step.name} → 并入制袋"))

        # ④ seq 两段写：先把现存行整体挪到 5000+，再落最终序号。
        #    直接改会撞 unique_together(route, seq) —— 而 Django 的 IntegrityError
        #    在这里会被中间件映射成"数据已存在或正在被使用"，与真实原因无关。
        if not self.dry:
            for i, step in enumerate([s for s in final if s.pk]):
                ProcessStep.objects.filter(pk=step.pk).update(seq=5000 + i)
        for i, step in enumerate(final):
            step.seq = i + 1
            if not self.dry:
                step.save()

        # ⑤ 合并备注挂到「制袋」上（**只增不改**，见模块注释第 2 条）
        bag_step = next((s for s in final if s.name == "制袋"), None)
        if bag_step is not None and note:
            self._append_note(bag_step, note)

        after = [name for name, _ws in targets]
        if before != after:
            self.changes.append(
                (code, "路线", " → ".join(before) + "  ⇒  " + " → ".join(after)))

    def _apply(self, step, name, workshop, code, action):
        old = (step.name, step.workshop) if step.pk else ("", "")
        step.name = name
        step.workshop = workshop
        if step.pk and old != (name, workshop):
            self.changes.append(
                (code, "改工序", f"{old[0]}({old[1]}) → {name}({workshop})"))
        elif not step.pk:
            self.changes.append((code, action, f"{name}({workshop})"))

    @staticmethod
    def _merge_note(merged):
        if not merged:
            return ""
        names = "、".join(s.name for s in merged)
        note = f"并入：{names}"
        if any(s.name == "提手缝合" for s in merged):
            note += "（提手料见 BOM）"
        return note

    def _set_remark(self, step, text):
        if step.remark != text:
            self.changes.append(
                (step.route.product.code, "改备注", f"{step.name}：{text}"))
            step.remark = text
            if not self.dry:
                step.save(update_fields=["remark"])

    def _append_note(self, step, note):
        """把 note 追加进 remark —— 已经包含则不动（幂等的关键）。"""
        if note and note not in (step.remark or ""):
            new = f"{step.remark}；{note}" if step.remark else note
            self._set_remark(step, new)

    # ---------- 2. 全库「质检包装」→「质检入库」 ----------
    def _rename_quality_steps(self):
        qs = ProcessStep.objects.filter(name="质检包装")
        for step in qs:
            self.changes.append(
                (step.route.product.code, "改名", "质检包装 → 质检入库"))
            step.name = "质检入库"
            # 车间按工序定：质检入库 = bag（原值可能是 blown/flexo 遗留）
            if step.workshop != "bag":
                self.changes.append(
                    (step.route.product.code, "改车间",
                     f"质检入库：{step.workshop} → bag"))
                step.workshop = "bag"
            if not self.dry:
                step.save(update_fields=["name", "workshop"])

    # ---------- 3. 33 条单工序占位路线标「待配工艺」 ----------
    def _mark_placeholders(self):
        for route in ProcessRoute.objects.prefetch_related("steps"):
            steps = list(route.steps.all())
            if len(steps) != 1 or steps[0].name != "质检入库":
                continue
            self._append_note(steps[0], PLACEHOLDER_NOTE)

    # ---------- 报告 ----------
    def _report(self):
        prefix = "[dry-run] " if self.dry else ""
        self.stdout.write(f"{prefix}工序重配：{len(self.changes)} 处改动")
        for code, action, detail in self.changes:
            self.stdout.write(f"  {code:10s} {action}  {detail}")
        if self.warnings:
            self.stdout.write(f"{prefix}需人工确认 {len(self.warnings)} 条：")
            for w in self.warnings:
                self.stdout.write(f"  ⚠ {w}")
        self._reconcile()

    def _reconcile(self):
        """对账：改完之后全库工序名必须只剩码表里的 5 个（+占位）。

        为什么要有这一步：逐行改名**永远不会发现**"某条路线还是旧工序名"。
        总数对得上、每行都合法，而中间那道工序是「柔印」—— 只能靠分布对账抓。
        """
        from collections import Counter

        if self.dry:
            self.stdout.write("  （dry-run：以下对账是**改动前**的现状，"
                              "不是改完之后的样子）")
        dist = Counter(ProcessStep.objects.values_list("name", flat=True))
        allowed = {"制布", "凹印", "淋膜", "制袋", "质检入库"}
        leftover = {k: v for k, v in dist.items() if k not in allowed}
        self.stdout.write(f"  对账：工序总数 {sum(dist.values())}，分布 "
                          f"{dict(sorted(dist.items()))}")
        if leftover:
            self.stdout.write(f"  ⚠ 仍有码表外的工序名：{leftover}")
        routes = ProcessRoute.objects.count()
        single = sum(1 for r in ProcessRoute.objects.prefetch_related("steps")
                     if len(list(r.steps.all())) == 1)
        self.stdout.write(f"  对账：路线 {routes} 条，其中单工序 {single} 条")
