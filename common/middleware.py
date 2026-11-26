"""请求中间件：把「当前用户可见车间」写入 ContextVar。

这是车间维度数据隔离的**唯一入口**：
common.repository.Repository._qs() 会读 current_workshops 并自动叠加过滤，
业务代码不需要（也不应该）自己写 workshop 过滤。
"""

import contextlib

from common.models import RequestContext, current_user, current_workshops


def resolve_workshops(user):
    """算出该用户可见的车间 code 集合；None = 不限。

    ## 2026-11-13：这里不再是判据本身，只做一次委托

    判据统一到 `common/workshop_scope.py::resolve_user_workshops()`：
    中间件（真正过滤数据的边界）与 `dashboard/roles.py::visible_workshops()`
    （前端菜单/车间下拉）必须拿到**同一个结果**。以前两处各算一遍，
    后者还会并入角色硬编码的车间，于是"界面看得到、点进去没数据"
    这类不一致不会报任何错。

    判定顺序（含"调岗即改数据范围"）见被委托模块的文档字符串。
    """
    from common.workshop_scope import resolve_user_workshops

    return resolve_user_workshops(user)


class WorkshopScopeMiddleware:
    """每个请求开始时设置上下文，结束后还原（避免线程复用串数据）"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user if getattr(request, "user", None) else None
        authed = bool(user and user.is_authenticated)

        u_token = current_user.set(user if authed else None)
        w_token = current_workshops.set(resolve_workshops(user if authed else None))

        try:
            return self.get_response(request)
        finally:
            current_user.reset(u_token)
            current_workshops.reset(w_token)
