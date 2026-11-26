"""物料搬运 API。

接口清单
--------
GET  /api/v1/mds/dispatches/              调度单列表（可按 biz_type/status/source_no 过滤）
GET  /api/v1/mds/dispatches/{id}/         单条
GET  /api/v1/mds/dispatches/available/    查某物料在各仓的可用量（机台终端用）
POST /api/v1/mds/dispatches/issue/        发起领料/发货申请（内部按需拆单）
POST /api/v1/mds/dispatches/{id}/submit/  提交某条调度单
POST /api/v1/mds/dispatches/{id}/receipt/ 接收外部 WMS 回执

为什么写操作是这三个动作而不是一个 POST/PATCH：
调度单的状态机只有三条合法迁移（创建 → 提交 → 回执），
用 ModelViewSet 开放 POST/PATCH 就等于允许绕过状态机。
这和工单的 status 只读是同一个道理。
"""

from decimal import Decimal, InvalidOperation

from django.db.models import Q
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import scoped
from mds import services as mds_service
from mds.models import (BizType, MaterialDispatch, MaterialIssue,
                        MaterialMoveTask, SourceType, StockSnapshot)
from mds.serializers import (MaterialDispatchSerializer,
                             MaterialIssueSerializer,
                             MaterialMoveTaskSerializer,
                             StockSnapshotSerializer)


def _dec(v, field="数量"):
    try:
        return Decimal(str(v))
    except (InvalidOperation, TypeError, ValueError):
        raise ValidationError({field: f"{field}格式不正确"})


class MaterialDispatchViewSet(viewsets.ReadOnlyModelViewSet):
    """调度单查询 + 三个业务动作。基础 CRUD 里只有"读"。"""

    serializer_class = MaterialDispatchSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        qs = MaterialDispatch.objects.select_related("warehouse")
        p = self.request.query_params
        for key in ("biz_type", "status", "source_no", "request_no",
                    "material_code"):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{key: val})
        wh = p.get("warehouse", "")
        if wh:
            qs = qs.filter(warehouse_id=wh)
        ws = p.get("workshop", "")
        if ws:
            qs = qs.filter(workshop=ws)
        return qs.order_by("-created_at")

    # ---------- 查可用量 ----------
    @action(detail=False, methods=["get"])
    def available(self, request):
        """机台终端查库存：某物料在各候选仓的可用量。

        返回里带两类东西，**必须一起给前端**：
          lines    —— 各仓可用量（含 is_local / zone / captured_at）
          warnings —— 某些仓查不通（外部 WMS 未配置/超时）

        为什么 warnings 不能吞掉：查不通 ≠ 没库存。吞掉之后操作工看到 0，
        以为仓库真的空了，白跑一趟或者误报缺料 —— 而实际只是接口没配。
        """
        material_code = request.query_params.get("material_code", "")
        if not material_code:
            raise ValidationError({"material_code": "请提供物料编码"})
        workshop = request.query_params.get("workshop", "")
        lines, warnings = mds_service.available_stock(material_code, workshop)
        return Response({
            "material_code": material_code,
            "lines": [{
                "warehouse_id": l.warehouse_id,
                "warehouse_code": l.warehouse_code,
                "warehouse_name": l.warehouse_name,
                "zone": l.zone,
                "quantity": float(l.quantity),
                "is_local": l.is_local,
                "captured_at": l.captured_at.isoformat() if l.captured_at else None,
                "stale": l.stale,
            } for l in lines],
            "total": float(sum(l.quantity for l in lines)),
            "warnings": warnings,
        })

    # ---------- 发起申请（自动拆单） ----------
    @action(detail=False, methods=["post"])
    def issue(self, request):
        """发起一次要货申请，内部按"线边优先"拆成 1~N 条调度单。

        入参：{material_code, qty, workshop, source_no, source_type, biz_type,
               material_name, unit}
        出参里 `shortage > 0` 表示料不够 —— 前端要显式提示，
        不能只显示"申请成功"（那会让车间以为料齐了）。
        """
        data = request.data or {}
        material_code = (data.get("material_code") or "").strip()
        if not material_code:
            raise ValidationError({"material_code": "请提供物料编码"})
        qty = _dec(data.get("qty"))

        try:
            res = mds_service.create_issue_request(
                source_no=data.get("source_no") or "",
                material_code=material_code,
                qty=qty,
                workshop=data.get("workshop") or "",
                material_name=data.get("material_name") or "",
                unit=data.get("unit") or "",
                source_type=data.get("source_type") or SourceType.MANUAL,
                biz_type=data.get("biz_type") or BizType.ISSUE,
            )
        except mds_service.DispatchError as e:
            raise ValidationError({"detail": str(e)})

        # 有就自动提交：本地仓提交即执行，外部仓进入"已提交待回执"。
        # 为什么默认提交：不提交的话这批单停在 PENDING，用户以为没生效。
        # 需要人工确认的场景可以传 auto_submit=false。
        submitted = []
        if str(data.get("auto_submit", "true")).lower() != "false":
            try:
                submitted = mds_service.submit_request(res["request_no"])
            except mds_service.DispatchError as e:
                raise ValidationError({"detail": f"申请已生成，部分调度未执行：{e} 请在物料搬运中核对。"})

        ser = MaterialDispatchSerializer(
            submitted or res["dispatches"], many=True)
        return Response({
            "request_no": res["request_no"],
            "dispatches": ser.data,
            "shortage": float(res["shortage"]),
            "warnings": res["warnings"],
            "message": (f"已生成 {len(res['dispatches'])} 条调度单"
                        + (f"，缺料 {float(res['shortage'])}" 
                           if res["shortage"] else "")),
        }, status=201)

    # ---------- 提交单条 ----------
    @action(detail=True, methods=["post"])
    def submit(self, request, pk=None):
        """提交调度单（向外部 WMS 发起执行）。

        为什么要显式接 StockShortage
        ----------------------------
        提交领料单时服务层会扣库存，不够就抛 `StockShortage`。这个异常
        如果不接，会一路冒到中间件变成 **500「服务器内部错误」** ——
        用户看到的是"请联系管理员"，实际原因只是"这个料的可用量为 0"，
        是**用户自己能看懂并且能处置**的业务提示（改数量 / 换批次 / 补料）。

        `om/views.py` 的发货路径早就接了这个异常，这里是漏掉的同一个。
        同一个异常在两条路径上表现不同（一个 400 人话、一个 500），
        排查时极难相信它们是同一类问题。
        """
        from wms.services import StockShortage

        dispatch = self.get_object()
        try:
            mds_service.submit(dispatch)
        except StockShortage as e:
            return Response({"detail": str(e)}, status=400)
        except mds_service.DispatchError as e:
            raise ValidationError({"detail": str(e)})
        dispatch.refresh_from_db()
        return Response(MaterialDispatchSerializer(dispatch).data)

    # ---------- 接回执 ----------
    @action(detail=True, methods=["post"])
    def receipt(self, request, pk=None):
        """外部 WMS 回执：{executed_qty, wms_doc_no, fail_reason}"""
        dispatch = self.get_object()
        data = request.data or {}
        try:
            mds_service.apply_receipt(
                dispatch,
                executed_qty=_dec(data.get("executed_qty", 0), "执行数量"),
                wms_doc_no=data.get("wms_doc_no") or "",
                fail_reason=data.get("fail_reason") or "",
            )
        except mds_service.DispatchError as e:
            raise ValidationError({"detail": str(e)})
        dispatch.refresh_from_db()
        return Response(MaterialDispatchSerializer(dispatch).data)


class StockSnapshotViewSet(viewsets.ReadOnlyModelViewSet):
    """外部仓库存快照（只读）。

    它存在的意义只有一个：外部 WMS 查不通时，页面还能显示"上次看到多少"
    并带上快照时间。**不提供任何写接口** —— 能写就等于第二份库存真值。
    """

    serializer_class = StockSnapshotSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        qs = StockSnapshot.objects.select_related("warehouse")
        mc = self.request.query_params.get("material_code", "")
        if mc:
            qs = qs.filter(material_code=mc)
        wh = self.request.query_params.get("warehouse", "")
        if wh:
            qs = qs.filter(warehouse_id=wh)
        return qs.order_by("warehouse", "material_code")


class MaterialIssueViewSet(viewsets.ReadOnlyModelViewSet):
    """生产投料单（material issue note）：查询 + 生成 + 领料。

    为什么基础 CRUD 只有"读"：应投量是 BOM × 计划量算出来的，
    开放 POST/PATCH 就等于允许手改一张与 BOM 脱钩的领料依据 ——
    而它不会报错，只会让库存与 BOM 长期对不上。
    写入只有两个动作：`generate`（按 BOM 生成）与 `issue`（真扣库存）。
    """

    serializer_class = MaterialIssueSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        qs = (scoped(MaterialIssue, "workshop")
              .select_related()
              .prefetch_related("lines", "lines__operation"))
        p = self.request.query_params
        for key in ("status", "workshop"):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{key: val})
        for key in ("dispatch_no", "work_order_no"):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{f"{key}__icontains": val})
        kw = (p.get("kw") or "").strip()
        if kw:
            qs = qs.filter(Q(issue_no__icontains=kw)
                           | Q(dispatch_no__icontains=kw)
                           | Q(work_order_no__icontains=kw))
        return qs.order_by("-created_at")

    @action(detail=True, methods=["post"])
    def issue(self, request, pk=None):
        """按投料单领料：逐行把「应投 − 已领」扣库存。

        库存不足的行**不阻断整单**（现场就是这样：缺一个料不该让其余的也领不出来），
        缺口放在返回体的 `short` 里，前端提示"部分料未领到"。
        """
        issue = self.get_object()
        try:
            issue, rows, short = mds_service.issue_stock(
                issue, actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        data = self.get_serializer(issue).data
        data["issued_rows"] = rows
        data["short"] = short
        data["message"] = (
            f"已领 {len(rows)} 行" + (f"；{len(short)} 行未领到" if short else ""))
        return Response(data)

    @action(detail=True, methods=["post"])
    def rebuild(self, request, pk=None):
        try:
            issue = mds_service.rebuild_unissued_issue(self.get_object(), actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(issue).data)

    @action(detail=False, methods=["post"], url_path="generate")
    def generate(self, request):
        """手动按派工单生成投料单（开工时会自动生成；这里是补做入口）。

        body: {"dispatch_no": "DP-xxx"} —— 用单号而不是 id：
        现场手里拿的是单子，且 mes 与 mds 之间不建外键（会成环）。
        """
        from mes.models import DispatchList

        no = (request.data.get("dispatch_no") or "").strip()
        if not no:
            return Response({"detail": "请填写派工单号"}, status=400)
        dispatch = scoped(DispatchList, "workshop").filter(dispatch_no=no).first()
        if dispatch is None:
            return Response({"detail": f"找不到派工单「{no}」"}, status=404)
        try:
            issue, created = mds_service.generate_issue_for_dispatch(
                dispatch, actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        data = self.get_serializer(issue).data
        data["created"] = created
        data["message"] = ("已生成投料单 " + issue.issue_no) if created \
            else (issue.issue_no + " 已存在，未重复生成")
        return Response(data)


# ==================== 搬运任务（MHS，2026-11-18）====================

class MaterialMoveTaskViewSet(viewsets.ModelViewSet):
    """搬运任务：列表/详情只读 + 五个动作（释放/派单/开始/送达/确认/取消）。

    ## 为什么不让 PATCH status
    状态只能由动作推进。开放 PATCH 就等于允许把草稿直接改成"已确认"，
    而料没动过 —— 这种"看起来做完了"比报错难查得多。
    与调度单（MaterialDispatchViewSet）同一取舍。
    """

    serializer_class = MaterialMoveTaskSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]
    http_method_names = ["get", "post", "head", "options"]

    def create(self, request, *args, **kwargs):
        """新建搬运任务。

        ## 为什么重写 create 而不是用 ModelSerializer.create
        建任务不只是"插一行"：要按物料默认仓库解出目的地与接单 WMS、
        要支持多物料混装（子表）、要在缺配置时报人能看懂的错误。
        这些都走 `move_service.create_move_task`，让"建任务"只有一条路径。

        ## 多物料怎么传
        `lines`（数组）优先；否则按 `material_code/batch_no/qty/unit` 建单行；
        再否则解析 `lines_text`（一行一条，逗号分隔：物料,批次,数量,单位）。
        三种都给会以 `lines` 为准 —— 明确优于隐含。
        """
        from mds.move_service import MoveTaskError, create_move_task
        from wms.models import Location

        d = request.data or {}
        from_code = (d.get("from_location_code") or "").strip()
        if not from_code:
            return Response({"detail": "请填写起点库位编码"}, status=400)
        loc = Location.objects.filter(code=from_code).first()
        if loc is None:
            return Response({"detail": f"起点库位 {from_code} 不存在"}, status=400)

        rows = d.get("lines")
        if not rows:
            text = (d.get("lines_text") or "").strip()
            if text:
                rows = []
                for lineno, raw in enumerate(text.splitlines(), 1):
                    raw = raw.strip()
                    if not raw:
                        continue
                    parts = [x.strip() for x in raw.replace("，", ",").split(",")]
                    if len(parts) < 3:
                        return Response(
                            {"detail": f"第 {lineno} 行格式不对，应为：物料编码,批次号,数量,单位"},
                            status=400)
                    rows.append({
                        "material_code": parts[0],
                        "batch_no": parts[1],
                        "qty": parts[2],
                        "unit": parts[3] if len(parts) > 3 else "",
                        "label_no": parts[4] if len(parts) > 4 else "",
                    })
            elif d.get("material_code"):
                rows = [{
                    "material_code": d.get("material_code"),
                    "batch_no": d.get("batch_no", ""),
                    "qty": d.get("qty") or 0,
                    "unit": d.get("unit", ""),
                    "label_no": d.get("label_no", ""),
                }]
        if not rows:
            return Response({"detail": "至少填一种物料（或粘贴物料行）"}, status=400)

        # 批次必填：搬运是谱系链的一环，没批次就断链（见 material_genealogy_analysis.md）
        for i, r in enumerate(rows, 1):
            if not (r.get("batch_no") or "").strip():
                return Response({"detail": f"第 {i} 行没有批次号 —— 搬运必须记批次，否则追溯断链"},
                                status=400)

        # 表单传的是字符串（"2026-11-18 17:00"），直接赋给 DateTimeField 会写坏；
        # 解析失败就报错而不是静默丢掉 —— 承诺时间是准时率的分母基准。
        promised = d.get("promised_at") or None
        if promised:
            from datetime import datetime
            from django.utils import timezone as _tz
            if isinstance(promised, str):
                raw = promised.strip().replace("/", "-")
                parsed = None
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                    try:
                        parsed = datetime.strptime(raw, fmt)
                        break
                    except ValueError:
                        continue
                if parsed is None:
                    try:
                        parsed = datetime.fromisoformat(raw)
                    except ValueError:
                        return Response(
                            {"detail": "承诺送达时间格式不对，应为 2026-11-18 17:00"},
                            status=400)
                promised = _tz.make_aware(parsed) if _tz.is_naive(parsed) else parsed

        try:
            task = create_move_task(
                direction=d.get("direction") or "inbound",
                from_location=loc,
                executor_type=d.get("executor_type") or "manual_forklift",
                lines=rows,
                material_code=d.get("material_code") or rows[0]["material_code"],
                from_ref_type=d.get("from_ref_type", ""),
                from_ref_no=d.get("from_ref_no", ""),
                carrier_code=d.get("carrier_code", ""),
                promised_at=promised,
                actor=request.user.username,
            )
        except MoveTaskError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(task).data, status=201)

    def get_queryset(self):
        qs = MaterialMoveTask.objects.select_related(
            "from_location", "to_location").prefetch_related("lines")
        p = self.request.query_params
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("direction"):
            qs = qs.filter(direction=p["direction"])
        if p.get("executor_type"):
            qs = qs.filter(executor_type=p["executor_type"])
        if p.get("is_auto") in ("1", "true", "True"):
            qs = qs.filter(executor_type__startswith="auto_")
        if p.get("is_manual") in ("1", "true", "True"):
            qs = qs.filter(executor_type__startswith="manual_")
        if p.get("carrier"):
            qs = qs.filter(carrier_code=p["carrier"])
        if p.get("kw"):
            kw = p["kw"].strip()
            qs = qs.filter(Q(task_no__icontains=kw) | Q(from_ref_no__icontains=kw)
                           | Q(carrier_code__icontains=kw))
        return qs.order_by("-created_at")

    # ---------- 动作 ----------
    def _do(self, request, fn, *args, **kwargs):
        from mds.move_service import MoveTaskError
        task = self.get_object()
        try:
            fn(task, *args, **kwargs)
        except MoveTaskError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(task).data)

    @action(detail=True, methods=["post"])
    def release(self, request, pk=None):
        from mds.move_service import release_task
        return self._do(request, release_task)

    # ⚠ 方法名不能叫 dispatch —— 那是 DRF ViewSet 的入口方法，覆盖后
    # 请求不会经过 request 包装，self.request 变成 WSGIRequest 且没有
    # query_params，表现为列表页 500。用 url_path 保持外部路径不变。
    @action(detail=True, methods=["post"], url_path="dispatch")
    def do_dispatch(self, request, pk=None):
        from mds.move_service import dispatch_task
        return self._do(request, dispatch_task, actor=request.user.username)

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        from mds.move_service import start_task
        return self._do(request, start_task)

    @action(detail=True, methods=["post"])
    def arrive(self, request, pk=None):
        from mds.move_service import arrive_task
        wh = (request.data or {}).get("actual_warehouse_code", "")
        return self._do(request, arrive_task, actual_warehouse_code=wh)

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        """确认收货。mode 默认 pda_scan；纸质补录必须是显式传入的 paper_fallback。"""
        from mds.move_service import confirm_task
        data = request.data or {}
        mode = data.get("mode") or "pda_scan"
        if mode not in ("pda_scan", "tablet", "paper_fallback"):
            return Response({"detail": "mode 只能是 pda_scan / tablet / paper_fallback"},
                            status=400)
        return self._do(request, confirm_task, mode=mode,
                        by=data.get("by") or request.user.username,
                        actual_warehouse_code=data.get("actual_warehouse_code", ""))

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        from mds.move_service import cancel_task
        reason = (request.data or {}).get("reason", "")
        return self._do(request, cancel_task, reason=reason)

    @action(detail=False, methods=["get"])
    def lookup(self, request):
        """扫到的码 → 待处理的搬运任务（PDA 扫码确认用）。

        一个码可能对应三种东西，按优先级匹配：
          1. 任务号（MOVE-*）    —— 直接定位
          2. 标签号（label_no）  —— 多料混装时每个物料一张标签
          3. 批次号（batch_no）  —— 叉车工手里通常只有标签/批次
        只返回**待确认/在途**的任务：已确认的任务再扫到不该弹出来，
        现场会以为"白扫了"。

        `:returns:` 命中多条时全部返回，由页面让人选 ——
        一个批次可能同时在两条任务上（分两次领），自动选第一条会搬错。
        """
        code = (request.query_params.get("code") or "").strip()
        if not code:
            return Response({"detail": "缺少 code"}, status=400)

        open_states = ["assigned", "moving", "arrived"]
        qs = MaterialMoveTask.objects.filter(status__in=open_states)

        hit = qs.filter(task_no=code)
        via = "task_no"
        if not hit.exists():
            hit = qs.filter(lines__label_no=code).distinct()
            via = "label_no"
        if not hit.exists():
            hit = qs.filter(lines__batch_no=code).distinct()
            via = "batch_no"
        if not hit.exists():
            return Response({
                "matches": [], "via": "",
                "message": "没有找到与这个码对应的待处理任务 —— "
                           "可能已确认，或码属于别的工序",
            })

        return Response({
            "via": via,
            "matches": self.get_serializer(hit.order_by("-created_at"), many=True).data,
        })

    @action(detail=False, methods=["get"])
    def summary(self, request):
        """待办计数（菜单徽标 / 作业台置顶用）。"""
        from django.db.models import Count
        rows = MaterialMoveTask.objects.values("status").annotate(n=Count("id"))
        by = {r["status"]: r["n"] for r in rows}
        pending = sum(by.get(k, 0) for k in ("released", "assigned", "moving"))
        return Response({"pending": pending, "by_status": by})
