"""物料搬运（MHS）模型：调度单 + 外部仓库存快照。

两个模型对应两条铁律：
  · `MaterialDispatch` —— 一次"要货/送货"的申请与回执，**一条单只对一个仓**；
  · `StockSnapshot`    —— 外部 WMS 的库存**只存快照**，物理上让扣减代码碰不到它。
"""

from django.db import models

from common.models import OperatorMixin, TimestampMixin
from mdm.models import Workshop
from wms.models import Warehouse


class BizType(models.TextChoices):
    ISSUE = "issue", "领料"
    RECEIPT = "receipt", "完工入库"
    DELIVERY = "delivery", "销售发货"
    RETURN = "return", "生产退料"


class DispatchDirection(models.TextChoices):
    INBOUND = "in", "入库"
    OUTBOUND = "out", "出库"


class DispatchStatus(models.TextChoices):
    PENDING = "pending", "待提交"
    SUBMITTED = "submitted", "已提交 WMS"
    EXECUTING = "executing", "执行中"
    DONE = "done", "已完成"
    FAILED = "failed", "失败"
    CANCELLED = "cancelled", "已取消"


class SourceType(models.TextChoices):
    WORK_ORDER = "work_order", "生产工单"
    SALES_ORDER = "sales_order", "销售订单"
    DISPATCH = "dispatch", "派工单"
    MANUAL = "manual", "手工"


class MaterialDispatch(TimestampMixin, OperatorMixin):
    """调度单。

    设计要点（每一条都有代价，不要随手改）
    --------------------------------------
    1. **一条单只对一个仓**。跨仓领料（线边 200 + 立库 800）拆成两条单，
       用 `request_no` 串起来。理由：跨系统的原子事务不存在，
       硬做就是"本地扣了、远端超时，再决定回不回滚"——没人维护得动。
       而且车间实际就是"一张领料单去一个仓"，拆开更贴近现实。
    2. **source_no 用字符串，不建外键**。这是有意的取舍：
       建外键就让本模块反向依赖 mes/om，防腐层立刻失效（换 WMS 时还是得改 MES）。
       代价是没法用数据库约束保证来源单存在——所以来源校验放在 service 层。
    3. **executed_qty 才是真执行量**。qty 是申请量，可能被 WMS 部分满足
       （库存不足时对方只发一部分）。回写业务字段（工单已领、订单已发）
       一律以 executed_qty 为准。
    """

    dispatch_no = models.CharField("调度单号", max_length=64, unique=True)
    # 同一"申请"拆成多条单时共用此号：LA-xxx 下有 MD-a(线边) + MD-b(立库)
    request_no = models.CharField("申请单号", max_length=64, blank=True, db_index=True)

    biz_type = models.CharField("业务类型", max_length=16, choices=BizType.choices)
    direction = models.CharField("方向", max_length=8,
                                 choices=DispatchDirection.choices)
    source_type = models.CharField("来源类型", max_length=16,
                                   choices=SourceType.choices,
                                   default=SourceType.MANUAL)
    source_no = models.CharField("来源单号", max_length=64, blank=True,
                                 db_index=True,
                                 help_text="来源单据号（工单号/订单号），字符串引用，不建外键")

    workshop = models.CharField("车间", max_length=32,
                                choices=Workshop.choices, blank=True, db_index=True)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT,
                                  verbose_name="库存源仓库",
                                  related_name="dispatches")

    # 目标库区：**执行时必须靠它选库位**，缺了就会扣错区。
    #
    # 为什么必须有这个字段（2026-10-18 修的缺陷）：
    #   可用量查询是按 (仓, 区) 聚合的，终端也显示到区（「淋膜线边仓 · 油墨区 85kg」），
    #   但执行时原来只取 `warehouse.locations.order_by("code").first()` ——
    #   **恒取仓内编码最小的库位**，与"哪个区有货"完全无关。
    #   结果是"账上有 85kg 油墨（在 A-02），领 20kg 却报 @A-01 可用 0"，
    #   而它的表现是"缺料"：一线会去补料/催采购，没人会想到是系统扣错了库位。
    zone = models.CharField(
        "库区", max_length=32, blank=True,
        help_text="目标库区（如 油墨区/膜区/无纺布区）；"
                  "空 = 未指定，执行时降级为取该仓第一个库位并记警告")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    unit = models.CharField("单位", max_length=16, blank=True)
    qty = models.DecimalField("申请数量", max_digits=12, decimal_places=2)
    executed_qty = models.DecimalField("执行数量", max_digits=12,
                                       decimal_places=2, default=0)

    status = models.CharField("状态", max_length=16,
                              choices=DispatchStatus.choices,
                              default=DispatchStatus.PENDING)
    # 外部 WMS 的单号：对账时凭它去对方系统查，比凭我们的单号可靠
    wms_doc_no = models.CharField("WMS 单号", max_length=64, blank=True)
    fail_reason = models.CharField("失败原因", max_length=256, blank=True)
    requested_at = models.DateTimeField("申请时间", null=True, blank=True)
    finished_at = models.DateTimeField("完成时间", null=True, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "调度单"
        verbose_name_plural = "调度单"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["request_no", "status"]),
            models.Index(fields=["source_type", "source_no"]),
        ]

    def __str__(self):
        return self.dispatch_no

    # ---------- 业务属性 ----------
    @property
    def is_local_source(self):
        """库存真值是否在本系统。执行路径全靠它分岔。"""
        return self.warehouse.is_local

    @property
    def outstanding_qty(self):
        """还没执行完的数量。"""
        return (self.qty or 0) - (self.executed_qty or 0)

    @property
    def is_open(self):
        """还是"活的"（可以被 WMS 继续执行/需要重试）。"""
        return self.status in (DispatchStatus.PENDING,
                               DispatchStatus.SUBMITTED,
                               DispatchStatus.EXECUTING)

    @property
    def can_submit(self):
        """已发送的单据等待回执，不能再次向仓库发送。"""
        return self.status == DispatchStatus.PENDING

    @classmethod
    def next_no(cls):
        """MD-日期-序号。走序列表 + 行锁，与 SalesOrder.next_no 同一套。"""
        from common.models import next_no

        return next_no("MD")


class StockSnapshot(models.Model):
    """外部 WMS 库存**快照**（只读缓存，永不参与扣减）。

    为什么单独一张表，而不是在 Inventory 上加个 is_mirror 标记
    --------------------------------------------------------
    因为"两套库存真值混在一张表里"是这类系统最典型的错误：
    一旦 A 系统写、B 系统也写，账对不上时**没有任何人能判定谁对**。
    物理隔离之后，扣减代码查的是 Inventory，它根本拿不到 StockSnapshot——
    不是靠人记得别用，而是**结构上做不到**。

    用途只有一个：外部 WMS 查不通时，机台终端还能显示"上次看到的数"，
    并且必须标注数据时间（`captured_at`），让人知道这数可能过期了。
    """

    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE,
                                  verbose_name="仓库",
                                  related_name="snapshots")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    quantity = models.DecimalField("快照数量", max_digits=12, decimal_places=2,
                                   default=0)
    captured_at = models.DateTimeField("快照时间")
    source = models.CharField("数据来源", max_length=32, blank=True,
                              help_text="哪个适配器/哪家 WMS 给的")

    class Meta:
        verbose_name = "外部库存快照"
        verbose_name_plural = "外部库存快照"
        unique_together = [("warehouse", "material_code")]
        ordering = ["warehouse", "material_code"]

    def __str__(self):
        return f"{self.warehouse.code}/{self.material_code}={self.quantity}"


class IssueStatus(models.TextChoices):
    """投料单状态。

    只有四态，不做"部分领料"这种中间态 —— 部分领用看 `issued_qty` 就够了，
    多一个状态就多一处要同步的地方，而"部分领料"和"已领料"在业务上
    都是"可以继续领"，没有分支差异。
    """

    DRAFT = "draft", "草稿"
    CONFIRMED = "confirmed", "可领料"
    ISSUED = "issued", "已领料"
    CLOSED = "closed", "已关闭"


class MaterialIssue(TimestampMixin, OperatorMixin):
    """生产投料单（material issue note）—— **BOM 驱动的"应投"清单**。

    ## 和 `MaterialDispatch`（领料/调度单）的分工

    ERP-A是两张单，我们照这个分工：
      · **投料单** = 按 BOM × 工序 × 计划量 算出**应投多少**，不扣库存；
      · **领料**   = 真去仓库领（`MaterialDispatch` / 本单的 `issue` 动作），扣库存。
    中间那张"领料差异表"就是拿本单的 `need_qty` 和 `issued_qty` 对差。

    为什么必须先有"应投"这一层：没有它，"该不该扣料"只能靠倒扣在完工时反算，
    而倒扣是**事后**的 —— 现场领料时没人知道该领多少，只能凭经验。
    倒扣保留为兜底（没领料就完工时按 BOM 反算）。

    ## 为什么不建到 `mes.DispatchList` 的外键

    `mes` 已经依赖 `mds`（报工时查领料单）。这里再反过来依赖 `mes` 就成环了。
    所以按本模块既有规矩用**单号字符串**（`dispatch_no` / `work_order_no`），
    代价是数据库保证不了来源单存在 —— 校验放在 service 层。
    """

    issue_no = models.CharField("投料单号", max_length=64, unique=True)
    dispatch_no = models.CharField("派工单号", max_length=64, db_index=True,
                                   help_text="字符串引用，不建外键（mes 已依赖 mds，反向会成环）")
    work_order_no = models.CharField("生产工单号", max_length=64, blank=True,
                                     db_index=True)
    workshop = models.CharField("车间", max_length=32, blank=True,
                                choices=Workshop.choices, db_index=True)
    #: 生成时的派工计划量 —— **口径快照**。派工单后来改计划量了，
    #: 这张单仍按生成时的量算，否则"应投"会跟着变，已领的对不上。
    plan_qty = models.DecimalField("计划量（快照）", max_digits=12,
                                   decimal_places=3, default=0)
    status = models.CharField("状态", max_length=16, choices=IssueStatus.choices,
                              default=IssueStatus.CONFIRMED)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "生产投料单"
        verbose_name_plural = "生产投料单"
        ordering = ["-created_at"]
        constraints = [
            # 一个派工单只允许一张投料单（重跑生成是幂等的）。
            # 放数据库而不是只靠代码：两个并发请求会同时通过"查有没有"再双双插入。
            models.UniqueConstraint(fields=["dispatch_no"],
                                    name="uniq_issue_per_dispatch"),
        ]

    def __str__(self):
        return f"{self.issue_no} {self.dispatch_no}"

    @property
    def pending_qty(self):
        """还没领的量（应投 − 实领）。差异表就看这个数。"""
        from decimal import Decimal

        return sum((Decimal(str(l.need_qty or 0)) - Decimal(str(l.issued_qty or 0))
                    for l in self.lines.all()), Decimal("0"))


class MaterialIssueLine(TimestampMixin):
    """投料单行 —— 一行 = 一个物料 × 一道工序。

    为什么一行绑一道工序：这是"按工序扣料"的落地点。
    同一个物料在两道工序被消耗（比如布在淋膜吃一次、制袋吃一次），
    在ERP-A的投料单明细里就是**两行、工序名不同**。
    """

    issue = models.ForeignKey(MaterialIssue, on_delete=models.CASCADE,
                              related_name="lines", verbose_name="投料单")
    seq = models.PositiveSmallIntegerField("序号", default=1)
    #: 在哪道工序投。允许空：BOM 行没标工序时，这行照样列出来（人看得见），
    #: 但不参与按工序倒扣 —— 与 `Bom.operation` 可空是同一套口径。
    operation = models.ForeignKey("mdm.Operation", null=True, blank=True,
                                  on_delete=models.PROTECT,
                                  related_name="issue_lines",
                                  verbose_name="工序")
    #: 来源 BOM 行（可追溯）。BOM 改了不该改动已经生成的投料单，所以 SET_NULL 不 CASCADE。
    bom_line = models.ForeignKey("mdm.Bom", null=True, blank=True,
                                 on_delete=models.SET_NULL,
                                 related_name="issue_lines",
                                 verbose_name="来源 BOM 行")
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    unit = models.CharField("单位", max_length=16, blank=True)
    need_qty = models.DecimalField("应投数量", max_digits=12, decimal_places=3,
                                   default=0)
    issued_qty = models.DecimalField("已领数量", max_digits=12, decimal_places=3,
                                     default=0)
    remark = models.CharField("备注", max_length=128, blank=True)

    class Meta:
        verbose_name = "投料单行"
        verbose_name_plural = "投料单行"
        ordering = ["seq", "id"]

    def __str__(self):
        return f"{self.issue.issue_no} {self.material_code}"

    @property
    def pending_qty(self):
        from decimal import Decimal

        return (Decimal(str(self.need_qty or 0))
                - Decimal(str(self.issued_qty or 0)))


# ==================== 搬运任务（MHS，2026-11-18）====================

class MoveDirection(models.TextChoices):
    """搬运方向 —— 与业务场景一一对应（见 docs/material_handling_assessment.md §2）。"""
    INBOUND = "inbound", "仓→车间（领料/上料）"
    OUTBOUND = "outbound", "车间→仓（下料/入库）"


class ExecutorType(models.TextChoices):
    """执行方式。

    ⚠ **必须区分"自动叉车"与"人工叉车"**
    （RCS-2000 文档 3.10 有"叉车通用流程"，说明 RCS 也管 AGV 叉车）。
    混成一个值的话，指标里"人搬的"和"设备搬的"会加在一起，
    准时率/效率无从比较 —— 一个 24 小时连轴转的设备和一个 8 小时班的人，
    放在同一张图里没有意义。
    """
    AUTO_AGV = "auto_agv", "自动 AGV"
    AUTO_RGV = "auto_rgv", "自动 RGV"
    AUTO_CONVEYOR = "auto_conveyor", "自动输送线"
    AUTO_FORKLIFT = "auto_forklift", "自动叉车（AGV 叉车）"
    MANUAL_FORKLIFT = "manual_forklift", "人工叉车"
    MANUAL_PERSON = "manual_person", "人工搬运"


class MoveStatus(models.TextChoices):
    """搬运任务状态机。

    draft → released → assigned → moving → arrived → confirmed
    任何非终态都可 → cancelled。

    为什么 arrived 与 confirmed 分开：
    arrived = 设备/人到了目的地（物理到位）；
    confirmed = 目的方**收货确认**（账才算清）。
    合成一个状态的话，人到了但没签字，任务就算完成，账实会差。
    """
    DRAFT = "draft", "草稿"
    RELEASED = "released", "已释放"
    ASSIGNED = "assigned", "已派单"
    MOVING = "moving", "搬运中"
    ARRIVED = "arrived", "已送达"
    CONFIRMED = "confirmed", "已确认"
    CANCELLED = "cancelled", "已取消"
    FAILED = "failed", "失败"


class ConfirmMode(models.TextChoices):
    """人工确认手段（用户 2026-11-18 明确主次）。

    PDA 为主：搬运工是移动状态，扫码天然带批次。
    纸质只用于系统崩溃期间保生产 —— 补录必须能追溯到人，且指标里单列，
    否则"应急通道"会变成日常偷懒的入口，数据质量无从判断。
    """
    PDA_SCAN = "pda_scan", "PDA 扫码"
    TABLET = "tablet", "平板点选"
    PAPER_FALLBACK = "paper_fallback", "纸质补录（应急）"


class MaterialMoveTask(TimestampMixin, OperatorMixin):
    """物料搬运任务（MHS / Material Handling System 的核心单据）。

    ## 层级（用户 2026-11-18 明确，不可越级）
    MOM 只把任务下发给 **WMS**；WMS 再找 WCS/RCS。
    本模型**不直接指挥设备**，`robot_task_code` 只是回执里的关联号。

    ## 为什么一条任务对应一个载具
    RCS 的调度单位是载具（托盘/料箱），不是单件物料。
    一托盘多料 = 一条任务 + 多条 `MaterialMoveTaskLine`，
    这与 RCS 的 `carrier/bind` + `matLabel/bind`（多标签绑同一载具）一致。

    ## 期望仓 vs 实际仓
    `to_warehouse_code` 是 MOM 按物料默认仓库算出的期望值；
    `actual_warehouse_code` 是 WMS 回执的实际落仓。
    WMS 有权因满仓/停用/温区改道（文档 §8.5 B2），对不上要看板上能看出来。
    """

    task_no = models.CharField("任务号", max_length=64, unique=True)
    direction = models.CharField("方向", max_length=16, choices=MoveDirection.choices)
    executor_type = models.CharField("执行方式", max_length=24,
                                     choices=ExecutorType.choices,
                                     default=ExecutorType.MANUAL_FORKLIFT)
    status = models.CharField("状态", max_length=16, choices=MoveStatus.choices,
                              default=MoveStatus.DRAFT, db_index=True)

    # ---- 起点/终点 ----
    from_location = models.ForeignKey("wms.Location", on_delete=models.PROTECT,
                                      related_name="move_from",
                                      verbose_name="起点库位")
    to_location = models.ForeignKey("wms.Location", on_delete=models.PROTECT,
                                    null=True, blank=True, related_name="move_to",
                                    verbose_name="终点库位",
                                    help_text="WMS 未指定具体库位时留空，由 WMS 上架策略决定")
    to_warehouse_code = models.CharField("期望仓库", max_length=64, blank=True,
                                         help_text="MOM 按物料默认仓库算出的目的地")
    actual_warehouse_code = models.CharField("实际仓库", max_length=64, blank=True,
                                             help_text="WMS 回执的实际落仓；改道时与期望不同")

    # ---- 载具与路由 ----
    carrier_code = models.CharField("载具号", max_length=64, blank=True,
                                    help_text="托盘/料箱号；多料混装时同一载具")
    wms_system_code = models.CharField("接单 WMS", max_length=64, blank=True,
                                       help_text="空 = 内置 wms app")
    wcs_system_code = models.CharField("执行 WCS", max_length=64, blank=True)

    # ---- 来源单据（字符串引用，避免 app 环依赖，同 MaterialIssue 约定）----
    from_ref_type = models.CharField("来源单据类型", max_length=32, blank=True)
    from_ref_no = models.CharField("来源单据号", max_length=64, blank=True,
                                   db_index=True)

    # ---- 外部执行回执 ----
    robot_task_code = models.CharField("RCS/WCS 任务号", max_length=64, blank=True)
    robot_code = models.CharField("执行设备/工号", max_length=64, blank=True)

    # ---- 时间点（三个考核指标的数据源）----
    promised_at = models.DateTimeField("承诺送达时间", null=True, blank=True)
    dispatched_at = models.DateTimeField("派单时间", null=True, blank=True)
    arrived_at = models.DateTimeField("送达时间", null=True, blank=True)
    confirmed_at = models.DateTimeField("确认时间", null=True, blank=True)

    # ---- 确认 ----
    confirm_mode = models.CharField("确认方式", max_length=16,
                                    choices=ConfirmMode.choices, blank=True)
    confirm_by = models.CharField("确认人", max_length=64, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = verbose_name_plural = "物料搬运任务"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "direction"]),
            models.Index(fields=["carrier_code"]),
        ]

    def __str__(self):
        return f"{self.task_no} {self.get_direction_display()}"

    @property
    def is_auto(self):
        """自动执行（走 RCS/WCS）还是人工。"""
        return self.executor_type.startswith("auto_")


class MaterialMoveTaskLine(TimestampMixin):
    """搬运任务行：一条任务可装多种物料（一托盘多料，用户 2026-11-18 确认）。

    为什么必须有 `batch_no`：搬运是物料谱系链的一环，
    这一环没有批次，"成品→原料批次"就断在搬运段（见 material_genealogy_analysis.md）。
    `label_no` 对应线下打印的标签编号 —— 多料混装时每个物料一张标签，
    入库口扫码设备连扫多个标签，逐个绑定到同一载具（RCS 的 matLabel/bind）。
    """

    task = models.ForeignKey(MaterialMoveTask, on_delete=models.CASCADE,
                             related_name="lines", verbose_name="搬运任务")
    seq = models.PositiveSmallIntegerField("序号", default=1)
    material_code = models.CharField("物料编码", max_length=64, db_index=True)
    material_name = models.CharField("物料名称", max_length=128, blank=True)
    batch_no = models.CharField("批次号", max_length=64, blank=True)
    qty = models.DecimalField("数量", max_digits=12, decimal_places=3, default=0)
    unit = models.CharField("单位", max_length=16, blank=True)
    label_no = models.CharField("标签编号", max_length=64, blank=True,
                                help_text="线下打印的标签；多料混装时逐个扫码绑定载具")

    class Meta:
        verbose_name = verbose_name_plural = "搬运任务行"
        ordering = ["seq", "id"]

    def __str__(self):
        return f"{self.task.task_no} {self.material_code}"
