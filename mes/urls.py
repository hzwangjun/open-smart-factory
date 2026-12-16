from django.urls import path
from rest_framework.routers import DefaultRouter

from . import views, receipt_views
from .quality_batch_api import QualityBatchViewSet
from .toc_constraint_api import TocConstraintViewSet
from .toc_improvement_api import TocImprovementViewSet

router = DefaultRouter()
router.register(r"work-orders", views.WorkOrderViewSet, basename="work-order")
router.register(r"dispatches", views.DispatchListViewSet, basename="dispatch-list")
router.register(r"quality-batches", QualityBatchViewSet, basename="quality-batch")
router.register(r"quality-records", views.QualityRecordViewSet,
                basename="quality-record")
# TOC M1 约束档案（/api/v1/mes/toc-constraints/）：列表/建档 + confirm/primary/close/transfer/transfer-hint
router.register(r"toc-constraints", TocConstraintViewSet,
                basename="toc-constraint")
# TOC M5 改善闭环（/api/v1/mes/toc-improvements/）：列表/建档/更新/关闭
router.register(r"toc-improvements", TocImprovementViewSet,
                basename="toc-improvement")
# TOC M3 绳 A1 提前放行记录（/api/v1/mes/toc-rope-warnings/）：只读列表
router.register(r"toc-rope-warnings", views.TocRopeWarningViewSet,
                basename="toc-rope-warning")

urlpatterns = [
    path("work-orders/<int:work_order_id>/turnover-labels/", receipt_views.create_label),
    path("work-orders/<int:work_order_id>/turnover-pools/", receipt_views.label_pools),
    path("turnover-labels/<int:label_id>/application/", receipt_views.label_application),
    path("turnover-labels/<int:label_id>/cancel-application/", receipt_views.cancel_label_application),
    path("turnover-labels/<int:label_id>/qr/", receipt_views.label_qr),
    *router.urls,
    # 报工记录的「入库二维码」（2026-10-26）：返回 SVG + 扫码链接，
    # 仓管扫这个码进 H5 页确认入库（见 mes/scan.py）。
    path("reports/<int:pk>/qr/", views.report_qr, name="mes-report-qr"),
    path("workshop-board", views.workshop_board, name="mes-board"),
    path("today-stats", views.today_stats, name="mes-today"),
    # 待检清单（质量管理页的入口）。
    #
    # 为什么用**独立函数端点**而不是 QualityRecordViewSet 的 @action：
    # 它返回的是"两张清单 + 计数"的聚合结构，不是质检记录的列表 ——
    # 挂在 ViewSet 上会让人以为它遵循列表接口的分页/过滤约定（它不遵循，
    # 见视图里的注释：缺口必须按全量算，所以刻意不分页）。
    # 写法与上面 workshop-board / today-stats 两个聚合端点保持一致。
    #
    # 路径带结尾斜杠：前端按 /api/v1/mes/quality/pending/ 调，
    # 不带斜杠的 GET 会被 CommonMiddleware 301 到带斜杠的地址（APPEND_SLASH）。
    path("quality/pending/", views.quality_pending, name="mes-quality-pending"),
    # 报工前的质检预检（2026-10-30）：只读，回答"这次报工会不会被门禁挡住"。
    # 为什么不用 @action 挂在 WorkOrderViewSet 上：它是**查询**而不是对工单的
    # 一次写操作，且前端在报工弹窗里反复调（输入数量时），
    # 与 quality/pending 一样属于"聚合查询"，写成独立函数端点更直白。
    # ⚠ 必须带结尾斜杠：不带会被 APPEND_SLASH 301 到带斜杠的地址，
    # 而浏览器对 301 后的 POST/预检缓存行为容易让人误判"没调通"。
    path("work-orders/<int:pk>/qc-gate/", views.workorder_qc_gate,
         name="mes-workorder-qc-gate"),
    # 质检设置（2026-10-31）：上线日 + 按开工日给历史单打豁免标记。
    # 两者都是"聚合查询/批量动作"，写成独立函数端点（与 quality/pending 一致），
    # 不挂 ViewSet —— 它们不对应任何一条质检记录。
    path("quality/settings/", views.quality_settings,
         name="mes-quality-settings"),
    path("quality/exempt-history/", views.quality_exempt_history,
         name="mes-quality-exempt-history"),
    # 生产入库（2026-10-26）：完工只建单，收货由人确认 ——
    # 现场扫码走 /api/v1/scan/report/<token>/receive/，办公室按单号走这里。
    # pending 给弹窗做候选提示（只认生产入库单），confirm 才动库存。
    path("inbound/pending/", views.inbound_pending, name="mes-inbound-pending"),
    path("inbound/confirm/", views.inbound_confirm, name="mes-inbound-confirm"),
    # 自动排产的输入体检（2026-10-19）。与上面几个聚合端点同样写成独立函数：
    # 它返回的是"缺口清单 + 待排明细"的聚合结构，不遵循列表接口的分页约定。
    path("scheduling/readiness/", views.scheduling_readiness,
         name="mes-scheduling-readiness"),
    # 自动排产（2026-10-19）：概览 / 求解（只存预览）/ 应用 / 放弃。
    # 四个端点刻意不合并 —— run 绝不写派工单，apply 才写（用户拍板"先预览再确认"）。
    path("scheduling/overview/", views.scheduling_overview,
         name="mes-scheduling-overview"),
    path("scheduling/run/", views.scheduling_run, name="mes-scheduling-run"),
    # 方案明细（甘特图数据源）。放在 apply/discard **之前**读起来顺，
    # 但两者路径不冲突（这条以 `/` 结尾，那两条还有后缀段）。
    #
    # 为什么不把 result 塞进 overview：overview 是"最近排了哪些次"（列表），
    # 这里是一次方案的几百行工序 —— 混在一起，列表页会为了画一张图
    # 背着 71 份 result 走（实测单条 275~1081 字节，71 条就是几十 KB 的无用负载）。
    path("scheduling/runs/<int:pk>/", views.scheduling_run_detail,
         name="mes-scheduling-run-detail"),
    path("scheduling/runs/<int:pk>/apply/", views.scheduling_apply,
         name="mes-scheduling-apply"),
    path("scheduling/runs/<int:pk>/discard/", views.scheduling_discard,
         name="mes-scheduling-discard"),
]
