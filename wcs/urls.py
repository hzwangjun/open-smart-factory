from django.urls import path
from rest_framework.routers import DefaultRouter

from wcs import views

router = DefaultRouter()
router.register(r"equipments", views.EquipmentViewSet, basename="equipment")
# 设备报警（P1）：列表只读，写入口是 ack/clear 两个动作 + 上报接口
router.register(r"alarms", views.EquipmentAlarmViewSet, basename="alarm")

urlpatterns = [
    # 设备实时位置（2026-10-31）：上报 + 快照。
    # ⚠ 必须放在 router **之前**：router 的详情路由是
    # `equipments/(?P<pk>[^/.]+)/$`，会把 "equipments/positions/" 当成
    # pk="positions" 吃进去（只允许 GET → POST 得到 405，看起来像"接口没实现"）。
    path("equipments/positions/", views.equipment_positions,
         name="wcs-equipment-positions"),
    path("equipments/<str:code>/position/", views.equipment_position,
         name="wcs-equipment-position"),
    path("equipments/<str:code>/trajectory/", views.equipment_trajectory,
         name="wcs-equipment-trajectory"),
    # ⚠ 具体路径必须放在 router 之前：router 的详情路由是
    # `^alarms/(?P<pk>[^/.]+)/$`，会把 "alarms/report/" 当成 pk="report"
    # 匹配过去（只允许 GET → POST 得到 405，看起来像"接口没实现"）。
    path("alarms/report/", views.alarm_report, name="wcs-alarm-report"),
    *router.urls,
    # 任务池（WMS 任务 → WCS 设备）。视图放在本 app 是因为依赖方向只能是
    # wcs → wms（wms 不许反向 import wcs）；对外契约 URL 在 /api/v1/wms/ 下，
    # 由 config/urls.py 挂一个别名。
    path("task-pool/", views.task_pool, name="wcs-task-pool"),
]
