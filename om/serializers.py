from django.db.models import DecimalField, OuterRef, Subquery, Sum
from rest_framework import serializers

from common.models import effective_over_delivery_rate
from common.serializers import WhitelistModelSerializer

from .models import Customer, SalesOrder, Supplier


def normalize_partner_code(v):
    """客户/供应商编码归一化：去首尾空格 + 统一大写 + 禁止内部空格。

    为什么必须在**写入时**做，而不是查询时容错：
    编码一旦被订单引用就冻结（不可再改）。冻结一个带空格或小写的编码，
    等于永久冻结了一个"看起来一样、实际匹配不上"的值 ——
    按编码对账时会漏，而漏的时候不会报错。

    顺序不能反：**先规范化，再冻结**。冻结得越早，脏值留得越久。
    """
    v = (v or "").strip().upper()
    if not v:
        raise serializers.ValidationError("编码不能为空")
    if " " in v:
        raise serializers.ValidationError("编码不能包含空格")
    return v


class CustomerSerializer(WhitelistModelSerializer):
    """客户档案。

    白名单口径：联系方式/账期/信用额度都可改，**编码只在建档时可填**
    ——编码是订单的引用键，改一次历史订单就指向一个不存在的客户，
    而且没有任何外键会报错（这是 A14 第三阻断的同一类问题）。
    停用客户用 is_active=False，不删。
    """

    order_count = serializers.SerializerMethodField()

    class Meta:
        model = Customer
        fields = ["id", "code", "name", "short_name", "contact", "phone",
                  "address", "tax_no", "payment_days", "credit_limit",
                  "is_active", "remark", "order_count", "created_at"]
        read_only_fields = ["created_at"]

    WRITABLE_FIELDS = {"name", "short_name", "contact", "phone", "address",
                       "tax_no", "payment_days", "credit_limit",
                       "is_active", "remark"}
    CREATE_ONLY_FIELDS = {"code"}

    validate_code = staticmethod(normalize_partner_code)

    def get_order_count(self, obj):
        """该客户名下订单数。

        优先用列表接口 annotate 出来的值（一条 SQL 算完所有行）；
        详情/新建接口没有 annotate，退化成一次 count 查询。
        直接写 source="orders.count" 会让**每一行**都发一条 SQL（N+1）——
        客户列表 50 条就是 51 次查库。
        """
        val = getattr(obj, "order_count", None)
        return val if val is not None else obj.orders.count()


class SupplierSerializer(WhitelistModelSerializer):
    """供应商档案。白名单口径与客户一致，多一个 supply_type。"""

    order_count = serializers.SerializerMethodField()
    supply_type_display = serializers.CharField(
        source="get_supply_type_display", read_only=True)

    class Meta:
        model = Supplier
        fields = ["id", "code", "name", "short_name", "contact", "phone",
                  "address", "tax_no", "payment_days", "supply_type",
                  "supply_type_display", "is_active", "remark",
                  "order_count", "created_at"]
        read_only_fields = ["created_at"]

    WRITABLE_FIELDS = {"name", "short_name", "contact", "phone", "address",
                       "tax_no", "payment_days", "supply_type",
                       "is_active", "remark"}
    CREATE_ONLY_FIELDS = {"code"}

    validate_code = staticmethod(normalize_partner_code)

    def get_order_count(self, obj):
        val = getattr(obj, "order_count", None)
        return val if val is not None else obj.orders.count()


class SalesOrderSerializer(WhitelistModelSerializer):
    def validate_sales_owner(self, value):
        from .crm_api import manager
        user=self.context.get('request').user if self.context.get('request') else None
        if value and not value.is_active:raise serializers.ValidationError('负责人已停用')
        if value and user and value!=user and not manager(user):raise serializers.ValidationError('只能分配给自己')
        return value

    customer_code = serializers.CharField(source="customer.code", read_only=True)
    customer_name = serializers.CharField(source="customer.name", read_only=True)
    supplier_name = serializers.SerializerMethodField()
    product_code = serializers.CharField(source="product.code", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)
    product_unit = serializers.CharField(source="product.unit", read_only=True)
    status_display = serializers.CharField(
        source="get_status_display", read_only=True)
    priority_display = serializers.CharField(
        source="get_priority_display", read_only=True)
    progress_pct = serializers.FloatField(read_only=True)
    remaining_qty = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True)
    is_overdue = serializers.BooleanField(read_only=True)
    amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, read_only=True)
    work_order_count = serializers.IntegerField(
        source="work_orders.count", read_only=True)
    # ---- 生效中的超交率（订单为 0 时继承产品级），前端弹窗显示用 ----
    effective_over_delivery_rate = serializers.DecimalField(
        max_digits=5, decimal_places=2, read_only=True)

    # ---- 已排产数量 ----
    # 为什么用 Subquery 而不是 SerializerMethodField 里 for w in obj.work_orders.all()：
    #   后者叫 **N+1 查询** —— 列表 20 条订单就发 21 条 SQL（1 条列表 + 20 条逐个求和），
    #   订单量一大列表页直接卡死。Subquery 会被 Django 编译进列表那条 SQL 本身，
    #   无论多少行都只查一次数据库。
    # 为什么 total_qty 要转 DecimalField：
    #   直接对 DecimalField 做 Sum，SQLite 会用 float 累加，0.1 会出现精度漂移。
    #   显式指定 output_field=DecimalField(...) 让数据库保持 Decimal 精度。
    released_qty = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True)

    # 还可再转多少工单 = 允许排产上限 − 已排产数量。
    # 用 MethodField 而不是纯 annotate：允许上限里含"生效超交率"这个**跨表继承**
    # （订单为 0 要回产品表找），这个值没法用一条 SQL 的 annotate 表达，
    # 只能在 Python 里算。好在它只做减法，不查库 —— released_qty 已经被
    # Subquery 带出来了，max_deliverable_qty 也只是读属性，不产生 N+1。
    releasable_qty = serializers.SerializerMethodField()

    class Meta:
        model = SalesOrder
        fields = ["id", "order_no", "customer", "customer_code", "customer_name",
                  "supplier", "supplier_name", "product", "product_code",
                  "product_name", "product_unit", "total_qty", "delivered_qty",
                  "remaining_qty", "progress_pct", "unit", "entry_unit", "price",
                  "amount",
                  "delivery_date", "ship_to_address", "ship_to_contact",
                  "ship_to_phone", "priority", "priority_display", "status",
                  "status_display", "is_overdue", "salesperson", "remark",
                  "over_delivery_rate", "effective_over_delivery_rate",
                  "max_deliverable_qty",
                  "released_qty", "releasable_qty",
                  "work_order_count", "created_at", "sales_owner", "business_date"]
        read_only_fields = ["order_no", "delivered_qty"]

    # ---- 写权限白名单（A14 覆盖到订单层）----
    # over_delivery_rate 必须只读：它是**发货上限的源头**（产品→订单→工单
    #   三级继承）。PATCH 改它 = 把防超发的上限自己调高，防超发 CAS 会
    #   忠实放行 —— 在工单层堵住这个洞没用，源头还开着。
    # status 必须只读：订单状态只能由状态机（转工单/发货/完成）改。
    # customer / product / supplier 创建时可填，改单时只读：
    #   换客户等于换一张订单（对谁开票、往哪送货全变了）；
    #   换产品同理；供应商一旦指定，BOM 与领料已经按它展开，中途换会让
    #   已下达的工单指向另一套物料。
    # ship_to_* 可改：客户中途改收货地址是常态（"这批送到上海仓"），
    #   而且它是快照字段，改它不影响客户主档。
    # price 可改：议价在制造业是常态，且它不参与任何上限计算。
    WRITABLE_FIELDS = {"total_qty", "delivery_date", "priority",
                       "salesperson", "remark", "price", "sales_owner", "business_date",
                       "ship_to_address", "ship_to_contact", "ship_to_phone",
                       # 录入单位（2026-11-26 多单位）：客户按"卷/桶"下单时记下它，
                       # 只影响显示；数量恒以产品基本单位存储（见 validate）。
                       "entry_unit"}
    CREATE_ONLY_FIELDS = {"customer", "product", "supplier"}

    def validate(self, attrs):
        """把"按录入单位填的数量"折算成基本单位（2026-11-26 多单位）。

        为什么在 validate 而不是 create：改单（PATCH）同样可能改数量，
        只堵住 create 会让"建单对、改单错"，而且改单错不报错。

        规则：
          · `entry_unit` 为空或等于产品基本单位 → 不动数量；
          · 否则 `total_qty` 视为**按 entry_unit 的数量**，折算成基本单位后落库；
          · entry_unit 必须是该物料的可用单位（基本单位 + 启用的换算行），
            否则报错 —— 否则前端传个 "箱"，后端既不会换也不知道该换多少。
        """
        from common.uom import to_base

        attrs = super().validate(attrs)
        product = attrs.get("product") or getattr(self.instance, "product", None)
        entry_unit = (attrs.get("entry_unit") or "").strip()
        qty = attrs.get("total_qty")
        if not entry_unit or product is None:
            return attrs
        if entry_unit != (product.unit or "").strip():
            from mdm.models import MaterialUom

            allowed = {product.unit} | set(
                MaterialUom.objects.filter(product=product, is_active=True)
                .values_list("unit", flat=True))
            if entry_unit not in allowed:
                # 按维度给可执行的提示（约束37：报错里的操作必须真能做）。
                # 同维度（个↔万个、米↔万米）是全局倍数，产品本就能用；
                # 不同维度（米 vs 万个）配换算率是物理上荒谬的，不能让用户去配。
                from common.uom import base_of
                from common.dicts import label_of
                base = (product.unit or "").strip()
                if base_of(entry_unit) == base_of(base):
                    hint = (f"该产品基本单位是「{label_of('uom', base) or base}」，"
                            f"「{label_of('uom', entry_unit) or entry_unit}」与它同类；"
                            f"请直接选基本单位「{label_of('uom', base) or base}」下单。")
                else:
                    hint = (f"该产品按「{label_of('uom', base) or base}」计量，"
                            f"「{label_of('uom', entry_unit) or entry_unit}」是不同维度，"
                            f"不能用来下单；请改选基本单位或该产品已配置的换算单位。")
                raise serializers.ValidationError(
                    {"entry_unit": f"「{label_of('uom', entry_unit) or entry_unit}」不是该物料的可用单位。{hint}"})
            if qty is not None:
                try:
                    attrs["total_qty"] = to_base(qty, entry_unit, product)
                except ValueError as error:
                    raise serializers.ValidationError({"entry_unit": str(error)})
        return attrs

    def get_supplier_name(self, obj):
        return obj.supplier.name if obj.supplier_id else ""

    def create(self, validated_data):
        """建单时把"能自动取的"都自动取掉，不让填表的人重复劳动。

        三件事：
        1. 收货信息：客户没指定就取客户主档的默认值。判断用 `not value`
           而不是 `value is None` —— 前端表单没填会送空字符串 ""，
           用 None 判断会把 "" 当成"用户填了空"，收货地址就丢了。
        2. 单位：`unit` 一律取产品的基本单位 —— 因为 `total_qty` 恒以基本单位
           存储（见 `validate` 的折算）。客户按"卷"下单时记在 `entry_unit` 里，
           数量已在 validate 阶段折算成基本单位。
           ⚠ 历史注释说"A4（单位换算）还没做"是**误用编号**：A4 是
           `mdm/bom_tree.py` 的 BOM 检查告警码（"半成品根行用计件单位 →
           1 万个布 = 950 kg 是循环定义"），不是需求编号。
           单位换算已由 `mdm.MaterialUom` + `common.uom` 落地（2026-11-26）。
        3. supplier 是可选：空 = 不指定，走通用 BOM。
        """
        from .models import SalesOrder as _SO

        customer = validated_data.get("customer")
        for key, val in _SO.ship_to_defaults_from(customer).items():
            if not validated_data.get(key):
                validated_data[key] = val

        product = validated_data.get("product")
        if product is not None:
            validated_data["unit"] = product.unit

        return super().create(validated_data)

    def update(self, instance, validated_data):
        """改单：交付日期发生变化时落一条 `DeliveryChange`（交期版本，§9.7）。

        为什么挂在序列化器而不是某个视图/命令：
          · 订单改期的唯一真实入口是销售订单改单（PATCH /om/orders/{id}/，
            走本序列化器）；CRM 转单与 seed 是建单（初始承诺，不是改期），
            `seed_demo_recenter` 是演示平移（不该伪造改期历史）。
          · 改期原因 `delivery_change_reason` 是本次改单附带的**输入**，不是模型
            字段：从原始请求体读（不在 WRITABLE_FIELDS 白名单里，避免落成模型属性）。
            现有改单表单还没有原因输入，所以允许为空；改期入口接入后应传它，
            并把枚举并入红单原因码（§9.7）。
        """
        old_date = instance.delivery_date
        reason = ""
        initial = getattr(self, "initial_data", None)
        if hasattr(initial, "get"):
            reason = str(initial.get("delivery_change_reason") or "").strip()

        updated = super().update(instance, validated_data)

        if updated.delivery_date != old_date:
            from .models import DeliveryChange

            request = self.context.get("request")
            actor = getattr(request, "user", None) if request is not None else None
            if actor is not None and not getattr(actor, "is_authenticated", False):
                actor = None
            DeliveryChange.objects.create(
                order=updated, old_date=old_date, new_date=updated.delivery_date,
                reason=reason[:200], created_by=actor, updated_by=actor)
        return updated

    def get_releasable_qty(self, obj):
        """还可转工单的数量（不会小于 0）。"""
        from decimal import Decimal

        released = getattr(obj, "released_qty", None)
        if released is None:
            # 详情接口（如 create/更新后重取）可能没带 annotate，退化成一次聚合查询
            released = (obj.work_orders.aggregate(
                total=Sum("plan_qty"))["total"] or Decimal("0"))
        left = obj.max_deliverable_qty - released
        return left if left > 0 else Decimal("0")

    def validate_total_qty(self, v):
        if v is None or float(v) <= 0:
            raise serializers.ValidationError("订单数量必须大于 0")
        return v

    def validate_over_delivery_rate(self, v):
        """超交率只有具备改单权限的人能改。

        业务背景：超交率一般由 PMC 维护（允收时多交多少比例算合格）。
        前端会把输入框置灰，但**前端置灰不是权限** —— 直接 curl 也能传值，
        所以后端必须再校验一次，这就是所谓的"纵深防御"。
        """
        req = self.context.get("request")
        if req is None:
            return v                       # 脚本/后台任务里没有 request，跳过
        if not req.user.has_perm("om.change_salesorder"):
            raise serializers.ValidationError("没有修改销售订单的权限，无法调整超交率")
        if v is not None and float(v) < 0:
            raise serializers.ValidationError("超交率不能为负")
        if v is not None and float(v) > 100:
            raise serializers.ValidationError("超交率不能超过 100%")
        return v
