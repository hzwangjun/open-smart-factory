from django.contrib import admin

from .models import MaterialDispatch, StockSnapshot

# 后台只给"查"和"有限的手工补录"，不给自由改状态 ——
# 调度单的状态由 service 层的提交/回执推进，后台下拉框能随便改的话，
# 就会出现"状态 DONE 但库存没动"这种自相矛盾的记录（和工单 status 同一类问题）。


@admin.register(MaterialDispatch)
class MaterialDispatchAdmin(admin.ModelAdmin):
    list_display = ["dispatch_no", "biz_type", "direction", "warehouse",
                    "material_code", "qty", "executed_qty", "status",
                    "source_no", "request_no"]
    list_filter = ["biz_type", "direction", "status", "warehouse"]
    search_fields = ["dispatch_no", "request_no", "material_code", "source_no"]
    date_hierarchy = "created_at"
    ordering = ["-created_at"]
    # 状态、执行量只读：它们只能由"提交/回执"推进（和工单 status 同理）。
    readonly_fields = ["dispatch_no", "request_no", "executed_qty", "status",
                       "wms_doc_no", "fail_reason", "finished_at",
                       "created_at", "updated_at"]


@admin.register(StockSnapshot)
class StockSnapshotAdmin(admin.ModelAdmin):
    """外部仓库存快照：**只读展示**，不提供新增/修改。

    快照只能由适配器查询路径写入。允许后台手工改它，等于允许人伪造
    外部库存的显示值 —— 那是把一个"只读缓存"变成第二份库存真值。
    """

    list_display = ["warehouse", "material_code", "quantity",
                    "captured_at", "source"]
    list_filter = ["warehouse", "source"]
    search_fields = ["material_code"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
