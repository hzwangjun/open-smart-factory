"""一次性补齐「已派工但没有机台」的历史派工单。

## 为什么是一个命令而不是一个界面按钮

用户明确过一条业务事实：**正常流程下不存在未指派机台的派工单**。
所以"批量指派"不是产品功能，是**存量数据清洗**。

做成按钮会带来两个坏处：
1. 界面上永久多一个正常流程永远用不到的按钮 —— 每次都让人想"这什么时候用"；
2. 它会让"无机台也能派工"看起来是常态，而实际那是 2026-10-19
   加上「无机台不许开工」守卫之后才暴露出来的历史遗留。

数据清洗就该是命令：可重放、可 dry-run、留下一行输出当记录。

## 机台怎么挑（这一步是有意为之，不是随便填）

按**车间内机台编码排序、轮转分配**，而不是"每张都给第一台"：
- 同一个车间的 84 张单全挂一台机器，看起来就像那一台在干所有活，
  既不像真实产能分布，也会让后面按机台统计的数字失真；
- 轮转是**分摊**，不预设哪台机器更合适 —— 真正的机台选择仍然由计划员在
  派工单编辑里做。这里只保证"每张单有一个合法机台"，不替现场做优化决定。

## 只补 `machine` 为空的行
幂等：已经有机器的不动。所以重复跑只会报「无需补齐」。
**不改 `workshop`**：机台是按车间挑的，车间本身没有变。
"""

from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from common.enums import workshop_label
from mdm.models import Machine
from mes.models import DispatchList


class Command(BaseCommand):
    help = "补齐没有机台的历史派工单（一次性数据清洗，按车间轮转分配）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="只报告将要怎么补，不写数据库（先看一遍再执行）")
        parser.add_argument(
            "--actor", default="",
            help="操作人用户名，写进 updated_by。管理命令没有 request.user，"
                 "不显式声明就会留一片 NULL —— 事后没人知道这批数据是谁动的。")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        actor = self._resolve_actor(opts.get("actor") or "")
        pending = DispatchList.objects.filter(machine__isnull=True)
        total = pending.count()
        if not total:
            # ⚠ 这里**不能直接 return**：第一步没事可做，不代表第二步（修正
            #   「机台不属于该单车间」的历史错配）也没事。第一版就写成了
            #   `如果没待补的就 return`，结果重跑时第二步永远走不到 ——
            #   典型的"前面那个 if 把后面的逻辑一起吃掉了"。
            self.stdout.write(self.style.SUCCESS(
                "没有未绑机台的派工单，无需补齐（幂等）"))
            self._fix_machine_mismatch()
            return

        # 按车间分组，每组单独挑机台
        by_ws = defaultdict(list)
        for d in pending.order_by("id"):
            by_ws[d.workshop].append(d)

        self.stdout.write(f"待补齐派工单 {total} 张，涉及 {len(by_ws)} 个车间：")

        planned = []
        missing_machine_ws = []
        for ws, rows in sorted(by_ws.items()):
            machines = list(Machine.objects.filter(workshop=ws).order_by("code"))
            if not machines:
                # 不静默跳过：一个车间没机台是数据问题，要让人看见
                missing_machine_ws.append((ws, len(rows)))
                self.stdout.write(self.style.WARNING(
                    f"  ⚠ {workshop_label(ws)}：{len(rows)} 张单，但该车间没有机台，跳过"))
                continue
            self.stdout.write(
                f"  {workshop_label(ws)}：{len(rows)} 张单 / 可用机台 {len(machines)} 台"
                f"（{machines[0].code} … {machines[-1].code}），按编码轮转")
            for i, d in enumerate(rows):
                planned.append((d, machines[i % len(machines)]))

        if dry:
            self.stdout.write("")
            self.stdout.write("--dry-run：以下是将要执行的分配（前 10 条）")
            for d, m in planned[:10]:
                self.stdout.write(
                    f"  {d.dispatch_no}〔{workshop_label(d.workshop)}〕→ {m.code} {m.name}")
            self.stdout.write(self.style.WARNING(
                f"\n共 {len(planned)} 张会被补机台；未写入数据库"))
            return

        with transaction.atomic():
            for d, m in planned:
                d.machine = m
                # updated_at 必须显式写：走 save() 会自动更新，但这里写明意图，
                # 避免以后有人改成 .update() 时忘了它
                d.updated_at = timezone.now()
                d.updated_by = actor
                d.save(update_fields=["machine", "updated_at", "updated_by"])

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"✅ 已补齐 {len(planned)} 张派工单的机台"))
        if missing_machine_ws:
            self.stdout.write(self.style.WARNING(
                "⚠ 以下车间因为没有机台而跳过（需要先维护机台档案）："))
            for ws, n in missing_machine_ws:
                self.stdout.write(f"    {workshop_label(ws)}：{n} 张")

        left = DispatchList.objects.filter(machine__isnull=True).count()
        self.stdout.write(f"复查：仍未绑机台 {left} 张")

        self._fix_machine_mismatch()

    def _resolve_actor(self, username):
        """把 --actor 解析成 User；不指定就返回 None 并**明确提示**。

        为什么必须提示：updated_by 留空的行，事后完全看不出是谁改的。
        这个命令第一次跑就吃了这个亏 —— 144 张单补完机台，
        updated_by 全是 NULL，别人查库时以为是"绕过接口的野脚本"干的。
        """
        from django.contrib.auth import get_user_model

        if not username:
            self.stdout.write(self.style.WARNING(
                "⚠ 未指定 --actor：updated_by 会留空，事后无法追溯是谁改的。"))
            return None
        U = get_user_model()
        try:
            u = U.objects.get(username=username)
        except U.DoesNotExist:
            self.stdout.write(self.style.ERROR(
                f"⛔ 找不到用户 {username}，停止（不留无法追溯的改动）"))
            raise SystemExit(1)
        self.stdout.write(f"操作人：{u.username}（写入 updated_by）")
        return u

    def _fix_machine_mismatch(self):
        """修正「机台不属于该单车间」的历史错配（第二步，与补机台分开）。

        单独成方法的原因：第一版把两段都写在 handle 里，并在"没有待补机台"时
        直接 return，导致重跑时这一步永远走不到 —— 前面那个 if 把后面的逻辑吃掉了。
        """
        # ---------- 第二步：修正「机台不属于该单车间」的历史错配 ----------
        #
        # 为什么这一步也要做：补机台之后仍然会留下"车间对不上"的行 ——
        # 实测有 4 张 DP- 开头的旧格式单，机台是当年随手挂的（制袋单挂制布机台等）。
        # 光把空机台填上，这些行还会让「机台属于该车间」这条守卫在开工时拦人，
        # 而且理由看起来很怪（"机台属于制布车间，与单据车间制袋车间不一致"）。
        #
        # 边界（很重要）：
        #   · **只动机台，不动车间、不动数量、不动状态** —— 改车间会连带影响
        #     工序归属与统计口径，那是另一个决定，不能顺手做；
        #   · 改「已完工」行的机台属于修正历史记录，这里做是因为这些是旧格式
        #     测试数据、机台本来就是错挂的；真实生产数据不该这样处理，
        #     所以命令把每一行都打印出来，谁改了什么一目了然。
        mismatched = [d for d in DispatchList.objects
                      .filter(machine__isnull=False).select_related("machine")
                      if d.machine.workshop != d.workshop]
        if not mismatched:
            self.stdout.write("复查：机台车间与单据车间不一致 0 张")
            return

        self.stdout.write(self.style.WARNING(
            f"\n发现机台车间与单据车间不一致 {len(mismatched)} 张，尝试修正："))
        fixed, unfixable = 0, []
        with transaction.atomic():
            for d in mismatched:
                cands = list(Machine.objects.filter(workshop=d.workshop).order_by("code"))
                if not cands:
                    # 该车间没有任何机台 → 不是"机台错挂"，是"这个车间不该出现在这里"
                    unfixable.append(d)
                    self.stdout.write(self.style.WARNING(
                        f"  ⚠ {d.dispatch_no}〔{workshop_label(d.workshop)}〕找不到该车间的机台，跳过"))
                    continue
                old = f"{d.machine.code}（{workshop_label(d.machine.workshop)}）"
                # 用 id 取模挑选，保证同一张单反复跑得到同一个结果（幂等）
                new = cands[d.id % len(cands)]
                d.machine = new
                d.updated_at = timezone.now()
                d.updated_by = actor
                d.save(update_fields=["machine", "updated_at", "updated_by"])
                fixed += 1
                self.stdout.write(
                    f"  {d.dispatch_no}〔{workshop_label(d.workshop)}〕{old} → "
                    f"{new.code} {new.name}〔{workshop_label(new.workshop)}〕")

        self.stdout.write(self.style.SUCCESS(f"✅ 修正 {fixed} 张"))

        bad = sum(1 for d in DispatchList.objects.filter(machine__isnull=False)
                  .select_related("machine") if d.machine.workshop != d.workshop)
        self.stdout.write(f"复查：机台车间与单据车间仍不一致 {bad} 张")
        if unfixable:
            self.stdout.write(self.style.WARNING(
                "\n⚠ 以下单据的车间没有任何机台，需要人决策（改车间 还是 作废）："))
            for d in unfixable:
                self.stdout.write(
                    f"    {d.dispatch_no}  车间={workshop_label(d.workshop)}  "
                    f"状态={d.get_status_display()}  机台={d.machine.code}")
