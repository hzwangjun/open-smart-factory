"""config URL 总入口：全部路由委托给 dashboard.urls 统一管理。

例外：开放平台（openplatform app）自己挂自己的前缀。
为什么不做成"再往 dashboard/urls.py 里加几行"——那个文件每加一行都要和
前端并行改动抢同一处；而 /app/open/ 与 /api/v1/open/ 是**独立前缀**，
放在这里先匹配，既零冲突也让人一眼看到"开放平台不在 dashboard 里"。
"""

from django.urls import include, path

from openplatform import mcp_server as openplatform_mcp
# openplatform.views.open_page 已废弃（2026-10-30 D1：独立壳并入 SPA view==='open'）
from common import sse
from mes import scan_views as mes_scan_views
from mes import receipt_views as mes_receipt_views
from wcs import views as wcs_views
from twin import runtime_views as twin_runtime
from openplatform import runtime_views as open_runtime

urlpatterns = [
    path('app/twin/workbench/', twin_runtime.workspace, name='twin-workbench'),
    path('app/open/workbench/', open_runtime.workspace, name='open-workbench'),
    # ---------- 开放平台 / IoT 接入（独立 API 前缀；页面已收敛为 SPA view==='open'）----------
    # 2026-10-30 D1 已执行：独立页 /app/open/ 与 SPA view==='open' 渲染全等，废弃独立壳
    path("api/v1/open/", include("openplatform.urls")),

    # ---------- 对外 MCP 服务（2026-10-22）----------
    # 这是**给外部 AI 客户端**调的入口，不在 /api/v1/ 下 —— 那不是我们的前端 API，
    # 是 MCP 协议端点（JSON-RPC 2.0），路径短、好贴进客户端配置。
    # 鉴权靠 Bearer 令牌（不是 Session），因此视图里 csrf_exempt。
    path("mcp/", openplatform_mcp.mcp_endpoint, name="mcp-endpoint"),
    # 浏览器直接打开 /mcp/ 会看到 405，容易误以为挂了；GET 走这个说明地址与状态。
    path("mcp/info/", openplatform_mcp.mcp_info, name="mcp-info"),
    # ---------- 扫码入库 H5（2026-10-26，无登录，靠签名令牌）----------
    # 必须在下面 include("dashboard.urls") **之前**：dashboard 里挂了
    # api/v1/ 的兜底匹配，放后面会被吃成 404（SSE 那条踩过同样的坑）。
    path("scan/report/<str:token>/", mes_scan_views.scan_report_page,
         name="scan-report"),
    path("api/v1/scan/report/<str:token>/", mes_scan_views.scan_report_info,
         name="scan-report-info"),
    path("api/v1/scan/report/<str:token>/receive/",
         mes_scan_views.scan_report_receive, name="scan-report-receive"),
    # 工单 / 派工单二维码（只读页，2026-10-26）
    path("scan/turnover-label/<int:label_id>/print/", mes_receipt_views.label_print, name="production-label-print"),
    path("scan/turnover/<str:token>/", mes_receipt_views.label_page, name="production-label-page"),
    path("scan/object/<str:token>/", mes_scan_views.scan_object_page,
         name="scan-object"),
    # 现场作业 H5（2026-11-18）：待办搬运任务 + 摄像头扫码。
    # **需要登录**（与 scan/report 的令牌页不同）：它能看全部待办、能改状态，
    # 这种权限不能靠"印在标签上、撕下来可传"的令牌承担。
    path("h5/", mes_scan_views.h5_home, name="h5-home"),

    # WCS 独立前缀：设备层将来可能独立部署，不塞进 dashboard.urls
    path("api/v1/wcs/", include("wcs.urls")),

    # ---------- SSE 实时推送（2026-10-24）----------
    # 必须放在下面的 `include("dashboard.urls")` **之前**：dashboard 里挂了
    # `api/v1/<各业务域>/`，兜底匹配会把这个路径吃到 404。
    # 视图住在 common（推送管道是跨 app 的基础设施，不属于任何一个业务域），
    # 端点契约见 common/sse.py 的模块注释。
    path("api/v1/events/stream/", sse.event_stream, name="sse-stream"),

    # 任务池：契约 URL 在 /api/v1/wms/ 下，但视图必须住在 wcs（依赖方向 wcs→wms，
    # 而 wms 有静态判据禁止反向 import wcs）。这里给 wcs 的视图挂一个 wms 前缀的别名。
    # 必须放在下面的 dashboard include **之前**，否则会被 wms.urls 的兜底吃掉。
    path("api/v1/wms/task-pool/", wcs_views.task_pool, name="wms-task-pool"),

    # ---------- 项目管理（PM，2026-10-29）----------
    # 为什么挂在这里而不是 dashboard/urls.py：
    #   本文件的分工是"dashboard 统一管 /api/v1/<业务域>/，例外才写在这里"。
    #   PM 的契约前缀是 **/api/pm/**（前端已按这个写死），它不在 /api/v1/ 下，
    #   属于"例外"，所以和 openplatform / wcs / sse / scan 一起放在这里 ——
    #   放进去反而会让 dashboard 里出现一条"看起来坏了"的路径。
    #   同时挂一个 /api/v1/pm/ 别名：SPA 里现有的 API 基址是 /api/v1，
    #   两个前缀都能用，前端换不换基址都不会 404。
    # ⚠ 必须放在下面 include("dashboard.urls") **之前**（保持"显式前缀优先"的
    #   可读顺序；今天两者不冲突，但以后有人给 dashboard 加兜底匹配时就会）。
    path("api/pm/", include("pm.urls")),
    path("api/v1/pm/", include("pm.urls")),

    path("", include("dashboard.urls")),
]
