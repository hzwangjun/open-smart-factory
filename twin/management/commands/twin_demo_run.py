"""Explicit local simulation steps or guarded WMS slot provisioning."""
from time import sleep

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from twin.asrs_slot_mapping import summarize_rack_slots
from wms.asrs_spec import rack_from_config
from wms.models import AsrsRackConfig, Location, Warehouse
from wms.services import AsrsLocationsInUse, sync_asrs_locations


class Command(BaseCommand):
    help = "运行示例工厂模拟采集，或单独预览、补齐四向车库位"

    def add_arguments(self, parser):
        parser.add_argument("--ticks", type=int, help="模拟轮数，默认 1")
        parser.add_argument("--interval", type=int, help="间隔秒数，默认 2")
        parser.add_argument("--fourway", action="store_true", help="只预览四向车库位")
        parser.add_argument("--apply", action="store_true", help="确认补齐四向车库位")

    def handle(self, *args, **opts):
        if opts["fourway"]:
            if opts["ticks"] is not None or opts["interval"] is not None:
                raise CommandError("库位建档和模拟采集请分开执行。")
            try:
                self.fourway(opts["apply"])
            except (ValueError, AsrsLocationsInUse, IntegrityError) as exc:
                raise CommandError(f"库位参数或档案冲突，未写入。请核对立库配置。{exc}") from exc
            return
        if opts["apply"]:
            raise CommandError("请先用 --fourway 预览，确认后加 --apply。")
        ticks = 1 if opts["ticks"] is None else opts["ticks"]
        interval = 2 if opts["interval"] is None else opts["interval"]
        if not 1 <= ticks <= 43200 or not 1 <= interval <= 60:
            raise CommandError("轮数须为 1～43200，间隔须为 1～60 秒。")
        from twin.demo_factory import simulate_tick
        for i in range(ticks):
            if i:
                sleep(interval)
            self.stdout.write(f"模拟采集 {i + 1}/{ticks}，更新 {simulate_tick()} 个点位。")

    @transaction.atomic
    def fourway(self, apply):
        cfg = AsrsRackConfig.objects.select_for_update().filter(
            library="multishuttle", is_active=True).first()
        if not cfg:
            raise CommandError("未找到启用的四向车立库，请先配置立库。")
        rack = rack_from_config(cfg)
        wh = Warehouse.objects.select_for_update().filter(code=rack["_warehouse"]).first()
        if wh and wh.wtype != "asrs":
            raise CommandError(f"仓库 {wh.code} 类型与立库不符，未写入。")
        if not wh:
            self.stdout.write(f"确认执行时将创建立库仓库 {rack['_warehouse']}。")

        # WMS 同步服务会回填空归属。先核对库位映射与按编码计数，
        # 同编码归属不明或指向其他库时不得让它进入写入分支。
        mapping = summarize_rack_slots(cfg)
        preview = sync_asrs_locations([rack], apply=False)["racks"][0]
        self.stdout.write(
            f"{rack['_warehouse']} 四向车立库 第{cfg.revision}版，"
            f"有效 {mapping['expected']}，已匹配 {mapping['matched']}，缺少 {mapping['missing']}。")
        if (any(mapping[k] for k in ("duplicates", "outside", "code_mismatch"))
                or preview["conflicts"] or preview["blocked_codes"] or preview["unattributed"]
                or preview["remove"] or preview["keep"] != mapping["matched"]
                or preview["add"] != mapping["missing"]
                or Location.objects.filter(warehouse=wh, library=cfg.library).exclude(zone=cfg.zone).exists()):
            raise CommandError("库位编码、分区、坐标或归属冲突，请核对四向车库位，未写入。")
        if not apply:
            self.stdout.write("预览完成，未写入。确认后加 --apply 补齐。")
            return
        result = sync_asrs_locations([rack], apply=True, delete_removed=False)
        after = summarize_rack_slots(cfg)
        if (result["backfilled"] or result["deleted"] or result["created"] != mapping["missing"]
                or after["matched"] != mapping["expected"] or after["code_mismatch"]
                or after["duplicates"] or after["outside"]):
            raise CommandError("建档期间库位映射变化，已回滚。请重新预览。")
        self.stdout.write(f"新增 {result['created']} 个库位，现已匹配 {after['matched']} 个。")
