"""WCS 序列化器。"""

from rest_framework import serializers

from wcs.models import EquipmentAlarm, WcsEquipment


class EquipmentSerializer(serializers.ModelSerializer):
    equipment_type_display = serializers.CharField(
        source="get_equipment_type_display", read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    # 状态来源（manual / iot / timeout）：回答"这个状态是谁改的"。
    # 没有它的话，采集自动回落和人手工点成离线在界面上长得一模一样。
    status_source_display = serializers.CharField(
        source="get_status_source_display", read_only=True)
    warehouse_code = serializers.CharField(source="warehouse.code",
                                           read_only=True, default=None)
    # 心跳判定是**计算值**，不入库：入库存了就会和 last_seen_at 分叉，
    # 而分叉不报错 —— 界面显示"在线"、实际已经五分钟没心跳。
    heartbeat_state = serializers.SerializerMethodField()
    library_display = serializers.CharField(source="get_library_display",
                                            read_only=True)
    # 接入方式（2026-11-12）：这一列回答"这台设备能不能接进来"。
    # 直接透出枚举值 + 中文，前端按值着色（不硬编码中文，避免两处翻译）。
    control_access_display = serializers.CharField(
        source="get_control_access_display", read_only=True)
    # 作业环节（2026-11-12）：入库 / 库内 / 出库 / 通用。
    # 与「类型」是两个正交维度 —— 同一台输送机可能在入库段也可能在出库段。
    stage_display = serializers.CharField(
        source="get_stage_display", read_only=True)
    # 南向是否已经建了对应的 Device：`iot_devices` 是 Device.equipment 的反向。
    # 用计数而不是布尔，是因为一台设备理论上可能挂多个采集点（状态 + 能耗），
    # 显示"2"比显示"已接入"更有信息量。
    iot_device_count = serializers.SerializerMethodField()
    # 规格摘要：列表页只有一列放规格，而 spec 是任意键值，
    # 让前端自己拼会出现"每行拼得不一样"。后端统一拼一条人话，
    # 前端只负责显示（列表页不该有业务拼接逻辑）。
    spec_summary = serializers.SerializerMethodField()

    class Meta:
        model = WcsEquipment
        fields = ["id", "code", "name", "equipment_type",
                  "equipment_type_display", "warehouse", "warehouse_code",
                  "serves_row", "is_active", "status", "status_display",
                  "status_source", "status_source_display",
                  "last_seen_at", "status_changed_at", "heartbeat_state",
                  "remark",
                  # 2026-10-21 规格字段（清单导入）
                  "brand", "model_no", "library", "library_display",
                  "location_desc", "spec", "spec_summary", "qty_note",
                  # 2026-11-12 接入口径
                  "control_access", "control_access_display",
                  "iot_device_count",
                  # 2026-11-12 作业环节
                  "stage", "stage_display"]
        # 状态只能由设备上报或人改，**不走这个接口**：这里允许 PATCH status，
        # 等于给了一条"人工把急停改成在线"的旁路，而急停未复位就上线是设备事故。
        # status_source 同理只读：能让前端填它，就等于允许伪造"这是设备报的"。
        read_only_fields = ["status", "status_source", "last_seen_at",
                            "status_changed_at"]

    def get_heartbeat_state(self, obj):
        return obj.heartbeat_state()

    def get_iot_device_count(self, obj):
        """南向已建的 Device 条数。

        优先用视图 annotate 出来的 `iot_device_n`：列表一次 20 行，
        逐行 `.count()` 就是 20 条 SQL，而这类 N+1 不会报错、只是越用越慢。
        没有 annotate 时（详情页单条、admin 里）再退回真实 count。
        """
        n = getattr(obj, "iot_device_n", None)
        return n if n is not None else obj.iot_devices.count()

    def get_spec_summary(self, obj):
        """把 spec 里最关键的 2~3 个数拼成一句。

        只挑"外行也看得懂"的：载重、层数、速度、外形尺寸。
        像 rows/cols/depth 这种建模用的参数不往列表里放 ——
        列表要回答"这是一台什么设备"，不是"它怎么建模"。
        """
        spec = obj.spec or {}
        parts = []
        if spec.get("load_kg"):
            parts.append(f"载重 {spec['load_kg']}kg")
        if spec.get("levels"):
            parts.append(f"{spec['levels']} 层")
        if spec.get("slots"):
            parts.append(f"{spec['slots']} 货位")
        if spec.get("speed_mps"):
            parts.append(f"{spec['speed_mps']}m/s")
        if spec.get("length_mm") and spec.get("width_mm"):
            parts.append(f"{spec['length_mm']}×{spec['width_mm']}mm")
        elif spec.get("box_w_mm"):
            parts.append(f"{spec['box_w_mm']}×{spec['box_h_mm']}mm 箱")
        if spec.get("aisles"):
            parts.append(f"{spec['aisles']} 巷道")
        if not parts:
            raw = (spec.get("raw") or "").strip()
            # 没有结构化参数时退回原文前 28 字：宁可显示人话原文，
            # 也不要显示一个空列（空列会被读成"这台设备没有规格"）
            return raw[:28] + ("…" if len(raw) > 28 else "")
        return " · ".join(parts)


# ==================== 设备报警 ====================
class EquipmentAlarmSerializer(serializers.ModelSerializer):
    equipment_code = serializers.CharField(source="equipment.code",
                                           read_only=True)
    equipment_name = serializers.CharField(source="equipment.name",
                                           read_only=True)
    level_display = serializers.CharField(source="get_level_display",
                                          read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)

    class Meta:
        model = EquipmentAlarm
        # **整表只读**：报警是事实记录，写入口只有两个动作（ack / clear）
        # 和上报接口 `POST /wcs/alarms/report/`。允许 PATCH 就能把"严重"改成"提示"，
        # 而那种改动不会留下任何痕迹。
        fields = ["id", "alarm_no", "equipment", "equipment_code",
                  "equipment_name", "alarm_code", "level", "level_display",
                  "message", "occurred_at", "ack_at", "ack_by", "cleared_at",
                  "status", "status_display", "created_at"]
        read_only_fields = fields
