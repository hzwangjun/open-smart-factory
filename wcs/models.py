"""WCS —— 设备控制层（输送线 / 提升机 / 四向车 / 堆垛机）。

## 为什么单独一个 app，而不是塞进 wms

1. 用户要求把仓储拆成 **WMS（业务单据 + 任务分配）** 和 **WCS（设备执行）** 两个模块，
   同一个 app 里两张表不叫分模块；
2. `wms` 已经有 6 张业务表，WCS 进来会让它变成"什么都管"的 app；
3. WCS 将来很可能**独立部署**（对接真实设备的那一层通常单独跑），分 app 才拆得开。

## 依赖方向：**只允许 wcs → wms，反过来不行**

WCS 会读 `wms.Location`（货位几何：排/列/层/深）和 `wms.WarehouseTask`（任务），
但 **wms 不许 import wcs 的任何东西**。理由不是洁癖：

一旦 `wms` 反向依赖 `wcs`，两个 app 就变成"必须一起部署、一起改"的一个大泥球 ——
而它们拆分的目的正是"设备层换代时业务层不用动"。
要传设备信息给 wms，用 `WarehouseTask.executor` 的字符串协议
（`wcs:<设备编号>`），不要 import 模型。
"""

from datetime import timedelta

from django.db import models
from django.utils import timezone

from common.models import OperatorMixin, TimestampMixin
from wms.models import Warehouse


class EquipmentType(models.TextChoices):
    """设备**种类**（这台是什么东西）。

    2026-10-21 扩充：加入 AGV / RGV / KBK 行吊 / 液压升降平台 / 货架系统。
    为什么必须补全而不是都塞进 OTHER：设备详情页的"规格参数"要按类型渲染不同字段
    （堆垛机看高度载重、输送线看长宽高、AGV 看负载速度导航），
    类型不细分就只能全部平铺，那等于没有详情。

    2026-11-12 按《物流仓储设备 术语》（国标编制说明）对齐名称，并补 INSPECTION：
    术语稿把「堆垛机 / 提升机 / 有轨穿梭车 / 输送设备 / 搬运设备 / 堆码装卸设备 /
    检测与识别设备」列为同级大类，其中检测与识别设备原本被我们混在 OTHER 里 ——
    而现场它有独立信号（外形检测、称重、扫码），要接采集，性质与"附件"完全不同。
    """

    CONVEYOR = "conveyor", "输送机"
    LIFT = "lift", "提升机"
    SHUTTLE = "shuttle", "四向穿梭车"
    STACKER = "stacker", "巷道堆垛机"
    DEPALLETIZER = "depalletizer", "码垛/拆垛机器人"
    AGV = "agv", "自动导引车（AGV）"
    RGV = "rgv", "有轨穿梭车（RGV）"
    INSPECTION = "inspection", "检测与识别设备"
    HOIST = "hoist", "悬挂起重机（KBK）"
    LIFTER = "lifter", "升降台"
    RACK = "rack", "货架"
    OTHER = "other", "其他辅助设备"


class EquipmentStage(models.TextChoices):
    """设备**作业环节**（它在仓库流程的哪一段干活）。

    为什么要在"种类"之外单开一维
    ---------------------------
    同一个种类会出现在不同环节：入库输送机和出库输送机都是 CONVEYOR，
    但一个在入库口、一个在出库口，故障时该找的人、该停的线都不一样。
    反过来，同一个环节里有多种设备：入库段有输送机、检测设备、提升机。

    所以「环节 × 种类」是两个正交维度，用一列枚举表达不了。
    这也是仓储行业的通行切法 —— AS/RS 的标准作业流就是
    入库 → 库内存储/调度 → 出库（《物流仓储设备 术语》把设备按功能段编号）。

    注意：**大部分设备的流向在清单里是缺的**。170 条台账里名称明写
    "入库/出库"的只有 12 条，其余归 SHARED（通用/未标注）。
    归 SHARED 不等于"它跨环节"，而是"我们不知道它属哪一段" ——
    这两件事在界面上必须区分得开：跨环节是事实，未标注是缺数据。
    """

    INBOUND = "inbound", "入库"
    STORAGE = "storage", "库内存储/调度"
    OUTBOUND = "outbound", "出库"
    SHARED = "shared", "通用/未标注"


#: 按设备种类给出的默认环节。
#:
#: 只对"位置由种类决定"的设备成立：堆垛机/四向车/RGV/货架一定在库内，
#: 输送机/提升机/检测设备既可能在入库段也可能在出库段 —— 一律 SHARED，
#: 再靠名称里的「入库/出库」字面去细分（见 default_stage）。
DEFAULT_STAGE = {
    EquipmentType.STACKER: EquipmentStage.STORAGE,
    EquipmentType.SHUTTLE: EquipmentStage.STORAGE,
    EquipmentType.RGV: EquipmentStage.STORAGE,
    EquipmentType.RACK: EquipmentStage.STORAGE,
    EquipmentType.CONVEYOR: EquipmentStage.SHARED,
    EquipmentType.LIFT: EquipmentStage.SHARED,
    EquipmentType.DEPALLETIZER: EquipmentStage.SHARED,
    EquipmentType.INSPECTION: EquipmentStage.SHARED,
    EquipmentType.AGV: EquipmentStage.SHARED,
    EquipmentType.HOIST: EquipmentStage.SHARED,
    EquipmentType.LIFTER: EquipmentStage.SHARED,
    EquipmentType.OTHER: EquipmentStage.SHARED,
}

#: 名称里出现这些词就判定流向。**只认字面，不猜**：
#: "一楼南侧的三合一提升机"到底是入库还是出库提升机，只有现场知道，
#: 猜错的代价比留空大 —— 留空还能被看见，猜错不会。
_INBOUND_WORDS = ("入库", "进货", "收货")
_OUTBOUND_WORDS = ("出库", "发货", "拣选")


def default_stage(equipment_type, name=""):
    """种类 + 名称 → 默认环节。

    名称优先于种类：一台"入库输送机"确实在入库段，这一条比类型更准。
    但名称里没有流向词时，退回按种类判（堆垛机 → 库内），再退回 SHARED。
    """
    text = name or ""
    if any(w in text for w in _INBOUND_WORDS):
        return EquipmentStage.INBOUND
    if any(w in text for w in _OUTBOUND_WORDS):
        return EquipmentStage.OUTBOUND
    return DEFAULT_STAGE.get(equipment_type, EquipmentStage.SHARED)


class ControlAccess(models.TextChoices):
    """这台设备**要不要通过控制系统接入**（2026-11-12）。

    为什么需要这个字段，而不是靠 `equipment_type` 在查询里现算
    --------------------------------------------------------
    「仓储设备」页原来把清单里的 170 行全列出来 —— 货架、显示屏、触摸屏、
    称重模块、KBK 行吊都在里面。它们的共同点是**不联网、不受控**：
    没有 PLC、没有通讯口、WCS 不会给它们下任务，IoT 也采不到数。
    把它们和堆垛机混在一张表里，用户看到的"设备"有一半是资产卡片，
    而这一页真正要回答的是"**哪些设备我接得进来、控得住**"。

    两种接入路径要分开，因为它们的对接方式完全不同：
      · WCS：我们给设备下发任务（堆垛机/四向车/提升机/输送线/RGV/AGV），
             读回执判断是否到库 —— 数据是"任务级"的；
      · IoT：只采状态与参数（纯监测类），不下发指令 —— 数据是"点位级"的。
    合成一个布尔值就丢掉了"谁下指令"这个信息，而现场第一个问的就是它。
    """

    WCS = "wcs", "WCS 调度"
    IOT = "iot", "IoT 采集"
    NONE = "none", "不接入"


#: 按设备类型给出的**默认**接入方式。
#:
#: 为什么按类型给默认值，而不是让人逐台填：170 台逐台选三选一，第一次录完
#: 就不会有人再维护；而"输送线接 WCS、货架不接入"这件事本身就是类型属性。
#: 真正需要逐台判断的（比如某段输送线是纯机械无 PLC）由 `control_access`
#: 单台覆盖 —— 字段留空时这里兜底，填了就以填的为准。
DEFAULT_CONTROL_ACCESS = {
    EquipmentType.STACKER: ControlAccess.WCS,
    EquipmentType.SHUTTLE: ControlAccess.WCS,
    EquipmentType.LIFT: ControlAccess.WCS,
    EquipmentType.RGV: ControlAccess.WCS,
    EquipmentType.CONVEYOR: ControlAccess.WCS,
    EquipmentType.AGV: ControlAccess.WCS,
    EquipmentType.DEPALLETIZER: ControlAccess.WCS,
    # 检测与识别设备（外形检测/称重/扫码）接 **IoT 而非 WCS**：
    # 它只**报结果**（合格/超差/重量/条码），不接任务也不执行动作。
    # 归到 WCS 会让派工逻辑以为它可以被派单 —— 而它连"动"都不会。
    EquipmentType.INSPECTION: ControlAccess.IOT,
    # 纯机械 / 无通讯口 —— 留在台账里当资产，但不进"接入设备"列表
    EquipmentType.HOIST: ControlAccess.NONE,
    EquipmentType.LIFTER: ControlAccess.NONE,
    EquipmentType.RACK: ControlAccess.NONE,
    EquipmentType.OTHER: ControlAccess.NONE,
}


def default_control_access(equipment_type):
    """类型 → 默认接入方式。未知类型按"不接入"处理。

    为什么不默认成 WCS：默认"接入"会让一张没核对过的清单凭空多出几百台
    "应该接进来"的设备，而它们从没接过 —— 假绿比缺数据更难发现。
    """
    return DEFAULT_CONTROL_ACCESS.get(equipment_type, ControlAccess.NONE)


class EquipmentLatestPosition(models.Model):
    """Latest position only; expiration is evaluated at read time."""
    code = models.CharField(max_length=64, primary_key=True)
    x = models.FloatField()
    y = models.FloatField()
    z = models.FloatField(default=0)
    source = models.CharField(max_length=64, default='unknown')
    timestamp = models.FloatField(db_index=True)


class EquipmentPositionSample(models.Model):
    """设备有界轨迹。设备编号可变，历史只跟随该设备的主键。"""
    equipment = models.ForeignKey("WcsEquipment", on_delete=models.CASCADE,
                                  related_name="position_samples", db_index=False)
    source = models.CharField(max_length=64)
    timestamp = models.FloatField()
    x = models.FloatField()
    y = models.FloatField()
    z = models.FloatField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["equipment", "source", "timestamp"],
                                    name="wcs_position_source_time"),
        ]
        indexes = [
            models.Index(fields=["equipment", "timestamp", "id"], name="wcs_position_prune"),
        ]


class LibraryKind(models.TextChoices):
    """所属库区。

    为什么不用 `warehouse` 外键顶替：仓库表里是**库存意义上的仓**
    （成品仓/线边仓/原料仓），而立库是**物理建筑**——一个立库里可能有多个仓，
    且车间里的 KBK/液压平台根本不属于任何仓。语义不同，不硬套。
    """

    STACKER = "stacker", "堆垛机库"
    MULTI = "multi", "料箱多穿库"
    WORKSHOP = "workshop", "车间/库前接驳"


class EquipmentStatus(models.TextChoices):
    """设备状态。

    **`estop` 必须单独一档，不能并进 `fault`**：
    急停是**人按的**（处置 = 到现场复位），故障是**设备坏的**（处置 = 维修）。
    合并成一个值，现场就分不清该找谁；而且"人按了急停"这件事事后无法追溯 ——
    它的价值恰恰在于"这是人为动作，不是设备异常"。
    """

    ONLINE = "online", "在线"
    OFFLINE = "offline", "离线"
    FAULT = "fault", "故障"
    MANUAL = "manual", "手动"
    ESTOP = "estop", "急停"


class StatusSource(models.TextChoices):
    """状态是谁改的（可追溯性的落点）。

    为什么需要这一档
    ----------------
    本模块原来有一条裁定：「心跳超时不自动改 status」，理由是**无法追溯**——
    "是设备自己报的、是人按的、还是后台任务改的，三者混在一个字段里"。
    2026-10-24 用户批准「采集值反写设备状态」后，自动改状态成了既定需求，
    于是把那条裁定真正要的东西（可追溯）补上：`status` 旁边记住**谁改的**。

    ⇒ 规矩没变松，只是补齐了让它成立的前提。
       `status_changed_at` 回答"什么时候"，本字段回答"谁/因为什么"。

    人工在后台改 `status` 时**不需要手填**：`save()` 发现状态变了而调用方
    没有显式声明来源，就自动记为 `manual`（见 `WcsEquipment.save()`）。
    """

    MANUAL = "manual", "人工"
    IOT = "iot", "采集"
    TIMEOUT = "timeout", "心跳超时"


# 心跳超时阈值（秒）。**只影响界面显示，不改 status** —— 理由见 heartbeat_state。
HEARTBEAT_TIMEOUT_SECONDS = 90


class WcsEquipment(TimestampMixin, OperatorMixin):
    """设备台账（一台真实设备 / 一段输送线）。

    `serves_row` 为什么是整数不是外键
    --------------------------------
    排只是 `wms.Location.row` 的一个取值，不是独立实体。等真有产线布局数据、
    再决定要不要建 `Aisle`（巷道）实体 —— **现在建 Aisle 只有一张空表**，
    而且形状大概率要按真实布局改，改一次白改一次。

    `warehouse` 可空：不在立库里的设备（车间输送线、拆码垛）本来就不属于任何仓。
    """

    code = models.CharField("设备编号", max_length=64, unique=True,
                            help_text="如 CONV-01 / LIFT-01 / SHUTTLE-01 / STACKER-01")
    name = models.CharField("设备名称", max_length=128)
    equipment_type = models.CharField("设备类型", max_length=16,
                                      choices=EquipmentType.choices,
                                      db_index=True)
    stage = models.CharField(
        "作业环节", max_length=8, choices=EquipmentStage.choices,
        blank=True, db_index=True,
        help_text="留空 = 按名称与类型自动判定（名称含入库/出库优先）；"
                  "判不出来就记「通用/未标注」，不猜流向")
    control_access = models.CharField(
        "接入方式", max_length=8, choices=ControlAccess.choices,
        blank=True, db_index=True,
        help_text="留空 = 按设备类型自动判定（输送线/提升机/四向车等接 WCS，"
                  "货架/行吊/附件不接入）。只有「这台和同类型不一样」时才填")
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, null=True, blank=True,
        verbose_name="所属仓", related_name="wcs_equipments",
        help_text="立库里的设备填它；车间输送线/拆码垛可留空")
    serves_row = models.PositiveIntegerField(
        "服务排号", null=True, blank=True,
        help_text="四向车/堆垛机跑哪一排；输送线/提升机留空")
    is_active = models.BooleanField("启用", default=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    # ---------- 规格参数（2026-10-21，来源：设备清单）----------
    # 与上面那些"运行态"字段分开放：这些是**买回来就不变**的属性，
    # 运行态（status/last_seen_at）是会变的。混在一起会让"改规格"和"设备状态变了"
    # 在日志里长得一样，出问题时分不清。
    brand = models.CharField("品牌", max_length=64, blank=True,
                             help_text="填写设备制造商品牌")
    model_no = models.CharField("型号", max_length=64, blank=True,
                                help_text="清单里没有的留空，不要填「/」")
    library = models.CharField("所属库区", max_length=16,
                               choices=LibraryKind.choices,
                               default=LibraryKind.WORKSHOP, db_index=True)
    location_desc = models.CharField(
        "安装位置", max_length=64, blank=True,
        help_text="清单里的分区，如「一楼北侧」「二楼南侧」「2 号巷道」")
    # spec 用 JSON 而不是几十个稀疏列：不同设备参数完全不同
    # （堆垛机=高度/载重/深位；输送线=长宽高/承载；AGV=负载/门架/速度/导航），
    # 开宽表会 80% 是空列，而且每加一种设备就要一次迁移。
    spec = models.JSONField(
        "规格参数", default=dict, blank=True,
        help_text="按类型不同的键值对，如 {height_mm:22175, load_kg:1000}"
                  "；前端按 equipment_type 选择渲染哪些键")
    qty_note = models.CharField(
        "数量备注", max_length=64, blank=True,
        help_text="批量件用：如「共 180 台，本行 1 条」。一物一码的设备留空")

    # ---- 状态（D3）----
    status = models.CharField("状态", max_length=16,
                              choices=EquipmentStatus.choices,
                              default=EquipmentStatus.OFFLINE, db_index=True,
                              help_text="由采集或人工写入；只有 online/offline 可被采集改写，"
                                        "fault/manual/estop 只能人工切换")
    last_seen_at = models.DateTimeField("最后心跳", null=True, blank=True)
    status_changed_at = models.DateTimeField("状态变化时间", default=timezone.now)
    # 可追溯性的落点：谁改的状态。人工改时 save() 会自动记成 manual，
    # 采集反写显式记 iot，超时回落记 timeout。详见 StatusSource 的注释。
    status_source = models.CharField("状态来源", max_length=16,
                                     choices=StatusSource.choices,
                                     default=StatusSource.MANUAL, db_index=True)

    class Meta:
        verbose_name = "WCS 设备"
        verbose_name_plural = "WCS 设备"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} {self.name}（{self.get_status_display()}）"

    def save(self, *args, **kwargs):
        """状态变化时自动刷新 `status_changed_at`，并推断 `status_source`。

        为什么在 `save()` 里而不是只在 `set_status()` 里：admin / 脚本 / 以后的
        WCS 上报接口都会直接改字段，**只在一个入口维护时间戳，其余入口就会漏**，
        而漏了不报错 —— 界面上只是"这台设备的状态时间停在三小时前"。

        `status_source` 的推断规则（2026-10-24 加，配合采集反写）
        --------------------------------------------------------
        状态变了、但调用方**没有**在 `update_fields` 里声明 `status_source`
        ⇒ 说明调用方只是随手改了 status（后台表单、脚本、shell），
          按"人工"记。这样人工改动永远不会被伪装成设备上报。
        采集反写则显式把 `status_source` 放进 `update_fields`，声明自己是 iot。
        """
        # 接入方式与作业环节留空 = 按类型/名称兜底（2026-11-12）。
        # 为什么不写成字段的 database default：default 是**静态值**，而这里的
        # 默认值依赖 equipment_type 与 name —— 用 default 只会把 170 行全填成
        # 同一个值，而"输送线接 WCS、货架不接入"这件事会被悄悄抹平。
        backfilled = set()
        if not self.control_access:
            self.control_access = default_control_access(self.equipment_type)
            backfilled.add("control_access")
        if not self.stage:
            self.stage = default_stage(self.equipment_type, self.name)
            backfilled.add("stage")
        if backfilled:
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                # 调用方用 update_fields 只改一列时，必须把它们带上，
                # 否则这次 save 只写了 status/name，两列还是空 ——
                # 列表按这两列过滤时这台设备就会凭空消失。
                kwargs["update_fields"] = set(update_fields) | backfilled

        if self.pk:
            previous = (type(self).objects.filter(pk=self.pk)
                        .values_list("status", flat=True).first())
            if previous is not None and previous != self.status:
                self.status_changed_at = timezone.now()
                # 状态一变，`update_fields` 里必须带上它，否则这次 save 只写了
                # status，时间戳要等下一次 save 才落库（期间界面显示旧时间）
                update_fields = kwargs.get("update_fields")
                if update_fields is not None:
                    extra = {"status_changed_at"}
                    # 调用方没说来源 = 不是采集写的，记人工
                    if "status_source" not in set(update_fields):
                        self.status_source = StatusSource.MANUAL
                        extra.add("status_source")
                    kwargs["update_fields"] = set(update_fields) | extra
                elif "status_source" not in kwargs:
                    # 整行 save 且调用方没指定来源，同样按人工记
                    if self.status_source != StatusSource.MANUAL:
                        self.status_source = StatusSource.MANUAL
        super().save(*args, **kwargs)

    @property
    def heartbeat_timeout(self):
        """心跳是否超时（**只用于显示，不改 status**）。"""
        return heartbeat_state(self) == "timeout"

    def heartbeat_state(self, now=None):
        """``ok`` / ``timeout`` / ``never``（从来没有过心跳）。

        分成三档而不是两档：**"没上报过"和"上报过但断了"是两件事** ——
        新装设备还没接通时，报"离线"会让人以为它在正常工作然后掉线了。
        """
        return heartbeat_state(self, now)


def heartbeat_state(equipment, now=None):
    """心跳状态：``ok`` / ``timeout`` / ``never``。

    ⚠ **本函数自己绝不修改 `status`** —— 它只回答判断，写库由调用方负责。

    为什么"超时"和"offline"是两个概念
    --------------------------------
    超时是**观察结果**（我们没收到心跳），offline 是**事实声明**（设备确实离线了，
    可能是人拔了网线、也可能是计划停机）。两者不能互相推导 —— 这是本函数长期
    不改 status 的原因。

    2026-10-24 的变化（用户批准「采集值反写设备状态」后）
    --------------------------------------------------
    业务上确实需要"超时自动回落成 offline"。为了不让状态退回
    "三者混在一个字段里、无法追溯"，同一次改动加了 `status_source`：

      · 采集收到数据 → ``online``  + ``source=iot``
      · 心跳超时回落 → ``offline`` + ``source=timeout``
      · 人工改动     → 任意        + ``source=manual``

    ⇒ "超时是观察结果"这句话仍然成立：落到字段上的是 ``offline + timeout``，
      一眼看得出「这不是人判的，是我们没收到心跳」。
      本函数依然只判断、不写库；写库在 ``openplatform/status_bridge.py``。
    """
    if equipment.last_seen_at is None:
        return "never"
    now = now or timezone.now()
    if equipment.last_seen_at < now - timedelta(seconds=HEARTBEAT_TIMEOUT_SECONDS):
        return "timeout"
    return "ok"


# ==================== 设备报警 ====================
class IllegalTransition(Exception):
    """非法状态流转（与 mes.models 的同名异常语义一致，各自 app 自带一份，
    避免 wcs 为了一个异常类去依赖 mes）。"""

class AlarmLevel(models.TextChoices):
    INFO = "info", "提示"
    WARNING = "warning", "警告"
    CRITICAL = "critical", "严重"


class AlarmStatus(models.TextChoices):
    OPEN = "open", "未确认"
    ACKED = "acked", "已确认"
    CLEARED = "cleared", "已清除"


class EquipmentAlarm(TimestampMixin, OperatorMixin):
    """设备报警。

    ## 三个状态与两个时间戳为什么都要
    * `open`    设备/网关报了警，还没人看到 —— 现场最容易漏的就是这一档；
    * `acked`   有人确认"我知道了，正在处理"（`ack_at`/`ack_by` 留痕）；
    * `cleared` 报警条件消失/已处理（`cleared_at`）。
    只有"未确认"会持续提醒。**已确认 ≠ 已解决** —— 把两者合成一个状态，
    就会出现"有人点了一下，报警就从列表里消失，但设备还在响"。

    ## 同一条报警重复上报怎么办
    网关是周期性上报的（同一个 `alarm_code` 每分钟来一次）。
    如果每次都建一条，列表会被同一件事刷满，而"什么时候开始的"反而看不出来。
    所以上报走 upsert：**同一个设备 + 同一个 alarm_code 且未清除 → 更新那条**，
    已清除的才新建（那是新一次故障，必须能和上一次分开）。
    """

    alarm_no = models.CharField("报警编号", max_length=64, unique=True)
    equipment = models.ForeignKey(WcsEquipment, on_delete=models.PROTECT,
                                  verbose_name="设备", related_name="alarms")
    alarm_code = models.CharField("报警码", max_length=64, db_index=True)
    level = models.CharField("等级", max_length=16, choices=AlarmLevel.choices,
                             default=AlarmLevel.WARNING, db_index=True)
    message = models.CharField("报警内容", max_length=512)
    occurred_at = models.DateTimeField("发生时间", default=timezone.now,
                                       db_index=True)
    ack_at = models.DateTimeField("确认时间", null=True, blank=True)
    ack_by = models.CharField("确认人", max_length=64, blank=True)
    cleared_at = models.DateTimeField("清除时间", null=True, blank=True)
    status = models.CharField("状态", max_length=16,
                              choices=AlarmStatus.choices,
                              default=AlarmStatus.OPEN, db_index=True)

    class Meta:
        verbose_name = "设备报警"
        verbose_name_plural = "设备报警"
        ordering = ["-occurred_at", "-id"]
        indexes = [models.Index(fields=["status", "level"])]

    def __str__(self):
        return f"{self.alarm_no} {self.equipment.code} {self.alarm_code}"

    def ack(self, by=""):
        """确认（open → acked）。幂等：已确认再点一次不报错、也不改留痕。"""
        if self.status == AlarmStatus.CLEARED:
            raise IllegalTransition(
                f"报警 {self.alarm_no} 已清除，不能再确认")
        if self.status == AlarmStatus.ACKED:
            return self
        self.status = AlarmStatus.ACKED
        self.ack_at = timezone.now()
        self.ack_by = by
        return self

    def clear(self, by=""):
        """清除（open/acked → cleared）。

        未确认也能清除：现场经常是"故障自己恢复了"，这时没人点确认，
        但报警必须能收掉 —— 否则列表里永远挂着几条已经不成立的报警。
        """
        if self.status == AlarmStatus.CLEARED:
            return self
        self.status = AlarmStatus.CLEARED
        self.cleared_at = timezone.now()
        if not self.ack_by and by:
            self.ack_by = by
        return self
