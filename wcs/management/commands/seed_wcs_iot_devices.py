"""把仓储设备台账里"要接控制的设备"补成南向设备（幂等）。

## 为什么要这个命令

台账（`wcs.WcsEquipment`）和南向设备（`openplatform.Device`）本来是两套数据：
台账从设备清单 .xls 导入，南向设备是 IoT 采集侧一台台配的。结果是
**170 条台账 vs 24 条南向设备，互相关联 0 条** —— 页面上看到堆垛机，
采集侧查不到它，两边对不上。

`Device.equipment` 这个外键早就建好了（`related_name='iot_devices'`），
但从没被写过。这个命令就是去写它：按台账里的接入方式，为每台
需要 WCS/IoT 的设备建一条南向设备，并挂上外键。

## 判据从哪来

不由这个命令判断"哪些设备该接" —— 那是台账字段 `control_access` 的事
（留空按类型兜底，见 `wcs.models.DEFAULT_CONTROL_ACCESS`）。
命令只认一个条件：`control_access in ('wcs', 'iot')`。

集成一句话：**台账定义"有哪些设备、要不要接"，南向定义"怎么接"。**

## 为什么不挂 `machine`

`Device` 有一条 CheckConstraint `iot_device_business_exclusive`：
一台南向设备**不能同时**挂生产机台和仓储设备。立库设备属于仓储侧，
所以这里 `machine` 一律留空、只挂 `equipment`。

## 幂等

按 `Device.code`（= 台账 code）get_or_create。重复跑不产生重复设备，
只把物模型/关联刷新成当前值。**不删除**台账里已没有的设备 ——
删了会连带丢掉采集数据与数据点绑定。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from openplatform.models import (AccessMode, DataType, Device, ThingModel,
                                 ThingProperty)
from wcs.models import ControlAccess, EquipmentType, WcsEquipment

#: 设备类型 → (物模型编码, 物模型名称, 类别)
#: 一个类型一个物模型：同类型设备的可采点相同，这是"模板 + 实例"的用法。
THING_MODELS = {
    EquipmentType.STACKER: ("TM-WCS-STACKER", "堆垛机", "立库设备"),
    EquipmentType.SHUTTLE: ("TM-WCS-SHUTTLE", "四向穿梭车", "立库设备"),
    EquipmentType.LIFT: ("TM-WCS-LIFT", "提升机", "立库设备"),
    EquipmentType.CONVEYOR: ("TM-WCS-CONVEYOR", "输送线", "立库设备"),
    EquipmentType.RGV: ("TM-WCS-RGV", "RGV 轨道车", "立库设备"),
    EquipmentType.AGV: ("TM-WCS-AGV", "AGV 搬运车", "立库设备"),
    EquipmentType.DEPALLETIZER: ("TM-WCS-DEPAL", "码垛/拆垛机器人", "立库设备"),
    EquipmentType.INSPECTION: ("TM-WCS-INSPECTION", "检测与识别设备", "立库设备"),
}

#: 每个立库设备物模型的属性（identifier, 名称, 类型, 单位）
#:
#: 只放 4 个点，是因为这 4 个正好对应 WCS 派工要用的四件事：
#: 能不能干（status）、在干什么（task_no）、在哪（position）、为什么不能干（fault_code）。
#: 加更多点要先问"这台设备的哪些数会被谁用"—— 采了没人看的点只是噪声。
PROPERTIES = [
    ("status", "运行状态", DataType.ENUM, "", AccessMode.R),
    ("task_no", "当前任务号", DataType.STRING, "", AccessMode.R),
    # 下发点与上报点是**两个点位**（2026-11-12）：
    # task_no 是设备自己报的"我在干哪张任务"，wcs_task 是我们写进去的
    # "派给你的任务是哪张"。合成一个点会变成读写同一地址 —— 设备刚写完状态，
    # 我们又把指令写进去，两边互相覆盖，而且不报错。
    #
    # 类型用 INT 而不是 STRING：Modbus 寄存器只有 16/32 位整型，没有字符串。
    # 所以下发的是**任务序号**（WarehouseTask.pk），而任务号（WT-…）记在
    # DeviceCommand.ref 里 —— 现场拿到数字，系统能反查到单号。
    ("wcs_task", "下发任务序号", DataType.INT, "", AccessMode.RW),
    ("position", "当前位置", DataType.STRING, "", AccessMode.R),
    ("fault_code", "故障码", DataType.STRING, "", AccessMode.R),
]

#: status 的枚举值。与 `wcs.EquipmentStatus` 的在线/离线语义对齐，
#: 但这里多一个 running/idle —— 采集侧的"运行中"和 WCS 的"在线"不是一回事：
#: 一台在线但没任务的堆垛机，对排产来说等于空闲，对运维来说等于健康。
STATUS_ENUM = {"0": "停机", "1": "运行", "2": "空闲", "9": "故障"}

#: 检测与识别设备的点不一样（2026-11-12）。
#:
#: 它不接任务、不移动，只回答"这一件合不合格"。沿用执行设备那 4 个点，
#: 会造出 task_no / position 两个永远空的列 —— 而空列会被读成"没采到数"，
#: 而不是"这个概念对它不存在"。
PROPERTIES_INSPECTION = [
    ("status", "工作状态", DataType.ENUM, "", AccessMode.R),
    ("result", "检测结果", DataType.ENUM, "", AccessMode.R),
    ("measured_value", "测量值", DataType.FLOAT, "", AccessMode.R),
    ("fault_code", "故障码", DataType.STRING, "", AccessMode.R),
]

RESULT_ENUM = {"0": "待检", "1": "合格", "2": "不合格"}


def properties_for(equipment_type):
    if equipment_type == EquipmentType.INSPECTION:
        return PROPERTIES_INSPECTION
    return PROPERTIES


def enum_for(identifier):
    if identifier == "status":
        return STATUS_ENUM
    if identifier == "result":
        return RESULT_ENUM
    return None


class Command(BaseCommand):
    help = "为仓储设备台账里需要接控制的设备补建南向设备（幂等）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只统计将建多少，不写库")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]

        targets = list(
            WcsEquipment.objects
            .filter(control_access__in=[ControlAccess.WCS, ControlAccess.IOT])
            .order_by("code"))

        if not targets:
            # 空集合不是"成功"，是"口径没生效"—— 大概率是迁移没跑或字段没回填。
            # 这里明说一句，避免有人跑完看到 0 台还以为已经补齐了。
            self.stderr.write(
                "没有任何设备标记为需要接入。先确认 wcs.0006 迁移已应用、"
                "且台账的 control_access 不是空串（留空时由 save() 按类型兜底）。")
            return

        self.stdout.write(f"需要接入的设备：{len(targets)} 台")
        by_type = {}
        for eq in targets:
            by_type[eq.equipment_type] = by_type.get(eq.equipment_type, 0) + 1
        for etype, n in sorted(by_type.items(), key=lambda kv: -kv[1]):
            self.stdout.write(f"  {etype:<14} {n}")

        if dry:
            self.stdout.write(self.style.WARNING("\n--dry-run：未写库"))
            return

        models_created = 0
        devices_created = 0
        devices_updated = 0
        skipped_type = []

        with transaction.atomic():
            for etype in sorted(by_type):
                spec = THING_MODELS.get(etype)
                if spec is None:
                    skipped_type.append(etype)
                    continue
                code, name, category = spec
                tm, is_new = ThingModel.objects.get_or_create(
                    code=code,
                    defaults={"name": name, "category": category,
                              "description": f"{name}的采集模板（立库侧，"
                                             f"由 WCS 或网关上报）"})
                if is_new:
                    models_created += 1
                # 属性按 identifier 补齐（幂等）：模板已存在时只补缺的点，
                # 不动已有点的单位与类型 —— 有人按现场改过就以现场为准。
                for sort, (ident, pname, dtype, unit, access) in enumerate(
                        properties_for(etype)):
                    ThingProperty.objects.get_or_create(
                        thing_model=tm, identifier=ident,
                        defaults={"name": pname, "data_type": dtype,
                                  "unit": unit, "sort": sort, "access": access,
                                  "enum_values": enum_for(ident)})

            # 建设备放在物模型之后：Device.thing_model 是 PROTECT，必须先有模板。
            for eq in targets:
                spec = THING_MODELS.get(eq.equipment_type)
                if spec is None:
                    continue
                tm = ThingModel.objects.get(code=spec[0])
                obj, is_new = Device.objects.get_or_create(
                    code=eq.code,
                    defaults={"name": eq.name, "thing_model": tm,
                              "equipment": eq, "is_active": eq.is_active,
                              "scope_workshop": (eq.warehouse.workshop
                                                 if eq.warehouse_id else "")})
                if is_new:
                    devices_created += 1
                    continue
                # 已存在：只对齐"由台账决定"的字段。地址/协议/令牌是采集侧配的，
                # 这里碰它们等于把现场配好的通讯参数冲掉。
                changed = []
                for field, value in (("name", eq.name), ("thing_model", tm),
                                     ("equipment", eq),
                                     ("is_active", eq.is_active)):
                    if getattr(obj, field) != value:
                        setattr(obj, field, value)
                        changed.append(field)
                if changed:
                    # 不用把 updated_at 塞进 update_fields：auto_now 字段
                    # 在 update_fields 里显式列出反而会被当成普通字段写。
                    obj.save(update_fields=changed)
                    devices_updated += 1

        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("=== 统计 ==="))
        self.stdout.write(f"  新建物模型        {models_created}")
        self.stdout.write(f"  新建南向设备      {devices_created}")
        self.stdout.write(f"  更新南向设备      {devices_updated}")
        self.stdout.write(f"  台账已接入合计    "
                          f"{Device.objects.exclude(equipment=None).count()} 台")
        if skipped_type:
            self.stdout.write(self.style.WARNING(
                f"  跳过（无物模型定义）{skipped_type}"))
        self.stdout.write(
            "\n下一步：在「开放平台 → 南向对接」给这些设备配网关/地址，"
            "或在 8000 演示环境用模拟器上报。")
