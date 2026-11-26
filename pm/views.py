"""PM 接口（视图层只做三件事：取参 → 调服务 → 组响应）。

接口清单（路径已与前端定死）
--------------------------
    GET    /api/pm/projects/                      列表（含聚合字段）
    POST   /api/pm/projects/                      新建
    GET    /api/pm/projects/<id>/                 详情（树 + 里程碑 + 关联单据）
    PATCH  /api/pm/projects/<id>/                 改（状态机校验）
    GET    /api/pm/projects/<id>/items/?flat=1    工作项树 / 平表
    POST   /api/pm/projects/<id>/sync-milestones/ 从订单交期生成交付里程碑（幂等）
    POST   /api/pm/items/                         新建工作项
    PATCH  /api/pm/items/<id>/                    改（状态机 + 派生进度只读）
    POST   /api/pm/items/<id>/transition/         状态推进 {to, block_reason?}
    POST   /api/pm/items/<id>/reschedule/         拖拽改期（乐观锁 → 409）
    GET    /api/pm/my/?overdue=1                  我的任务
    GET    /api/pm/gantt/?from=&to=&group=        甘特数据（天粒度，两层泳道）
    GET    /api/pm/work-orders/?kw=               工单选择器（走 visible_work_orders）

协作层（P0，路径见 docs/pm_p0_spec.md §3）
-----------------------------------------
    GET    /api/pm/items/<id>/comments/           评论列表
    POST   /api/pm/items/<id>/comments/           发评论
    PATCH  /api/pm/comments/<id>/                 改评论（仅作者）
    DELETE /api/pm/comments/<id>/                 删评论（仅作者）
    GET    /api/pm/items/<id>/raci/               分工（R/A/C/I 四组）
    PUT    /api/pm/items/<id>/raci/               改分工（**整体覆盖**）
    GET    /api/pm/items/<id>/dependencies/       依赖（出向 + 入向）
    POST   /api/pm/items/<id>/dependencies/       加依赖
    DELETE /api/pm/dependencies/<id>/             删依赖
    GET    /api/pm/labels/                        标签（全局）
    POST   /api/pm/labels/                        建标签
    DELETE /api/pm/labels/<id>/                   删标签

为什么"取参 → 调服务 → 组响应"要分得这么死
-----------------------------------------
视图里只要出现一句"如果挂了工单就不能改进度"，下一处接口就会再写一遍，
而两份判断迟早分叉。分叉的表现是"同一个操作在两个页面结果不同"，
这类 bug 最难查 —— 因为它不报错，只是有一个入口能绕过去。
"""

from django.http import Http404
from django.utils import dateparse, timezone
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.views import APIView

from common.api import CODE_CONFLICT, fail, ok
from pm import services
from pm.models import (ItemStatus, MemberRole, PmComment, PmDependency,
                       PmLabel, PmProject, PmProjectMember, PmRaci, PmWorkItem,
                       ProjectStatus, WorkItemKind)
from pm.serializers import (PmCommentSerializer, PmDependencySerializer,
                             PmLabelSerializer, PmProjectSerializer,
                             PmRaciSerializer, PmWorkItemSerializer)



# ==================== 小工具 ====================
def _get_project(pk):
    project = PmProject.objects.select_related("customer", "owner") \
                              .filter(pk=pk).first()
    if project is None:
        raise Http404("项目不存在")
    return project


def _get_item(pk):
    item = (PmWorkItem.objects.select_related("project", "parent", "assignee",
                                              "work_order", "work_order__product",
                                              "work_order__route")
            .filter(pk=pk).first())
    if item is None:
        raise Http404("工作项不存在")
    return item


def _get_comment(pk):
    comment = (PmComment.objects.select_related("item", "item__project",
                                                "author")
               .filter(pk=pk).first())
    if comment is None:
        raise Http404("评论不存在")
    return comment


def _get_dependency(pk):
    dep = (PmDependency.objects.select_related("from_item", "from_item__project",
                                               "to_item", "to_item__project")
           .filter(pk=pk).first())
    if dep is None:
        raise Http404("依赖不存在")
    return dep


def _get_label(pk):
    label = PmLabel.objects.filter(pk=pk).first()
    if label is None:
        raise Http404("标签不存在")
    return label


def _item_context(request, items, complete=False):
    """序列化工作项的公共 context。

    · 工单可见性：一次 ``__in`` 算完（逐条判 = 每个工作项一次 SQL）；
    · ``complete=True`` 表示 ``items`` 是**完整一批**（整个项目的所有工作项），
      可以一次性算出全部进度 —— 否则阶段的"子项平均"会为每个阶段
      单独查一次子项（10 个阶段 = 10 次多余查询，页面上只表现为"有点慢"）。
      单条场景（改完返回一条）**不能**传 True：那条的阶段进度要靠子项算，
      而子项不在这批里，算出来会是 None（界面上是 "—"，看着像数据丢了）。
    """
    items = list(items)
    ctx = {"request": request,
           "visible_wo_ids": services.visible_work_order_ids(
               [i.work_order_id for i in items if i.work_order_id])}
    if complete:
        ctx["progress_map"] = services.progress_map(items)
    return ctx


def _guard_readonly(serializer_cls, data, allow=(), hint=None):
    """请求体里带了只读/未知字段 → **400**，不许静默丢弃。

    为什么要专门拦这一下
    -------------------
    DRF 对"只读字段 + 客户端传了值"的处理是**静默忽略**：请求 200/201、
    库里什么都没变、也没有任何提示。用户以为存上了，实际没存 ——
    这是最坏的失败方式（比报错难查十倍）。
    典型事故：``PATCH {"status": "done"}`` 被忽略，任务仍是「待开始」，
    而界面刷新后看起来"刚才保存没生效"。状态推进必须走 /transition/，
    所以这里明确报错，告诉调用方换接口。

    ``hint`` 是给用户的补充说明（"该走哪个接口"）；
    不传时用工作项的默认说法。协作层的接口各有各的提示语，
    不能拿工作项那句话去套 —— 那会让用户去找一个不存在的接口。
    """
    meta = serializer_cls
    writable = set(meta.WRITABLE_FIELDS) | set(meta.CREATE_ONLY_FIELDS)
    writable |= set(allow)
    bad = [k for k in data if k not in writable]
    if bad:
        tail = hint if hint is not None else (
            "（状态请走 /transition/，进度由系统派生）")
        raise DRFValidationError(
            "以下字段不能通过本接口修改：{}{}".format(
                "、".join(sorted(bad)), tail))


def _paginate(request, qs, default_size=20):
    paginator = PageNumberPagination()
    paginator.page_size = default_size
    # 允许 ?page_size=（上限 200，防止有人一次拉全表把页面拖死）
    paginator.page_size_query_param = "page_size"
    paginator.max_page_size = 200
    page = paginator.paginate_queryset(qs, request)
    return page, paginator.page.paginator.count


def _apply_validated(instance, validated, save):
    """把 ``validated_data`` 写到实例上；``save`` 不为 None 时顺手落库。

    为什么 M2M 要单独处理：``setattr(instance, "sales_orders", [...])``
    会直接抛 TypeError（Django 禁止直接给多对多赋值），必须先 save 再 ``.set()``。

    为什么允许 ``save=None``：字段与状态要在**同一次 save** 里提交。
    先存字段再校验状态，会让"状态非法"的请求留下一半已生效的修改。

    为什么不直接 ``serializer.save()``：那样会走 ``instance.save()``，
    模型层 ``clean()`` 抛的是 Django 的 ``ValidationError``，
    不在 DRF 的异常分支里 → 变成 **500「服务器内部错误」**，
    唯一有用的中文原因被丢掉。所以统一走 services 里的保存入口。
    """
    m2m_names = {f.name for f in instance._meta.many_to_many}
    m2m = {}
    for key, value in validated.items():
        if key in m2m_names:
            m2m[key] = value
        else:
            setattr(instance, key, value)
    if save is not None:
        save(instance)
        for key, value in m2m.items():
            getattr(instance, key).set(value)
    return m2m


# ==================== 项目 ====================
class ProjectListCreateView(APIView):
    """项目列表 / 新建。"""

    def get(self, request):
        qs = services.visible_projects(request.user) \
                     .select_related("customer", "owner")
        qs = self._filter(qs, request.query_params)
        ordering = request.query_params.get("ordering") or "-created_at"
        allowed = {"code", "name", "status", "plan_finish", "created_at",
                   "-code", "-name", "-status", "-plan_finish", "-created_at"}
        qs = qs.order_by(ordering if ordering in allowed else "-created_at")

        page, total = _paginate(request, qs)
        rows = list(page)
        # 聚合字段一次算完（逐个项目算 = 列表 20 行 20 次全表扫描）
        item_rows = (PmWorkItem.objects.filter(project__in=rows)
                     .select_related("work_order"))
        by_project = {}
        for it in item_rows:
            by_project.setdefault(it.project_id, []).append(it)
        stats = {p.pk: services.project_stats(p, items=by_project.get(p.pk, []))
                 for p in rows}

        data = PmProjectSerializer(rows, many=True,
                                   context={"request": request,
                                            "stats": stats}).data
        return ok(list(data), count=total)

    @staticmethod
    def _filter(qs, params):
        status = params.get("status") or ""
        if status:
            qs = qs.filter(status=status)
        kw = (params.get("kw") or "").strip()
        if kw:
            from django.db.models import Q
            qs = qs.filter(Q(code__icontains=kw) | Q(name__icontains=kw)
                           | Q(customer__name__icontains=kw))
        return qs

    def post(self, request):
        data = dict(request.data or {})
        _guard_readonly(PmProjectSerializer, data, allow={"status"})
        # 新建时状态只能是「规划中」：先建后推进，才能留下"谁在什么时候开的"
        # 这条轨迹。允许 POST 直接给 active 等于把状态机第一步绕过去。
        new_status = data.pop("status", None)
        if new_status and new_status not in ("", ProjectStatus.PLANNING.value):
            raise DRFValidationError(
                "新建项目的状态只能是「规划中」，请建好后再推进状态")

        ser = PmProjectSerializer(data=data, context={"request": request})
        ser.is_valid(raise_exception=True)
        project = PmProject()
        _apply_validated(project, ser.validated_data,
                         lambda obj: services.save_project(obj, request.user))
        # 负责人自动进成员表：否则"我有这个项目但打不开"（列表按成员过滤）
        if project.owner_id:
            PmProjectMember.objects.get_or_create(
                project=project, user_id=project.owner_id,
                defaults={"role": MemberRole.OWNER.value})
        out = PmProjectSerializer(
            project, context={"request": request,
                              "stats": {project.pk: services.project_stats(
                                  project, items=[])}}).data
        return ok(dict(out), status=201)


class ProjectDetailView(APIView):
    """项目详情 / 修改。"""

    def get(self, request, pk):
        project = _get_project(pk)
        services.require_project_view(request.user, project)

        items = list(PmWorkItem.objects.filter(project=project)
                     .select_related("parent", "assignee", "work_order",
                                     "work_order__product", "work_order__route")
                     .order_by("sort", "id"))
        ctx = _item_context(request, items, complete=True)
        flat = PmWorkItemSerializer(items, many=True, context=ctx).data
        flat = [dict(r) for r in flat]

        stats = services.project_stats(project, items=items)
        out = dict(PmProjectSerializer(
            project, context={"request": request,
                              "stats": {project.pk: stats}}).data)
        out["items"] = services.build_tree(flat)
        out["milestones"] = [r for r in flat
                             if r["kind"] == WorkItemKind.MILESTONE.value]
        out["linked_sales_orders"] = [{
            "id": so.pk, "order_no": so.order_no,
            "delivery_date": so.delivery_date.isoformat()
            if so.delivery_date else None,
            "status": so.status,
        } for so in project.sales_orders.all().order_by("delivery_date", "id")]
        out["linked_work_orders"] = self._linked_work_orders(items, ctx)
        out["members"] = [{
            "id": m.pk, "user": m.user_id, "role": m.role,
            "user_name": m.user.get_full_name() or m.user.get_username(),
        } for m in project.members.select_related("user").all()]
        return ok(out)

    @staticmethod
    def _linked_work_orders(items, ctx):
        """侧栏的"关联工单"。**只列出对我可见的工单**。

        为什么不可见的工单要整行藏起来，而不是把工单号置空：
        留一行"工单号为空"等于告诉用户"这里有一张你看不到的单"，
        而条数本身也是信息（"这个项目挂了 3 张别的车间的单"）。
        """
        from mes.models import WorkOrder

        ids = {i.work_order_id for i in items if i.work_order_id}
        ids &= set(ctx.get("visible_wo_ids") or set())
        rows = (WorkOrder.objects.filter(pk__in=ids)
                .select_related("product").order_by("wo_no"))
        return [{
            "id": wo.pk, "wo_no": wo.wo_no,
            "product": f"{wo.product.code} {wo.product.name}"
            if wo.product_id else None,
            "status": wo.status, "status_display": wo.get_status_display(),
            "plan_qty": str(wo.plan_qty), "finished_qty": str(wo.finished_qty),
            "plan_start": services.local_date(wo.plan_start).isoformat()
            if wo.plan_start else None,
            "plan_end": services.local_date(wo.plan_end).isoformat()
            if wo.plan_end else None,
        } for wo in rows]

    def patch(self, request, pk):
        project = _get_project(pk)
        services.require_project_write(request.user, project)

        data = dict(request.data or {})
        _guard_readonly(PmProjectSerializer, data, allow={"status"})
        # 状态先校验（只在内存里改）：非法转移直接 400，其余字段一个都不落库
        new_status = data.pop("status", None)
        changed = False
        if new_status:
            changed = services.prepare_project_transition(project, new_status)

        m2m = {}
        if data:
            ser = PmProjectSerializer(project, data=data, partial=True,
                                      context={"request": request})
            ser.is_valid(raise_exception=True)
            m2m = _apply_validated(project, ser.validated_data, save=None)

        if data or changed:
            services.save_project(project, request.user)
            # M2M 必须等有了 pk 才能 set（见 _apply_validated 的注释）
            for key, value in m2m.items():
                getattr(project, key).set(value)
        out = PmProjectSerializer(
            project, context={"request": request,
                              "stats": {project.pk: services.project_stats(
                                  project)}}).data
        return ok(dict(out))


class ProjectItemsView(APIView):
    """工作项树（``?flat=1`` 返回平表，供甘特/表格用）。

    支持筛选：``priority`` / ``labels``（AND）/ ``assignee`` / ``status``。
    筛选**先于**建树：不然会出现"父项被筛掉、子项挂在空气里"的树。
    """

    def get(self, request, pk):
        project = _get_project(pk)
        services.require_project_view(request.user, project)

        qs = (PmWorkItem.objects.filter(project=project)
              .select_related("parent", "assignee", "work_order",
                              "work_order__product", "work_order__route")
              .prefetch_related("labels")
              .order_by("sort", "id"))
        qs = services.filter_items(qs, request.query_params)
        items = list(qs)
        ctx = _item_context(request, items, complete=True)
        rows = [dict(r) for r in
                PmWorkItemSerializer(items, many=True, context=ctx).data]

        flat = request.query_params.get("flat") in ("1", "true", "yes")
        if flat:
            return ok(rows, count=len(rows))
        return ok({"items": services.build_tree(rows), "count": len(rows)})


class SyncMilestonesView(APIView):
    """从项目关联的销售订单交期，生成/更新「交付里程碑」（幂等）。"""

    def post(self, request, pk):
        project = _get_project(pk)
        services.require_project_write(request.user, project)

        created, updated, warnings = services.sync_milestones(
            project, request.user)
        items = list(PmWorkItem.objects
                     .filter(project=project, kind=WorkItemKind.MILESTONE)
                     .select_related("work_order")
                     .order_by("plan_start", "id"))
        ctx = _item_context(request, items, complete=True)
        rows = PmWorkItemSerializer(items, many=True, context=ctx).data
        # 三个数都回给用户：只说"同步成功"的话，"没更新"与"漏了一条"
        # 在界面上长得一模一样。
        return ok({"created": created, "updated": updated,
                   "warnings": warnings, "milestones": list(rows)})


# ==================== 工作项 ====================
class ItemCreateView(APIView):
    """新建工作项。"""

    def post(self, request):
        data = dict(request.data or {})
        _guard_readonly(PmWorkItemSerializer, data,
                        allow={"status", "progress"})

        project_id = data.get("project")
        if not project_id:
            raise DRFValidationError("必须指定所属项目")
        try:
            project_id = int(project_id)
        except (TypeError, ValueError):
            # 不先转 int 的话，`filter(pk="abc")` 会在 SQL 层抛 ValueError → 500，
            # 前端只能看到"服务器内部错误"，而它其实是个参数问题。
            raise DRFValidationError("所属项目 id 必须是数字")
        project = _get_project(project_id)
        role = services.member_role(request.user, project)
        if role is None:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("你不是该项目成员")
        if role == MemberRole.VIEWER.value:
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("你在这个项目里是只读角色，不能新建工作项")

        new_status = data.pop("status", None)
        if new_status and new_status not in ("", ItemStatus.TODO.value):
            raise DRFValidationError(
                "新建工作项的状态只能是「待开始」，请建好后再推进状态")
        progress = data.pop("progress", None)

        ser = PmWorkItemSerializer(data=data, context={"request": request})
        ser.is_valid(raise_exception=True)
        item = PmWorkItem()
        # 先只在内存里组装（含进度校验），最后一次性落库 ——
        # 否则"进度非法"的请求会留下一条进度为 0 的脏任务。
        m2m = _apply_validated(item, ser.validated_data, save=None)
        if progress is not None:
            item.progress = services.check_manual_progress(item, progress)
        services.save_item(item, request.user)
        # M2M（标签）必须等有了 pk 才能 set（见 _apply_validated 的注释）
        for key, value in m2m.items():
            getattr(item, key).set(value)

        item = _get_item(item.pk)
        ctx = _item_context(request, [item])
        return ok(dict(PmWorkItemSerializer(item, context=ctx).data),
                  status=201)


class ItemDetailView(APIView):
    """读 / 改单条工作项（状态走状态机，进度走唯一来源规则）。

    ``GET`` 是顺手补上的：原来只挂 PATCH 时，前端点开一条任务会拿到
    **405「方法 GET 不被允许」**（实测），于是它只能从列表接口里"猜"这一条。
    一个只有 PATCH 没有 GET 的资源在 HTTP 上是残缺的，而残缺的表现是
    前端多写一段凑数据的代码 —— 那段代码迟早会与后端分叉。
    """

    def get(self, request, pk):
        item = _get_item(pk)
        services.require_project_view(request.user, item.project)
        ctx = _item_context(request, [item])
        return ok(dict(PmWorkItemSerializer(item, context=ctx).data))

    def patch(self, request, pk):
        item = _get_item(pk)
        services.require_item_write(request.user, item)

        data = dict(request.data or {})
        _guard_readonly(PmWorkItemSerializer, data,
                        allow={"status", "progress"})

        new_status = data.pop("status", None)
        progress = data.pop("progress", None)
        block_reason = data.get("block_reason") or ""

        # ① 先全部校验、只在内存里改（任何一条不合法就整体 400，库里一个字节都不动）
        #    顺序：进度 → 状态 → 其余字段
        if progress is not None:
            item.progress = services.check_manual_progress(item, progress)
        changed = False
        if new_status:
            changed = services.prepare_item_transition(item, new_status,
                                                       block_reason)
        m2m = {}
        if data:
            ser = PmWorkItemSerializer(item, data=data, partial=True,
                                       context={"request": request})
            ser.is_valid(raise_exception=True)
            m2m = _apply_validated(item, ser.validated_data, save=None)

        # ② 一次性落库
        if data or changed or progress is not None:
            services.save_item(item, request.user)
            # M2M（标签）必须等有了 pk 才能 set（见 _apply_validated 的注释）
            for key, value in m2m.items():
                getattr(item, key).set(value)

        item = _get_item(pk)
        ctx = _item_context(request, [item])
        return ok(dict(PmWorkItemSerializer(item, context=ctx).data))


class ItemTransitionView(APIView):
    """状态推进：``{to, block_reason?}``。"""

    def post(self, request, pk):
        item = _get_item(pk)
        services.require_item_write(request.user, item)
        payload = request.data or {}
        target = (payload.get("to") or "").strip()
        if not target:
            raise DRFValidationError("缺少目标状态 to")
        services.transition_item(item, target, request.user,
                                 payload.get("block_reason") or "")
        item = _get_item(pk)
        ctx = _item_context(request, [item])
        return ok(dict(PmWorkItemSerializer(item, context=ctx).data))


class ItemRescheduleView(APIView):
    """拖拽改期（乐观锁：``expected_updated_at`` 不一致 → 409）。"""

    def post(self, request, pk):
        payload = request.data or {}
        start = _parse_date(payload.get("start"), "计划开始")
        end = _parse_date(payload.get("end"), "计划完成")
        try:
            item = services.reschedule_item(
                pk, start, end, payload.get("expected_updated_at"),
                request.user)
        except services.StaleItem as exc:
            # 直接组响应而不是让全局 handler 处理：handler 会把 detail 拼成
            # "detail: 这条任务刚被别人改过…"，前端弹出来多一个前缀；
            # 而这条文案用户要看懂（"刷新后再试"），不该带调试痕迹。
            return fail(str(exc.detail), code=CODE_CONFLICT, status=409)
        item = _get_item(item.pk)
        ctx = _item_context(request, [item])
        out = dict(PmWorkItemSerializer(item, context=ctx).data)
        # 回传新的 expected_updated_at：前端下一次拖拽要用它，
        # 否则第二次拖拽必然 409（它手里还是旧值）。
        #
        # ⚠ 必须先 ``timezone.localtime()`` 再 strftime：
        #   ``updated_at`` 在库里是 UTC，直接 strftime 得到的是 UTC 墙钟时间；
        #   而 DRF 输出 ``updated_at`` 时会先转成当前时区（Asia/Shanghai）。
        #   两条格式化路径差 8 小时 → 前端原样传回来必然对不上 →
        #   每次拖拽都 409，看起来像"乐观锁坏了"。
        out["expected_updated_at"] = services.fmt_ts(item.updated_at)
        return ok(out)


def _parse_date(raw, label):
    """解析 ``YYYY-MM-DD``（也容忍 ``YYYY-MM-DD HH:MM:SS`` 的时间串）。

    为什么宽容时间串：``<input type="date">`` 给的是纯日期，而有些前端组件
    （或从别的页面复制过来的值）会带时间。只解析纯日期会让那些请求拿到
    "计划开始格式不正确"，而用户看的是一个正确的日期 —— 这种提示最招人烦。
    """
    if raw in (None, ""):
        raise DRFValidationError(f"{label}不能为空")
    text = str(raw).strip()
    value = dateparse.parse_date(text)
    if value is None:
        dt = dateparse.parse_datetime(text)
        value = services.local_date(dt) if dt else None
    if value is None:
        raise DRFValidationError(
            f"{label}格式不正确，应为 YYYY-MM-DD")
    return value


# ==================== 我的任务 ====================
class MyItemsView(APIView):
    """我的任务（跨项目，只显示 assignee = 我）。

    支持筛选：``priority`` / ``labels``（AND）/ ``overdue``；
    支持排序：``ordering=priority``（urgent → low，同优先级按计划完成升序）。
    """

    def get(self, request):
        overdue = request.query_params.get("overdue") in ("1", "true", "yes")
        rows = services.my_items(request.user, overdue_only=overdue,
                                  params=request.query_params)
        # 不传 complete=True：这批是"分配给我的"，某条任务所属阶段的其他子项
        # 不在里面，批量算会把阶段进度算成 None。
        ctx = _item_context(request, rows)
        data = []
        for item in rows:
            row = dict(PmWorkItemSerializer(item, context=ctx).data)
            # 两级面包屑：**必须先说项目**，否则两个项目里的同名任务分不清
            row["project_code"] = item.project.code
            row["project_name"] = item.project.name
            row["stage_title"] = item.parent.title if item.parent_id else None
            data.append(row)
        return ok(data, count=len(data))


# ==================== 甘特 ====================
class GanttView(APIView):
    """PM 甘特（天粒度）。时间域取并集，见 services.gantt_payload。"""

    def get(self, request):
        params = request.query_params
        date_from = _optional_date(params.get("from"), "from")
        date_to = _optional_date(params.get("to"), "to")
        if date_from and date_to and date_from > date_to:
            raise DRFValidationError("from 不能晚于 to")
        group = (params.get("group") or "project").strip()
        payload = services.gantt_payload(request.user, date_from, date_to,
                                         group)
        return ok(payload)


def _optional_date(raw, label):
    if raw in (None, ""):
        return None
    value = dateparse.parse_date(str(raw).strip())
    if value is None:
        raise DRFValidationError(
            f"{label} 格式不正确，应为 YYYY-MM-DD")
    return value


# ==================== 工单选择器 ====================
class WorkOrderPickerView(APIView):
    """挂工单时的下拉数据：**只返回当前用户可见的工单**。"""

    def get(self, request):
        kw = request.query_params.get("kw") or ""
        try:
            limit = min(100, max(1, int(request.query_params.get("limit") or 20)))
        except (TypeError, ValueError):
            limit = 20
        rows = services.search_work_orders(kw, limit=limit)
        # 直接拼 dict（不套 ModelSerializer）：这个接口的字段是"选择器要看的
        # 那几个"，与工单页的完整序列化器刻意分开 —— 共用会让选择器随着
        # 工单页改字段而被动漂移，还可能把不该露的字段带出去。
        data = []
        for wo in rows:
            progress, hint = services.work_order_progress(wo)
            start = services.local_date(wo.plan_start)
            end = services.local_date(wo.plan_end)
            data.append({
                "id": wo.pk,
                "wo_no": wo.wo_no,
                "product_code": wo.product.code if wo.product_id else None,
                "product_name": wo.product.name if wo.product_id else None,
                "plan_qty": str(wo.plan_qty),
                "finished_qty": str(wo.finished_qty),
                "status": wo.status,
                "status_display": wo.get_status_display(),
                "plan_start": start.isoformat() if start else None,
                "plan_end": end.isoformat() if end else None,
                "sales_order_no": wo.sales_order.order_no
                if wo.sales_order_id else None,
                # 挂了这张工单之后，任务进度会是多少 —— 让人在选择时就看到
                "progress": progress,
                "progress_hint": hint,
            })
        return ok(data, count=len(data))


# ==================== 协作层：评论 ====================
class ItemCommentsView(APIView):
    """某工作项下的评论（GET 列表 / POST 发评论）。

    为什么评论挂在**工作项**下面而不是单独的集合：
    评论是"这条工作的上下文"，脱离工作项的评论无法定位在讨论什么。
    """

    def get(self, request, pk):
        item = _get_item(pk)
        services.require_item_scope(request.user, item)
        rows = services.comment_rows(item)
        data = PmCommentSerializer(rows, many=True,
                                   context={"request": request}).data
        return ok(list(data), count=len(data))

    def post(self, request, pk):
        item = _get_item(pk)
        services.require_item_contribute(request.user, item)
        data = dict(request.data or {})
        # 只认 body：作者与工作项由服务端定，不许客户端替别人发评论
        _guard_readonly(PmCommentSerializer, data,
                        hint="（作者与工作项由服务端决定）")
        comment = services.create_comment(item, data.get("body"),
                                          request.user)
        out = PmCommentSerializer(comment, context={"request": request}).data
        return ok(dict(out), status=201)


class CommentDetailView(APIView):
    """改 / 删单条评论（**只有作者本人**）。

    为什么不给项目管理员"代删"的权限：删评论是**撤回自己说的话**，
    不是清理现场。管理员看到不合规的内容，要走别的流程（比如留痕），
    而不是让评论悄悄消失 —— 消失的评论会让人以为"没说过"。
    """

    def patch(self, request, pk):
        comment = _get_comment(pk)
        services.require_item_scope(request.user, comment.item)
        services.require_comment_write(request.user, comment)
        data = dict(request.data or {})
        _guard_readonly(PmCommentSerializer, data,
                        hint="（作者与工作项由服务端决定）")
        if "body" not in data:
            raise DRFValidationError("缺少 body")
        comment.body = (data.get("body") or "").strip()
        services.save_comment(comment)
        out = PmCommentSerializer(comment, context={"request": request}).data
        return ok(dict(out))

    def delete(self, request, pk):
        comment = _get_comment(pk)
        services.require_item_scope(request.user, comment.item)
        services.require_comment_write(request.user, comment)
        comment.delete()
        return ok(None, status=204)


# ==================== 协作层：RACI ====================
class ItemRaciView(APIView):
    """某工作项的分工（GET 看 / PUT 整体覆盖）。

    PUT 的语义是"**整体覆盖**"而不是"增量"：一次请求的 ``raci`` 数组
    就是这条工作项最终的全部分工（理由见 ``services.set_raci``）。
    """

    def get(self, request, pk):
        item = _get_item(pk)
        services.require_item_scope(request.user, item)
        groups = services.raci_groups(item)
        ctx = {"request": request}
        data = {role: list(PmRaciSerializer(rows, many=True, context=ctx).data)
                for role, rows in groups.items()}
        return ok(data, count=sum(len(v) for v in data.values()))

    def put(self, request, pk):
        item = _get_item(pk)
        services.require_item_contribute(request.user, item)
        payload = request.data or {}
        entries = payload.get("raci")
        if entries is None:
            raise DRFValidationError("缺少 raci 字段")
        if not isinstance(entries, list):
            raise DRFValidationError("raci 必须是数组")
        services.set_raci(item, entries, request.user)
        groups = services.raci_groups(item)
        ctx = {"request": request}
        data = {role: list(PmRaciSerializer(rows, many=True, context=ctx).data)
                for role, rows in groups.items()}
        return ok(data, count=sum(len(v) for v in data.values()))


# ==================== 协作层：依赖 ====================
class ItemDependenciesView(APIView):
    """某工作项的依赖（出向 + 入向）/ 新增一条依赖。"""

    def get(self, request, pk):
        item = _get_item(pk)
        services.require_item_scope(request.user, item)
        rows = services.dependency_rows(item)
        ctx = {"request": request, "item": item}
        data = list(PmDependencySerializer(rows, many=True, context=ctx).data)
        return ok(data, count=len(data))

    def post(self, request, pk):
        item = _get_item(pk)
        services.require_item_contribute(request.user, item)
        payload = request.data or {}
        dep = services.add_dependency(item, payload.get("to_item"),
                                       payload.get("dep_type"), request.user)
        ctx = {"request": request, "item": item}
        out = PmDependencySerializer(dep, context=ctx).data
        return ok(dict(out), status=201)


class DependencyDetailView(APIView):
    """删一条依赖。"""

    def delete(self, request, pk):
        dep = _get_dependency(pk)
        services.require_item_scope(request.user, dep.from_item)
        services.require_item_contribute(request.user, dep.from_item)
        services.delete_dependency(dep, request.user)
        return ok(None, status=204)


# ==================== 协作层：标签 ====================
class LabelListCreateView(APIView):
    """标签列表 / 新建（**全局**标签，不按项目隔离）。"""

    def get(self, request):
        rows = services.label_rows()
        data = PmLabelSerializer(rows, many=True,
                                 context={"request": request}).data
        return ok(list(data), count=len(data))

    def post(self, request):
        services.require_label_write(request.user)
        payload = dict(request.data or {})
        # 与评论接口同一做法：`item_count` 是派生值，传了要**报错**而不是静默丢弃。
        # 理由见 `_guard_readonly` 的注释 —— DRF 静默忽略是最坏的失败方式。
        _guard_readonly(PmLabelSerializer, payload,
                        hint="（标签只有名称与颜色，item_count 由系统统计）")
        label = services.create_label(payload.get("name"),
                                      payload.get("color"), request.user)
        out = PmLabelSerializer(label, context={"request": request}).data
        return ok(dict(out), status=201)


class LabelDetailView(APIView):
    """删标签（工作项上的该标签一并清掉）。"""

    def delete(self, request, pk):
        label = _get_label(pk)
        services.require_label_write(request.user)
        services.delete_label(label)
        return ok(None, status=204)

