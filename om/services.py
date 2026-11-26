"""OM 领域服务：销售订单 → 生产工单 → 成品入库 → 发货 的业务闭环。

为什么要有 services.py
----------------------
此前"订单转工单""订单发货"这两条链路**完全不存在**：
  - om/models.py 里的 can_release() 定义了却没有任何地方调用；
  - wms/models.py 的 StockMovement.ref_type 帮助文本写着"如 work_order / sales_order"，
    但全项目没有任何代码写入过这两个值；
  - 订单的 delivered_qty 只有种子数据硬编码，运行时永远是 0。
结果就是：订单、工单、库存三张表各存各的，单据之间在数据上没有任何联系。

本模块把这两条链路补齐，并且把**所有业务规则集中在这里**，
View 层只负责收参数、调服务、转异常为 400。这样规则只有一份，
以后加并发控制、加审批流，都只改这一处。

设计约定
--------
1. 写操作一律 `with transaction.atomic()`，先 `select_for_update()` 锁住订单行。
   为什么锁：两个计划员同时点"转工单"，如果都是"读 100 → 算 100+50=150 → 写 150"，
   后写的会覆盖先写的，超量校验形同虚设。行锁让第二个请求排队等到第一个提交。
2. 数量一律 Decimal，库存/数量的增减一律交给 F() 表达式在数据库里做。
3. **车间字段不允许由客户端决定**（安全修复 S08）。
   workshop 是数据隔离的钥匙，一旦能由请求体任意指定，
   车间主任就能把数据写进别的车间、也能读到别的车间的数据。
   所以本模块里的 workshop 全部由订单 / 产品 / 库位在服务端推导。
"""

import logging
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from common.scope import scoped, visible_workshops
from wms.models import Inventory, Location, StockMovement
from wms.services import StockShortage, wms_service

from .models import OrderStatus, SalesOrder

logger = logging.getLogger(__name__)


# ==================== 工具函数 ====================
def _dec(v):
    """把任意数值安全地转成 Decimal。

    DRF 反序列化出来是 Decimal，但视图里也可能直接传 int/str/float；
    str() 中转是为了避免 float 的二进制误差（Decimal(0.1) 会带一长串尾巴，
    Decimal("0.1") 才是精确的 0.1）。
    """
    return Decimal(str(v or 0))


def _fmt(v):
    """把数量格式化成中文提示里的样子：60.00 -> "60"，12.50 -> "12.5"。

    不能用 Decimal.normalize()：Decimal("60").normalize() 会得到 6E+1
    （科学计数法），直接拼进提示语里用户看不懂。

    ⚠ 只在**有小数点时**才剥尾零。上一版无条件 ``rstrip("0")``，
    把整数末尾的 0 也吃掉了：``Decimal("40")`` → ``"40"`` → ``"4"``，
    于是提示语变成"已排 4，本次还要排 61"（订单 100），
    用户会以为系统把数量算错了。100 会变成 1，错得更离谱。
    """
    s = f"{_dec(v):f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def finished_stock_available(material_code):
    """某产品在**成品仓**里的可用库存合计。

    只统计成品仓（warehouse.wtype='finished'）：原料仓里的 PE 薄膜不能拿去发货。
    这里刻意走 common.scope.scoped() 做车间过滤 —— 出库数量直接决定能不能发货，
    属于最容易越权的链路，绝不能裸写 Inventory.objects.filter()。
    """
    agg = (scoped(Inventory, "workshop", shared=True)
           .filter(material_code=material_code,
                   location__warehouse__wtype="finished",
                   location__warehouse__stock_owner="local")
           .exclude(location__status="locked")
           .aggregate(total=Sum("quantity")))
    return agg["total"] or Decimal("0")


class SalesOrderService:
    """销售订单业务服务（转工单 / 发货）"""

    # ==================== 销售订单 → 生产工单 ====================
    @staticmethod
    def convert_to_work_orders(order_id, plans, actor=""):
        """把销售订单转成生产工单（**一次调用 = 一批 = 一张工单**）。

        一张订单 ↔ 多张工单（1:N），用户口径：
        「销售订单是可以转多次生产工单的」。

        业务口径：订单是**对客户的承诺**，工单是**对生产的分批**。
        客户下 1000 件，现场可能先排 600、做完再排 400 —— 这是常态，
        所以同一张订单必须能转出多张工单。

        唯一的天花板是**累计不超量**：所有工单的 plan_qty 之和 ≤
        `max_deliverable_qty`（订单数量 ×(1+超交允收率)）。这条由下面的 ④ 守着，
        它对"分批"和"重复点提交"是同一把尺子：累计一超就拒，不需要另外
        再加一条"已转过就拒"——那条会把合法的第二批也拦掉。

        为什么**一次调用只收一条计划**
        ------------------------------
        一条计划 = 一个批次 = 一张工单。想分两批就调两次（先 600 再 400），
        而不是一次传两条：一次传两条时"哪一批先开工、哪一批的派工单归谁"
        还得再想一遍，而分两次调用天然就有顺序、也有各自的单号。
        多条计划**明确报错**，不静默只取第一条（那会让用户以为三批都排上了）。

        转单即生成派工单
        ----------------
        工单落在哪个车间、哪台机，只有派工单能回答（工单本身没有车间字段）。
        所以转单之后立刻按工艺路线的工序逐道生成派工单：**一道工序一张**，
        车间取工序上写明的车间（主数据，实测 63/63 已填）。
        不自动挑机台（``machine`` 留空）：机台由车间主任在派工页指派，
        自动挑一台等于替现场做了一个他并不知道的决定。

        :param order_id: 订单主键
        :param plans:    ``[{"plan_qty": 60, "plan_start": ..., "plan_end": ...}]``
                         **只有数量与时间**，且只允许一条（一次 = 一批）。
                         车间/机台不在这一层：「销售订单转工单时是不能指定到
                         具体车间的；派工单才能指派到车间、机台」（用户原话）
        :param actor:    操作人，只用于留痕
        :return:         ``(work_order, dispatches)``
        :raise ValueError: 违反业务规则，消息可直接展示给用户
        """
        from mes.models import WorkOrder          # 延迟导入，避免 om ↔ mes 循环引用
        from mdm.models import ProcessRoute

        if not plans:
            raise ValueError("请至少填写一条排产计划")

        # ⚠ 只收这三个键：**白名单**，不是"已知旧字段逐个拦"。
        #
        # 为什么不能"忽略掉接着建单"：调用方以为车间/班组已经设上了，实际没有；
        # 工单建成功、返回 200，而"这张单在哪个车间"要等派工才存在 ——
        # 用户会以为是派工页的 bug，或者更糟：以为已经排产完了。
        # 这类"请求成功但字段没生效"是本项目最忌讳的失败方式。
        #
        # 为什么用白名单而不是列 `workshop`/`machine_id`/`team` 三个黑名单：
        # 黑名单是"默认接受、逐个封堵"——下一个表单多提交一个字段（`machine`、
        # `work_center`、`line`…）会自动被接受并丢弃，**不会报错**。
        # 白名单相反：多一个键就 400，多出来的那个键名会出现在报错里。
        # （2026-10-18 用户口径："只收 plan_qty / plan_start / plan_end"。）
        allowed = {"plan_qty", "plan_start", "plan_end", "production_plan"}
        stray = sorted({k for p in plans for k in p if k not in allowed})
        if stray:
            raise ValueError(
                f"转工单只接受 {sorted(allowed)}，收到了不认识的字段 {stray}。"
                f"车间与机台已挪到「派工」这一步（工单属于生产部门，"
                f"派工单才指派车间/机台）；班组也不在这一层。"
                f"请去掉这些字段，转单成功后再到派工页指定车间与机台。")

        # 一次调用 = 一批 = 一张工单。多条 = 想一次排多批，
        # 明确报错而不是静默取第一条（静默取第一条会让用户以为三批都排上了）。
        # 分批的正确姿势是**分多次调用**：先转 600，做完再转 400。
        if len(plans) > 1:
            raise ValueError(
                f"一次转单只能排一批（收到 {len(plans)} 条排产计划）。"
                f"同一张订单可以转多次工单：先提交第一批，完成后再转下一批。"
                f"请只填一条数量，分多次提交。")

        plan = plans[0]
        # 本次要转的数量先算好，后面做超量校验要用
        incoming = _dec(plan.get("plan_qty"))
        if incoming <= 0:
            raise ValueError("排产数量必须大于 0")

        with transaction.atomic():
            # ① 锁住订单行：同一订单的并发转单会排队，不会互相覆盖
            #    （两个人同时点"转单"，后到的会拿到锁，然后在 ② 里看到已存在的工单）
            order = (SalesOrder.objects.select_for_update()
                     .select_related("product").get(pk=order_id))

            # ② 状态校验：can_release() 终于有了调用方
            if not order.can_release():
                raise ValueError(
                    f"订单 {order.order_no} 当前状态为「{order.get_status_display()}」"
                    f"，不允许转工单")

            # ③ 这里**没有**"已转过就拒"的拦截 —— 一张订单可以转多次工单。
            #
            #    上一版在这里拦过（"一张订单只能转一张工单"），已按业务口径删除：
            #    客户承诺 1000 件，现场先排 600 再排 400 是常态，
            #    拦掉就变成了"要么一次排完、要么去改订单数量"。
            #
            #    那"重复点提交建出两张工单"怎么防？交给 ④ 的累计上限：
            #    分批的量加起来不能超过订单可排产量，超了必拒。
            #    这比"有没有工单"更贴近业务规则，也不会误伤合法的第二批。
            #    （并发下也一样：判据在 select_for_update 行锁内。）

            # ④ 防超量 R1：**累计**已排 + 本次 ≤ 订单数量 × (1 + 生效超交允收率/100)
            #    max_deliverable_qty 内部调 effective_over_delivery_rate，
            #    订单为 0 时自动继承产品级，三层口径只有一个来源。
            #    ⚠ "已排"要跨工单求和（Sum），不能只看有没有工单：
            #      1:N 之后分批转单，每批只看到自己，累计一超就没人拦了。
            already = (order.work_orders.aggregate(
                total=Sum("plan_qty"))["total"] or Decimal("0"))
            ceiling = order.max_deliverable_qty
            if already + incoming > ceiling:
                if already >= ceiling:
                    # 已排满：区分开来说清楚，别让用户对着"超出上限"猜是哪里错了
                    wo_nos = "、".join(
                        order.work_orders.order_by("id")
                        .values_list("wo_no", flat=True))
                    raise ValueError(
                        f"订单 {order.order_no} 已全部排产完毕：可排 {_fmt(ceiling)}，"
                        f"已排 {_fmt(already)}（{wo_nos}），无可转数量。"
                        f"如需调整数量，请到已有工单上改计划量。")
                raise ValueError(
                    f"超出订单允许排产上限：订单 {order.order_no} 最多可排产 "
                    f"{_fmt(ceiling)}，已排 {_fmt(already)}，"
                    f"本次还要排 {_fmt(incoming)}")

            # ⑤ 工艺路线不强制前端传：自动取该产品的默认启用路线
            route = (ProcessRoute.objects
                     .filter(product=order.product, is_active=True)
                     .order_by("code").first())

            wo = WorkOrder.objects.create(
                wo_no=WorkOrder.next_no(),
                sales_order=order,
                product=order.product,
                route=route,
                # team 仍保留在工单字段上（"这批活归哪个班组"是生产部门的
                # 计划属性，与车间/机台无关），但**这一层不再从 plans 取**：
                # 上面的白名单只放行三个键，`plans` 里不可能有 team。
                team="",
                plan_qty=incoming,
                plan_start=plan.get("plan_start"),
                plan_end=plan.get("plan_end"),
                priority=order.priority,
            )

            if plan.get("production_plan") is not None:
                from mdm.production_plan import freeze_for_work_order
                try:
                    plan_id = int(plan["production_plan"])
                except (TypeError, ValueError):
                    raise ValueError("请选择有效的生产方案。")
                if plan_id <= 0:
                    raise ValueError("请选择有效的生产方案。")
                freeze_for_work_order(wo, plan_id)
                route = wo.route

            # ⑥ 转单即生成派工单：一道工序一张
            #    车间取工序上写明的车间（主数据，实测 63/63 已填）；
            #    机台**留空**由车间主任指派 —— 自动挑一台等于替现场做决定。
            dispatches = SalesOrderService._auto_dispatch(wo, route)

            from .material_planning import generate_for_work_order
            generate_for_work_order(wo)

            # ⑦ 订单进入"生产中"（已经是 producing/done 的保持不变）
            if order.status == OrderStatus.PENDING:
                order.status = OrderStatus.PRODUCING
                order.save(update_fields=["status", "updated_at"])

        logger.info("订单 %s 转工单 %s，自动派工 %d 张（%s），操作人 %s",
                    order.order_no, wo.wo_no, len(dispatches),
                    "、".join(d.dispatch_no for d in dispatches), actor)
        return wo, dispatches

    @staticmethod
    def _auto_dispatch(work_order, route):
        """按工艺路线的工序逐道生成生产派工单（一道一张）。

        车间**只能**来自工序（``ProcessStep.workshop``）：工单本身没有车间字段，
        而"这个产品由哪个车间做"写在工艺路线的主数据上。
        工序没填车间时必须报错而不是跳过 —— 跳过的那道工序会凭空消失，
        用户看到"派工单比工序少一张"，却没有任何地方说明少了哪道。
        """
        from mes.models import DispatchList

        if route is None:
            # 没工艺路线 = 还不知道怎么生产，派工无从生成。
            # 不静默造一张"无工序"的派工单：那会让人以为已经派下去了。
            return []

        steps = list(route.steps.order_by("seq"))
        if not steps:
            return []

        missing = [s.name for s in steps if not (s.workshop or "").strip()]
        if missing:
            raise ValueError(
                f"工艺路线 {route.code} 有工序没填车间：{missing}。"
                f"车间只能来自工序（工单没有车间），请先在工艺路线里补上。")

        plans = []
        for step in steps:
            plans.append({
                "step_id": step.pk,
                "workshop": step.workshop,
                # 一道工序承担整张工单的计划量：分批只体现在"多张工单"上，
                # 一张工单内部不再拆；工序之间是串行的，各自都要做完整批。
                "plan_qty": work_order.plan_qty,
            })
        return DispatchList.dispatch_from_work_order(
            work_order, plans, actor="system:auto")

    # ==================== 可发货量 ====================
    @staticmethod
    def shippable_qty(order_id):
        """当前还能发多少 = min(成品仓可用库存, 订单剩余可交数量)

        两个上限取小的那个，缺一不可：
        - 只看库存 -> 会超交（发得比订单多，客户不收货、财务对不上账）；
        - 只看订单 -> 会把没生产出来的东西发出去（账上有、实物没有）。
        第二条顺带实现了"未入库不得发货"：没入库就没有成品仓库存，结果就是 0。
        """
        order = (SalesOrder.objects.select_related("product")
                 .get(pk=order_id))
        ceiling = order.max_deliverable_qty
        remaining = ceiling - order.delivered_qty
        if remaining < 0:
            remaining = Decimal("0")
        stock = finished_stock_available(order.product.code)
        qty = min(stock, remaining)
        return qty if qty > 0 else Decimal("0")

    @staticmethod
    def shippable_info(order_id):
        """给前端"发货对话框"用的一次性快照"""
        order = (SalesOrder.objects.select_related("product")
                 .get(pk=order_id))
        return {
            "shippable_qty": SalesOrderService.shippable_qty(order_id),
            "delivered_qty": order.delivered_qty,
            "total_qty": order.total_qty,
            "remaining_qty": order.remaining_qty,
            # 回**生效中**的超交率（订单为 0 时已继承产品级），
            # 前端弹窗要显示的就是这个数，而不是订单表里那个 0
            "over_delivery_rate": order.effective_over_delivery_rate,
            "stock_available": finished_stock_available(order.product.code),
            "product_code": order.product.code,
            "product_name": order.product.name,
        }

    # ==================== 发货 ====================
    @staticmethod
    def ship(order_id, qty, location_id, batch_no="", actor=""):
        """发货：扣成品库存 + 记出库流水 + 回写订单已交付数量。

        :return: 产生的出库流水 StockMovement
        :raise ValueError:     业务规则不满足（可直接展示给用户）
        :raise StockShortage:  库存不足（由调用方转 400，整个事务已回滚）
        """
        qty = _dec(qty)
        if qty <= 0:
            raise ValueError("发货数量必须大于 0")

        with transaction.atomic():
            order = (SalesOrder.objects.select_for_update()
                     .select_related("product").get(pk=order_id))

            # ① 防超交 R2：已交 + 本次 ≤ 订单数量 × (1 + 生效超交允收率/100)
            #    与 R1 走同一个 max_deliverable_qty → 同一套三层继承，
            #    不会出现"排产放行 5% 但发货卡 0%"的自相矛盾。
            ceiling = order.max_deliverable_qty
            if order.delivered_qty + qty > ceiling:
                raise ValueError(
                    f"超出订单允许交付上限：订单 {order.order_no} 最多可交 "
                    f"{_fmt(ceiling)}，已交 {_fmt(order.delivered_qty)}，"
                    f"本次 {_fmt(qty)}")

            # ② 库位必须存在，且必须是成品仓
            location = (Location.objects.select_related("warehouse")
                        .filter(pk=location_id).first())
            if location is None:
                raise ValueError("库位不存在")
            if location.warehouse.wtype != "finished":
                raise ValueError(
                    f"{location.warehouse.name} 不是成品仓，不能用于发货")
            # 仓库归属车间也要在可见范围内（workshop='' 的全厂仓对所有人可见）
            shops = visible_workshops()
            if (shops is not None and location.warehouse.workshop
                    and location.warehouse.workshop not in shops):
                raise ValueError("无权从该仓库发货")

            # ③ 库存够不够（库存为 0 时这里就是"未入库不得发货"的拦截点）
            shippable = SalesOrderService.shippable_qty(order_id)
            if qty > shippable:
                raise ValueError(
                    f"可发货量不足：当前可发 {_fmt(shippable)}，需 {_fmt(qty)}")

            # 批次策略：客户端**显式**指定了批次就按该批精确扣；
            # 没指定就传空串，让 wms_service.outbound 走**跨批次 FIFO**。
            #
            # 为什么不自动挑一批（曾经在这里调_pick_batch）
            # ----------------------------------------------
            # 工单完工入库时批次号 = 工单号，一个库位上会攒下很多批次。
            # 发货 30 时，"挑数量最多的那一批"经常凑不够 30
            # （比如 12 + 18 两批，各挑一批都发不出 30），
            # 于是 shippable_qty 按合计算出能发 30，真发货却报"库存不足"——
            # 这就是缺陷 QA-05「提示能发 30 却发不出去」。
            # outbound() 已经实现了按入库时间从早到晚逐批扣减（FIFO），
            # 所以这里只要不指定批次，FIFO 就能自动把 30 拆成 12 + 18。
            wms_service.outbound(
                material_code=order.product.code,
                location=location,
                quantity=qty,
                batch_no=batch_no or "",
                workshop=order.product.workshop,
                ref_type="sales_order",
                ref_no=order.order_no,
                operator=actor,
                remark=f"订单 {order.order_no} 发货",
            )
            mv = (StockMovement.objects
                  .filter(ref_type="sales_order", ref_no=order.order_no)
                  .order_by("-id").first())

            # updated_at 必须显式写：.update() 绕过 auto_now（B13）
            SalesOrder.objects.filter(pk=order.pk).update(
                delivered_qty=F("delivered_qty") + qty,
                updated_at=timezone.now())
            order.refresh_from_db()

            # ⑥ 交够订单数量即自动完成
            if order.delivered_qty >= order.total_qty:
                order.status = OrderStatus.DONE
                order.save(update_fields=["status", "updated_at"])

        logger.info("订单 %s 发货 %s，已交 %s/%s，操作人 %s",
                    order.order_no, _fmt(qty),
                    _fmt(order.delivered_qty), _fmt(order.total_qty), actor)
        return mv
