"""孪生后台（Unfold）：节点 / 模型资产 / 资产版本 / 语义字典。

P0-a **不加菜单、不做前端页面**，所以"管理入口"就是 `/admin/twin/`。
因此这里的配置是**验收项，不是建议**：

    列表页做出来但找不出一台，等于没交付。

300 行（130 机台 + 170 WCS 设备）在原生 admin 里 `PAGE_SIZE=20` = 15 页，
运维会直接退回 `manage.py shell` —— 那"管理入口"就等于白做。
所以本文件有三条硬配置：

1. `list_select_related`：300 行 × 4 个外键 = 1200 条额外 SQL，翻一页卡一页；
2. `ModelMissingFilter`：一眼看出"还有多少台没模型"（297 台要灌 glb，
   与"能翻出一台"是两个不同的可用性要求）；
3. `scoped_workshop_path = "space_zone__workshop"`：后台列表也必须按车间收口，
   否则车间主任绕过接口直接从这里看到别车间数据（`dashboard/admin.py` 的类注释
   已写明这个坑）。

⚠ 两处"看着该配却不能配"（写下来免得实现时踩）：
   · `list_filter` 里**不能写 `kind`** —— `kind` 是派生值（从 `wcs_equipment.equipment_type`
     算），不是列。用 `node_type` 代替。
   · `TwinModelAssetAdmin` 的 `list_filter` 里**不能写 `status`、也不能直接搜 sha256**
     —— 这两样都在**版本**表上。要查就去 `TwinAssetVersionAdmin`。
     这正是"两个东西一个名字"的典型：资产 vs 版本。
"""

from django.contrib import admin
from django.utils.html import format_html

from dashboard.admin import WorkshopScopedAdmin  # 车间收口只有一份实现，不复制
from twin.constants import DEVICE_NODE_VALUES
from twin.models import (TwinAssetNode, TwinAssetVersion, TwinLightweightJob,
                         TwinModelAsset, TwinScene, TwinSceneRelease,
                         TwinSemanticType)


# ==================== 自定义筛选：缺模型 ====================
class ModelMissingFilter(admin.SimpleListFilter):
    """按"有没有模型"筛设备型节点。

    为什么必须单独一个筛选器，而不是让运维按 `asset_version` 为空去筛：
    原生 `asset_version` 的筛选下拉只能选"具体的某一版"，**选不了"空"** ——
    而 P0-a 的 300 台设备**全部是空**。没有这一项，运维无法回答
    "还剩多少台要灌模型"，只能导出 csv 自己数。
    """

    title = "缺模型"
    parameter_name = "missing_model"

    def lookups(self, request, model_admin):
        return (("1", "缺模型（设备型且无版本）"),
                ("0", "已有模型（设备型且有版本）"))

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.filter(node_type__in=DEVICE_NODE_VALUES,
                                   asset_version__isnull=True)
        if self.value() == "0":
            return queryset.filter(node_type__in=DEVICE_NODE_VALUES,
                                   asset_version__isnull=False)
        # 返回原 queryset（不是 None）：None 在 Django 里等价于"不过滤"，
        # 但显式返回能让读代码的人不必去查文档。
        return queryset


@admin.register(TwinAssetNode)
class TwinAssetNodeAdmin(WorkshopScopedAdmin):
    list_display = ("code", "node_type", "space_zone", "device_label",
                    "model_state", "scene", "is_manual", "updated_at")
    list_filter = ("node_type", "space_zone", ModelMissingFilter, "scene")
    # node 表**没有 name 列**（DDL §5）：显示名是从机台/设备/区域派生出来的。
    # 所以搜索要搜到人真正会输入的东西 —— 设备编码与设备名，而不只是节点编码。
    search_fields = ("code", "machine__code", "machine__name",
                     "wcs_equipment__code", "wcs_equipment__name")
    list_select_related = ("machine", "wcs_equipment", "space_zone", "scene")
    scoped_workshop_path = "space_zone__workshop"
    # 300 行按 20/页要翻 15 页；100/页刚好 3 页，又不至于一次渲染太多。
    list_per_page = 100
    readonly_fields = ("created_at", "updated_at")
    ordering = ("code",)

    @admin.display(description="设备")
    def device_label(self, obj):
        """机台/设备的名字。节点表不存 name，这里派生。"""
        if obj.machine_id:
            return f"{obj.machine.code} {obj.machine.name}"
        if obj.wcs_equipment_id:
            return f"{obj.wcs_equipment.code} {obj.wcs_equipment.name}"
        return "—"

    @admin.display(description="模型")
    def model_state(self, obj):
        """能不能画。⚠ 由 `asset_version` 派生，表里没有"可渲染"这一列。

        颜色是给"扫一眼"用的：297 个红点比 297 行文字更容易让人意识到"还没灌模型"。
        """
        if obj.asset_version_id:
            return format_html('<span style="color:#0a7">{}</span>', "有")
        if obj.node_type in DEVICE_NODE_VALUES:
            return format_html('<span style="color:#c00">{}</span>', "缺")
        return "—"


@admin.register(TwinModelAsset)
class TwinModelAssetAdmin(WorkshopScopedAdmin):
    list_display = ("code", "name", "asset_type", "space_zone",
                    "is_active", "updated_at")
    list_filter = ("asset_type", "is_active", "space_zone")
    search_fields = ("code", "name")
    list_select_related = ("space_zone",)
    scoped_workshop_path = "space_zone__workshop"
    readonly_fields = ("created_at", "updated_at")


@admin.register(TwinAssetVersion)
class TwinAssetVersionAdmin(admin.ModelAdmin):
    """版本后台。

    为什么必须单独注册这一张（DDL §12.5）：客户问"这个文件是不是重复传过"时，
    **sha256 前缀搜索是唯一能当场答出来的方式** —— 文件在磁盘上按 sha 命名，
    肉眼没法比。所以 `search_fields` 里必须带 `file_sha256`。
    """

    list_display = ("asset", "version_no", "status", "triangle_count",
                    "lod_level", "published_at")
    list_filter = ("status", "lod_level")
    search_fields = ("version_no", "file_sha256", "asset__code")
    list_select_related = ("asset",)
    list_per_page = 50
    readonly_fields = ("created_at", "updated_at")


@admin.register(TwinSemanticType)
class TwinSemanticTypeAdmin(admin.ModelAdmin):
    """语义字典。运营可以在这里加"充电桩""称重台"，不用发版。

    ⚠ `code` 改不得：组件用 `to_field="code"` 引用它，改 code 会撞 `PROTECT`。
      **这是想要的** —— 改 code 等于断掉几百个组件的语义，而表现是
      "这些部件突然不能点了"，不报错。
    """

    list_display = ("code", "name", "is_bindable_default", "is_active", "sort_order")
    list_filter = ("is_bindable_default", "is_active")
    search_fields = ("code", "name")
    ordering = ("sort_order", "code")


# ==================== 场景 / 发布 / 轻量化任务（2026-10-22）====================
# 三个都没注册过 —— 于是"场景管理"页空着时，用户连"在哪建一个场景"都找不到。
# 分工：
#   场景      **可编辑**（第一个场景总得有人建）
#   发布记录  **只读**（发布=冻结，改快照等于篡改交付物）
#   轻量化任务 **只读**（任务只能由上传/流水线产生；后台能造 job 就等于能造"做过了"的证据）

@admin.register(TwinScene)
class TwinSceneAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "precision_level", "building",
                    "floor_level", "is_active", "updated_at"]
    list_filter = ["precision_level", "is_active", "building"]
    search_fields = ["code", "name"]
    list_select_related = True
    autocomplete_fields = []          # 楼栋/楼层直接下拉，量小（12 / 18）


@admin.register(TwinSceneRelease)
class TwinSceneReleaseAdmin(admin.ModelAdmin):
    list_display = ["release_no", "scene", "status", "node_count",
                    "triangle_total", "published_at", "published_by"]
    list_filter = ["status", "scene"]
    search_fields = ["release_no", "scene__code"]
    list_select_related = True
    date_hierarchy = "published_at"

    def has_add_permission(self, request):
        return False                  # 发布是动作，不是手填一条记录

    def has_change_permission(self, request, obj=None):
        return False                  # 快照冻结，不许改

    def has_delete_permission(self, request, obj=None):
        return False                  # 撤销是状态（revoked），不是删除


@admin.register(TwinLightweightJob)
class TwinLightweightJobAdmin(admin.ModelAdmin):
    list_display = ["id", "asset_version", "mode", "status", "triggered_by",
                    "attempt_count", "queued_at", "finished_at"]
    list_filter = ["status", "mode", "triggered_by"]
    search_fields = ["asset_version__asset__code"]
    list_select_related = True

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False                  # 任务状态只能由 worker 写，后台改 = 伪造执行证据

    def has_delete_permission(self, request, obj=None):
        return False
