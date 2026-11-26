"""MES 领域服务：报工。

为什么要把报工逻辑搬到 services.py
----------------------------------
原来报工的全部逻辑写在 mes/views.py 的 report action 里，问题是：
  - API 之外（后台脚本、批量导入、未来的工位机采集）想报工时只能复制一遍代码；
  - 没有 select_for_update()，两个工位同时报工会出现**丢失更新**：
    A 读 finished=10 写 20，B 也读 10 写 20，实际报了两次却只累加了一次。
搬到服务层后，锁、状态机、流水落库三件事只有一处实现。

异常处理约定
------------
本服务**不吞异常**：ValueError（数量非法）与 IllegalTransition（状态流转非法）
原样向上抛，由视图层统一转成 400 + {"detail": "..."}。
服务层保持"只抛不翻译"，视图层负责翻译，这样规则不会散落。
"""

import logging
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .handlers import receive_for_work_order
from .models import (DispatchList, DispatchStatus, IllegalTransition,
                     ReportRecord, WoStatus, WorkOrder)

logger = logging.getLogger(__name__)


def work_order_report_block_reason(work_order):
    return "工单已完工，不能继续报工。" if work_order.status == WoStatus.DONE else ""


def validate_report_quantities(qty, good=None, scrap=0):
    """前道、末道和预检统一校验，良品未填时视为全部合格。"""
    try:
        qty = Decimal(str(qty))
        good = qty if good is None else Decimal(str(good))
        scrap = Decimal(str(scrap or 0))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("报工数量、良品数量和报废数量必须是有效数字")
    if not all(x.is_finite() and x >= 0 for x in (qty, good, scrap)):
        raise ValueError("报工数量、良品数量和报废数量必须是非负的有效数字")
    if good + scrap > qty:
        raise ValueError("良品 + 报废 不能大于报工数量")
    return qty, good, scrap


def _last_step_id(wo):
    """这条路线的最后一道工序 id。没有路线/没有工序时返回 None。"""
    if wo.frozen_terminal_step_id:
        return wo.frozen_terminal_step_id
    if not wo.route_id:
        return None
    step = wo.route.steps.order_by("-seq").values_list("pk", flat=True).first()
    return step


def last_step_ids(wo_ids):
    """批量取「每张工单的最后一道工序 id」：``{wo_id: step_id or None}``。

    ## 为什么要有"批量版"
    服务层一次只报一张工单，`_last_step_id(wo)` 逐张查就够了。
    但**图表**要统计一整段时间内的全部报工（几张到几百张工单），
    如果每张都去查一次路线工序，就是典型的 N+1 —— 14 天的报表要发几百条 SQL。

    这里只发 2 条查询（工单→路线、路线→末道工序），把它算成一张字典表；
    调用方按 `wo_id` 取即可。

    ## 为什么返回 None 也要留着 key
    "查不到末道工序"本身是一个**有意义的结果**（这条路线没有道次，
    或者工单没挂路线）。调用方必须能区分"没这道工序"和"这个工单不在字典里"，
    所以对没有路线的工单显式写 None，而不是干脆不放进去。
    """
    from mdm.models import ProcessStep

    wo_ids = [i for i in set(wo_ids) if i]
    if not wo_ids:
        return {}
    # ① 工单 → 路线（一次查完）
    work_orders = list(WorkOrder.objects.filter(pk__in=wo_ids)
                    .values_list("id", "route_id", "frozen_terminal_step_id"))
    wo_route = {pk: route for pk, route, frozen in work_orders}
    frozen_steps = {pk: frozen for pk, route, frozen in work_orders if frozen}
    # ② 路线 → 末道工序（每个路线取 seq 最大的那道，一次查完）
    route_ids = {r for r in wo_route.values() if r}
    last_by_route = {}
    if route_ids:
        for route_id, step_id in (ProcessStep.objects
                                  .filter(route_id__in=route_ids)
                                  .order_by("route_id", "-seq")
                                  .values_list("route_id", "id")):
            # 同一路线按 -seq 排，第一次遇到的就是末道工序
            last_by_route.setdefault(route_id, step_id)
    return {wo_id: frozen_steps.get(wo_id) or last_by_route.get(route_id)
            for wo_id, route_id in wo_route.items()}


def counts_for_wo_output(last_step_id, dispatch_step_id, has_dispatch):
    """**这笔报工算不算「工单产出」—— 全系统唯一的判定**。

    服务层（`report_progress` 决定要不要累加工单的 finished_qty）和
    图表层（`production_trend` 统计每天产量）**都调这一个函数**。

    ## 为什么必须共用一份
    这个规则原来只在服务层里，图表那边用 `Sum(ReportRecord.qty)` 直接加总 ——
    也就是"全工序累加"。后果不是报错，而是**安静地错**：
    一张 6 道工序的工单，每道都按整批报工（制布 100、凹印 100、…、质检 100），
    图上那天就显示 600 件，而实际产出只有 100 件 —— 6 倍。
    这个数是生产大屏首屏第一个数字，错了整块屏都不可信。

    ## 规则本身（与 `report_progress` 的历史行为逐字一致）
    1. `has_dispatch=False`（整批报工，没挂派工单）→ **算**。
       没有派工单就没有工序归属，强行排除会让"先报工后派工"的老单据凭空消失。
    2. `dispatch_step_id is None`（派工单没挂工序）→ **算**。
       ⚠ 这一类占实测数据的 28.6%（36/126）—— 写成"按 seq == max 过滤"会
       把这三分之一直接漏掉，而且**不报错**，只是数字变小。
    3. 其余：只有报在**末道工序**上的才算（成品的产出只在最后一道产生）。

    :return: True = 计入工单产出；False = 只是中间工序的流转
    """
    if not has_dispatch:
        return True
    if dispatch_step_id is None:
        return True
    return last_step_id is not None and dispatch_step_id == last_step_id


class WorkOrderService:
    """生产工单业务服务"""

    @staticmethod
    def report_progress(wo_id, qty, good=None, scrap=0, operator="",
                        seq=None, step_name="", remark="", actor="",
                        dispatch_id=None, unit="", quality_batch_id=None):
        """报工：累加数量 + 落报工流水 + 达标自动完工 + 完工后入成品仓。

        :param qty:         本次报工数量
        :param good:        良品数量，None 表示"全部合格"
        :param scrap:       报废数量
        :param actor:       系统操作人（用于入库流水留痕），与报工人 operator 区分
        :param dispatch_id: 关联派工单 id（可空）。传了则同步累加该派工单的
                            done_qty / good_qty / scrap_qty。
                            不传就是"整批报工"，报在工单口径上。
        :param unit:         报工数量的单位（如 kg / 米 / 个）。**留空 = 沿用产品单位**，
                            不是"无单位"—— 不传就存空串，读的时候回落到 Product.unit。
        :return:            更新后的 WorkOrder
        :raise ValueError:         数量非法
        :raise IllegalTransition:  工单已完工等非法状态
        """
        qty, good, scrap = validate_report_quantities(qty, good, scrap)
        if qty == 0:
            raise ValueError("报工数量必须大于 0。")
        finished_dispatch = None
        with transaction.atomic():
            # ① 锁住工单行，杜绝并发报工的丢失更新
            wo = (WorkOrder.objects.select_for_update()
                  .select_related("product")
                  .get(pk=wo_id))
            report_block_reason = work_order_report_block_reason(wo)
            if report_block_reason:
                raise IllegalTransition(report_block_reason)

            # ①-b **报工必须落到具体派工单**（除非这张工单还没派工）。
            #
            # 为什么：产量只有记到派工单上，"派工单进度"才有数。允许不传
            # dispatch_id，产量就只加在工单上 —— 工单 100%、四张派工单全是 0%，
            # 而两边都不报错，看起来只是"进度没刷新"。
            #
            # 兼容场景保留：**还没派工的工单**允许整批报工（先报工后派工的小厂习惯）。
            if dispatch_id is None:
                n = DispatchList.objects.filter(work_order=wo).count()
                if n:
                    raise ValueError(
                        f"这张工单已派工 {n} 张，报工必须指定是哪一张派工单 —— "
                        f"产量要落到具体车间/机台，否则派工单进度永远是 0。")

            dispatch_step_id = (DispatchList.objects
                                .filter(pk=dispatch_id)
                                .values_list("step_id", flat=True).first()
                                if dispatch_id else None)

            from mes.models import QualityBatch
            if dispatch_id and quality_batch_id is None and QualityBatch.objects.filter(work_order=wo, dispatch_id=dispatch_id).exists():
                raise ValueError("该派工单已有质检批次，报工时请选择对应批次。")
            if quality_batch_id is not None:
                from mes.quality_batches import report_batch_balance
                if not dispatch_id:
                    raise ValueError("使用质检批次报工时必须选择派工单。")
                dispatch_for_batch = DispatchList.objects.select_for_update().filter(pk=dispatch_id, work_order=wo).first()
                if dispatch_for_batch is None:
                    raise ValueError("派工单不属于当前工单。")
                batch = QualityBatch.objects.select_for_update().filter(pk=quality_batch_id,
                    work_order=wo, dispatch=dispatch_for_batch).first()
                if batch is None:
                    raise ValueError("质检批次不属于当前派工单，请重新选择。")
                if unit and unit.strip() != batch.unit:
                    raise ValueError("报工单位与质检批次单位不一致，请核对单位。")
                unit = batch.unit
                good_value = Decimal(str(qty if good is None else good))
                scrap_value = Decimal(str(scrap or 0))
                balance = report_batch_balance(batch, Decimal(str(qty)), good_value, scrap_value)
                if balance["message"]:
                    raise ValueError(balance["message"])

            # ② 状态机 + 数量累加（模型内部自带校验，非法就抛）
            #
            # ⚠ 工序级入库之后，**只有最后一道工序报的算工单产出**。
            #
            # 为什么必须这样：自动派工给每道工序都派了整批
            # （制布 100、凹印 100、制袋 100、质检入库 100）。如果每道报工都往
            # 工单的 finished_qty/good_qty 上累加，一张 100 件的工单会显示
            # 完成 400 件、进度 400%，而且第一道工序报完工单就直接"已完成"，
            # 后面三道**再也报不进去**（已完工不可报工）。
            # 成品的产出只在最后一道工序产生，工单口径必须跟它一致。
            # 判定抽到 `counts_for_wo_output()`（模块级函数）：
            # 图表层 `production_trend` 必须用**同一份**规则，否则两处各算一遍
            # 就会长出第二个版本 —— 那正是本轮要修的那个 6 倍 bug 的成因。
            last_step_id = _last_step_id(wo)
            counts_for_wo = counts_for_wo_output(
                last_step_id=last_step_id,
                dispatch_step_id=dispatch_step_id,
                has_dispatch=bool(dispatch_id))
            if counts_for_wo:
                if quality_batch_id is None and wo.inspection_mode == "full":
                    from mes.quality_batches import terminal_batches
                    if terminal_batches(wo).exists():
                        raise ValueError("该工单成品已使用批次检验，报工时请选择对应批次。")
                # 质检门禁：只拦"计入工单产出"的那笔报工。
                #
                # 为什么只拦这一笔：质检针对的是**成品产出**。中间工序
                # （制布、凹印）报工时不要求质检 —— 一来成品还没成型，
                # 二来卡它会让车间开不了工，而且对质量毫无意义。
                #
                # 抛 ValueError 而不是直接 return：调用方（视图）已经
                # 把 ValueError 翻成 400 + 中文文案，抛它就能带出具体差多少。
                gate = wo.qc_gate_error(qty, qty if good is None else good)
                if gate:
                    raise ValueError(gate)
                wo.report(qty=qty, good=good, scrap=scrap, operator=operator)
            elif wo.status == WoStatus.NOT_STARTED:
                # 中间工序开工了，工单也该是"生产中"，但数量不累加
                wo.release()

            # ②-b派工单同步累加。
            #     用 F() 表达式而不是先读 done_qty 再加：
            #       F("done_qty") + qty 会被编译成 SQL 里的 `done_qty = done_qty + 500`，
            #       **在数据库内完成**，不依赖 Python 侧读到的旧值，因此不受并发影响。
            #     如果用 Python 先读再加，就会退化成 report() 里那个典型的
            #     check-then-act 竞态：两个机台同时报工会丢失一次累加。
            if dispatch_id:
                dispatch = (DispatchList.objects.select_for_update()
                            .get(pk=dispatch_id))
                if dispatch.work_order_id != wo.pk:
                    raise ValueError("派工单不属于该生产工单，不能挂在这张工单上")
                # 已完工的派工单不接受继续报工。
                # 为什么必须拒绝而不是默默累加：报工流水和数量都已累加后，
                # 再让 done_qty 超过 plan_qty 会出现"进度 125%、状态已完工"
                # 这种自相矛盾的组合，而且没有任何接口能把它改回来（状态机
                # DONE 是终态）。宁可让用户明确看到"已完工不可再报"，
                # 也不要留下一笔对不上账的数。
                # 这与 WorkOrder 的"已完工工单不可报工"是同一条口径。
                if dispatch.status == DispatchStatus.DONE:
                    raise IllegalTransition("派工单已完工，不能继续报工")
                # ⚠ 超产校验（2026-10-19 修，用户实测 218% 的那个 bug）。
                #
                # 现场实例：工单 305 拆成 122 / 91.5 / 91.5 三张派工单，
                # 一笔 200 的报工**全打进了 91.5 那张** → 进度 218.6%，
                # 而工单自己才 65.6%，两边看起来像两个系统。
                #
                # 上面那条注释说的是"已完工不允许再报"，它只挡住了**第二笔**；
                # 第一笔一次就报超的时候没人拦 —— 这才是真正的缺口。
                #
                # 为什么必须拦而不是照收：
                #   · 派工单的计划量是**这张单在这台机上要做多少**，
                #     超了说明报错了单（该报给另一张），或者派工量本身要调；
                #   · 照收之后进度是 218%，而状态机到 100% 就 finish 了 ——
                #     一个写着"已完工 218%"的单，谁也不敢拿它对账；
                #   · 而且没有任何入口能把 done_qty 改回去（状态 DONE 是终态）。
                # ⚠ plan_qty=0 视为"未设计划量"，**不参与**超产校验。
                # 谁落在这一支：早期自动派工记 0 的历史遗留单，以及测试夹具
                # （make_work_order 故意记 0，避免占掉工单的计划额度）。
                # 在这里拦死会让那些单一辈子报不了工 —— 而它们的正确处置是
                # "补计划量"，不是"不许报工"。
                # 这不算后门：把 plan 改成 0 需要有人主动改单，而改派工量走的是
                # POST /work-orders/{id}/dispatch/（那条路径自己有防超派校验）。
                plan = Decimal(str(dispatch.plan_qty or 0))
                if plan > 0:
                    remaining = plan - Decimal(str(dispatch.done_qty or 0))
                    if Decimal(str(qty)) > remaining:
                        raise ValueError(
                            f"报工 {qty} 超过派工单 {dispatch.dispatch_no} 的剩余可报量 "
                            f"{remaining}（计划 {dispatch.plan_qty}，"
                            f"已报 {dispatch.done_qty}）。"
                            f"请改报到另一张派工单，或先在工单页调整该单的派工计划量。")
                # updated_at 必须显式写：.update() 绕过 auto_now（B13）。
                # 不写的话"按最近更新排序"的列表看不到刚报工的派工单 ——
                # 班长会以为报工没提交，于是再报一次。
                (DispatchList.objects.filter(pk=dispatch.pk)
                 .update(done_qty=F("done_qty") + qty,
                         good_qty=F("good_qty") + (qty if good is None else good),
                         scrap_qty=F("scrap_qty") + (scrap or 0),
                         updated_at=timezone.now()))
                # 派工单的状态流转（认领/完工）走模型方法，
                # 因为状态机校验与"达标自决完工"都在模型里，不在 service 里重复一份。
                # refresh_from_db 是必须的：上面的 update() 用 F() 在 SQL 里改的，
                # Python 侧的 dispatch 仍是旧值，不刷新就会用旧数量算完工判断。
                dispatch.refresh_from_db()
                # 没被认领过就报工 → 按状态机顺序补齐流转，
                # 而不是直接置 running。理由与 WorkOrder.report 一致：
                # 让已经发生的生产事实能补录进来，不逼用户先走一遍状态机。
                if dispatch.status == DispatchStatus.PENDING:
                    dispatch.assign()
                if dispatch.status == DispatchStatus.ASSIGNED:
                    dispatch.claim(dispatch.operator_name)
                if float(dispatch.done_qty) >= float(dispatch.plan_qty or 0):
                    dispatch.finish()
                    finished_dispatch = dispatch
                dispatch.save()

            # ③ 报工流水（从 views.py 搬过来的那段）
            if dispatch_id and dispatch.step_id:
                from .route_signature import execution_step
                actual_step = execution_step(dispatch)
                seq, step_name = actual_step.seq, actual_step.name
            ReportRecord.objects.create(
                work_order=wo, dispatch_id=dispatch_id, quality_batch_id=quality_batch_id,
                seq=seq, step_name=step_name or "", qty=qty,
                # 报工单位：空串 = 沿用产品单位（读的时候生效，见 effective_unit）
                unit=(unit or "").strip(),
                good_qty=qty if good is None else good,
                scrap_qty=scrap or 0,
                operator=operator or "", remark=remark or "")

        # ③-b 工序级产出：**派工单完工那一刻**按工序配置执行
        #     （入库 / 转库 / 原位流转+倒扣料耗）。见 mes/handlers.py。
        #
        #     放在事务外、和 ④ 一样"报工先落库"：入库失败只记日志，
        #     不把已经发生的报工回滚掉（车间确实干完了，账不该退回去）。
        #
        # ⚠⚠ 2026-10-29 修：这里的返回值原来被**整个丢掉** ——
        #     `receive_for_step(...)` 的 `(moves, err)` 谁都没接。
        #     这是本项目最贵的一类失效，实测现场：
        #       BOM 没有唯一一张已审核的版本 → `_backflush_for_operation` 在
        #       `production_header()` 处整段放弃、料一点没扣，
        #       而报工返回 200、页面显示成功、库存没动、日志里一个字都没有。
        #       （原话：一条测试为此红了两天没人看懂。）
        #
        #     现在的口径：
        #       · 回滚语义**不变** —— 扣料/入库失败绝不能让报工失败。
        #         "报工成功但扣料失败"是业务允许的（料可以事后领），
        #         所以这里不抛、不回滚，与 ④ 的最终一致是同一条理由。
        #       · 但**必须说出来**：WARNING（带产品编码/工单号/工序/派工单号，
        #         现场一天几十张单，只说"倒扣失败"等于没说）+ 把原因挂到
        #         报工响应里（`wo.backflush_notice`，见 mes/views.py 的 report）。
        #       · 级别按"是否真的没做成"分：`err` 里也可能只是
        #         「已生成入库单…待确认」这种**正常路径**的说明（见
        #         handlers.py::_receive_via_inbound_document 的注释）。
        #         把正常路径也记成 WARNING，等于让真正的故障淹没在噪声里 ——
        #         那种提示第二次出现就没人看了。
        if finished_dispatch is not None:
            product_code = getattr(wo.product, "code", "") or ""
            step_name = "（未挂工序）"
            dispatch_no = finished_dispatch.dispatch_no
            try:
                from mes.handlers import receive_for_step_report
                from mes.route_signature import execution_step

                step_name = getattr(execution_step(finished_dispatch), "name", "") or step_name
                step_report = receive_for_step_report(finished_dispatch, actor, process_output=False)
            except Exception as error:   # 最终一致：不让入库问题影响报工
                logger.exception("派工单 %s 工序产出处理失败", dispatch_no)
                try:
                    from mes.handlers import record_backflush_exception
                    record_backflush_exception(finished_dispatch.pk)
                except Exception:
                    logger.exception("派工单 %s 无法保存扣料待处理记录", dispatch_no)
                reason = f"工序产出处理异常：{error}"
                step_report = {
                    "err": reason,
                    "backflush": {"attempted": True, "ok": False, "reason": reason},
                    "output": {"ok": False, "reason": reason},
                }
            err = step_report.get("err") or ""
            backflush = step_report.get("backflush") or {}
            output = step_report.get("output") or {}
            backflush_failed = bool(backflush.get("attempted")) and not backflush.get("ok")
            output_failed = not output.get("ok", True)
            if err:
                # 同一条日志模板，级别按"真的没做成"选（见上）。
                log = logger.warning if (backflush_failed or output_failed) else logger.info
                log("报工已完成，但工序产出未全部执行：产品 %s / 工单 %s / 工序 %s / "
                    "派工单 %s；倒扣料耗=%s；原因：%s",
                    product_code, wo.wo_no, step_name, dispatch_no,
                    "未执行" if backflush_failed else "已完成", err)
            if backflush.get("attempted"):
                # 只在这一步**真的走到过**时才挂：没完工/良品为 0 时不该告诉用户
                # "扣料失败"（那会让人去查一件根本没发生的事）。
                wo.backflush_notice = {
                    "ok": bool(backflush.get("ok")),
                    "reason": backflush.get("reason") or "",
                    "step": step_name,
                    "dispatch_no": dispatch_no,
                }
            if output and output_failed:
                wo.step_output_notice = {
                    "ok": False,
                    "reason": output.get("reason") or "",
                    "step": step_name,
                    "dispatch_no": dispatch_no,
                }

        # 完工只记录生产结果；成品由现场发起入库申请。

        logger.info("工单 %s 报工 %s（良品 %s / 报废 %s），进度 %s%%%s",
                    wo.wo_no, qty, wo.good_qty, wo.scrap_qty, wo.progress_pct,
                    f"，派工单 {dispatch_id}" if dispatch_id else "")
        return wo


def change_dispatch_qty(dispatch, new_qty, actor=""):
    """修改派工数量；同工序合计不超过计划，已有投料单时保留投料口径。"""
    from django.db.models import Sum
    from mds.models import MaterialIssue

    qty = Decimal(str(new_qty))
    if not qty.is_finite() or qty <= 0:
        raise ValueError("计划数量必须是大于 0 的有效数字")
    with transaction.atomic():
        wo = WorkOrder.objects.select_for_update().get(pk=dispatch.work_order_id)
        dispatch = DispatchList.objects.select_for_update().get(pk=dispatch.pk)
        if dispatch.status == DispatchStatus.DONE:
            raise ValueError(f"派工单 {dispatch.dispatch_no} 已完工，不能再改计划数量")
        if Decimal(str(dispatch.done_qty or 0)) > qty:
            raise ValueError(f"已完工 {dispatch.done_qty} 大于新计划量 {qty}，计划量不能小于已经生产出来的数量")
        if qty != dispatch.plan_qty and MaterialIssue.objects.filter(dispatch_no=dispatch.dispatch_no).exists():
            raise ValueError("派工单已有投料单，不能直接修改数量，请先核对投料和库存记录。")
        if qty != dispatch.plan_qty and dispatch.quality_batches.exists():
            raise ValueError("派工单已有质检批次，不能直接修改数量，请先核对批次记录。")
        others = (wo.dispatches.filter(step_id=dispatch.step_id).exclude(pk=dispatch.pk)
                  .aggregate(s=Sum("plan_qty"))["s"] or Decimal("0"))
        if others + qty > wo.plan_qty:
            raise ValueError(f"超出工单计划数量：工单 {wo.wo_no} 计划 {wo.plan_qty:g}，同工序其他派工已占 {others:g}，本次改为 {qty:g}，合计 {others + qty:g}")
        old = dispatch.plan_qty
        dispatch.plan_qty = qty
        dispatch.save(update_fields=["plan_qty", "updated_at"])
    return old, qty


# ============================================================
# 撤回派工单（含冲销报工）—— 2026-10-26 用户要求
# ============================================================
def withdraw_dispatch(dispatch_id, actor="", reason=""):
    """把派工单从机台撤回车间，并把**已报工的量冲销掉**。

    ## 为什么必须冲销

    撤回后这张派工单回到「待派工」，会被重新排到别的机台重新做。
    如果已报工的产量留在账上，就会出现"同一批活算了两遍"：
    工单的 `finished_qty` 只增不减，而派工单已经回到起点 ——
    现场看到的是"产量还在、活还没干"。

    ## 冲销怎么做（不删凭证）

    报工流水是计件工资/产量的**原始凭证**（`ReportRecord` 用 PROTECT 就是为了它），
    所以：**给报工打冲销标记（`reversed_at`）+ 回减工单累计**，不删行。
    这样"当时谁报了多少、什么时候被谁冲掉的"都还查得到。

    ## 拒绝的三种情况（各自给一句能操作的话）

    1. **已完工** —— 既成事实，可能已入库。要重做应新建派工单。
    2. **已入库** —— 入库单已完成（库存已加），撤回会让"账上有货、活没干"。
       本版不做入库红冲，所以直接拒绝并说清要先做什么。
    3. **冲销后工单累计会变负** —— 说明账已经不一致（被别处改过），
       停止并报错，不要"凑个 0"糊过去。

    :return: (dispatch, summary)：summary 给前端显示"冲销了几条、退了多少量"
    """
    from .models import ReportRecord, WoStatus

    with transaction.atomic():
        work_order_id = DispatchList.objects.filter(pk=dispatch_id).values_list("work_order_id", flat=True).first()
        if work_order_id is None:
            raise ValueError("派工单不存在")
        wo = WorkOrder.objects.select_for_update().get(pk=work_order_id)
        dispatch = (DispatchList.objects.select_for_update()
                    .select_related("work_order").filter(pk=dispatch_id).first())
        if dispatch is None:
            raise ValueError("派工单不存在")

        if dispatch.status == DispatchStatus.DONE:
            raise IllegalTransition(
                f"派工单 {dispatch.dispatch_no} 已完工，不能撤回。"
                f"要重新安排请新建派工单。")

        from mes.models import QualityBatchSource
        if QualityBatchSource.objects.filter(source__dispatch=dispatch, revoked_at__isnull=True).exists():
            raise IllegalTransition("该派工批次已登记下道工序投入，不能直接撤回；请先核对批次流转。")

        # 已入库 → 拒绝（见 docstring 第 2 条）
        from wms.models import InboundOrder, MovementType, StockMovement, TransferOrder

        done_inbound = (InboundOrder.objects
                        .filter(biz_type="production", source_no=dispatch.dispatch_no)
                        .exclude(status="draft").first())
        if done_inbound is not None:
            raise IllegalTransition(
                f"派工单 {dispatch.dispatch_no} 已生成入库单 {done_inbound.order_no}"
                f"（{done_inbound.get_status_display()}），不能直接撤回。"
                f"请先在 WMS 处理这张入库单，再撤回。")

        transfer = TransferOrder.objects.filter(source_no=dispatch.dispatch_no).exclude(status="draft").first()
        if transfer is not None:
            raise IllegalTransition(f"派工单 {dispatch.dispatch_no} 已生成移库单 {transfer.order_no}，请先处理移库单。")
        if StockMovement.objects.filter(ref_type="dispatch_step", ref_no=dispatch.dispatch_no,
                                        mtype=MovementType.INBOUND).exists():
            raise IllegalTransition(f"派工单 {dispatch.dispatch_no} 已产生入库流水，不能直接撤回。")
        counts_for_wo = counts_for_wo_output(_last_step_id(wo), dispatch.step_id, True)
        if counts_for_wo and StockMovement.objects.filter(ref_type="work_order", ref_no=wo.wo_no,
                                                          mtype=MovementType.INBOUND).exists():
            raise IllegalTransition(f"工单 {wo.wo_no} 已产生入库流水，不能直接撤回派工。")

        reports = list(ReportRecord.objects
                       .select_for_update()
                       .filter(dispatch=dispatch, reversed_at__isnull=True))
        rev_qty = sum(Decimal(str(r.qty or 0)) for r in reports)
        rev_good = sum(Decimal(str(r.good_qty or 0)) for r in reports)
        rev_scrap = sum(Decimal(str(r.scrap_qty or 0)) for r in reports)

        if reports and counts_for_wo:
            new_finished = Decimal(str(wo.finished_qty or 0)) - rev_qty
            new_good = Decimal(str(wo.good_qty or 0)) - rev_good
            new_scrap = Decimal(str(wo.scrap_qty or 0)) - rev_scrap
            if new_finished < 0 or new_good < 0 or new_scrap < 0:
                raise IllegalTransition(
                    f"冲销后工单 {wo.wo_no} 的产量会变成负数"
                    f"（已完工 {wo.finished_qty}，本次冲销 {rev_qty}）。"
                    f"说明这张派工单的报工已经与工单对不上，请先核对再撤回。")

            wo.finished_qty = new_finished
            wo.good_qty = new_good
            wo.scrap_qty = new_scrap
            # 工单原来已完工（产量够了），冲销后不够了 → 退回"进行中"。
            # 不退回的话会出现"工单已完成、但产量不足计划量"的矛盾状态，
            # 而完工判定（report 里的 finished>=plan）后面再也不会被触发。
            if wo.status == WoStatus.DONE and new_finished < Decimal(str(wo.plan_qty or 0)):
                wo.status = WoStatus.RUNNING
            wo.save(update_fields=["finished_qty", "good_qty", "scrap_qty",
                                   "status", "updated_at"])

        if reports:
            now = timezone.now()
            for r in reports:
                r.reversed_at = now
                r.reversed_by = (actor or "")[:64]
                r.reverse_reason = (reason or "撤回派工单")[:128]
            ReportRecord.objects.bulk_update(reports, ["reversed_at", "reversed_by", "reverse_reason"])

        # 派工单自己的累计也要清（它重新开工后从 0 开始报）
        dispatch.done_qty = Decimal("0")
        dispatch.good_qty = Decimal("0")
        dispatch.scrap_qty = Decimal("0")
        dispatch.withdraw(reason=reason)     # 状态回待派工 + 清机台 + 清 actual_start
        dispatch.save()

    return dispatch, {
        "reversed_reports": len(reports),
        "reversed_qty": str(rev_qty),
        "reversed_good": str(rev_good),
        "reversed_scrap": str(rev_scrap),
        "message": (f"已撤回 {dispatch.dispatch_no}：冲销报工 {len(reports)} 条，"
                    f"退回产量 {rev_qty}" if reports
                    else f"已撤回 {dispatch.dispatch_no}（未报工，无产量需冲销）"),
    }
