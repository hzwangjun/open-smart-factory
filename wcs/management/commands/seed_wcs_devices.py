"""造 WCS 设备台账（幂等）：7 台，覆盖派工的三条路径与心跳的三档语义。

## 为什么不能全是 online

验收要能看见"坏的那条路"：
  * `CONV-09` 急停（estop）—— 派工必须被拒，且提示"需人工复位"
  * `STACKER-01` 故障（fault）—— 派工必须被拒，且提示"需维修"（带故障码）
  * `CONV-02` 心跳超时 —— 界面显示"离线"，但 **status 字段仍是 online**
                        （超时是观察结果，不是事实声明；这条今天已裁定）
  * `CONV-09` 同时是"心跳从未上报（never）"的样本

**没有坏样本的验收页，只能证明"好路径能走"** —— 而今天已经因为"没样本"吃过一次亏
（BOM 的 `is_illustrative=false` 归零，导致那条断言无样本可验）。
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from wcs.models import EquipmentStatus, EquipmentType, WcsEquipment
from wms.models import Warehouse

# (code, 名称, 类型, serves_row, status, 心跳偏移秒数 或 None=从未上报, 品牌, 型号)
#
# code 带 `DEMO-` 前缀（2026-11-12）：**这是为了不和现场台账撞号**。
# `import_storage_equipment` 从设备清单导入时，也用 CONV-01 / LIFT-01 /
# STACKER-01 这套编码（PREFIX 表按类型生成）。两边都从 01 起，于是：
#   · 库里有导入的真实台账时，跑本命令会把「双链输送机」改名成「入库输送线」、
#     把 CONV-09 设成急停、把 STACKER-01 设成故障 —— 直接改错现场数据；
#   · 而现场是按编号找设备的（"去看看 CONV-01"），编号含义被换掉最难发现。
# 前缀分开之后，两套数据可以共存于同一个库，谁也不覆盖谁。
#
# 品牌/型号是**虚构**的（2026-11-12）：真实台账的品牌列写着真实厂商名，
# 演示库留着它，截图、录屏、别人 clone 后跑的演示都会把第三方厂商名带出去。
DEMO_BRAND = "示例智能"
DEVICES = [
    ("DEMO-CONV-01", "入库输送线", EquipmentType.CONVEYOR, None,
     EquipmentStatus.ONLINE, 0, DEMO_BRAND, "CV-100"),
    ("DEMO-CONV-02", "出库输送线", EquipmentType.CONVEYOR, None,
     EquipmentStatus.ONLINE, -300, DEMO_BRAND, "CV-100"),   # 5 分钟前 → 界面判 timeout
    ("DEMO-LIFT-01", "提升机", EquipmentType.LIFT, None,
     EquipmentStatus.ONLINE, 0, DEMO_BRAND, "LF-200"),
    ("DEMO-SHUTTLE-01", "四向车 1 号", EquipmentType.SHUTTLE, 1,
     EquipmentStatus.ONLINE, 0, DEMO_BRAND, "SC-400"),
    ("DEMO-STACKER-01", "堆垛机 1 号", EquipmentType.STACKER, 2,
     EquipmentStatus.FAULT, 0, DEMO_BRAND, "SK-2200"),        # 故障但心跳还在：状态 ≠ 心跳
    ("DEMO-DEPAL-01", "拆码垛机器人", EquipmentType.DEPALLETIZER, None,
     EquipmentStatus.ONLINE, 0, DEMO_BRAND, "DP-700"),
    ("DEMO-CONV-09", "检修中的输送线", EquipmentType.CONVEYOR, None,
     EquipmentStatus.ESTOP, None, DEMO_BRAND, "CV-100"),       # 急停且从未上报 → never
]

class Command(BaseCommand):
    help = "造 7 台 WCS 设备台账（幂等，含 estop / fault / 心跳三档样本）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        # 只刷心跳，**一个字都不改**（不动状态/名称/仓库/排号，也不新建设备）。
        #
        # 为什么要拆成两个动作：心跳类样本天然有保质期 —— 造数时 last_seen_at = now
        # 是对的，但验收发生在几分钟后，"online + 心跳正常"这一档就没有样本了。
        # 于是验收前要能"只刷新心跳"。若刷新心跳和重造状态是同一个命令，
        # 想只做一件就做不到 —— 而重造状态会让前端刚截的图与现状不符。
        parser.add_argument("--touch-heartbeat", action="store_true",
                            help="只刷新 last_seen_at，不动任何其他字段，也不新建设备")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        warehouse = Warehouse.objects.filter(code="WH-ASRS-01").first()
        if warehouse is None:
            self.stderr.write("缺 WH-ASRS-01 立库仓，先跑 seed_asrs")
            return

        created = updated = heartbeat_refreshed = 0
        # 被跳过的冲突条数：库里有同名台账、但不是演示样本。
        # 做成实例属性而不是 _report 的第 5 个参数：_report 已经被 dry-run 和
        # --touch-heartbeat 两条路径调用，再加参数要改三处调用点，容易漏。
        self.skipped_conflict = 0
        now = timezone.now()

        if opts["touch_heartbeat"]:
            self._touch_heartbeat(now)
            return
        with transaction.atomic():
            for code, name, etype, row, status, seen_offset, brand, model_no in DEVICES:
                seen = None if seen_offset is None else now + timedelta(
                    seconds=seen_offset)
                obj, is_new = WcsEquipment.objects.get_or_create(
                    code=code,
                    defaults={
                        "name": name, "equipment_type": etype,
                        "warehouse": warehouse, "serves_row": row,
                        "status": status, "last_seen_at": seen,
                        "brand": brand, "model_no": model_no,
                    })
                if is_new:
                    created += 1
                    self.stdout.write(f"  建 {code} {name}（{status}）")
                    continue
                # 已存在、但品牌不是演示品牌、名字也和本次定义不同 ——
                # 说明这条 code 在库里是**现场导入的台账**，不是我们建的演示样本。
                # 这种情况必须跳过：改它的名字/状态等于改错现场数据，
                # 而现场是按编号找设备的（"去看看 CONV-01"），编号含义被换掉最难发现。
                # 判据用两个字段同时不符，是为了避开"用户手工改过名称"这种正常情况。
                if obj.brand != brand and obj.name != name:
                    self.skipped_conflict += 1
                    self.stderr.write(
                        f"  ⚠ 跳过 {code}：库里已有「{obj.name}」（品牌 {obj.brand!r}），"
                        f"不像演示数据，不覆盖")
                    continue
                # 已存在：只对齐"验收要用到的字段"，不碰用户可能手工改过的备注等
                changed = []
                for field, value in (("name", name), ("equipment_type", etype),
                                     ("warehouse", warehouse), ("serves_row", row),
                                     ("status", status), ("last_seen_at", seen),
                                     ("brand", brand), ("model_no", model_no)):
                    if getattr(obj, field) != value:
                        setattr(obj, field, value)
                        changed.append(field)
                if changed:
                    if changed == ["last_seen_at"]:
                        # 只刷新心跳：**这不是"不幂等"**，是样本数据每次重跑都把
                        # "正常/超时"两个样本对齐到"现在"。设备数不变才是幂等判据。
                        heartbeat_refreshed += 1
                        if not dry:
                            obj.save(update_fields=["last_seen_at"])
                    else:
                        updated += 1
                        if not dry:
                            obj.save()
                        self.stdout.write(f"  更新 {code}：{'/'.join(changed)}")
            # 报告必须在**回滚之前**读库：dry-run 里 `_report` 放到 with 外面
            # 会读到回滚后的空表，输出"0 台" —— 那是假数（第一版就是这样）。
            self._report(created, updated, heartbeat_refreshed, dry)
            if dry:
                transaction.set_rollback(True)

    def _touch_heartbeat(self, now):
        """只刷 last_seen_at。**不新建、不建/改任何其他字段。**

        只处理台账里已存在的设备：缺设备说明造数还没跑过，那是另一件事，
        悄悄补建会让"刷新心跳"这个动作产生新数据 —— 调用方以为只动了时间字段。
        """
        refreshed, missing = 0, []
        with transaction.atomic():
            for code, _name, _etype, _row, _status, seen_offset, _brand, _model in DEVICES:
                obj = WcsEquipment.objects.filter(code=code).first()
                if obj is None:
                    missing.append(code)
                    continue
                obj.last_seen_at = (None if seen_offset is None
                                    else now + timedelta(seconds=seen_offset))
                obj.save(update_fields=["last_seen_at"])
                refreshed += 1
        self.stdout.write(f"仅刷心跳：{refreshed} 台")
        if missing:
            self.stdout.write(f"  ⚠ 台账里没有这些设备，跳过（不新建）：{missing}")
        self._report(0, 0, refreshed, False)

    def _report(self, created, updated, heartbeat_refreshed=0, dry=False):
        from wcs.models import heartbeat_state

        rows = list(WcsEquipment.objects.order_by("code"))
        by_status = {}
        hb = {}
        for eq in rows:
            by_status[eq.status] = by_status.get(eq.status, 0) + 1
            state = heartbeat_state(eq)
            hb[state] = hb.get(state, 0) + 1
        prefix = "[dry-run 预计] " if dry else ""
        self.stdout.write(
            f"{prefix}wcs 设备 {len(rows)} 台："
            + " / ".join(f"{k} {v}" for k, v in sorted(by_status.items()))
            + f" / 心跳 " + " / ".join(f"{k} {v}" for k, v in sorted(hb.items())))
        self.stdout.write(
            f"本次：新增 {created} 台、字段更新 {updated} 台、"
            f"仅刷新心跳 {heartbeat_refreshed} 台（设备数不因此变化）")
        if getattr(self, "skipped_conflict", 0):
            # 跳过不是失败，但**必须说出来**：否则"我跑了 seed，怎么只有 3 台"
            # 会被当成命令坏了，而实际是库里已有现场台账、被保护性跳过。
            self.stdout.write(self.style.WARNING(
                f"跳过 {self.skipped_conflict} 条：库里已有同编号的现场台账，"
                f"不用演示数据覆盖"))
