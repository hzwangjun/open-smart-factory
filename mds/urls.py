from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register(r"dispatches", views.MaterialDispatchViewSet,
                basename="material-dispatch")
router.register(r"snapshots", views.StockSnapshotViewSet,
                basename="stock-snapshot")
# 生产投料单（material issue note）：BOM 驱动的"应投"清单 + 领料。
# 与 dispatches（领料/调度单）是**两张单**：投料=应投，领料=实领。
router.register(r"issues", views.MaterialIssueViewSet, basename="material-issue")
# 搬运任务（MHS）：列表只读 + release/dispatch/start/arrive/confirm/cancel 六个动作
router.register(r"move-tasks", views.MaterialMoveTaskViewSet, basename="move-task")

urlpatterns = [
    *router.urls,
]
