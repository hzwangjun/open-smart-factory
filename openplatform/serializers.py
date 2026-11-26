"""开放平台序列化器。

三条贯穿全文件的规则（都不是风格问题，是安全问题）：

1. **写字段白名单**：全部继承 `WhitelistModelSerializer`，
   默认全只读、显式声明可写 —— 与本项目其它模块同一套口径。
2. **口令/密钥只写不回显**：`Gateway.password` 是 write_only，
   `NorthboundSystem.auth_config` 也是 write_only，出参给的是脱敏副本。
   为什么不能"只在前端隐藏"：前端隐藏只是 UI 行为，任何人拿 curl
   打一次 GET 就能拿到明文口令 —— 类型级的"永远不出现在响应里"才算防住。
3. **嵌套写入必须显式同步**：物模型的 properties、北向接口的 mappings
   由本文件的 create/update 负责落库，不靠 DRF 的魔法（DRF 默认不支持
   可写嵌套，硬开会有"父对象已保存、子对象悄悄丢了"的问题）。
"""

from rest_framework import serializers

from common.serializers import WhitelistModelSerializer

from .models import (ApiDirection, DataPoint, Device, FieldMapping, Gateway,
                     NorthboundApi, NorthboundSystem, ThingModel, ThingProperty)
from .services import TRANSFORMS


# ==================== 脱敏 ====================
MASK = "***"
# 键名里出现这些词就按密钥处理。宁可多脱（把 client_id 也打掉）
# 也不要漏 —— 漏一次就是一次凭证泄露。
SECRET_HINTS = ("token", "secret", "password", "passwd", "key", "credential",
                "signature", "private")


def _is_secret_key(key):
    low = str(key).lower()
    return any(h in low for h in SECRET_HINTS)


def mask_secrets(cfg):
    """把 JSON 配置里的密钥值换成 ***（递归处理嵌套 dict/list）。"""
    if isinstance(cfg, dict):
        return {k: (MASK if _is_secret_key(k) and v not in (None, "", [], {})
                    else mask_secrets(v))
                for k, v in cfg.items()}
    if isinstance(cfg, list):
        return [mask_secrets(v) for v in cfg]
    return cfg


# ==================== 南向：网关 ====================
class GatewaySerializer(WhitelistModelSerializer):
    """网关 CRUD。

    `password` 是 write_only：POST/PATCH 可以传明文（服务端立刻哈希落库），
    但**任何响应都不会包含它**。前端要显示"配没配口令"只能看 `has_secret`。
    """

    password = serializers.CharField(write_only=True, required=False,
                                    allow_blank=True, max_length=128)
    has_secret = serializers.BooleanField(read_only=True)
    endpoint = serializers.CharField(read_only=True)
    gateway_type_display = serializers.CharField(
        source="get_gateway_type_display", read_only=True)
    protocol_display = serializers.CharField(
        source="get_protocol_display", read_only=True)
    status_display = serializers.CharField(
        source="get_status_display", read_only=True)
    device_count = serializers.SerializerMethodField()
    # ---- 级联离线（2026-10-26）----
    # 与 `status` 是两件事：`status` 是网关自己最后一次上报的状态，心跳停了
    # **没有人去改它**，所以它会一直停在 online。`offline` 才是"此刻是否不可达"。
    offline = serializers.SerializerMethodField()
    offline_reason = serializers.SerializerMethodField()

    class Meta:
        model = Gateway
        fields = ["id", "code", "name", "gateway_type", "gateway_type_display",
                  "protocol", "protocol_display", "host", "port",
                  "username", "password", "has_secret", "endpoint",
                  "status", "status_display", "last_seen_at", "remark",
                  "device_count", "offline", "offline_reason",
                  "created_at", "updated_at"]

    WRITABLE_FIELDS = {"code", "name", "gateway_type", "protocol", "host",
                       "port", "username", "password", "status", "remark"}

    def _off(self, obj):
        cached = getattr(obj, "_offline_cache", None)
        if cached is not None:
            return cached
        from openplatform import quality as iot_quality

        res = iot_quality.gateway_payload(obj)
        obj._offline_cache = res
        return res

    def get_offline(self, obj):
        return self._off(obj)["offline"]

    def get_offline_reason(self, obj):
        return self._off(obj)["offline_reason"]

    def get_device_count(self, obj):
        # 列表接口在 queryset 上 annotate 了 device_total（见 GatewayViewSet），
        # 有就直接用；单条对象退回一次 count()。
        total = getattr(obj, "device_total", None)
        return total if total is not None else obj.devices.count()

    def create(self, validated_data):
        raw = validated_data.pop("password", "")
        gw = Gateway(**validated_data)
        if raw:
            gw.set_secret(raw)
        gw.save()
        return gw

    def update(self, instance, validated_data):
        raw = validated_data.pop("password", None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        # None / 未传 = 不动口令；空串 = 清除口令（前端"清空"按钮）
        if raw is not None:
            instance.set_secret(raw)
        instance.save()
        return instance

    def validate(self, attrs):
        port = attrs.get("port", getattr(self.instance, "port", None))
        if port is not None and not (0 < int(port) <= 65535):
            raise serializers.ValidationError({"port": "端口必须在 1-65535 之间"})
        host = attrs.get("host", getattr(self.instance, "host", ""))
        status = attrs.get("status", getattr(self.instance, "status", ""))
        if status == "online" and not host:
            # 在线但没有主机 = 自相矛盾的状态，宁可拒绝
            raise serializers.ValidationError(
                {"host": "标记为在线必须填写主机地址"})
        return attrs


# ==================== 南向：物模型 ====================
class ThingPropertySerializer(WhitelistModelSerializer):
    address = serializers.CharField(required=False, allow_blank=True, default="", max_length=64)
    data_type_display = serializers.CharField(
        source="get_data_type_display", read_only=True)
    access_display = serializers.CharField(
        source="get_access_display", read_only=True)

    class Meta:
        model = ThingProperty
        fields = ["id", "thing_model", "identifier", "name", "data_type",
                  "data_type_display", "unit", "access", "access_display",
                  "min_value", "max_value", "enum_values", "sort",
                  # 点位配置三件套：配了要能读回来，否则"配了看不到"
                  "address", "byte_order", "scale"]

    WRITABLE_FIELDS = {"identifier", "name", "data_type", "unit", "access",
                       "min_value", "max_value", "enum_values", "sort",
                       "address", "byte_order", "scale"}

    def validate(self, attrs):
        identifier = (attrs.get("identifier")
                      or (self.instance.identifier if self.instance else ""))
        if identifier and not identifier.replace("_", "").isalnum():
            raise serializers.ValidationError(
                {"identifier": "标识符只允许字母、数字、下划线（如 temperature）"})

        # scale 不能为 0：0 会让所有采集值变成 0，而且不报错。
        # DB 也有 CheckConstraint，这里再拦一次是为了给**看得懂的 400**
        # （撞约束只会得到"数据已存在或正在被使用"，用户想不到是缩放系数）。
        if "scale" in attrs and not attrs["scale"]:
            raise serializers.ValidationError(
                {"scale": "缩放系数不能为 0：会让这个属性的所有采集值变成 0"})

        # 同一物模型内，非空点位地址不得重复。
        # 两个属性配到同一个寄存器 = 采上来永远是同一个值，且不报错。
        address = (attrs.get("address")
                   if "address" in attrs
                   else (self.instance.address if self.instance else ""))
        address = (address or "").strip()
        tm = (attrs.get("thing_model")
              or (self.instance.thing_model if self.instance else None))
        if address and tm is not None:
            dup = ThingProperty.objects.filter(thing_model=tm, address=address)
            if self.instance is not None:
                dup = dup.exclude(pk=self.instance.pk)
            if dup.exists():
                raise serializers.ValidationError(
                    {"address": f"点位地址 {address} 已被本物模型下的属性"
                                f"「{dup.first().identifier}」占用。"
                                f"两个属性读同一个寄存器，采上来会永远是同一个值"})
        return attrs


class ThingModelSerializer(WhitelistModelSerializer):
    """物模型 + 属性**嵌套读写**。

    `properties` 的同步策略是「按 identifier 对账」而不是「先删后建」：
    对账能保住已有属性行的 id（前端表格的行 key、以及以后可能挂的告警规则
    都依赖它），先删后建会让每次保存都把 id 全部换一遍。
    """

    properties = ThingPropertySerializer(many=True, required=False)
    property_count = serializers.SerializerMethodField()
    device_count = serializers.SerializerMethodField()

    class Meta:
        model = ThingModel
        fields = ["id", "code", "name", "category", "version", "description",
                  "is_active", "properties", "property_count", "device_count",
                  "created_at", "updated_at"]

    WRITABLE_FIELDS = {"code", "name", "category", "version", "description",
                       "is_active", "properties"}

    def get_property_count(self, obj):
        return obj.properties.count()

    def get_device_count(self, obj):
        return obj.devices.count()

    # ---------- 校验 ----------
    def validate_properties(self, value):
        # 同一次提交里，非空点位地址也不能重复（只查 payload，库里已有的
        # 由单条序列化器的校验负责 —— 两条都留着，缺一处就会漏）。
        addrs = [(p.get("address") or "").strip() for p in value]
        addrs = [a for a in addrs if a]
        dup_addr = {a for a in addrs if addrs.count(a) > 1}
        if dup_addr:
            raise serializers.ValidationError(
                f"点位地址重复：{'、'.join(sorted(dup_addr))}。"
                f"同一物模型下一个寄存器只能对应一个属性")

        ids = [p.get("identifier") for p in value]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            # 同一模型下 identifier 是 DataPoint 的 key，重复会让两个属性
            # 抢同一行数据点（后写的静默覆盖），必须当场拒。
            raise serializers.ValidationError(
                f"属性标识符重复：{'、'.join(sorted(dup))}。"
                f"同一物模型下标识符必须唯一（它是数据点的 key）")
        return value

    # ---------- 写 ----------
    def create(self, validated_data):
        props = validated_data.pop("properties", [])
        tm = ThingModel.objects.create(**validated_data)
        for p in props:
            ThingProperty.objects.create(thing_model=tm, **p)
        return tm

    def update(self, instance, validated_data):
        props = validated_data.pop("properties", None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.save()
        if props is not None:
            self._sync_properties(instance, props)
        return instance

    @staticmethod
    def _sync_properties(tm, props):
        """按 identifier 对账：有则更、无则建、缺则删。"""
        existing = {p.identifier: p for p in tm.leaf_properties()}
        keep = set()
        for data in props:
            ident = data.get("identifier")
            if not ident:
                continue
            keep.add(ident)
            row = existing.get(ident)
            if row is None:
                ThingProperty.objects.create(thing_model=tm, **data)
            else:
                for k, v in data.items():
                    setattr(row, k, v)
                row.save()
        # 没出现在本次提交里的属性 = 用户删掉了
        tm.properties.exclude(identifier__in=keep).delete()


# ==================== 南向：设备 ====================
class DeviceSerializer(WhitelistModelSerializer):
    thing_model_code = serializers.CharField(source="thing_model.code",
                                             read_only=True)
    thing_model_name = serializers.CharField(source="thing_model.name",
                                             read_only=True)
    gateway_code = serializers.CharField(source="gateway.code", read_only=True,
                                         allow_null=True)
    gateway_name = serializers.CharField(source="gateway.name", read_only=True,
                                         allow_null=True)
    machine_code = serializers.CharField(source="machine.code", read_only=True,
                                         allow_null=True)
    machine_name = serializers.CharField(source="machine.name", read_only=True,
                                         allow_null=True)
    workshop = serializers.CharField(read_only=True)
    effective_protocol = serializers.CharField(read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    datapoint_count = serializers.SerializerMethodField()
    # ---- 数据质量位（2026-10-26）----
    # 为什么放在详情/列表上而不是单独开接口：这个字段的用途就是**列表一眼扫**——
    # 哪台设备的数据不可信。单独开接口就得前端再 merge 一次，还会出现
    # "状态列是 3 秒前取、质量列是 8 秒前取"的两份时间基准。
    quality = serializers.SerializerMethodField()
    quality_reason = serializers.SerializerMethodField()
    quality_age_sec = serializers.SerializerMethodField()
    quality_ttl_sec = serializers.SerializerMethodField()

    class Meta:
        model = Device
        fields = ["id", "code", "name", "thing_model", "thing_model_code",
                  "thing_model_name", "gateway", "gateway_code", "gateway_name",
                  "machine", "machine_code", "machine_name", "workshop",
                  "protocol_override", "effective_protocol", "address",
                  "status", "status_display", "last_seen_at", "is_active",
                  "datapoint_count", "quality", "quality_reason",
                  "quality_age_sec", "quality_ttl_sec",
                  "equipment", "scope_workshop", "external_source", "external_id", "created_at", "updated_at"]

    # status / last_seen_at 不可写：它们只能由采集上报或探活结果推进。
    # 允许后台直接改 status，就会出现"页面显示在线、实际早就断了"这种
    # 自欺欺人的状态（和工单 status 只读同一个道理）。
    WRITABLE_FIELDS = {"code", "name", "thing_model", "gateway", "machine",
                       "protocol_override", "address", "is_active", "equipment", "scope_workshop"}

    def get_datapoint_count(self, obj):
        # 列表接口在 queryset 上 annotate 了 datapoint_total（见 DeviceViewSet），
        # 有就直接用 —— 逐行 count() 在 130 行时是 130 条 SQL。
        total = getattr(obj, "datapoint_total", None)
        return total if total is not None else obj.datapoints.count()

    # ---- 质量位 ----
    def _q(self, obj):
        """算一次，四个字段共用（SerializerMethodField 会各调一次，
        不缓存就是同一行算四遍 —— 列表 130 行等于 520 次判定）。"""
        cached = getattr(obj, "_quality_cache", None)
        if cached is not None:
            return cached
        from openplatform import quality as iot_quality

        gw = obj.gateway
        grace = None
        if gw is not None:
            # 网关宽限按**每请求**缓存：一个网关下常有十几台设备，
            # 不缓存就是十几条一模一样的 IotSource 查询。
            # 缓存放 context 而不是对象上 —— `select_related` 会给每行
            # 建独立的 Gateway 实例，挂在对象上的缓存命中不了。
            memo = self.context.setdefault("_gw_grace", {})
            if gw.pk not in memo:
                memo[gw.pk] = iot_quality.gateway_ttl_sec(gw)
            grace = memo[gw.pk]

        # 用 hasattr 区分两种 None：
        #   · 有 annotation 且值是 None → 这台设备**从来没采到过**数据（UNCERTAIN）
        #   · 根本没有 annotation       → 单条对象（POST 返回 / 后台详情），要查一次库
        # 只用 getattr(..., None) 判断会把前者也当后者，白查一次 SQL。
        if hasattr(obj, "last_collected"):
            res = iot_quality.quality_of(obj, last_at=obj.last_collected, grace=grace)
        else:
            res = iot_quality.quality_of(obj, grace=grace)
        obj._quality_cache = res
        return res

    def get_quality(self, obj):
        return self._q(obj)["quality"]

    def get_quality_reason(self, obj):
        return self._q(obj)["reason"]

    def get_quality_age_sec(self, obj):
        return self._q(obj)["age_sec"]

    def get_quality_ttl_sec(self, obj):
        return self._q(obj)["ttl_sec"]

    def validate(self, attrs):
        gateway = attrs.get("gateway", getattr(self.instance, "gateway", None))
        from common.scope import scoped, visible_workshops
        from mdm.models import Machine
        from wcs.models import WcsEquipment
        from common.enums import Workshop
        machine=attrs.get('machine',getattr(self.instance,'machine',None))
        equipment=attrs.get('equipment',getattr(self.instance,'equipment',None))
        workshop=attrs.get('scope_workshop',getattr(self.instance,'scope_workshop',''))
        if machine and equipment:raise serializers.ValidationError('设备不能同时关联生产机台和仓储设备')
        if machine and not scoped(Machine).filter(pk=machine.pk).exists():raise serializers.ValidationError('生产设备不在可见范围内')
        if equipment:
            qs=scoped(WcsEquipment,'warehouse__workshop')
            if not qs.filter(pk=equipment.pk).exists():raise serializers.ValidationError('仓储设备不在可见范围内')
        if workshop and workshop not in Workshop.values:raise serializers.ValidationError('归属车间无效')
        shops=visible_workshops()
        if shops is not None and (not list(shops) or (workshop and workshop not in shops)):raise serializers.ValidationError('归属车间不在可见范围内')
        # 有网关时设备协议可以留空（沿用网关协议）；没有网关就必须显式指定，
        # 否则采集侧不知道该用哪种协议去读 —— 这种"配了一半"的设备
        # 上线后表现为永远 unknown，排障成本极高，所以在写入口就拦住。
        override = attrs.get("protocol_override",
                             getattr(self.instance, "protocol_override", ""))
        if gateway is None and not override:
            raise serializers.ValidationError({
                "protocol_override":
                    "没有所属网关时，必须指定协议（否则不知道用哪种方式采集）"})
        return attrs


# ==================== 北向：系统 ====================
class NorthboundSystemSerializer(WhitelistModelSerializer):
    """北向系统 CRUD，`auth_config` 写入用真值、读出用脱敏副本。"""

    auth_config = serializers.JSONField(write_only=True, required=False)
    auth_config_masked = serializers.SerializerMethodField()
    auth_keys = serializers.SerializerMethodField()
    auth_type_display = serializers.CharField(source="get_auth_type_display",
                                              read_only=True)
    api_count = serializers.SerializerMethodField()

    class Meta:
        model = NorthboundSystem
        fields = ["id", "code", "name", "business_direction", "base_url", "auth_type",
                  "auth_type_display", "auth_config", "auth_config_masked",
                  "auth_keys", "timeout_seconds", "retry_times", "is_active",
                  "api_count", "created_at", "updated_at"]

    WRITABLE_FIELDS = {"code", "name", "business_direction", "base_url", "auth_type", "auth_config",
                       "timeout_seconds", "retry_times", "is_active"}

    def validate_business_direction(self, value):
        if value not in ('north', 'south'):
            raise serializers.ValidationError('请选择北向或南向。')
        if self.instance and value != 'south':
            from openplatform.connection_models import IotSource
            from openplatform.transport_models import TransportProfile
            if IotSource.objects.filter(system=self.instance).exists() or TransportProfile.objects.filter(system=self.instance).exists():
                raise serializers.ValidationError('该系统已用于南向采集或搬运接入，请先解除关联。')
        return value

    def get_auth_config_masked(self, obj):
        return mask_secrets(obj.auth_config or {})

    def get_auth_keys(self, obj):
        """只给键名，不给值 —— 前端表单据此渲染"需要填哪几项"。"""
        return sorted((obj.auth_config or {}).keys())

    def get_api_count(self, obj):
        return obj.apis.count()

    def update(self, instance, validated_data):
        """auth_config 按**键合并**，并把回传的 *** 当作"未修改"。

        为什么不能整体覆盖
        -----------------
        前端拿到的是脱敏副本，用户改个超时时间再保存时，回传的
        client_secret 就是 "***"。整体覆盖会把它真的写成 "***" ——
        下次调用就鉴权失败，而界面上看起来"配着呢"，是极难查的一类故障。
        所以：跳过 ***，其余键合并（不删旧键）。
        """
        cfg = validated_data.pop("auth_config", None)
        if cfg is not None:
            merged = dict(instance.auth_config or {})
            for k, v in (cfg or {}).items():
                if isinstance(v, str) and v.strip() == MASK:
                    continue
                merged[k] = v
            instance.auth_config = merged
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.save()
        return instance

    def validate_timeout_seconds(self, v):
        if not (1 <= int(v) <= 120):
            raise serializers.ValidationError("超时应在 1-120 秒之间")
        return v


# ==================== 北向：字段映射 ====================
class FieldMappingSerializer(WhitelistModelSerializer):
    class Meta:
        model = FieldMapping
        fields = ["id", "api", "source_field", "target_field", "transform",
                  "is_required"]

    WRITABLE_FIELDS = {"source_field", "target_field", "transform",
                       "is_required"}
    # api 必须登记，否则 `POST /api/v1/open/mappings/` 建单时 api 被静默丢弃
    # → api_id 为 NULL → IntegrityError → 409「数据已存在」。
    # 这是本项目第三次踩同一个坑（前两次：WorkOrder.product / ProcessStep.route），
    # 现在由 common/tests.py::CreateReachabilityTests 兜着 —— 它就是被那条闸门抓出来的。
    CREATE_ONLY_FIELDS = {"api"}

    def validate_transform(self, v):
        if (v or "") not in TRANSFORMS:
            raise serializers.ValidationError(
                f"不支持的转换「{v}」，可用："
                f"{'、'.join(k for k in TRANSFORMS if k) or '（仅空）'}")
        return v or ""

    def validate(self, attrs):
        src = (attrs.get("source_field")
               or (self.instance.source_field if self.instance else ""))
        tgt = (attrs.get("target_field")
               or (self.instance.target_field if self.instance else ""))
        if not src or not tgt:
            raise serializers.ValidationError(
                {"detail": "我方字段与对方字段都必须填写"})
        return attrs


# ==================== 北向：接口 ====================
class NorthboundApiSerializer(WhitelistModelSerializer):
    """北向接口 + 字段映射嵌套读写。"""

    mappings = FieldMappingSerializer(many=True, required=False)
    mapping_count = serializers.SerializerMethodField()
    system_code = serializers.CharField(source="system.code", read_only=True)
    system_name = serializers.CharField(source="system.name", read_only=True)
    direction_display = serializers.CharField(source="get_direction_display",
                                              read_only=True)

    class Meta:
        model = NorthboundApi
        fields = ["id", "system", "system_code", "system_name", "code", "name",
                  "direction", "direction_display", "method", "path",
                  "request_schema", "response_schema", "enabled",
                  "mappings", "mapping_count", "created_at", "updated_at"]

    WRITABLE_FIELDS = {"system", "code", "name", "direction", "method", "path",
                       "request_schema", "response_schema", "enabled",
                       "mappings"}

    def get_mapping_count(self, obj):
        return obj.mappings.count()

    def validate_direction(self, v):
        if v not in dict(ApiDirection.choices):
            raise serializers.ValidationError("方向只能是 out 或 in")
        return v

    def validate_method(self, v):
        v = (v or "").upper().strip()
        if v not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise serializers.ValidationError("方法只支持 GET/POST/PUT/PATCH/DELETE")
        return v

    def validate_mappings(self, value):
        targets = [m.get("target_field") for m in value]
        dup = {t for t in targets if t and targets.count(t) > 1}
        if dup:
            # 同一个对方字段被映射两次 = 后写的静默覆盖前面的，
            # 用户会以为两条都生效。必须当场拒。
            raise serializers.ValidationError(
                f"对方字段重复映射：{'、'.join(sorted(dup))}")
        for m in value:
            t = m.get("transform") or ""
            if t not in TRANSFORMS:
                raise serializers.ValidationError(
                    f"不支持的转换「{t}」，可用："
                    f"{'、'.join(k for k in TRANSFORMS if k) or '（仅空）'}")
        return value

    def create(self, validated_data):
        rows = validated_data.pop("mappings", [])
        api = NorthboundApi.objects.create(**validated_data)
        for row in rows:
            FieldMapping.objects.create(api=api, **row)
        return api

    def update(self, instance, validated_data):
        rows = validated_data.pop("mappings", None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.save()
        if rows is not None:
            self._sync_mappings(instance, rows)
        return instance

    @staticmethod
    def _sync_mappings(api, rows):
        """映射按**全量替换**（因为 unique_together 是 api+target_field，
        按 target 对账跟"整表替换"等价，代码更短、也不会留下孤儿行）。"""
        api.mappings.all().delete()
        for row in rows:
            FieldMapping.objects.create(api=api, **row)


# ==================== 数据点 ====================
class DataPointSerializer(serializers.ModelSerializer):
    device_code = serializers.CharField(source="device.code", read_only=True)
    device_name = serializers.CharField(source="device.name", read_only=True)

    class Meta:
        model = DataPoint
        fields = ["id", "device", "device_code", "device_name", "identifier",
                  "value", "num_value", "collected_at"]
        read_only_fields = fields


# ==================== 物模型属性（下拉/参照用） ====================
class ThingPropertyBrief(serializers.ModelSerializer):
    """给设备详情/数据点渲染用的精简属性（只给要显示的字段）。"""

    class Meta:
        model = ThingProperty
        fields = ["identifier", "name", "data_type", "unit", "access",
                  "min_value", "max_value", "enum_values"]
        read_only_fields = fields
