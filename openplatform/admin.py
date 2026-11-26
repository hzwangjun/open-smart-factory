"""开放平台后台（/admin）。

后台只做"看"和"补录"，刻意**不提供**的东西：

- 网关口令的可读回显：`password` 存的是 PBKDF2 密文，表单里只显示
  "是否已配置"。想改口令就重新输入一次 —— 没有"看回来"这条路。
- DataPoint 的新增/修改：数据点只能由采集写入。允许后台手改，
  等于允许人伪造"设备当前 25℃"，而它会被当成真值展示。
"""

from django.contrib import admin

from .connection_models import ExternalCodeMap
from .models import (AiProvider, DataPoint, Device, FieldMapping, Gateway,
                     McpServer, NorthboundApi, NorthboundSystem, ThingModel,
                     ThingProperty)


class ThingPropertyInline(admin.TabularInline):
    model = ThingProperty
    extra = 0
    fields = ["identifier", "name", "data_type", "unit", "access", "sort"]
    ordering = ["sort", "id"]


@admin.register(ThingModel)
class ThingModelAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "category", "version", "is_active"]
    list_filter = ["category", "is_active"]
    search_fields = ["code", "name"]
    inlines = [ThingPropertyInline]


@admin.register(Gateway)
class GatewayAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "gateway_type", "protocol", "endpoint",
                    "status", "last_seen_at"]
    list_filter = ["gateway_type", "protocol", "status"]
    search_fields = ["code", "name", "host"]
    # 口令绝不回显（也不给编辑框）：改口令走 API 或重录。
    exclude = ["password"]
    readonly_fields = ["last_seen_at", "created_at", "updated_at"]


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    exclude = ['ingest_token_hash']
    list_display = ["code", "name", "thing_model", "gateway", "machine",
                    "status", "last_seen_at", "is_active"]
    list_filter = ["status", "is_active", "thing_model", "gateway"]
    search_fields = ["code", "name", "address"]
    # status / last_seen_at 由采集推进，后台不给改（与工单 status 同理）
    readonly_fields = ["status", "last_seen_at", "created_at", "updated_at"]
    autocomplete_fields = ["thing_model"]


class FieldMappingInline(admin.TabularInline):
    model = FieldMapping
    extra = 0
    fields = ["source_field", "target_field", "transform", "is_required"]


@admin.register(NorthboundSystem)
class NorthboundSystemAdmin(admin.ModelAdmin):
    exclude = ['inbound_token_hash']
    list_display = ["code", "name", "base_url", "auth_type", "is_active"]
    list_filter = ["auth_type", "is_active"]
    search_fields = ["code", "name", "base_url"]


@admin.register(NorthboundApi)
class NorthboundApiAdmin(admin.ModelAdmin):
    list_display = ["system", "code", "name", "direction", "method", "path",
                    "enabled"]
    list_filter = ["direction", "enabled", "system"]
    search_fields = ["code", "name", "path"]
    inlines = [FieldMappingInline]


@admin.register(DataPoint)
class DataPointAdmin(admin.ModelAdmin):
    """只读展示：数据点只能由采集写入。"""

    list_display = ["device", "identifier", "value", "num_value",
                    "collected_at"]
    list_filter = ["device__thing_model"]
    search_fields = ["device__code", "identifier"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# ==================== AI 接入（2026-10-22 新增）====================
# 后台只作为"救命入口"：日常在「开放平台 → AI 接入」页里配。
# 但配置错了导致页面进不去时，这里必须能改 —— 所以不设 has_change_permission=False。
# ⚠ 后台编辑**能看到明文密钥**（admin 是服务端渲染、给管理员看的）；
#   前端接口则永远只回掩码。两者的安全边界不同，别把这条当成"前端也能看"。
@admin.register(AiProvider)
class AiProviderAdmin(admin.ModelAdmin):
    list_display = ["name", "kind", "model_generation", "model_name", "has_key_display",
                    "is_default", "enabled", "updated_at"]
    list_filter = ["kind", "is_default", "enabled"]
    search_fields = ["name", "model_name", "base_url"]

    @admin.display(description="已配密钥", boolean=True)
    def has_key_display(self, obj):
        return bool(obj.api_key)


@admin.register(McpServer)
class McpServerAdmin(admin.ModelAdmin):
    list_display = ["name", "transport", "command", "url", "enabled",
                    "updated_at"]
    list_filter = ["transport", "enabled"]
    search_fields = ["name", "command", "url"]


from .models import IntegrationCall, TelemetryMessage, TelemetrySample


class RuntimeAuditAdmin(admin.ModelAdmin):
    """Runtime records are evidence; administrators may inspect but never rewrite them."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TelemetryMessage)
class TelemetryMessageAdmin(RuntimeAuditAdmin):
    list_display = ['id', 'device', 'message_id', 'collected_at', 'received_at']
    search_fields = ['device__code', 'message_id']
    list_select_related = ['device']


@admin.register(TelemetrySample)
class TelemetrySampleAdmin(RuntimeAuditAdmin):
    list_display = ['id', 'message', 'identifier', 'value', 'num_value']
    search_fields = ['message__device__code', 'identifier']
    list_select_related = ['message']


@admin.register(IntegrationCall)
class IntegrationCallAdmin(RuntimeAuditAdmin):
    list_display = ['id', 'kind', 'target_id', 'request_id', 'status', 'duration_ms', 'created_at']
    list_filter = ['kind', 'status']
    search_fields = ['request_id', 'error_message']


@admin.register(ExternalCodeMap)
class ExternalCodeMapAdmin(admin.ModelAdmin):
    """外部编码映射（2026-10-26）：WCS / SCADA / MES 的编码 ↔ 平台设备。

    后台允许**手动增删改**，与 DataPoint 的"只读"不同 ——
    映射是**配置**，不是采集到的数据：填错了要能当场改，
    而设备当前值（DataPoint）手改就等于伪造事实。
    """
    list_display = ["system_code", "external_code", "device", "is_active", "remark"]
    list_filter = ["system_code", "is_active"]
    search_fields = ["system_code", "external_code", "device__code", "device__name"]
    autocomplete_fields = ["device"]
    list_select_related = ["device"]
