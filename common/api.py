"""统一响应信封 + 全局异常处理 + 请求追踪。

为什么要做信封
--------------
改造前的 API 响应有三种形状，前端要写三套解析：
    成功列表    {"count": 20, "results": [...]}          ← DRF 分页
    成功单条    {"id": 1, "wo_no": "..."}                 ← 裸对象
    失败        {"detail": "库存不足"}                     ← 裸 detail
前端于是到处写 `d.results || d.data || d` 这种猜谜代码。

改造后统一为：
    {"code": 0, "message": "ok", "data": <真正的数据>,
     "count": <总数>, "results": [...]}

兼容性保证（很重要）
--------------------
1. `count` / `results` **保留为 data 的别名**。前端目前正在用 `d.results`、
   `d.count`，如果只留 `data`，前端会全线变空白 —— 必须平滑过渡，不能一刀切。
2. 已经在用 `d.data` 的地方同样能工作（那就是 data 本身）。
3. 前端已经在"同时识别信封与裸响应"，所以后端这次切换是无感的。

为什么信封里 error 用 code 而不是 HTTP 状态码
-------------------------------------------
HTTP 状态码照常给（4xx/5xx），`code` 是**业务码**，两套并存：
    HTTP 200 + code 0   = 成功
    HTTP 400 + code 40001 = 参数错误
    HTTP 500 + code 50000 = 服务器内部错误
这样前端既能用 `res.status` 判断粗粒度结果，也能用 `code` 区分细粒度原因
（比如同样是 400，"库存不足"和"超交超限"要显示不同的提示）。
"""

import logging
import time
import uuid

from django.http import JsonResponse

from rest_framework.permissions import BasePermission

logger = logging.getLogger(__name__)

# 业务码约定
CODE_OK = 0
CODE_BAD_REQUEST = 40000
CODE_AUTH = 40100
CODE_PERMISSION = 40300
CODE_NOT_FOUND = 40400
CODE_CONFLICT = 40900
CODE_SERVER = 50000


def ok(data=None, message="ok", status=200, **extra):
    """成功响应信封。

    用法：``return ok({"x": 1})``  代替  ``return Response({"x": 1})``

    列表场景自动带上 count / results 别名，前端老代码不用改：
        ok([{...}, {...}], count=total)
    """
    body = {"code": CODE_OK, "message": message, "data": data}
    body.update(extra)
    # ---- 向后兼容别名 ----
    # 分页列表：data 是 list 时，results 直接指向它
    if isinstance(data, list) and "results" not in body:
        body["results"] = data
    if isinstance(data, dict) and "results" in data and "results" not in body:
        body["results"] = data["results"]
    return JsonResponse(body, status=status, json_dumps_params={
        "ensure_ascii": False})


def fail(message="操作失败", code=CODE_BAD_REQUEST, status=400, **extra):
    """失败响应信封。

    同时带上 ``detail`` 别名 —— DRF 的 ValidationError 原本就返回 detail，
    前端现有的 `d.detail` 取错误提示的代码因此不用动。
    """
    body = {"code": code, "message": message, "data": None,
            "detail": message}
    body.update(extra)
    return JsonResponse(body, status=status, json_dumps_params={
        "ensure_ascii": False})


# ==================== 全局异常处理 ====================
def exception_handler(exc, context):
    """DRF 全局异常处理器：把所有异常翻译成统一信封。

    为什么要自己写（而不是用 DRF 默认的）
    ----------------------------------
    DRF 默认返回 {"detail": "..."}，字段校验错误则是
    {"field_name": ["错误1", "错误2"]} —— 两种形状、字段名还不一样，
    前端只能靠 try/catch 猜。统一成 message 字符串后，
    前端一行 `res.message` 就能显示可读提示。

    注意仍然返回原 HTTP 状态码：网关/监控/浏览器开发者工具都靠它。
    """
    from django.core.exceptions import PermissionDenied
    from django.db import IntegrityError
    from django.http import Http404
    from rest_framework import status
    from rest_framework.exceptions import APIException
    from rest_framework.response import Response
    from rest_framework.views import exception_handler as drf_handler

    if isinstance(exc, Http404):
        return Response({"code": CODE_NOT_FOUND, "message": str(exc),
                         "data": None, "detail": str(exc)},
                        status=status.HTTP_404_NOT_FOUND)

    if isinstance(exc, PermissionDenied):
        return Response({"code": CODE_PERMISSION, "message": str(exc) or "无权访问",
                         "data": None, "detail": str(exc) or "无权访问"},
                        status=status.HTTP_403_FORBIDDEN)

    if isinstance(exc, APIException):
        resp = drf_handler(exc, context)
        # 把 DRF 的多种错误结构压成一句可读 message
        detail = resp.data
        if isinstance(detail, dict):
            # 单键 `detail` 是 DRF 表达"一句话错误"的形状（PermissionDenied /
            # ValidationError("...") 都长这样）。以前统一走 f"{k}: {v}"，
            # 于是仓管在屏幕上看到的是「detail: 发布到大屏需要「发布场景」权限…」——
            # 机器 key 漏到了人眼前（2026-10-31 e2e 用 guest 账号实测抓到）。
            # 多键才需要 key：那时 key 是**字段名**，有信息量（"plan_qty: 必须大于 0"）。
            if len(detail) == 1 and "detail" in detail:
                one = detail["detail"]
                if isinstance(one, list):
                    one = "、".join(str(x) for x in one) if one else ""
                msg = str(one)
            else:
                msg = "；".join(
                    f"{k}: {'、'.join(str(x) for x in (v if isinstance(v, list) else [v]))}"
                    for k, v in detail.items())
        elif isinstance(detail, list):
            msg = "；".join(str(x) for x in detail)
        else:
            msg = str(detail)
        code = {
            status.HTTP_400_BAD_REQUEST: CODE_BAD_REQUEST,
            status.HTTP_401_UNAUTHORIZED: CODE_AUTH,
            status.HTTP_403_FORBIDDEN: CODE_PERMISSION,
            status.HTTP_404_NOT_FOUND: CODE_NOT_FOUND,
            status.HTTP_409_CONFLICT: CODE_CONFLICT,
        }.get(resp.status_code, CODE_BAD_REQUEST)
        return Response({"code": code, "message": msg, "data": None,
                         "detail": msg}, status=resp.status_code)

    if isinstance(exc, IntegrityError):
        # 唯一约束冲突（最常见的就是单号重复）—— 转成可读提示而不是 500
        msg = "数据已存在或正在被使用，请刷新后重试"
        logger.warning("IntegrityError: %s", exc)
        return Response({"code": CODE_CONFLICT, "message": msg,
                         "data": None, "detail": msg},
                        status=status.HTTP_409_CONFLICT)

    # 可选依赖缺失（2026-10-26）：**503 而不是 500**。
    # 环境缺件不是"系统 bug"：500 的语义是"我们写错了，等我们修"，
    # 而这里用户只差一条 pip 命令。文案由 common/deps.py 生成（含安装命令），
    # 不再被下面那句"请联系管理员"盖掉 —— 那句话把唯一有用的信息抹掉了。
    from common.deps import DependencyUnavailable

    if isinstance(exc, DependencyUnavailable):
        logger.error("依赖缺失（503）：%s", exc)
        return Response({"code": CODE_SERVER, "message": str(exc),
                         "data": None, "detail": str(exc)},
                        status=status.HTTP_503_SERVICE_UNAVAILABLE)

    # 非 DRF 异常（真正的 bug）：记完整堆栈，返回笼统提示
    # 绝不能把 str(exc) 返回给前端 —— 里面可能含 SQL、表名、文件路径
    logger.exception("未处理异常: %s", exc)
    msg = "服务器内部错误，请联系管理员"
    return Response({"code": CODE_SERVER, "message": msg, "data": None,
                     "detail": msg},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR)


def _http404():
    """延迟取 Http404，避免模块顶层 import 循环"""
    from django.http import Http404

    return Http404


# ==================== 写权限兜底 ====================
class DenyReadonlyRoleWrites(BasePermission):
    """拒绝「只读角色」的写操作（POST / PUT / PATCH / DELETE）。

    为什么需要这个类（前端隐藏按钮不算安全）
    ----------------------------------------
    dashboard/roles.py 把「只读访客」「机台长」放进 READONLY_ROLES，
    前端据此把新增/编辑按钮藏起来。但**前端隐藏只是 UI 行为**：
    只要接口只挂了 IsAuthenticated，任何人拿个脚本或 curl 直接打接口
    就能绕过前端写入 —— 这类"前端做了、后端没做"的漏洞叫
    **水平越权 / 功能级越权**。

    危害具体有多大：
      - 出入库接口可凭空造库存或毁掉库存（资损）；
      - 报工接口可伪造产量，污染绩效与计件工资；
      - 工单开工/完工可伪造工时。
    所以只读角色的写请求必须在**服务端**被拒绝。

    为什么按 HTTP 方法判断而不是按接口逐个配权限
    --------------------------------------------
    逐个配会漏 —— 新加一个接口忘了配，就又漏一个洞。
    "只读角色不能写"是一条**全局不变式**，用方法白名单表达最不容易漏：
    安全方法（GET/HEAD/OPTIONS）一律放行，其余一律按角色判定。

    为什么不用 Django ModelPermission
    -------------------------------
    本项目的权限模型是「Group + 模型权限 + 车间行级过滤」，
    而 READONLY_ROLES 是**角色级**判定（同一角色可能同时有 view 和改自己
    数据的场景）。硬套ModelPermission 会要求每个接口都重新声明，
    且和 roles.py 的角色定义形成第二套事实来源，容易不一致。

    超管放行：否则演示与排障时管理员也会被挡住。
    """

    message = "只读角色不能执行写操作"

    def has_permission(self, request, view):
        from rest_framework import permissions

        # 只读方法（GET/HEAD/OPTIONS）直接放行
        if request.method in permissions.SAFE_METHODS:
            return True
        user = request.user
        if not (user and user.is_authenticated):
            # 未登录交给 IsAuthenticated 去拒，这里不重复处理
            return True
        if user.is_superuser:
            return True

        from dashboard.roles import role_config

        # 判据走 role_config（2026-11-12）：只读不再是代码里的固定集合，
        # 页面上新建的角色也能被标成只读 —— 否则"管理员在抽屉里勾了只读"
        # 会是一条**看着生效、实际不拦**的假开关。
        names = list(user.groups.values_list("name", flat=True))
        for n in names:
            cfg = role_config(n)
            if cfg is not None and cfg["readonly"]:
                return False
        return True


class RequireAccountAdminWrites(BasePermission):
    """改「谁能做什么」的写操作，必须显式持有 `auth.change_group`（2026-11-12）。

    ## 堵的是什么洞

    在此之前，`SysUserViewSet` / `SysRoleViewSet` / `dept_template_detail_view` /
    `OrgUnitViewSet.set_managers` 的写判据只有「已登录 + 非只读角色」。
    界面上系统管理菜单确实只有「系统管理员」看得见，但**菜单可见性不是授权**：
    任何登录账号拿 curl 直接 POST `/api/v1/common/roles/` 就能给自己加权限、
    建一个超管、或者把别人的角色改成不限车间。这是功能级越权，且不留痕迹。

    `DenyReadonlyRoleWrites` 拦的是"只读角色不许写"，它回答不了
    "一个普通的销售员账号能不能改全厂权限" —— 答案是之前能。

    ## 为什么统一用 `auth.change_group` 一把钥匙

    用户、角色、部门默认角色、部门负责人这四件事的共同本质是
    **决定别人能做什么**。分成 `change_user` / `change_group` 两把钥匙，
    会出现"能建账号但不能给角色"的半截管理员：账号建出来了、
    角色栏选不了（或选了被拒），而界面不会解释为什么。
    用一把钥匙，"系统管理员"这个角色要么能管、要么不能管，没有中间态。

    `MENU_MODELS["users"]` 因此也声明了 `auth.group`：用户管理页本来就要
    选角色，权限树的"写权限"提示里必须能看见 `change_group`，
    否则会出现"勾齐了还是 403"。

    ## 读为什么不拦

    GET / HEAD / OPTIONS 一律放行：菜单树、角色清单、部门模板都要在
    打开页面时读，拦了会让整个系统管理页空白。读到的内容不含密钥，
    且列出来也不等于能改。

    ## 超管为什么直通

    与 `DenyReadonlyRoleWrites` 一致：演示、探针与排障都靠超管账号，
    而超管本来就能在 Django admin 里改一切。
    """

    message = ("管理系统账号与角色需要「系统管理员」权限"
               "（auth.change_group）；请让管理员在角色权限里授予")

    def has_permission(self, request, view):
        from rest_framework import permissions

        if request.method in permissions.SAFE_METHODS:
            return True
        user = request.user
        if not (user and user.is_authenticated):
            return True          # 交给 IsAuthenticated 拒绝
        if user.is_superuser:
            return True
        return user.has_perm("auth.change_group")


# ==================== 请求追踪 ====================
class TraceMiddleware:
    """给每个请求打一个 trace_id，贯穿日志与错误响应。

    为什么需要
    ----------
    用户报"点了发货按钮报错"，你拿到的是 500 + 一句"服务器内部错误"。
    要定位是哪个请求，日志里得有一个能和用户描述对上的编号。
    本中间件给每个请求生成短 id，通过响应头 X-Trace-Id 回给前端，
    用户截图/复制这个 id，运维一 grep 日志就能看到完整链路。

    实现要点：用 threading.local 而不是 ContextVar 也行，
    但这里跟项目里 common/models.py 的 ContextVar 保持一致，
    未来上 async 视图时不会串数据。
    """

    HEADER = "X-Trace-Id"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        trace_id = uuid.uuid4().hex[:12]
        request.trace_id = trace_id
        started = time.monotonic()

        response = self.get_response(request)

        response[self.HEADER] = trace_id
        # 毫秒耗时，方便前端性能面板直接展示
        response["X-Response-Time-ms"] = str(
            int((time.monotonic() - started) * 1000))

        if response.status_code >= 400:
            logger.warning(
                "%s %s -> %s (trace=%s, %sms)", request.method,
                request.get_full_path(), response.status_code, trace_id,
                response.get("X-Response-Time-ms"))
        return response