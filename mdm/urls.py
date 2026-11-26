from django.urls import path
from . import bom_workbench
from . import product_versions
from rest_framework.routers import DefaultRouter

from . import views
from . import zone_views
from .site_api import site_metrics, site_tree

router = DefaultRouter()
router.register(r"products", views.ProductViewSet, basename="product")
# 批次追溯（ISA-95 MaterialLot）：只读台账，筛选在 ViewSet.get_queryset
router.register(r"material-lots", views.MaterialLotViewSet, basename="material-lot")
router.register(r"product-revisions", product_versions.ProductRevisionViewSet, basename="product-revision")
router.register(r"production-plans", product_versions.ProductionPlanViewSet, basename="production-plan")
router.register(r"machines", views.MachineViewSet, basename="machine")
router.register(r"routes", views.ProcessRouteViewSet, basename="route")
router.register(r"boms", views.BomViewSet, basename="bom")
# BOM 单（多版本）：「BOM 维护」列表用。与 boms（行）分开：
# 行是单的内容，单才是被审核/设默认/被工单选用的对象。
router.register(r"bom-headers", views.BomHeaderViewSet, basename="bom-header")
# 组织架构（集团/厂区/部门/车间 + 岗位 + 员工）
router.register(r"org-units", views.OrgUnitViewSet, basename="org-unit")
router.register(r"positions", views.PositionViewSet, basename="position")
router.register(r"employees", views.EmployeeViewSet, basename="employee")
# 单道工序：改/删
router.register(r"steps", views.ProcessStepViewSet, basename="process-step")
# 路线下的工序集合：列表/新建/重排（嵌套路由）
router.register(
    r"routes/(?P<route_pk>[^/.]+)/steps",
    views.RouteStepViewSet, basename="route-step")

urlpatterns = [
    # 成品→原料批次反向谱系（只读；含 gaps 说明缺批次）
    path("material-lots/trace/", views.lot_trace, name="material-lot-trace"),
    path('bom-headers/<int:pk>/tools/<str:action>/',bom_workbench.tools),
    # 组态图生成（按工艺路线派生 2D 骨架，只读、确定性、不落库）。
    # 放在 `*router.urls` 之前：与 `bom-headers/.../tools/` 同样的道理 ——
    # 显式路径先匹配，避免被 router 生成的 `routes/<pk>/` 系列抢走。
    # 画布布局保存（M2）：`machines/layout/` **必须**在 `*router.urls` 之前，
    # 否则会被 `machines/<pk>/` 当成 pk="layout" 吃进去（只允许 GET → POST 405，
    # 看起来像"接口没实现"）。本文件已经因为这一条踩过两次，第三次是它。
    path("machines/layout/", views.machine_layout_save,
         name="mdm-machine-layout"),
    # 区域增删改 + 设备分配（孪生配置页的写入口，见 mdm/zone_views.py）
    # ⚠ 必须放在 `*router.urls` 之前：否则 `zones/<pk>/` 会被 router 的
    # `zones/<pk>/machines/<id>/` 之类匹配吃掉（本文件同类问题已踩过三次）。
    path("zones/", zone_views.zone_create, name="mdm-zone-create"),
    path("zones/<int:pk>/", zone_views.zone_detail, name="mdm-zone-detail"),
    path("zones/<int:pk>/machines/", zone_views.zone_assign_machines,
         name="mdm-zone-assign"),
    path("zones/<int:pk>/machines/<int:machine_id>/",
         zone_views.zone_remove_machine, name="mdm-zone-remove-machine"),
    path("routes/<int:pk>/config-graph/", views.route_config_graph,
         name="mdm-route-config-graph"),
    *router.urls,
    path("choices", views.choices, name="mdm-choices"),
    # 代码枚举的只读清单（产品分类/计量单位/车间），「基础数据」页用
    path("enums", views.enums, name="mdm-enums"),
    # 厂区空间树 / 楼栋指标（数字孪生大屏三级下钻）
    # 带尾斜杠：与 router 生成的 /mdm/machines/all/ 一致，且避免
    # APPEND_SLASH 在每次 30 秒轮询时多发一个 301
    path("site/tree/", site_tree, name="mdm-site-tree"),
    # 组织树（一次返回全树 + 计数）；与 site/tree 一样带尾斜杠，
    # 避免 APPEND_SLASH 每次多发一个 301
    path("org/tree/", views.org_tree, name="mdm-org-tree"),
    path("site/metrics/", site_metrics, name="mdm-site-metrics"),
]

