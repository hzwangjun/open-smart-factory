"""物料搬运服务：拆单 / 提交 / 回执。

三条规则在这一层，不在视图也不在模型：
  1. 拆单按"线边优先"——线边仓的存在意义就是少搬一趟，先去立库是本末倒置；
  2. **不做跨系统事务**：每条调度单在自己的系统里原子完成，整体进度由状态记录；
  3. 回写业务字段一律用 executed_qty（WMS 可能只满足一部分）。
"""

import logging
from decimal import Decimal

from django.db import DatabaseError, transaction
from django.utils import timezone

from mds.adapters import WmsError, WmsNotConfigured, get_adapter
from mds.models import (BizType, DispatchDirection, DispatchStatus,
                        MaterialDispatch, SourceType)
from wms.models import Warehouse

logger = logging.getLogger(__name__)


class DispatchError(Exception):
    """调度业务异常（数量非法、无可用仓、申请失败等）。"""


def _dec(v):
    return Decimal(str(v or 0))


# ==================== 查可用量 ====================
def available_stock(material_code, workshop="", biz_type=BizType.ISSUE):
    """某个物料在各候选仓的可用量。

    返回 (lines, warnings)：
      lines    —— 正常拿到的库存行（含 is_local / zone / captured_at）
      warnings —— "某仓查不通"这类问题。**不能吞掉**：查不通不等于没库存，
                  混为一谈会让操作工以为仓库空了，白跑一趟或者误报缺料。
    """
    lines, warnings = [], []

    qs = Warehouse.objects.all()
    if biz_type == BizType.ISSUE:
        # 领料只能从原料/线边仓出，成品仓的货不能被"领"走
        qs = qs.exclude(wtype__in=["finished", "scrap"])
    elif biz_type == BizType.DELIVERY:
        qs = qs.filter(wtype="finished")
    if workshop:
        # 本车间的仓 + 全厂共用仓（workshop=""）
        qs = qs.filter(workshop__in=[workshop, ""])

    # 线边仓排前面：它是"就近取用"的那一层，立库是"兜底补货"的那一层
    for wh in sorted(qs, key=lambda w: (0 if w.wtype == "line_side" else 1,
                                        w.code)):
        adapter = get_adapter(wh)
        try:
            got = adapter.query_stock(material_code, [wh.pk], workshop=workshop)
        except WmsNotConfigured as e:
            warnings.append(str(e))
            continue
        except WmsError as e:
            warnings.append(f"{wh.code} 查询失败：{e}")
            continue
        for row in got:
            if row.quantity > 0:
                lines.append(row)
    return lines, warnings


# ==================== 拆单 ====================
@transaction.atomic
def create_issue_request(*, source_no, material_code, qty, workshop="",
                         material_name="", unit="",
                         source_type=SourceType.WORK_ORDER, actor="",
                         biz_type=BizType.ISSUE):
    """一次要货申请 → 拆成 1~N 条调度单（一条对一个仓）。

    返回 dict：
        request_no  本次申请的串号（多条单共用）
        dispatches  生成的调度单
        shortage    没分配完的数量（>0 表示料不够，业务上要报缺料）

    为什么先不原子提交而是先落 PENDING 单：
    跨仓/跨系统的执行不可能原子。先把"打算怎么满足"记录下来，
    再逐条执行 —— 中途失败时单据还在，人能看懂"哪一条没成、为什么"，
    而不是面对一个回滚得干干净净、什么都没发生的系统。
    """
    qty = _dec(qty)
    if qty <= 0:
        raise DispatchError("申请数量必须大于 0")

    lines, warnings = available_stock(material_code, workshop, biz_type)
    # 申请号走自己的序列（LA），不要从 MD 序列里"改名"借一个 ——
    # 那样会白白消耗 MD 的序号，单号出现跳号，对账的人会以为丢单了。
    from common.models import next_no

    request_no = next_no("LA")

    dispatches = []
    left = qty
    for line in lines:
        if left <= 0:
            break
        take = min(left, line.quantity)
        if take <= 0:
            continue
        wh = Warehouse.objects.get(pk=line.warehouse_id)
        d = MaterialDispatch.objects.create(
            dispatch_no=MaterialDispatch.next_no(),
            request_no=request_no,
            biz_type=biz_type,
            # 领料/发货 = 出库；完工入库/退料 = 入库
            direction=(DispatchDirection.OUTBOUND
                       if biz_type in (BizType.ISSUE, BizType.DELIVERY)
                       else DispatchDirection.INBOUND),
            source_type=source_type, source_no=source_no,
            workshop=workshop, warehouse=wh,
            # 库区必须跟着走：执行时靠它选库位（否则会扣到仓内第一个库位，
            # 表现为"账上有货却报缺料"）。line.zone 来自按 (仓,区) 聚合的
            # StockLine —— 区和数量是同一时刻、同一条查询出来的，不会错位。
            zone=line.zone or "",
            material_code=material_code,
            material_name=material_name or material_code,
            unit=unit, qty=take,
            status=DispatchStatus.PENDING,
            requested_at=timezone.now(),
            # 备注里带上库区：出问题时能一眼看出"这单是从哪个区要的货"
            # （原来只写仓，对账时要回查调度单才知道区）。
            remark=(f"库存来源：{line.warehouse_code}"
                    f"{('/' + line.zone) if line.zone else ''}"
                    + ("（外部 WMS）" if not line.is_local else "")),
        )
        dispatches.append(d)
        left -= take

    return {"request_no": request_no, "dispatches": dispatches,
            "shortage": left, "warnings": warnings}


# ==================== 提交（逐条执行） ====================
def submit(dispatch, actor=""):
    """提交一条调度单。**每次只处理一条**——这就是"不做分布式事务"的实现。

    返回 dispatch（原地更新）。失败时单据变 FAILED 并记原因，不抛给上层
    ——一条单失败不该让同批的其他单一起回滚。
    """
    if dispatch.is_local_source:
        # 所有本地调度都要锁住单据，避免并发或旧对象重复执行库存操作。
        # 派工领料额外与报工、投料使用同一把锁。
        from mes.models import DispatchList
        with transaction.atomic():
            if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.DISPATCH:
                DispatchList.objects.select_for_update().filter(dispatch_no=dispatch.source_no).first()
            if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.WORK_ORDER:
                from mes.models import WorkOrder
                WorkOrder.objects.select_for_update().filter(wo_no=dispatch.source_no).first()
            dispatch = MaterialDispatch.objects.select_for_update().select_related('warehouse').get(pk=dispatch.pk)
            if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.DISPATCH:
                _check_dispatch_issue_conflicts(dispatch)
            elif dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.WORK_ORDER:
                _check_work_order_issue_conflicts(dispatch)
            return _submit_dispatch(dispatch)
    return _submit_external(dispatch)


def _submit_external(dispatch):
    # 先持久化发送状态，网络调用期间不能让第二次提交或报工倒扣抢跑。
    from mes.models import DispatchList
    with transaction.atomic():
        if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.DISPATCH:
            DispatchList.objects.select_for_update().filter(dispatch_no=dispatch.source_no).first()
        if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.WORK_ORDER:
            from mes.models import WorkOrder
            WorkOrder.objects.select_for_update().filter(wo_no=dispatch.source_no).first()
        dispatch = MaterialDispatch.objects.select_for_update().select_related('warehouse').get(pk=dispatch.pk)
        if not dispatch.can_submit:
            raise DispatchError(f"调度单 {dispatch.dispatch_no} 已提交或结束，请核对执行结果。")
        if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.DISPATCH:
            _check_dispatch_issue_conflicts(dispatch)
        elif dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.WORK_ORDER:
            _check_work_order_issue_conflicts(dispatch)
        # 条件更新也防止 SQLite 不支持行锁时的重复占用。
        claimed = MaterialDispatch.objects.filter(pk=dispatch.pk, status=DispatchStatus.PENDING).update(
            status=DispatchStatus.SUBMITTED, fail_reason='')
        if not claimed:
            raise DispatchError(f"调度单 {dispatch.dispatch_no} 已提交，请勿重复操作。")
        dispatch.status = DispatchStatus.SUBMITTED

    try:
        wms_doc_no = get_adapter(dispatch.warehouse).submit(dispatch) or ''
    except WmsNotConfigured as error:
        MaterialDispatch.objects.filter(pk=dispatch.pk, status=DispatchStatus.SUBMITTED).update(
            status=DispatchStatus.FAILED, fail_reason=str(error)[:256])
    except Exception:
        # 超时不等于对方未接收；继续等待核对，不能自动重发。
        logger.exception('外部仓调度单 %s 发送结果未确认', dispatch.dispatch_no)
        MaterialDispatch.objects.filter(pk=dispatch.pk, status=DispatchStatus.SUBMITTED).update(
            fail_reason='发送结果未确认，请核对仓库系统后处理。')
    else:
        MaterialDispatch.objects.filter(pk=dispatch.pk, status=DispatchStatus.SUBMITTED).update(
            wms_doc_no=wms_doc_no, fail_reason='')
    dispatch.refresh_from_db()
    return dispatch


def _check_dispatch_issue_conflicts(dispatch):
    from django.db.models import Q
    from mes.models import DispatchList
    from mds.models import MaterialIssueLine
    from wms.models import MovementType, StockMovement

    if StockMovement.objects.filter(ref_type='dispatch_step', ref_no=dispatch.source_no,
                                    mtype=MovementType.OUTBOUND).exists():
        raise DispatchError('该派工单已发生报工倒扣，请先核对库存流水，不能重复调度领料。')
    if MaterialIssueLine.objects.filter(issue__dispatch_no=dispatch.source_no,
                                        issued_qty__gt=0).exists():
        raise DispatchError('该派工单已有投料领料，请先核对投料单，不能重复调度领料。')
    wo_no = DispatchList.objects.filter(dispatch_no=dispatch.source_no).values_list('work_order__wo_no', flat=True).first()
    if wo_no and MaterialDispatch.objects.filter(source_type=SourceType.WORK_ORDER, source_no=wo_no,
            biz_type=BizType.ISSUE, material_code=dispatch.material_code).filter(
            Q(status__in=[DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING]) | Q(executed_qty__gt=0)).exists():
        raise DispatchError('该工单的物料已有工单级调度领料，请核对后再领料。')


def _check_work_order_issue_conflicts(dispatch):
    """工单级领料缺少工序归属，已有同物料领用时不能再自动扣库。"""
    from mes.models import DispatchList
    from django.db.models import Q
    from mds.models import MaterialIssueLine
    from wms.models import MovementType, StockMovement
    dispatch_numbers = DispatchList.objects.filter(work_order__wo_no=dispatch.source_no).values_list("dispatch_no", flat=True)
    if MaterialDispatch.objects.filter(source_type=SourceType.DISPATCH, source_no__in=dispatch_numbers,
            biz_type=BizType.ISSUE, material_code=dispatch.material_code).filter(
            Q(status__in=[DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING]) | Q(executed_qty__gt=0)).exists():
        raise DispatchError('该工单的物料已有派工级调度领料，请核对后再领料。')
    if StockMovement.objects.filter(ref_type="dispatch_step", ref_no__in=dispatch_numbers,
                                    mtype=MovementType.OUTBOUND, material_code=dispatch.material_code).exists():
        raise DispatchError("该工单的物料已发生工序倒扣，请核对库存流水后再领料。")
    if MaterialIssueLine.objects.filter(issue__work_order_no=dispatch.source_no,
                                        material_code=dispatch.material_code, issued_qty__gt=0).exists():
        raise DispatchError("该工单的物料已有投料领料，请核对投料单后再领料。")


def _submit_dispatch(dispatch):
    if not dispatch.can_submit:
        if dispatch.is_open:
            raise DispatchError(f"调度单 {dispatch.dispatch_no} 已提交，请等待仓库执行结果。")
        raise DispatchError(f"调度单 {dispatch.dispatch_no} 已结束，不能重复提交")

    adapter = get_adapter(dispatch.warehouse)
    try:
        wms_doc_no = adapter.submit(dispatch)
    except WmsError as e:
        dispatch.status = DispatchStatus.FAILED
        dispatch.fail_reason = str(e)[:256]
        dispatch.save(update_fields=["status", "fail_reason", "updated_at"])
        return dispatch

    dispatch.wms_doc_no = wms_doc_no or ""
    if dispatch.is_local_source:
        # 本地仓提交即执行完（同一事务内扣减/增加库存 + 记流水）
        dispatch.status = DispatchStatus.DONE
        dispatch.executed_qty = dispatch.qty
        dispatch.finished_at = timezone.now()
    else:
        # 外部 WMS 只回单号，执行结果要等回执
        dispatch.status = DispatchStatus.SUBMITTED
    dispatch.save()
    return dispatch


def submit_request(request_no):
    """提交一次申请下的所有调度单，逐条独立成败。"""
    out = []
    for d in MaterialDispatch.objects.filter(
            request_no=request_no).order_by("id"):
        out.append(submit(d))
    return out


# ==================== 回执 ====================
@transaction.atomic
def apply_receipt(dispatch, executed_qty, wms_doc_no="", fail_reason=""):
    """接收外部 WMS 回执：更新执行量/状态。

    注意 executed_qty 可能 < qty（对方库存不足只发一部分）。
    这种情况状态仍是 DONE（这一次执行结束了），差额需要业务决定：
    是重新申请，还是当缺料上报。**不要自动补单** —— 自动补单会在
    库存紧张时反复重试，把对方的系统打得更紧。
    """
    executed = _dec(executed_qty)
    if not executed.is_finite():
        raise DispatchError("执行数量必须是有效数字")
    if dispatch.biz_type == BizType.ISSUE and dispatch.source_type == SourceType.DISPATCH:
        from mes.models import DispatchList
        DispatchList.objects.select_for_update().filter(dispatch_no=dispatch.source_no).first()
    dispatch = MaterialDispatch.objects.select_for_update().select_related('warehouse').get(pk=dispatch.pk)
    if dispatch.is_local_source:
        raise DispatchError("本地仓无需接收外部仓回执")
    if executed < 0 or executed > dispatch.qty:
        raise DispatchError("执行数量必须在零和申请数量之间，请核对回执")
    if dispatch.status in (DispatchStatus.DONE, DispatchStatus.FAILED):
        same = (dispatch.executed_qty == executed and
                (not wms_doc_no or dispatch.wms_doc_no == wms_doc_no) and
                dispatch.fail_reason == (fail_reason or '')[:256] and
                (dispatch.status == DispatchStatus.FAILED) == bool(fail_reason))
        if same:
            return dispatch
        raise DispatchError("调度单已有执行结果，回执内容不一致，请核对")
    if dispatch.status not in (DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING):
        raise DispatchError("调度单尚未提交或已取消，不能接收回执")
    dispatch.executed_qty = executed
    if wms_doc_no:
        dispatch.wms_doc_no = wms_doc_no
    if fail_reason:
        dispatch.status = DispatchStatus.FAILED
        dispatch.fail_reason = fail_reason[:256]
    else:
        dispatch.status = DispatchStatus.DONE
        dispatch.fail_reason = ""
        dispatch.finished_at = timezone.now()
    dispatch.save()
    return dispatch


def mark_failed(dispatch, reason):
    """把调度单标成失败（回执丢了、对方拒单等）。"""
    dispatch.status = DispatchStatus.FAILED
    dispatch.fail_reason = (reason or "")[:256]
    dispatch.save(update_fields=["status", "fail_reason", "updated_at"])
    return dispatch


def _user(actor):
    """用户名 → User 实例（脚本/命令可能没有登录用户，返回 None）。

    与 `wms/services.py::_user` 同款；这里单独一份是因为 mds 不 import wms.services
    的私有函数（那不是公开契约）。
    """
    if not actor:
        return None
    from django.contrib.auth.models import User

    return User.objects.filter(username=actor).first()


# ==================== 生产投料单（material issue note） ====================
#
# 与 MaterialDispatch 的分工见 `mds.models.MaterialIssue` 的类注释：
#   投料单 = 应投多少（BOM × 工序 × 计划量，**不扣库存**）
#   领料   = 实领多少（扣库存）
# 倒扣（backflush）保留为兜底：没领料就完工时按 BOM 反算。

def build_issue_lines(product, plan_qty, header=None):
    """按 BOM 算出"这道派工单要投哪些料、各多少"。

    返回 `[{operation, bom_line, material_code, material_name, unit, need_qty}]`，
    顺序：先按工序排序（`Operation.sort`），同工序内按 BOM 行 id。

    ## 三条口径

    1. **只取标了工序的 BOM 行**。没标工序的行照样返回（`operation=None`），
       但它不会被按工序倒扣，所以列在单上让人看见"这行还没有归属"。
    2. **单位折算**：`need = 净用量 × 计划量 / 根行数量`，先把两边单位折到同一基准
       —— 与 `mes/handlers.py::_backflush_for_operation` 同一套算法，
       否则"报工按个、BOM 根行按万个"会算出 200 倍的量。
    3. 根行数量为 0 / 单位不可折算时**直接报错**，不返回"0 张单"：
       一张空投料单看起来像"这个产品不用料"，现场会照它领 0。

    取哪个 BOM：该产品的**默认 BOM**（`Bom._default_header_by_product`），
    与工单选 BOM 同一口径 —— 不能让领料按 A 版本、倒扣按 B 版本。
    """
    from mdm.models import Bom, BomStatus
    from mdm.bom_lifecycle import production_header

    header = header or production_header(product)

    root = (Bom.objects.filter(product=product, header=header, parent__isnull=True)
            .order_by("pk").first())
    if root is None or not root.quantity:
        raise ValueError(
            f"{product.code} 没有 BOM 根行，算不出投料量（请先维护 BOM）")

    if header is not None and header.status != BomStatus.AUDITED:
        raise ValueError(
            f"{product.code} 的默认 BOM（{header.code} {header.version}）还没审核，"
            f"不能作为投料依据 —— 请先审核，或把已审核的版本设为默认")

    # 单位折算统一走 common.uom（2026-11-26）：改之前这里是第三份 _UNIT_BASE
    # 的副本，靠注释互相提醒"改一处要改另一处"。现在 common 是底层模块，
    # mds 直接 import 不会成环，副本可以删掉。
    from common.uom import convert

    try:
        qty_in_root_unit = convert(plan_qty, product.unit,
                                   root.unit or product.unit, product)
    except ValueError as error:
        raise ValueError(f"无法折算投料量：{error}")

    ratio = qty_in_root_unit / Decimal(str(root.quantity))

    rows = []
    lines = (Bom.objects.filter(product=product, header=header)
             .exclude(pk=root.pk).select_related("material", "operation"))
    for b in lines:
        code = b.material.code if b.material_id else (b.material_code or "").strip()
        if not code:
            continue                      # 空物料行（根行/坏数据）不投
        need = (Decimal(str(b.net_quantity())) * ratio).quantize(Decimal("0.001"))
        if need <= 0:
            continue
        rows.append({
            "operation": b.operation,
            "bom_line": b,
            "material_code": code,
            "material_name": b.material.name if b.material_id else b.material_name,
            "unit": b.unit or "",
            "need_qty": need,
        })
    rows.sort(key=lambda r: (r["operation"].sort if r["operation"] else 9999,
                             r["bom_line"].id))
    return rows


def _uom_factor(unit):
    """已废弃（2026-11-26）—— 换算统一走 `common.uom`。

    保留函数名只是为了不破坏可能的外部引用；实现改为委托，避免"改了这里忘那里"。
    原注释说"复制过来是因为 mes 依赖 mds，反向 import 会成环"——
    `common` 是底层模块，不存在这个环，所以第三份副本不再需要。
    """
    from common.uom import _unit_factor

    return _unit_factor(unit)


def _issue_rows_for_dispatch(dispatch, plan_qty):
    if dispatch.step_id is None:
        raise ValueError(f"派工单 {dispatch.dispatch_no} 没挂工序，算不出投料")
    product = dispatch.work_order.product
    from mdm.bom_lifecycle import production_header
    header = production_header(product, dispatch.work_order)
    rows = build_issue_lines(product, plan_qty, header=header)
    from mes.route_signature import execution_step
    step = execution_step(dispatch)
    operation_id = step.operation_id if step else None
    if not operation_id:
        raise ValueError('当前工序未配置工序类型，无法确定投料明细，请先完善工艺。')
    rows = [row for row in rows if row['operation'] and row['operation'].pk == operation_id]
    if not rows:
        raise ValueError(
            f"{product.code} 的 BOM 没有归属当前工序的可投物料，请核对 BOM 工序和用量。")

    return rows


def generate_issue_for_dispatch(dispatch, actor=""):
    """锁定工单与派工单后读取最新数量，避免与修改派工数量并发错位。"""
    from mes.models import DispatchList, WorkOrder

    with transaction.atomic():
        WorkOrder.objects.select_for_update().get(pk=dispatch.work_order_id)
        current = (DispatchList.objects.select_for_update()
                   .select_related("work_order__product", "step")
                   .get(pk=dispatch.pk))
        return _generate_issue_locked(current, actor=actor)


def _generate_issue_locked(dispatch, actor=""):
    """给一张派工单生成投料单（幂等）。返回 `(issue, created)`。

    什么时候生成：**开工那一刻**（`DispatchList.claim()` 之后）。
    为什么不在完工时：完工时料早就该领了；而投料单的用途就是"告诉现场要领什么"，
    生成晚于领料就没有意义。
    """
    from mds.models import IssueStatus, MaterialIssue, MaterialIssueLine

    exists = MaterialIssue.objects.filter(
        dispatch_no=dispatch.dispatch_no).first()
    if exists is not None:
        from mes.route_signature import execution_step
        step = execution_step(dispatch)
        if not step or not step.operation_id or exists.lines.exclude(operation_id=step.operation_id).exists():
            raise ValueError('已有投料单含未归属或不属于当前工序的物料，请先核对并处理原投料单。')
        return exists, False

    from mes.models import DispatchStatus
    from mes.services import work_order_report_block_reason
    if dispatch.status != DispatchStatus.DONE and work_order_report_block_reason(dispatch.work_order):
        raise ValueError("工单已完工，该派工不能再生成投料单，请先核对历史记录。")

    rows = _issue_rows_for_dispatch(dispatch, dispatch.plan_qty or 0)

    from common.models import next_no

    with transaction.atomic():
        issue = MaterialIssue.objects.create(
            issue_no=next_no("TL"),
            dispatch_no=dispatch.dispatch_no,
            work_order_no=dispatch.work_order.wo_no,
            workshop=dispatch.workshop or "",
            plan_qty=dispatch.plan_qty or 0,
            status=IssueStatus.CONFIRMED,
            remark=f"按默认 BOM 自动生成（{dispatch.get_workshop_display() if dispatch.workshop else ''}）",
            created_by=_user(actor),
        )
        for i, r in enumerate(rows, start=1):
            MaterialIssueLine.objects.create(
                issue=issue, seq=i, operation=r["operation"],
                bom_line=r["bom_line"], material_code=r["material_code"],
                material_name=r["material_name"] or "", unit=r["unit"],
                need_qty=r["need_qty"])
    return issue, True


def rebuild_unissued_issue(issue, actor=""):
    """按原计划量重新生成未领料的投料明细；已发生库存业务的单据不可重建。"""
    from django.db.models import Q
    from mes.models import DispatchList
    from mds.models import IssueStatus, MaterialIssue, MaterialIssueLine
    from wms.models import StockMovement

    with transaction.atomic():
        dispatch = (DispatchList.objects.select_for_update()
                    .select_related('step', 'work_order__product')
                    .filter(dispatch_no=issue.dispatch_no).first())
        issue = MaterialIssue.objects.select_for_update().get(pk=issue.pk)
        if not dispatch:
            raise ValueError('找不到对应派工单，无法重新生成。')
        if issue.status != IssueStatus.CONFIRMED or issue.lines.filter(issued_qty__gt=0).exists():
            raise ValueError('仅未领料且可领料的投料单可以重新生成。')
        if StockMovement.objects.filter(Q(ref_type='material_issue', ref_no=issue.issue_no) |
                                        Q(ref_type='dispatch_step', ref_no=issue.dispatch_no)).exists():
            raise ValueError('该投料单或派工单已有库存流水，不能重新生成。')
        if MaterialDispatch.objects.filter(
                Q(source_type=SourceType.DISPATCH, source_no=issue.dispatch_no) |
                Q(source_type=SourceType.WORK_ORDER, source_no=issue.work_order_no),
                biz_type=BizType.ISSUE).filter(
                Q(status__in=[DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING]) |
                Q(executed_qty__gt=0)).exists():
            raise ValueError('该派工单或工单已有领料调度，请先核对。')
        rows = _issue_rows_for_dispatch(dispatch, issue.plan_qty)
        issue.lines.all().delete()
        MaterialIssueLine.objects.bulk_create([
            MaterialIssueLine(issue=issue, seq=i, operation=r['operation'],
                bom_line=r['bom_line'], material_code=r['material_code'],
                material_name=r['material_name'] or '', unit=r['unit'], need_qty=r['need_qty'])
            for i, r in enumerate(rows, 1)])
        return issue


def issue_stock(issue, actor="", warehouse=None):
    """按投料单**实领并扣库存**：逐行把"应投 − 已领"扣掉。返回 (issue, rows, short)。

    - 库存不足的行**不阻断整单**：记进 `short`，其余行照常领。
      现场就是这样 —— 缺一个料不该让另外三个料也领不出来。
    - 已领满的行跳过（重复点"领料"不会重复扣）。
    - 扣库存统一走 `wms_service.outbound`，不自己写 Inventory：
      那里有"库存行 upsert + 流水落一条"的完整逻辑，复制一份早晚分叉。
    """
    from mds.models import IssueStatus, MaterialIssue
    from wms.models import MovementType, StockMovement
    # ⚠ `outbound_across` 是**模块级函数**，不是 `wms_service` 实例方法 ——
    # `wms_service = WmsService()` 里没有它，写成 wms_service.outbound_across
    # 会报 AttributeError（而且是在循环里 try 住的，表现成"库存只够 0"）。
    from wms.services import outbound_across

    rows, short = [], []
    with transaction.atomic():
        # 顺序与报工倒扣一致：先锁派工单，再锁投料单。
        from mes.models import DispatchList
        dispatch = DispatchList.objects.select_for_update().filter(
            dispatch_no=issue.dispatch_no).select_related('step', 'work_order').first()
        issue = MaterialIssue.objects.select_for_update().get(pk=issue.pk)
        if issue.status == IssueStatus.CLOSED:
            raise ValueError('投料单已关闭，不能继续领料，请核对单据状态。')
        if dispatch and dispatch.step_id:
            from mes.route_signature import execution_step
            step = execution_step(dispatch)
            if not step.operation_id or issue.lines.exclude(operation_id=step.operation_id).exists():
                raise ValueError('投料单包含未归属或不属于当前工序的物料，请先核对 BOM 和投料单。')
        from django.db.models import Q
        pending_materials = [line.material_code for line in issue.lines.all() if line.pending_qty > 0]
        if MaterialDispatch.objects.filter(source_type=SourceType.WORK_ORDER, source_no=issue.work_order_no,
                biz_type=BizType.ISSUE, material_code__in=pending_materials).filter(
                Q(status__in=[DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING]) | Q(executed_qty__gt=0)).exists():
            raise ValueError('该工单的物料已有工单级调度领料，请核对后再领料。')
        if MaterialDispatch.objects.filter(source_type=SourceType.DISPATCH,
                source_no=issue.dispatch_no, biz_type=BizType.ISSUE).filter(
                Q(status__in=[DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING]) |
                Q(status__in=[DispatchStatus.DONE, DispatchStatus.FAILED], executed_qty__gt=0)).exists():
            raise ValueError('该派工单已有调度领料，请先核对调度单，不能重复按投料单领料。')
        if StockMovement.objects.filter(ref_type='dispatch_step', ref_no=issue.dispatch_no,
                                        mtype=MovementType.OUTBOUND).exists():
            raise ValueError('该派工单已发生报工倒扣，请先核对库存流水，不能再次按投料单领料。')
        for line in issue.lines.select_related("operation").all():
            pending = line.pending_qty
            if pending <= 0:
                continue
            # 跨库位扣：同一批料常常散在几个库位，只扣"最大那一行"会
            # 出现"明明有料却报库存不足"（实测油墨 A-02 85 + A-01 45.9 要 109）。
            try:
                _, gap = outbound_across(
                    line.material_code, pending,
                    workshop=issue.workshop or "", unit=line.unit or "",
                    ref_type="material_issue", ref_no=issue.issue_no,
                    operator=actor,
                    remark=f"{issue.dispatch_no} 投料（{line.operation.name if line.operation_id else '未指定工序'}）")
            except DatabaseError:
                # 数据库异常须回滚整次领料，不能作为普通缺料继续处理。
                raise
            except Exception as e:            # 库存不足等：记下来，不影响其它行
                short.append(f"{line.material_code}（{e}）")
                continue
            if gap > 0:
                # 只领到一部分：把领到的量记上，缺口照实说
                got = pending - gap
                if got > 0:
                    line.issued_qty = Decimal(str(line.issued_qty or 0)) + got
                    line.save(update_fields=["issued_qty", "updated_at"])
                    rows.append({"line": line.pk, "material": line.material_code,
                                 "qty": str(got)})
                short.append(f"{line.material_code}（库存只够 {got}，差 {gap}）")
                continue
            line.issued_qty = Decimal(str(line.issued_qty or 0)) + pending
            line.save(update_fields=["issued_qty", "updated_at"])
            rows.append({"line": line.pk, "material": line.material_code,
                         "qty": str(pending)})

        issue.refresh_from_db()
        # 全部领满 → 已领料（按行判断，不看单据上的总数）
        if all(l.pending_qty <= 0 for l in issue.lines.all()):
            issue.status = IssueStatus.ISSUED
            issue.save(update_fields=["status", "updated_at"])
            if dispatch:
                from mes.handlers import reconcile_manual_issue_failure
                reconcile_manual_issue_failure(dispatch, issue)
    return issue, rows, short


# ==================== WMS 路由（2026-11-18，多套 WMS 支持）====================

class MoveRouteError(ValueError):
    """搬运路由失败：物料没配默认仓库、或仓库归属的 WMS 不存在。

    为什么用异常而不是回落到默认仓：
    料被搬到没有库位的地方，是现场事故；报错让人去配，只是几分钟的事。
    """


def resolve_move_target(material_code):
    """物料 → (默认仓库, 归属 WMS 编码)。多套 WMS 时据此决定任务发给谁。

    链路（用户 2026-11-18 定义）：
      Product.default_warehouse_code → Warehouse → Warehouse.wms_system_code

    :returns: (warehouse, wms_system_code)。wms_system_code 为空表示走内置 wms app。
    :raises MoveRouteError: 物料未配仓库，或仓库编码不存在。
    """
    from mdm.models import Product
    from wms.models import Warehouse

    code = (material_code or "").strip()
    if not code:
        raise MoveRouteError("物料编码为空，无法决定搬运目的地")

    p = Product.objects.filter(code=code).only("code", "name",
                                               "default_warehouse_code").first()
    if p is None:
        raise MoveRouteError(f"物料 {code} 不在物料信息里，请先在「物料信息」建档")
    wh_code = (p.default_warehouse_code or "").strip()
    if not wh_code:
        # 不猜：默认仓猜错就是把料搬错地方，比报错代价大得多
        raise MoveRouteError(
            f"物料 {code}（{p.name}）未配置默认存储仓库，"
            f"请在「物料信息」补充后再派搬运任务")

    wh = Warehouse.objects.filter(code=wh_code).first()
    if wh is None:
        raise MoveRouteError(
            f"物料 {code} 指向的仓库 {wh_code} 不存在，请核对「物料信息」的默认仓库")
    return wh, (wh.wms_system_code or "").strip()
