"""孪生 API 路由（P0-a 4 条，全部只读）。

挂在 `/api/v1/twin/` 下（由 `dashboard/urls.py` include 进来），与项目其他域一致。
为什么路径里用 `assets/<int:pk>/` 而不是 `<code>`：
    code 是本模块**唯一不许改**的字段（改了所有外部引用都断），
    用 pk 不会把"编码"变成一个可以出现在 URL 里的可变契约；
    而且 pk 天然带索引，code 万一哪天允许改，路由不会跟着崩。
"""

from django.urls import path

from twin import config_views, motion_example
from twin import views
from twin import runtime_views as runtime
from twin import component_views
from twin import generation_views
from twin import import_views
from twin import batch_views
from twin import scene_editor_views as editor_views
from twin import placement_views
from twin import gis_views
from twin import readiness_views
from twin import worker_views

urlpatterns = [
    path('motion-example/', motion_example.route),
    # 孪生配置（M3）：图元 ↔ IoT 数据点绑定。
    # 存在草稿表 document['bindings'] —— **不新建表**（用户要求少建表）。
    path('config/', config_views.config),
    path('config/machines/<int:machine_id>/point/', config_views.machine_point),
    path('config/devices/', config_views.device_options),
    path('config/points/', config_views.device_points),
    path('editor/map-images/',gis_views.upload_image),
    path('editor/map-images/<int:pk>/file/',gis_views.image_file),
    path('editor/calibrate/',gis_views.calibration),
    path('screens/warehouse/options/',runtime.screen_options),
    path('screens/twin/options/',runtime.screen_options,{'target':'twin'}),
    # 「这一版能不能发、差哪一步」（发布就绪诊断）。target 走 query 参数而不是
    # 两条路径：它是**诊断**，读一次就把两种 target 都看完才合理（前端一个循环即可）；
    # 而发布口按路径各注册一条，是为了不让 target 变成自由文本。白名单校验在视图里。
    path('publish-readiness/',readiness_views.publish_readiness),
    path('editor/worker/ensure/',worker_views.ensure),
    path('editor/templates/',editor_views.templates),
    path('editor/site-draft/',editor_views.site_draft),
    path('editor/model-options/',editor_views.model_options),
    path('editor/scene-templates/',editor_views.scene_templates),
    path('editor/scene-templates/<int:pk>/',editor_views.scene_template_detail),
    path('editor/projects/',editor_views.projects),
    path('editor/preview/',editor_views.preview),
    path('editor/preview-values/',editor_views.preview_values),
    path('editor/drafts/',editor_views.create),
    path('assets/<int:pk>/editor/',editor_views.draft_detail),
    path('assets/<int:pk>/editor/compile/',editor_views.compile_draft),
    path('versions/<int:pk>/placements/',placement_views.placements),
    path('versions/<int:pk>/placements/publish/',placement_views.publish_layout),
    path('versions/<int:pk>/placements/<uuid:placement_id>/',placement_views.placement_detail),
    path('binding-options/', batch_views.options),
    path('detail-model-options/', batch_views.detail_options),
    path('versions/<int:pk>/scene/', component_views.version_scene),
    path('versions/<int:pk>/editor-snapshot/', component_views.version_editor_snapshot),
    path('versions/<int:pk>/runtime/', component_views.version_runtime),
    path('versions/<int:pk>/batch-bind/', batch_views.batch_bind),
    path('screens/twin/runtime/', component_views.warehouse_runtime, {'target':'twin'}),
    path('screens/twin/', runtime.screen_scene, {'target':'twin'}),
    # 发布到大屏（M5）：写一条 append-only 流水 + 改指针；GET 看当前/历史。
    # 为什么按 target 各注册一条、而不是 `<str:target>` 通配：
    #   通配会让 "screens/screenn/publish/" 也能建流水 —— target 是白名单，不是自由文本。
    path('screens/warehouse/publish/', runtime.screen_publish),
    path('screens/twin/publish/', runtime.screen_publish, {'target':'twin'}),
    path('imports/prepare/', import_views.prepare_import),
    path('versions/<int:pk>/confirm-import/', import_views.confirm_import),
    path('model-nodes/', import_views.model_nodes),
    path('model-releases/', import_views.model_releases),
    path('generation/providers/', generation_views.providers),
    path('generation/prepare/', generation_views.prepare_generation),
    path('assets/<int:pk>/generations/', generation_views.asset_generations),
    path('generation/jobs/<int:pk>/<str:action>/', generation_views.job_action),
    path('components/<int:pk>/binding/', component_views.binding_detail),
    path('components/<int:pk>/state/', component_views.component_state),
    path('screens/warehouse/runtime/', component_views.warehouse_runtime),
    path('screens/warehouse/', runtime.screen_scene),
    path('capabilities/', runtime.conversion_capabilities),
    path('assets/<int:pk>/versions/', runtime.asset_versions),
    path('assets/<int:pk>/profile/', runtime.asset_profile),
    path('versions/<int:pk>/publish/', runtime.version_publish),
    path('versions/<int:pk>/<str:kind>/', runtime.version_file),
    path('jobs/<int:pk>/<str:action>/', runtime.job_action),
    path('nodes/<int:pk>/model/', runtime.node_model),
    path('nodes/<int:pk>/state/', runtime.node_state),
    path("assets/", views.asset_list, name="twin-asset-list"),
    path("assets/<int:pk>/", views.asset_detail, name="twin-asset-detail"),
    # 上传前体检（2026-10-22）：面数预算 / KTX2 贴图 / 文件大小
    path("assets/inspect/", views.asset_inspect, name="twin-asset-inspect"),
    path("nodes/", views.node_list, name="twin-node-list"),
    # 同步节点（写）：从空间树 + 设备台账重算，幂等
    path("nodes/rebuild/", views.node_rebuild, name="twin-node-rebuild"),
    path("nodes/tree/", views.node_tree, name="twin-node-tree"),
    # 节点 ↔ IoT 设备的弱对齐（2026-10-22）：只开放映射这一个字段
    path("nodes/iot-options/", views.node_iot_options, name="twin-node-iot-options"),
    path("nodes/<int:pk>/", views.node_detail, name="twin-node-detail"),
    path("semantic-types/", views.semantic_type_list, name="twin-semantic-types"),
    # 场景 / 发布记录 / 轻量化任务（2026-10-22，只读列表）
    path("scenes/", views.scene_list, name="twin-scene-list"),
    path("scenes/<int:pk>/", views.scene_detail, name="twin-scene-detail"),
    path("releases/", views.release_list, name="twin-release-list"),
    path("jobs/", views.job_list, name="twin-job-list"),
]
