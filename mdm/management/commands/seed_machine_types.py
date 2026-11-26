"""从现有台账生成「车间可用机型」初版配置。

## 这个命令做了什么，以及它为什么**必须人工复核**

它按台账里每个车间的**众数机型**写入一行（`WorkshopMachineType`），
并在 `note` 里标注"由台账生成，待确认"。这不是"配置"，是**草稿**：
在没有人工确认之前，它只保证"比按众数猜稍微明确一点"（至少能被人改）。

⚠ 为什么不直接把台账里出现过的所有机型都收进去：
那样等于"台账有什么就允许什么"，bag 车间那台圆织机会被合法化 ——
而它正是需要被排除的异类机型。所以只收众数，其余留在
`mdm/machinetypes.py::report()` 的 `extra_in_ledger` 里等人处置。

用法：
    python manage.py seed_machine_types            # 只读预览
    python manage.py seed_machine_types --apply    # 写入（已有配置的车间不覆盖）
"""

from collections import Counter

from django.core.management.base import BaseCommand

from mdm.machinetypes import ledger_types
from mdm.models import Machine, WorkshopMachineType


class Command(BaseCommand):
    help = "按台账众数生成车间可用机型初版配置（草稿，需人工复核）"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="真正写库（默认只读预览）")
        parser.add_argument("--overwrite", action="store_true",
                            help="已配置的车间也重写（默认跳过，避免覆盖人工确认过的配置）")

    def handle(self, *args, **opts):
        plan = []
        for ws in sorted({w for w in Machine.objects.values_list("workshop", flat=True) if w}):
            rows = [(t or "").strip() for t in
                    Machine.objects.filter(workshop=ws).values_list("machine_type", flat=True)]
            typed = [t for t in rows if t]
            if not typed:
                self.stdout.write(f"  {ws}: 无任何机型，跳过（需要先补台账）")
                continue
            counter = Counter(typed)
            ranked = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))
            mtype, n = ranked[0]
            # **并列就跳过，不替人裁决**。
            # 实测：flexo 是 柔印机 1 : 复合机 1，旧写法按中文码点取了"复合机"
            # （复 U+590D < 柔 U+67D4）—— 一字之差，整个车间的候选机型就错了，
            # 而且不会报错。这种"哪个对"只有工艺能定，草稿不该硬选一个。
            tie = len(ranked) > 1 and ranked[1][1] == n
            extra = sorted(ledger_types(ws) - {mtype})
            plan.append((ws, mtype, n, len(rows), extra, tie))

        self.stdout.write(f"{'车间':<10}{'建议机型':<12}{'台数':>5}{'该车间总数':>10}  台账内未收录（需人工处置）")
        for ws, mtype, n, total, extra, tie in plan:
            flag = "  ⚠ 并列，跳过（需人工定）" if tie else ""
            self.stdout.write(f"{ws:<10}{mtype:<12}{n:>5}{total:>10}  "
                              f"{'、'.join(extra) or '—'}{flag}")

        if not opts["apply"]:
            self.stdout.write(self.style.WARNING(
                "\n以上为**只读预览**，未写库。确认后加 --apply。"))
            return

        created = skipped = 0
        existing = set(WorkshopMachineType.objects.values_list("workshop", flat=True))
        for ws, mtype, _n, _total, _extra, tie in plan:
            if tie:
                skipped += 1
                continue
            if ws in existing and not opts["overwrite"]:
                skipped += 1
                continue
            WorkshopMachineType.objects.update_or_create(
                workshop=ws, machine_type=mtype,
                defaults={"note": "由台账众数生成，待人工确认"})
            created += 1
        self.stdout.write(self.style.SUCCESS(
            f"已写入 {created} 个车间，跳过 {skipped} 个（已配置或并列需人工）"))
        self.stdout.write("下一步：到后台「车间可用机型」按工艺确认每个车间到底能做哪些机型，"
                          "并把台账里多余的机型清理掉（见 mdm/machinetypes.py::report）。")
