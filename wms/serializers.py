from rest_framework import serializers
from django.utils.functional import cached_property

from common.serializers import WhitelistModelSerializer

from .models import (InboundOrder, InboundOrderLine, Inventory, Location,
                     OutboundOrder, OutboundOrderLine, StockMovement,
                     TransferOrder, TransferOrderLine, Warehouse,
                     WarehouseTask,
                            StockCount, StockCountLine)


class WarehouseSerializer(serializers.ModelSerializer):
    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)
    location_count = serializers.IntegerField(
        source="locations.count", read_only=True)

    class Meta:
        model = Warehouse
        fields = ["id", "code", "name", "wtype", "workshop",
                  "workshop_display", "remark", "location_count", "created_at"]


class LocationSerializer(serializers.ModelSerializer):
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True)
    warehouse_name = serializers.CharField(
        source="warehouse.name", read_only=True)

    def validate(self, attrs):
        from django.conf import settings
        if (self.instance and attrs.get('status') not in (None, 'locked')
                and getattr(settings, 'ASRS_DAMAGE_ENABLED', False)):
            from .models import AsrsLocationDamage
            if AsrsLocationDamage.objects.filter(location=self.instance).exists():
                raise serializers.ValidationError('该库位仍标记为损坏，请先清除损坏状态')
        return attrs

    class Meta:
        model = Location
        fields = ["id", "warehouse", "warehouse_code", "warehouse_name",
                  "code", "zone", "status", "remark"]


class UnitDisplayMixin:
    @cached_property
    def _unit_labels(self):
        from common.dicts import dict_labels
        from mdm.models import Uom
        return {**dict(Uom.choices), **dict_labels("uom", active_only=False)}

    def get_unit_display(self, obj):
        return self._unit_labels.get(obj.unit, obj.unit or "")


class InventorySerializer(UnitDisplayMixin, serializers.ModelSerializer):
    unit_display = serializers.SerializerMethodField()
    #: 数量 + 双单位展示（2026-11-26 多单位 P1）："2000 米（2 卷）"。
    #
    # 为什么由后端算而不是前端拼：换算要查 `MaterialUom`，前端没有那份数据；
    # 而且 C-004 明确"前端不把后端算过的结论再算一遍"（两份四舍五入必然不一致）。
    # 展示串只用于**看**，任何计算仍用 `quantity` + 基本单位。
    quantity_display = serializers.SerializerMethodField()
    location_code = serializers.CharField(source="location.code", read_only=True)
    warehouse_name = serializers.CharField(
        source="location.warehouse.name", read_only=True)
    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)
    # ⚠ 「看得见」与「能不能发货」是两件事，前端不能靠 `workshop` 自己猜。
    #
    # 本接口的可见性按**仓库级**（货在共用仓 → 全厂可见，因为物理上谁都走得到）；
    # 而**发货能力**仍按库存行（`om.services.finished_stock_available`）。
    # 于是会出现"看得见但发不了"——**这是三者里最好的形态**：
    #   看不见但能发（最坏：货走了没人知道）> 看得见又能发（权限过宽）
    #   > **看得见、发不了、且知道为什么**（状态透明 + 权限不放大）
    #
    # 所以这里显式下发这个布尔，前端标注「其他车间产出，不可发货」，
    # 让人知道"为什么我看到 2.8 却发不了"——否则它会变成新的困惑。
    shippable_by_me = serializers.SerializerMethodField()

    def get_quantity_display(self, obj):
        """基本单位数量 → "2000 米（2 卷）"。

        性能：`Inventory.material_code` 是字符串（没有外键），无法 select_related，
        所以按物料做**实例级缓存**（DRF 的 ListSerializer 复用同一个 child 实例，
        缓存天然跨行生效）。59 行库存约 30 个物料 = 30 次查询，可接受；
        库存行数上到几百再改批量预取（别提前抽象）。
        """
        from common.uom import display
        from mdm.models import Product

        cache = getattr(self, "_uom_product_cache", None)
        if cache is None:
            cache = self._uom_product_cache = {}
        code = obj.material_code
        if code not in cache:
            cache[code] = (Product.objects.filter(code=code)
                           .prefetch_related("uoms").first())
        product = cache[code]
        # ⚠ `unit_display` 是**序列化器方法**（UnitDisplayMixin 提供的），不是模型属性。
        # 直接读 `obj.unit_display` 会 AttributeError → 整个列表 500，
        # 而报错在 method field 里，看起来像"库存接口挂了"，与单位毫无关系。
        fallback = f"{obj.quantity} {self.get_unit_display(obj)}".strip()
        if product is None:
            # 原料身份就是字符串，没有档案 → 按库里存的单位原样显示
            return fallback
        try:
            return display(obj.quantity, product)
        except Exception:      # 展示失败不能把整个列表打挂
            return fallback

    def get_shippable_by_me(self, obj):
        """与 `finished_stock_available` 同一口径：按库存行的 workshop 判。

        空串（未标产出车间）视为可发 —— 与 `scoped(..., shared=True)` 的 R0 一致。
        """
        from common.scope import visible_workshops

        shops = visible_workshops()
        if shops is None:
            return True
        return (not obj.workshop) or (obj.workshop in set(shops))

    class Meta:
        model = Inventory
        fields = ["id", "material_code", "material_name", "batch_no",
                  "location", "location_code", "warehouse_name", "quantity",
                  "quantity_display",
                  "unit", "unit_display", "workshop", "workshop_display",
                  "shippable_by_me", "updated_at"]


class StockMovementSerializer(UnitDisplayMixin, serializers.ModelSerializer):
    unit_display = serializers.SerializerMethodField()
    mtype_display = serializers.CharField(
        source="get_mtype_display", read_only=True)
    location_code = serializers.CharField(source="location.code", read_only=True)
    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)

    class Meta:
        model = StockMovement
        fields = ["id", "movement_no", "mtype", "mtype_display",
                  "material_code", "material_name", "batch_no", "location",
                  "location_code", "quantity", "unit", "unit_display", "workshop",
                  "workshop_display", "ref_type", "ref_no", "operator",
                  "remark", "created_at"]
        read_only_fields = ["movement_no"]


class MovementIn(serializers.Serializer):
    """出入库入参

    注意：这里**没有** workshop 字段了。
    原来有，且是客户端可传的 —— 那等于把"数据隔离的钥匙"交给前端，
    车间用户传 {"workshop": "unfold"} 就能往别的车间记流水。
    现在车间由服务端从库位所属仓库推导（见 wms/views.py 的
    workshop_of_location），客户端传什么都会被忽略。
    """
    material_code = serializers.CharField()
    material_name = serializers.CharField(
        required=False, allow_blank=True, default="")
    location = serializers.IntegerField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2)
    batch_no = serializers.CharField(
        required=False, allow_blank=True, default="")
    ref_type = serializers.CharField(
        required=False, allow_blank=True, default="")
    ref_no = serializers.CharField(
        required=False, allow_blank=True, default="")
    operator = serializers.CharField(
        required=False, allow_blank=True, default="")
    remark = serializers.CharField(
        required=False, allow_blank=True, default="")


class TransferIn(serializers.Serializer):
    """移库入参"""
    material_code = serializers.CharField()
    from_location = serializers.IntegerField()
    to_location = serializers.IntegerField()
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2)
    batch_no = serializers.CharField(
        required=False, allow_blank=True, default="")
    operator = serializers.CharField(
        required=False, allow_blank=True, default="")


# ==================== 单据与任务（F 块界面前置）====================
# 写入口一律委托给 services 里的函数：序列化器**不写库存、不推状态**。
# 判据（团队定的）：视图与序列化器里不许出现状态字段的直接赋值
# （说明里不写出那串代码，避免判据被注释自己触发）。
# 这不是洁癖 —— 状态机与库存写入各只有一份实现，复制到视图层之后，
# 两份之间的分叉不会报错（"库存动了、单子没推进"）。

def _assert_visible(model, pk, field_label):
    """校验 FK 在**本用户可见范围**内（scoped 口径，与列表同一套规则）。

    为什么必须显式校验：DRF 的 PrimaryKeyRelatedField 只用 `objects.all()`
    校验"存在"，**不校验可见性**。于是车间用户能拿别车间的仓库 id 建单 ——
    201 成功，而这张单他永远在列表里看不到（被 scoped 过滤掉），
    于是"单建了、但没人知道它存在"。
    """
    from common.scope import scoped

    field = "workshop"
    if model is Location:
        field = "warehouse__workshop"
    if not scoped(model, field, shared=True).filter(pk=pk).exists():
        raise serializers.ValidationError(
            {field_label: "无权使用该对象（不在你可见的车间范围内）"})


class InboundLineSerializer(serializers.ModelSerializer):
    target_location_code = serializers.CharField(
        source="target_location.code", read_only=True, default=None)

    class Meta:
        model = InboundOrderLine
        fields = ["id", "material_code", "material_name", "unit", "plan_qty",
                  "received_qty", "putaway_qty", "batch_no",
                  "target_location", "target_location_code"]
        read_only_fields = ["received_qty", "putaway_qty"]


class InboundOrderSerializer(serializers.ModelSerializer):
    lines = InboundLineSerializer(many=True)
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)

    class Meta:
        model = InboundOrder
        fields = ["id", "order_no", "biz_type", "source_no", "warehouse",
                  "warehouse_code", "status", "status_display", "remark",
                  "confirmed_by", "confirmed_at", "lines", "created_at"]
        read_only_fields = ["order_no", "status", "confirmed_by", "confirmed_at"]

    def create(self, validated_data):
        from wms.services import create_inbound_order

        lines = validated_data.pop("lines", [])
        try:
            return create_inbound_order(
                warehouse=validated_data["warehouse"], lines=lines,
                biz_type=validated_data.get("biz_type", "purchase"),
                source_no=validated_data.get("source_no", ""),
                remark=validated_data.get("remark", ""),
                actor=self.context.get("actor", ""))
        except ValueError as e:
            # 服务层的业务拒绝必须是 400 + 可读文案，不能冒成 500。
            # 冒成 500 的后果：用户只看到"服务器内部错误"，而真实原因是
            # "至少要有一行"这种事 —— 他会去重试或找运维。
            raise serializers.ValidationError(str(e))

    def validate(self, attrs):
        warehouse = attrs.get("warehouse")
        if warehouse is not None:
            _assert_visible(Warehouse, warehouse.pk, "warehouse")
        for line in attrs.get("lines", []) or []:
            loc = line.get("target_location")
            if loc is not None:
                _assert_visible(Location, loc.pk, "lines")
        return attrs

    def update(self, instance, validated_data):
        """单据只允许改备注 —— 行数量、仓库都是"确认"之后不该再变的东西。"""
        if "lines" in validated_data:
            raise serializers.ValidationError(
                {"lines": "入库单的行不能改；数量变了请作废重开（改行会让已收数量对不上）"})
        return super().update(instance, validated_data)


class OutboundLineSerializer(serializers.ModelSerializer):
    from_location_code = serializers.CharField(
        source="from_location.code", read_only=True, default=None)

    class Meta:
        model = OutboundOrderLine
        fields = ["id", "material_code", "material_name", "unit", "plan_qty",
                  "picked_qty", "batch_no", "from_location",
                  "from_location_code"]
        read_only_fields = ["picked_qty"]


class OutboundOrderSerializer(serializers.ModelSerializer):
    lines = OutboundLineSerializer(many=True)
    warehouse_code = serializers.CharField(source="warehouse.code", read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)

    class Meta:
        model = OutboundOrder
        fields = ["id", "order_no", "biz_type", "source_no", "warehouse",
                  "warehouse_code", "status", "status_display", "remark",
                  "confirmed_by", "confirmed_at", "lines", "created_at"]
        read_only_fields = ["order_no", "status", "confirmed_by", "confirmed_at"]

    def create(self, validated_data):
        from wms.services import create_outbound_order

        lines = validated_data.pop("lines", [])
        try:
            return create_outbound_order(
                warehouse=validated_data["warehouse"], lines=lines,
                biz_type=validated_data.get("biz_type", "issue"),
                source_no=validated_data.get("source_no", ""),
                remark=validated_data.get("remark", ""),
                actor=self.context.get("actor", ""))
        except ValueError as e:
            raise serializers.ValidationError(str(e))

    def validate(self, attrs):
        warehouse = attrs.get("warehouse")
        if warehouse is not None:
            _assert_visible(Warehouse, warehouse.pk, "warehouse")
        for line in attrs.get("lines", []) or []:
            loc = line.get("from_location")
            if loc is not None:
                _assert_visible(Location, loc.pk, "lines")
        return attrs

    def update(self, instance, validated_data):
        if "lines" in validated_data:
            raise serializers.ValidationError(
                {"lines": "出库单的行不能改；数量变了请作废重开"})
        return super().update(instance, validated_data)


class TransferLineSerializer(serializers.ModelSerializer):
    from_location_code = serializers.CharField(
        source="from_location.code", read_only=True)
    to_location_code = serializers.CharField(
        source="to_location.code", read_only=True)

    class Meta:
        model = TransferOrderLine
        fields = ["id", "material_code", "material_name", "unit", "plan_qty",
                  "moved_qty", "batch_no", "from_location", "to_location",
                  "from_location_code", "to_location_code"]
        read_only_fields = ["moved_qty"]


class TransferOrderSerializer(serializers.ModelSerializer):
    lines = TransferLineSerializer(many=True)
    from_warehouse_code = serializers.CharField(
        source="from_warehouse.code", read_only=True)
    to_warehouse_code = serializers.CharField(
        source="to_warehouse.code", read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)

    class Meta:
        model = TransferOrder
        fields = ["id", "order_no", "source_no", "from_warehouse",
                  "from_warehouse_code", "to_warehouse", "to_warehouse_code",
                  "status", "status_display", "remark", "lines", "created_at"]
        read_only_fields = ["order_no", "status"]

    def create(self, validated_data):
        from wms.services import create_transfer_order

        lines = validated_data.pop("lines", [])
        try:
            return create_transfer_order(
                from_warehouse=validated_data["from_warehouse"],
                to_warehouse=validated_data["to_warehouse"], lines=lines,
                source_no=validated_data.get("source_no", ""),
                remark=validated_data.get("remark", ""),
                actor=self.context.get("actor", ""))
        except ValueError as e:
            raise serializers.ValidationError(str(e))

    def validate(self, attrs):
        for key in ("from_warehouse", "to_warehouse"):
            wh = attrs.get(key)
            if wh is not None:
                _assert_visible(Warehouse, wh.pk, key)
        for line in attrs.get("lines", []) or []:
            for key in ("from_location", "to_location"):
                loc = line.get(key)
                if loc is not None:
                    _assert_visible(Location, loc.pk, "lines")
        return attrs

    def update(self, instance, validated_data):
        if "lines" in validated_data:
            raise serializers.ValidationError(
                {"lines": "移库单的行不能改；数量变了请作废重开"})
        return super().update(instance, validated_data)


class WarehouseTaskSerializer(serializers.ModelSerializer):
    """任务**只读**：状态只能由设备上报或 WMS 派工动作改。

    为什么不给 ModelSerializer 的默认写权限：任务的状态机是
    `TASK_TRANSITIONS` 管着的，绕过它直接 PATCH 能让一条 done 的任务
    回到 running —— 而库存已经在 done 时写过了，回退就等于账实不符。
    """

    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    task_type_display = serializers.CharField(source="get_task_type_display",
                                              read_only=True)
    from_location_code = serializers.CharField(
        source="from_location.code", read_only=True, default=None)
    to_location_code = serializers.CharField(
        source="to_location.code", read_only=True, default=None)
    # 改派次数与最近一次留痕：前端靠这两个数渲染"还能不能重派"
    reassign_count = serializers.SerializerMethodField()
    last_log = serializers.SerializerMethodField()

    def get_reassign_count(self, obj):
        n = getattr(obj, "reassign_count", None)
        return n if n is not None else obj.reassign_logs.count()

    def get_last_log(self, obj):
        log = obj.reassign_logs.order_by("-attempt").first()
        if log is None:
            return None
        return {
            "attempt": log.attempt,
            "old_location_code": log.old_location.code if log.old_location else None,
            "new_location_code": log.new_location.code if log.new_location else None,
            "reason": log.reason,
            "fault_code": log.fault_code,
            "created_at": log.created_at,
            "created_by": (log.created_by.username if log.created_by else ""),
        }

    class Meta:
        model = WarehouseTask
        fields = ["id", "task_no", "task_type", "task_type_display",
                  "source_type", "source_no", "material_code", "quantity",
                  "unit", "batch_no", "from_location", "from_location_code",
                  "to_location", "to_location_code", "status", "status_display",
                  "executor", "fault_code", "started_at", "finished_at",
                  "reassign_count", "last_log",
                  "remark", "created_at"]
        read_only_fields = fields


# ==================== 盘点 ====================
class StockCountLineSerializer(WhitelistModelSerializer):
    location_code = serializers.CharField(source="location.code", read_only=True)
    is_counted = serializers.BooleanField(read_only=True)

    # 只能填"实盘数/备注"这几个人工字段：账面数、差异、盘点人都由系统算/记，
    # 交给客户端写等于让它伪造账面（那是审计口径，不是输入）。
    WRITABLE_FIELDS = {"counted_qty", "remark"}

    class Meta:
        model = StockCountLine
        fields = ["id", "count", "location", "location_code", "material_code",
                  "material_name", "batch_no", "book_qty", "counted_qty",
                  "diff_qty", "unit", "counted_at", "counted_by", "remark",
                  "is_counted"]


class StockCountSerializer(WhitelistModelSerializer):
    warehouse_name = serializers.CharField(source="warehouse.name", read_only=True)
    scope_display = serializers.CharField(source="get_scope_display",
                                          read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    line_count = serializers.SerializerMethodField()
    counted_count = serializers.SerializerMethodField()
    diff_count = serializers.SerializerMethodField()
    actions = serializers.SerializerMethodField()

    def get_actions(self, obj):
        from types import SimpleNamespace
        from common.api import DenyReadonlyRoleWrites
        from wms.models import CountStatus

        request = self.context.get("request")
        user = getattr(request, "user", None)
        writable = bool(user and user.is_authenticated and
                        DenyReadonlyRoleWrites().has_permission(
                            SimpleNamespace(method="POST", user=user), None))
        change = writable and user.has_perm("wms.change_stockcount")
        return {
            "start": bool(change and obj.can_move_to(CountStatus.COUNTING)),
            "finish": bool(change and obj.can_move_to(CountStatus.REVIEW) and
                           obj.lines.filter(counted_qty__isnull=False).exists()),
            "post": bool(change and user.has_perm("wms.add_stockmovement") and
                         obj.status == CountStatus.REVIEW),
            "edit_lines": bool(change and obj.status != CountStatus.POSTED),
        }

    # 表头只允许改备注：单号/仓库/范围定下来就不该再变 ——
    # 改了仓库等于"把这张盘点单换成另一个仓的"，而明细行还是旧仓的货位。
    WRITABLE_FIELDS = {"remark"}

    class Meta:
        model = StockCount
        fields = ["id", "count_no", "warehouse", "warehouse_name", "scope",
                  "scope_display", "status", "status_display", "started_at",
                  "finished_at", "remark", "line_count", "counted_count",
                  "diff_count", "created_at", "actions"]

    def get_line_count(self, obj):
        return obj.lines.count()

    def get_counted_count(self, obj):
        return obj.lines.filter(counted_qty__isnull=False).count()

    def get_diff_count(self, obj):
        """有差异的行数（0 差异不算）—— 过账前复核要看的就是这个数。"""
        from django.db.models import F

        return obj.lines.filter(counted_qty__isnull=False).exclude(
            counted_qty=F("book_qty")).count()
