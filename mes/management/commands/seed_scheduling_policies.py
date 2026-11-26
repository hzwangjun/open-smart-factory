"""灌入内置排产策略（幂等，可反复执行）。

为什么内置两条而不是让用户从零建：
第一次进「自动排产」页时如果没有任何策略，用户得先想清楚
"total_tardiness 和 makespan 有什么区别" 才能排产 —— 这不该是入门门槛。
给两条命名直白的默认策略（交期优先 / 产能优先），用默认的就能跑。

幂等口径：**按 name 找，存在就只补 remark/objective，不动 is_default**。
不动 is_default 是因为运维可能已经把默认改成了别的策略，
跑一次种子不该把它改回去（与 seed_dicts 的纪律一致）。
"""
from django.core.management.base import BaseCommand

from mes.models import SchedulingPolicy, SchedulingPolicySeed


class Command(BaseCommand):
    help = "灌入内置排产策略（幂等）"

    def handle(self, *args, **options):
        created = unchanged = 0
        for spec in SchedulingPolicySeed.BUILTIN:
            obj, was_created = SchedulingPolicy.objects.get_or_create(
                name=spec["name"],
                defaults={
                    "objective": spec["objective"],
                    "is_default": spec["is_default"],
                    "remark": spec["remark"],
                    # 10 秒：实测 24 张工单 / 71 个工序任务在这个时限内
                    # CP-SAT 能拿到 OPTIMAL 或非常接近的解。
                    "time_limit_sec": 10,
                },
            )
            if was_created:
                created += 1
                self.stdout.write(self.style.SUCCESS(
                    f"  + {obj.name}（{obj.get_objective_display()}）"))
            else:
                # 已存在：只对齐目标与说明，**不动 is_default**
                changed = []
                if obj.objective != spec["objective"]:
                    obj.objective = spec["objective"]; changed.append("objective")
                if obj.remark != spec["remark"]:
                    obj.remark = spec["remark"]; changed.append("remark")
                if changed:
                    obj.save(update_fields=changed)
                unchanged += 1
                self.stdout.write(f"  = {obj.name}（已存在，"
                                  f"{'更新 ' + '/'.join(changed) if changed else '无变化'}）")

        # 兜底：一条默认策略都没有时，把第一条设成默认
        # （否则"不指定策略"的调用会拿不到确定的口径）
        if not SchedulingPolicy.objects.filter(is_default=True).exists():
            first = SchedulingPolicy.objects.order_by("id").first()
            if first:
                first.is_default = True
                first.save(update_fields=["is_default"])
                self.stdout.write(self.style.WARNING(
                    f"  没有默认策略，已把「{first.name}」设为默认"))

        self.stdout.write(self.style.SUCCESS(
            f"完成：新增 {created} 条，已存在 {unchanged} 条"))
