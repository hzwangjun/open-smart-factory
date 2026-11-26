"""工单完工入库的事件处理器（最终一致）。

为什么单独放 handlers.py
------------------------
工单完工要联动 WMS 增加成品库存，但如果在 WorkOrder.finish() 里直接
`from wms.services import wms_service`，mes 就硬依赖 wms 了：
以后想单独部署 MES、或者想在测试里只测工单状态机，都会被 WMS 拖住。
所以模型层只管状态流转，跨 app 的联动放在这里，由调用方显式触发。

为什么是"最终一致"而不是"强一致"
--------------------------------
入库失败（比如成品仓没配库位）不应该让工单回滚成"未完工"——
车间已经把活干完了，账却退回去，业务上说不通。
所以约定：**工单状态先落库，入库失败只记日志，事后补做**。
补做入口就是 /api/v1/mes/work-orders/{pk}/receive/ 。
"""

import logging

from common.dicts import label_of

from decimal import Decimal

from django.db import DatabaseError, transaction

from mdm.models import ProcessStep, StepOutputMode

from wms.models import Inventory, Location, MovementType, StockMovement
from wms.services import wms_service

logger = logging.getLogger(__name__)

# 工序完工是否**经过单据 + 任务**（收编 ①② 的开关）。
#
# 现在是 True：工序完工会「建入库单 → 确认收货 → 生成上架任务 → 自动完成」，
# 库存由单据驱动写入。
# 翻成 False 会退回旧行为：直接调 `wms_service.inbound/transfer` 写库存，
# 不产生入库单/移库单，也不产生上架/移库任务。
#
# 为什么留一个开关而不是直接改：基线快照（`wms/test_baseline_step_receipt.py`）
# 要在**不改一行**的前提下同时描述"收编前"和"收编后"两种事实。
# 开关被删掉或翻回去，基线会红 —— 那正是它该做的事。
#
# ⚠ 2026-10-26 修：上面这段注释原来写着"现在是 False / 收编时翻成 True"，
# 而实际值早就翻成 True 了 —— 注释在说反话。**代码里唯一比注释更可信的是值本身**，
# 但让人先读注释再被值推翻，等于每次都要重新判断一次谁对。
STEP_RECEIPT_EMITS_DOCUMENTS = True


def resolve_receipt_location(workshop):
    """解析工单完工后的默认成品入库库位（三级回退）。

    ① 该车间自己的成品仓的第一个库位；
    ② **全厂回退**：wtype='finished' 且 warehouse.workshop='' 的成品仓。
       这一级不是可选项 —— 当前种子数据里成品仓的 workshop 全是空字符串，
       没有它，完工入库 100% 失败；
    ③ 都没有 → 返回 None，由调用方记日志（不抛异常）。

    warehouse.workshop='' 表示"这个仓不属于任何车间、全厂共用"，
    与 common/scope.py 的规则 R0 是同一套语义。
    """
    base = (Location.objects.select_related("warehouse")
            .filter(warehouse__wtype="finished"))

    # ① 本车间的成品仓
    loc = base.filter(warehouse__workshop=workshop).order_by(
        "warehouse__code", "code").first()
    if loc:
        return loc

    # ② 全厂共用成品仓（workshop 为空）
    loc = base.filter(warehouse__workshop="").order_by(
        "warehouse__code", "code").first()
    if loc:
        logger.info("车间 %s 无专属成品仓，回退到全厂共用成品仓 %s",
                    workshop, loc.warehouse.code)
        return loc

    return None


def resolve_work_order_workshop(wo):
    """工单的**产出车间**：来自它的派工单，返回 ``(workshop, reason)``。

    工单自己已经没有 workshop 字段了（单据层级：派工才指定车间）。
    这里做的是"从派工单反推"，规则只有一条：

      * 派工单里**恰好一个**车间 → 用它；
      * **多个**车间 → 返回 ``(None, 原因)``，**不摊派**；
      * **零个**（还没派工）→ 返回 ``(None, 原因)``。

    为什么跨车间不摊派：一张工单先制布再淋膜时，两拨人各干一段，
    把它算进任何一个车间都是错的；而错法不报错（库存上不会有任何异常，
    只是某个车间的账里多了一批不该归它的货）。
    这与 `mdm/site_api.py` 的 `_resolve_attribution`（归属不唯一时不摊派）
    是同一条原则：**漏计有角标可以补，错计没有角标**。

    今天实测：40/40 张工单的派工单车间集合与原来的 `wo.workshop` 完全一致、
    且都是唯一值 —— 所以这条规则上线不会改变任何一张已有工单的归属。
    """
    workshops = sorted({d.workshop for d in wo.dispatches.all() if d.workshop})
    if len(workshops) == 1:
        return workshops[0], ""
    if not workshops:
        return None, "该工单还没有派工单，无法确定产出车间"
    # 日志里必须写清"几条派工单、分属哪几个车间"。
    # 只写"多车间"等于没写：将来有人查"为什么这单没归到车间"，
    # 看到"归属不唯一"仍然不知道是哪几个车间、几条单，还得再翻一次库。
    detail = "、".join(
        f"{ws}×{sum(1 for d in wo.dispatches.all() if d.workshop == ws)}"
        for ws in workshops)
    return None, (f"该工单有 {wo.dispatches.count()} 条派工单分属 "
                  f"{len(workshops)} 个车间（{detail}），归属不唯一")


def receive_for_work_order(wo, actor=""):
    """把工单的良品数量入到成品仓。

    只入**良品**：报废品不进成品仓（要进也是进废品仓，本次不做）。

    :return: (movement, err)
             movement 为 None 表示本次没有产生入库流水；
             err 是给前端看的中文原因，成功时为空字符串。
    """
    qty = Decimal(str(wo.good_qty or 0))
    if qty <= 0:
        msg = f"工单 {wo.wo_no} 良品数量为 0，无需入库"
        logger.info(msg)
        return None, msg

    # 工序级入库已接管时，**不允许**再整体入一次成品仓。
    #
    # 为什么这条必须有：制袋完工把成品入线边仓（待检），质检入库再把它转到 WH-FIN。
    # 如果工单完工时这里又按 good_qty 往 WH-FIN 加一遍，成品仓就有两份 ——
    # 而两份都不会报错，只是"仓库里凭空多了 100 件"。
    #
    # 判据是**数据**（路线上有没有配了产出的工序），不是"这条路线叫什么名字"。
    if wo.route_id:
        configured = (sum(s.get('output_mode') != StepOutputMode.NONE
                          for s in wo.route_snapshot.get('steps', []))
                      if wo.route_snapshot else
                      wo.route.steps.exclude(output_mode=StepOutputMode.NONE).count())
        if configured:
            msg = (f"工单 {wo.wo_no} 走的是工序级入库（路线 {wo.route.code} 有 "
                   f"{configured} 道工序配了产出），成品已在「质检入库」转入成品仓，"
                   f"不需要再整体入库")
            logger.info(msg)
            return None, msg

    with transaction.atomic():
        from mes.models import WorkOrder
        wo = WorkOrder.objects.select_for_update().select_related("product", "route").get(pk=wo.pk)
        qty = Decimal(str(wo.good_qty or 0))
        # ① 入库幂等：同一工单只允许产生一条入库流水。
        #    不判断的话，用户在完工页点两次"补做入库"，成品库存就会翻倍。
        exists = (StockMovement.objects
                  .filter(ref_type="work_order", ref_no=wo.wo_no,
                          mtype=MovementType.INBOUND)
                  .order_by("-id").first())
        if exists:
            # 注意这里**返回非空 err**：这是"已入库，本次跳过"的说明，
            # 不是失败。调用方（视图/测试）靠它区分
            # "新入库成功(err 为空)" 与 "命中幂等跳过(err 有说明)"。
            # 曾经返回空串，导致调用方无法提示用户"本次没有重复加库存"，
            # 用户会以为按钮没生效而连点。
            msg = f"工单 {wo.wo_no} 已入库（{exists.movement_no}），本次跳过"
            logger.info(msg)
            return exists, msg

        try:
            output_lots = _work_order_output_lots(wo, qty)
        except ValueError as exc:
            return None, str(exc)

        # 完工入库的车间**从派工单推**（工单本身没有车间了）。
        # 推不出来时（没派工 / 跨车间）不让它变成"随便挑一个车间"：
        # 仓位仍按全厂共用成品仓走，但库存的 workshop 记空串（全厂共用），
        # 并在日志里留下原因 —— 归属不唯一时，宁可不归属。
        workshop, why = resolve_work_order_workshop(wo)
        if workshop is None:
            # 成品入"全厂共用仓"不是归属失败，是**正确答案**：
            # 成品仓本来就不属于任何车间（所有成品仓的 workshop 都是空串）。
            # 跨车间工单的成品，恰恰不属于任何一个车间。
            logger.warning("工单 %s 完工入库：%s；成品入全厂共用成品仓，"
                           "库存车间记为空串（= 全厂共用，不是归属失败）",
                           wo.wo_no, why)
        location = resolve_receipt_location(workshop or "")
        if location is None:
            # ② 找不到库位只记日志，绝不抛异常 —— 抛了会把工单事务一起回滚
            msg = (f"工单 {wo.wo_no}（车间 {workshop or '未知'}）完工入库失败："
                   f"未配置成品仓库位，请先在【仓库库位】里建一个成品仓再补做入库")
            logger.error(msg)
            return None, msg

        try:
            # Savepoint is essential: failure of any lot must undo all preceding lots.
            with transaction.atomic():
                for lot in output_lots:
                    wms_service.inbound(
                        material_code=wo.product.code, material_name=wo.product.name,
                        location=location, quantity=lot["quantity"], batch_no=lot["batch_no"],
                        unit=wo.product.unit, workshop=workshop or "",
                        ref_type="work_order", ref_no=wo.wo_no, ref_name=wo.product.name,
                        operator=actor, remark=f"工单 {wo.wo_no} 完工入库")
        except Exception:                       # noqa: BLE001 - 有意兜住，避免回滚工单
            msg = f"工单 {wo.wo_no} 完工入库异常，请稍后补做"
            logger.exception(msg)
            return None, msg

        mv = (StockMovement.objects
              .filter(ref_type="work_order", ref_no=wo.wo_no,
                      mtype=MovementType.INBOUND)
              .order_by("-id").first())

    logger.info("工单 %s 完工入库 %s 到 %s", wo.wo_no, qty, location)
    return mv, ""


def _work_order_output_lots(wo, qty):
    from django.db.models import F, Q, Sum
    from mes.services import _last_step_id
    from mes.quality_batches import batch_totals, terminal_batches
    terminal = _last_step_id(wo)
    scope = Q(dispatch__isnull=True) | Q(dispatch__step__isnull=True)
    if terminal is not None:
        scope |= Q(dispatch__step_id=terminal)
    reports = wo.reports.filter(scope, reversed_at__isnull=True, good_qty__gt=0)
    expected_unit = label_of("uom", wo.product.unit)
    if any(label_of("uom", unit) != expected_unit for unit in
           reports.exclude(unit="").values_list("unit", flat=True).distinct()):
        raise ValueError("成品报工单位与产品单位不一致，无法入库，请先核对。")
    if not reports.filter(quality_batch__isnull=False).exists():
        if terminal_batches(wo).exists():
            raise ValueError("成品已建立质检批次，但没有对应的批次良品报工，请先核对。")
        return [{"batch_no": wo.wo_no, "quantity": qty}]
    if (reports.filter(quality_batch__isnull=True).exists()
            or reports.exclude(quality_batch__dispatch_id=F("dispatch_id")).exists()
            or reports.exclude(quality_batch__work_order_id=wo.pk).exists()):
        raise ValueError("成品报工批次不完整或不属于对应派工，请先核对。")
    lots = {}
    for batch_id, reported in reports.values_list("quality_batch_id").annotate(total=Sum("good_qty")):
        batch = wo.quality_batches.get(pk=batch_id)
        if batch.unit != expected_unit or reported > batch_totals(batch)["good"]:
            raise ValueError("成品质检批次单位不一致或合格数量不足，请先核对。")
        lots[batch.batch_no] = lots.get(batch.batch_no, Decimal(0)) + reported
    if sum(lots.values(), Decimal(0)) != qty:
        raise ValueError("批次良品报工合计与工单良品数量不一致，请先核对。")
    return [{"batch_no": number, "quantity": value} for number, value in sorted(lots.items())]


# ==================== 工序级产出（工序产出物与入库仓配置.md） ====================
def resolve_warehouse_location(warehouse):
    """仓 → 一个可用库位（按 code 取第一个，确定性）。

    为什么不像发货那样按"有货库位"挑：**入库**是往空的地方放，
    这里没有"有货"这个概念；出库的"按有货库位挑"是另一条规则（mds/adapters.py）。
    两件事不要合并成一个函数。
    """
    if warehouse is None:
        return None
    return (Location.objects.filter(warehouse=warehouse).order_by("code").first())


def _step_movements(dispatch):
    """这道工序已经产生的产出流水（幂等判据）。"""
    return StockMovement.objects.filter(ref_type="dispatch_step",
                                        ref_no=dispatch.dispatch_no)


def _step_already_produced(dispatch):
    """这道工序是否已经产出过（收编后单据也要纳入幂等判据）。

    为什么不能只看流水：走单据路径时，流水是在**任务完成**那一刻写的；
    "单据已建但任务没跑完"的中间态如果重跑一次报工，会再建一张单 ——
    两张单、两批货，而账面看不出来。
    """
    from wms.models import InboundOrder, TransferOrder

    if InboundOrder.objects.filter(source_no=dispatch.dispatch_no).exists():
        return True
    if TransferOrder.objects.filter(source_no=dispatch.dispatch_no).exists():
        return True
    # 倒扣出库流水不是产出；混为一谈会使产出失败后无法补做。
    return _step_movements(dispatch).filter(
        mtype__in=[MovementType.INBOUND, MovementType.TRANSFER]).exists()


def receive_for_step(dispatch, actor=""):
    """派工单完工后按 ``ProcessStep.output_mode`` 执行产出处理。

    ## 两步，顺序有意义

    **① 先扣料**：按这道工序的**工序类型**（`step.operation`）找 BOM 里挂在它下面的行，
    扣掉。**与产出方式无关** —— 制布（完工入库）吃粒子、制袋（完工入库）吃布和提手，
    这些都是真实消耗，不因为"这道工序会入库"就不发生。

    改之前只在「原位流转（不入库）」时才扣，后果实测：
      · 4 个半成品的粒子/膜料行**从来没被扣过**（它们的路线里没有原位流转工序）；
      · 全库 `dispatch_step` 的**出库流水 0 条** —— 料耗这条链从没走通过。

    **② 再处理产出**（三种产出方式）：
      * ``none``     —— 不入库（凹印印的还是那张外购膜）
      * ``inbound``  —— 良品数入 ``output_warehouse``（只建单，等仓库扫码/按单号确认收货）
      * ``transfer`` —— 从该产品上一道的线边仓转到 ``output_warehouse``

    :return: (movements, err)；err 非空表示"本次没产出"的原因，可直接给用户看

    ⚠ 这个两元组**只是"给人看的那句话"**，分不清"料没扣"和"货没入"。
      调用方若要据此提示用户（谁没做成、能不能补救），用
      `receive_for_step_report()`；本函数是它的一层薄包装，只为不打断
      已有的 `moves, err = receive_for_step(...)` 调用点。
    """
    report = receive_for_step_report(dispatch, actor)
    return report["moves"], report["err"]


def _backflush_state(attempted, ok, reason):
    """扣料这一步的状态。``attempted=False`` = 根本没走到（不构成"没扣"）。"""
    return {"attempted": bool(attempted), "ok": bool(ok), "reason": reason or ""}


@transaction.atomic
def receive_for_step_report(dispatch, actor="", *, process_output=True):
    """`receive_for_step` 的结构化版本：把"哪一步没做成"分开说清楚。

    ## 为什么必须区分，而不是返回一句话

    原来只有 ``(moves, err)``，而 `err` 是**合并后的一句话**
    （见 `_join_err`：扣料和产出任一件没做成都会写进去）。
    调用方拿到的是一句人话，无法回答这三个问题：

      1. 料到底扣了没有？（没扣的话库存永远不会动，而工单看起来已经完工）
      2. 是"料没扣"还是"货没入"？
      3. 该不该提示用户？（`已生成入库单…待确认` 是**正常路径**，
         不是失败 —— 把它当失败报警，第二次出现就没人看了）

    所以拆成两个子结构，各自带 ``ok``：

      * ``backflush``：扣料。``attempted=False`` 表示这一步没走到
        （没完工 / 已做过产出），此时 ``ok`` 无意义。
      * ``output``：产出（入库 / 转库 / 不入库）。``ok=False`` 才是真的出了问题。

    :return: ``{"moves": [...], "err": str,
                "backflush": {"attempted": bool, "ok": bool, "reason": str},
                "output": {"ok": bool, "reason": str}}``
             ``err`` 与 `receive_for_step` 的第二返回值**逐字一致**，
             所以两个入口对"同一件事"的措辞不会分叉。
    """
    # 与投料领料共用派工单锁，确保检查流水和扣料是同一个事务。
    # 报工本身已先提交；本事务失败不会撤销现场报工。
    from .models import DispatchList
    DispatchList.objects.select_for_update().only("pk").get(pk=dispatch.pk)
    from .route_signature import execution_step
    step = execution_step(dispatch)
    if step is None:
        reason = "该派工单没有挂工序，无法判定产出（工艺重配前的历史派工单）"
        return _step_report([], reason, _backflush_state(False, True, ""),
                            {"ok": False, "reason": reason})

    qty = Decimal(str(dispatch.good_qty or 0))
    total_qty = Decimal(str(dispatch.done_qty or 0))
    if total_qty <= 0 or qty < 0 or qty > total_qty:
        reason = f"派工单 {dispatch.dispatch_no} 的报工总量或良品数量异常，请核对报工记录"
        return _step_report([], reason, _backflush_state(False, False, reason),
                            {"ok": False, "reason": reason})

    # 幂等：同一派工单只产生一次产出。报工可能分多次，只有完工那一刻调这里，
    # 但"完工"这个状态本身也可能被重复触发（补做/重试），所以要挡住。
    if _step_already_produced(dispatch):
        reason = f"派工单 {dispatch.dispatch_no} 已做过产出处理，本次跳过"
        # 这不是失败：目标状态已经达成。`ok=True` 是为了不让前端把
        # 一次正常的重复触发报成"扣料未执行"。
        return _step_report([], reason, _backflush_state(False, True, ""),
                            {"ok": True, "reason": reason})

    # ① 扣料（与产出方式无关）
    from .models import BackflushFailure, BackflushPlan
    if BackflushPlan.objects.filter(dispatch=dispatch).exists():
        moves, back_err, back_ok = [], '该派工单已有扣料明细，请核对并使用补扣处理。', False
    elif _step_movements(dispatch).filter(mtype=MovementType.OUTBOUND).exists():
        # 无法凭单条流水判断所有物料是否扣齐，不能再扣一遍或声称已齐套。
        moves, back_err, back_ok = [], (
            f"派工单 {dispatch.dispatch_no} 已有倒扣流水，本次未重复扣料；"
            "请核对各物料实际扣料及缺口。"), False
    else:
        moves, back_err, back_ok = _backflush_for_operation(dispatch, total_qty, actor)
        if not back_ok and not BackflushPlan.objects.filter(dispatch=dispatch).exists():
            BackflushFailure.objects.update_or_create(
                dispatch=dispatch, defaults={'reported_qty': total_qty, 'reason': back_err[:1000]})
    backflush = _backflush_state(True, back_ok, back_err)

    if not process_output:
        return _step_report(moves, back_err, backflush, {"ok": True, "reason": "工序已完工，产出由现场申请入库。"})

    if qty == 0:
        reason = f"派工单 {dispatch.dispatch_no} 无合格品，无需生成产出"
        return _step_report(moves, back_err, backflush, {"ok": True, "reason": reason})

    mode = step.output_mode

    if mode == StepOutputMode.NONE:
        return _step_report(moves, back_err, backflush, {"ok": True, "reason": ""})

    try:
        output_lots = _dispatch_output_lots(dispatch, step, qty)
    except ValueError as exc:
        err = str(exc)
        return _step_report(moves, _join_err(back_err, err), backflush, {"ok": False, "reason": err})

    if mode == StepOutputMode.INBOUND:
        target = resolve_warehouse_location(step.output_warehouse)
        if target is None:
            err = (f"工序「{step.name}」配的入库仓为空或没有库位，"
                   f"本次未入库（请补工序配置）")
            return _step_report(moves, _join_err(back_err, err), backflush,
                                {"ok": False, "reason": err})
        if step.output_product is None:
            err = f"工序「{step.name}」没配产出物，无法入库"
            return _step_report(moves, _join_err(back_err, err), backflush,
                                {"ok": False, "reason": err})
        out, err = _receive_via_inbound_document(dispatch, step, target, qty, actor, output_lots)
        return _step_report(moves + (out or []), _join_err(back_err, err), backflush,
                            {"ok": True, "reason": err or ""})

    if mode == StepOutputMode.TRANSFER:
        target = resolve_warehouse_location(step.output_warehouse)
        if target is None:
            err = f"工序「{step.name}」配的目标仓为空或没有库位，本次未转库"
            return _step_report(moves, _join_err(back_err, err), backflush,
                                {"ok": False, "reason": err})
        source_wh = _upstream_line_side(step, dispatch.work_order.route_snapshot)
        if source_wh is None:
            err = (f"工序「{step.name}」找不到上游线边仓"
                   f"（同路线里没有产出同一物料且入库的工序），本次未转库")
            return _step_report(moves, _join_err(back_err, err), backflush,
                                {"ok": False, "reason": err})
        source = resolve_warehouse_location(source_wh)
        if source is None:
            err = f"线边仓 {source_wh.code} 没有库位，本次未转库"
            return _step_report(moves, _join_err(back_err, err), backflush,
                                {"ok": False, "reason": err})
        out, err = _receive_via_transfer_document(dispatch, step, source, target,
                                                  qty, actor, output_lots)
        return _step_report(moves + (out or []), _join_err(back_err, err), backflush,
                            {"ok": True, "reason": err or ""})

    err = f"工序「{step.name}」的产出方式 {mode} 不认识（配置错误）"
    return _step_report(moves, _join_err(back_err, err), backflush,
                        {"ok": False, "reason": err})


def _step_report(moves, err, backflush, output):
    return {"moves": moves or [], "err": err or "",
            "backflush": backflush, "output": output}


def _upstream_line_side(step, snapshot=None):
    """转库的源头：同路线里**产出同一物料、且是入库模式**的那道工序的仓。

    为什么不写死 `WH-LS-BAG`：写死之后，哪天制袋改成入另一个线边仓，
    质检入库会继续从老仓转 —— 而老仓没货，于是"转库失败"或"转到负库存"。
    """
    if step.output_product is None:
        return None
    if snapshot:
        from wms.models import Warehouse
        candidates = [row for row in snapshot.get('steps', [])
                      if row['seq'] < step.seq and row.get('output_product_id') == step.output_product_id
                      and row.get('output_mode') == StepOutputMode.INBOUND
                      and row.get('output_warehouse_id')]
        if not candidates:
            return None
        upstream = max(candidates, key=lambda row: row['seq'])
        return Warehouse.objects.filter(pk=upstream['output_warehouse_id']).first()
    upstream = (ProcessStep.objects.filter(
        route=step.route,
        seq__lt=step.seq,
        output_product=step.output_product,
        output_mode=StepOutputMode.INBOUND,
        output_warehouse__isnull=False).exclude(pk=step.pk)
        .select_related("output_warehouse")
        .order_by("-seq").first())
    return upstream.output_warehouse if upstream else None


# 单位换算已统一到 `common/uom.py`（2026-11-26 多单位）。
# 这里不再保留 `_UNIT_BASE` 副本 —— 之前 mes 与 mds 各有一份，靠注释互相提醒，
# 而"改一处漏一处"不报错，只会让库存悄悄差 1000 倍。
from common.uom import convert  # noqa: E402


def _join_err(*errs):
    """把两步（扣料 / 产出）各自的说明合成一句。

    为什么不是"后一个覆盖前一个"：扣料和产出是**两件事**，
    任一件没做成都要让用户看到 —— 覆盖会让"料没扣成"被"单据已建"顶掉，
    而料没扣成才是真问题。
    """
    return "；".join(e for e in errs if e)


def _backflush_for_operation(dispatch, qty, actor=""):
    """按**工序**倒扣料耗（backflush）：只扣挂在这道工序下的 BOM 行。

    ## 为什么按工序，而不是按产品整体

    改之前是"扣该产品 BOM 的全部采购料"，不分工序。两个后果，实测都有：

    1. **同一批料被扣两遍**：一条路线有两道「原位流转（不入库）」的工序时
       （演示库 `PR-P-BQ-003` 保鲜袋就是：提手 + 凹印），两道各扣一次全料。
    2. **完工入库的工序完全不扣**：制布吃粒子、制袋吃布和提手，
       但它们是「完工入库」，走的是另一个分支 —— 于是全库
       `dispatch_step` 的**出库流水实测 0 条**，粒子和膜从来没减少过。

    现在按 `step.operation` 取行：这道工序吃哪些料，BOM 上写着。

    ## 半成品的投入也要扣

    旧注释说"半成品不在这里扣，上游已经入库过了，再扣是重复" —— **这句是错的**。
    上游入库 + 下游不出库 = 线边仓的布只进不出，永久虚高。
    正确关系是：上游「完工入库」把布加进线边仓，下游「制袋」把它扣出去。

    ## 三种"不扣"的情形，都要说清原因

    · 工序没挂工序类型（`step.operation` 为空）→ 不知道该扣哪些，不猜；
    · 这张派工单**已经领过料**（领料单执行完成）→ 料耗已在领料时扣减；
    · BOM 该工序下没有行 → 正常（这道工序不吃料）。

    扣多少：``净用量 × 报工总量 / 根行数量``，报废同样耗料；单位先折算到根行基准。

    :return: ``(moves, err, ok)``。``ok=False`` 才表示**该扣而没扣成**
             （含部分扣不动的缺口）。"本来就不该扣"的三种情形返回
             ``ok=True`` + 一句说明 —— 它们不是故障，把它们当故障报警，
             第二次出现就没人看这条提示了。
    """
    from mdm.models import Bom
    from mds.models import BizType, DispatchStatus as MdsStatus, MaterialDispatch, SourceType

    from .route_signature import execution_step
    step = execution_step(dispatch)
    if step is None or step.operation_id is None:
        # 配置缺口：这道工序该吃哪些料**不知道**，所以必然是"没扣"。
        return [], (f"工序「{getattr(step, 'name', '?')}」没有指定工序类型，"
                    f"无法判定该扣哪些料（请在产品工艺里补「工序类型」）"), False

    dispatch_issues = MaterialDispatch.objects.filter(
        source_type=SourceType.DISPATCH, source_no=dispatch.dispatch_no,
        biz_type=BizType.ISSUE)
    if dispatch_issues.filter(status__in=[MdsStatus.SUBMITTED, MdsStatus.EXECUTING]).exists():
        return [], (f"派工单 {dispatch.dispatch_no} 的调度领料正在执行，"
                    "本次未倒扣；请核对领料结果及物料缺口。"), False
    if dispatch_issues.filter(executed_qty__gt=0).exists():
        # 调度单逐物料、逐仓执行，一条完成不能证明其他物料均已领齐。
        return [], (f"派工单 {dispatch.dispatch_no} 已有调度领料，本次未重复倒扣；"
                    "请核对该工序全部物料的实际领料和缺口。"), False

    # 工单级调度没有工序归属，不能证明与本工序物料无关。
    from django.db.models import Q
    work_order_issues = MaterialDispatch.objects.filter(
        source_type=SourceType.WORK_ORDER, source_no=dispatch.work_order.wo_no,
        biz_type=BizType.ISSUE).filter(
            Q(status__in=[MdsStatus.SUBMITTED, MdsStatus.EXECUTING]) | Q(executed_qty__gt=0))
    if work_order_issues.exists():
        return [], (f"工单 {dispatch.work_order.wo_no} 有工单级领料或领料执行中，"
                    "无法自动区分工序用料；本次未重复倒扣，请核对实际领料及缺口。"), False

    # 投料单已经领过料 → 同样跳过（2026-10-27）。
    # 为什么这条必须有：投料单是"应投"，领料动作已经把库存扣了；
    # 完工时再按 BOM 倒扣一次，同一批料就扣两遍 —— 而两边都不报错，
    # 库存只是悄悄少了一半，对账时才发现。
    from mds.models import MaterialIssue

    issue = MaterialIssue.objects.filter(dispatch_no=dispatch.dispatch_no).first()
    if issue is not None and issue.lines.filter(issued_qty__gt=0).exists():
        from django.db.models import Q
        returned = MaterialDispatch.objects.filter(
            source_type=SourceType.DISPATCH, source_no=dispatch.dispatch_no,
            biz_type=BizType.RETURN).filter(
                Q(executed_qty__gt=0) | Q(status__in=[MdsStatus.SUBMITTED, MdsStatus.EXECUTING])
            ).exists()
        if returned:
            return [], (f"派工单 {dispatch.dispatch_no} 已领料且有退料执行中或已退料，本次未重复倒扣；"
                        "请核对退料后的实际用料和缺口。"), False
        pending = [line for line in issue.lines.all() if line.pending_qty > 0]
        if pending:
            details = '、'.join(f'{line.material_code} 差 {line.pending_qty} {line.unit}'
                               for line in pending[:5])
            if len(pending) > 5:
                details += f'等 {len(pending)} 项'
            action = ('投料单已关闭，请核对领料及关闭原因。' if issue.status == 'closed'
                      else '请在投料单中核对并补领。')
            return [], (f'投料单 {issue.issue_no} 已部分领料，未重复倒扣；'
                        f'仍有待领物料：{details}。{action}'), False
        return [], (f"派工单 {dispatch.dispatch_no} 的投料单 {issue.issue_no} "
                    f"已领过料，料耗已在领料时扣减，本次不重复倒扣"), True

    product = dispatch.work_order.product
    # 派工累计数量没有独立单位，倒扣计算把它按产品单位使用。显式报工单位
    # 与产品单位不一致时不能把两个数字直接相加后套入 BOM。
    expected_unit = label_of("uom", product.unit)
    report_units = dispatch.reports.filter(reversed_at__isnull=True).exclude(unit="").values_list("unit", flat=True).distinct()
    if any(label_of("uom", unit) != expected_unit for unit in report_units):
        return [], (f"派工单 {dispatch.dispatch_no} 的报工单位与产品单位不一致，"
                    "无法计算自动扣料，请核对报工记录及单位。"), False
    from mdm.bom_lifecycle import production_header
    try:
        header = production_header(product, dispatch.work_order)
    except ValueError as error:
        # ⚠ 这是"整段跳过"最常走的一支：没有唯一一张已审核的 BOM。
        #   料一点没扣，而调用方原来把这句话丢掉了 —— 于是报工成功、
        #   库存不动、没有任何提示。必须报 ok=False。
        return [], str(error), False
    root = (Bom.objects.filter(product=product, header=header, parent__isnull=True)
            .order_by("pk").first())
    if root is None or not root.quantity:
        return [], f"{product.code} 没有 BOM 根行，无法按用量倒扣料耗", False

    # 只取挂在本工序下的行。半成品行（material FK）也要算 —— 见函数头说明。
    #
    # 行级选择条件（2026-11-24 P0 / G2）：150% BOM 的每一行可能带"仅在
    # 某客户/某克重下才用"的条件，按本工单的上下文过滤后再扣料。
    # 空条件是绝大多数行（存量 18 张 BOM 全是空），所以这一步对现状无影响。
    from mdm.bom_selection import (build_context, expand_phantoms,
                                   filter_bom_lines, pick_alternatives)
    ctx = build_context(work_order=dispatch.work_order, product=product)
    candidates = list(
        Bom.objects.filter(product=product, header=header, operation=step.operation)
        .exclude(pk=root.pk).select_related("material"))
    try:
        selected = filter_bom_lines(candidates, ctx)
    except ValueError as error:
        # 条件配错（未知操作符）→ 整段不扣并报错，绝不"猜一个"。
        return [], str(error), False
    # 替代组（P1 / G3）：同组只扣一个主选，避免"主料和替代料各扣一遍"。
    # 这一步必须在行条件之后：先按订单条件筛掉不适用的行，再在剩下的里选主料。
    selected = pick_alternatives(selected)
    # 虚拟件穿透（P1 / G4）：虚拟件本身不入库、不建工单，扣它的子件。
    # 配置错（无 BOM / 成环 / 超深）必须整段报错 —— 静默跳过等于"这包料没扣"。
    try:
        selected = expand_phantoms(selected, product, ctx)
    except ValueError as error:
        return [], str(error), False
    leaves = []
    for r in selected:
        code = r.material.code if r.material_id else (r.material_code or "").strip()
        if code:
            r._deduct_code = code          # 库存按编码扣（半成品也入过库）
            leaves.append(r)
    if not leaves:
        # 这道工序本来就不吃料 —— 不是故障，别报警（见 :return: 说明）。
        return [], (f"{product.code} 的 BOM 里没有挂在工序「{step.operation.name}」"
                    f"下的料，本工序无需倒扣"), True

    # ⚠ 单位必须换算，不能直接 qty / root.quantity。
    #
    # 实测踩到：P-RH-004 的 BOM 根行是「1 万个」，报工却按「个」报 200。
    # 直接相除得到"200 批"，油墨要扣 3.132 × 200 = 626 kg（库存只有 85），
    # 于是整批料都扣不动 —— 而且它**只会报一句'库存不足'**，
    # 真正的原因是"单位没换算"，从报错里看不出来。
    # 单位折算统一走 common.uom（2026-11-26 多单位）。它比原来的"同基准才算"
    # 更宽：物料配了替代单位（1 卷=1000 米）时也能折算，不再一刀切报错。
    try:
        qty_in_root_unit = convert(qty, product.unit,
                                   root.unit or product.unit, product)
    except ValueError as error:
        return [], f"{error}（本次未倒扣）", False
    ratio = qty_in_root_unit / Decimal(str(root.quantity))

    def _need(row):
        """本行应扣量 = 净用量 × 批比 × 虚拟件系数。

        虚拟件穿透后，子件行带 `_qty_scale`（等于上层虚拟件那行的用量）；
        普通行为 1。不乘这一项，5 个包材只会按"每批 1 份"扣，而不是按
        "每批 N 个组件包 × 每包 5 样"扣 —— 少扣且不报错。
        """
        scale = getattr(row, "_qty_scale", None)
        base = Decimal(str(row.net_quantity())) * ratio
        return base * (Decimal(str(scale)) if scale is not None else Decimal(1))

    if any(_need(row).quantize(Decimal('0.001')) % Decimal('0.01')
           for row in leaves):
        return [], '应扣数量精度超过库存支持范围，请核对数量后处理。', False
    from .models import BackflushPlan, BackflushPlanLine
    plan = BackflushPlan.objects.create(dispatch=dispatch, reported_qty=qty,
                                        product_unit=product.unit,
                                        bom_header=header, operation=step.operation)
    lines = []
    for row in leaves:
        need = _need(row).quantize(Decimal("0.001"))
        if need > 0:
            lines.append(BackflushPlanLine.objects.create(
                plan=plan, bom_line=row, material_code=row._deduct_code,
                material_name=row.material.name if row.material_id else row.material_name,
                unit=row.unit or '', required_qty=need))
    moves, short = [], []
    for row in lines:
        need = row.required_qty
        code = row.material_code
        # 跨库位扣：同一批料散在多个库位时，只扣"最大那一行"会误报库存不足。
        try:
            # 模块级函数（`wms_service` 实例上没有这个方法）
            from wms.services import outbound_across

            got, gap = outbound_across(
                code, need,
                workshop=dispatch.workshop, unit=row.unit or "",
                ref_type="dispatch_step",
                ref_no=dispatch.dispatch_no,
                operator=actor,
                remark=f"{step.name}按 BOM 倒扣（{dispatch.dispatch_no}）")
            moves.extend(got)
            row.deducted_qty = need - gap
            row.save(update_fields=['deducted_qty', 'updated_at'])
            if gap > 0:
                # outbound_across 返回的对象是扣减后的库存行，不能把其余额当实扣量。
                total = need - gap
                short.append(f"{code}（库存只够 {total}，差 {gap}）")
        except DatabaseError:
            # 数据库锁冲突等错误必须回滚本次库存处理，不能伪装成缺料。
            raise
        except Exception as e:                  # 库存不足等：记下来，不让报工回滚
            short.append(f"{code}（{e}）")
    if short:
        logger.warning("派工单 %s 倒扣料耗有缺口：%s", dispatch.dispatch_no,
                       "、".join(short))
        return moves, f"部分料未扣减：{'、'.join(short)}", False
    return moves, "", True


@transaction.atomic
def record_backflush_exception(dispatch_id):
    """扣料事务已回滚后记录待核对项；已有执行凭证时不猜测。"""
    from django.utils import timezone
    from .models import BackflushFailure, BackflushPlan, DispatchList, DispatchStatus
    dispatch = DispatchList.objects.select_for_update().get(pk=dispatch_id)
    DispatchList.objects.filter(pk=dispatch.pk).update(updated_at=timezone.now())
    if (dispatch.status != DispatchStatus.DONE or not dispatch.done_qty or
            BackflushPlan.objects.filter(dispatch=dispatch).exists() or
            _step_movements(dispatch).filter(mtype=MovementType.OUTBOUND).exists()):
        return False
    BackflushFailure.objects.update_or_create(
        dispatch=dispatch, defaults={'reported_qty': dispatch.done_qty,
                                    'reason': '扣料处理异常，请核对后重试。'})
    return True


def reconcile_manual_issue_failure(dispatch, issue):
    """仅在实领流水完整对账且冲突消除后，清除部分领料待处理项。调用方持派工锁。"""
    from collections import defaultdict
    from common.dicts import label_of
    from django.db.models import Q
    from mds.models import BizType, MaterialDispatch, SourceType
    from .models import BackflushFailure, BackflushPlan, DispatchStatus

    if dispatch.status != DispatchStatus.DONE or BackflushPlan.objects.filter(dispatch=dispatch).exists():
        return False
    failure = BackflushFailure.objects.select_for_update().filter(dispatch=dispatch).first()
    prefix = f'投料单 {issue.issue_no} 已部分领料，未重复倒扣；'
    if not failure or not failure.reason.startswith(prefix) or failure.reported_qty != dispatch.done_qty:
        return False
    lines = list(issue.lines.all())
    if not lines or any(line.pending_qty > 0 for line in lines):
        return False
    recorded, actual = defaultdict(Decimal), defaultdict(Decimal)
    for line in lines:
        recorded[(line.material_code, label_of('uom', line.unit))] += line.issued_qty
    if not any(value > 0 for value in recorded.values()):
        return False
    for move in StockMovement.objects.filter(ref_type='material_issue', ref_no=issue.issue_no,
                                              mtype=MovementType.OUTBOUND):
        actual[(move.material_code, label_of('uom', move.unit))] += move.quantity
    if {k: v for k, v in recorded.items() if v} != dict(actual):
        return False
    if MaterialDispatch.objects.filter(
            Q(source_type=SourceType.DISPATCH, source_no=dispatch.dispatch_no) |
            Q(source_type=SourceType.WORK_ORDER, source_no=dispatch.work_order.wo_no),
            biz_type=BizType.RETURN).filter(
            Q(status__in=['submitted', 'executing']) | Q(executed_qty__gt=0)).exists():
        return False
    # 人工领料分支只核对，不会再次倒扣；退料或其他来源冲突时返回未通过。
    _, _, ok = _backflush_for_operation(dispatch, failure.reported_qty)
    if not ok:
        return False
    failure.delete()
    return True


@transaction.atomic
def retry_backflush(dispatch_id, actor=''):
    """仅对有固定应耗明细且流水可对账的已完工派工补扣缺口。"""
    from collections import defaultdict
    from django.db.models import Q
    from mds.models import BizType, MaterialDispatch, MaterialIssue, SourceType
    from .models import BackflushFailure, BackflushPlan, DispatchList, DispatchStatus
    from wms.services import outbound_across

    dispatch = (DispatchList.objects.select_for_update()
                .select_related('work_order').get(pk=dispatch_id))
    # SQLite 的 select_for_update 不锁行；先取得写锁再核对和补扣。
    from django.utils import timezone
    DispatchList.objects.filter(pk=dispatch.pk).update(updated_at=timezone.now())
    if dispatch.status != DispatchStatus.DONE:
        raise ValueError('仅已完工的派工单可以补扣。')
    plan = BackflushPlan.objects.select_for_update().filter(dispatch=dispatch).first()
    failure = BackflushFailure.objects.select_for_update().filter(dispatch=dispatch).first()
    if not plan and not failure:
        raise ValueError('该派工单没有固定扣料明细，请先人工核对历史领料和库存流水。')
    issue = MaterialIssue.objects.filter(dispatch_no=dispatch.dispatch_no).first()
    if issue and issue.lines.filter(issued_qty__gt=0).exists():
        raise ValueError('该派工单已有人工领料，请先核对，不能自动补扣。')
    if MaterialDispatch.objects.filter(
            Q(source_type=SourceType.DISPATCH, source_no=dispatch.dispatch_no) |
            Q(source_type=SourceType.WORK_ORDER, source_no=dispatch.work_order.wo_no),
            biz_type__in=[BizType.ISSUE, BizType.RETURN]).filter(
            Q(status__in=['submitted', 'executing']) | Q(executed_qty__gt=0)).exists():
        raise ValueError('已有领料或退料记录，请先核对，不能自动补扣。')
    if not plan:
        if failure.reported_qty != dispatch.done_qty:
            raise ValueError('报工数量已变化，请先核对，不能自动补扣。')
        if _step_movements(dispatch).filter(mtype=MovementType.OUTBOUND).exists():
            raise ValueError('已有扣料流水，请先核对，不能自动补扣。')
        _, reason, ok = _backflush_for_operation(dispatch, failure.reported_qty, actor)
        if not ok:
            if BackflushPlan.objects.filter(dispatch=dispatch).exists():
                failure.delete()
            else:
                failure.reason = reason[:1000]
                failure.save(update_fields=['reason', 'updated_at'])
            return [reason]
        failure.delete()
        return []
    lines = list(plan.lines.select_for_update().order_by('pk'))
    recorded = defaultdict(Decimal)
    for line in lines:
        recorded[(line.material_code, label_of('uom', line.unit))] += line.deducted_qty
    actual = defaultdict(Decimal)
    for move in _step_movements(dispatch).filter(mtype=MovementType.OUTBOUND):
        actual[(move.material_code, label_of('uom', move.unit))] += move.quantity
    if {k: v for k, v in recorded.items() if v} != dict(actual):
        raise ValueError('扣料明细与库存流水不一致，请先核对，不能自动补扣。')
    if any((line.required_qty - line.deducted_qty) % Decimal('0.01') for line in lines):
        raise ValueError('扣料缺口精度超过库存支持范围，请核对数量后处理。')
    shortages = []
    for line in lines:
        missing = line.required_qty - line.deducted_qty
        if missing <= 0:
            continue
        _, gap = outbound_across(line.material_code, missing, workshop=dispatch.workshop,
                                  unit=line.unit, ref_type='dispatch_step',
                                  ref_no=dispatch.dispatch_no, operator=actor,
                                  remark='工序自动扣料补扣')
        line.deducted_qty += missing - gap
        line.save(update_fields=['deducted_qty', 'updated_at'])
        if gap:
            shortages.append(f'{line.material_code} 差 {gap} {line.unit}')
    return shortages


# ---------- 收编 ①② 的两个实现：建单 → 确认 → 收货/移库 → 任务自动完成 ----------
#
# 为什么"自动完成"而不是"等人工点"：
# 这三处原来是**完工即入账**。改成"生成单据等人工处理"，现场会突然出现
# "已完工但库存没动"的缺口 —— 那是**行为变化**，不属于"统一路径"这一轮。
# 执行者记 `human:system`：它确实是人在报工时触发的，不假装是设备。

AUTO_EXECUTOR = "human:system"


def _dispatch_output_lots(dispatch, step, qty):
    """为工序产出构造批次；无批次的历史报工保持原有口径。"""
    from django.db.models import Sum
    reports = dispatch.reports.filter(reversed_at__isnull=True, good_qty__gt=0)
    if step.output_product:
        expected_unit = label_of("uom", step.output_product.unit)
        default_unit = label_of("uom", dispatch.work_order.product.unit)
        if any(label_of("uom", unit or default_unit) != expected_unit for unit in
               reports.values_list("unit", flat=True).distinct()):
            raise ValueError("报工单位与工序产出物单位不一致，无法生成产出，请先核对。")
    if not reports.filter(quality_batch__isnull=False).exists():
        return [{"batch_no": dispatch.work_order.wo_no, "unit": label_of("uom", step.output_product.unit) if step.output_product else "", "quantity": qty}]
    if reports.filter(quality_batch__isnull=True).exists() or reports.exclude(quality_batch__dispatch_id=dispatch.pk).exists():
        raise ValueError("派工单混有未关联批次或不属于该派工的良品报工，请先核对。")
    if step.output_product is None:
        raise ValueError("工序未配置产出物，无法核对批次单位。")
    expected_unit = label_of("uom", step.output_product.unit)
    grouped = list(reports.values("quality_batch__batch_no", "quality_batch__unit")
                   .annotate(quantity=Sum("good_qty")).order_by("quality_batch__batch_no"))
    if any(row["quality_batch__unit"] != expected_unit for row in grouped):
        raise ValueError("质检批次单位与工序产出物单位不一致，请先核对。")
    if sum((row["quantity"] for row in grouped), Decimal(0)) != qty:
        raise ValueError("批次良品报工合计与派工良品数量不一致，请先核对。")
    return [{"batch_no": row["quality_batch__batch_no"], "unit": row["quality_batch__unit"],
             "quantity": row["quantity"]} for row in grouped]


def _receive_via_inbound_document(dispatch, step, target, qty, actor, output_lots):
    """工序完工入库：**只建单并确认**，不收货、不建上架任务、不动库存。

    ## 为什么改（2026-10-26 用户拍板）

    报工只代表"做出来了"。**入库必须由仓库确认货到了才算数** ——
    改之前完工那一刻就把库存加上，账面比实物早：现场还没上架，
    系统里已经"有货"，拣货就去空货位找货。这个错**不会报错**。

    现在停在这里等两个入口之一：
      · 扫报工记录上的二维码 → H5 页点【确认入库】；
      · 作业台「出入库管理 → 按单号入库」输单号。
    两者都走 `wms.services.receive_all_and_putaway`（唯一实现）。

    ## 为什么建完就确认（draft → confirmed），不留草稿

    单据是系统按工序配置生成的，"要不要这张单"**不是人的决策**，
    是完工的必然结果。留草稿的代价：在「出入库管理」页点收货会先被拒
    （"需先确认"），一次没有业务含义的点击。人真正要做的是**收货**。

    ⚠ `transfer`（线边仓→成品仓，质检入库）**保持自动**：
    那是移库不是入库（进出都是自家仓），让仓管"确认入库"没有业务含义。
    """
    from wms.services import confirm_inbound_order, create_inbound_order

    order = create_inbound_order(
        step.output_warehouse,
        [{"material_code": step.output_product.code, "material_name": step.output_product.name,
          "unit": lot["unit"], "plan_qty": lot["quantity"], "batch_no": lot["batch_no"],
          "target_location": target} for lot in output_lots],
        biz_type="production", source_no=dispatch.dispatch_no,
        remark=f"{step.name}完工入库（{dispatch.dispatch_no}）", actor=actor)
    confirm_inbound_order(order, actor=actor or AUTO_EXECUTOR)
    logger.info("派工单 %s 完工：已生成入库单 %s（待收货，库存未动）",
                dispatch.dispatch_no, order.order_no)
    # 返回空 movements：这一步确实**没有**产生库存流水。调用方靠这句说明知道
    # "单建了、货还没入账"，而不是把它当成失败。
    return [], (f"已生成入库单 {order.order_no}（{step.name} {qty} → "
                f"{target.warehouse.code}/{target.code}），"
                f"待扫码或按单号确认入库后才计入库存")


def _receive_via_transfer_document(dispatch, step, source, target, qty, actor, output_lots):
    """质检入库转库：移库单 → 确认 → 生成移库任务 → 自动完成。"""
    from wms.services import (complete_move_task, confirm_transfer_order,
                              create_move_tasks, create_transfer_order)

    # 一个目标库位不能同时存在多张待执行移库任务；逐批建单并完成，
    # 外层 receive_for_step_report 的事务保证任一批失败则整批回滚。
    moved = []
    for lot in output_lots:
        order = create_transfer_order(
            source.warehouse, target.warehouse,
            [{"material_code": step.output_product.code, "material_name": step.output_product.name,
              "unit": lot["unit"], "plan_qty": lot["quantity"], "batch_no": lot["batch_no"],
              "from_location": source, "to_location": target}],
            source_no=dispatch.dispatch_no,
            remark=f"{step.name}放行转库（{dispatch.dispatch_no}）", actor=actor)
        confirm_transfer_order(order, actor=actor)
        for task in create_move_tasks(order, actor=actor):
            complete_move_task(task, executor=AUTO_EXECUTOR, actor=actor)
            moved.extend(StockMovement.objects.filter(ref_no=task.task_no))
    return moved, ""
