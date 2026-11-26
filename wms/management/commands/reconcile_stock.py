"""库存单位治理的诊断与更正命令。

    python manage.py reconcile_stock            # 只读报告（默认，不写库）
    python manage.py reconcile_stock --apply    # 补更正流水（幂等）

## 为什么默认 dry-run
这是**会改数据**的命令（`--apply` 会补库存流水）。默认只读、看清楚再动，
与 `sync_no_sequence` / `seed_dicts --verify` 同一条纪律。
"声称只读却写库"的诊断命令比没有诊断更坏 —— 人会拿它当安全检查跑。

## --apply 到底改什么、不改什么
* **不改** `Inventory` 的任何数量、任何单位（历史行原样留着）；
* **不改** 历史流水的数量与单位；
* **补** 一对 `mtype=adjust` 的流水（`-量 错单位` + `+量 正确单位`），
  使"按 unit 分组求和"与库存行对得上；
* **追加** 原流水的 `remark` 一行更正标记（`[已更正：单位应为 X，见 MV-...]`）。

重复执行不会产生第二遍（幂等键 = 更正流水的 `ref_no` = 原流水单号）。
"""

from django.core.management.base import BaseCommand

from wms.reconcile import apply_plan, build_report


class Command(BaseCommand):
    help = "库存单位治理：按 (物料,批次,库位,单位) 对账，输出差异/待改动/混单位清单"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true",
            help="真的补更正流水（默认只报告，不写库）")

    def handle(self, *args, **options):
        report = build_report()
        s = self.stdout

        s.write(f"库存行 {report['inventory_rows']} 条，"
                f"流水 {report['movement_rows']} 条。")

        # ---------- ① 差异清单 ----------
        counts = report["counts"]
        s.write("")
        s.write("① 按 (物料, 批次, 库位, 单位) 与库存对账：")
        if not report["diffs"]:
            s.write(self.style.SUCCESS("  无差异"))
        else:
            s.write(f"  差异 {counts['diffs']} 行 —— 可自动更正 {counts['auto']}"
                    f" / 更正后即平 {counts['explained']}"
                    f" / 待补维护单位 {counts['blocked']}"
                    f" / 已知遗留 {counts['legacy']}"
                    f" / 需人工 {counts['manual']}")
        for d in report["diffs"]:
            where = f"{d['material_code']} @ {d['location']}"
            if d.get("batch_no"):
                where += f"（批次 {d['batch_no']}）"
            inv = ("无库存行" if d.get("inventory_qty") is None
                   else f"库存 {d['inventory_qty']} {d['inventory_unit']}")
            if "movement_sum_net" in d:
                s.write(f"  · [{d.get('kind', '?')}] {where}："
                        f"流水净额 {d['movement_sum_net']} "
                        f"{d.get('unit', '')} / {inv} —— {d['note']}")
            else:
                s.write(f"  · [{d.get('kind', '?')}] {where}：{inv} —— {d['note']}")

        # ---------- ② 会被改动的行 ----------
        s.write("")
        s.write("② 本方案会改动的行（只补更正流水，不改原行数值）：")
        if not report["plan"]:
            s.write(self.style.SUCCESS("  无（没有可自动判定的单位错误）"))
        for p in report["plan"]:
            s.write(
                f"  · {p['material_code']} @ {p['location']}"
                f"（批次 {p['batch_no'] or '—'}）："
                f"{p['wrong_unit']} → {p['right_unit']}，"
                f"量 {abs(p['quantity'])}；来源流水 "
                f"{'、'.join(p['origin_movement_nos'])}")
            s.write(f"      将补：adjust -{abs(p['quantity'])} {p['wrong_unit']}"
                    f"  与  adjust +{abs(p['quantity'])} {p['right_unit']}")

        # ---------- ③ 同库位混单位 ----------
        s.write("")
        s.write("③ 同一库位上混了单位的物料（FIFO 出库会把它们相加）：")
        if not report["mixed_units"]:
            s.write(self.style.SUCCESS("  无"))
        for m in report["mixed_units"]:
            s.write(f"  · {m['material_code']} @ {m['location']}："
                    f"{m['units']}")
            for r in m["rows"]:
                s.write(f"      批次 {r['batch_no'] or '—'}："
                        f"{r['quantity']} {r['unit']}")

        # ---------- 待补维护单位 ----------
        if report["blocked"]:
            s.write("")
            s.write(self.style.WARNING(
                "待补维护单位（**不进 --apply**：unknown 不是单位，"
                "补 adjust 到 unknown 等于往账里添一笔'单位未知的量'）："))
            for b in report["blocked"]:
                s.write(f"  · {b['material_code']} @ {b['location']}"
                        f"（批次 {b.get('batch_no') or '—'}）：{b['note']}")

        # ---------- 需人工 ----------
        if report["manual"]:
            s.write("")
            s.write(self.style.WARNING(
                "需人工确认（本方案**不会**自动改，原因见每条说明）："))
            for d in report["manual"]:
                s.write(f"  · {d['material_code']} @ {d['location']}"
                        f"（批次 {d.get('batch_no') or '—'}）：{d['note']}")

        # ---------- 单位未标注 ----------
        if report["unknown_rows"]:
            s.write("")
            s.write(self.style.WARNING(
                f"单位未标注（unknown）的库存行 {len(report['unknown_rows'])} 条，"
                f"请补维护单位："))
            for r in report["unknown_rows"]:
                s.write(f"  · {r['material_code']} @ {r['location']}"
                        f"（批次 {r['batch_no'] or '—'}）：{r['quantity']}")

        # ---------- 白名单 ----------
        if report["whitelisted"]:
            s.write("")
            s.write(f"对账白名单（已知遗留，不修；共 {len(report['whitelisted'])} 条）：")
            for w in report["whitelisted"]:
                s.write(f"  · {w['movement_no']} {w['material_code']} @ "
                        f"{w['location']} {w['quantity']} {w['unit']} —— {w['why']}")
                target = w.get("moved_to")
                if target:
                    s.write(f"      另一头在 {target['location_code']} 的"
                            f"{target['material_code']} 库存行上"
                            f"（缺口等值时按已知遗留处理，不列需人工）")

        # ---------- 执行 ----------
        s.write("")
        if not options["apply"]:
            if not report["plan"]:
                s.write(self.style.SUCCESS("对账结果：无可自动更正的差异。"))
            s.write(self.style.WARNING(
                "以上为**只读报告**，未改动任何数据。确认无误后加 --apply 补更正流水。"))
            return

        if not report["plan"]:
            s.write(self.style.SUCCESS("无可自动更正的差异，未写库。"))
            return

        applied, skipped = apply_plan(report["plan"])
        for a in applied:
            s.write(self.style.SUCCESS(
                f"  ✓ {a['material_code']} @ {a['location']}："
                f"补 {a['out_no']} / {a['in_no']}（{a['wrong_unit']} → "
                f"{a['right_unit']}）"))
        for k in skipped:
            s.write(f"  - 跳过 {k['material_code']} @ {k['location']}：{k['why']}")
        s.write(self.style.SUCCESS(
            f"已补更正流水 {len(applied)} 组，跳过 {len(skipped)} 组。"))

        after = build_report()
        if after["diffs"] and not after["manual"]:
            s.write(self.style.SUCCESS("复跑对账：已无差异。"))
