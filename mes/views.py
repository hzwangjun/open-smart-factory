"""MES API：生产工单 / 报工 / 质检。"""

# Decimal 提到模块级：待检清单接口的 _plain() 要在模块作用域判断
# "这个值是不是 Decimal"。局部 import 只在那一个函数里可见，模块级函数用不到
# —— 那会变成运行到那一行才 NameError（500），静态检查也看不出来。
import datetime
import logging
from collections import Counter, defaultdict
from decimal import Decimal

from django.db import DatabaseError, transaction
# Exists / OuterRef / Subquery：用来在一条 SQL 里判断"这张工单有没有对应的入库流水"，
# 避免在列表里逐行查库造成 N+1（工单多了会明显变慢）。
from django.db.models import (Count, DecimalField, Exists, F, IntegerField,
                              OuterRef, Q, Subquery, Sum, Value)
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
# timezone：排产的 base_time / applied_at 要用本地时区（与计划时间同基准）
from django.utils import timezone

from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.models import today
from common.scope import scoped, visible_workshops
from common.search import apply_search
from mdm.models import ProcessStep
from mes.scoping import visible_work_orders, work_orders_of_workshop, scope_by_work_order
from mes.models import (DispatchList, DispatchStatus, IllegalTransition,
                        InspectionMode, QualityRecord, ReportRecord,
                        ScheduleMode, WoStatus, WorkOrder)
from wms.models import MovementType, StockMovement
from wms.serializers import StockMovementSerializer
from mes.serializers import (DispatchClaimIn, DispatchCreatedSerializer,
                             DispatchIn, DispatchListSerializer,
                             QualityRecordSerializer, ReportIn,
                             TocRopeWarningSerializer,
                             ReportRecordSerializer, WoActionIn,
                             WorkOrderSerializer, receipt_qty_subquery, receipt_movements_subquery,
                             receipt_scope_complete_expression, pending_receipts)

from .handlers import receive_for_work_order, resolve_work_order_workshop
from .services import WorkOrderService

logger = logging.getLogger(__name__)


def _receipt_exists(work_order):
    """该工单是否已经产生过完工入库流水（子查询条件，供过滤/标注复用）"""
    return receipt_movements_subquery()


# ==================== 本页可搜字段（搜索框到底去查哪几列） ====================
# 形状：key（前端高级筛选可回传的 kw_field）→ (ORM 路径, 中文名)。
# 2026-10-25 起界面上**没有字段下拉**了，这份白名单的唯一作用就是：
#   "用户在搜索框里输入内容时，到底去哪些列找"。
# 所以它的判据是「列表上看得见 + 用户会记 + 是文本列」，
# 而不是"越少越好"—— 少一个字段，就会出现"明明有这条却搜不到"。
#
# ⚠ 只放 CharField/TextField 或 FK 的 __name/__code。
#   DecimalField/IntegerField（计划产量、完工数这类）**不放**：
#   icontains 在数字列上要么直接报错、要么行为反直觉（"50" 命中 "500"）。
# ⚠ 「车间」没有放进来：工单表上**已经没有** workshop 字段（车间在派工单上），
#   而派工单上的 workshop 存的是代码（bag/flexo）而不是界面上的"制袋车间" ——
#   按中文名搜不到、按代码搜没人知道。车间筛选继续由工具栏那个下拉负责。
def _workshop_q(needle, exact):
    """「车间」的搜索条件：把界面上的中文翻成代码再查。

    为什么不能写成 `("workshop", "车间")` 这种普通路径：
    DispatchList.workshop 存的是代码（`bag` / `flexo`），界面上显示的是
    「制袋车间 / 柔印车间」。`workshop__icontains="制袋"` 永远是 0 条 ——
    一个"选得到却搜不到"的字段，比没有这个字段更糟。
    所以这里做一次**值映射**：中文名命中就转成对应代码去 `__in`，
    输入代码本身（`bag`）也照常命中。
    """
    from common.enums import Workshop

    hit = []
    needle_l = needle.lower()
    for code, label in Workshop.choices:
        if exact:
            if needle in (code, label):
                hit.append(code)
        elif needle_l in label.lower() or needle_l in code.lower():
            hit.append(code)
    # 没命中任何车间 → 返回一个恒假条件（空 IN）。
    # 不能返回空 Q()：空 Q 在 OR 里等于"不过滤"，整页都会命中。
    return Q(pk__in=[]) if not hit else Q(workshop__in=hit)


WORKORDER_SEARCH_FIELDS = {
    "wo_no": ("wo_no", "工单号"),
    # 工单上**没有** source_no 字段：上游单据号就存在 sales_order 外键上，
    # 这里用 FK 路径取它的 order_no（标签按业务口径叫「源单据号」）。
    "source_no": ("sales_order__order_no", "源单据号"),
    "product": ("product__name", "产品名称"),
    # 产品编码：**先有列，再有这一行**（2026-10-26 用户要求加工序列）。
    #
    # 上一轮我把它从白名单里删掉了，因为当时列表上没有这一列 ——
    # 用户搜「006」命中 `P-LJ-006` 却看不见 006，只能判定"搜索坏了"。
    # 但删字段是"用砍功能来对齐口径"，正确做法是**把它显示出来**：
    # 计划员手里拿的是物料编码，按编码搜工单是常态操作。
    # 现在 app.js 的工单 cols 里加了「产品编码」列，这一行才成立。
    #
    # 判据（对全站白名单都成立，见 common/search.py 模块头）：
    #   **白名单里的每一列，都必须能在列表上看见。**
    #   加这一行之前，先确认列在；删列时，必须同时删这一行。
    "product_code": ("product__code", "产品编码"),
    "team": ("team", "班组"),
    # ⚠ **不许**把 `product__code`（产品编码）加回来（2026-10-26 用户报的 bug）。
    #
    # 事故形状：用户搜「006」，结果里混进 3 张工单号跟 006 毫无关系的单子。
    # 逐列核对后真相是：那 3 张的**产品编码**是 `P-LJ-006`，命中的是隐藏列。
    # 而列表的「产品」列只渲染 `product_name`（连卷保鲜袋…），
    # **编码在界面上任何地方都看不见** —— 用户无法从结果里推断"为什么它在"，
    # 只能判定"搜索坏了"。
    #
    # 判据（对全站所有白名单都成立，见 common/search.py 模块头）：
    #   **白名单里的每一列，都必须能在列表上看见。**
    #   看不见的列参与了匹配，就等于系统在悄悄改搜索口径 ——
    #   命中不可解释，比搜不到更糟。
    # 要按产品编码搜工单：先把编码显示出来（加列），或者走产品档案页反查。
    # ⚠ 工单页**没有**「车间」可搜，两条原因都写在这里免得下次又被要求加：
    #   ① WorkOrder 表没有 workshop 字段（车间在派工单上）；
    #   ② 若改走 dispatches__workshop，一张跨车间的工单会因 JOIN 命中多行而
    #      在列表里重复出现，而本模块的契约是"只过滤、不加 distinct"。
    #   车间筛选仍然由工具栏那个下拉负责（它按代码精确过滤，不会重复）。
}
DISPATCH_SEARCH_FIELDS = {
    "dispatch_no": ("dispatch_no", "派工单号"),
    "wo_no": ("work_order__wo_no", "工单号"),
    "machine": ("machine__code", "机台编码"),
    "workshop": (_workshop_q, "车间"),
    "operator": ("operator_name", "操作工"),
}


class WorkOrderViewSet(viewsets.ModelViewSet):
    """生产工单 CRUD + 状态机动作 + 报工"""
    serializer_class = WorkOrderSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def update(self, request, *args, **kwargs):
        # 仅计划数量变更参与工单行锁：派工创建在同一行加锁后检查上限。
        # 再由父类重取并校验，避免验证发生在取锁前的旧快照上。
        if "plan_qty" not in request.data:
            return super().update(request, *args, **kwargs)
        with transaction.atomic():
            visible = self.get_object()
            WorkOrder.objects.select_for_update().get(pk=visible.pk)
            return super().update(request, *args, **kwargs)

    def perform_destroy(self, instance):
        """删工单前先看"删除链末端有没有碰到事实记录"（A1）。

        为什么不能只靠 PROTECT：
        on_delete 已全部改成 PROTECT，直接 delete() 会抛 ProtectedError → 500，
        用户看到"服务器内部错误"，完全不知道自己该做什么 —— 而真实原因
        可能只是"这张单报过一次工"。

        为什么判据是"链末端"而不是"这条 FK 是什么关系"：
        ProcessStep.route 自己是"属于"关系（CASCADE 语义没错），但链末端
        撞到了 DispatchList.step —— 看 FK 性质会漏，看链末端不会。
        """
        from django.db.models import ProtectedError

        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError({
                "detail": "该工单已产生派工单 / 报工记录 / 质检记录，不能删除。"
                          "只有从未开工、没有任何下游记录的单才可以删；"
                          "已有记录请走「作废」而不是删除。"
            })

    def get_queryset(self):
        # 车间过滤统一走 common.scope.scoped()（含"workshop='' 全厂可见"规则 R0）
        # 工单没有 workshop 字段了：可见性走 Exists 子查询
        # （"有没有我可见车间的派工单"），详见 mes/scoping.py 的文件头。
        qs = (visible_work_orders()
              .select_related("sales_order", "product", "route")
              .prefetch_related("dispatches"))
        st = self.request.query_params.get("status", "")
        ws = self.request.query_params.get("workshop", "")
        # 按机台筛选：给「机台 → 查看它身上的工单」用。
        # 不传就不过滤，与既有的 kw/status/workshop 同风格（空值忽略）。
        machine = self.request.query_params.get("machine", "")
        unreceived = self.request.query_params.get("unreceived", "")
        # 关键词搜索走 common.search：不指定字段 = 原来的"搜工单号"+ 主键精确命中；
        # 指定 kw_field（工单号 / ID）则只搜那一个字段。字段表见 WORKORDER_SEARCH_FIELDS。
        qs, _ = apply_search(qs, self.request, WORKORDER_SEARCH_FIELDS)
        if st:
            qs = qs.filter(status=st)
        if ws:
            # 车间筛选也走派工单（工单没有车间字段）
            qs = work_orders_of_workshop(ws, qs)
        if machine:
            # 机台在派工单上：一张工单有多张派工时用 distinct 去重
            # （这里只用于列表，后续没有聚合，distinct 是安全的）
            qs = qs.filter(dispatches__machine_id=machine).distinct()
        qs = qs.annotate(receipt_scope_complete=receipt_scope_complete_expression())
        # 待入库清单：已完工但还没入成品仓的工单
        if unreceived == "1":
            qs = pending_receipts(qs)
        # 预先标注 received / received_qty，避免在序列化时每条工单再查一次库（N+1）
        # received_qty 用 Subquery 而不是 .movements.all() 的循环 —— 原因见
        # mes/serializers.py 里 receipt_qty_subquery() 的注释
        #
        # dispatch_count：工单列表要显示「派工 N 张」。
        # 前端父行如果不带这个数，就得**对每行各发一次**
        # `GET /work-orders/{id}/dispatches/` 才知道要不要渲染"展开"按钮 ——
        # 20 行就是 20 个请求（前端实测 2.3 秒）。用 annotate 一次查询算完。
        # 这是列表页最常见的 N+1 形态：不是"循环里查数据库"，而是
        # "循环里发 HTTP"，它躲过了所有后端查询计数检查。
        # 「已派单量」只统计**计入工单产出的那些派工单**：最后一道工序 +
        # 没挂工序的历史派工。不能把所有派工单的 plan_qty 求和 ——
        # 自动派工给每道工序都派整批（制布 322 / 凹印 322 / 制袋 322），
        # 求和 = 966，而计划只有 322，于是"剩余派单量 = -644"，
        # 每张多工序工单都显示成超派（实测 21 张全中），这个指标就废了。
        #
        # 口径必须与 WorkOrderService.report_progress 里的 counts_for_wo 一致：
        # 那边"只有最后一道工序报的算工单产出"，这边"只有最后一道工序派的算已派"。
        # 两边不一致会出现同一行上"已派 966 / 完工 322"这种自相矛盾。
        #
        # 嵌套 Subquery 换来的是一次查询算完。
        # ⚠ OuterRef 要写 work_order__route_id 而不是 route_id：
        # 这个子查询嵌在 DispatchList 的 filter 里，不跨一层就会去
        # DispatchList 上找 route_id（它没有这个字段），
        # 报 "Cannot resolve keyword 'route_id' into field"。
        _last_step = (ProcessStep.objects
                      .filter(route=OuterRef("work_order__route_id"))
                      .order_by("-seq").values("pk")[:1])
        return (qs.annotate(received=Exists(_receipt_exists(WorkOrder)),
                            received_qty=receipt_qty_subquery(),
                            dispatch_count=Count("dispatches", distinct=True),
                            # 已派计划量之和（派工状态用）。走 Subquery 而不是
                            # Sum("dispatches__plan_qty")：上面已经有 Count 了，
                            # 同一个 join 上再挂 Sum 在多 join 场景下会互相放大
                            # （Count(distinct) 挡住了一半，Sum 挡不住）——
                            # 独立子查询永远只按"这张工单的派工单"求和，不会翻倍。
                            dispatched_qty=Coalesce(
                                Subquery(
                                    DispatchList.objects
                                    .filter(Q(work_order=OuterRef("pk")) & (
                                        Q(step__isnull=True)
                                        | Q(step_id=Coalesce(
                                            F("work_order__frozen_terminal_step_id"),
                                            Subquery(_last_step, output_field=IntegerField()),
                                            output_field=IntegerField()))))
                                    .values("work_order")
                                    .annotate(s=Sum("plan_qty"))
                                    .values("s")[:1],
                                    output_field=DecimalField(max_digits=14, decimal_places=2)),
                                Value(0),
                                output_field=DecimalField(max_digits=14, decimal_places=2)),
                            # 没挂工序 = 工艺重配前的历史派工（见序列化器注释）
                            legacy_dispatch_count=Count(
                                "dispatches",
                                filter=Q(dispatches__step__isnull=True),
                                distinct=True),
                            # AUTO 角标（2026-10-19）：这张工单有没有派工单的
                            # 计划来自自动排产。用 Exists 子查询而不是
                            # `dispatches.filter(...).exists()` 按行判断 ——
                            # 后者 20 行就是 20 条 SQL（本项目反复消除的 N+1）。
                            # Exists 只判断"有没有"，不参与聚合，不会被 Count
                            # 的多 join 放大问题影响。
                            has_auto_dispatch=Exists(
                                DispatchList.objects.filter(
                                    work_order=OuterRef("pk"),
                                    schedule_run__isnull=False)),
                            # 有没有派工单（不区分来源）。与上面那个一起决定
                            # 「排产方式」的三种结论：有算法排的→自动；
                            # 只有手工派的→人工；一张都没有→未排产。
                            # 用 Exists 同理由：一次查询带出，不按行查库。
                            has_dispatch=Exists(
                                DispatchList.objects.filter(
                                    work_order=OuterRef("pk"))))
                .order_by("-plan_start", "-id"))

    def perform_create(self, serializer):
        from om.material_planning import generate_for_work_order
        with transaction.atomic():
            wo = serializer.save(wo_no=WorkOrder.next_no(),
                                 created_by=self.request.user)
            if wo.production_plan_id:
                from mdm.production_plan import freeze_for_work_order
                try:
                    freeze_for_work_order(wo, wo.production_plan_id)
                except ValueError as exc:
                    raise ValidationError({'production_plan': str(exc)})
            generate_for_work_order(wo)

    # ---------- 状态机动作 ----------
    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        """开始生产"""
        wo = self.get_object()
        try:
            with transaction.atomic():
                WorkOrder.objects.select_for_update().get(pk=wo.pk)
                wo = self.get_object()
                wo.release()
                wo.save()
        except IllegalTransition as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(wo).data)

    @action(detail=True, methods=["get"])
    def qr(self, request, pk=None):
        """工单二维码（2026-10-26）：返回 SVG + 只读扫码页链接。

        内容只放"这是哪张单、订单号、产品、进度、派工与入库概况"，
        **不放成本/客户联系方式** —— 这张纸会贴在车间，谁都能扫。
        """
        from django.urls import reverse

        from . import scan

        wo = self.get_object()
        token = scan.object_token("wo", wo.pk)
        url = request.build_absolute_uri(reverse("scan-object", args=[token]))
        return Response({
            "kind": "wo", "no": wo.wo_no, "url": url,
            "svg": scan.qr_svg(url),
            "expires_at": scan.expires_at().isoformat(),
        })

    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        wo = self.get_object()
        payload = WoActionIn(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            with transaction.atomic():
                WorkOrder.objects.select_for_update().get(pk=wo.pk)
                wo = self.get_object()
                wo.pause(payload.validated_data.get("reason", ""))
                wo.save()
        except IllegalTransition as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(wo).data)

    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        wo = self.get_object()
        try:
            with transaction.atomic():
                WorkOrder.objects.select_for_update().get(pk=wo.pk)
                wo = self.get_object()
                wo.resume()
                wo.save()
        except IllegalTransition as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(wo).data)

    @action(detail=True, methods=["post"])
    def finish(self, request, pk=None):
        wo = self.get_object()
        try:
            with transaction.atomic():
                WorkOrder.objects.select_for_update().get(pk=wo.pk)
                wo = self.get_object()
                wo.finish()
                wo.save()
        except IllegalTransition as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(wo).data)

    # ---------- 报工 ----------
    @action(detail=True, methods=["post"])
    def report(self, request, pk=None):
        """工序报工：累加数量，达标自动完工，落报工流水，完工后自动入成品仓。

        这里只做「收参数 + 翻异常」，锁行、状态机、流水、入库都在
        mes/services.py 的 WorkOrderService 里 —— 规则只有一处实现。
        """
        if not request.user.has_perm("mes.change_workorder"):
            return Response({"detail": "没有报工权限。"}, status=403)
        wo = self.get_object()
        payload = ReportIn(data=request.data)
        payload.is_valid(raise_exception=True)
        d = payload.validated_data
        try:
            updated = WorkOrderService.report_progress(
                wo_id=wo.pk, qty=d["qty"], good=d.get("good_qty"),
                scrap=d.get("scrap_qty") or 0, operator=d.get("operator", ""),
                seq=d.get("seq"), step_name=d.get("step_name", ""),
                remark=d.get("remark", ""), actor=request.user.username,
                dispatch_id=d.get("dispatch_id"), quality_batch_id=d.get("quality_batch_id"),
                # 报工单位：不传就是空串（读的时候回落到产品单位）
                unit=d.get("unit", ""))
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        except IllegalTransition as e:
            # 工单已完工还来报工：以前这里没捕获，直接 500，用户只看到一个堆栈页
            return Response({"detail": str(e)}, status=400)
        wo.refresh_from_db()
        data = self.get_serializer(wo).data
        # 报工成功 ≠ 库存动了。工序完工那一刻会去倒扣料耗 / 建入库单，
        # 那一步失败**不会**让报工失败（业务允许，见 services.py ③-b），
        # 但原来连提都不提 —— 接口 200、页面显示成功、库存没动、日志干净，
        # 用户只能自己发现数不对（mes/tests_backflush_visibility.py 钉住这条）。
        #
        # 两个附加键，**不动既有键**（前端旧代码不受影响）：
        #   · backflush: {ok, reason, step, dispatch_no}
        #       ok=False → 本次报工已完成，但**扣料未执行**：<reason>
        #       只在这一步真的走到过（派工单完工那一刻）才出现
        #   · output: {ok, reason, step, dispatch_no}
        #       只有产出真的没做成（没库位/没配产出物/转库失败）才出现。
        #       「已生成入库单…待确认」属于正常路径，不在这里报警。
        notice = getattr(updated, "backflush_notice", None)
        if notice:
            data["backflush"] = notice
        step_output = getattr(updated, "step_output_notice", None)
        if step_output:
            data["output"] = step_output
        return Response(data)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def receive(self, request, pk=None):
        """完工补入库（幂等）。

        自动入库用的是事件/on_commit，万一没触发（比如库里没配成品库位），
        这里给仓管一个手动补做的入口。**重复点不会重复加库存**：
        已存在 ref_no=工单号 的入库流水时，直接把原流水号回给用户并说明已跳过 ——
        这里刻意不做成"报错"，因为目标状态已经达成，不是失败；
        但也**不能静默返回**，否则用户以为没生效会连点，反而绕过幂等保护。
        """
        return Response({"detail": "请通过周转标签发起入库申请。"}, status=410)

    @action(detail=True, methods=["get"])
    def reports(self, request, pk=None):
        wo = self.get_object()
        return Response(ReportRecordSerializer(wo.reports.all(), many=True).data)

    # ---------- 派工 ----------
    # ⚠ 方法名**不能叫 dispatch**：ViewSet.dispatch 是 DRF 的 HTTP 分发入口，
    #   @action 生成的同名属性会把整个 ViewSet 的分发逻辑覆盖掉
    #   （表现：连 GET 列表都会被当成"派工"动作，然后 500）。
    #   用 url_path="dispatch" 让 URL 保持 /dispatch/ 不变 —— 前端不用改。
    @action(detail=True, methods=["get"], url_path="dispatches")
    def list_dispatches(self, request, pk=None):
        """工单下的派工单列表。

        车间过滤这里其实是"双重保险"：父工单已经被 get_object()
        过滤过（车间用户根本拿不到别车间的工单），但派工单的 workshop
        可能与工单不同（跨车间流转），所以仍走 scoped(DispatchList) 过滤，
        不能因为"父对象已经过滤了"就省掉。
        """
        wo = self.get_object()
        qs = (scoped(DispatchList, "workshop")
              .filter(work_order=wo)
              .select_related("machine", "step", "work_order", "work_order__product"))
        st = request.query_params.get("status", "")
        if st:
            qs = qs.filter(status=st)
        # annotate 出报工条数，避免序列化时逐条 reports.count() 的 N+1
        from mds.models import MaterialIssue
        from mes.models import BackflushFailure, BackflushPlanLine
        qs = qs.annotate(report_count=Count("reports"),
                         has_issue=Exists(MaterialIssue.objects.filter(dispatch_no=OuterRef("dispatch_no"))),
                         has_backflush_failure=Exists(BackflushFailure.objects.filter(dispatch_id=OuterRef('pk'))),
                         has_backflush_shortage=Exists(BackflushPlanLine.objects.filter(
                             plan__dispatch_id=OuterRef('pk'), deducted_qty__lt=F('required_qty'))))
        from wms.models import InboundOrder, TransferOrder
        qs = qs.annotate(
            has_output_inbound=Exists(InboundOrder.objects.filter(source_no=OuterRef('dispatch_no'))),
            has_output_transfer=Exists(TransferOrder.objects.filter(source_no=OuterRef('dispatch_no'))),
            has_output_movement=Exists(StockMovement.objects.filter(
                ref_type='dispatch_step', ref_no=OuterRef('dispatch_no'),
                mtype__in=[MovementType.INBOUND, MovementType.TRANSFER])))
        # 必须显式排序再分页：分页要发 LIMIT/OFFSET，
        # 排序不确定时不同页可能重复或漏掉同一条数据（DRF 会告警）。
        # annotate() 之后要再 order_by，否则 Django 会丢掉 Meta.ordering。
        qs = qs.order_by("-id")
        page = self.paginate_queryset(qs)
        ser = DispatchListSerializer(page, many=True)
        return self.get_paginated_response(ser.data)

    @action(detail=True, methods=["post"], url_path="dispatch")
    def create_dispatch(self, request, pk=None):
        """批量派工：{"plans":[{step_id?, workshop, machine_id?, team?, plan_qty}]}

        规则（防超派等）全部在模型的 dispatch_from_work_order 里，
        视图只负责收参数与翻异常 —— 不在视图里写业务判断。
        """
        wo = self.get_object()
        payload = DispatchIn(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            rows = DispatchList.dispatch_from_work_order(
                work_order=wo, plans=payload.validated_data["plans"],
                actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response({
            "created": DispatchCreatedSerializer(rows, many=True).data
        }, status=201)


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def workshop_board(request):
    """车间看板：各车间的工单数与达成率

    这里原来写的是 `WorkOrderRepo(request.user).qs()` —— WorkOrderRepo
    在整个项目里**从未定义过**（common/repository.py 只有基类 Repository，
    也没有任何地方 import 过这个名字），所以这两个接口一被调用就抛
    NameError → 500。已改为直接走 common.scope.scoped()，和其他接口统一。
    """
    from django.db.models import Count, Sum

    from common.scope import visible_workshop_choices
    from mdm.models import Workshop

    out = []
    # 用 visible_workshop_choices() 而不是遍历 Workshop.choices（修复缺陷 QA-08）。
    # 原因：车间主任只能看到 flexo，却会收到 7 行（其中 6 行恒为 0），
    # 而首页 dashboard_summary 用的是 visible_workshop_choices() ——
    # 同一个账号在首页看到 1 个车间、在看板看到 7 个车间，两套口径自相矛盾，
    # 前端图表也会多出无意义的空行。既然后者是对的，这里就统一过去。
    for code, name in visible_workshop_choices(Workshop):
        qs = work_orders_of_workshop(code)
        agg = qs.aggregate(plan=Sum("plan_qty"), good=Sum("good_qty"),
                           n=Count("id"))
        plan = float(agg["plan"] or 0)
        good = float(agg["good"] or 0)
        out.append({
            "workshop": code, "workshop_display": name,
            "wo_count": agg["n"] or 0,
            "plan_qty": plan, "good_qty": good,
            "achievement_rate": round(good / plan * 100, 1) if plan else 0,
        })
    return Response({"workshops": out})


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def today_stats(request):
    """今日生产统计"""
    d = today()
    qs = visible_work_orders()
    running = qs.filter(status=WoStatus.RUNNING).count()
    done_today = qs.filter(status=WoStatus.DONE,
                           actual_end__date=d).count()
    # 报工记录自身没有 workshop 字段，走关联路径 work_order__workshop 过滤，
    # 否则车间主任能看到全厂报工汇总
    reported = (scope_by_work_order(ReportRecord)
                .filter(reported_at__date=d)
                .aggregate(qty=Sum("qty"), good=Sum("good_qty")))
    return Response({
        "running": running,
        "done_today": done_today,
        "reported_qty": float(reported["qty"] or 0),
        "reported_good": float(reported["good"] or 0),
    })


class DispatchListViewSet(viewsets.ModelViewSet):
    """派工单 CRUD + 机台动作（认领 / 开始 / 暂停 / 完工）

    单独一个 ViewSet 而不是挂在工单下，是因为机台侧的操作是
    "打开我的待办列表 → 认领 → 报工"，列表入口是**全部派工单**，
    而不是先找到工单再进子资源。
    """

    serializer_class = DispatchListSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        # 车间过滤走统一收口scoped()，含"workshop='' 全厂可见"规则 R0
        qs = (scoped(DispatchList, "workshop")
              .select_related("work_order", "work_order__product",
                              "machine", "step"))
        st = self.request.query_params.get("status", "")
        ws = self.request.query_params.get("workshop", "")
        wo_id = self.request.query_params.get("work_order", "")
        # 搜索走 common.search（工单页同一套规则）：不选字段 = 搜派工单号 + 主键精确命中
        qs, _ = apply_search(qs, self.request, DISPATCH_SEARCH_FIELDS)
        if st:
            qs = qs.filter(status=st)
        if ws:
            qs = qs.filter(workshop=ws)
        if wo_id:
            qs = qs.filter(work_order_id=wo_id)
        # annotate 出报工条数：序列化时若写 reports.count()，
        # 一页 20 条派工单就会多发 20 条 COUNT 查询，列表直接变慢
        from mds.models import MaterialIssue
        from mes.models import BackflushFailure, BackflushPlanLine
        qs = qs.annotate(report_count=Count("reports"),
                         has_issue=Exists(MaterialIssue.objects.filter(dispatch_no=OuterRef("dispatch_no"))),
                         has_backflush_failure=Exists(BackflushFailure.objects.filter(dispatch_id=OuterRef('pk'))),
                         has_backflush_shortage=Exists(BackflushPlanLine.objects.filter(
                             plan__dispatch_id=OuterRef('pk'), deducted_qty__lt=F('required_qty'))))
        # ⚠️ annotate() 之后**必须重新 order_by**：
        # Django 在 QuerySet 被 annotate（变成 GROUP BY 查询）后会丢掉 Meta.ordering，
        # 于是这个 queryset 就没有 ORDER BY 了。分页是 LIMIT/OFFSET，
        # 没有确定排序时数据库不保证两页之间不重复、不遗漏 ——
        # 现场表现就是"同一条派工单在第 1 页和第 2 页都出现"或"某条永远刷不出来"。
        # 派工单是流水号递增的，按 -id 排既稳定又符合"最新在最前"的直觉。
        #
        # TOC M2a 写回后的排序（2026-12-16）：`?ordering=toc_priority` 按
        # DispatchList.toc_priority 升序（1 = 最先做，即 /api/v1/dashboard/toc-buffer/apply/
        # 写回的 priority_rank），未写回 / 已清空（NULL）的单排最后、不混进前段建议；
        # 同序位按 -id 稳定。默认仍按 -id（不改既有列表顺序，前端要按 TOC 排时显式传参）。
        # `-toc_priority` 反向（人工手调后想先看排在后面的单）；其它值忽略回落 -id。
        ordering = self.request.query_params.get("ordering", "")
        if ordering == "toc_priority":
            return qs.order_by(F("toc_priority").asc(nulls_last=True), "-id")
        if ordering == "-toc_priority":
            return qs.order_by(F("toc_priority").desc(nulls_last=True), "-id")
        return qs.order_by("-id")

    # ---------- 机台动作 ----------
    @action(detail=True, methods=["get"], url_path="report-batches")
    def report_batches(self, request, pk=None):
        """报工只需批次标识，不暴露质检处置记录。"""
        if not (request.user.has_perm("mes.change_workorder") and
                request.user.has_perm("mes.view_dispatchlist")):
            return Response({"detail": "没有报工权限。"}, status=403)
        dispatch = get_object_or_404(scoped(DispatchList, "workshop", shared=False), pk=pk)
        from mes.models import QualityBatch
        rows = QualityBatch.objects.filter(dispatch=dispatch).order_by("-id").values("id", "batch_no", "unit")
        return Response(list(rows))

    @action(detail=True, methods=['post'], url_path='retry-backflush')
    def retry_backflush(self, request, pk=None):
        if not (request.user.has_perm('mes.change_dispatchlist') and
                request.user.has_perm('wms.add_stockmovement')):
            return Response({'detail': '没有补扣物料的权限。'}, status=403)
        from mes.handlers import retry_backflush
        dispatch = self.get_object()
        try:
            shortages = retry_backflush(dispatch.pk, request.user.username)
        except ValueError as error:
            return Response({'detail': str(error)}, status=400)
        except DatabaseError:
            import logging
            logging.getLogger(__name__).exception('派工单 %s 补扣数据库事务失败', dispatch.dispatch_no)
            return Response({'detail': '补扣未完成，请刷新后核对库存并重试。'}, status=503)
        return Response({'complete': not shortages,
                         'detail': '仍有缺料：' + '、'.join(shortages) if shortages else '物料扣减已完成。'})

    @action(detail=True, methods=['post'], url_path='retry-output')
    def retry_output(self, request, pk=None):
        return Response({'detail': '请通过周转标签发起入库申请。'}, status=410)

    def _ensure_issue(self, pk, actor):
        """开工后顺手生成投料单（幂等，失败不影响开工）。

        为什么放在开工：投料单的用途是"告诉现场要领什么"，
        生成晚于领料就没有意义。为什么失败不报错：
        开工是**状态事实**（人已经开动机器了），不该因为 BOM 没配好而回滚 ——
        与"工单完工入库失败不回滚完工"是同一条最终一致原则。
        失败返回可显示的提示，现场可在「投料单」页核对。
        """
        import logging

        logger = logging.getLogger(__name__)
        try:
            from mds.services import generate_issue_for_dispatch

            dispatch = DispatchList.objects.filter(pk=pk).first()
            if dispatch is None:
                return
            _, created = generate_issue_for_dispatch(dispatch, actor=actor)
            if created:
                logger.info("派工单 %s 开工，已生成投料单", dispatch.dispatch_no)
            return None
        except ValueError as exc:
            logger.warning("派工单 %s 开工后未生成投料单：%s", pk, exc)
            return f"已开工，但未生成投料单：{exc}"
        except Exception:                      # noqa: BLE001 - 见上面说明
            logger.exception("派工单 %s 开工时生成投料单失败（不影响开工）", pk)
            return "已开工，但投料单生成失败，请到投料单页面核对或联系管理员。"

    def _transition(self, request, pk, fn, *, requires_open_work_order=False, **kwargs):
        """四个状态机动作的公共骨架。

        为什么要抽出来：认领/开始/暂停/完工四者的流程完全一样
        （取对象 → 校验入参 → 事务内流转并保存 → 重新序列化返回），
        复制四遍的话以后改一处很容易漏掉另外三处。
        """
        obj = self.get_object()
        try:
            with transaction.atomic():
                if requires_open_work_order:
                    from mes.models import WorkOrder
                    wo = WorkOrder.objects.select_for_update().get(pk=obj.work_order_id)
                    from mes.services import work_order_report_block_reason
                    if work_order_report_block_reason(wo):
                        raise IllegalTransition("工单已完工，不能继续执行该操作。")
                fn(obj, **kwargs)
                obj.save()
                # TOC 绳 A1 提前放行留痕（规划 §3 M3）：只在 assign() 产生
                # rope_a1 结果、状态为 early_release 且 warning 非空
                # （提前量严格 > PB 的 20%）时记一条。放在这里 = 与状态流转
                # 同一事务、同一保存之后：同一次 assign 至多一条；重复 assign
                # 在 fn() 就被 IllegalTransition 拒绝（400），不会走到这里；
                # 保存失败回滚时记录也一起回滚。只记录、不拦派工。
                rope = getattr(obj, "_rope_a1_result", None)
                if (rope is not None
                        and rope.get("status") == "early_release"
                        and rope.get("warning")):
                    from django.utils.dateparse import parse_datetime

                    from mes.models import TocRopeWarning, TocRopeWarningEvent

                    actor = (request.user
                             if getattr(request.user, "is_authenticated", False)
                             else None)
                    TocRopeWarning.objects.create(
                        dispatch=obj,
                        event_type=TocRopeWarningEvent.ASSIGN,
                        # 存库里那一列的原值（带微秒），不用 ISO 字符串
                        # （_iso 截到秒会丢微秒，和 DispatchList.released_at 对不上）。
                        released_at=obj.released_at,
                        earliest_release_at=parse_datetime(
                            rope["earliest_release_at"]),
                        pb_hours=Decimal(str(rope["pb_hours"])),
                        early_hours=Decimal(str(rope["early_hours"])),
                        early_ratio_of_pb=Decimal(
                            str(rope["early_ratio_of_pb"])),
                        warning_text=rope["warning"],
                        created_by=actor,
                    )
        except IllegalTransition as e:
            # 状态流转非法是**业务错误**（用户点的按钮在当前状态下不合法），
            # 返回 400 + 中文原因，而不是 500：500 会让前端弹"系统错误"，
            # 用户完全不知道自己该先做什么（比如先把暂停的派工单恢复）。
            return Response({"detail": str(e)}, status=400)
        obj.refresh_from_db()
        data = self.get_serializer(obj).data
        # 绳 A1（首版只提示不硬拦）：confirm 派工时 assign() 把检查结果挂在实例上，
        # 这里原样带进响应；其它状态动作没有该属性，响应形状不变。
        rope = getattr(obj, "_rope_a1_result", None)
        if rope is not None:
            data["rope_a1"] = rope
        return Response(data)

    @action(detail=True, methods=["get"], url_path="rope-a1")
    def rope_a1(self, request, pk=None):
        """绳 A1 预检（只读）：这张单现在放行会不会早于「承诺交期 − PB」。

        已放行的单按实际放行时刻复核；未放行的单按当前时刻试算
        （「如果现在就确认派工」），供前端在点确认派工前显示提示。
        与 assign 响应共用同一份计算（`mes/toc_rope.py::evaluate_dispatch`），
        前端不自己算；无 PB 参数时 status=pb_missing，不编阈值。
        """
        from mes.toc_rope import evaluate_dispatch

        obj = self.get_object()
        preview = obj.released_at is None
        result = evaluate_dispatch(obj, release_at=obj.released_at or timezone.now())
        result["evaluated_on"] = "current_time_preview" if preview else "released_at"
        return Response(result)

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        """确认派工（待派工 → 已派工）。

        为什么必须补这个端点（2026-10-22 口径变更的连带影响）
        ----------------------------------------------------
        新口径下"没有机台的单只能停在「待派工」"，而 pending **唯一**合法的
        下一步就是 `assign()`。可本 ViewSet 原来只暴露
        claim / start / pause / resume / finish —— **没有 assign**：
        旧口径下建单就是 assigned，这条路从来用不到，所以缺了也没人发现。

        结果就是 pending 单在界面上是死路：
          · 改单能把机台填上（machine 在 WRITABLE_FIELDS 里）；
          · 但 status 是只读的，没有接口把它从「待派工」推到「已派工」；
          · 「开工」按钮只对 assigned 出现（claim 也只认 assigned）。
        也就是说：业务把活派到设备之后，这张单再也走不动了。
        修完口径不补这条路，等于把"退回待派工"做成了"退回死胡同"。

        机台校验在 `DispatchList.assign()` 里（无机台 → IllegalTransition），
        经 `_transition` 映射成 400 + 中文，不是 500。
        """
        return self._transition(request, pk, lambda o: o.assign(), requires_open_work_order=True)

    @action(detail=True, methods=["get"])
    def qr(self, request, pk=None):
        """派工单二维码（2026-10-26）：工单/工序/机台/进度/入库状态。"""
        from django.urls import reverse

        from . import scan

        obj = self.get_object()
        token = scan.object_token("dp", obj.pk)
        url = request.build_absolute_uri(reverse("scan-object", args=[token]))
        return Response({
            "kind": "dp", "no": obj.dispatch_no, "url": url,
            "svg": scan.qr_svg(url),
            "expires_at": scan.expires_at().isoformat(),
        })

    @action(detail=True, methods=["post"])
    def claim(self, request, pk=None):
        """机台/班组认领：assigned → running，并记实际开始时间。

        认领人兜底：客户端没填 operator_name 时用当前登录用户，
        避免"认领了但操作人为空"导致计件/绩效无法归属。
        """
        payload = DispatchClaimIn(data=request.data)
        payload.is_valid(raise_exception=True)
        who = (payload.validated_data.get("operator_name", "")
               or request.user.get_full_name()
               or request.user.username)
        resp = self._transition(request, pk, lambda o: o.claim(operator_name=who), requires_open_work_order=True)
        if resp.status_code == 200:
            resp.data['issue_warning'] = self._ensure_issue(pk, request.user.username)
        return resp

    @action(detail=True, methods=["post"])
    def start(self, request, pk=None):
        """开始执行。assigned 的单相当于"认领但不填人名"（机台自动开工）"""
        resp = self._transition(request, pk, lambda o: o.claim(), requires_open_work_order=True)
        if resp.status_code == 200:
            resp.data['issue_warning'] = self._ensure_issue(pk, request.user.username)
        return resp

    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        payload = WoActionIn(data=request.data)
        payload.is_valid(raise_exception=True)
        return self._transition(
            request, pk,
            lambda o: o.pause(payload.validated_data.get("reason", "")))

    @action(detail=True, methods=["post"], url_path="resume")
    def resume(self, request, pk=None):
        """恢复生产（暂停 → 执行中）。

        为什么必须有这个端点，而不是让 start() 兼任
        ------------------------------------------
        两者语义不同：
          - start()    = 「认领但不填人名」，只对 assigned 有意义；
          - resume()   = 「把暂停的活继续干」，只对 paused 有意义。
        用 start() 顶替 resume() 有两处不对：
          1. 语义错位——前端提示会显示"开始"而不是"恢复"；
          2. start() 调的是 claim()，而 claim() 只在 assigned 时才合法；
             模型层已把 claim / resume 的前置条件都收紧，
             让两个端点各自只做自己该做的事，而不是互相顶替。
        """
        return self._transition(request, pk, lambda o: o.resume(), requires_open_work_order=True)

    @action(detail=True, methods=["post"])
    def finish(self, request, pk=None):
        """完工收尾（未达标也能收尾，比如尾数不足计划量）。

        只对**已开工**的单有效（running / paused）。
        还在 assigned（机台没动手）会被状态机拒绝 —— 那种单该做的是取消派工，
        不是标完工，理由见 models._DISPATCH_TRANSITIONS 的注释。
        """
        response = self._transition(request, pk, lambda o: o.finish(), requires_open_work_order=True)
        if response.status_code != 200:
            return response
        from mes.handlers import receive_for_step_report
        dispatch = self.get_object()
        try:
            result = receive_for_step_report(dispatch, request.user.username, process_output=False)
            response.data['finish_processing'] = {
                'ok': result['output']['ok'] and (not result['backflush']['attempted'] or result['backflush']['ok']),
                'detail': result['err'] or '派工已完工，请按需申请入库。',
            }
        except Exception:
            import logging
            logging.getLogger(__name__).exception('派工单 %s 手动完工后处理失败', dispatch.dispatch_no)
            try:
                from mes.handlers import record_backflush_exception
                record_backflush_exception(dispatch.pk)
            except Exception:
                logging.getLogger(__name__).exception('派工单 %s 无法保存扣料待处理记录', dispatch.dispatch_no)
            response.data['finish_processing'] = {
                'ok': False, 'detail': '派工单已完工，但扣料或产出处理失败，请核对后处理。'}
        return response

    @action(detail=True, methods=["post"])
    def withdraw(self, request, pk=None):
        """撤回：把派工单从机台退回车间（回「待派工」），并冲销已报工的量。

        用户口径（2026-10-26）：撤回 = 取消，状态回到待分配；
        已开工的要先冲销报工（报工记录保留并标记，不删凭证）。

        `get_object()` 会先过数据范围校验（别的工作室撤不动本车间的单），
        业务规则全在 `services.withdraw_dispatch` 里 —— 与报工/完工同一条原则：
        状态机、冲销、入库拦截只有一处实现。
        """
        from .services import withdraw_dispatch

        payload = WoActionIn(data=request.data)
        payload.is_valid(raise_exception=True)
        obj = self.get_object()
        try:
            _, summary = withdraw_dispatch(
                obj.pk, actor=request.user.username,
                reason=payload.validated_data.get("reason", ""))
        except (IllegalTransition, ValueError) as e:
            return Response({"detail": str(e)}, status=400)
        obj.refresh_from_db()
        data = self.get_serializer(obj).data
        # 把"冲销了几条、退了多少量"带回前端：撤回是个**改账**的动作，
        # 只说"成功"用户不知道动了多少数。
        data["withdraw_summary"] = summary
        return Response(data)

    @action(detail=True, methods=["post"], url_path="change-qty")
    def change_qty(self, request, pk=None):
        """改派工单计划数量（带防超派校验）。

        为什么单独一个动作、而不是让 PATCH 直接改 plan_qty
        --------------------------------------------------
        `plan_qty` 故意不在序列化器白名单里（见 DispatchListSerializer 的注释）。
        原因是"同一工单下所有派工之和 ≤ 工单计划量"这条约束，
        一旦 PATCH 能写 plan_qty，它就形同虚设：把 30 改成 300 是一条普通
        请求，改完不报错，等到报工或入库时才以"超产"的形式炸出来 ——
        那时料已领、工已报。

        所以改数量必须有**唯一入口**：这里只做协议层（取参数、抓异常转 400），
        校验全在 `services.change_dispatch_qty` 里，脚本/批量/前端都走同一条。

        入参：`{"plan_qty": "25.00"}`
        返回：`{"ok": true, "dispatch_no": ..., "old_qty": ..., "plan_qty": ...,
                "work_order_plan": ..., "dispatched_total": ...}`（同工序派工合计）
        """
        from decimal import Decimal, InvalidOperation

        from mes.services import change_dispatch_qty

        raw = request.data.get("plan_qty")
        if raw in (None, ""):
            return Response({"detail": "缺少 plan_qty"}, status=400)
        try:
            qty = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError):
            return Response({"detail": f"计划数量格式不正确：{raw!r}"}, status=400)

        obj = self.get_object()
        try:
            old, new = change_dispatch_qty(obj, qty, actor=request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)

        wo = obj.work_order
        from django.db.models import Sum

        total = (wo.dispatches.filter(step_id=obj.step_id).aggregate(s=Sum("plan_qty"))["s"]
                 or Decimal("0"))
        # 同一个响应里的小数位必须一致：模型字段是 2 位小数（'40.00'），
        # 而 Sum() 聚合出来的 Decimal 会是 '90' —— 前端若按固定位数解析，
        # 就会一半带小数点、一半不带。统一 quantize 到 2 位。
        q = Decimal("0.01")
        return Response({
            "ok": True,
            "dispatch_no": obj.dispatch_no,
            "old_qty": str(Decimal(old).quantize(q)),
            "plan_qty": str(Decimal(new).quantize(q)),
            "work_order_plan": str(Decimal(wo.plan_qty).quantize(q)),
            "dispatched_total": str(Decimal(total).quantize(q)),
        })


class TocRopeWarningViewSet(viewsets.ReadOnlyModelViewSet):
    """TOC 绳 A1 提前放行记录（只读列表）—— 给主管/看板看「谁何时提前放过」。

    路径：GET /api/v1/mes/toc-rope-warnings/（可按 ?workshop=<车间码> 过滤）
    权限：沿用现有读权限（登录且非只读角色限制只拦写 —— 本 ViewSet 只读）。
    范围：沿 `dispatch__workshop` 走 `common.scope.scoped(shared=False)`，
        与 toc-constraints 同一口径；`?workshop=` 传不可见车间 → 403
        `workshop_not_visible`（不返回空集：空集和「真没记录」长得一样）。
    写法：数据只由确认派工（assign）流程写；本端点不提供任何写方法。
    """

    serializer_class = TocRopeWarningSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        from mes.models import TocRopeWarning

        qs = scoped(TocRopeWarning, "dispatch__workshop", shared=False)
        shop = self.request.query_params.get("workshop") or None
        if shop:
            qs = qs.filter(dispatch__workshop=shop)
        return (qs.select_related("dispatch", "created_by")
                  .order_by("-id"))

    def list(self, request, *args, **kwargs):
        shop = request.query_params.get("workshop") or None
        shops = visible_workshops()
        if shop and shops is not None and shop not in set(shops):
            return Response(
                {"code": "workshop_not_visible",
                 "message": f"你看不到车间 {shop} 的数据",
                 "detail": f"你看不到车间 {shop} 的数据",
                 "data": None},
                status=403)
        return super().list(request, *args, **kwargs)


class QualityRecordViewSet(viewsets.ModelViewSet):
    """质检记录 CRUD。

    为什么单独一个 ViewSet：质检是 MES 的独立业务对象，有自己的
    检验类型（首检/巡检/终检/出货检）和结果（合格/不合格/让步接收），
    不该塞进工单的 action 里。但可见性跟工单走 —— QualityRecord 没有
    workshop 字段，所以 scoped 用 work_order__workshop，与工单同一口径，
    避免"工单看不到、它的质检记录却看得到"的两套口径。
    """

    serializer_class = QualityRecordSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        required = {"create": "mes.add_qualityrecord", "update": "mes.change_qualityrecord",
                    "partial_update": "mes.change_qualityrecord", "destroy": "mes.delete_qualityrecord"}.get(self.action)
        if required and not request.user.has_perm(required):
            self.permission_denied(request, message="没有执行此质检操作的权限。")

    def get_queryset(self):
        # select_related 带上 dispatch：序列化器要输出 dispatch_no，
        # 不 prefetch 的话每条质检记录都会多一次查派工单的 SQL（列表页 N+1）。
        qs = (scope_by_work_order(QualityRecord)
              .filter(Q(dispatch__isnull=True) | Q(dispatch__in=scoped(DispatchList, "workshop", shared=False)))
              .select_related("work_order", "work_order__product", "dispatch"))
        wo_id = self.request.query_params.get("work_order", "")
        # ?dispatch=N：派工单页要看"这张派工单自己检过几次"。
        # 没有这个参数时前端只能拉全部再自己筛 —— 那就会遇到"只筛当前页"
        # 的老问题（结果看着合理、实际少算）。
        dispatch_id = self.request.query_params.get("dispatch", "")
        qc_type = self.request.query_params.get("qc_type", "")
        result = self.request.query_params.get("result", "")
        if wo_id:
            qs = qs.filter(work_order_id=wo_id)
        if dispatch_id:
            qs = qs.filter(dispatch_id=dispatch_id)
        if qc_type:
            qs = qs.filter(qc_type=qc_type)
        if result:
            qs = qs.filter(result=result)
        return qs.order_by("-inspected_at")

    def perform_create(self, serializer):
        """建质检记录**必须**走 create_quality_record（唯一入口）。

        为什么不能用 DRF 默认的 serializer.save()
        ----------------------------------------
        `QualityRecord.create_quality_record` 是这张表唯一的合法写入口，里面
        有两个**业务闸门**：
          1. 不良数 ≤ 检验数（物理约束，不可能反过来）
          2. 首检（fai）同一工单只能有一次
        DRF 默认的 `create` 直接 `save()`，这两条**一条都不走** —— 实测确实
        能建出"检验 10 / 不良 999"和同一工单两条首检。而这张表是质量事故的
        追责凭证，进去的东西必须合法；更关键的是它还是质检门禁的输入源
        （门禁数 `result="pass"` 的记录），输入可伪造等于门禁不存在。

        序列化器里那条 validate 只拦了"dispatch 与 work_order 不同单"，
        那是**字段间约束**，不是业务闸门 —— 两者都要收口，就都收在这里。

        ValueError 必须翻成 400：DRF 不认它，不翻就是 500，用户看到
        "服务器内部错误"而真实原因是"不良数超过检验数"。
        """
        from rest_framework.exceptions import ValidationError as DRFValidationError

        d = serializer.validated_data
        try:
            rec = QualityRecord.create_quality_record(
                work_order=d["work_order"], qc_type=d["qc_type"],
                result=d["result"],
                qty_checked=d.get("qty_checked") or 0,
                qty_defect=d.get("qty_defect") or 0,
                inspector=d.get("inspector") or "",
                defect_code=d.get("defect_code") or "",
                defect_desc=d.get("defect_desc") or "",
                dispatch=d.get("dispatch"))
        except ValueError as e:
            raise DRFValidationError({"detail": str(e)})
        # 把创建出来的实例挂回 serializer：DRF 的 CreateModelMixin 用
        # `serializer.data` 生成响应，不挂就是空对象 —— 前端拿不到新记录的
        # id/单号，没法做"刚建的这条"高亮，还得再发一次请求去找。
        serializer.instance = rec


# ============================================================
# 待检清单 —— 质检人员的**入口**
# ============================================================
# 用户原话：「工单可以配置质检方法，但质检人员没有入口」。
# 这个接口就是那个入口：告诉质检员"现在有哪些活等着检"。
#
# 为什么给两张清单（workorders + dispatches）而不是合成一张
# ------------------------------------------------------
# 两类人看的是两个维度，合成一张必然丢上下文：
#   · 质检员在车间是**按机台找活**："这台机上正在做的那批要不要检" → dispatches
#   · 质量主管看的是**按工单**："这单还差几次检 / 全检还差多少量" → workorders
# 派工单一行的关键信息是机台，工单一行的是缺口，字段都不一样。

# 三种检验方式在待检清单里的排序优先级。
# 巡检排最前，是因为它卡的是**时间**：超时意味着"这批货已经在没监控的状态下
# 继续生产"，现场得停机等检。抽检卡次数（差几次，能边做边补），
# 全检卡数量（检完的量要盖住完工量，随完工推进自然补上）—— 后两者晚一点检，
# 不会立刻产生"没被检验覆盖的产出"。
_MODE_URGENCY = {
    InspectionMode.PATROL: 3,
    InspectionMode.SAMPLING: 2,
    InspectionMode.FULL: 1,
}


def _plain(value):
    """把 Decimal / datetime 转成 JSON 里前端能直接用的原始值。

    为什么不能直接塞进 Response：DRF 的 JSONRenderer 对 Decimal 会渲染成
    **字符串**、对 datetime 渲染成 ISO 串，看似能用，但两种类型混在一个
    字典里时，前端拿到的字段类型不稳定（同一个 gap_qty 有时是 number
    有时是 string），算差值就会得到 "3" - 1 = 2 或者 '3' + 1 = '31'。
    统一在这里显式转一次，口径只有一处。
    """
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def quality_pending(request):
    """待检清单：工单级 + 派工单级。

    待检判据（三种方式各自不同，与 qc_gate_error 的判据一一对应）
    ----------------------------------------------------------
    ★ 一律以 `WorkOrder.qc_progress()` 为准，不在这里另算一遍 ——
      否则会出现"清单里有它、点进去缺口是 0"这种自相矛盾的界面。

      full（全检）   : gap_qty   > 0   检过的量还没盖住要求量
      sampling（抽检）: gap_times > 0   合格记录条数还差几次
      patrol（巡检） : 从未巡检，或距上次合格巡检 > patrol_interval_min

    注意：**免检工单一条都不进**（inspection_mode='none'），
    这是硬前提 —— 全厂存量工单默认是免检，混进来会把清单刷成工单列表。

    为什么这里不做分页
    ------------------
    待检清单是"待办"，天然短（一个车间同一时刻在跑的活就几张）。
    分页会带来一个更坏的问题：**缺口是在 Python 里按全量算的**，
    如果先分页再算缺口，第 2 页的工单缺口就看不到 —— 这正是本项目
    出现过的"用当前页数据算全量"的错。所以这里一次给全，
    真到了几千条的量级再按车间分页（那时也要先算后切）。
    """
    rows = []
    # ① 先收窄到"有质检要求的工单"，再逐单算缺口。
    #    白名单写法（inspection_mode__in=三种要检的方式）而不是
    #    exclude(inspection_mode='none')：后者会把脏数据里的空串
    #    当成"要检"带进来，而空串其实是免检（见 inspection_requirement）。
    candidates = (visible_work_orders()
                  .filter(inspection_mode__in=list(_MODE_URGENCY))
                  # 已完工的单不进"待办清单"（2026-10-31）：
                  # 清单是"现在要干的活"，而已完工单既不能报工也没法补检 ——
                  # 列在那里就是一条永远做不掉的红点。它真欠检的话，
                  # 属于数据问题，归 `manage.py check_progress` 去报，
                  # 不该混进质检员的待办里（两件事的目的不同）。
                  .exclude(status=WoStatus.DONE)
                  # 被豁免的历史单同样不进（qc_exempt 由质量管理页的打标动作写入）。
                  .filter(qc_exempt=False)
                  .select_related("product")
                  .order_by("-id"))
    for wo in candidates:
        progress = wo.qc_progress()
        if not progress:
            continue
        mode = progress["mode"]
        if mode == InspectionMode.FULL:
            if progress["gap_qty"] <= 0:
                continue
            urgent = float(progress["gap_qty"])
        elif mode == InspectionMode.SAMPLING:
            if progress["gap_times"] <= 0:
                continue
            urgent = float(progress["gap_times"])
        else:  # PATROL：按"超时了多久"排
            minutes = progress["minutes_ago"]
            interval = progress["interval_min"] or 0
            if minutes is None:
                # 从未巡检：按"刚好超时一个周期"计分。
                # 不给无限大 —— 否则一张从没检过的工单会永远压在最上面，
                # 而它可能只是刚建出来的单，"最该处理"的其实是严重超时的那张。
                urgent = float(interval)
            elif minutes > interval:
                urgent = float(minutes - interval)
            else:
                continue
        rows.append({
            # 排序键单独存一下，最后统一排序后删掉（不下发给前端，
            # 前端要排就按自己的需求排，不该被服务端的内部权重绑住）
            "_sort": (_MODE_URGENCY.get(mode, 0), urgent, wo.id),
            "id": wo.id,
            "wo_no": wo.wo_no,
            "product_name": wo.product.name if wo.product_id else "",
            "inspection_mode": mode,
            "inspection_mode_display": wo.get_inspection_mode_display(),
            "inspection_requirement": _plain(wo.inspection_requirement()),
            "qc_progress": _plain(progress),
            "status": wo.status,
            "status_display": wo.get_status_display(),
            "finished_qty": str(wo.finished_qty),
            "plan_qty": str(wo.plan_qty),
        })

    # 缺口大的排前面：先按方式优先级，同方式内按缺口值。
    rows.sort(key=lambda r: r["_sort"], reverse=True)
    for r in rows:
        r.pop("_sort")

    # ② 派工单级：只取**上面待检工单**下正在开机（running/paused）的单。
    #    为什么不含 assigned / done：
    #      · assigned 是"派了还没开机" —— 一件没生产，没有检的对象；
    #      · done 是"已经收工" —— 该在完工那一刻就检完，事后补检是在补账，
    #        不该混进"现场待办"里让人分不清哪张真的要现在处理。
    #
    # ⚠ 2026-10-30：派工单行也要带 `inspection_requirement` / `qc_progress` /
    #   `inspection_mode`。原来只有工单行带，于是"从派工单进入质检弹窗"时
    #   前端拿不到本单要求 —— 既没法预填「检验数量」，也没法提示还差几次，
    #   质检员只能凭空填一个数（实测那 5 条 0 数量记录就是这么来的）。
    #   按工单号缓存一次，同一工单的多张派工单不重复算（qc_progress 要查两次库）。
    wo_ids = [r["id"] for r in rows]
    dispatches = []
    if wo_ids:
        dqs = (scoped(DispatchList, "workshop")
               .filter(work_order_id__in=wo_ids,
                       status__in=[DispatchStatus.RUNNING,
                                   DispatchStatus.PAUSED])
               .select_related("work_order", "work_order__product", "machine")
               # 现场是"按机台找活"，所以按 车间 → 机台 排，而不是按单号。
               # 单号排序会让同一个机台上的活散落在列表各处。
               .order_by("workshop", "machine__code", "id"))
        _qc_cache = {}
        for d in dqs:
            wo_row = d.work_order
            if wo_row.pk not in _qc_cache:
                _qc_cache[wo_row.pk] = {
                    "inspection_mode": wo_row.inspection_mode,
                    "inspection_mode_display":
                        wo_row.get_inspection_mode_display(),
                    "inspection_requirement":
                        _plain(wo_row.inspection_requirement()),
                    "qc_progress": _plain(wo_row.qc_progress()),
                }
            dispatches.append({
                "id": d.id,
                "dispatch_no": d.dispatch_no,
                "wo_no": wo_row.wo_no,
                "work_order": wo_row.pk,
                # workshop（码）+ workshop_display（中文）两个都给：
                # 前端按码分组/配色，人看中文名（只给中文会让前端为了分组
                # 去匹配字符串，改一个车间名分组就散了）。
                "workshop": d.workshop,
                "workshop_display": d.get_workshop_display(),
                "machine_code": d.machine.code if d.machine_id else None,
                "plan_qty": str(d.plan_qty),
                "done_qty": str(d.done_qty),
                "status": d.status,
                "status_display": d.get_status_display(),
                # 本单的质检要求与缺口（与工单行同名字段、同一份来源），
                # 前端据此预填「检验数量」并提示"还差几次"。
                **_qc_cache[wo_row.pk],
            })

    return Response({
        "workorders": rows,
        "dispatches": dispatches,
        "counts": {"workorders": len(rows), "dispatches": len(dispatches)},
    })


# ============================================================
# 报工前的质检预检（2026-10-30，用户报"报工被质检挡住"那条）
# ============================================================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def workorder_qc_gate(request, pk):
    """`?qty=<本次报工量>` → 这次报工会不会被质检门禁挡住（**只读**）。

    为什么需要这个端点
    ------------------
    门禁原来只在**提交之后**才说话：用户填完数量点提交，收到一句 400。
    而"要报多少、够不够检"这两件事，在填数量的那一刻就已经决定了 ——
    让人先填再被拒，等于让他白跑一趟。

    判据**不在这里写**：直接调 `WorkOrder.qc_gate_detail()`，
    与 `report_progress` 里那道门禁是**同一个方法**。
    这正是本轮踩坑的根因反面 —— 之前"待检清单"和"报工门禁"各算一遍
    （一个用当前完工量、一个用报工后的量），于是清单说缺 0 次、
    报工却要求再补 2 次，用户完全没法判断该信哪个。

    `qty` 只影响"报完之后累计多少"，不改任何数据；不传按 0 算
    （等于问"按当前完工量检够了吗"）。
    """
    from decimal import InvalidOperation

    wo = get_object_or_404(visible_work_orders(), pk=pk)
    raw = request.query_params.get("qty")
    qty = Decimal("0")
    if raw not in (None, ""):
        try:
            qty = Decimal(str(raw))
        except (InvalidOperation, ValueError):
            return Response({"detail": f"qty 必须是数字，收到 {raw!r}"},
                            status=400)
        if not qty.is_finite() or qty < 0:
            return Response({"detail": "报工数量必须是大于或等于 0 的有效数字"}, status=400)
    raw_good = request.query_params.get("good_qty")
    good = None
    if raw_good not in (None, ""):
        try:
            good = Decimal(str(raw_good))
        except (InvalidOperation, ValueError):
            return Response({"detail": "良品数量必须是有效数字"}, status=400)
        if not good.is_finite() or good < 0 or good > qty:
            return Response({"detail": "良品数量必须在 0 和报工数量之间"}, status=400)
    try:
        scrap = Decimal(str(request.query_params.get("scrap_qty") or 0))
    except (InvalidOperation, ValueError):
        return Response({"detail": "报废数量必须是有效数字"}, status=400)
    if not scrap.is_finite() or scrap < 0 or scrap > qty:
        return Response({"detail": "报废数量必须在 0 和报工数量之间"}, status=400)
    from mes.services import validate_report_quantities
    try:
        validate_report_quantities(qty, good, scrap)
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)
    dispatch_id = request.query_params.get("dispatch")
    dispatch = None
    if dispatch_id:
        if not dispatch_id.isdigit():
            return Response({"detail": "派工单无效"}, status=400)
        dispatch = get_object_or_404(scoped(DispatchList, "workshop"),
                                     pk=int(dispatch_id), work_order=wo)
    from mes.services import _last_step_id, counts_for_wo_output
    if dispatch and not counts_for_wo_output(_last_step_id(wo), dispatch.step_id, True):
        detail = {"allowed": True, "mode": "intermediate", "label": "中间工序",
                  "exempt": False, "message": None,
                  "note": "当前是中间工序，成品质检在末道工序检查。"}
    else:
        detail = wo.qc_gate_detail(qty, good)
    batch_id = request.query_params.get("quality_batch")
    from mes.models import QualityBatch
    if batch_id and (not batch_id.isdigit() or not dispatch):
        return Response({"detail": "请选择有效派工单和质检批次"}, status=400)
    if batch_id:
        from mes.quality_batches import report_batch_balance
        batch = get_object_or_404(QualityBatch, pk=int(batch_id), work_order=wo, dispatch=dispatch)
        balance = report_batch_balance(batch, qty, qty if good is None else good, scrap)
        message = balance.pop("message")
        detail.update(balance)
        if message:
            detail.update(allowed=False, message=message)
    elif dispatch and QualityBatch.objects.filter(work_order=wo, dispatch=dispatch).exists():
        detail.update(allowed=False, message="该派工单已有质检批次，报工时请选择对应批次。")
    elif (not batch_id and detail.get("mode") == "full"):
        from mes.quality_batches import terminal_batches
        if terminal_batches(wo).exists():
            detail.update(allowed=False, message="该工单成品已使用批次检验，报工时请选择对应批次。")
    return Response({
        "work_order": wo.pk,
        "wo_no": wo.wo_no,
        "finished_qty": str(wo.finished_qty),
        "plan_qty": str(wo.plan_qty),
        # _plain 会把 Decimal 转成字符串：前端做 Number() 之前不能拿到
        # 一会儿是 number 一会儿是 string 的同一个字段（见 _plain 的注释）。
        "qc_gate": _plain(detail),
    })


# ============================================================
# 质检设置（2026-10-31）：上线日 + 按开工日打豁免标记
# ============================================================
@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def quality_settings(request):
    """质检的"执行边界"配置：从哪天开始要求质检。

    GET  → ``{go_live_date, exempt_count, history:{total,already,would_change,sample}}``
    PUT  → body ``{"go_live_date": "2026-10-31"}`` 写配置（空串=取消配置），
           写成功返回与 GET 相同的一份（前端不用再请求一次）

    为什么配置放在这里而不是 settings.py：用户要在界面上改（改代码就得发版，
    而"上线日"这种事以后还会改一次 —— 比如质检扩大到第二个车间时）。
    存 ``common.SystemSetting``，见那张表的注释。

    判据全部在 ``mes/qc_config.py``：这个视图只做"取参数 → 调它 → 组响应"，
    与 ``manage.py qc_exempt_history`` 共用同一份实现（否则按钮和命令会跑出
    两种结果，而症状是"命令说 27 张、界面说 25 张"这种无法解释的偏差）。
    """
    from mes import qc_config

    if request.method == "PUT":
        payload = dict(request.data or {})
        try:
            qc_config.set_go_live_date(payload.get("go_live_date") or None,
                                       user=request.user)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)

    go_live = qc_config.go_live_date()
    history = (qc_config.preview(go_live, limit=10) if go_live else
               {"go_live": None, "total": 0, "already": 0,
                "would_change": 0, "sample": []})
    return Response({
        "go_live_date": go_live.isoformat() if go_live else None,
        "exempt_count": WorkOrder.objects.filter(qc_exempt=True).count(),
        "history": history,
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def quality_exempt_history(request):
    """按上线日给"上线前开工"的历史单打豁免标记。

    body ``{"dry_run": true|false, "go_live_date": "2026-10-31", "reason": ""}``
    · ``dry_run=true``（默认）→ 只返回会改多少张 + 抽样名单，**不写库**；
    · ``dry_run=false`` → 执行并把新标记的条数返回。

    为什么默认 dry-run、为什么必须预览：这是批量改数据，一次可能几十张。
    取消豁免的后果是**静默的**（门禁直接放行、清单里也不再出现），
    点错了不会报错，只会"突然没人要求质检了"。所以先给名单，再让人点确认。
    """
    from mes import qc_config

    payload = dict(request.data or {})
    raw_date = payload.get("go_live_date")
    try:
        go_live = (qc_config.parse_date(raw_date) if raw_date
                   else qc_config.go_live_date())
    except ValueError as exc:
        return Response({"detail": str(exc)}, status=400)
    if not go_live:
        return Response({"detail": "还没有配置质检上线日，请先在质检设置里填好"},
                        status=400)

    if payload.get("dry_run", True):
        return Response({"dry_run": True,
                         "history": qc_config.preview(go_live)})

    result = qc_config.apply(go_live, user=request.user,
                             reason=(payload.get("reason") or ""))
    return Response({"dry_run": False, "result": result,
                     "history": qc_config.preview(go_live, limit=0),
                     "exempt_count": WorkOrder.objects.filter(
                         qc_exempt=True).count()})


# ============================================================
# 自动排产 —— 输入就绪度体检（2026-10-19，骨架版第一步）
# ============================================================
# 用户要"制造执行下加一个【自动排产】菜单"。这一版**不接求解器**，
# 只回答一个前置问题：**现在的数据够不够排**。
#
# 为什么先做体检、不先接算法
# --------------------------
# 排产要有解，至少需要四样输入：
#   ① 待排的工单（有数量、有交期）
#   ② 每张工单的工艺路线（否则不知道要走几道工序）
#   ③ 每道工序的标准工时或节拍（否则算不出加工时间）
#   ④ 可用的机台（否则不知道能派给谁）
# 这四样在演示库里都不齐。**输入不齐就算，算出来的结果没有任何意义，
# 而界面上看起来完全正常** —— 那是最危险的一类"看起来能用"。
# 所以第一步让"缺什么"可见，人去补数据；补够了再接 OR-Tools / PyJobShop。
#
# 接口只读，不写库（排产结果将来走独立的提交接口，不会在这里偷偷改工单）。
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scheduling_readiness(request):
    """自动排产的输入体检：返回待排工单与四类输入的缺口。

    返回形状（前端已按此开发）：
        {
          "pending": 18,                 # 待排工单数（未开始）
          "checks": [                    # 四项输入，每项 {key,label,ok,have,need,hint}
            {"key":"route","label":"工艺路线","ok":true,"have":18,"need":18,"hint":""},
            ...
          ],
          "ready": false,                # 四项全 ok 才为 true
          "blockers": ["3 张工单没有工艺路线", ...],
          "workorders": [                # 待排工单明细（最多 50 条）
            {"id":..,"wo_no":..,"product_name":..,"plan_qty":..,
             "priority":..,"delivery_date":..,"route_code":..,
             "step_count":..,"ready":false,"reason":"没有工艺路线"}
          ]
        }
    """
    from mdm.models import Machine, ProcessRoute

    # 待排 = 还没开始做的工单。已开工的再排会与现场实际冲突
    # （工人已经在做了，系统却给他换机台 —— 那是制造混乱，不是排产）。
    qs = (visible_work_orders()
          .filter(status=WoStatus.NOT_STARTED)
          .select_related("product", "route", "sales_order")
          # 是否**已经有排产计划**（有任一派工单带 schedule_run 就是有）。
          # 为什么要在列表里体现这件事：排产应用的只是"计划"，
          # 工单仍然是「未开始」，所以它还会留在待排清单里 ——
          # 如果界面不给一个「已排产」的标识，用户点完应用只会看到
          # "这张单还在待排里、什么都没变"，然后认为"没排上"（真实反馈）。
          .annotate(scheduled=Exists(DispatchList.objects.filter(
              work_order=OuterRef("pk"), schedule_run__isnull=False)))
          .order_by("-priority", "plan_end", "wo_no"))

    # 一次性把"每条路线有几道工序、几道排得出时长、缺的是哪几道"算出来，
    # 不在循环里逐单查库（60 张工单就是 60 条 SQL）。
    #
    # ⚠ 判据必须与求解器**逐字一致**（mes/scheduling.py::op_minutes）：
    #     时长 = std_hours*60（准备）+ plan_qty/std_rate*60（运行）
    #   所以 std_hours 与 std_rate **都**为 0 才算"这道工序排不出时长"；
    #   只配了其中一个时求解器照样算得出，体检就不能报缺。
    #   曾经写成 Count(filter=Q(std_hours__gt=0)) 单判 —— 那会把
    #   "只配节拍、没配准备工时" 的工序误报成缺工时：体检显示不可排，
    #   一排产却整单过了，用户只会觉得系统在说谎。
    step_stats = {}
    for row in (ProcessStep.objects
                .values("route_id", "seq", "name", "std_hours", "std_rate")
                .order_by("route_id", "seq")):
        st = step_stats.setdefault(
            row["route_id"], {"total": 0, "with_time": 0, "missing": []})
        st["total"] += 1
        if (row["std_hours"] or 0) > 0 or (row["std_rate"] or 0) > 0:
            st["with_time"] += 1
        elif len(st["missing"]) < 5:
            # 工序名给前端做 tooltip / 补录指引，留 5 个够了 ——
            # 一条路线缺 12 道工时是"没配完"，不是"漏了一道"
            st["missing"].append(row["name"] or f"第{row['seq']}道")

    # 可用机台：运行 / 待机算可用；故障 / 保养不可用（排上去也做不了）
    machines_qs = scoped(Machine, "workshop", shared=True)
    machine_ok = machines_qs.filter(status__in=["running", "standby"]).count()
    machine_all = machines_qs.count()
    # 不可用的按状态拆开报：只说"130 台可用"看不出"还有 4 台在故障" ——
    # 那 4 台恰恰是用户想确认"要不要先修"的对象。
    from mdm.models import MachineStatus
    machine_fault = machines_qs.filter(status=MachineStatus.FAULT).count()
    machine_maint = machines_qs.filter(
        status=MachineStatus.MAINTENANCE).count()

    rows = []
    no_route = no_steps = no_hours = no_due = 0
    for wo in qs:
        stats = step_stats.get(wo.route_id) or {"total": 0, "with_time": 0,
                                               "missing": []}
        total, with_time = stats["total"], stats["with_time"]
        due = getattr(wo.sales_order, "delivery_date", None)
        reason = ""
        # 「去哪补」：缺什么决定的页面必须由后端给出，前端不猜。
        # 缺工艺路线 / 缺工时 —— 前者在工单上选路线、后者在路线的工序上补工时；
        # 缺交期 —— 交期在销售订单上，改工单改不出来（改了也会被订单覆盖）。
        fix_page, fix_no = "", ""
        if not wo.route_id:
            reason = "没有工艺路线"; no_route += 1
            fix_page, fix_no = "workorders", wo.wo_no
        elif total == 0:
            reason = "工艺路线里没有工序"; no_steps += 1
            fix_page, fix_no = "routes", getattr(wo.route, "code", "") or ""
        elif with_time < total:
            # ⚠ 判据必须是"**所有**工序都排得出时长"，不是"有一道有"（2026-10-19 修）。
            # 原来写 `with_time == 0`，于是 5 道工序里有 4 道有工时、只有"制袋"
            # 缺工时（std_hours=0 且 std_rate=0）的工单会被判成"可排" ——
            # 列表上是绿标，一排产却发现制袋那步算不出时长、整单被跳过。
            # 两个地方给两种答案，用户只会觉得"系统说谎"。
            # 现在让体检与求解器用**同一个事实**：缺任一道就算缺。
            reason = (f"{total - with_time} 道工序没有标准工时/节拍"
                      if with_time else "工序没有标准工时")
            no_hours += 1
            fix_page, fix_no = "routes", getattr(wo.route, "code", "") or ""
        elif not due:
            reason = "没有交期（无法定优化目标）"; no_due += 1
            fix_page = "orders"
            fix_no = getattr(wo.sales_order, "order_no", "") or ""
        # 只推前 50 条：这一页是"体检 + 看看有没有明显问题"，
        # 不是把全部工单搬上来（大屏/列表页才是看全量的地方）。
        if len(rows) < 50:
            rows.append({
                "id": wo.id, "wo_no": wo.wo_no,
                "product_name": getattr(wo.product, "name", ""),
                "plan_qty": _plain_num(wo.plan_qty),
                # 实际进度（2026-10-19 用户要求：待排列表也要看得到进度条）。
                # 口径与「生产工单」页完全一致：finished_qty 是**末道工序报工
                # 累计的产量事实**（见 report_progress），progress_pct = 它/计划。
                # 待排工单都是「未开始」，所以正常显示 0% —— 这不是缺数据，
                # 而是事实：还没开工。等它开工后在本页仍能看到爬升。
                "finished_qty": _plain_num(wo.finished_qty),
                "progress_pct": wo.progress_pct,
                "priority": wo.priority,
                "delivery_date": due.isoformat() if due else None,
                "route_code": getattr(wo.route, "code", "") or "",
                "step_count": total,
                "ready": not reason,
                "reason": reason,
                # 已有排产计划（派工单带着 schedule_run）。前端据此显示
                # 「已排产」+ AUTO 角标 —— 没有它，用户点完应用会觉得没生效。
                "scheduled": bool(wo.scheduled),
                # 「缺什么」的明细：前端拿去做悬停说明与补录指引。
                # reason 只给一句短的（列表里要放得下），
                # 具体是哪几道工序放这里，点一下就能跳到该补的页面。
                "missing_steps": stats["missing"],
                "fix_page": fix_page,
                "fix_no": fix_no,
            })

    pending = qs.count()
    checks = [
        {"key": "pending", "label": "待排工单", "ok": pending > 0,
         "have": pending, "need": 1,
         "hint": "" if pending else "没有未开始的工单，排产没有对象"},
        {"key": "route", "label": "工艺路线", "ok": pending > 0 and no_route == 0,
         "have": pending - no_route, "need": pending,
         "hint": "" if no_route == 0 else f"{no_route} 张工单没有工艺路线",
         # fix：点 hint 后面的「去补」跳到该补的页面（这里没有单号，
         # 只是一个"该去哪"的入口 —— 具体哪几张在下面待排清单里逐行标了）
         "fix_page": "workorders" if no_route else "",
         "fix_no": ""},
        {"key": "std_time", "label": "标准工时",
         "ok": pending > 0 and (no_steps + no_hours) == 0,
         "have": pending - no_route - no_steps - no_hours, "need": pending,
         "hint": "" if (no_steps + no_hours) == 0
                 else f"{no_steps + no_hours} 张工单有工序缺标准工时/节拍"
                      f"（缺任一道就排不出这一单）",
         # 标准工时挂在工艺路线的工序上，所以补录页是「工艺路线」
         "fix_page": "routes" if (no_steps + no_hours) else "",
         "fix_no": ""},
        {"key": "machine", "label": "可用机台", "ok": machine_ok > 0,
         "have": machine_ok, "need": 1,
         # 状态明细：排产只用"运行 / 待机"，其余状态不参与（也不该参与）
         "sub": (f"共 {machine_all} 台 · 故障 {machine_fault} · 保养 {machine_maint}"
                 if machine_all else "还没有机台档案"),
         "hint": "" if machine_ok else f"共 {machine_all} 台机台，没有一台处于运行/待机",
         "fix_page": "" if machine_ok else "machines",
         "fix_no": ""},
        {"key": "due_date", "label": "交期", "ok": pending > 0 and no_due == 0,
         "have": pending - no_due, "need": pending,
         "hint": "" if no_due == 0 else f"{no_due} 张工单没有交期",
         # 交期在销售订单上（工单只是继承），所以补录页是「销售订单」
         "fix_page": "" if no_due == 0 else "orders",
         "fix_no": ""},
    ]
    blockers = [c["hint"] for c in checks if not c["ok"] and c["hint"]]

    return Response({
        "pending": pending,
        # 待排里有多少张**已经有排产计划**：页头用它说明"排过的不会自己消失"
        # （工单只有开工/完工才会离开待排，排产改的是计划不是状态）
        "scheduled_pending": qs.filter(scheduled=True).count(),
        "checks": checks,
        "ready": all(c["ok"] for c in checks) and pending > 0,
        "blockers": blockers,
        "workorders": rows,
        # 求解器状态：说真话。这一版已经接了 OR-Tools CP-SAT（见 mes/scheduling.py），
        # 原来这里写的"尚未接入"是接之前留下的占位，会让人以为排产是假的。
        "solver": {
            "available": _solver_available(),
            "engine": "OR-Tools CP-SAT",
            "note": "约束：工序顺序 + 每道选一台可用机台（不可重叠）。"
                    "单线程 + 固定随机种子，同样输入必然同样输出（排产要对账）。",
        },
    })


def _plain_num(v):
    """Decimal -> float（JSON 里也别给字符串，前端要算差值）。"""
    if v is None:
        return 0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0


def _solver_available():
    """求解器装了没 —— 让接口说真话。

    为什么探一次而不是写死 True：**排产依赖是外挂的 CP-SAT 二进制绑定**，
    换台机器 / 换个解释器就可能没装（2026-10-26 就是 8000 端口那个
    `C:\\Python314` 里没装，而 agent 的 `.venv` 里有）。
    写死 True 会让界面显示"已就绪"，点下去才报错；写死 False 则让
    装了的环境永远看不到这功能。探一次 import 的代价是几十毫秒，
    只在体检接口里做。

    ⚠ 判据必须与真正求解**同源**：这里调 `scheduling.load_cp_model()`，
    而不是自己再写一遍 `from ortools...`。两处各写一份的后果是
    "体检说可用、点下去照样炸" —— 那是最难查的一类不一致。
    """
    from . import scheduling

    try:
        scheduling.load_cp_model()
        return True
    except Exception:
        # 具体原因（缺哪个包、哪个解释器）已由 load_cp_model 记进日志；
        # 这里只需要一个布尔值给界面用。
        return False


# ============================================================
# 自动排产：概览 / 求解（预览）/ 应用 / 放弃（2026-10-19）
# ============================================================
# 用户拍板：① 结果先预览、再确认 ② 优化目标可配置 ③ 默认交期优先。
#
# 四个端点分工写死，不合并：
#   overview  只读：策略列表 + 最近排产记录 + 待排数（一屏一次取完）
#   run       求解，**只写 ScheduleRun(preview)**，一个派工单都不碰
#   apply     用户确认后才把预览结果落成派工单的机台与计划时间
#   discard   明确放弃，记录留痕（为什么没采用也是一种信息）
#
# 为什么不把 run 和 apply 合成一步：
# 排产结果不满意是常态（约束没配全、机台临时检修、插单）。如果求完解
# 直接改派工单，用户看到不满意时现场计划**已经被改掉了**，而且没有撤销路径。
# 拆成两步，最坏情况就是"多存了一条没用的预览记录"。

#: 可以进排产候选池的机台状态。
#: 只用 running/standby：故障与保养的机台排上去也做不了，
#: 排产如果把它们算进去，结果会比实际乐观 —— 而这种乐观不会报错。
SCHEDULABLE_MACHINE_STATUS = ("running", "standby")

#: 车间「主体机型」判据阈值：某机型的台数占该车间总台数 **严格大于** 这个比例，
#: 才认为它是这个车间的主体机型、候选池只留它（口径见 `_workshop_major_types`）。
#:
#: ⚠ 是 `>` 不是 `>=`，这是**可证明的不变式**，不是口味：
#:   · 众数 > 50% 时**必然唯一**（两个取值不可能同时过半）；
#:   · `>= 50%` 时**可能并列**（恰好一半一半），并列就让"谁是主体机型"没有定义，
#:     只能靠 tie-break 临时决定 —— 而 tie-break 决定的是**要不要砍掉一半产能**。
#: 实测代价：`blown` 车间恰好 2 台各 1 种机型（50.0%），用 `>=` 会命中过滤，
#: 把「柔印机」裁掉，候选池 2 台变 1 台 = 静默砍掉 50% 产能。
#:
#: **为什么不接受这个代价**：两种失效不对等 ——
#:   · 不过滤：池里既有对机台也有错机台 → 求解器**可能选错**，但解存在、
#:     甘特图上看得到、人能改；
#:   · 过滤错（平票裁掉对的那台）：池里**没有**对机台 → 要么无解，
#:     要么排给错机台**且无替代可选**，人连改的方向都没有。
#: 过滤是不可逆的收窄；不过滤只是留下噪音。tie-break 没有业务依据时，
#: 宁可不收窄 —— 代价是小车间退化为止血前的行为（不算更差），
#: 等「工序 × 机型」映射建起来，小车间自然被覆盖，不需要用 `>=` 抢跑。
WORKSHOP_MAJOR_TYPE_RATIO = 0.5


def _workshop_major_types(machines):
    """每个车间的**主体机型**：``({workshop: (machine_type, 占比)}, [车间级报告])``。

    ## 为什么需要这个判据（这是止血，不是根治）

    缺陷现场（2026-10-22 复现）：制袋车间的工序会被排到"圆织机"上，而且是
    合法解、不报错。原因不是求解器算错，而是**候选池喂错了**：
    ``Machine.machine_type`` 是自由文本（8 个取值，没有词表、没有 FK），
    而真正有节拍（``rated_speed > 0``）的机台只有 12/130 台，且大多是
    与车间主体不符的机型。

    ## 为什么用「众数」而不是字符串匹配

    字符串匹配需要一个"工序 → 机型"的对照表，而**现在没有这张表**：
    ``machine_type`` 没有词表、没有外键，写法靠人手填（"制袋机"/"制袋"/
    "bag machine" 都可能出现）。用 ``"制袋" in machine_type`` 这种匹配，
    改一个字就静默失效（不匹配 ≠ 报错，只是过滤没生效），比不做还危险。
    众数是**从现值里统计出来的**，不依赖任何命名约定，也不怕新机型进来。

    ## 这是止血，边界要说清

    过滤解决的是「**候选池里有没有错机台**」；
    「**求解器挑哪台**」它解决不了 —— `op_minutes` 没有 machine 参数，
    候选之间仍然等价，排序按 `code`（`code` 与旧的 `-rated_speed` 一样
    **没有业务含义**，只是不再偏向高节拍那台）。
    根治是「工序 × 机型技能矩阵」（L2 待建主数据），那才能回答
    "这道工序能不能在这台机上做"。所以本判据挡得住"圆织机排制袋工序"，
    挡不住同车间内的错配（制袋机与封口机混排）。

    ## 四条必须说清的取舍

    1. **占比不严格大于 50% 时不过滤**（含并列）：理由见
       `WORKSHOP_MAJOR_TYPE_RATIO` 的"两种失效不对等"。
    2. **分母是车间总台数**（含未填机型），不是"有标注的台数"：
       用有标注的台数当分母，会让一个 90% 机台都没填机型的车间
       凭空产生一个 100% 的"主体机型"，然后拿它去排产。
    3. **未填机型（空串）不当作异类**：空 `machine_type` **只构成缺失证据，
       不构成否定证据**；拿它排除等于把"不知道"当成"不是"。
       所以过滤只丢掉「有明确机型、且与主体机型不同」的机台。
       实测影响：`MD-FLEXO-01` 名字是"柔印机1#"、字段空着，全库仅此 1 台；
       flexo 只有 3 台，按字段排除它等于砍掉 1/3 产能且不报错 ——
       而它按语义本来就该留在池里。空串保留正好覆盖这个情况。
    4. **平票/无观测一律如实报 null**，见返回值里的 `machine_type_polluted`。

    ## 返回值第二项（车间级报告）

    每个车间一条：
    ``{workshop, machine_count, major_type, major_ratio,
       filtered, machine_type_polluted, polluted_reason}``

    ``machine_type_polluted`` 是**三态**，判据只写规则、不写死车间名：
      · 车间 0 台可用机台 → ``None`` + ``polluted_reason="no_machines"``：
        既没有分布也没有候选池，给 False 会被读成"查过了、很干净"，
        给 True 会被读成"有污染、要人工复核"，两个都是凭空造观测结论；
      · 有台数但一台都没填机型 → ``None`` + ``"no_typed_machines"``（同理：无观测）；
      · 众数占比 ``<= 0.5``（含并列）→ ``True`` + ``"majority_not_over_half"``；
      · 众数占比 ``> 0.5`` → ``False``。
    """
    totals = Counter()                 # 车间总台数（含未填机型）
    typed = defaultdict(Counter)       # 车间内有标注的机型计数
    for m in machines:
        totals[m.workshop] += 1
        mtype = (m.machine_type or "").strip()
        if mtype:
            typed[m.workshop][mtype] += 1

    # 报告覆盖**当前账号可见的全部车间**（不只是有机台的那些）：0 台机的车间
    # 也要有一条 null，否则"这个车间没机台"与"这个车间不存在"在响应里长得一样。
    # 用 `visible_workshop_choices` 而不是 `Workshop.choices`：看不见的车间若也报
    # "0 台机"，等于把"不可见"说成"没机台"——那是另一个假观测。
    from common.scope import visible_workshop_choices
    from mdm.models import Workshop

    all_ws = [code for code, _label in visible_workshop_choices(Workshop)]
    for ws in totals:
        if ws not in all_ws:
            all_ws.append(ws)          # 数据里有、枚举里没有的脏值也要报出来

    # 配置优先：`mdm.WorkshopMachineType` 有行 → 按配置；没行 → 回退众数并标注。
    # 为什么改：众数是**从数据猜**，并列时按中文码点裁决（实测 flexo 取了"复合机"），
    # 台账有脏值时又被带偏。而"这车间能做哪些机型"是业务事实，该由人配。
    from mdm import machinetypes
    cfg_cache = machinetypes.allowed_map()

    majors, report = {}, []
    for ws in all_ws:
        total = totals.get(ws, 0)
        counter = typed.get(ws) or Counter()
        row = {"workshop": ws, "machine_count": total,
               "major_type": "", "major_ratio": None,
               "filtered": False,
               "machine_type_polluted": None, "polluted_reason": ""}
        if total == 0:
            row["polluted_reason"] = "no_machines"
            report.append(row)
            continue
        if not counter:
            row["polluted_reason"] = "no_typed_machines"
            report.append(row)
            continue
        cfg_types = machinetypes.allowed_types(ws, cache=cfg_cache)
        if cfg_types is not None:
            # 已配置：直接用配置，不做任何统计推断
            ledger = {(t or "").strip() for t in counter}
            majors[ws] = (cfg_types, None, "config")
            row["filter_source"] = "config"
            row["allowed_types"] = sorted(cfg_types)
            row["machine_type_polluted"] = False
            # 台账里有、配置里没有的机型 → 数据待清理（不是代码该替人决定的事）
            row["ledger_extra_types"] = sorted(t for t in ledger - cfg_types if t)
            if row["ledger_extra_types"]:
                logger.info(
                    "排产候选池：车间 %s 的配置机型为 %s，台账里另有 %s —— 这些机型不进候选池，"
                    "如属台账填错请到机台档案更正",
                    ws, sorted(cfg_types), row["ledger_extra_types"])
            report.append(row)
            continue
        # 平票时按机型名排序取第一个。`>` 之后这条路径在"众数比例"上**不可达**
        # （> 50% 必然唯一），留着是防御 —— 将来若拿它做别的用途别踩坑。
        # 另外记下实测行为：并列时的裁决是**中文码点**（吹 U+5439 < 柔 U+67D4
        # → 取"吹膜机"），**不是拼音、不是笔画** —— 别把它当业务规则。
        # 显式排序（而不是 Counter.most_common）是为了可重放：
        # most_common 平票按"首次出现顺序"，那取决于数据库返回行的顺序。
        mtype, n = sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        ratio = n / total
        row["major_type"] = mtype
        row["major_ratio"] = ratio
        row["filter_source"] = "majority"
        if ratio > WORKSHOP_MAJOR_TYPE_RATIO:
            majors[ws] = ({mtype}, ratio, "majority")
            row["machine_type_polluted"] = False
        else:
            row["machine_type_polluted"] = True
            row["polluted_reason"] = "majority_not_over_half"
            logger.warning(
                "排产候选池：车间 %s 的机型没有主体（众数 %s 只占 %d/%d = %.0f%%，"
                "未超过 %d%% 阈值（含并列）），候选池不做机型过滤 —— "
                "该车间的排产结果需要人工复核",
                ws, mtype, n, total, ratio * 100,
                WORKSHOP_MAJOR_TYPE_RATIO * 100)
        report.append(row)
    return majors, report


def _existing_dispatch_summary(wo_ids, only_scheduled=False):
    """每张工单**已有**的派工单概况：张数、状态分布、其中在产几张。

    为什么排产要知道这个（2026-10-26 用户报障）：
    已经排过产的工单（自动派工产生的派工单带 `schedule_run`）在"全部排产"里
    仍会被重新纳入，再点一次「应用」就把现场的计划**悄悄改掉**了 ——
    而车间可能已经按原计划开工、甚至已完工入库。
    用户的口径很明确：**已排产的工单只能预览，不能再次应用**；
    要重排必须先撤回派工单（并核对已生产的产量）。

    「在产」判据取 running / paused / done：
      · running / paused —— 机台动过手，计划已经变成事实；
      · done —— 已完工，改计划等于篡改历史。
    只有 pending / assigned（还没开工）才有"撤回重排"的空间。
    """
    from .models import DispatchList, DispatchStatus

    in_progress_status = {DispatchStatus.RUNNING, DispatchStatus.PAUSED,
                          DispatchStatus.DONE}
    qs = DispatchList.objects.filter(work_order_id__in=list(wo_ids))
    if only_scheduled:
        # ⚠ 2026-10-26 收窄（测试红了才发现）：判"已排产"只能看**排产生成的**派工单
        #   （`schedule_run` 非空）。历史遗留单（没挂工序）与手工派工单
        #   （客户指定机台/试模）本来就需要排产去**认领**，把它们也算成"已排产"
        #   会把正常的重排/认领全部挡死 —— 实测红了两条 SchedulingApplyTests。
        qs = qs.filter(schedule_run__isnull=False)
    out = {}
    rows = qs.values("work_order_id", "status")
    for row in rows:
        item = out.setdefault(row["work_order_id"],
                              {"count": 0, "by_status": {}, "in_progress": 0})
        item["count"] += 1
        key = row["status"]
        item["by_status"][key] = item["by_status"].get(key, 0) + 1
        if key in in_progress_status:
            item["in_progress"] += 1
    return out


def _candidate_pools():
    """``(_machines_by_workshop() 的结果, 车间级机型报告)`` —— 一次查询算完两者。

    为什么不拆成两个函数各查一次库：候选池与报告必须基于**同一份机台集合**，
    两次查库在两次读之间可能落库一条机台，于是"报告说没过滤、池子却少了几台"。
    """
    from mdm.models import Machine

    # 一条查询取全量再在内存里分组：130 行的量级，多打两次库换来的只是
    # "统计口径与候选池口径可能不一致"的风险（同一个车间两次读到不同的行集合）。
    machines = list(scoped(Machine, "workshop", shared=True).order_by("code"))
    majors, report = _workshop_major_types(machines)
    rows = {r["workshop"]: r for r in report}

    candidates = defaultdict(list)
    for m in machines:
        if m.status in SCHEDULABLE_MACHINE_STATUS:
            candidates[m.workshop].append(m)

    out = {}
    for ws, pool in candidates.items():
        major = majors.get(ws)
        row = rows.get(ws)
        if major is None:
            out[ws] = pool
            continue
        allowed_types_, ratio, source = major
        # 空机型**无条件保留**：空 `machine_type` 只构成缺失证据，不构成否定证据，
        # 拿它排除等于把"不知道"当成"不是"（flexo 那台 MD-FLEXO-01 就是这样）。
        kept = [m for m in pool
                if not (m.machine_type or "").strip()
                or m.machine_type.strip() in allowed_types_]
        if not kept:
            # 过滤把池子清空了 —— 退回未过滤的池子，并留下告警。
            # 为什么不干脆让池子空着（那样工单会被报成"车间没有可用机台"）：
            # 这个补丁的目标是"别让异类机型被优先命中"，不是"让车间变成没有机台"。
            # 把在跑的机台藏起来，会造出一个**新的、更误导**的错误播报
            # （现场明明有机器在转，系统说没有）。
            logger.warning(
                "排产候选池：车间 %s 的可用机型 %s 当前没有可用机台，"
                "已退回未过滤候选池（%d 台，含异类机型）—— 该车间结果需人工复核",
                ws, sorted(allowed_types_), len(pool))
            out[ws] = pool
            if row is not None:
                row["filtered"] = False
            continue
        if len(kept) < len(pool):
            if source == "config":
                logger.info("排产候选池：车间 %s 按**配置机型** %s 过滤，候选 %d -> %d 台",
                            ws, sorted(allowed_types_), len(pool), len(kept))
            else:
                logger.info(
                    "排产候选池：车间 %s 未配置机型，按众数「%s」（占 %.0f%%）过滤，候选 %d -> %d 台",
                    ws, sorted(allowed_types_)[0], (ratio or 0) * 100, len(pool), len(kept))
        out[ws] = kept
        if row is not None:
            row["filtered"] = True
    return out, report


def _type_purity_fields(report):
    """把车间级机型报告压成两个响应字段：``machine_type_polluted`` + ``workshop_majority``。

    ## ``machine_type_polluted`` 是三态（bool | null），不是一个布尔
    聚合规则：任一车间 True → True；否则任一车间 False → False；否则 None。
    为什么要三态：这个字段回答的是"**有没有车间因为没有主体机型而没做过滤**"。
    若所有车间都是"无观测"（0 台机 / 一台都没填机型），给 False 会被读成
    "查过了、很干净"，给 True 会被读成"有污染、要人工复核" —— 两个都是凭空
    造了一个观测结论。给 null 才是"这次什么都没测到"。

    ## 为什么车间明细也一起下发
    只给一个总布尔，用户看到 `true` 之后无法知道是哪个车间、为什么 ——
    而"哪个车间"恰恰决定了他要不要人工复核排产结果。
    """
    flags = [r["machine_type_polluted"] for r in report]
    if any(f is True for f in flags):
        polluted = True
    elif any(f is False for f in flags):
        polluted = False
    else:
        polluted = None
    return {"machine_type_polluted": polluted, "workshop_majority": report}


def _machines_by_workshop():
    """可用机台按车间分组，作为排产的候选池。

    ## 候选排序：按 ``code``

    ⚠ 现状要读准：``code`` **没有业务含义**，它只是"按编码前 N 台"。
    改成 ``code`` 之前是 ``order_by("-rated_speed", "code")``，那个排序也**没有**
    业务依据 —— 它的实际效果是把"恰好有节拍的那台机"顶到第 1 位，而真正有节拍
    的只有 12/130 台、且大多是异类机型，于是制袋工序被稳定地排到圆织机上。

    为什么"按节拍排序"在这个模型里是错的：
      · ``op_minutes(step, plan_qty)``（mes/scheduling.py）**没有 machine 参数** ——
        同一道工序在候选池里任意一台机上，时长完全相同；
      · 于是 8 个候选对 CP-SAT 是**完全等价**的，目标函数值一分不差；
      · 求解器在等价解里挑哪个，只取决于变量创建顺序。

    所以：``code`` 与 ``-rated_speed`` 一样没有业务含义，区别只是**不再偏向
    高节拍那台**。别把这次改动当成"排序对了"——"求解器挑哪台"仍然没有依据，
    这一层要等「机台进入时长模型 / 工序 × 机型技能矩阵」。

    过滤的边界同样要说清：见 ``_workshop_major_types`` ——
    过滤解决"候选池里有没有错机台"，不解决"求解器挑了哪台"。

    候选池为什么只留 running/standby、为什么按主体机型过滤，见
    `SCHEDULABLE_MACHINE_STATUS` 与 `_workshop_major_types`。
    """
    return _candidate_pools()[0]


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def scheduling_overview(request):
    """排产页一屏所需：策略、待排数、最近排产记录。

    ## 数据范围（2026-10-21 补）
    ``pending`` 一直走 ``visible_work_orders()``，但 ``runs`` 原来是**全表最近
    10 条** —— 车间账号在概览里能看到别的车间排了什么、排给哪台机、多少张单。
    工单数已经按车间过滤、排产记录却全给，等于把口径开了个后门。
    现在 ``runs`` 与 ``pending`` 用同一套判据：一条 run 至少含**一条**你可见的
    工单才出现在列表里（与 ``scheduling_run_detail`` 的逐行过滤一致）。
    判不出归属的 run（空 result / 脏数据）对车间账号**不显示** ——
    漏一条有人会来问，错给一条没人知道。
    """
    from .models import ScheduleRun, SchedulingPolicy

    policies = [{
        "id": p.id, "name": p.name,
        "objective": p.objective,
        "objective_display": p.get_objective_display(),
        "is_default": p.is_default,
        "time_limit_sec": p.time_limit_sec,
        "remark": p.remark,
    } for p in SchedulingPolicy.objects.all()]

    # 待排 = 未开始的工单（与 readiness 同口径，避免两页看到的数字不一样）
    pending = visible_work_orders().filter(status=WoStatus.NOT_STARTED).count()

    # 车间账号：先取一次自己可见的工单 id 集合（一次查询），再逐条 run 求交集。
    # 不这么做就得为每条 run 查一次库 —— 那是 10 次往返，而这屏是轮询的。
    visible_wo_ids = (None if visible_workshops() is None
                      else set(visible_work_orders().values_list("pk", flat=True)))

    runs = []
    # 不用 `[:10]`：过滤之后才截断，否则"最近 10 条里有 8 条不是你的"
    # 会让列表只剩 2 行，看起来像数据丢了。
    for r in (ScheduleRun.objects.select_related("policy")
              .order_by("-created_at")):
        if visible_wo_ids is not None and not (_run_wo_ids(r) & visible_wo_ids):
            continue
        runs.append({
            "id": r.id, "status": r.status,
            "status_display": r.get_status_display(),
            "policy_name": r.policy.name,
            "objective": r.objective,
            "objective_value": r.objective_value,
            "solver_status": r.solver_status,
            "solve_ms": r.solve_ms,
            "wo_count": r.wo_count, "op_count": r.op_count,
            "note": r.note,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "applied_at": r.applied_at.isoformat() if r.applied_at else None,
        })
        if len(runs) >= 10:
            break

    # ---- 预览记录的"已失效"判定（2026-10-26 用户报障）----
    #
    # 症状：历史单据里一排"待确认"，看起来随时能点应用；实际上它们覆盖的工单
    # 早就被别的排产排过了 —— 现在点应用会被后端 400 拒绝（见 scheduling_apply）。
    # 列表状态没跟着事实刷新，用户就把"能点但点不通"当成系统坏了。
    #
    # 判据只对 `preview` 记录做：`applied` 是既成事实、`discarded` 是明确放弃，
    # 两者都不需要再判"能不能应用"。一条预览里只要**有一张**工单已排产，
    # 整条预览就失效（因为 apply 是整批承诺，不许半个计划）。
    stale_by_run = {}
    preview_ids = [item["id"] for item in runs if item["status"] == "preview"]
    if preview_ids:
        wo_by_run, all_wo_ids = {}, set()
        for r in ScheduleRun.objects.filter(pk__in=preview_ids):
            ids = _run_wo_ids(r)
            wo_by_run[r.id] = ids
            all_wo_ids |= ids
        existing = _existing_dispatch_summary(list(all_wo_ids)) if all_wo_ids else {}
        stale_by_run = {
            run_id: [wid for wid in ids if wid in existing]
            for run_id, ids in wo_by_run.items()
        }
    for item in runs:
        hit = stale_by_run.get(item["id"]) or []
        item["stale"] = bool(hit)
        # 失效就换一个状态文案：继续显示"待确认"等于骗人去点。
        item["stale_reason"] = (f"这条预览覆盖的 {len(hit)} 张工单已经排过产，"
                                f"不能再应用（要重排请先撤回派工单）" if hit else "")
        if hit:
            item["status_display"] = "已失效"

    # 求解器可用性要**参与** can_run，否则界面会出现"按钮亮着、
    # 点下去 500"（2026-10-26 用户遇到的就是这个）。
    # 探针值与真正求解同源（都走 scheduling.load_cp_model），见 _solver_available。
    solver_ok = _solver_available()

    return Response({
        "policies": policies,
        "pending": pending,
        "runs": runs,
        # 没策略 / 没待排 / 没求解器，三条任一不满足都不能排 ——
        # 前端据此把按钮置灰并指路（不是给个报错）。
        "can_run": bool(policies) and pending > 0 and solver_ok,
        # 单列出来是给前端说清"为什么不能排"：没策略要建策略、
        # 没待排要去排单、没求解器要装依赖 —— 三种补数动作完全不同，
        # 合成一句"无法排产"等于让用户自己猜。
        "solver_available": solver_ok,
        "solver_install_hint": ("" if solver_ok
                                else 'pip install "ortools==9.15.6755"'),
    })


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scheduling_run(request):
    """执行排产 → 只存预览记录。

    body: {"policy_id": 1}（可空，空则用默认策略）
    返回：预览记录 + 方案明细（前端拿去画甘特图）
    """
    from . import scheduling
    from .models import ScheduleRun, SchedulingPolicy

    pid = request.data.get("policy_id")
    if pid:
        policy = SchedulingPolicy.objects.filter(pk=pid).first()
        if policy is None:
            return Response({"detail": f"策略 {pid} 不存在"}, status=400)
    else:
        policy = (SchedulingPolicy.objects.filter(is_default=True).first()
                  or SchedulingPolicy.objects.first())
        if policy is None:
            return Response(
                {"detail": "还没有任何排产策略。请先建一条（或运行 "
                           "seed_scheduling_policies 灌入内置策略）"}, status=400)

    # 支持三种范围（2026-10-19 用户要求"单工单 / 多选 / 全选"都能排）：
    #   · 传 wo_ids → 只排这几张（工单行上的「排产」按钮、列表多选都用这条）
    #   · 不传      → 排全部未开始工单（排产页的"开始排产"）
    # 两种范围走**同一个端点**而不是拆两个：排产逻辑完全一样，
    # 拆开只会让"为什么这两处结果不一样"变成新的疑问。
    base_qs = (visible_work_orders()
               .filter(status=WoStatus.NOT_STARTED)
               .select_related("product", "route", "sales_order")
               .order_by("-priority", "plan_end", "wo_no"))

    # **全量排产只碰"没有手工派工"的工单**（2026-10-19 语义修正）。
    #
    # 判据从"看配置"改成"看事实"：原来读 WorkOrder.schedule_mode（一个下拉框），
    # 现在读**派工单的来源** —— 存在一张不带 schedule_run 的派工单，就说明
    # 这张单的机台是有人手工派过的（客户指定机台 / 试模 / 已跟班组口头约定）。
    # 这类计划被自动排产悄悄改掉不会有任何报错，等现场发现时料都备好了。
    #
    # ⚠ 但**用户明确指定 id** 时不拦：他点的是那张单的「自动排产」，
    # 意图就是"这次帮我排一下"，这时再拿事实挡他等于系统替他做主。
    # 这条判据的作用是"别在我没要求时动它"，不是"永远不许排"。
    auto_qs = (base_qs
               .annotate(has_manual_dispatch=Exists(
                   DispatchList.objects.filter(
                       work_order=OuterRef("pk"), schedule_run__isnull=True)))
               .filter(has_manual_dispatch=False))

    raw_ids = request.data.get("wo_ids")
    if raw_ids:
        try:
            ids = [int(x) for x in raw_ids]
        except (TypeError, ValueError):
            return Response({"detail": "wo_ids 必须是工单 id 数组"}, status=400)
        if not ids:
            return Response({"detail": "wo_ids 不能是空数组（要用全部请不传该参数）"},
                            status=400)
        # 只保留"未开始"的：传进来的已开工工单**静默丢弃**会让用户以为
        # "我选的那张排了却没看到结果"。所以显式回报被跳过的。
        # 指定 id 时不过滤 schedule_mode（原因见上面 auto_qs 的注释）
        found = {w.id: w for w in base_qs.filter(pk__in=ids)}
        not_started = [w for wid in ids if (w := found.get(wid))]
        skipped_ids = [wid for wid in ids if wid not in found]
        if not not_started:
            return Response({
                "detail": f"选中的 {len(ids)} 张工单都不是「未开始」状态，"
                          f"已开工的计划不能被排产覆盖",
                "skipped_ids": skipped_ids,
            }, status=400)
        wos = not_started
    else:
        skipped_ids = []
        wos = list(auto_qs)
        # 被"已有手工派工"挡掉的张数：要在响应里说出来。
        # 只报"排了 18 张"而不提"还有 6 张因为有手工派工没排"，
        # 用户会以为排产漏了。
        manual_skipped = (base_qs
                          .annotate(has_manual_dispatch=Exists(
                              DispatchList.objects.filter(
                                  work_order=OuterRef("pk"),
                                  schedule_run__isnull=True)))
                          .filter(has_manual_dispatch=True).count())
        skipped_ids = []

    if not wos:
        return Response({"detail": "没有未开始的工单，排产没有对象"}, status=400)

    # 候选池与"车间机型报告的"必须同源（一次查询算完两者），否则会出现
    # "报告说没过滤、池子却少了几台"这种自相矛盾的响应。
    pools, type_report = _candidate_pools()
    purity = _type_purity_fields(type_report)

    # 已有派工单的工单（口径见 _existing_dispatch_summary）：**一次算完**，
    # 响应里既给按 id 的字典（前端好查），也给排好序的清单（好渲染提示）。
    existing_raw = _existing_dispatch_summary([w.id for w in wos],
                                              only_scheduled=True)
    existing_list = [
        {"wo_id": w.id, "wo_no": w.wo_no,
         "count": existing_raw[w.id]["count"],
         "in_progress": existing_raw[w.id]["in_progress"],
         "by_status": existing_raw[w.id]["by_status"]}
        for w in wos if w.id in existing_raw
    ]
    try:
        run, res = scheduling.run_preview(
            policy=policy, workorders=wos,
            machines_by_workshop=pools,
            operator=request.user.username,
            equivalence_extra=purity)
    except scheduling.SolverUnavailable as exc:
        # **503 而不是 500**：环境缺件不是"系统 bug"。
        # 500 会被统一兜底改成"服务器内部错误，请联系管理员"——
        # 把"装个包就好"说成"找管理员"，用户只能等。
        # 这里把「缺什么、怎么装」原样告诉前端。
        return Response({
            "code": 50300,
            "message": str(exc),
            "data": None,
            "detail": str(exc),
        }, status=503)

    return Response({
        "run_id": run.pk,
        "status": run.status,
        "solver_status": res["status"],
        "objective": res["objective"],
        "objective_value": res["value"],
        "solve_ms": res["solve_ms"],
        "wo_count": res["wo_count"],
        "op_count": res["op_count"],
        "note": run.note,
        # ---------- 机台等价性（2026-10-24）----------
        # 这三个字段回答的是"这次排产选机台的依据有多硬"，口径见
        # mes/scheduling.py::machine_assignment_basis / workshop_ambiguity。
        # 三个都给，缺一个就会让人得出错的结论：
        #   · 只给 basis 不说哪些车间有歧义 → 以为"全程无依据"；
        #   · 只给 workshop_ambiguous 不说 basis → 以为"歧义只影响个别车间"，
        #     实际是整次排产的机台分配都没有依据。
        # ⚠ capacity_truncated 是**事实陈述不是错误**：展示成 warning，
        # 不许因此拦住排产（拦住等于把"交期偏悲观"升级成"排不出来"）。
        "machine_assignment_basis": res["machine_assignment_basis"],
        "workshop_ambiguous": res["workshop_ambiguous"],
        "capacity_truncated": res["capacity_truncated"],
        # 候选池机型过滤的**如实上报**（口径见 _workshop_major_types / _type_purity_fields）：
        #   machine_type_polluted —— True/False/**null** 三态（null = 无观测）
        #   workshop_majority     —— 车间明细（哪个车间、众数是什么、占比多少、是否过滤）
        # 这两个字段配合 "capacity_truncated" 才能拼出完整画像：
        # 池子里有没有错机台（polluted）、模型看到的比车间少不少（truncated）、
        # 选机台有没有依据（basis）。任意一个缺失，读的人都会得出偏乐观的结论。
        "machine_type_polluted": purity["machine_type_polluted"],
        "workshop_majority": purity["workshop_majority"],
        # 未排清单：`skipped` 是**结构化**的（wo_no / reason_code / step_name / reason），
        # `skipped_summary` 是一句人话汇总。两个都给，原因：
        #   · 只给逐条明细 —— 20 张单的时候没人读，而"排完了"和
        #     "排完了但少排了 3 张"在界面上长得一样（这正是"看到已应用就以为排完了"的成因）；
        #   · 只给汇总   —— 想知道是哪张单、卡在哪道工序的人查不到。
        # `reason` 保持原有中文文案不变（前端弹窗读的就是它），`reason_code` 是新增的
        # 机器可判字段，老前端不认识会直接忽略，不会坏。
        "skipped": res["skipped"],
        "skipped_summary": res["skipped_summary"],
        # 因状态不是"未开始"而被排除的工单 id（用户选了但没能排）
        "skipped_ids": skipped_ids,
        # ---- 已有派工单的工单（2026-10-26 用户要求：已排产的只能预览）----
        # 预览照常算（用户要能在预览里看到"这单现在派给谁、干到哪一步"），
        # 但**应用**会被后端拒绝（见 scheduling_apply 的前置校验）。
        # 把事实提前交给前端，让它把【应用】置灰并说明原因 ——
        # 让用户点了才被拒，是最容易让人以为"系统坏了"的做法。
        "existing": existing_raw,          # {wo_id(str): {count, by_status, in_progress}}
        "scheduled_wo": existing_list,     # [{wo_id, wo_no, count, in_progress}]
        # 因标了"人工排产"而没被纳入的张数（只在全量排产时有值）
        "manual_skipped": (manual_skipped if not raw_ids else 0),
        # TOC M4 ③：约束段缓冲时间基准 + 冻结区留痕（随 ScheduleRun 落库的同一份）。
        "toc_basis": res.get("toc_basis") or run.toc_basis or {},
        "rows": res["rows"],
        # 绝对时间基准：前端画甘特图时用它把"分钟偏移"换算成时刻。
        # 与 rows 一起下发而不是让前端各自 new Date()，否则两边差几秒。
        "base_time": timezone.localtime().isoformat(),
    })


def _as_wo_id(value):
    """把 result 快照里的 ``wo_id`` 洗成 int；洗不出来返回 None。

    历史快照里可能是 ``12`` / ``"12"`` / ``None``。apply 里直接拿它当主键用，
    所以这里多收一种"数字字符串"，而不是按 int 严格判 —— 严格判会让一条
    老记录整条判不出归属，于是车间用户**看不到自己的排产**，且不报错。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _run_wo_ids(run):
    """一条 ``ScheduleRun.result`` 快照里涉及的全部工单 id（脏数据跳过）。"""
    ids = set()
    for row in run.result or []:
        if not isinstance(row, dict):
            continue
        wo_id = _as_wo_id(row.get("wo_id"))
        if wo_id is not None:
            ids.add(wo_id)
    return ids


def _run_fully_visible(run):
    """写操作（apply / discard）前的数据范围校验：**整条 run 都必须在范围内**。

    为什么写要求"全部可见"，而读（list / detail）只要求"至少一条可见"：
    写是原子的 —— 混合 run 一旦放行，要么把别的车间的派工单一起改掉，
    要么只改自己那半张（**静默丢弃**，现场拿到的是一张做了一半的计划）。

    判不出归属（result 为空 / 全是脏数据 / 没有 wo_id）时返回 False：
    判不出来就不给写。漏给一次有人会来问，错给一次没人知道。
    """
    if visible_workshops() is None:      # 不限车间（管理层 / 超管）
        return True
    wo_ids = _run_wo_ids(run)
    if not wo_ids:
        return False
    return (visible_work_orders(WorkOrder.objects.filter(pk__in=wo_ids))
            .count() == len(wo_ids))


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scheduling_apply(request, pk):
    """把预览结果**应用到派工单**（用户确认后才走这一步）。

    做四件事，全在一个事务里：
      1. 按 (工单, 工序) 找已有派工单，更新机台与计划起止；
         没有就新建一张（plan_qty = 工单计划量，与自动派工口径一致）；
      2. 历史遗留的「没挂工序」的派工单**认领**过来（补挂工序后更新），
         而不是另建一张 —— 否则同一道工序会有两张单；
      3. 把 ScheduleRun.status 改成 applied；
      4. 记 applied_at 与操作人。

    ⚠ 前置校验：只允许对**未开始**的工单应用。
    已开工/已完工的计划是既成事实，改它等于篡改历史
    （而且报工流水、入库流水都按原计划产生过）。

    ⚠ 数据范围（2026-10-21 补）：判据与 ``scheduling_readiness`` /
    ``scheduling_overview`` / ``scheduling_run_detail`` 同一套 ——
    ``visible_work_orders()``。越权回 **404**（不是 403：403 等于确认 id 存在）。
    校验位置在**任何写操作之前**：这条路径会 create/update ``DispatchList``
    （按 (工单, 工序) 认领或新建，并写入机台与 plan_start/plan_end）
    并把 run 标成 applied，进了事务再判就只剩回滚这一条路。

    ⚠ 更正（2026-10-29）：本函数的 docstring 原来写"会 create/update
    ``WorkOrderTask``"，但**全仓没有 ``WorkOrderTask`` 这个模型**
    （``grep -rn "class WorkOrderTask"`` 命中 0）。这条幽灵表名会让人以为
    有一个"工单-任务"中间表可以复用（PM 模块设计时就差点被它带偏）。
    真实写入对象是 ``DispatchList``，见上面四步。
    """
    from mdm.models import Machine, MachineStatus

    from .models import ReportRecord, ScheduleRun

    run = ScheduleRun.objects.filter(pk=pk).first()
    if run is None:
        return Response({"detail": "排产记录不存在"}, status=404)
    if run.status != "preview":
        return Response(
            {"detail": f"这条排产记录是「{run.get_status_display()}」，"
                       f"不能重复应用"}, status=400)
    if not run.result:
        return Response({"detail": "这条记录没有排产方案（求解可能未成功）"},
                        status=400)
    # 数据范围：必须在下面任何一条写操作之前判（见 docstring）
    if not _run_fully_visible(run):
        return Response({"detail": "排产记录不存在"}, status=404)

    base = timezone.localtime()
    created = updated = claimed = 0
    blocked = []

    # 按工单分组再逐单处理：排产结果是"一行一道工序"，同一张工单会出现好几次。
    # 原来逐行 select_for_update 重取工单，还会把同一张工单重复写进 blocked
    # （4 道工序 → 4 条一模一样的"已开工"），提示里的数字因此虚高。
    by_wo = {}
    for row in run.result:
        by_wo.setdefault(row["wo_id"], []).append(row)

    # ---- 已排产的工单**只允许预览**，不许再次应用（2026-10-26 用户要求）----
    #
    # 事故形状：一张工单排过产（自动派工生成的派工单带 schedule_run），
    # 再点一次「自动排产 → 应用」，原有派工单被**悄悄改机台、改时间**，
    # 而车间可能已经按原计划开工、甚至完工入库 —— 现场与系统当场对不上，
    # 而且没有任何提示说"你刚刚改掉了正在执行的计划"。
    #
    # 校验放在**任何写操作之前**：进了事务再判就只剩回滚这一条路。
    # 为什么不"跳过有派工单的那几张、只应用其余的"：
    # 用户点的是"应用这次排产结果"，悄悄少写几张，他拿到的是**半个计划**，
    # 而界面上看起来"应用成功" —— 那比直接拒绝更危险。
    existing = _existing_dispatch_summary(list(by_wo.keys()), only_scheduled=True)
    if existing:
        total = len(existing)
        in_prod = sum(1 for info in existing.values() if info["in_progress"])
        wo_nos = list(WorkOrder.objects.filter(pk__in=list(existing.keys()))
                      .values_list("wo_no", flat=True))[:5]
        # ⚠ 文案里提到的每个动作都必须在系统里真的存在（硬约束 37）：
        #   "删除派工单"有按钮（report_count=0 时）；"完工"有按钮；
        #   "入库"在 WMS 页。**不写"一键撤回"** —— 本版本没有这个功能，
        #   写上去就等于让用户去找一个不存在的按钮。
        detail = (
            f"这 {total} 张工单已经有派工单，**已排产的只能预览、不能再次应用**"
            f"（{'、'.join(wo_nos)}{'…' if total > 5 else ''}）。"
            f"要重新排产，请先撤回派工单：未开工的派工单在「派工单」页删除；"
            f"已开工或已完工的 {in_prod} 张属于既成事实，"
            f"需先完工入库、核对完产量再重排。"
        )
        return Response({
            "detail": detail,
            "code": 40001,
            "blocked_wo": [{"wo_id": k, "count": v["count"],
                            "in_progress": v["in_progress"]}
                           for k, v in existing.items()],
        }, status=400)

    with transaction.atomic():
        for wo_id, rows in by_wo.items():
            wo = WorkOrder.objects.select_for_update().filter(pk=wo_id).first()
            if wo is None:
                continue
            if wo.status != WoStatus.NOT_STARTED:
                blocked.append({
                    "wo_no": wo.wo_no,
                    "reason": f"工单当前是「{wo.get_status_display()}」，"
                              f"已开工的计划不能再被排产覆盖",
                })
                continue

            # 排产预览按工序序号生成；应用前若路线被调整，序号可能指向
            # 另一道工序。整单跳过，要求重新预览，避免派错工序。
            from .route_signature import route_signature, snapshot_steps
            route_steps = list(wo.route.steps.all()) if wo.route_id else []
            current_steps = {step.seq: step.name for step in route_steps}
            current_signature = route_signature(route_steps)
            if wo.route_snapshot and snapshot_steps(route_steps) != wo.route_snapshot.get('steps'):
                blocked.append({
                    'wo_no': wo.wo_no,
                    'reason': '工单已派工，当前工艺路线与派工时不一致，请核对后新建工单。',
                })
                continue
            if any((row.get('route_signature') and row['route_signature'] != current_signature) or
                   row.get('step_seq') not in current_steps or
                   (row.get('step_name') and current_steps[row['step_seq']] != row['step_name'])
                   for row in rows):
                blocked.append({
                    'wo_no': wo.wo_no,
                    'reason': '工艺路线已变化，请重新生成排产预览。',
                })
                continue

            # 机台可用性**二次校验**（2026-10-19 用户要求：排产要校验设备状态）。
            #
            # 预览与应用之间可能隔了几分钟：机台刚被标成故障 / 进保养。
            # 把计划排到故障机上不会报任何错，只会到车间才发现做不了 ——
            # 而且这时候工单已经"有主了"，现场会以为是设备临时坏，去查错方向。
            #
            # 判据与求解端**完全一致**（running / standby）。两边不一致的话，
            # 会出现"排的时候能用、应用时又说不能用"的自相矛盾。
            #
            # ⚠ 一张工单任意一道工序的机台不可用 → **整单不落库**。
            # 只写一半的计划比不写更糟：现场拿到的是一张做不下去的派工单，
            # 还得有人去判断缺的是哪半张。
            machine_ids = {r["machine_id"] for r in rows if r.get("machine_id")}
            usable = set(Machine.objects
                         .filter(pk__in=machine_ids,
                                 status__in=[MachineStatus.RUNNING,
                                             MachineStatus.STANDBY])
                         .values_list("pk", flat=True))
            bad_rows = [r for r in rows if r.get("machine_id") not in usable]
            if bad_rows:
                parts = []
                for r in bad_rows[:3]:
                    m = Machine.objects.filter(pk=r.get("machine_id")).first()
                    parts.append(
                        f"「{r.get('step_name') or r.get('step_seq')}」的 "
                        f"{getattr(m, 'code', r.get('machine_id')) or '—'}"
                        f"（{m.get_status_display() if m else '机台已不存在'}）")
                blocked.append({
                    "wo_no": wo.wo_no,
                    "reason": "机台不可用，整单未落库：" + "、".join(parts),
                })
                continue

            # 与人工派工统一：只有通过整单校验后，才在同一事务中固定末道。
            DispatchList.freeze_terminal_for_first_dispatch(wo)

            # 历史遗留派工单：step 为空的旧行（早于"派工单挂工序"的改造）。
            # 它们按 (工单, 工序) 永远查不到，于是每次应用都新建一张 ——
            # 实测 WO-20261019-0003 应用后从 3 张变成 7 张：同一道工序两张单、
            # 派工量虚增，而旧单的机台/计划一个字没动。
            # 用户看到的就是「点了应用但没排上」。所以这里按
            # "单号顺序 ↔ 工序顺序"把它们认领过来。
            legacy = list(DispatchList.objects
                          .filter(work_order=wo, step__isnull=True,
                                  status__in=[DispatchStatus.PENDING,
                                              DispatchStatus.ASSIGNED])
                          .order_by("dispatch_no"))
            # 红线：**报过工的旧行不认领**。那上面已经有产量事实，
            # 改它的工序归属等于篡改历史（报工流水的追溯链会断）。
            reported = set(ReportRecord.objects
                           .filter(dispatch_id__in=[x.pk for x in legacy])
                           .values_list("dispatch_id", flat=True))
            used = set()

            for row in rows:
                start = base + datetime.timedelta(minutes=row["start"])
                end = base + datetime.timedelta(minutes=row["end"])

                # 派工单按 (工单, 工序) 唯一确定：同一道工序在同一时刻只该有一张。
                # ⚠ 用 `step__seq`（工序序号）而不是 step_id ——
                # 排产结果里存的是 seq（人看得懂的"第几道"），
                # 派工单存的是 step 外键 id，两者不是一回事，直接比会永远查不到。
                d = (DispatchList.objects
                     .filter(work_order=wo, step__seq=row["step_seq"])
                     .first())
                if d is None:
                    # 认领一张没挂工序的旧行（跳过已报工的、本轮已用过的）
                    d = next((x for x in legacy
                              if x.pk not in used and x.pk not in reported), None)
                    if d is not None:
                        # 顺手把工序补上：认领之后它就能被 step__seq 认出来，
                        # 下次排产走正常路径 —— 自愈，而不是每次都靠猜。
                        d.step_id = _step_id_of(wo, row["step_seq"])
                        claimed += 1
                if d is None:
                    # 没有就建一张：计划量取"工单计划量"（与自动派工一致：
                    # 每道工序都按整批派，工单口径只认末道，见 report_progress）
                    d = DispatchList(
                        # 派工单号 = 工单号 + 两位序号，所以必须把工单传进去。
                        # 这里逐个 save（不是 bulk_create），所以循环里调 next_no
                        # 每次都能查到上一张刚落库的单，序号自然递增，不会重号。
                        dispatch_no=DispatchList.next_no(wo),
                        work_order=wo,
                        step_id=_step_id_of(wo, row["step_seq"]),
                        plan_qty=wo.plan_qty, status=DispatchStatus.PENDING)
                    created += 1
                else:
                    updated += 1
                used.add(d.pk)
                d.machine_id = row["machine_id"]
                d.plan_start = start
                d.plan_end = end
                # 记下"这张派工单的计划来自哪次排产" —— 界面上的 AUTO 角标靠它。
                # 已存在的派工单也覆盖：这次排产确实改了它的计划，
                # 来源就该是这次（角标表示"当前计划是谁定的"，不是"第一次是谁定的"）。
                d.schedule_run = run
                d.remark = (d.remark or "")[:200] + f" [排产#{run.pk}]"
                d.save()

        run.status = "applied"
        run.applied_at = timezone.now()
        run.save(update_fields=["status", "applied_at"])

    return Response({
        "run_id": run.pk, "status": run.status,
        "created": created, "updated": updated, "claimed": claimed,
        "blocked": blocked,
        "detail": f"已应用：新建派工单 {created} 张，更新 {updated} 张"
                  + (f"（其中 {claimed} 张是没挂工序的历史单，已补挂工序）"
                     if claimed else "")
                  + (f"；{len(blocked)} 张工单被跳过："
                     + "；".join(b["reason"] for b in blocked[:2])
                     if blocked else ""),
    })


def _step_id_of(wo, seq):
    """工序序号 -> 工序 id（派工单存的是 step 外键）。"""
    if not wo.route_id or not seq:
        return None
    return (wo.route.steps.filter(seq=seq)
            .values_list("pk", flat=True).first())


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def scheduling_discard(request, pk):
    """放弃一条预览（留痕，不删记录）。

    ⚠ 数据范围同 ``scheduling_apply``：判据 ``visible_work_orders()``，
    越权 404，且判在 ``run.save()`` **之前**。
    放弃虽然只改 run 自身的状态，但它同样是写 —— 让车间账号放弃掉一条
    全厂排产，管理层那边会看到"这次排产被放弃了"，而不知道是谁为什么。
    """
    from .models import ScheduleRun

    run = ScheduleRun.objects.filter(pk=pk).first()
    if run is None:
        return Response({"detail": "排产记录不存在"}, status=404)
    if not _run_fully_visible(run):
        return Response({"detail": "排产记录不存在"}, status=404)
    if run.status != "preview":
        return Response({"detail": f"「{run.get_status_display()}」的记录不能放弃"},
                        status=400)
    run.status = "discarded"
    run.note = (run.note or "")[:200] + f" [已放弃 by {request.user.username}]"
    run.save(update_fields=["status", "note"])
    return Response({"run_id": run.pk, "status": run.status,
                     "detail": "已放弃，派工单未做任何改动"})


# ============================================================
# 排产结果明细（甘特图数据源，2026-10-21）
# ============================================================
# ⚠ 一个必须先说清的口径差异（不然这张图一定画错）：
# `ScheduleRun.result` 里的 `start` / `end` **不是绝对时间，是"相对求解时刻的
# 分钟偏移"**（见 `mes/scheduling.py::solve_schedule` 的 docstring 原文：
# "start/end 是**相对 now 的分钟偏移**（不是绝对时间）—— 绝对时间留到展示/
# 应用时再换算"）。现网 71 条 run 实测全是 0/48 这种整数。
# 所以本接口做两件事，且**两件都做**：
#   1. 原样透传 `start`/`end`（分钟偏移，别把它当时间用）；
#   2. 换算成绝对时间 `start_at`/`end_at` 下发，并把换算用的基准
#      `base_time` 一起给前端 —— 不给基准，前端只能各自 `new Date()`，
#      两个浏览器差几秒，条形图会错位（这个坑 scheduling_run 里已踩过一次）。

#: `result` 每一行必须有的字段（缺了就跳过，不 500）。
#: 只列"画图必需"的三个：没有 start/end 定位不了条形，没有 machine_code
#: 归不了泳道。`wo_no`/`step_name`/`minutes` 缺了还能降级显示，
#: 而这三个缺一个就会画出一个位置错误的条形 —— 那比不画更糟。
SCHEDULING_OP_REQUIRED = ("start", "end", "machine_code")


def _as_minutes(value):
    """把 `result` 里的 start/end 洗成分钟整数；洗不出来返回 None（=脏数据）。

    `result` 是**历史 JSON 快照**，结构和类型都可能变过（现网 71 条、每条
    275~1081 字节，都是早期版本写的）。这里对 int / float / 数字字符串都收，
    对 None / dict / 乱码返回 None 交给调用方**跳过并计数** ——
    一条脏数据不该让整张甘特图 500，也不该被静默画到 1970 年。
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _scheduling_run_ops(run):
    """把 `run.result` 洗成可下发的 ops，返回 ``(ops, skipped)``。

    ``skipped`` = 缺必需字段 / 类型洗不出来的行数（脏数据，**跳过但要报数**）。
    越权过滤走调用方的 ``hidden``，**不在这里数**：
    脏数据是"这条历史记录本身有问题"，越权过滤是"权限"，
    两个数混成一个，运维就分不清该修数据还是该调权限。
    """
    ops, skipped = [], 0
    for row in run.result or []:
        if not isinstance(row, dict):
            skipped += 1
            continue
        if any(row.get(k) in (None, "") for k in SCHEDULING_OP_REQUIRED):
            skipped += 1
            continue
        start = _as_minutes(row.get("start"))
        end = _as_minutes(row.get("end"))
        if start is None or end is None:
            skipped += 1
            continue
        ops.append({
            "wo_id": row.get("wo_id"),
            "wo_no": row.get("wo_no") or "",
            "step_seq": row.get("step_seq"),
            "step_name": row.get("step_name") or "",
            "machine_id": row.get("machine_id"),
            "machine_code": row.get("machine_code"),
            "machine_status": row.get("machine_status") or "",
            "machine_status_display": row.get("machine_status_display") or "",
            "workshop": row.get("workshop") or "",
            # 原样透传（分钟偏移）；绝对时间在视图里补 start_at/end_at
            "start": start,
            "end": end,
            "minutes": _as_minutes(row.get("minutes")),
        })
    return ops, skipped


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def scheduling_run_detail(request, pk):
    """一条排产记录的**方案明细**（甘特图数据源，``GET .../runs/<pk>/``）。

    ## 为什么不复用 overview
    ``scheduling_overview`` 只回 run 的**元信息**（策略/目标/耗时/张数），
    一行 ops 都没有 —— 甘特图拿它画不出任何条形。两边职责分开：
    overview 是"最近排了哪些次"，本接口是"这一次具体排成了什么样"。

    ## 为什么要做容错（而不是直接 ``run.result`` 透传）
    ``result`` 是历史 JSON 快照，71 条里有 23 条是空结果、其余长度 275~1081
    字节，写它的代码在早期版本里改过结构。一条缺 ``end`` 的历史行会让整张
    甘特图 500 —— 而这条记录**在概览列表里看着完全正常**。
    所以逐行校验、跳过、把条数报出来（``skipped``），让用户知道
    "这条记录里有一部分行画不出来"，而不是让整页打不开。

    ## 空 ops 时 ``range`` 给 ``null``，**不给 1970 年**
    前端按 ``range`` 画时间轴。给 ``1970-01-01`` 会画出 56 年的时间跨度、
    整张图压成一条线，看起来像"排产排出去了几十年"。

    ## 数据范围
    判据与 ``scheduling_readiness`` / ``scheduling_overview`` 同一套：
    ``visible_work_orders()``（派工单所属车间）。**不能因为知道 pk 就读到
    别的车间的排产结果** —— 所以越权不是 403 而是 **404**：
    403 等于告诉对方"这个 id 存在"，那本身就是信息泄漏（同 apply/discard
    对不存在的 pk 的处理方式）。
    另外 ops 也按同一判据**逐行过滤**：一条跨车间的 run（管理层全厂排产）
    在车间用户眼里只应看到自己那几条，而不是整份方案。
    """
    from mdm.models import Machine

    from .models import ScheduleRun

    run = ScheduleRun.objects.select_related("policy").filter(pk=pk).first()
    if run is None:
        return Response({"detail": "排产记录不存在"}, status=404)

    raw = _scheduling_run_ops(run)

    # ---------- 数据范围（先算"我能看哪些工单"，再决定这条 run 给不给）----------
    visible_ids = None      # None = 不限车间（管理层/超管）
    if visible_workshops() is not None:
        wo_ids = {r["wo_id"] for r in raw[0] if r["wo_id"] is not None}
        if not wo_ids:
            # 一条 ops 为空（或全是脏数据）的记录判不出车间归属。
            # 判不出来就**不给**：漏计有角标可以补，错给不留痕。
            return Response({"detail": "排产记录不存在"}, status=404)
        visible_ids = set(
            visible_work_orders(WorkOrder.objects.filter(pk__in=wo_ids))
            .values_list("pk", flat=True))
        if not visible_ids:
            return Response({"detail": "排产记录不存在"}, status=404)

    ops, skipped, hidden = [], raw[1], 0
    for row in raw[0]:
        if visible_ids is not None:
            if row["wo_id"] not in visible_ids:
                hidden += 1
                continue
        ops.append(row)

    # ---------- 绝对时间：base = created_at - solve_ms ----------
    # 为什么减 solve_ms：偏移以"求解开始时"的 now 为 0，而 created_at 是求解
    # **结束后**落库的时刻。不减就会整体偏一个求解耗时（长则十几秒）。
    # 这个换算是**重建**，不是原始事实 —— 误差上限就是 solve_ms，所以把
    # base_time 一起下发，让前端用同一个基准画，而不是各自 new Date()。
    base = run.created_at - datetime.timedelta(milliseconds=run.solve_ms or 0)

    def _iso_dt(dt):
        """本地时间 ISO（不带毫秒/时区后缀，与 ``wms`` 大屏 ``_iso`` 同格式）。

        全接口**只用这一种时间格式**：`range` 要靠 min/max 比较，
        而带微秒的 `isoformat()` 长度不固定（`.5` 比 `.376017` 短），
        字符串比较会得出错的 min —— 那种错不报错，只让时间轴画歪。
        """
        return timezone.localtime(dt).strftime("%Y-%m-%dT%H:%M:%S")

    def _at(minutes):
        return _iso_dt(base + datetime.timedelta(minutes=minutes))

    machine_ids, machine_codes = set(), set()
    for row in ops:
        row["start_at"] = _at(row["start"])
        row["end_at"] = _at(row["end"])
        # ⚠ 只收真正的 int / str：历史快照里 machine_id 可能是 "98" 或 None，
        # 直接丢进 `id__in=` 会 ValueError → 整页 500（脏数据又赢了一次）。
        mid = row["machine_id"]
        if isinstance(mid, int) and not isinstance(mid, bool):
            machine_ids.add(mid)
        if isinstance(row["machine_code"], str) and row["machine_code"]:
            machine_codes.add(row["machine_code"])

    # 泳道排序用它：按车间再按机台编码，同一车间的机台排在一起。
    # ⚠ 不套 scoped(Machine, ...)：这里的机台是从**已经过权限过滤的 ops** 里
    # 取出来的，再按车间过滤一次反而可能把某条 op 的机台漏掉，
    # 前端就拿到一个"有编码没名字"的泳道 —— 比多给一个机台名糟得多。
    machines = [{
        "id": m.id, "code": m.code, "name": m.name,
        "workshop": m.workshop,
        "workshop_display": m.get_workshop_display(),
    } for m in (Machine.objects
                .filter(Q(id__in=machine_ids) | Q(code__in=machine_codes))
                .order_by("workshop", "code"))]

    # 所有 ops 共用同一个 base，所以 min/max 直接取**分钟偏移**再换算一次：
    # 精确，且不用比字符串（见 _iso_dt 的注释）。
    if ops:
        range_ = {"start": _at(min(r["start"] for r in ops)),
                  "end": _at(max(r["end"] for r in ops))}
    else:
        range_ = None

    notes = []
    if skipped:
        notes.append(f"{skipped} 行历史方案数据缺字段或类型异常（需 "
                     f"{'/'.join(SCHEDULING_OP_REQUIRED)}），已跳过、未画入甘特图")
    if hidden:
        notes.append(f"{hidden} 行属于当前账号不可见的车间，已按数据范围过滤")

    return Response({
        "run": {
            "id": run.id, "status": run.status,
            "status_display": run.get_status_display(),
            "policy_name": run.policy.name,
            "objective": run.objective,
            "objective_value": run.objective_value,
            "solver_status": run.solver_status,
            "solve_ms": run.solve_ms,
            "wo_count": run.wo_count, "op_count": run.op_count,
            "note": run.note,
            # 机台等价性**快照**（求解当时的，不是现在重算的）。
            # 老记录（0015 迁移之前）是 `{}` —— 给空 dict 而不是 None：
            # 前端 `xxx.machine_assignment_basis` 拿到 undefined，正好表示"当时没记"，
            # 而 `null` 会被读成"记了，值是空"。两者对排查的含义不同。
            "equivalence": run.equivalence or {},
            "created_at": _iso_dt(run.created_at) if run.created_at else None,
            "applied_at": _iso_dt(run.applied_at) if run.applied_at else None,
        },
        "ops": ops,
        "machines": machines,
        "range": range_,
        # 绝对时间基准（= created_at - solve_ms）。前端画时间轴用它，
        # 不要各自 new Date() —— 两边差几秒，条形就会错位。
        "base_time": _iso_dt(base),
        "skipped": skipped,
        "hidden": hidden,
        # 本接口对数据的处理说明（与 run.note 是两件事：那个是排产时的说明）
        "note": "；".join(notes),
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def report_qr(request, pk):
    """报工记录的「入库二维码」：返回 SVG + 扫码链接 + 关键信息（2026-10-26）。

    为什么二维码由**后端**出 SVG，而不是前端引库：
    项目要能离线部署（不连 CDN）、也不引重框架；`qrcode` 是纯 Python，
    出 SVG 还不需要 Pillow。前端直接把 `svg` 塞进弹窗即可。

    扫码链接是 `mes/scan.py` 的签名令牌（7 天有效），**不带登录态** ——
    仓管拿手机扫的是这张纸，不该被要求先登录（理由与风险见 scan.py 头部）。

    权限：与其它接口一样按 `visible_work_orders()` 判可见性 ——
    车间账号能扫自己车间的报工，看不到别人的（越权一律 404，不确认存在性）。
    """
    from django.urls import reverse

    from . import scan
    from .scan_views import _context as scan_context

    report = (ReportRecord.objects
              .select_related("work_order", "work_order__product",
                              "work_order__sales_order", "dispatch", "dispatch__step")
              .filter(pk=pk).first())
    if report is None or not visible_work_orders().filter(
            pk=report.work_order_id).exists():
        return Response({"detail": "报工记录不存在"}, status=404)

    token = scan.report_token(report.pk)
    url = request.build_absolute_uri(reverse("scan-report", args=[token]))
    return Response({
        "url": url,
        "svg": scan.qr_svg(url),
        "expires_at": scan.expires_at().isoformat(),
        "info": scan_context(report),
    })


# ==================== 生产入库：待入库清单 + 按单号确认入库（2026-10-26） ====================
#
# 这两条端点存在的理由
# --------------------
# 完工入库从"自动收货"改成"只建单，等仓管确认"之后（见
# `mes/handlers.py::_receive_via_inbound_document`），"货在收货区等上架"
# 就成了常态。把货推完需要**两个入口**，因为两种人不在同一处：
#   · 现场：扫报工/派工单上的二维码（`mes/scan.py::confirm_inbound`）；
#   · 办公室/后台：手里拿一张打印的单子，只有单号。
# 两者共用 `wms.services.receive_all_and_putaway` —— 收货口径只有一份，
# 免得"扫码按应收收、人工按实收收"这种两处不一致（不一致不会报错，只是数不一样）。

#: 待入库 = 还没收完的状态。`draft` 也算：历史单可能停在草稿。
_PENDING_INBOUND_STATUS = ("draft", "confirmed", "receiving")


def _qty(value):
    """数量出参：整数不带小数尾巴。

    `Decimal("100") - Decimal("0.000")` 出来是 `100.000`，
    直接 str 给前端就是「待入库 100.000 个」—— 用户看不出这是几个，
    还得自己在脑子里数小数点。**只在有小数时保留小数**。
    """
    d = Decimal(str(value or 0))
    if d == d.to_integral_value():
        return str(d.quantize(Decimal("1")))
    return str(d.normalize())


def _inbound_orders_scoped():
    """可见范围内的入库单。车间范围收口与出入库管理页同一套（`scoped`）。"""
    from wms.models import InboundOrder

    return scoped(InboundOrder, "warehouse__workshop", shared=True)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def inbound_pending(request):
    """待入库的生产入库单清单（给「按单号入库」弹窗做候选提示）。

    为什么不返回全部入库单：仓管打开这个弹窗是为了"推一张卡住的单"，
    给他 17 张含采购来料的单只是噪音。只认 `biz_type='production'`，
    采购入库走自己的流程（来料检验），混进来会让人以为漏收了。
    """
    from wms.models import InboundOrder

    qs = (_inbound_orders_scoped()
          .filter(biz_type="production", status__in=_PENDING_INBOUND_STATUS)
          .select_related("warehouse")
          .prefetch_related("lines")
          .order_by("created_at"))

    rows, qty_total = [], Decimal("0")
    for o in qs:
        lines = list(o.lines.all())
        plan = sum((Decimal(str(l.plan_qty or 0)) for l in lines), Decimal("0"))
        received = sum((Decimal(str(l.received_qty or 0)) for l in lines),
                       Decimal("0"))
        qty_total += plan - received
        rows.append({
            "order_no": o.order_no,
            "status": o.status,
            "status_display": o.get_status_display(),
            "warehouse": o.warehouse.code if o.warehouse_id else "",
            "source_no": o.source_no or "",
            "line_count": len(lines),
            "plan_qty": _qty(plan),
            "received_qty": _qty(received),
            "pending_qty": _qty(plan - received),
            "material": lines[0].material_name if lines else "",
            "created_at": o.created_at.strftime("%Y-%m-%d %H:%M"),
        })
    return Response({"count": len(rows), "pending_qty_total": _qty(qty_total),
                     "rows": rows})


@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def inbound_confirm(request):
    """**按单号**确认入库：收货 + 上架 + 库存入账。body `{order_no: "IN-..."}`。

    为什么按单号而不是按数据库 id：仓管手里拿的是**打印出来的单子**，
    上面只有单号。要求他先回列表里翻出那一行，等于把"对着单子输 12 个字符"
    变成"在 17 行里找一个自己不认识的编号"。

    幂等：已经入完的单返回 `already=true` + 人话，**不当错误**。
    仓管会重复点（网络慢、单子多），把"已经入过"报成失败会让他以为系统坏了。

    流水归属：能追到派工单就记 `dispatch_step/派工单号` ——
    **同一批货不管从扫码还是从人工入库，流水都指向同一张派工单**；
    否则两种入口各记一套来源，对账时得按入口分两遍查。
    """
    from wms.models import InboundOrder
    from wms.services import receive_all_and_putaway

    order_no = (request.data.get("order_no") or "").strip()
    if not order_no:
        return Response({"detail": "请填写入库单号"}, status=400)

    order = (_inbound_orders_scoped()
             .filter(order_no__iexact=order_no)
             .select_related("warehouse").first())
    if order is None:
        # 找不到与"不在你的车间范围"共用一句话：不告诉调用方"这张单存在但不归你"
        # 以外的东西，也不假装成功。
        return Response({"detail": f"找不到入库单「{order_no}」，"
                                   f"或它不在你的车间范围内"}, status=404)
    if order.biz_type != "production":
        return Response({"detail": f"{order.order_no} 不是生产入库单"
                                   f"（{order.get_biz_type_display()}），"
                                   f"请到「出入库管理」按行收货"}, status=400)
    if order.status == "done":
        return Response({"already": True, "order_no": order.order_no,
                         "message": f"{order.order_no} 已经入完库了，无需再操作"})

    try:
        order, rows = receive_all_and_putaway(
            order, actor=request.user.username, executor="人工入库",
            ref_type="dispatch_step" if order.source_no else "inbound_order",
            ref_no=order.source_no or order.order_no)
    except ValueError as e:
        return Response({"detail": str(e)}, status=400)

    if not rows:
        return Response({"already": True, "order_no": order.order_no,
                         "message": f"{order.order_no} 没有待收的行"})
    return Response({
        "already": False,
        "order_no": order.order_no,
        "status": order.status,
        "status_display": order.get_status_display(),
        "rows": rows,
        "message": f"已入库 {order.order_no}：{len(rows)} 行，"
                   f"合计 {_qty(sum(Decimal(r['qty']) for r in rows))}",
    })
