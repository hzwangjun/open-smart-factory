"""系统运维 API：概览 / 进程 TOP / 数据库体检。

## 三个端点，为什么不合并成一个

| 端点 | 为什么单独 |
|---|---|
| `GET /ops/overview/` | 每 10 秒刷一次，必须轻（数据采集在 `common/ops.py`） |
| `GET /ops/processes/` | 条数由前端控制（TOP 8/12/20），合并会让 overview 永远多算一遍 |
| `GET /ops/db-check/` | `PRAGMA integrity_check` 要把整个库扫一遍，**只能手动触发** |

## 为什么 db-check 是 GET 而不是 POST

它**不改任何状态**（只读检查）。而「运维工程师」这个角色被放进了
`READONLY_ROLES`（运维不该能改业务数据），`DenyReadonlyRoleWrites` 会拦掉
所有 POST/PUT/PATCH/DELETE —— 用 POST 会让**最该用这个功能的人拿到 403**。
"写操作才用 POST"这条规矩的目的是防副作用，不是防"读得慢的读"。

## 权限

只给"菜单里有 ops"的角色 + 超管（判据取 `dashboard/roles.py::ROLES`，
**不另立一份名单** —— 两处名单必然分叉，届时症状是"菜单看得见、点进去 403"）。
"""

import logging

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from common import ops
from dashboard.roles import role_config

logger = logging.getLogger(__name__)

OPS_MENU = "ops"


def can_view_ops(user):
    """能不能看运维页。

    判据只有一条来源：角色有效配置（`role_config`，库行 → `ROLES` 声明）的
    `menus` 里有没有 `ops`。
    超管直通（`ROLES` 里超管拿的是 ALL_MENUS，本来就含 ops，但超管可能没有
    对应 Group，所以显式放行）。
    """
    if not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    # 判据走 role_config（2026-11-12）：角色菜单可能来自数据库（页面新增的角色），
    # 只读 ROLES 会让"新角色勾了运维菜单"进不去。
    from dashboard.roles import role_config

    for n in user.groups.values_list("name", flat=True):
        cfg = role_config(n)
        if cfg is not None and OPS_MENU in cfg["menus"]:
            return True
    return False


class CanViewOps(BasePermission):
    """运维页的读权限。

    为什么不用 `DjangoModelPermissions`：运维页看的是**主机与数据库**，
    不是某个业务模型，没有对应的 model 权限可挂。用角色菜单判断
    也与"用户点不点得到这个菜单"完全一致 —— 不会出现
    "菜单能点、接口 403"这种最让人困惑的组合。
    """

    message = "系统运维只对系统管理员 / 运维工程师开放"

    def has_permission(self, request, view):
        return can_view_ops(request.user)


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanViewOps])
def ops_overview(request):
    """四个面板的汇总（硬件 / 本服务 / 数据库 / 体检）。

    `?refresh=1` 强制重探外部依赖（跳过 20 秒缓存）——
    用户刚把网关插上网线时，不该等缓存过期才看到变化。
    """
    if request.query_params.get("refresh"):
        ops.external_checks(force=True)
    # 依赖缺失（psutil）由 common/api.py 统一回 503，这里不重复 try/except
    return Response(ops.overview())


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanViewOps])
def ops_processes(request):
    """内存占用 TOP N 的进程（附带两次刷新之间的 CPU%）。"""
    try:
        limit = int(request.query_params.get("limit") or ops.TOP_PROCESS_LIMIT)
    except (TypeError, ValueError):
        limit = ops.TOP_PROCESS_LIMIT
    # 上限 50：再多就不是"看谁在吃资源"，而是进程管理器全文了，
    # 而那张表在浏览器里每 10 秒重建一次，没必要。
    limit = max(1, min(limit, 50))
    return Response(ops.top_processes(limit))


@api_view(["GET"])
@permission_classes([IsAuthenticated, CanViewOps])
def ops_db_check(request):
    """手动触发数据库完整性检查（**可能耗时数十秒**，前端要显示"检查中"）。"""
    probe = ops.db_probe()
    result = probe.integrity_check()
    result["engine"] = probe.engine
    logger.warning("运维页触发数据库完整性检查：ok=%s 耗时=%sms",
                   result.get("ok"), result.get("elapsed_ms"))
    return Response(result)
