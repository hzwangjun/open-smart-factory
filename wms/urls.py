from django.urls import path
from rest_framework.routers import DefaultRouter

from . import flow_views, rack_views, views

router = DefaultRouter()
router.register(r"warehouses", views.WarehouseViewSet, basename="warehouse")
router.register(r"locations", views.LocationViewSet, basename="location")
router.register(r"inventories", views.InventoryViewSet, basename="inventory")
router.register(r"movements", views.StockMovementViewSet, basename="movement")
router.register(r"inbound-orders", views.InboundOrderViewSet,
                basename="inbound-order")
router.register(r"outbound-orders", views.OutboundOrderViewSet,
                basename="outbound-order")
router.register(r"transfer-orders", views.TransferOrderViewSet,
                basename="transfer-order")
router.register(r"tasks", views.WarehouseTaskViewSet, basename="task")
# 盘点（P1）：建单自动带出账面明细；明细单独一个端点只允许 PATCH 实盘数
router.register(r"stock-counts", views.StockCountViewSet,
                basename="stock-count")
router.register(r"stock-count-lines", views.StockCountLineViewSet,
                basename="stock-count-line")

urlpatterns = [
    *router.urls,
    path("on-hand", views.on_hand, name="wms-on-hand"),
    # 单据中心：入库/出库/移库统一形状（?type=all|inbound|outbound|transfer）
    path("orders/", views.orders, name="wms-orders"),
    # 仓库大屏：库存 / 物料 / 单据 / 7 日趋势，一块屏一次取全
    path("dashboard/", views.warehouse_dashboard, name="wms-dashboard"),
    # 物料流（2026-11-01）：孪生配置页右栏的「收货→上架→存储→拣选→发货」链路。
    # **数字是全厂口径**，?zone=<pk> 只用来高亮该区处在哪一环 —— 流向是跨区的，
    # 做成"区内部流量"就没有链路可看（判据见 flow_views 模块头）。
    path("flow/", flow_views.material_flow, name="wms-flow"),
]

# 立库库位网格（2026-10-31）：2D 视图的唯一数据源。
# 独立函数端点而不是 ViewSet action —— 它返回"一层格口的聚合结构"，
# 不遵循列表接口的分页约定（一屏一层，几十到几百格）。
urlpatterns += [
    path("asrs/grid/", views.asrs_grid, name="wms-asrs-grid"),
    path("asrs/canvas-style/", views.asrs_canvas_style, name="wms-asrs-canvas-style"),
    path("asrs/canvas-mapping/", views.asrs_canvas_mapping, name="wms-asrs-canvas-mapping"),
    # 在途车辆（P2）：优先真实任务，没有就返回模拟（响应带 sim=true）
    path("asrs/vehicles/", views.asrs_vehicles, name="wms-asrs-vehicles"),
]

# 立库几何参数（2026-11）：从"代码常量"变成"库里的可写配置"。
#
# 为什么是函数式端点而不是 ViewSet：这组只有 5 个动作，且第 5 个（apply）
# 是"按参数重建库位"这种非 CRUD 的东西，套 ViewSet + 序列化器会多出三层
# 没人读的代码（同 `mdm/zone_views.py` 的判断）。
urlpatterns += [
    path("asrs/racks/", rack_views.rack_list, name="wms-asrs-rack-list"),
    path("asrs/racks/<int:pk>/slot-layout/", rack_views.rack_slot_layout, name="wms-asrs-slot-layout"),
    path("asrs/racks/<int:pk>/slot-damage/", rack_views.rack_slot_damage, name="wms-asrs-slot-damage"),
    path("asrs/racks/<int:pk>/slot-lock/", rack_views.rack_slot_lock, name="wms-asrs-slot-lock"),
    path("asrs/racks/<int:pk>/excel-template/", rack_views.rack_excel_template),
    path("asrs/racks/<int:pk>/excel-preview/", rack_views.rack_excel_preview),
    # 库级展示外观（v1.12）：GET/PUT/DELETE。与参数分开是因为它不参与乐观锁，
    # 也不该让"只改个颜色"被别人的参数改动挡成 409。
    path("asrs/racks/<int:pk>/appearance/", rack_views.rack_appearance,
         name="wms-asrs-rack-appearance"),
    path("asrs/racks/<int:pk>/", rack_views.rack_detail,
         name="wms-asrs-rack-detail"),
    # 重建库位：?dry_run=1 只算不写；不带则真执行（有货格口一律不删，409）
    path("asrs/racks/<int:pk>/apply/", rack_views.rack_apply,
         name="wms-asrs-rack-apply"),
]
