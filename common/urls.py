"""Common API 路由：数据字典 + 系统管理（用户/角色/权限/组织）。

挂在根 URL 的 /api/v1/common/ 下（见 dashboard/urls.py）。
为什么字典路由要有自己的前缀而不是并入某个业务 app：
字典是跨 app 共享的（下拉框里同时出现车间、单位、状态），
归到任何一个业务 app 下面都会让"这个接口归谁管"变得不清楚。

系统管理那四个（users/roles/permissions/org）跟字典放同一个前缀，
是因为它们都属于"系统自身配置"，不是业务数据 —— 业务 API 走各自的 app 前缀。
"""

from django.urls import path

from common import analytics_views
from rest_framework.routers import DefaultRouter

from . import opsviews, sysviews, views

router = DefaultRouter()
router.register(r"dict-types", views.DictTypeViewSet, basename="dict-type")
router.register(r"dict-items", views.DictItemViewSet, basename="dict-item")
router.register(r"users", sysviews.SysUserViewSet, basename="sys-user")
router.register(r"roles", sysviews.SysRoleViewSet, basename="sys-role")

urlpatterns = [
    # 只读取数接口。放在 router 之前声明，避免 "dict/{code}/" 被
    # router 的正则先吃掉（dict-types 与 dict-items 前缀不同，其实不冲突，
    # 但显式放在前面能避免以后加路由时的顺序陷阱）。
    path("dict/<str:code>/", views.dict_lookup, name="common-dict"),
    # 菜单布局（隐藏/排序）：GET 所有登录用户可读（渲染侧边栏要），PUT 仅超管
    path("menu-layout/", views.menu_layout, name="common-menu-layout"),
    # 列表列顺序（个人偏好，跟着账号走）：GET/PUT 都只作用于**自己**那一行。
    # 与上面 menu-layout 的区别要记清：menu-layout 是全厂一份（所以 PUT 限超管），
    # 这里是每个账号各一份（所以任何登录用户都能改自己的）。
    path("table-pref/", views.table_pref, name="common-table-pref"),
    # 列表页「按指定字段搜」的选项来源（GET，任何登录用户可读）。
    # 只有白名单里的字段会被回出去 —— 前端拿到什么就能选什么，
    # 后端认不出的 kw_field 一律 400（见 common/search.py 规则 5）。
    # 放在 router 之前：与上面几个同理，避免以后加路由时的顺序陷阱。
    path("search-fields/", views.search_fields, name="common-search-fields"),
    # 系统管理：权限清单 / 组织架构总览 / 下拉选项
    path("permission-audit/", sysviews.permission_audit_view, name="permission-audit"),
    path("permissions/", sysviews.permissions_view, name="sys-permissions"),
    path("role-options/", sysviews.role_options_view, name="sys-role-options"),
    # 部门 → 默认角色（P2）：GET 全量（含反向清单）/ PUT 单个部门
    path("dept-templates/", sysviews.dept_templates_view, name="sys-dept-templates"),
    path("dept-templates/<str:org_code>/", sysviews.dept_template_detail_view,
         name="sys-dept-template-detail"),
    path("org/", sysviews.org_view, name="sys-org"),
    path("choices/", sysviews.sys_choices, name="sys-choices"),
    # 系统运维（2026-10-26）：只读监控，仅系统管理员 / 运维工程师可见。
    # 三条分开的理由见 common/opsviews.py 头部表格（尤其是 db-check 为什么是 GET）。
    path("ops/overview/", opsviews.ops_overview, name="ops-overview"),
    path("ops/processes/", opsviews.ops_processes, name="ops-processes"),
    path("ops/db-check/", opsviews.ops_db_check, name="ops-db-check"),
    # 数据分析台（2026-10-28）：Jupyter 环境自检 + 预置模板下载。
    # 只给系统管理员：会把服务器路径与端口暴露出来，对业务角色没意义。
    path("analytics/status/", analytics_views.analytics_status,
         name="analytics-status"),
    path("analytics/notebooks/<str:name>/", analytics_views.analytics_notebook,
         name="analytics-notebook"),
    *router.urls,
]
