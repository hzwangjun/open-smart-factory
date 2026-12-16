"""订单管理（OM）：销售订单。

业务流程：ERP/销售录入订单 → 排产 → 转生产工单 → 完工入库 → 发货。
"""

from django.db import models
from django.conf import settings
from django.utils import timezone

from common.models import TimestampMixin, OperatorMixin
from mdm.models import Workshop


class OrderStatus(models.TextChoices):
    PENDING = "pending", "待排产"
    PRODUCING = "producing", "生产中"
    DONE = "done", "已完成"
    CANCELLED = "cancelled", "已取消"


class Priority(models.IntegerChoices):
    LOW = 3, "低"
    NORMAL = 5, "普通"
    HIGH = 7, "高"
    URGENT = 9, "紧急"


class PartnerBase(TimestampMixin, OperatorMixin):
    """往来单位的公共字段（抽象基类，**不建表**）。

    为什么字段合成一个基类、表却仍然分开：
      · 合基类——客户与供应商 90% 字段相同（编码/名称/联系人/电话/地址/税号/
        账期），写两遍就是"改一处忘一处"（本项目已经吃过这个亏：
        物料编码当初写成自由文本，导致 BOM/库存/流水三处字符串引用无法对账）。
      · 不合成一张表——对接上游 ERP 时，客户主档与供应商主档是**两张表、
        两套编码体系**（客户编码 C0001 与供应商编码 C0001 可以同号但含义不同）。
        合成一张表后，导入上游系统时就得加一个"这条是客户还是供应商"的中间判断，
        极容易把供应商导成客户。字段复用、表分开，是这里的正解。

    `code` 的 unique 落在各自的表上：客户编码段与供应商编码段互不干扰。
    """

    code = models.CharField("编码", max_length=32, unique=True)
    name = models.CharField("名称", max_length=128)
    short_name = models.CharField("简称", max_length=64, blank=True)
    contact = models.CharField("联系人", max_length=64, blank=True)
    phone = models.CharField("电话", max_length=64, blank=True)
    address = models.CharField("地址", max_length=256, blank=True)
    tax_no = models.CharField("税号", max_length=64, blank=True)
    payment_days = models.IntegerField(
        "账期(天)", default=0, help_text="0 表示现结")
    is_active = models.BooleanField("启用", default=True)
    remark = models.TextField("备注", blank=True)

    class Meta:
        abstract = True
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} {self.name}"

    # 注意：这里**故意不提供 next_code() 自动生成编码**。
    #
    # 编码不是"随手给个号"，它是主数据的身份：从上游系统导入客户/供应商时，
    # 就是按编码对齐的。如果系统自动生成 C0001，而源系统里这家客户是 C-10023，
    # 导入时就会先撞唯一约束、再人工对一遍编码——比让人直接填编码费事得多。
    # 编码一旦被订单引用就冻结（不可再改），所以它必须一开始就是**对的那个**。
    #
    # 顺序也不能反：先规范化（去空格/统一大写，见 serializers.normalize_partner_code），
    # 再冻结。冻结一个带空格的编码，等于永久冻结一个匹配不上的值。


class Customer(PartnerBase):
    """客户档案（销售对象）"""

    credit_limit = models.DecimalField(
        "信用额度(元)", max_digits=14, decimal_places=2, default=0,
        help_text="0 表示不控制信用额度")

    class Meta:
        verbose_name = "客户"
        verbose_name_plural = "客户"
        ordering = ["code"]


class Supplier(PartnerBase):
    """供应商档案（采购/外协对象）

    复用到销售订单上的场景：客户指定膜/布供应商（无纺布袋行业常见），
    见 SalesOrder.supplier 的注释。
    """

    class SupplyType(models.TextChoices):
        FILM = "film", "薄膜"
        FABRIC = "fabric", "无纺布"
        INK = "ink", "油墨"
        OUTSOURCE = "outsource", "外协加工"
        OTHER = "other", "其他"

    supply_type = models.CharField("供应类别", max_length=16,
                                   choices=SupplyType.choices, blank=True)

    class Meta:
        verbose_name = "供应商"
        verbose_name_plural = "供应商"
        ordering = ["code"]


class SalesOrder(TimestampMixin, OperatorMixin):
    """销售订单"""

    order_no = models.CharField("订单号", max_length=64, unique=True)
    # 客户 / 供应商从 V1.1 起是**外键**，不再存名字字符串。
    #
    # 为什么必须改：字符串引用没有外键，数据库就保护不了它——既拦不住别人
    # 删掉那个客户，也不会在客户改名时跟着变。于是"同一个客户"在订单里
    # 会散成 华南零食集团 / 华南零食 / 华南零食集团有限公司 三种写法，
    # 按客户统计销售额时直接算错，而且不会报任何错。
    #
    # on_delete=PROTECT：客户一旦被订单引用就不许删（改 is_active=False 停用）。
    # 这与"事实留存"原则一致：订单是已发生的契约，它引用的主体不能消失。
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT,
                                 verbose_name="客户",
                                 related_name="orders")
    # 客户指定供应商：可空 = 不指定，走通用 BOM。
    # 无纺布袋行业很常见——客户要求指定某厂的 PE 膜（防潮/强度要求），
    # 这时该订单的 BOM 要锁到那家供应商。它挂在订单上而不是产品上，
    # 因为"这一次指定"和"以后都指定"是两件事（后者是客户专用版本，V1.3）。
    supplier = models.ForeignKey(Supplier, null=True, blank=True,
                                 on_delete=models.PROTECT,
                                 verbose_name="客户指定供应商",
                                 related_name="orders")
    product = models.ForeignKey("mdm.Product", on_delete=models.PROTECT,
                                verbose_name="产品", related_name="orders")
    total_qty = models.DecimalField("订单数量", max_digits=12, decimal_places=2)
    delivered_qty = models.DecimalField("已交付数量", max_digits=12,
                                        decimal_places=2, default=0)
    # 超交允收率：包装/薄膜行业常按卷、按万个生产，实际产量很难与订单数量分毫不差，
    # 客户通常允许一定的超交（如 +5%）。默认 0 表示"不允许超交"——
    # 老数据不需要改，迁移时会自动填上 0，历史订单行为完全不变。
    over_delivery_rate = models.DecimalField(
        "超交允收率(%)", max_digits=5, decimal_places=2, default=0,
        help_text="允许超出订单数量交付的百分比，0 表示不允许超交")
    unit = models.CharField("单位", max_length=16, default="个")
    #: 录入单位（2026-11-26 多单位）：客户按"卷/桶"下单时记下它，仅供**显示**。
    #
    # ⚠ 关键口径：`total_qty` **恒以产品基本单位存储**，`unit` 也恒为基本单位。
    # 为什么不把 unit 改成替代单位：`max_deliverable_qty = total_qty × (1+超交率)`
    # 要和工单 `plan_qty`（基本单位）比较 —— 一边卷一边米，2 卷永远"超过"2000 米，
    # 转工单会被硬性拦住，而报错只说"超过排产上限"，看不出是单位混了。
    #
    # 所以：客户填"2 卷" → 后端换算成 2000 米存 total_qty，同时记 entry_unit=roll。
    # 界面显示 `display(2000)` = "2000 米（2 卷）"，两边都对。
    entry_unit = models.CharField(
        "录入单位", max_length=16, blank=True,
        help_text="客户下单时选的单位（如 roll）；留空=按基本单位录入。仅影响显示")
    price = models.DecimalField("单价(元)", max_digits=12, decimal_places=2,
                                null=True, blank=True)
    delivery_date = models.DateField("交付日期")
    # ---- 收货信息：建单时从客户主档带出，允许改 ----
    #
    # 为什么这几个字段要**存下来**而不是每次去客户表读：
    #   收货地址/收货联系人往往**不等于**客户注册地址——客户会让你送到它的
    #   某个中转仓、某个门店，联系人可能是那个仓库的仓管而不是采购。
    #   而且客户以后改了注册地址，历史订单的送货地址必须保持原样
    #   （那是当时双方约定的），否则追溯"这批货送到哪"会跟着漂。
    #   所以这是**快照语义**，不是冗余列。
    #
    # 反过来，账期、信用额度不存：它们是客户的当前状态，每笔订单都该按
    #   当时的最新资信判断，存下来反而会跟客户主档脱节。
    ship_to_address = models.CharField("收货地址", max_length=256, blank=True)
    ship_to_contact = models.CharField("收货联系人", max_length=64, blank=True)
    ship_to_phone = models.CharField("收货电话", max_length=64, blank=True)
    priority = models.IntegerField("优先级", choices=Priority.choices,
                                   default=Priority.NORMAL)
    status = models.CharField("状态", max_length=32,
                              choices=OrderStatus.choices,
                              default=OrderStatus.PENDING)
    salesperson = models.CharField("业务员", max_length=64, blank=True)
    sales_owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='sales_orders', verbose_name='销售负责人')
    business_date = models.DateField('订单业务日期', null=True, blank=True)
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "销售订单"
        verbose_name_plural = "销售订单"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "delivery_date"]),
        ]

    def __str__(self):
        return self.order_no

    # ---------- 业务属性 ----------
    @staticmethod
    def ship_to_defaults_from(customer):
        """从客户主档取默认收货信息。

        建单时用它给 ship_to_* 兜底；前端选客户时也用同一套逻辑带出，
        保证"页面看到的"和"后端落库的"是同一个值（口径只有一个）。
        """
        if customer is None:
            return {"ship_to_address": "", "ship_to_contact": "",
                    "ship_to_phone": ""}
        return {"ship_to_address": customer.address or "",
                "ship_to_contact": customer.contact or "",
                "ship_to_phone": customer.phone or ""}

    @property
    def remaining_qty(self):
        return self.total_qty - self.delivered_qty

    @property
    def progress_pct(self):
        if not self.total_qty:
            return 0
        return round(float(self.delivered_qty) / float(self.total_qty) * 100, 1)

    @property
    def effective_over_delivery_rate(self):
        """**生效中**的超交允收率(%)：订单为 0 时继承产品级。

        用 common.models.effective_over_delivery_rate() 这一个函数算，
        保证 R1（转工单）/ R2（发货）/ 列表页展示用的是同一个口径。
        序列化器直接取这个属性。
        """
        from common.models import effective_over_delivery_rate

        return effective_over_delivery_rate(self)

    @property
    def max_deliverable_qty(self):
        """允许交付上限 = 订单数量 × (1 + 生效超交允收率/100)

        发货/转工单的**硬性天花板**。全部用 Decimal 计算：
        float 会在 0.1 这类小数上产生 0.30000000000000004 的误差，
        金额与数量一旦参与比较判断，必须用 Decimal。
        """
        from decimal import Decimal

        total = self.total_qty or Decimal("0")
        rate = self.effective_over_delivery_rate
        return total * (1 + rate / Decimal("100"))

    @property
    def is_overdue(self):
        return (self.status != OrderStatus.DONE
                and self.delivery_date < timezone.localdate())

    @property
    def amount(self):
        if self.price is None:
            return None
        from decimal import Decimal
        return (self.price * self.total_qty).quantize(Decimal('0.01'))

    @classmethod
    def next_no(cls):
        """生成下一个订单号：SO-20261016-0001

        走 common.next_no()（序列表 + 行锁），并发安全。
        不要再改回"查最大单号 + 1" —— 那是 check-then-act 竞态，
        两人同时建单必撞 unique 约束。
        """
        from common.models import next_no

        return next_no("SO")

    def can_release(self):
        """可否转工单：有待生产数量且未取消"""
        return (self.status in (OrderStatus.PENDING, OrderStatus.PRODUCING)
                and self.remaining_qty > 0)


class DeliveryChange(TimestampMixin, OperatorMixin):
    """销售订单承诺交期的变更记录（交期版本 / 改期留痕）。

    为什么需要它（TOC 规划 §9.7：重承诺交期要留版本）
    --------------------------------------------------
    按单缓冲（PB）的时钟锚在「承诺交期」上：交期一改，穿透率就立刻不可比 ——
    同一张单昨天按 12-20 算是绿、今天改成 12-25 还是绿，但两次的"剩余缓冲"
    根本不是同一把尺。只留 `SalesOrder.delivery_date` 一个字段，改过几次、
    每次从哪天改到哪天、为什么改（客户催/缺料/产能不足）都查不到；
    事后对账会把"改期后变红"误读成"生产突然变慢"。

    为什么是独立表、不是 SalesOrder 上加一个 original_delivery_date
    --------------------------------------------------------------
    改期可能发生多次，原因还要并入红单原因码枚举（§9.7）。只留"原承诺 + 最近
    一次原因"会丢掉中间版本；一张纯追加的轻表（每次改期一行）就够，不造大表。

    口径：
      * `SalesOrder.delivery_date` 永远是**最新承诺**（现有查询/排产全部不变）；
      * 「原承诺」= 本表最早一条的 `old_date`；无记录 = 从未改期，即当前值；
      * `old_date == new_date` 不记（没改期）；建单时的初始交期不记（不是变更）；
      * 老数据不需要回填：没有记录就是"没改过期"这个事实本身（不拿代理值填）；
      * 写入点：`SalesOrderSerializer.update()` —— 销售订单改单的唯一 API 入口。
        `delivery_change_reason` 可从同一 PATCH 体里带（非模型字段，可空）。
      * 演示数据平移命令 `seed_demo_recenter` 直接 update 模型，不写本表
        —— 那是演示日期整体平移，不是业务改期，不该伪造改期历史。
    """

    order = models.ForeignKey(
        SalesOrder, on_delete=models.PROTECT, related_name="delivery_changes",
        verbose_name="销售订单")
    old_date = models.DateField("原承诺交期")
    new_date = models.DateField("新承诺交期")
    reason = models.CharField("改期原因", max_length=200, blank=True)
    # created_at（TimestampMixin）= 改期发生的时刻；created_by = 操作人。

    class Meta:
        verbose_name = "交期变更记录"
        verbose_name_plural = "交期变更记录"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.order_id}: {self.old_date} → {self.new_date}"


from .crm_models import (CRMProfile, CRMContact, CRMOpportunity, CRMStageEvent,
                         CRMActivity, CRMQuotation, CRMQuoteLine, CRMTarget,
                         CRMReceipt, CRMInvoice, CRMRefund,
                         CRMServiceCase)  # noqa: E402,F401

from .purchase_models import PurchaseDemand, PurchaseOrder, PurchaseLine, PurchaseReceipt

from .material_models import MaterialPlan, MaterialPlanLine
