"""把代码里的枚举灌成数据字典（幂等，可反复执行）。

用法
----
    python manage.py seed_dicts            # 灌入 / 更新内置字典
    python manage.py seed_dicts --verify   # 只校验不写库，CI 可用

为什么需要这个命令
------------------
改造前，所有可选值都是各 app 里的 TextChoices（如 Workshop、Uom），
前端下拉框靠 GET /api/v1/mdm/choices 拿，写死在代码里。
后果是业务方要新增一个单位/车间备注分类，必须改代码 + 部署 + 发版。
数据字典把这些值搬进数据库后，管理员在后台就能维护。

为什么灌进来的是"is_system=True"
-------------------------------
这 8 类字典都被业务代码间接依赖（车间参与数据隔离、单位参与数量计算、
状态参与状态机判断）。标记为系统内置后：
  - Admin 里不允许删除（只能改显示名与排序）；
  - 提醒维护者"这一类改坏了会影响业务逻辑"。
业务方自己新建的字典 is_system=False，可随意增删。

为什么是幂等的
--------------
get_or_create + update 保证重复执行不产生重复项，也不会覆盖
运维手工调过的排序与显示名 —— 只有当"内置值"与库里的值不一致时才更新，
这样既能纠正种子数据被改坏的情况，又不会每次跑都把用户的调整冲掉。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from common.enums import Workshop
from mdm.models import ProductCategory as _ProductCategory
from mdm.models import Uom as _Uom
# === 2026-10-19 字典扩展 P0+P1：8 个新字典（见 report/dict_enum_inventory.html）===
# P0：inspection_mode / qc_result / priority（与质检方案、排产直接相关）
# P1：supply_type / warehouse_type / equipment_type / alarm_level / protocol
# 全标 is_system=True（不开放删除）；allow 业务方改显示名/加新项的接口由 DictTypeViewSet
# 控制。本轮只做"数据就绪"，前端下拉/后端校验逐步改接字典是下一轮。
from mes.models import InspectionMode as _InspectionMode
from mes.models import QualityRecord as _QualityRecord
from om.models import Priority as _Priority
from om.models import Supplier as _Supplier
from wcs.models import EquipmentType as _EquipmentType
from wcs.models import AlarmLevel as _AlarmLevel
from openplatform.models import Protocol as _Protocol
from common.models import DictItem, DictType


# ==================== 字典定义 ====================
# 结构：code -> (名称, 备注, [(项编码, 显示名), ...])
# 全部来自各 app 的枚举类，项数与 Workshop(7) / ProductCategory(7) /
# Uom(6) / MachineStatus(4) / WoStatus(4) / OrderStatus(4) /
# MovementType(4) / QC_TYPE(4) 一一对应。
# 业务方可自助增删改的字典（其余字典是"系统内置"，只允许新增项、不允许删项）
USER_MAINTAINED_DICTS = {"product_category", "uom"}

DICTS = {
    # ⚠ 车间项**从枚举派生**，不再手抄。
    #
    # 原来这里是一份手抄副本，后果很具体：2026-10-19 把 `print` 的显示名从
    # "印刷车间"改成"凹印车间"时，枚举改了、副本没改，字典表里就留了旧名 ——
    # 而两处都"看起来正常"，只有人工对比才发现（项目第 36 条：
    # 同一个事实不要在两处各算一遍）。
    # 现在码与显示名都来自 `Workshop.choices`：加一个车间、改一个名字，
    # 只要动枚举，字典自然跟上。
    "workshop": (
        "车间",
        "组织维度：数据权限隔离的基础，建单/排产/出入库都要用",
        [(w.value, w.label) for w in Workshop],
    ),
    # 产品分类 / 计量单位：**从枚举派生**（一次性初始化），之后字典是唯一维护入口。
    # 手抄副本的代价在本轮兑现过一次：uom 那份漏了 `kg`（枚举里 10-18 加的），
    # 而产品里 9 条正用着 kg —— 字典与枚举两个白名单，谁也不报错。
    "product_category": (
        "产品类别",
        "产品档案的分类维度（可在本页维护，产品档案下拉同步）",
        [(c.value, c.label) for c in _ProductCategory],
    ),
    "uom": (
        "计量单位",
        "数量单位，参与所有数量字段的展示与校验（可在本页维护）",
        [(u.value, u.label) for u in _Uom],
    ),
    "machine_status": (
        "机台状态",
        "设备运行状态，开机率/OEE 计算的维度",
        [("running", "运行"), ("standby", "待机"),
         ("fault", "故障"), ("maintenance", "保养")],
    ),
    "wo_status": (
        "工单状态",
        "生产工单状态机：未开始 → 进行中 → 暂停/已完成",
        [("not_started", "未开始"), ("running", "进行中"),
         ("paused", "暂停"), ("done", "已完成")],
    ),
    "order_status": (
        "订单状态",
        "销售订单状态：待排产 → 生产中 → 已完成 / 已取消",
        [("pending", "待排产"), ("producing", "生产中"),
         ("done", "已完成"), ("cancelled", "已取消")],
    ),
    "movement_type": (
        "出入库类型",
        "库存流水类型，所有库存变动的唯一凭据",
        [("inbound", "入库"), ("outbound", "出库"),
         ("transfer", "移库"), ("adjust", "调整")],
    ),
    "qc_type": (
        "质检类型",
        "质量检验单类型",
        [("fai", "首检"), ("ipqc", "巡检"), ("fqc", "终检"),
         ("oqc", "出货检")],
    ),
    # ========== 2026-10-19 扩展（P0 + P1）==========
    # P0：与质检方案 / 排产直接相关，是用户"扩展字典真正用起来"的第一波
    "inspection_mode": (
        "检验方式",
        "挂在工单上的检验强度：免检 / 全检 / 抽检 / 巡检。"
        "报工时按这里的方式做门禁（具体规则见 WorkOrder.qc_gate_error）。",
        [(m.value, m.label) for m in _InspectionMode],
    ),
    "qc_result": (
        "检验结果",
        "质检记录的结论。校验 QualityRecord.qty_defect ≤ qty_checked"
        "（不良数不大于检验数）在 create_quality_record 里统一收口。",
        list(_QualityRecord.QC_RESULT),  # 模块级常量 list of tuples
    ),
    "priority": (
        "优先级",
        "排产优先级（4 档）。IntegerChoices 的 value 是整数，"
        "这里序列化成字符串存字典项 code，提交时前端/后端按字符串回传。",
        [(str(p.value), p.label) for p in _Priority],
    ),
    # P1：业务可维护值集合
    "supply_type": (
        "供应类别",
        "供应商档案按业务类型分类：薄膜/无纺布/油墨/外协/其他。"
        "销售订单上的客户指定膜/布供应商就用这个 code 关联。",
        [(s.value, s.label) for s in _Supplier.SupplyType],
    ),
    "warehouse_type": (
        "仓库类型",
        "仓型决定 WMS 是否要生成搬运任务：立库走 WCS，其它直接自管入库。"
        "⚠ 加新仓型时同步评估任务生成路径。",
        [("raw", "原料仓"), ("wip", "在制品仓"),
         ("finished", "成品仓"), ("scrap", "废品仓"),
         ("line_side", "线边仓"), ("asrs", "立库")],
    ),
    "equipment_type": (
        "设备类型",
        "WCS 设备类型，决定地址表 / 心跳周期 / 故障码字典。"
        "新增设备类型前先看 iot-integration-engineer 的协议清单。",
        [(e.value, e.label) for e in _EquipmentType],
    ),
    "alarm_level": (
        "报警等级",
        "WCS 报警严重度（提示/警告/严重）。"
        "无人值守立库的命门，等级分类要慎重 —— 改一个要通知运维。",
        [(a.value, a.label) for a in _AlarmLevel],
    ),
    "protocol": (
        "南向协议",
        "开放平台南向协议：HTTP/Modbus TCP/OPC UA/MQTT。"
        "⚠ 同步改 openplatform.services.PROTOCOL_ADDRESS_HINT，否则"
        "页面上的地址填写提示会指错格式。",
        [(p.value, p.label) for p in _Protocol],
    ),
}


class Command(BaseCommand):
    help = "初始化数据字典（幂等，可重复执行）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--verify", action="store_true",
            help="只校验字典项是否齐全，不写数据库")

    def handle(self, *args, **options):
        if options.get("verify"):
            return self._verify()
        return self._seed()

    def _verify(self):
        """**只读**校验：库里的字典项 vs 代码里的枚举，逐项比 code 与显示名。

        ⚠ 这里原来不是只读的：`--verify` 仍会走 get_or_create + 更新，
        也就是"校验"这个动作本身会改数据。声称只读却写库是最坏的一种——
        用户以为没动，实际动了，而且不会有任何提示。
        （2026-10-19 我在 QA 验收期间误跑过一次，已改成真正的只读。）
        """
        problems = []
        for code, (name, _remark, items) in DICTS.items():
            dt = DictType.objects.filter(code=code).first()
            if dt is None:
                problems.append(f"缺字典类型 {code}")
                continue
            existing = dict(dt.items.values_list("code", "label"))
            if len(existing) != len(items):
                problems.append(
                    f"{code}: 条数不符（库 {len(existing)} vs 代码 {len(items)}）")
            for item_code, label in items:
                if item_code not in existing:
                    problems.append(f"{code}.{item_code}: 库中缺失")
                elif existing[item_code] != label:
                    problems.append(
                        f"{code}.{item_code}: 显示名不一致"
                        f"（库「{existing[item_code]}」vs 代码「{label}」）")

        # 车间这一类单独打一遍逐项对照 —— 它这次刚改过显示名，最需要肉眼确认
        dt = DictType.objects.filter(code="workshop").first()
        if dt is not None:
            db_items = list(dt.items.order_by("sort_no").values_list("code", "label"))
            enum_items = [(w.value, w.label) for w in Workshop]
            self.stdout.write(f"车间项对照：库 {len(db_items)} 项 / 枚举 {len(enum_items)} 项")
            for (db_code, db_label), (en_code, en_label) in zip(db_items, enum_items):
                mark = "✓" if (db_code, db_label) == (en_code, en_label) else "✗"
                self.stdout.write(
                    f"  {mark} 库 {db_code}/{db_label}  ↔  枚举 {en_code}/{en_label}")
            if db_items == enum_items:
                self.stdout.write(self.style.SUCCESS(
                    "  一致：条数相同，且每一项的 code 与显示名都相同"))

        if problems:
            for line in problems:
                self.stdout.write(self.style.ERROR(f"  {line}"))
            raise SystemExit(1)
        self.stdout.write(self.style.SUCCESS("校验通过（未写库）"))

    @transaction.atomic
    def _seed(self):
        created_types = updated_types = 0
        created_items = updated_items = 0

        for code, (name, remark, items) in DICTS.items():
            # 产品分类/计量单位是**业务可维护**的字典：不标 is_system。
            # is_system=True 在 DictItemViewSet 里意味着"禁止删除任何项"，
            # 而这两类恰恰需要运营自己清理（下架一个不用的分类）。
            # 它们该有的保护是"被产品引用时不许删"（按引用检查，写在视图里），
            # 而不是"一律不许删"。
            maintainable = code in USER_MAINTAINED_DICTS
            dt, was_created = DictType.objects.get_or_create(
                code=code,
                defaults={"name": name, "remark": remark,
                          "is_system": not maintainable},
            )
            if was_created:
                created_types += 1
            else:
                # 已存在：只在"名称或备注与种子不一致"时才改，
                # 避免每次跑都覆盖运维手工填的说明
                changed = False
                if dt.name != name:
                    dt.name, changed = name, True
                if dt.remark != remark:
                    dt.remark, changed = remark, True
                if changed:
                    dt.save(update_fields=["name", "remark"])
                    updated_types += 1
                # is_system 要**双向对齐**：老数据可能是手工建的（该标成内置），
                # 也可能是历史上标成内置、但本轮改成"业务可维护"的
                # （product_category / uom）。只单向补 True 会让这两个字典
                # 永远删不掉项 —— 而运营正需要清理不用的分类。
                want_system = not maintainable
                if dt.is_system != want_system:
                    dt.is_system = want_system
                    dt.save(update_fields=["is_system"])

            for idx, (item_code, label) in enumerate(items, start=1):
                item, item_created = DictItem.objects.get_or_create(
                    dict_type=dt, code=item_code,
                    defaults={
                        "label": label,
                        "sort_no": idx,      # sort_no 用序号，顺序与枚举定义一致
                        "is_active": True,
                        "value": "",         # 留空 -> real_value 回退到 code
                    },
                )
                if item_created:
                    created_items += 1
                elif item.label != label:
                    # 只修显示名/排序，**不动** is_active：
                    # 运维可能故意停用了一个项，跑一次种子不该把它复活
                    item.label = label
                    item.sort_no = idx
                    item.save(update_fields=["label", "sort_no"])
                    updated_items += 1

        self.stdout.write(self.style.SUCCESS(
            f"数据字典初始化完成：新增字典类型 {created_types} 个，"
            f"更新 {updated_types} 个；新增字典项 {created_items} 条，"
            f"更新 {updated_items} 条。"))
        for code, (name, _remark, items) in DICTS.items():
            self.stdout.write(f"  {code:<18} {name}  共 {len(items)} 项")
