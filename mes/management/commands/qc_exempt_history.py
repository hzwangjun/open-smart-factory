"""按质检上线日，给"上线前开工"的历史工单打「豁免质检」标记。

用法::

    # 先看会动哪些（不写库，默认就是这个）
    .venv/Scripts/python.exe manage.py qc_exempt_history

    # 真的写进去
    .venv/Scripts/python.exe manage.py qc_exempt_history --apply

    # 指定日期（不传则读 common.SystemSetting 的 mes.qc_go_live_date）
    .venv/Scripts/python.exe manage.py qc_exempt_history --date 2026-10-31 --apply

    # 全部取消（回滚用）
    .venv/Scripts/python.exe manage.py qc_exempt_history --clear

## 为什么默认是 dry-run

这只是**批量改数据**，一次几十上百行。默认写库的话，手一抖就把
"质检要求"从半个厂取消了 —— 而且取消是静默的（门禁直接放行）。
所以必须是"先看名单、再加 --apply"，与 `rebuild_dispatches` 同一套规矩。

## 判据只在 mes/qc_config.py 里

命令和接口（质量管理页的按钮）调的是**同一份**实现：
开工日三级回落、上线日读取、幂等写入，全在那边。
这里只负责打印 —— 命令里再写一遍判据，就一定会和按钮跑出不同结果。
"""

from django.core.management.base import BaseCommand, CommandError

from mes import qc_config


class Command(BaseCommand):
    help = "按质检上线日给历史工单打「豁免质检」标记（默认只预览）"

    def add_arguments(self, parser):
        parser.add_argument("--date", default=None,
                            help="质检上线日 YYYY-MM-DD（默认读系统配置）")
        parser.add_argument("--apply", action="store_true",
                            help="真的写库（不传则只预览）")
        parser.add_argument("--clear", action="store_true",
                            help="取消全部豁免标记（回滚）")
        parser.add_argument("--reason", default="",
                            help="自定义豁免原因（默认写上线日期那句话）")
        parser.add_argument("--limit", type=int, default=20,
                            help="预览时最多列出多少张（默认 20）")

    def handle(self, *args, **opts):
        if opts["clear"]:
            n = qc_config.clear_exempt()
            self.stdout.write(f"已取消 {n} 张工单的豁免标记")
            return

        try:
            go_live = (qc_config.parse_date(opts["date"])
                       if opts["date"] else qc_config.go_live_date())
        except ValueError as exc:
            raise CommandError(str(exc))
        if not go_live:
            raise CommandError(
                "还没有配置质检上线日：请传 --date，或先在"
                "「质量管理 → 质检设置」里设好上线日")

        if not opts["apply"]:
            p = qc_config.preview(go_live, limit=opts["limit"])
            self.stdout.write(f"[预览] 质检上线日 {p['go_live']}")
            self.stdout.write(
                f"[预览] 上线前开工的工单 {p['total']} 张，"
                f"其中已标豁免 {p['already']} 张，本次会改 "
                f"{p['would_change']} 张")
            for row in p["sample"]:
                flag = "已豁免" if row["qc_exempt"] else "待标记"
                self.stdout.write(
                    f"  {row['wo_no']}  开工 {row['start']}  "
                    f"{row['status']}  {flag}")
            if p["total"] > len(p["sample"]):
                self.stdout.write(
                    f"  …… 还有 {p['total'] - len(p['sample'])} 张未列出")
            self.stdout.write("[预览] 没有写库。确认无误后加 --apply 执行。")
            return

        r = qc_config.apply(go_live, reason=opts["reason"])
        self.stdout.write(
            f"[已执行] 上线日 {r['go_live']}：新标记 {r['exempted']} 张；"
            f"原因「{r['reason']}」")
        still = qc_config.preview(go_live, limit=0)
        self.stdout.write(
            f"[已执行] 现在上线前开工的工单共 {still['total']} 张，"
            f"已全部标记豁免：{still['already']}/{still['total']}")
