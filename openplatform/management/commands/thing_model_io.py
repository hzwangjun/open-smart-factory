"""物模型导入导出：导出 / 校验 / 导入三个动作共用一条命令。

用法：
    python manage.py thing_model_io --out tmp/thing_models.json
    python manage.py thing_model_io --check  docs/samples/thing_models_grouped.json
    python manage.py thing_model_io --import docs/samples/thing_models_grouped.json --dry-run
    python manage.py thing_model_io --import docs/samples/thing_models_grouped.json

顺序为什么是「导出 → 校验 → 导入」：一份不合规的文件不该先写一半再回滚，
日志里会留下一串"导入失败"，看不出到底哪条不合规。所以 `--import` 内部
**先 validate、再 validate 通过才写**，校验不通过一条都不写。

⚠ 分组（哪个属性归哪个组件）不要手工填这份 JSON —— 用
`python manage.py seed_thing_model_struct`，分组清单在它的 `PLAN` 里。
"""
import json
from datetime import datetime

from django.core.management.base import BaseCommand

from openplatform import thing_model_io


class Command(BaseCommand):
    help = "导出物模型为 JSON / 校验一份物模型 JSON（不写库）"

    def add_arguments(self, parser):
        parser.add_argument("--out", help="导出到指定文件（不传则打印到标准输出）")
        parser.add_argument("--check", help="校验指定 JSON 文件")
        parser.add_argument("--import", dest="do_import",
                            help="把指定的 JSON 写进物模型表（按 identifier upsert）")
        parser.add_argument("--dry-run", action="store_true",
                            help="配合 --import：只统计不写库")

    def handle(self, *args, **opts):
        if opts["do_import"]:
            with open(opts["do_import"], encoding="utf-8") as f:
                data = json.load(f)
            # 先校验再写库：一份不合规的文件不该先写一半再回滚，
            # 那样日志里会留下一串"导入失败"，看不出到底哪条不合规。
            errors, warnings = thing_model_io.validate_payload(data)
            for w in warnings:
                self.stdout.write(self.style.WARNING("⚠ " + w))
            if errors:
                for e in errors:
                    self.stdout.write(self.style.ERROR("✗ " + e))
                raise SystemExit(1)
            summary, failed = thing_model_io.import_payload(data, dry_run=opts["dry_run"])
            for e in failed:
                self.stdout.write(self.style.ERROR("✗ " + e))
            tag = "[dry] " if opts["dry_run"] else ""
            self.stdout.write(self.style.SUCCESS(
                f"{tag}导入完成：模型 {summary['models']} 个，组件 {summary['components']} 个，"
                f"属性 {summary['properties']} 个；文件里没提到、按原样保留的有 "
                f"{summary['kept']} 个"))
            if failed:
                raise SystemExit(1)
            return

        if opts["check"]:
            with open(opts["check"], encoding="utf-8") as f:
                data = json.load(f)
            errors, warnings = thing_model_io.validate_payload(data)
            for w in warnings:
                self.stdout.write(self.style.WARNING("⚠ " + w))
            if errors:
                for e in errors:
                    self.stdout.write(self.style.ERROR("✗ " + e))
                # 退出码 1：可进 CI，也方便脚本判断"这份文件能不能导"
                raise SystemExit(1)
            self.stdout.write(self.style.SUCCESS(
                f"✅ 校验通过（{len(data.get('models', []))} 个模型，"
                f"{len(warnings)} 条提示）"))
            return

        data = thing_model_io.export_payload()
        data["exported_at"] = datetime.now().isoformat(timespec="seconds")
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if opts["out"]:
            with open(opts["out"], "w", encoding="utf-8") as f:
                f.write(text)
            n = len(data["models"])
            self.stdout.write(self.style.SUCCESS(
                f"已导出 {n} 个物模型 → {opts['out']}"))
        else:
            self.stdout.write(text)
