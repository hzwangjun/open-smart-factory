"""物料搬运序列化器。

**整表只读**（WRITABLE_FIELDS = frozenset()）是有意的，不是偷懒：

调度单的每一个字段都由业务动作推进 —— `status` 由提交/回执改，
`executed_qty` 只能来自 WMS 回执，`qty` 是拆单时算出来的。
如果允许 PATCH，就会有人直接改 status 把一张没执行的单标成完成，
而库存一分没动 —— 这种"看起来做完了"比报错难查得多。

所有写入走 `/mds/dispatches/issue/`（创建申请）、`{id}/submit/`（提交）、
`{id}/receipt/`（接回执）三个动作，它们都调 service 层。
"""

from rest_framework import serializers

from common.serializers import WhitelistModelSerializer

from .models import (MaterialDispatch, MaterialIssue,
                     MaterialIssueLine, MaterialMoveTask,
                     MaterialMoveTaskLine, StockSnapshot)


class MaterialDispatchSerializer(WhitelistModelSerializer):
    warehouse_code = serializers.CharField(source="warehouse.code",
                                           read_only=True)
    warehouse_name = serializers.CharField(source="warehouse.name",
                                           read_only=True)
    biz_type_display = serializers.CharField(source="get_biz_type_display",
                                             read_only=True)
    direction_display = serializers.CharField(
        source="get_direction_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    is_local_source = serializers.BooleanField(read_only=True)
    can_submit = serializers.BooleanField(read_only=True)
    outstanding_qty = serializers.DecimalField(
        max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = MaterialDispatch
        fields = ["id", "dispatch_no", "request_no", "biz_type",
                  "biz_type_display", "direction", "direction_display",
                  "source_type", "source_no", "workshop",
                  "warehouse", "warehouse_code", "warehouse_name",
                  "material_code", "material_name", "unit",
                  "qty", "executed_qty", "outstanding_qty",
                  "is_local_source", "can_submit",
                  "status", "status_display", "wms_doc_no", "fail_reason",
                  "requested_at", "finished_at", "remark", "created_at"]
        read_only_fields = fields

    # 整表只读：写入只走 service（见模块 docstring）
    WRITABLE_FIELDS = frozenset()


class StockSnapshotSerializer(WhitelistModelSerializer):
    """外部仓库存快照：只读展示，永远不给写。"""

    warehouse_code = serializers.CharField(source="warehouse.code",
                                           read_only=True)

    class Meta:
        model = StockSnapshot
        fields = ["id", "warehouse", "warehouse_code", "material_code",
                  "quantity", "captured_at", "source"]
        read_only_fields = fields

    WRITABLE_FIELDS = frozenset()


class MaterialIssueLineSerializer(serializers.ModelSerializer):
    operation_name = serializers.CharField(source="operation.name", read_only=True,
                                           allow_null=True, default=None)
    pending_qty = serializers.DecimalField(max_digits=12, decimal_places=3,
                                           read_only=True)

    class Meta:
        model = MaterialIssueLine
        fields = ["id", "seq", "operation", "operation_name",
                  "material_code", "material_name", "unit",
                  "need_qty", "issued_qty", "pending_qty", "remark"]


class MaterialIssueSerializer(serializers.ModelSerializer):
    """生产投料单（含行）。只读 —— 生成的唯一入口是开工/手动生成动作。

    为什么不开放 PATCH：应投量是 BOM×计划量算出来的，手改就与 BOM 脱钩了；
    要对不上就走"改 BOM 后重新生成"，那样来源可追溯。
    """

    lines = MaterialIssueLineSerializer(many=True, read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    workshop_display = serializers.CharField(source="get_workshop_display",
                                             read_only=True)
    pending_qty = serializers.DecimalField(max_digits=12, decimal_places=3,
                                           read_only=True)
    has_pending_lines = serializers.SerializerMethodField()

    def get_has_pending_lines(self, obj):
        return any(line.pending_qty > 0 for line in obj.lines.all())

    class Meta:
        model = MaterialIssue
        fields = ["id", "issue_no", "dispatch_no", "work_order_no", "workshop",
                  "workshop_display", "plan_qty", "status", "status_display",
                  "pending_qty", "has_pending_lines", "remark", "lines", "created_at", "updated_at"]


class MaterialMoveTaskLineSerializer(WhitelistModelSerializer):
    """搬运任务行（只读随任务返回）。"""
    WRITABLE_FIELDS = frozenset(["material_code", "material_name", "batch_no",
                                 "qty", "unit", "label_no"])

    class Meta:
        model = MaterialMoveTaskLine
        fields = ["id", "seq", "material_code", "material_name", "batch_no",
                  "qty", "unit", "label_no"]


class MaterialMoveTaskSerializer(WhitelistModelSerializer):
    """搬运任务（列表 + 详情共用）。

    派生字段（`duration_min` / `on_time` / `is_auto`）在服务层算一次，
    前端只显示 —— C-004：结论只算一遍，两个看板各算一次迟早出现两个数。
    """
    WRITABLE_FIELDS = frozenset(["executor_type", "carrier_code", "remark",
                                 "promised_at", "from_ref_type", "from_ref_no"])

    lines = MaterialMoveTaskLineSerializer(many=True, read_only=True)
    direction_display = serializers.CharField(source="get_direction_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    executor_display = serializers.CharField(source="get_executor_type_display", read_only=True)
    confirm_display = serializers.CharField(source="get_confirm_mode_display", read_only=True)
    from_location_code = serializers.CharField(source="from_location.code", read_only=True)
    to_location_code = serializers.CharField(source="to_location.code", read_only=True,
                                             allow_null=True)
    is_auto = serializers.BooleanField(read_only=True)
    duration_min = serializers.SerializerMethodField()
    on_time = serializers.SerializerMethodField()
    warehouse_mismatch = serializers.SerializerMethodField()

    class Meta:
        model = MaterialMoveTask
        fields = [
            "id", "task_no", "direction", "direction_display",
            "executor_type", "executor_display", "is_auto",
            "status", "status_display",
            "from_location_code", "to_location_code",
            "to_warehouse_code", "actual_warehouse_code", "warehouse_mismatch",
            "carrier_code", "wms_system_code", "wcs_system_code",
            "from_ref_type", "from_ref_no", "robot_task_code", "robot_code",
            "promised_at", "dispatched_at", "arrived_at", "confirmed_at",
            "duration_min", "on_time",
            "confirm_mode", "confirm_display", "confirm_by", "remark",
            "lines", "created_at",
        ]
        read_only_fields = fields

    def get_duration_min(self, obj):
        from mds.move_service import task_metrics
        return task_metrics(obj)["duration_min"]

    def get_on_time(self, obj):
        from mds.move_service import task_metrics
        return task_metrics(obj)["on_time"]

    def get_warehouse_mismatch(self, obj):
        """期望仓与回执仓不一致 → True。WMS 有权改道，但改道要看得见。"""
        a, b = (obj.to_warehouse_code or ""), (obj.actual_warehouse_code or "")
        return bool(a and b and a != b)
