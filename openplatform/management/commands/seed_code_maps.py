"""灌入外部编码映射的**行业示例**（2026-10-26，四件事第 4 条）。

## 为什么要示例数据

映射表空着，用户不知道"该填什么样的编码"。示例给的是**真实行业写法**：
  · WCS：`SRM-01`（堆垛机 Stacker Reclaimer Machine）/ `CV-03`（输送线）/
         `RGV-01` / `LIFT-01`（提升机）
  · SCADA：`CNC_01`（设备号_序号）/ `LINE2_PRESS`（产线_设备）
  · MES / ERP：`MES-1001`（对方的主数据编号）
这些都是常见命名法，照着自己的系统改就行。

## 行为

幂等：`get_or_create` 按 (system_code, external_code) 唯一键。
`device` 尽量按 hint 里的平台编码去挂；挂不上就**留空**（= "见过这个外部编码，还没对上设备"），
不会因为对不上就丢掉这条记录 —— 丢掉才是真的查不到。
"""
from django.core.management.base import BaseCommand

from openplatform.connection_models import ExternalCodeMap
from openplatform.models import Device

#: (来源系统, 外部编码, 想挂的平台设备编码/名称关键字, 备注)
SAMPLES = [
    # ---- WCS（立库调度）：堆垛机/输送线/RGV/提升机 ----
    ("WCS-01", "SRM-01", "DEV-CO-03", "堆垛机 1 号（Stacker）"),
    ("WCS-01", "CV-03", "", "输送线 3 号（Conveyor）—— 平台暂无对应采集设备"),
    ("WCS-01", "RGV-01", "", "RGV 1 号"),
    ("WCS-01", "LIFT-01", "", "提升机 1 号"),
    # ---- SCADA（产线）：设备号_序号 / 产线_设备 ----
    ("SCADA-A", "CNC_01", "", "加工中心 1 号"),
    ("SCADA-A", "LINE2_PRESS", "", "2 号线压机"),
    # ---- MES / ERP 主数据编号 ----
    ("MES-ERP", "MES-1001", "DEV-BA-01", "制袋 01 号机（对方主数据编号）"),
    ("MES-ERP", "MES-1003", "DEV-BA-03", "制袋 03 号机"),
    # ---- 电表类（能源计量）----
    ("WCS-01", "PM-TOTAL", "DEV-PM-04", "全厂总电表"),
]


class Command(BaseCommand):
    help = "灌入外部编码映射的行业示例（幂等，可反复执行）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印将要做什么，不写库")

    def handle(self, *args, **opts):
        created = matched = 0
        for system_code, external, hint, remark in SAMPLES:
            device = None
            if hint:
                device = Device.objects.filter(code=hint).first()
                # 编码对不上时退回按名称包含匹配：现场常见的 "DEV-BA-01" 与 "制袋01" 混用
                if device is None:
                    device = Device.objects.filter(name__contains=hint).first()
            if opts["dry_run"]:
                self.stdout.write(f"[dry] {system_code}:{external} → "
                                  f"{device.code if device else '（未匹配）'}")
                continue
            obj, is_new = ExternalCodeMap.objects.get_or_create(
                system_code=system_code, external_code=external,
                defaults={"device": device, "remark": remark, "is_active": True})
            if is_new:
                created += 1
            elif device and obj.device_id is None:
                # 之前挂不上、现在平台有这台设备了 → 补挂（幂等且能自愈）
                obj.device = device
                obj.save(update_fields=["device", "updated_at"])
                matched += 1
            if obj.device_id:
                matched += 0  # 计数只在补挂时加，避免误导

        total = ExternalCodeMap.objects.count()
        self.stdout.write(self.style.SUCCESS(
            f"外部编码映射：新增 {created} 条，补挂 {matched} 条，当前共 {total} 条"))
        unmatched = ExternalCodeMap.objects.filter(device__isnull=True).count()
        if unmatched:
            self.stdout.write(
                f"⚠ 其中 {unmatched} 条还没挂到平台设备（在后台「外部编码映射」里补齐即可）")
