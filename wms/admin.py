"""WMS Admin：仓库 / 库位 / 库存（只读） / 流水

车间过滤：与 dashboard/admin.py 的 WorkshopScopedAdmin 同源（这里复用它，
不重复实现），否则后台的仓库/库存/流水列表会绕过 API 直接泄露全厂数据。
"""

from django.contrib import admin

from dashboard.admin import WorkshopScopedAdmin

from .models import Inventory, Location, StockMovement, Warehouse


@admin.register(Warehouse)
class WarehouseAdmin(WorkshopScopedAdmin):
    list_display = ["code", "name", "wtype", "workshop", "location_count",
                    "created_at"]
    list_filter = ["wtype", "workshop"]
    search_fields = ["code", "name"]
    # 注意：workshop 是 CharField(choices=Workshop.choices)，不是 FK，
    # 所以不能用 autocomplete_fields（会触发 admin.E038）。

    @admin.display(description="库位数")
    def location_count(self, obj):
        return obj.locations.count()


@admin.register(Location)
class LocationAdmin(WorkshopScopedAdmin):
    # 库位自己没有 workshop，归属看它属于哪个仓
    scoped_workshop_path = "warehouse__workshop"
    list_display = ["code", "warehouse", "zone", "status", "remark"]
    list_filter = ["status", "warehouse", "zone"]
    search_fields = ["code", "zone"]
    autocomplete_fields = ["warehouse"]


@admin.register(Inventory)
class InventoryAdmin(WorkshopScopedAdmin):
    """库存只读：任何变动必须走出入库接口，保证有流水可追溯"""

    # 可见性按**仓库级**（与库存列表 API 同一口径：物理事实，不是权限）
    scoped_workshop_path = "location__warehouse__workshop"
    list_display = ["material_code", "material_name", "batch_no",
                    "location", "quantity", "unit", "workshop", "updated_at"]
    list_filter = ["workshop", "unit", "material_code"]
    search_fields = ["material_code", "material_name", "batch_no"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockMovement)
class StockMovementAdmin(WorkshopScopedAdmin):
    """库存流水：只允许冲正，不允许直接删改历史"""
    list_display = ["movement_no", "created_at", "mtype", "material_code",
                    "material_name", "location", "quantity", "unit",
                    "ref_no", "operator"]
    list_filter = ["mtype", "operator", "created_at"]
    search_fields = ["movement_no", "material_code", "material_name", "ref_no"]
    date_hierarchy = "created_at"
    readonly_fields = [f.name for f in StockMovement._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
