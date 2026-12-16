"""URL 总路由。

/api/v1/  业务 API（分域）
/app/     前端应用（需登录）
/login/   统一登录页（与 /admin 共用账号）
/admin/   Unfold 后台
"""

from django.contrib import admin
from django.shortcuts import redirect
from django.urls import include, path

from common import views as common_views
from dashboard import sim_readiness
from dashboard import views as dash
from dashboard import charts as charts
from dashboard import reports as reports
from dashboard import toc_buffer
from dashboard import toc_constraint_buffer
from dashboard import toc_rope_a2


def root_redirect(request):
    """根路径 -> /app/；/app/ 内部再做登录判断（未登录 302 到 /login/）"""
    return redirect("/app/")


urlpatterns = [
    # ---------- 前端应用 ----------
    path("", root_redirect, name="root"),
    path("app/", dash.index, name="home"),
    # 车间数字孪生 2D/2.5D 组态视图（独立页面，不 extends base.html）
    path("app/twin/", dash.twin_page, name="twin"),
    # 孪生配置（M1 新版，只读）：1 页 3 区。旧编辑器 /app/twin/ 暂保留。
    path("app/twin-config/", dash.twin_config_page, name="twin-config-page"),
    # 立库库位网格（2026-10-31）：2D 找货位视图，独立页（能单独开窗口贴工位屏）
    path("app/wms-grid/", dash.wms_grid_page, name="wms-grid-page"),
    # 立库 3D 视图（P3）：与上一行**同一份数据、不同投影**（透视 WebGL）。
    # ⚠ 两条都是具体路径，必须排在任何会吃掉它们的通配路由（如 reports/<str:code>/）
    #   之前 —— Django 的解析是"自上而下第一个匹配即用"。
    path("app/asrs-3d/", dash.asrs_3d_page, name="asrs-3d-page"),
    # 仓库大屏（库存 / 物料 / 出入库）—— 同样是独立页，不 extends base.html
    path("app/wms-screen/", dash.wms_screen_page, name="wms-screen"),
    # 生产大屏（2026-10-21）：独立页给投屏/大屏机；SPA 内入口在菜单里
    path("app/production-screen/", dash.production_screen_page,
         name="production-screen-page"),
    # TOC M2a 按单缓冲 PB：独立只读页，消费 /api/v1/dashboard/toc-buffer
    # （挂进 SPA 菜单另做；先保证地址可直接打开）
    path("app/toc-buffer/", dash.toc_buffer_page, name="toc-buffer-page"),
    # TOC M1 约束档案：独立页，消费 /api/v1/mes/toc-constraints/
    # （挂进 SPA 菜单另做；先保证地址可直接打开）
    path("app/toc-constraints/", dash.toc_constraints_page,
         name="toc-constraints-page"),
    # 运营分析（2026-11-17）：数据概览下第 7 页。href 型独立页（与 twin 同一取舍）
    # —— 三档混排、要能整屏投给厂长看，塞 SPA 要处理侧栏/主题三套生命周期。
    # 组件库（2026-11-20）：开发与设计参考页，不是业务功能。
    # 存在的理由见 dashboard/views.py::components_demo_page 的说明 ——
    # 一句话：组件只有 CSS 没说明书，导致每个新页面都自己造一套。
    path("app/components/", dash.components_demo_page, name="components-demo-page"),
    # 报表壳（2026-10-29）：仓储 / 生产两张报表的独立页，契约见 docs/report_contract.md
    path("app/report/", reports.report_page, name="report-page"),
    path("login/", dash.login_page, name="login"),
    path("logout/", dash.logout_page, name="logout"),
    # 生产仿真 · 负荷推演（what-if，只给相对差异）
    path("api/v1/sim/whatif", sim_readiness.whatif, name="sim-whatif"),

    # 生产仿真 · 数据就绪度（只读探针，不产出预测；见 dashboard/sim_readiness.py 文件头）
    path("api/v1/sim/readiness", sim_readiness.readiness, name="sim-readiness"),

    # 开源字体许可声明（/app 页脚那个链接的落地页）。公开页：拿到分发包的人
    # 未必有账号，而 OFL 要求"任何拿到分发的人都能看到声明"。
    path("licenses/fonts/", dash.font_licenses_page, name="font-licenses"),

    # ---------- 品牌 logo（公开素材） ----------
    # 为什么挂在根路径 /brand/logo/ 而不是 /api/v1/common/brand/logo/：
    #   ① 它是**未登录也要能取**的资源（登录页的 logo 就在这里取图），
    #      放进 /api/v1/ 会让人以为它跟其它 API 一样需要登录态；
    #   ② <img src> 直接引用它，路径越短越不容易被前端的 baseURL 改写搞坏。
    # 为什么要在 settings 里配 MEDIA_URL：不配，见 common/views.py::brand_logo
    # 的 docstring —— 整个 media 目录里还有孪生模型，不能裸露。
    path("brand/logo/", common_views.brand_logo, name="brand-logo"),

    # ---------- 认证 & 仪表盘 ----------
    path("api/v1/auth/login", dash.api_login, name="api-login"),
    path("api/v1/auth/me", dash.api_me, name="api-me"),
    path("api/v1/auth/nav", dash.api_nav, name="api-nav"),
    path("api/v1/dashboard/summary", dash.dashboard_summary,
         name="api-dashboard"),

    # ---------- 图表数据（ECharts 直接可用）----------
    # 全部走 scoped() 车间过滤 + TruncDate 东八区分组，
    # 返回 {"x": [...], "series": [{"name","data"}, ...]}，前端不做整形。
    # 生产大屏（单端点聚合）：路径**不带尾斜杠**，与 summary / charts/* 一致
    path("api/v1/dashboard/production-screen", dash.production_screen,
         name="production-screen"),
    # TOC M2a 按单生产缓冲（PB）优先序列：独立只读端点，不改 production-screen
    # 的 toc 段结构。规范路径与 production-screen 同风格（无尾斜杠）；
    # 同时接受尾斜杠写法，避免调用方因斜杠差异拿到 404。
    path("api/v1/dashboard/toc-buffer", toc_buffer.toc_buffer,
         name="toc-buffer"),
    path("api/v1/dashboard/toc-buffer/", toc_buffer.toc_buffer,
         name="toc-buffer-slash"),
    # TOC M2a 写回：把当前范围的 priority_rank 写进 DispatchList.toc_priority
    # （POST；只写被计入的单，未计入的保留旧值）。同样接受两种写法。
    path("api/v1/dashboard/toc-buffer/apply", toc_buffer.toc_buffer_apply,
         name="toc-buffer-apply"),
    path("api/v1/dashboard/toc-buffer/apply/", toc_buffer.toc_buffer_apply,
         name="toc-buffer-apply-slash"),
    # TOC M2b 约束前缓冲（经典 DBR，P1）：只读；空态如实 available=false。
    # 规范路径无尾斜杠，同时接受尾斜杠（与 toc-buffer 同风格）。
    path("api/v1/dashboard/toc-constraint-buffer",
         toc_constraint_buffer.toc_constraint_buffer,
         name="toc-constraint-buffer"),
    path("api/v1/dashboard/toc-constraint-buffer/",
         toc_constraint_buffer.toc_constraint_buffer,
         name="toc-constraint-buffer-slash"),
    # TOC 绳 A2 负荷锚（P2）：如实空态占位接口；当前恒 available=false，不给数字。
    path("api/v1/dashboard/toc-rope-a2", toc_rope_a2.toc_rope_a2,
         name="toc-rope-a2"),
    path("api/v1/dashboard/toc-rope-a2/", toc_rope_a2.toc_rope_a2,
         name="toc-rope-a2-slash"),
    path("api/v1/dashboard/charts/production-trend",
         charts.production_trend, name="chart-production-trend"),
    path("api/v1/dashboard/charts/workshop-achievement",
         charts.workshop_achievement, name="chart-workshop-achievement"),
    path("api/v1/dashboard/charts/order-delivery",
         charts.order_delivery, name="chart-order-delivery"),
    path("api/v1/dashboard/charts/scrap-rate",
         charts.scrap_rate, name="chart-scrap-rate"),

    # ---------- 报表壳接口（2026-10-29）----------
    # 契约：docs/report_contract.md §1/§2。code ∈ warehouse / production；
    # 未知 code → 404。一次请求返回整页（KPI + 块 + 口径 + 降级提示），
    # 不再拆成多个 charts 端点（原因见 dashboard/reports.py 文件头）。
    #
    # ⚠ 顺序有讲究：settings 必须在 `<str:code>/` **之前**。
    # Django 的 URL 解析是"自上而下第一个匹配即用"，`<str:code>` 会匹配任意
    # 单段字符串（包括 "settings"），放前面就会把 /reports/settings/ 当成
    # code="settings" 的报表 → 404 {"detail": "未知报表"}。
    # 这种错的表现是"设置页永远 404，但报表正常"，很容易被当成前端调错接口。
    path("api/v1/reports/settings/", reports.report_settings,
         name="api-report-settings"),
    path("api/v1/reports/<str:code>/", reports.report_api, name="api-report"),

    # ---------- 单据全生命周期追溯 ----------
    # 点一个单号就能看到它从头到尾发生了什么：订单→工单→报工→质检→入库→发货。
    # doc_type ∈ sales_order / work_order / product
    path("api/v1/trace/<str:doc_type>/<str:doc_no>/", dash.trace_api,
         name="api-trace"),

    # ---------- 业务 API（分域） ----------
    path("api/v1/common/", include("common.urls")),
    path("api/v1/mdm/", include("mdm.urls")),
    path("api/v1/om/", include("om.urls")),
    path("api/v1/mes/", include("mes.urls")),
    path("api/v1/wms/", include("wms.urls")),
    # 物料搬运：MES 与 WMS 的边界层，独立前缀 —— 它既不属于 mes 也不属于 wms，
    # 挂到任一边都会让"换 WMS 要改谁"这件事重新变模糊。
    path("api/v1/mds/", include("mds.urls")),
    # 数字孪生（2026-10-22）：P0-a 只读 4 条。独立前缀 ——
    # 孪生是**上层装配**（读 mdm/wcs 的数据），不属于任何业务域，
    # 挂到 mes 或 wms 下都会让依赖方向重新变模糊。
    path("api/v1/twin/", include("twin.urls")),

    # ---------- 后台 ----------
    # 保留 /admin 作为排障与数据订正的后路，但**已从左侧菜单移除**：
    # 日常维护走「系统管理」下的原生页面（用户/角色权限/组织架构/数据字典）。
    path("admin/", admin.site.urls),
]
