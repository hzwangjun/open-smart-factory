"""OM 回归测试：转工单防超量(R1) / 发货防超交(R2) / 可发货量双上限 / F() 不丢更新。

为什么订单层要单独钉死
----------------------
订单层是整条业务链的**入口与出口**，也是两条防超量规则的唯一落地点：

    R1 转工单：已转 plan_qty + 本次 ≤ 订单数量 ×(1+超交率)   —— 防"排产超量"
    R2 发  货：已交 delivered_qty + 本次 ≤ 同一上限         —— 防"超交"

这两条规则都走 ``SalesOrder.max_deliverable_qty``（工单→订单→产品三级继承），
所以一旦某处绕过它自己算一遍上限，就会出现"排产放行 5% 但发货卡 0%"的自相矛盾。
本文件同时验证两条规则**用的是同一个天花板**。

同时覆盖两个历史上真实发生过的缺陷：
  - delivered_qty 曾用"读出来 + 写回去"实现，并发/连续发货会丢更新；
  - shippable 曾只看库存或只看订单，导致"没入库先发货"或"超交"。

夹具复用 common.tests.WorldMixin（不依赖 seed_demo），每个用例自带数据。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import (BAG, FLEXO, WorldMixin, as_workshops,
                          make_customer, make_user, make_work_order)
from mes.models import WorkOrder
from om.models import OrderStatus, SalesOrder
from om.services import SalesOrderService
from wms.models import Inventory, StockMovement
from wms.services import wms_service


def stock_in(product_code, location, qty, batch_no="", workshop=""):
    """往成品仓塞库存（发货前置条件：没入库就没成品仓库存 -> shippable=0）"""
    return wms_service.inbound(product_code, location, qty,
                               batch_no=batch_no, workshop=workshop,
                               material_name="成品")


# ============================================================
# 1. 转工单：R1 防超量
# ============================================================
class ConvertRuleTests(WorldMixin, TestCase):
    """R1：超出订单允许排产上限必须被拒"""

    def test_convert_creates_workorder(self):
        wo, dispatches = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 60, "plan_start": None,
                                   "plan_end": None}])
        self.assertEqual(wo.sales_order_id, self.order_flexo.pk)
        self.assertEqual(wo.product_id, self.p_flexo.pk)
        self.assertEqual(float(wo.plan_qty), 60.0)
        # 单据层级：工单属于生产部门，**没有**车间与机台
        # （车间/机台在派工单上，转单这一步还不存在）
        self.assertFalse(hasattr(wo, "workshop"), "工单不该再有 workshop 字段")
        self.assertFalse(hasattr(wo, "machine"), "工单不该再有 machine 字段")
        # 夹具里 QA-R-01 这条路线**一道工序都没有**，所以派工 0 张。
        # 这不是"自动派工没生效"：有工序的路线会在下面
        # `test_auto_dispatch_one_per_step` 里被逐道验证。
        self.assertEqual(dispatches, [])
        self.assertEqual(wo.dispatches.count(), 0)
        self.assertTrue(wo.wo_no.startswith("WO-"))
        # 订单应从"待排产"进入"生产中"
        self.order_flexo.refresh_from_db()
        self.assertEqual(self.order_flexo.status, OrderStatus.PRODUCING)

    def test_convert_rejects_over_plan_qty(self):
        """订单 100、超交率 0 -> 最多排 100。排 101 必须报错。"""
        from mes.models import WorkOrder

        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 101}])
        self.assertIn("超出订单允许排产上限", str(cm.exception))
        # 关键：失败后不得留下任何工单（事务回滚）
        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 0)

    def test_convert_exactly_at_ceiling_allowed(self):
        """边界：正好 100 必须放行（<= 是允许的）。"""
        wo, _ = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 100}])
        self.assertEqual(float(wo.plan_qty), 100.0)

    def test_convert_rejects_multiple_plans(self):
        """一次调用只能一条计划（一次 = 一批 = 一张工单）。

        "一张订单能转多张工单"是靠**多次调用**实现的，不是一次传多条：
        一次传三条时，三条之间的先后顺序、各自的派工单归谁都得再想一遍。
        所以多条必须**明确报错**，而不是静默只取第一条（那样用户以为
        三批都排上了，实际只排了一批）。
        """
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk,
                [{"plan_qty": 40}, {"plan_qty": 35}, {"plan_qty": 25}])
        self.assertIn("一次转单只能排一批", str(cm.exception))
        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 0)

    def test_convert_allows_multiple_work_orders(self):
        """1:N：同一张订单可以分多次转出多张工单（用户口径）。

        业务口径：「销售订单是可以转多次生产工单的」。
        客户承诺 1000 件，现场先排 600、做完再排 400 是常态。
        所以第二次调用**不能**再报"已转过"。
        """
        wo1, _ = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 40}])
        wo2, _ = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 35}])
        wo3, _ = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 25}])

        wos = WorkOrder.objects.filter(sales_order=self.order_flexo).order_by("id")
        self.assertEqual(wos.count(), 3, "同一张订单应当能转出三张工单")
        # 三张工单三个号，不是复用了同一个号
        self.assertEqual(len({wo1.wo_no, wo2.wo_no, wo3.wo_no}), 3)
        # 累计 40+35+25 = 100 = 订单数量，正好用满不超
        total = sum(float(w.plan_qty) for w in wos)
        self.assertEqual(total, 100.0)

        # 第 4 次再排哪怕 1 件都超上限 —— 天花板在"累计不超量"，不在"有没有工单"
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 1}])
        self.assertIn("已全部排产完毕", str(cm.exception))
        # 报错里要点出已有工单号，用户才知道去哪儿改计划量
        self.assertIn(wo1.wo_no, str(cm.exception))
        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 3,
            "被拒的第四次不应该留下工单")

    def test_convert_partial_then_over_ceiling(self):
        """分批但累计超量：40 + 61 = 101 > 100 必须拒，且提示"超出上限"而非"已转满"。"""
        SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 40}])
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 61}])
        msg = str(cm.exception)
        self.assertIn("超出订单允许排产上限", msg)
        self.assertIn("已排 40", msg)
        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 1)

    def test_fmt_keeps_trailing_zero_of_integer(self):
        """提示语里的数量不能被剥成 1/10 分之一。

        回归：`_fmt` 曾无条件 rstrip("0")，40 → "4"、100 → "1"，
        于是超量报错写成"已排 4，本次还要排 61"，看起来像系统算错了。
        """
        from om.services import _fmt

        self.assertEqual(_fmt(Decimal("40")), "40")
        self.assertEqual(_fmt(Decimal("100")), "100")
        self.assertEqual(_fmt(Decimal("1000.00")), "1000")
        self.assertEqual(_fmt(Decimal("60.00")), "60")
        self.assertEqual(_fmt(Decimal("12.50")), "12.5")
        self.assertEqual(_fmt(Decimal("0")), "0")

    def test_convert_rejects_empty_and_zero(self):
        with self.assertRaises(ValueError):
            SalesOrderService.convert_to_work_orders(self.order_flexo.pk, [])
        with self.assertRaises(ValueError):
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 0}])

    def test_convert_respects_over_delivery_rate(self):
        """超交允收率 > 0 时上限放宽，且 R1/R2 必须用同一个天花板。"""
        self.p_flexo.over_delivery_rate = Decimal("5")
        self.p_flexo.save(update_fields=["over_delivery_rate"])
        self.order_flexo.refresh_from_db()
        ceiling = self.order_flexo.max_deliverable_qty
        self.assertEqual(float(ceiling), 105.0)

        # 105 放行
        wo, _ = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 105}])
        self.assertEqual(float(wo.plan_qty), 105.0)

        # 另一张更大的订单：211 > 105 拒绝（天花板随订单/产品走，不是全局常量）
        bigger = SalesOrder.objects.create(
            order_no="QA-SO-FLEXO-BIG", customer=self.order_flexo.customer,
            product=self.p_flexo, total_qty=Decimal("200"),
            delivery_date="2030-01-01")
        with self.assertRaises(ValueError):
            SalesOrderService.convert_to_work_orders(
                bigger.pk, [{"plan_qty": 211}])

    def test_convert_rejects_when_order_cancelled(self):
        self.order_flexo.status = OrderStatus.CANCELLED
        self.order_flexo.save(update_fields=["status"])
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 10}])
        self.assertIn("不允许转工单", str(cm.exception))

    def test_convert_rejects_when_fully_delivered(self):
        """remaining_qty=0 -> can_release() 为 False。"""
        self.order_flexo.delivered_qty = Decimal("100")
        self.order_flexo.save(update_fields=["delivered_qty"])
        with self.assertRaises(ValueError):
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 10}])

    def test_convert_rejects_legacy_workshop_key(self):
        """带了旧的 `workshop` → **明确 400**，不静默忽略。

        为什么这条比"删掉旧校验"更重要：如果忽略掉继续建单，调用方会以为
        车间已经设上了（实际没有，工单这一层根本没有车间），于是"工单建成功
        但车间没生效"——这是本项目最忌讳的失败方式。
        """
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 10, "workshop": FLEXO}])
        self.assertIn("不认识的字段", str(cm.exception))
        self.assertIn("workshop", str(cm.exception))

    def test_convert_rejects_legacy_machine_key(self):
        """带了旧的 `machine_id` → 同样明确 400。"""
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk,
                [{"plan_qty": 10, "machine_id": self.m_bag.pk}])
        self.assertIn("不认识的字段", str(cm.exception))

    def test_convert_rejects_team_key(self):
        """`team` 也不在这一层（班组是工单属性，但不由转单这一步指定）。"""
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 10, "team": "甲班"}])
        self.assertIn("team", str(cm.exception))

    def test_convert_only_accepts_three_keys(self):
        """**白名单**：只收 plan_qty / plan_start / plan_end，其余一律 400。

        为什么必须是白名单而不是"已知旧字段逐个拦"：
        黑名单是"默认接受、逐个封堵"——下一个表单多提交一个键（`machine`、
        `work_center`、`line`…）会自动被接受并**静默丢弃**，不会报错。
        这条测试用一个**现在还不存在的键名** `line` 来钉这个性质：
        它红的时候说明白名单被改成了黑名单。
        """
        for stray in ({"line": "A"}, {"machine": self.m_bag.pk},
                      {"work_center": "WC1"}, {"priority": "high"}):
            with self.subTest(stray=stray):
                bad = {"plan_qty": 10, **stray}
                with self.assertRaises(ValueError) as cm:
                    SalesOrderService.convert_to_work_orders(
                        self.order_flexo.pk, [bad])
                self.assertIn("不认识的字段", str(cm.exception))
                self.assertIn(list(stray)[0], str(cm.exception))
        # 一次都没建单（全都进了校验之前就退出，事务里也没有残留）
        from mes.models import WorkOrder

        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 0)

    def test_convert_accepts_extra_keys_in_later_plans(self):
        """第二段计划里混进多余键，也必须被拦（不能只看第一段）。"""
        with self.assertRaises(ValueError):
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk,
                [{"plan_qty": 10}, {"plan_qty": 10, "workshop": FLEXO}])


# ============================================================
# 2. 可发货量：两个上限取小
# ============================================================
class ShippableTests(WorldMixin, TestCase):
    """shippable = min(成品仓可用库存, 订单剩余可交量)"""

    def test_shippable_zero_without_stock(self):
        """未入库 -> 0（顺带实现"未入库不得发货"）。"""
        self.assertEqual(
            float(SalesOrderService.shippable_qty(self.order_flexo.pk)), 0.0)

    def test_shippable_limited_by_stock(self):
        """库存少于订单量 -> 取库存。"""
        stock_in(self.p_flexo.code, self.loc_flexo, 30, batch_no="B1")
        qty = SalesOrderService.shippable_qty(self.order_flexo.pk)
        self.assertEqual(float(qty), 30.0)

    def test_shippable_excludes_locked_locations(self):
        stock_in(self.p_flexo.code, self.loc_flexo, 30, batch_no='B-LOCKED')
        self.loc_flexo.status = 'locked'
        self.loc_flexo.save(update_fields=['status'])
        self.assertEqual(SalesOrderService.shippable_qty(self.order_flexo.pk), 0)
        self.assertEqual(SalesOrderService.shippable_info(self.order_flexo.pk)['stock_available'], 0)
        self.loc_flexo.status = 'used'
        self.loc_flexo.save(update_fields=['status'])
        self.assertEqual(SalesOrderService.shippable_qty(self.order_flexo.pk), 30)

    def test_shippable_limited_by_order_remaining(self):
        """库存充足但订单只差 20 -> 取订单剩余量。"""
        stock_in(self.p_flexo.code, self.loc_flexo, 500, batch_no="B1")
        self.order_flexo.delivered_qty = Decimal("80")
        self.order_flexo.save(update_fields=["delivered_qty"])
        qty = SalesOrderService.shippable_qty(self.order_flexo.pk)
        self.assertEqual(float(qty), 20.0)

    def test_shippable_ignores_raw_warehouse(self):
        """原料仓的库存不能算作成品可发量。"""
        stock_in(self.p_flexo.code, self.loc_raw, 999, batch_no="B-Raw")
        self.assertEqual(
            float(SalesOrderService.shippable_qty(self.order_flexo.pk)), 0.0)

    def test_shippable_info_shape(self):
        stock_in(self.p_flexo.code, self.loc_flexo, 30, batch_no="B1")
        info = SalesOrderService.shippable_info(self.order_flexo.pk)
        for key in ("shippable_qty", "delivered_qty", "total_qty",
                    "remaining_qty", "over_delivery_rate",
                    "stock_available", "product_code", "product_name"):
            self.assertIn(key, info)
        self.assertEqual(info["product_code"], self.p_flexo.code)

    def test_shippable_scoped_by_workshop(self):
        """越权防护：flexo 用户不应把 bag 车间库存算进自己的可发量。

        库存必须落在 workshop=BAG 的库位（若落 workshop='' 就变成
        "全厂共用"，按规则 R0 对所有人可见，那是另一回事）。
        """
        stock_in(self.p_bag.code, self.loc_bag, 100, batch_no="B-BAG",
                 workshop=BAG)
        self.order_bag.refresh_from_db()
        with as_workshops({FLEXO}):
            self.assertEqual(
                float(SalesOrderService.shippable_qty(self.order_bag.pk)), 0.0,
                "flexo 用户把 bag 车间的成品库存算进了自己的可发量")

    def test_shared_stock_is_visible_to_every_workshop(self):
        """规则 R0 对照组：workshop='' 的全厂成品仓对所有车间可见。"""
        stock_in(self.p_flexo.code, self.loc_finished, 40, batch_no="B-SHARED",
                 workshop="")
        self.order_flexo.refresh_from_db()
        with as_workshops({FLEXO}):
            self.assertEqual(
                float(SalesOrderService.shippable_qty(self.order_flexo.pk)),
                40.0)


# ============================================================
# 3. 发货：R2 防超交 + F() 不丢更新 + 达标自动 done
# ============================================================
class ShipRuleTests(WorldMixin, TestCase):
    """R2：超出允许交付上限必须被拒"""

    def setUp(self):
        # 这批库存只服务于本用例集的常规发货场景；
        # 需要"干净库位"的用例（如跨批次）改用 loc_finished。
        self.loc = self.loc_flexo
        stock_in(self.p_flexo.code, self.loc, 500, batch_no="B1")

    def test_ship_deducts_stock_and_writes_delivered(self):
        SalesOrderService.ship(self.order_flexo.pk, 30, self.loc.pk,
                               actor="cang")
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 30.0)
        total = sum(float(i.quantity) for i in Inventory.objects.filter(
            material_code=self.p_flexo.code))
        self.assertEqual(total, 470.0)
        mv = StockMovement.objects.get(ref_type="sales_order",
                                       ref_no=self.order_flexo.order_no)
        self.assertEqual(float(mv.quantity), 30.0)
        self.assertEqual(mv.mtype, "outbound")

    def test_ship_rejects_locked_selected_location_even_with_other_stock(self):
        stock_in(self.p_flexo.code, self.loc_finished, 20, batch_no='OTHER')
        self.loc.status = 'locked'
        self.loc.save(update_fields=['status'])
        with self.assertRaisesMessage(ValueError, '已锁定'):
            SalesOrderService.ship(self.order_flexo.pk, 10, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertEqual(self.order_flexo.delivered_qty, 0)
        self.assertFalse(StockMovement.objects.filter(ref_type='sales_order', ref_no=self.order_flexo.order_no).exists())
        self.loc.status = 'used'
        self.loc.save(update_fields=['status'])
        SalesOrderService.ship(self.order_flexo.pk, 10, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertEqual(self.order_flexo.delivered_qty, 10)

    def test_ship_rejects_over_delivery(self):
        """订单 100、超交率 0 -> 发 101 必须拒。"""
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.ship(self.order_flexo.pk, 101, self.loc.pk)
        self.assertIn("超出订单允许交付上限", str(cm.exception))
        # 库存与已交付量都必须纹丝不动
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 0.0)
        self.assertEqual(
            float(Inventory.objects.get(
                material_code=self.p_flexo.code).quantity), 500.0)

    def test_ship_exactly_at_ceiling_allowed(self):
        SalesOrderService.ship(self.order_flexo.pk, 100, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 100.0)

    def test_ship_respects_over_delivery_rate(self):
        self.p_flexo.over_delivery_rate = Decimal("5")
        self.p_flexo.save(update_fields=["over_delivery_rate"])
        self.order_flexo.refresh_from_db()
        SalesOrderService.ship(self.order_flexo.pk, 105, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 105.0)

    def test_ship_rejects_zero_and_negative(self):
        for bad in (0, -5):
            with self.assertRaises(ValueError):
                SalesOrderService.ship(self.order_flexo.pk, bad, self.loc.pk)

    def test_ship_rejects_non_finished_warehouse(self):
        """非成品仓不能发货。"""
        stock_in(self.p_flexo.code, self.loc_raw, 100, batch_no="B-Raw")
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.ship(self.order_flexo.pk, 10, self.loc_raw.pk)
        self.assertIn("不是成品仓", str(cm.exception))

    def test_ship_rejects_missing_location(self):
        with self.assertRaises(ValueError):
            SalesOrderService.ship(self.order_flexo.pk, 10, 999999)

    def test_ship_rejects_when_stock_insufficient(self):
        """库存不足必须被拒，且已交付量不得变化。

        注意要造一个"订单额度够、库存不够"的场景：
        R2（超交上限）与 shippable 校验都先于库存扣减生效，
        所以数量必须落在 [shippable, ceiling] 之外才会走到库存不足分支。
        这里 setUp 已入 500 库存，故订单额度调到 1000、发 600：
        shippable=min(500,1000)=500 < 600 -> 拦截。
        """
        self.order_flexo.total_qty = Decimal("1000")
        self.order_flexo.save(update_fields=["total_qty"])

        with self.assertRaises(ValueError) as cm:
            SalesOrderService.ship(self.order_flexo.pk, 600, self.loc.pk)
        self.assertIn("可发货量不足", str(cm.exception))
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 0.0)

    def test_ship_blocks_outsider_warehouse(self):
        """跨车间发货：flexo 用户不得从 bag 车间仓出货。"""
        stock_in(self.p_flexo.code, self.loc_bag, 100, batch_no="B-BAG")
        with as_workshops({FLEXO}):
            with self.assertRaises(ValueError) as cm:
                SalesOrderService.ship(self.order_flexo.pk, 10,
                                       self.loc_bag.pk)
        self.assertIn("无权", str(cm.exception))

    def test_delivered_qty_uses_f_expression(self):
        """回归网：delivered_qty 回写必须走 F()，不能"读出来+写回去"。

        读-改-写在并发下会丢更新，F() 让数据库自己加，从根上杜绝。
        这里用 mock 验证实现方式。
        """
        import django.db.models as models  # noqa: F401  (保留以说明对比对象)
        from unittest import mock

        with mock.patch("om.services.SalesOrder.objects.filter") as m:
            m.return_value.update.return_value = None
            try:
                SalesOrderService.ship(self.order_flexo.pk, 10, self.loc.pk)
            except Exception:
                pass
            called = m.return_value.update
            self.assertTrue(called.called, "发货未回写 delivered_qty")
            kwargs = called.call_args.kwargs
            self.assertIn("delivered_qty", kwargs)
            expr = kwargs["delivered_qty"]
            # F("delivered_qty") + qty 会被 Django 编译成 CombinedExpression，
            # 所以断言"是数据库端表达式而非 Python 算好的常数"：
            # 若退化成读-改-写，这里就是一个 float/Decimal 常数。
            from django.db.models.expressions import CombinedExpression

            self.assertIsInstance(expr, CombinedExpression,
                                  "delivered_qty 必须用 F() 表达式回写，"
                                  f"当前是 {type(expr).__name__}")

    def test_consecutive_ships_accumulate(self):
        """连续发货必须累加（若用读-改-写，这里就会出现丢更新）。"""
        for _ in range(4):
            SalesOrderService.ship(self.order_flexo.pk, 20, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 80.0)

    def test_ship_auto_marks_done_at_total(self):
        """交货量达到订单数量即自动 done。"""
        SalesOrderService.ship(self.order_flexo.pk, 60, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertNotEqual(self.order_flexo.status, OrderStatus.DONE,
                            "未交足时不应置 done")
        SalesOrderService.ship(self.order_flexo.pk, 40, self.loc.pk)
        self.order_flexo.refresh_from_db()
        self.assertEqual(self.order_flexo.status, OrderStatus.DONE)

    def test_ship_splits_across_batches_when_no_batch_given(self):
        """发货未指定批次时应能跨批次 FIFO 拆分（12 + 18 = 30）。

        对应缺陷 QA-05：om/services.py 的 ``_pick_batch()`` 会**自动挑一个批次**
        （按数量最多的一条）并当作 batch_no 传给 wms_service.outbound()，
        于是 wms 层那条"未传批次则跨批次 FIFO"的分支在发货链路上永远走不到。
        后果：同一库位有多批次时，shippable 按批次合计显示可发 30，
        但真正 ship(30) 会因单个最大批次只有 18 而报"库存不足"，
        即"提示能发的量"与"实际能发出的量"对不上。

        用独立产品 + 独立库位，避免 setUp 的 500 库存干扰批次分布。
        """
        from datetime import date

        from mdm.models import Product
        from om.models import SalesOrder
        from wms.models import Location, Warehouse
        from wms.services import StockShortage

        prod = Product.objects.create(code="QA-MULTI-BATCH", name="多批次品",
                                      workshop=FLEXO, category="vest")
        wh = Warehouse.objects.create(code="QA-WH-MB", name="多批次成品仓",
                                      wtype="finished", workshop=FLEXO)
        loc = Location.objects.create(warehouse=wh, code="MB-01")
        order = SalesOrder.objects.create(
            order_no="QA-SO-MULTI-0001", customer=make_customer("QA 多批次客户"),
            product=prod, total_qty=Decimal("100"),
            delivery_date=date(2030, 1, 1))

        wms_service.inbound(prod.code, loc, 12, batch_no="W1")
        wms_service.inbound(prod.code, loc, 18, batch_no="W2")

        # 前提：shippable 按批次合计认为可发 30
        self.assertEqual(
            float(SalesOrderService.shippable_qty(order.pk)), 30.0)

        # 实际发货 30 必须成功 —— 否则就是"提示能发 30 却发不出去"
        try:
            SalesOrderService.ship(order.pk, 30, loc.pk)
        except StockShortage as e:
            self.fail(f"shippable=30 但 ship(30) 失败：{e}"
                      "（缺陷 QA-05：_pick_batch 只挑单批次，未走跨批次 FIFO）")

        order.refresh_from_db()
        self.assertEqual(float(order.delivered_qty), 30.0)
        left = sum(float(i.quantity) for i in Inventory.objects.filter(
            material_code=prod.code, batch_no__in=["W1", "W2"]))
        self.assertEqual(left, 0.0, "两批次都应扣干净")

    def test_ship_respects_explicit_batch_no(self):
        """显式传 batch_no 时按该批次精确扣（向后兼容原语义）。"""
        wms_service.inbound(self.p_flexo.code, self.loc, 12, batch_no="W1")
        wms_service.inbound(self.p_flexo.code, self.loc, 18, batch_no="W2")
        SalesOrderService.ship(self.order_flexo.pk, 10, self.loc.pk,
                               batch_no="W2")
        self.assertEqual(
            float(Inventory.objects.get(material_code=self.p_flexo.code,
                                        batch_no="W2").quantity), 8.0)
        self.assertEqual(
            float(Inventory.objects.get(material_code=self.p_flexo.code,
                                        batch_no="W1").quantity), 12.0)


# ============================================================
# 4. OM HTTP 接口层
# ============================================================
class OmApiTests(WorldMixin, TestCase):
    """convert / shippable / ship 三个 action 的 HTTP 契约"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_jihua_om", role="计划员")
        self.client.force_login(self.user)

    def test_list_requires_login(self):
        self.client.logout()
        self.assertIn(self.client.get(
            "/api/v1/om/orders/").status_code, (401, 403))

    def test_convert_action_returns_payload(self):
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plan_qty": 60},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["order_status"], OrderStatus.PRODUCING)
        self.assertEqual(len(body["converted"]), 1)
        self.assertEqual(body["converted"][0]["plan_qty"], 60.0)

    def test_convert_over_qty_returns_400(self):
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plan_qty": 500},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("超出订单允许排产上限", str(r.json()))

    def test_convert_plans_array_form_accepts_exactly_one(self):
        """`plans` 数组形态仍收，但一次只收一条（一次 = 一批）。"""
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plans": [{"plan_qty": 30}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(len(r.json()["converted"]), 1)

    def test_convert_multiple_plans_returns_400(self):
        """两条计划 = 想一次排两批 → 400，且不静默只取第一条。

        注意：这不是"一张订单只能有一张工单"——多次调用是允许的（见
        `test_convert_allows_multiple_work_orders` 与下面这条接口级用例）。
        """
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plans": [{"plan_qty": 30}, {"plan_qty": 20}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("一次转单只能排一批", str(r.json()))
        from mes.models import WorkOrder

        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 0)

    def test_convert_twice_over_api_creates_two_work_orders(self):
        """接口层：同一张订单连转两次，两次都 200，共两张工单（1:N）。"""
        from mes.models import WorkOrder

        for qty in (70, 20):
            r = self.client.post(
                f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
                {"plan_qty": qty},
                content_type="application/json")
            self.assertEqual(r.status_code, 200, r.content[:300])
            self.assertEqual(len(r.json()["converted"]), 1)

        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 2)

        # 第 3 次：已经 90 已排，再排 20 → 110 > 100，必须 400
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plan_qty": 20},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("超出订单允许排产上限", str(r.json()))

    def test_convert_with_workshop_returns_400_not_500(self):
        """HTTP 层：带 workshop 必须 400 + 可读文案，不能 500 / 不能成功。

        单条形态下视图会把整个 `request.data` 当归一条 plan（`plans=[data]`），
        所以这里同时验证"视图没有先把多余键吞掉再交给 service"。
        """
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plan_qty": 10, "workshop": FLEXO},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不认识的字段", str(r.json()))
        # 失败不得留下工单
        from mes.models import WorkOrder

        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 0)

    def test_shippable_action_shape(self):
        r = self.client.get(
            f"/api/v1/om/orders/{self.order_flexo.pk}/shippable/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        for key in ("total_qty", "delivered_qty", "remaining_qty",
                    "stock_available", "shippable_qty", "limit_by",
                    "over_delivery_rate"):
            self.assertIn(key, body)
        self.assertEqual(body["shippable_qty"], 0.0)
        self.assertEqual(body["limit_by"], "none")

    def test_shippable_limit_by_stock_then_order(self):
        stock_in(self.p_flexo.code, self.loc_flexo, 30, batch_no="B1")
        r = self.client.get(
            f"/api/v1/om/orders/{self.order_flexo.pk}/shippable/")
        self.assertEqual(r.json()["limit_by"], "stock",
                         "库存 30 < 订单 100，应由库存卡住")
        self.assertEqual(r.json()["shippable_qty"], 30.0)

        stock_in(self.p_flexo.code, self.loc_flexo, 300, batch_no="B2")
        r = self.client.get(
            f"/api/v1/om/orders/{self.order_flexo.pk}/shippable/")
        self.assertEqual(r.json()["limit_by"], "order",
                         "库存充足，应由订单剩余量卡住")
        self.assertEqual(r.json()["shippable_qty"], 100.0)

    def test_ship_requires_location_id(self):
        stock_in(self.p_flexo.code, self.loc_flexo, 100, batch_no="B1")
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/ship/",
            {"qty": 10}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("库位", str(r.json()))

    def test_ship_action_success_payload(self):
        stock_in(self.p_flexo.code, self.loc_flexo, 100, batch_no="B1")
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/ship/",
            {"qty": 30, "location_id": self.loc_flexo.pk},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertTrue(body["shipped"])
        self.assertEqual(body["delivered_qty"], 30.0)
        self.assertEqual(body["remaining_qty"], 70.0)
        self.assertGreaterEqual(body["batches"], 1)

    def test_ship_over_qty_returns_400(self):
        stock_in(self.p_flexo.code, self.loc_flexo, 500, batch_no="B1")
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/ship/",
            {"qty": 150, "location_id": self.loc_flexo.pk},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 0.0)

    def test_ship_bad_qty_returns_400(self):
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/ship/",
            {"qty": "abc", "location_id": self.loc_flexo.pk},
            content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_order_stats_scoped(self):
        r = self.client.get("/api/v1/om/orders-stats")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["total"], 3)

    def test_create_order_generates_order_no(self):
        r = self.client.post(
            "/api/v1/om/orders/",
            {"customer": make_customer("QA 新客户").pk, "product": self.p_flexo.pk,
             "total_qty": "50", "delivery_date": "2030-01-01"},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:300])
        self.assertTrue(r.json()["order_no"].startswith("SO-"))


# ============================================================
# 5. 车间数据范围（订单按产品主产车间过滤）
# ============================================================
class OrderScopeTests(WorldMixin, TestCase):
    def test_flexo_user_cannot_see_bag_order(self):
        with as_workshops({FLEXO}):
            from om.views import _scoped_orders

            nos = set(_scoped_orders().values_list("order_no", flat=True))
        self.assertIn(self.order_flexo.order_no, nos)
        self.assertNotIn(self.order_bag.order_no, nos,
                         "flexo 用户看到了 bag 车间的订单")

    def test_shared_product_order_visible_to_all(self):
        """规则 R0：主产车间为 '' 的订单对任何车间可见。"""
        with as_workshops({FLEXO}):
            from om.views import _scoped_orders

            nos = set(_scoped_orders().values_list("order_no", flat=True))
        self.assertIn(self.order_shared.order_no, nos)

    def test_unauthorized_workshop_sees_nothing(self):
        """空集合 = 未授权任何车间 -> 看不到任何订单（含共用的）。"""
        with as_workshops(set()):
            from om.views import _scoped_orders

            self.assertEqual(_scoped_orders().count(), 0)

    def test_api_order_list_filtered_by_workshop(self):
        from common.models import UserWorkshop
        from dashboard.roles import sync_roles

        sync_roles()
        user = make_user("qa_dir_om", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        r = self.client.get("/api/v1/om/orders/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        nos = {row["order_no"] for row in r.json()["results"]}
        self.assertIn(self.order_flexo.order_no, nos)
        self.assertNotIn(self.order_bag.order_no, nos)

    def test_api_detail_of_other_workshop_returns_404(self):
        """越权访问详情必须 404（不泄露"存在但无权限"）。"""
        from common.models import UserWorkshop
        from dashboard.roles import sync_roles

        sync_roles()
        user = make_user("qa_dir_om2", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        r = self.client.get(f"/api/v1/om/orders/{self.order_bag.pk}/")
        self.assertEqual(r.status_code, 404, r.content[:300])


# ============================================================
# 6. 端到端闭环（订单 → 工单 → 完工 → 入库 → 发货 → 自动 done）
# ============================================================
class OrderToDeliveryFlowTests(WorldMixin, TestCase):
    """一条完整的业务闭环，每一步都断言状态与关键字段"""

    def test_full_closed_loop(self):
        # ① 转工单
        wos = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 100}])
        wo = wos[0]
        self.assertEqual(wo.status, "not_started")

        # ② 报工达标 -> 自动完工
        wo.report(60, operator="zhuguan")
        self.assertEqual(wo.status, "running")
        wo.report(40, operator="zhuguan")
        wo.refresh_from_db()
        self.assertEqual(wo.status, "done")
        self.assertEqual(float(wo.good_qty), 100.0)

        # ②b 派工到 flexo 车间 —— **入库仓位的车间来源**。
        # 新层级：工单没有车间，完工入库的车间从派工单推。
        # 不派工的话入库会走"全厂共用成品仓"，与本用例断言的本车间仓不符。
        #
        # ⚠ 用 pending 而不是 assigned：2026-10-22 起有数据库约束
        # dispatch_machine_required_after_assigned（已派工必须有机器）。
        # 本用例只借派工单的 workshop 推仓库，不验证派工状态。
        from mes.models import DispatchList

        DispatchList.objects.create(
            dispatch_no=f"QA-DP-{wo.wo_no}", work_order=wo, workshop=FLEXO,
            plan_qty=Decimal("0"), status="pending")

        # ③ 完工入库（显式调用，等价于自动入库事件）
        from mes.handlers import receive_for_work_order

        mv, err = receive_for_work_order(wo, "zhuguan")
        self.assertEqual(err, "")
        self.assertIsNotNone(mv)
        self.assertEqual(
            float(Inventory.objects.get(material_code=self.p_flexo.code,
                                        batch_no=wo.wo_no).quantity), 100.0)

        # ④ 可发货量 = 100
        self.assertEqual(
            float(SalesOrderService.shippable_qty(self.order_flexo.pk)), 100.0)

        # ⑤ 发货 60
        SalesOrderService.ship(self.order_flexo.pk, 60, self.loc_flexo.pk,
                               actor="cang")
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 60.0)
        self.assertEqual(self.order_flexo.status, OrderStatus.PRODUCING)

        # ⑥ 再发 40 -> 达标自动 done
        SalesOrderService.ship(self.order_flexo.pk, 40, self.loc_flexo.pk,
                               actor="cang")
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 100.0)
        self.assertEqual(self.order_flexo.status, OrderStatus.DONE)

        # ⑦ 库存清零
        left = sum(float(i.quantity) for i in Inventory.objects.filter(
            material_code=self.p_flexo.code, quantity__gt=0))
        self.assertEqual(left, 0.0)

        # ⑧ 超量发货被拒（已交足 100，再发即触发 R2 防超交）
        with self.assertRaises(ValueError) as cm:
            SalesOrderService.ship(self.order_flexo.pk, 1, self.loc_flexo.pk)
        self.assertIn("超出订单允许交付上限", str(cm.exception))
        self.order_flexo.refresh_from_db()
        self.assertEqual(float(self.order_flexo.delivered_qty), 100.0,
                         "被拒的发货不得改变已交付量")

    def test_repeat_receive_does_not_double_stock(self):
        """重复补入库不得让库存翻倍（幂等）。"""
        from mes.handlers import receive_for_work_order

        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        wo.report(50, operator="zhuguan")
        wo.refresh_from_db()
        self.assertEqual(wo.status, "done")

        first, _ = receive_for_work_order(wo, "cang")
        second, _ = receive_for_work_order(wo, "cang")
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(
            float(Inventory.objects.get(material_code=self.p_flexo.code,
                                        batch_no=wo.wo_no).quantity), 50.0)

    def test_report_after_done_is_rejected(self):
        """已完工再报工必须抛 IllegalTransition（视图层转 400，不是 500）。"""
        from mes.models import IllegalTransition

        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.report(10, operator="zhuguan")
        wo.refresh_from_db()
        self.assertEqual(wo.status, "done")
        with self.assertRaises(IllegalTransition):
            wo.report(5, operator="zhuguan")

    def test_report_after_done_returns_400_via_api(self):
        """接口层：已完工再报工必须 400，不能是 500。"""
        from dashboard.roles import sync_roles

        sync_roles()
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.report(10, operator="zhuguan")
        self.client.force_login(make_user("qa_zhuguan_om", role="生产主管"))

        r = self.client.post(
            f"/api/v1/mes/work-orders/{wo.pk}/report/", {"qty": 5},
            content_type="application/json")
        self.assertEqual(r.status_code, 400,
                         f"已完工再报工应 400，实际 {r.status_code}")
        wo.refresh_from_db()
        self.assertEqual(float(wo.finished_qty), 10.0, "报工不应生效")

# ============================================================
# 6. 客户 / 供应商主数据 + 订单自动带出
# ============================================================
class PartnerApiTests(WorldMixin, TestCase):
    """客户/供应商两张主数据表，以及"订单不该让人手填"的那几个字段。

    这一组钉的是四件容易退化的约定：
      ① 编码写入即规范化（去空格 / 统一大写）——冻结脏编码等于永久断链；
      ② 编码建后不可改（CREATE_ONLY）；
      ③ 被订单引用的客户不能删（PROTECT → 400，不是 500）；
      ④ 订单建单时单位与收货信息自动取，人不用填。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_sales_om", role="销售员")
        self.client.force_login(self.user)

    def _post_customer(self, **kw):
        body = {"code": "c-9001", "name": "QA 新客户", "contact": "张三",
                "phone": "TEST-PHONE-01", "address": "杭州市余杭区 1 号"}
        body.update(kw)
        return self.client.post("/api/v1/om/customers/", body,
                                content_type="application/json")

    def test_code_normalized_on_write(self):
        """编码写入就规范化：小写转大写、去首尾空格。

        为什么这条重要：编码被订单引用后**冻结不可改**。冻结一个带空格或
        小写的编码 = 永久冻结一个"看起来一样、实际匹配不上"的值，
        将来按编码对账时静默漏掉。
        """
        r = self._post_customer(code="  c-9001  ")
        self.assertEqual(r.status_code, 201, r.content[:300])
        self.assertEqual(r.json()["code"], "C-9001",
                         "编码应被 strip + 转大写")

    def test_code_with_inner_space_rejected(self):
        r = self._post_customer(code="C 9001")
        self.assertEqual(r.status_code, 400, "编码含内部空格应被拒绝")

    def test_code_not_changeable_after_create(self):
        """改单时改编码必须无效（编码是历史数据的锚点）。"""
        cid = self._post_customer().json()["id"]
        r = self.client.patch(f"/api/v1/om/customers/{cid}/",
                              {"code": "C-9999", "name": "改名"}, 
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["code"], "C-9001",
                         "改单不应改掉编码")
        self.assertEqual(r.json()["name"], "改名", "其他字段应能改")

    def test_customer_referenced_by_order_cannot_delete(self):
        """被订单引用的客户不能删，且要返回 400 而不是 500。

        DRF 不认识 ProtectedError，不转成 ValidationError 就是 500 ——
        用户只会看到"服务器错误"，以为是系统坏了。
        """
        self.assertEqual(self.order_flexo.customer.orders.count() > 0, True)
        r = self.client.delete(
            f"/api/v1/om/customers/{self.order_flexo.customer_id}/")
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_customer_without_orders_can_delete(self):
        cid = self._post_customer(code="C-9002").json()["id"]
        r = self.client.delete(f"/api/v1/om/customers/{cid}/")
        self.assertEqual(r.status_code, 204, r.content[:300])

    def test_order_create_autofills_unit_and_ship_to(self):
        """建单只给客户+产品+数量，单位与收货信息必须自动带出来。

        这是"不用再手填"的核心：漏了它，用户就得自己抄一遍客户地址，
        而抄错地址的后果是货发错地方。
        """
        cust = make_customer("QA 自动带出客户", code="C-9003")
        from om.models import Customer
        Customer.objects.filter(pk=cust.pk).update(
            address="上海市青浦区测试路 9 号", contact="李四",
            phone="TEST-PHONE-02")

        r = self.client.post(
            "/api/v1/om/orders/",
            {"customer": cust.pk, "product": self.p_flexo.pk,
             "total_qty": "10", "delivery_date": "2030-01-01"},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:400])
        body = r.json()
        self.assertEqual(body["unit"], self.p_flexo.unit,
                         "单位应取产品基本单位，不让人手填")
        self.assertEqual(body["ship_to_address"], "上海市青浦区测试路 9 号")
        self.assertEqual(body["ship_to_contact"], "李四")
        self.assertEqual(body["customer_name"], "QA 自动带出客户")

    def test_order_explicit_ship_to_wins(self):
        """用户手填的收货地址优先于客户默认值（客户可让送到中转仓）。"""
        cust = make_customer("QA 指定地址客户", code="C-9004")
        r = self.client.post(
            "/api/v1/om/orders/",
            {"customer": cust.pk, "product": self.p_flexo.pk,
             "total_qty": "10", "delivery_date": "2030-01-01",
             "ship_to_address": "客户指定中转仓"},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:400])
        self.assertEqual(r.json()["ship_to_address"], "客户指定中转仓")

    def test_order_customer_not_changeable_after_create(self):
        """改单不能换客户：换客户等于换一张订单（对谁开票、往哪送全变了）。"""
        other = make_customer("QA 另一个客户", code="C-9005")
        r = self.client.patch(
            f"/api/v1/om/orders/{self.order_flexo.pk}/",
            {"customer": other.pk}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.order_flexo.refresh_from_db()
        self.assertNotEqual(self.order_flexo.customer_id, other.pk,
                            "改单不应换掉客户")

    def test_choices_contains_contact_for_autofill(self):
        """下拉选项要带 address/contact/phone —— 前端靠它自动带出。"""
        r = self.client.get("/api/v1/om/choices")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertIn("customers", body)
        self.assertIn("suppliers", body)
        self.assertIn("supply_types", body)
        if body["customers"]:
            one = body["customers"][0]
            for k in ("value", "label", "address", "contact", "phone"):
                self.assertIn(k, one, f"客户选项缺字段 {k}")

    def test_supplier_on_order_is_create_only(self):
        """客户指定供应商建单可填、改单只读。

        改单可填的话，已下达工单的物料会突然指向另一家供应商，
        而领料/成本已经按原来的展开了。
        """
        from om.models import Supplier
        sup = Supplier.objects.create(code="S-9001", name="QA 供应商",
                                      supply_type="film")
        r = self.client.post(
            "/api/v1/om/orders/",
            {"customer": make_customer("QA 供应商客户", code="C-9006").pk,
             "supplier": sup.pk, "product": self.p_flexo.pk,
             "total_qty": "10", "delivery_date": "2030-01-01"},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:400])
        self.assertEqual(r.json()["supplier_name"], "QA 供应商")

        # 改单时试图换掉供应商 → 不生效
        other = Supplier.objects.create(code="S-9002", name="QA 供应商2")
        r2 = self.client.patch(
            f"/api/v1/om/orders/{r.json()['id']}/",
            {"supplier": other.pk}, content_type="application/json")
        self.assertEqual(r2.status_code, 200, r2.content[:300])
        self.assertEqual(r2.json()["supplier_name"], "QA 供应商",
                         "改单不应换掉客户指定供应商")


# ============================================================
# 4. 转单即自动派工（一道工序一张派工单）
# ============================================================
class AutoDispatchOnConvertTests(WorldMixin, TestCase):
    """转工单时按工艺路线的工序逐道生成生产派工单。

    用户口径：「P-LT-001 转单后自动生成 5 张派工单（制布/凹印/淋膜/制袋/质检入库）」。

    这里刻意**不用**整厂演示数据，而是在夹具产品上现造 3 道工序 ——
    这样"3 张"是算得出来的期望值，而不是从接口读回来再回填的。
    """

    def _make_steps(self):
        from mdm.models import ProcessRoute, ProcessStep

        self.route = ProcessRoute.objects.get(code="QA-R-01")
        for seq, (name, ws) in enumerate(
                [("制布", "fabric"), ("凹印", "print"), ("质检入库", "bag")], 1):
            ProcessStep.objects.create(route=self.route, seq=seq, name=name,
                                       workshop=ws, std_hours=Decimal("1"))

    def test_auto_dispatch_one_per_step(self):
        from mes.models import DispatchList

        self._make_steps()
        wo, dispatches = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 80}])

        self.assertEqual(len(dispatches), 3, "一张工单应生成 3 张派工单（3 道工序）")
        self.assertEqual([d.step.name for d in dispatches],
                         ["制布", "凹印", "质检入库"], "派工单顺序应跟工序 seq")
        self.assertEqual([d.workshop for d in dispatches],
                         ["fabric", "print", "bag"], "车间应取工序上写明的车间")
        # 每道工序都要做完整批（分批只体现在多张工单上，一张工单内不再拆）
        self.assertEqual({float(d.plan_qty) for d in dispatches}, {80.0})
        # 机台留空：自动挑一台等于替车间主任做他不知道的决定
        self.assertTrue(all(d.machine_id is None for d in dispatches))
        self.assertEqual(DispatchList.objects.filter(work_order=wo).count(), 3)

    def test_step_without_workshop_blocks_conversion(self):
        """工序没填车间 → 报错且**一张工单都不留**（整个事务回滚）。

        为什么不能"跳过没填车间的工序"：那道工序会凭空消失，用户看到
        "派工单比工序少一张"，却没有任何地方说明少了哪一道。
        """
        from mdm.models import ProcessStep
        from mes.models import WorkOrder

        self._make_steps()
        ProcessStep.objects.create(
            route=self.route, seq=4,
            name="包装", workshop="", std_hours=Decimal("1"))

        with self.assertRaises(ValueError) as cm:
            SalesOrderService.convert_to_work_orders(
                self.order_flexo.pk, [{"plan_qty": 10}])
        self.assertIn("没填车间", str(cm.exception))
        self.assertEqual(
            WorkOrder.objects.filter(sales_order=self.order_flexo).count(), 0,
            "派工失败但工单留下来了 —— 账上会有一张派不出活的工单")

    def test_route_without_steps_yields_zero_dispatch(self):
        """路线一道工序都没有 → 0 张派工单，但工单照建（不静默造无工序派工单）。"""
        wo, dispatches = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 10}])
        self.assertEqual(dispatches, [])
        self.assertEqual(wo.dispatches.count(), 0)

    def test_same_step_cannot_be_over_dispatched(self):
        """上限**没有放宽**：同一道工序再派一批、合计超计划量仍要拦住。

        这条是上一条的"反向守卫"。改成按工序统计之后，最容易出的错是
        "顺手把上限也去掉了" —— 那样同一道工序能被派两次，合计 160 > 80，
        而校验不报错（因为没人再跨行求和）。
        """
        from mes.models import DispatchList

        self._make_steps()
        wo, dispatches = SalesOrderService.convert_to_work_orders(
            self.order_flexo.pk, [{"plan_qty": 80}])
        first = dispatches[0]
        with self.assertRaises(ValueError) as cm:
            DispatchList.dispatch_from_work_order(
                wo, [{"step_id": first.step_id, "workshop": first.workshop,
                      "plan_qty": 10}])
        self.assertIn("超出工单计划数量", str(cm.exception))
        self.assertIn("本工序已派 80", str(cm.exception))
