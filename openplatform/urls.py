"""开放平台路由（挂到 `config/urls.py` 的 `api/v1/open/` 前缀下）。

路由名统一用 `open-` 前缀：DRF 的 basename 会成为 URL 名，
与 mdm/mes/wms 里同名的 `device`/`system` 撞了会让 `reverse()` 反解到别的 app。
"""

from django.urls import path
from rest_framework.routers import DefaultRouter

from . import views
from . import runtime_views as runtime
from . import iot_views
from . import control_views
from . import transport_views

router = DefaultRouter()
router.register(r"gateways", views.GatewayViewSet, basename="open-gateway")
router.register(r"thing-models", views.ThingModelViewSet,
                basename="open-thing-model")
router.register(r"devices", views.DeviceViewSet, basename="open-device")
# 北向用两层前缀：systems / apis 分开注册，路径就是 /northbound/systems/
router.register(r"northbound/systems", views.NorthboundSystemViewSet,
                basename="open-nb-system")
router.register(r"northbound/apis", views.NorthboundApiViewSet,
                basename="open-nb-api")
router.register(r"mappings", views.FieldMappingViewSet, basename="open-mapping")
router.register(r"datapoints", views.DataPointViewSet, basename="open-datapoint")

urlpatterns = [
    path("transport/profiles/", transport_views.profiles),
    path("transport/simulations/", transport_views.simulated_tasks),
    path("transport/simulations/<int:pk>/event/", transport_views.simulate_event),
    path('iot/control/<str:code>/',control_views.control),
    path('iot/metadata/',iot_views.metadata),
    path('iot/sources/',iot_views.sources),
    path('iot/sources/<int:pk>/',iot_views.source_detail),
    path('iot/sources/<int:pk>/run/',iot_views.run_source),
    path('iot/jobs/<int:pk>/',iot_views.get_job),
    path('iot/simulator/preset/',iot_views.simulator_preset),
    path('iot/simulator/catalog/',iot_views.simulator_catalog),
    path('iot/simulator/console/',iot_views.simulator_console),
    path('iot/simulator/console/<path:resource>',iot_views.simulator_console),
    path('iot/device-template/',iot_views.device_template),
    path('devices/<int:pk>/ingest-token/', runtime.device_token),
    path('devices/<int:pk>/history/', runtime.telemetry_history),
    path('ingest/<str:code>/', runtime.telemetry_ingest),
    path('northbound/apis/<int:pk>/execute/', runtime.northbound_execute),
    path('ai-providers/<int:pk>/invoke/', runtime.ai_invoke),
    # P0 AI 业务场景（2026-11-21）：普通用户可用，与管理员裸调用端点分开
    path('ai-assist/query/', runtime.ai_query, name='open-ai-query'),
    path('ai-assist/qc-defect/', runtime.ai_qc_defect, name='open-ai-qc-defect'),
    path('calls/', runtime.call_logs),
    path('northbound/systems/<int:pk>/inbound-token/', runtime.system_token),
    path('receive/<str:system_code>/<str:api_code>/', runtime.inbound_receive),
    path('receipts/<int:pk>/', runtime.inbound_receipt),
    *router.urls,
    # 顶栏统计 + 下拉枚举（非资源型接口，直接用函数视图）
    path("summary/", views.summary, name="open-summary"),
    path("enums/", views.enums, name="open-enums"),

    # ---- AI 接入（2026-10-22）----
    # 用函数视图而不是 router 注册：这两个资源的规则集中在"密钥只写不读"
    # 与"传输方式决定必填字段"，函数视图一眼能看完，藏进 ViewSet 反而难查。
    path("ai-providers/", views.ai_providers, name="open-ai-providers"),
    path("ai-providers/<int:pk>/", views.ai_provider_detail,
         name="open-ai-provider-detail"),
    path("mcp-servers/", views.mcp_servers, name="open-mcp-servers"),
    path("mcp-servers/<int:pk>/", views.mcp_server_detail,
         name="open-mcp-server-detail"),

    # ---- 对外 MCP 服务（2026-10-22）----
    # 注意前缀差别：/mcp-servers/ 是"我们要去连的别人"，
    # /mcp-exposure/ 是"别人来连我们的配置"。两个名字不能互换。
    path("mcp-exposure/", views.mcp_exposure, name="open-mcp-exposure"),
    path("mcp-exposure/rotate/", views.mcp_exposure_rotate,
         name="open-mcp-exposure-rotate"),
    path("mcp-exposure/clear-token/", views.mcp_exposure_clear_token,
         name="open-mcp-exposure-clear-token"),
]
