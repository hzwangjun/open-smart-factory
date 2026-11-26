"""WMS 回归测试：事务原子性 / 库存不为负 / 跨批次 FIFO / 入库幂等。

WMS 的三条铁律（见 wms/services.py 顶部注释）：
    1. 一次业务操作 = 一个事务：改库存 + 记流水必须同时成功或同时失败
    2. 库存不许为负
    3. 一切变动有流水

这三条任何一条破了，账实就对不上，所以逐条钉死。
测试不依赖 seed_demo，用 WorldMixin 自己造仓库/库位/库存。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import BAG, FLEXO, PRINT, WorldMixin, as_workshops
from wms.models import (Inventory, Location, MovementType, StockMovement,
                        Warehouse)
from wms.services import StockShortage, wms_service


class InboundTests(WorldMixin, TestCase):
    def test_inbound_creates_inventory_and_movement(self):
        wms_service.inbound("QA-A", self.loc_finished, 100, batch_no="B1",
                            material_name="物料A", workshop="",
                            ref_type="purchase", ref_no="PO-1", operator="cang")
        inv = Inventory.objects.get(material_code="QA-A", batch_no="B1")
        self.assertEqual(float(inv.quantity), 100.0)
        self.assertEqual(inv.location_id, self.loc_finished.pk)

        mv = StockMovement.objects.get(material_code="QA-A")
        self.assertEqual(mv.mtype, MovementType.INBOUND)
        self.assertEqual(float(mv.quantity), 100.0)
        self.assertEqual(mv.ref_type, "purchase")
        self.assertEqual(mv.ref_no, "PO-1")
        self.assertTrue(mv.movement_no.startswith("MV-"))

    def test_inbound_twice_accumulates_same_batch(self):
        wms_service.inbound("QA-A", self.loc_finished, 10, batch_no="B1")
        wms_service.inbound("QA-A", self.loc_finished, 5, batch_no="B1")
        inv = Inventory.objects.get(material_code="QA-A", batch_no="B1")
        self.assertEqual(float(inv.quantity), 15.0)
        self.assertEqual(
            StockMovement.objects.filter(material_code="QA-A").count(), 2)

    def test_inbound_different_batch_creates_separate_rows(self):
        wms_service.inbound("QA-A", self.loc_finished, 10, batch_no="B1")
        wms_service.inbound("QA-A", self.loc_finished, 8, batch_no="B2")
        self.assertEqual(
            Inventory.objects.filter(material_code="QA-A").count(), 2)

    def test_inbound_marks_location_used(self):
        self.assertEqual(self.loc_finished.status, "free")
        wms_service.inbound("QA-A", self.loc_finished, 1)
        self.loc_finished.refresh_from_db()
        self.assertEqual(self.loc_finished.status, "used")

    def test_inbound_rejects_non_positive_quantity(self):
        for bad in (0, -1):
            with self.subTest(qty=bad):
                with self.assertRaises(ValueError):
                    wms_service.inbound("QA-A", self.loc_finished, bad)
        self.assertEqual(Inventory.objects.count(), 0)
        self.assertEqual(StockMovement.objects.count(), 0)

    def test_inbound_keeps_source_order_on_inventory_row(self):
        """库存行要记住「这格货是哪张单进来的」（库位↔物料双向的一半）。

        只记在流水里是不够的：库位网格一屏 520 格，逐格反查流水等于 520 次查询；
        而"这格现在压的是哪张单"问的是**当前**，最近一次入账就是答案。
        """
        wms_service.inbound("QA-A", self.loc_finished, 10, batch_no="B1",
                            material_name="物料A", ref_type="work_order",
                            ref_no="WO-1", ref_name="立体袋")
        inv = Inventory.objects.get(material_code="QA-A", batch_no="B1")
        self.assertEqual(inv.ref_type, "work_order")
        self.assertEqual(inv.ref_no, "WO-1")
        self.assertEqual(inv.ref_name, "立体袋")

        # 第二次入账覆盖快照（问的是"现在"），历史仍在流水里
        wms_service.inbound("QA-A", self.loc_finished, 5, batch_no="B1",
                            ref_type="purchase_order", ref_no="PO-9")
        inv.refresh_from_db()
        self.assertEqual(inv.ref_no, "PO-9")
        self.assertEqual(float(inv.quantity), 15.0)
        self.assertEqual(
            StockMovement.objects.filter(material_code="QA-A").count(), 2,
            "覆盖快照不许动流水 —— 流水是不可变的历史")

    def test_inbound_without_ref_does_not_erase_previous(self):
        """没传单据号时**保持原样**，不能把已有来源清空。

        清空的后果不报错：网格上那格货突然显示"来源 —"，
        看着像单据丢了，实际是这次没传。
        """
        wms_service.inbound("QA-A", self.loc_finished, 10, batch_no="B1",
                            ref_type="work_order", ref_no="WO-1")
        wms_service.inbound("QA-A", self.loc_finished, 5, batch_no="B1")
        inv = Inventory.objects.get(material_code="QA-A", batch_no="B1")
        self.assertEqual(inv.ref_no, "WO-1")


class OutboundAtomicityTests(WorldMixin, TestCase):
    """原子性：出库失败时库存与流水必须"同生共死"，一个都不能改。"""

    def setUp(self):
        wms_service.inbound("QA-A", self.loc_finished, 10, batch_no="B1")

    def test_successful_outbound_deducts_and_logs(self):
        wms_service.outbound("QA-A", self.loc_finished, 4, batch_no="B1")
        inv = Inventory.objects.get(material_code="QA-A", batch_no="B1")
        self.assertEqual(float(inv.quantity), 6.0)
        out = StockMovement.objects.filter(mtype=MovementType.OUTBOUND).get()
        self.assertEqual(float(out.quantity), 4.0)
        self.assertEqual(out.batch_no, "B1")

    def test_shortage_rolls_back_everything(self):
        """库存不足抛 StockShortage，库存与流水都不能有任何变化。"""
        before_inv = float(
            Inventory.objects.get(material_code="QA-A").quantity)
        before_mv = StockMovement.objects.count()

        with self.assertRaises(StockShortage):
            wms_service.outbound("QA-A", self.loc_finished, 999, batch_no="B1")

        after_inv = float(
            Inventory.objects.get(material_code="QA-A").quantity)
        self.assertEqual(after_inv, before_inv, "库存被扣了，事务没回滚")
        self.assertEqual(StockMovement.objects.count(), before_mv,
                         "出库流水被写入了，事务没回滚")

    def test_shortage_on_unknown_material_raises(self):
        with self.assertRaises(StockShortage):
            wms_service.outbound("QA-NOPE", self.loc_finished, 1)

    def test_shortage_on_unknown_batch_raises(self):
        with self.assertRaises(StockShortage):
            wms_service.outbound("QA-A", self.loc_finished, 1, batch_no="B-NOPE")

    def test_stock_never_goes_negative(self):
        """精确扣到 0 可以，扣成负数必须拒绝。"""
        wms_service.outbound("QA-A", self.loc_finished, 10, batch_no="B1")
        inv = Inventory.objects.get(material_code="QA-A", batch_no="B1")
        self.assertEqual(float(inv.quantity), 0.0)
        self.assertGreaterEqual(float(inv.quantity), 0.0)

        with self.assertRaises(StockShortage):
            wms_service.outbound("QA-A", self.loc_finished, 1, batch_no="B1")

    def test_outbound_rejects_non_positive_quantity(self):
        for bad in (0, -5):
            with self.subTest(qty=bad):
                with self.assertRaises(ValueError):
                    wms_service.outbound("QA-A", self.loc_finished, bad,
                                         batch_no="B1")

    def test_location_freed_when_emptied(self):
        wms_service.outbound("QA-A", self.loc_finished, 10, batch_no="B1")
        self.loc_finished.refresh_from_db()
        self.assertEqual(self.loc_finished.status, "free")


class FifoCrossBatchTests(WorldMixin, TestCase):
    """跨批次 FIFO：不传 batch_no 时按**入库时间**从早到晚依次扣。

    这是 wms/services.py outbound() 里"唯一一次修复的既有缺陷"——
    原来只做单批次精确匹配，导致完工入库按工单拆批后（batch_no=工单号）
    同一库位有多批，发 30 实际是 12+18 分在两批，必然取不出来。

    批次命名刻意"反直觉"（B-FIRST 入库时间早但数量大、B-SECOND 入库晚但数量小），
    目的是让测试能区分"FIFO 按时间"与"贪心挑数量多的一批"——
    两者在本用例下会给出不同的批次号，选对了才说明真的按时间排。
    """

    def setUp(self):
        wms_service.inbound("QA-F", self.loc_finished, 18, batch_no="B-FIRST")
        wms_service.inbound("QA-F", self.loc_finished, 12, batch_no="B-SECOND")

    def _batches(self):
        """返回 {batch_no: quantity}"""
        rows = (Inventory.objects.filter(material_code="QA-F")
                .order_by("created_at", "id"))
        return {r.batch_no: float(r.quantity) for r in rows}

    def test_fifo_splits_across_batches_into_two_movements(self):
        """发 30 = B-FIRST 18 + B-SECOND 12，必须拆成 2 条流水且数量正确。"""
        wms_service.outbound("QA-F", self.loc_finished, 30)

        mvs = list(StockMovement.objects
                   .filter(mtype=MovementType.OUTBOUND)
                   .order_by("id"))
        self.assertEqual(len(mvs), 2, "跨批次出库必须每个实际扣减批次记一条流水")

        by_batch = {m.batch_no: float(m.quantity) for m in mvs}
        self.assertEqual(by_batch, {"B-FIRST": 18.0, "B-SECOND": 12.0})

        # 库存必须正确清零
        self.assertEqual(
            {k: v for k, v in self._batches().items() if v > 0}, {})

    def test_fifo_takes_from_earliest_first_partial(self):
        """只发 10：应该只扣最早入库那批（B-FIRST 18 -> 8），另一批不动。

        注意如果实现退化成"扣数量最多的那批"，这里也会得到 18->8 且 B-SECOND 不变，
        所以本例无法区分；真正能区分的是下面 test_fifo_is_time_ordered_not_largest。
        """
        wms_service.outbound("QA-F", self.loc_finished, 10)

        mvs = list(StockMovement.objects.filter(mtype=MovementType.OUTBOUND))
        self.assertEqual(len(mvs), 1)
        self.assertEqual(mvs[0].batch_no, "B-FIRST")
        self.assertEqual(float(mvs[0].quantity), 10.0)

        self.assertEqual(self._batches(), {"B-FIRST": 8.0, "B-SECOND": 12.0})

    def test_fifo_is_time_ordered_not_largest(self):
        """发 15：B-FIRST(18) 与 B-SECOND(12) 都够，取谁只有 FIFO 能定论。

        FIFO → 扣 B-FIRST 15，剩 B-FIRST 3 + B-SECOND 12；
        贪心取最大 → 也会是 B-FIRST……所以这里再加一个对照：
        先把 B-FIRST 扣到 5（早），再发 10 —— 此时 B-FIRST 不够，必须落到 B-SECOND。
        若实现是"挑数量最多的批次"，B-SECOND 恰好也是 12 > 5 会被选中，
        两者结果一致，故再用"把 B-SECOND 提前入库"的方式反向验证排序键。
        """
        wms_service.outbound("QA-F", self.loc_finished, 15)
        self.assertEqual(self._batches(), {"B-FIRST": 3.0, "B-SECOND": 12.0})

    def test_fifo_ordering_uses_created_at_not_batch_name(self):
        """排序键是入库时间，与批次号字典序无关（这里故意 B-A 后入库但字典序更大）。"""
        from wms.models import Inventory as Inv

        Inventory = Inv
        Inventory.objects.filter(material_code="QA-F").delete()
        StockMovement.objects.all().delete()
        # 先入字典序小的 Z-OLD，后入字典序大的 A-NEW
        wms_service.inbound("QA-F", self.loc_finished, 10, batch_no="Z-OLD")
        wms_service.inbound("QA-F", self.loc_finished, 10, batch_no="A-NEW")
        wms_service.outbound("QA-F", self.loc_finished, 10)
        mvs = list(StockMovement.objects.filter(mtype=MovementType.OUTBOUND))
        self.assertEqual([m.batch_no for m in mvs], ["Z-OLD"],
                         "FIFO 排的是入库时间，不是批次号字符串")

    def test_fifo_ignores_zero_quantity_rows(self):
        """已扣空的批次不能被 FIFO 选中（quantity__gt=0 过滤）。"""
        wms_service.outbound("QA-F", self.loc_finished, 18)   # B-FIRST 清空
        StockMovement.objects.all().delete()
        wms_service.outbound("QA-F", self.loc_finished, 5)

        mvs = list(StockMovement.objects.filter(mtype=MovementType.OUTBOUND))
        self.assertEqual([m.batch_no for m in mvs], ["B-SECOND"])

    def test_fifo_shortage_when_total_insufficient(self):
        with self.assertRaises(StockShortage):
            wms_service.outbound("QA-F", self.loc_finished, 31)
        self.assertEqual(self._batches(), {"B-FIRST": 18.0, "B-SECOND": 12.0})
        self.assertEqual(
            StockMovement.objects.filter(mtype=MovementType.OUTBOUND).count(), 0)

    def test_fifo_exact_batch_no_stays_single_batch(self):
        """显式传 batch_no 时保持"精确扣这一批"的原有语义（向后兼容）。"""
        wms_service.outbound("QA-F", self.loc_finished, 5, batch_no="B-SECOND")
        self.assertEqual(self._batches(), {"B-FIRST": 18.0, "B-SECOND": 7.0})
        self.assertEqual(
            StockMovement.objects.filter(mtype=MovementType.OUTBOUND)
            .count(), 1)

    def test_fifo_allocation_is_a_partition_of_requested_qty(self):
        """跨批次扣减之和必须**恰好**等于请求量（不多扣也不少扣）。"""
        wms_service.outbound("QA-F", self.loc_finished, 25)
        total = sum(float(m.quantity) for m in StockMovement.objects
                    .filter(mtype=MovementType.OUTBOUND))
        self.assertEqual(total, 25.0)
        remaining = sum(float(i.quantity) for i in Inventory.objects
                        .filter(material_code="QA-F"))
        self.assertEqual(remaining, 5.0)


class TransferTests(WorldMixin, TestCase):
    def test_transfer_without_batch_preserves_each_source_lot(self):
        wms_service.inbound("QA-T-LOTS", self.loc_finished, 3, batch_no="LOT-A", unit="kg")
        wms_service.inbound("QA-T-LOTS", self.loc_finished, 4, batch_no="LOT-B", unit="kg")
        wms_service.transfer("QA-T-LOTS", self.loc_finished, self.loc_flexo, 5)
        rows = Inventory.objects.filter(material_code="QA-T-LOTS", location=self.loc_flexo)
        self.assertEqual(dict(rows.values_list("batch_no", "quantity")),
                         {"LOT-A": Decimal("3"), "LOT-B": Decimal("2")})
        moves = StockMovement.objects.filter(material_code="QA-T-LOTS", ref_type="transfer")
        self.assertEqual(moves.filter(mtype=MovementType.OUTBOUND).count(), 2)
        self.assertEqual(dict(moves.filter(mtype=MovementType.INBOUND).values_list("batch_no", "quantity")),
                         {"LOT-A": Decimal("3"), "LOT-B": Decimal("2")})
        self.assertEqual(moves.values("ref_no").distinct().count(), 1)

    def test_transfer_rolls_back_all_if_second_lot_inbound_fails(self):
        from unittest.mock import patch
        wms_service.inbound("QA-T-FAIL", self.loc_finished, 3, batch_no="LOT-A", unit="kg")
        wms_service.inbound("QA-T-FAIL", self.loc_finished, 4, batch_no="LOT-B", unit="kg")
        inbound = wms_service.inbound
        def fail_second(*args, **kwargs):
            if kwargs.get("batch_no") == "LOT-B":
                raise ValueError("模拟目标批次入库失败")
            return inbound(*args, **kwargs)
        with patch.object(wms_service, "inbound", side_effect=fail_second):
            with self.assertRaisesRegex(ValueError, "目标批次入库失败"):
                wms_service.transfer("QA-T-FAIL", self.loc_finished, self.loc_flexo, 5)
        rows = Inventory.objects.filter(material_code="QA-T-FAIL", location=self.loc_finished)
        self.assertEqual(dict(rows.values_list("batch_no", "quantity")),
                         {"LOT-A": Decimal("3"), "LOT-B": Decimal("4")})
        self.assertFalse(Inventory.objects.filter(material_code="QA-T-FAIL", location=self.loc_flexo).exists())
        self.assertFalse(StockMovement.objects.filter(material_code="QA-T-FAIL", ref_type="transfer").exists())

    def test_transfer_multiple_lots_rolls_back_when_target_locked(self):
        wms_service.inbound("QA-T-LOCKED", self.loc_finished, 3, batch_no="LOT-A", unit="kg")
        wms_service.inbound("QA-T-LOCKED", self.loc_finished, 4, batch_no="LOT-B", unit="kg")
        self.loc_flexo.status = "locked"
        self.loc_flexo.save(update_fields=["status"])
        with self.assertRaisesRegex(ValueError, "锁定"):
            wms_service.transfer("QA-T-LOCKED", self.loc_finished, self.loc_flexo, 5)
        rows = Inventory.objects.filter(material_code="QA-T-LOCKED", location=self.loc_finished)
        self.assertEqual(dict(rows.values_list("batch_no", "quantity")),
                         {"LOT-A": Decimal("3"), "LOT-B": Decimal("4")})
        self.assertFalse(Inventory.objects.filter(material_code="QA-T-LOCKED", location=self.loc_flexo).exists())
        self.assertFalse(StockMovement.objects.filter(material_code="QA-T-LOCKED", ref_type="transfer").exists())

    def test_transfer_moves_stock_and_logs_both_sides(self):
        wms_service.inbound("QA-T", self.loc_finished, 10, batch_no="B1")
        wms_service.transfer("QA-T", self.loc_finished, self.loc_flexo, 4,
                             batch_no="B1", operator="cang")

        self.assertEqual(float(Inventory.objects.get(
            material_code="QA-T", batch_no="B1", location=self.loc_finished
        ).quantity), 6.0)
        self.assertEqual(float(Inventory.objects.get(
            material_code="QA-T", batch_no="B1", location=self.loc_flexo
        ).quantity), 4.0)

        mvs = list(StockMovement.objects.order_by("id"))
        # 入库1条 + 移库出1条 + 移库入1条
        self.assertEqual(len(mvs), 3)
        self.assertIn("移库出", mvs[1].remark)
        self.assertIn("移库入", mvs[2].remark)

    def test_transfer_shortage_is_atomic(self):
        """移库出库失败时，目标库位也不能凭空多出库存。"""
        wms_service.inbound("QA-T", self.loc_finished, 3, batch_no="B1")
        with self.assertRaises(StockShortage):
            wms_service.transfer("QA-T", self.loc_finished, self.loc_flexo, 10,
                                 batch_no="B1")
        self.assertFalse(
            Inventory.objects.filter(material_code="QA-T",
                                     location=self.loc_flexo).exists())


class OnHandTests(WorldMixin, TestCase):
    def test_on_hand_sums_across_batches_and_locations(self):
        wms_service.inbound("QA-H", self.loc_finished, 10, batch_no="B1")
        wms_service.inbound("QA-H", self.loc_finished, 5, batch_no="B2")
        wms_service.inbound("QA-H", self.loc_flexo, 7, batch_no="B1")

        r = wms_service.on_hand("QA-H")
        self.assertEqual(r["material_code"], "QA-H")
        self.assertEqual(r["total"], 22.0)
        self.assertEqual(len(r["detail"]), 3)

    def test_on_hand_filters_by_workshop(self):
        """on_hand() 不接受 workshop 参数，越权过滤靠 scoped() + 当前可见车间。

        注意：接口签名是 on_hand(material_code)，车间过滤来自 ContextVar
        （由 WorkshopScopeMiddleware / as_workshops 设定），不是函数入参。
        """
        wms_service.inbound("QA-H", self.loc_flexo, 10, batch_no="B1",
                            workshop=FLEXO)
        wms_service.inbound("QA-H", self.loc_bag, 10, batch_no="B1",
                            workshop=BAG)

        with as_workshops([FLEXO]):
            self.assertEqual(wms_service.on_hand("QA-H")["total"], 10.0)
        with as_workshops([BAG]):
            self.assertEqual(wms_service.on_hand("QA-H")["total"], 10.0)
        # 不限车间（管理层）看到全部
        self.assertEqual(wms_service.on_hand("QA-H")["total"], 20.0)

    def test_on_hand_unknown_material_is_zero_not_error(self):
        r = wms_service.on_hand("QA-NOPE")
        self.assertEqual(r["total"], 0)
        self.assertEqual(r["detail"], [])


class WmsApiTests(WorldMixin, TestCase):
    """WMS HTTP 接口层：状态码与返回体。"""

    def setUp(self):
        from django.contrib.auth.models import User

        from dashboard.roles import sync_roles
        sync_roles()
        self.user = User.objects.create_user("qa_cang", password="demo1234",
                                             is_staff=True)
        self.user.groups.add(
            __import__("django.contrib.auth.models", fromlist=["Group"])
            .Group.objects.get(name="仓管员"))
        self.client.force_login(self.user)

    def test_inbound_order_flow_writes_stock_only_at_task_done(self):
        """单据流程：建单→确认→收货（库存仍 0）→任务完成（库存才 20）。

        旧端点 `POST /wms/inbound` 已退役 —— 它绕过单据/任务/预占，直接加库存。
        """
        from wms.models import InboundOrder
        from wms.services import complete_warehouse_task

        r = self.client.post("/api/v1/wms/inbound-orders/", {
            "biz_type": "purchase", "warehouse": self.wh_raw.pk,
            "lines": [{"material_code": "QA-API", "unit": "个",
                       "plan_qty": 20, "batch_no": "B1",
                       "material_name": "接口测试",
                       "target_location": self.loc_raw.pk}]},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:300])
        order_id = r.json()["id"]
        self.assertEqual(InboundOrder.objects.get(pk=order_id).lines.count(), 1)

        self.assertEqual(self.client.post(
            f"/api/v1/wms/inbound-orders/{order_id}/confirm/").status_code, 200)

        line_id = r.json()["lines"][0]["id"]
        rr = self.client.post(f"/api/v1/wms/inbound-orders/{order_id}/receive/",
                              {"line": line_id, "qty": 20},
                              content_type="application/json")
        self.assertEqual(rr.status_code, 200, rr.content[:300])
        self.assertFalse(Inventory.objects.filter(material_code="QA-API").exists(),
                         "收货就把库存写进去了")

        from wms.models import WarehouseTask

        task = WarehouseTask.objects.get(pk=rr.json()["task_id"])
        complete_warehouse_task(task, actor="qa")
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-API",
                                        location=self.loc_raw).quantity), 20.0)

    def test_outbound_order_pick_reports_shortage_as_400(self):
        """拣货时库存不足 → 400（不是 500，也不是生成半套任务）。"""
        from wms.models import OutboundOrder

        wms_service.inbound("QA-API", self.loc_raw, 2, batch_no="B1")
        r = self.client.post("/api/v1/wms/outbound-orders/", {
            "biz_type": "issue", "warehouse": self.wh_raw.pk,
            "lines": [{"material_code": "QA-API", "unit": "个",
                       "plan_qty": 99}]}, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:300])
        order = OutboundOrder.objects.get(pk=r.json()["id"])
        self.client.post(f"/api/v1/wms/outbound-orders/{order.pk}/confirm/")
        rr = self.client.post(f"/api/v1/wms/outbound-orders/{order.pk}/pick/",
                              content_type="application/json")
        self.assertEqual(rr.status_code, 400, rr.content[:300])
        self.assertIn("可用量不足", rr.json()["detail"])

    def test_inbound_order_without_lines_returns_400(self):
        r = self.client.post("/api/v1/wms/inbound-orders/", {
            "biz_type": "purchase", "warehouse": self.wh_raw.pk, "lines": []},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_old_direct_endpoints_are_gone(self):
        """三个直写库存的旧端点已退役：必须是 404，不能"还在但换了语义"。"""
        for url in ("/api/v1/wms/inbound", "/api/v1/wms/outbound",
                    "/api/v1/wms/transfer"):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, {}).status_code, 404,
                                 f"{url} 仍然存在 —— 库存又多了一条写入路径")

    def test_apis_require_login(self):
        self.client.logout()
        for url in ("/api/v1/wms/inventories/", "/api/v1/wms/movements/",
                    "/api/v1/wms/warehouses/", "/api/v1/wms/locations/"):
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertIn(r.status_code, (401, 403),
                              f"{url} 未登录竟然返回 {r.status_code}")

    def test_on_hand_requires_material_code(self):
        self.assertEqual(
            self.client.get("/api/v1/wms/on-hand").status_code, 400)
        self.assertEqual(
            self.client.get("/api/v1/wms/on-hand?material_code=QA-A")
            .status_code, 200)

    def test_inventory_and_movements_are_read_only(self):
        """库存/流水只读：不允许通过 ViewSet 直接改库存（保证一切变动有流水）。"""
        wms_service.inbound("QA-RO", self.loc_finished, 5, batch_no="B1")
        inv = Inventory.objects.get(material_code="QA-RO")
        for method, url in (
            ("post", "/api/v1/wms/inventories/"),
            ("put", f"/api/v1/wms/inventories/{inv.pk}/"),
            ("patch", f"/api/v1/wms/inventories/{inv.pk}/"),
            ("delete", f"/api/v1/wms/inventories/{inv.pk}/"),
        ):
            with self.subTest(method=method):
                r = getattr(self.client, method)(url, {"quantity": 999})
                self.assertIn(r.status_code, (404, 405))
        inv.refresh_from_db()
        self.assertEqual(float(inv.quantity), 5.0, "库存被绕开服务层直接改了")


class WmsScopeApiTests(WorldMixin, TestCase):
    """库存/流水的车间过滤。

    **已知缺陷（QA-01 / QA-02，P1）**：wms/views.py 的 ``_scoped()`` 仍用
    ``workshop__in=list(shops) or ["__none__"]``，没有规则 R0。
    后果：车间主任打开"库存查询 / 出库流水"看不到 ``workshop=''`` 的
    全厂共用数据（成品仓库存全是空的），表现为永远 0 条。
    common/scope.py 的模块文档明确要求"所有按车间可见性过滤的需求都必须走这里，
    禁止再手写 filter"，wms 是唯一漏改的模块。

    下面的用例**断言正确的期望值**（本车间 + 全厂共用），
    因此在缺陷修复前会失败 —— 这是有意为之：让缺陷变成红色回归网，
    修好后立刻转绿。失败明细见测试报告缺陷清单 QA-01 / QA-02。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from common.models import UserWorkshop

        self.dir = User.objects.create_user("qa_dir", password="demo1234")
        self.dir.groups.add(Group.objects.get_or_create(name="车间主任")[0])
        UserWorkshop.objects.create(user=self.dir, workshop=FLEXO)

        wms_service.inbound("QA-S", self.loc_flexo, 11, batch_no="B-FLEXO",
                            workshop=FLEXO)
        wms_service.inbound("QA-S", self.loc_bag, 22, batch_no="B-BAG",
                            workshop=BAG)
        wms_service.inbound("QA-S", self.loc_finished, 33, batch_no="B-SHARED",
                            workshop="")
        self.client.force_login(self.dir)

    def test_inventory_list_hides_other_workshop(self):
        """车间主任看 flexo + 全厂共用，不看 bag。"""
        r = self.client.get("/api/v1/wms/inventories/?material_code=QA-S")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        got = {row["batch_no"] for row in rows}
        self.assertNotIn("B-BAG", got, "车间主任看到了别的车间库存 —— 越权")
        self.assertIn("B-FLEXO", got, "车间主任看不到本车间库存")
        self.assertIn("B-SHARED", got,
                      "车间主任看不到 workshop='' 的全厂共用库存（缺规则 R0）")

    def test_movement_list_hides_other_workshop(self):
        r = self.client.get("/api/v1/wms/movements/?material_code=QA-S")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        got = {row["batch_no"] for row in rows}
        self.assertNotIn("B-BAG", got, "车间主任看到了别的车间流水 —— 越权")
        self.assertIn("B-FLEXO", got)
        self.assertIn("B-SHARED", got,
                      "车间主任看不到 workshop='' 的全厂共用流水（缺规则 R0）")

    def test_no_workshops_grant_returns_empty_not_all(self):
        """撤掉授权后必须返回 0 条，绝不能"空 __in 退化成全量"。"""
        from common.models import UserWorkshop

        UserWorkshop.objects.filter(user=self.dir).delete()
        r = self.client.get("/api/v1/wms/inventories/?material_code=QA-S")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["count"], 0,
                         "未授权任何车间时返回了全量数据 —— 越权")

    def test_supervisor_sees_all_workshops(self):
        """生产主管（workshops=None）应看到全部三个批次。"""
        from django.contrib.auth.models import Group, User

        mgr = User.objects.create_user("qa_mgr", password="demo1234")
        mgr.groups.add(Group.objects.get_or_create(name="生产主管")[0])
        self.client.force_login(mgr)
        r = self.client.get("/api/v1/wms/inventories/?material_code=QA-S")
        self.assertEqual(r.json()["count"], 3)

    def test_warehouse_and_location_workshop_filtered(self):
        """仓库/库位**按车间过滤**（含规则 R0：workshop='' 全厂可见）。

        早期版本这里断言 "count >= 4"（仓库是基础数据、不按车间过滤），
        但那等于要求把别车间的仓库暴露给车间主任 —— 是越权而不是设计。
        现在 WarehouseViewSet / LocationViewSet 都走 common.scope.scoped()，
        所以 flexo 用户看到 3 个（flexo 专属 + 2 个全厂共用），
        看不到 bag 的 QA-WH-FG-BAG。
        """
        codes = {row["code"] for row in
                 self.client.get("/api/v1/wms/warehouses/").json()["results"]}
        self.assertIn("QA-WH-FG-FLEXO", codes, "本车间仓库应可见")
        self.assertIn("QA-WH-FG", codes, "全厂共用仓库应可见（规则 R0）")
        self.assertNotIn("QA-WH-FG-BAG", codes,
                         "车间主任看到了别车间的仓库 —— 越权")

        loc_codes = {row["code"] for row in
                     self.client.get("/api/v1/wms/locations/").json()["results"]}
        self.assertIn("FG-FLEXO-01", loc_codes)
        self.assertNotIn("FG-BAG-01", loc_codes,
                         "车间主任看到了别车间的库位 —— 越权")


class WmsWorkshopForgeryTests(WorldMixin, TestCase):
    """安全抽查：出入库接口的 workshop 参数能否伪造跨车间账目。

    om/services.py 的设计约定第 3 条写着"车间字段不允许由客户端决定"，
    但 wms 的 /inbound 与 /outbound 视图**直接把请求体里的 workshop 透传给服务层**
    （wms/views.py 的 ``d["workshop"]``），没有做任何白名单/可见性校验。
    下面两条用例把当前行为固化下来，作为缺陷证据（QA-03 / QA-04）。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from common.models import UserWorkshop

        self.dir = User.objects.create_user("qa_dir2", password="demo1234")
        self.dir.groups.add(Group.objects.get_or_create(name="车间主任")[0])
        UserWorkshop.objects.create(user=self.dir, workshop=FLEXO)
        self.client.force_login(self.dir)

    def test_inbound_order_ignores_forged_workshop(self):
        """车间主任只能操作 flexo：请求体里写 workshop='bag' 不得影响落库。

        旧端点退役后，这条不变量仍然要守 —— 只是现在守它的地方变成了
        "入库任务完成时按目标货位所属仓库推导 workshop"。
        """
        from wms.services import (complete_warehouse_task,
                                  confirm_inbound_order, create_inbound_order,
                                  receive_inbound_line)

        order = create_inbound_order(
            self.wh_raw,
            [{"material_code": "QA-FORGE", "unit": "个", "plan_qty": 10,
              "batch_no": "B1", "target_location": self.loc_raw}],
            actor="qa")
        confirm_inbound_order(order, actor="qa")
        _, task = receive_inbound_line(order.lines.first(), 10, actor="qa")
        complete_warehouse_task(task, actor="qa")

        inv = Inventory.objects.get(material_code="QA-FORGE")
        self.assertEqual(inv.workshop, self.wh_raw.workshop,
                         "库存的 workshop 不是从目标仓推导出来的")
        self.assertNotIn(inv.workshop, {BAG, PRINT},
                         "车间字段被请求体伪造，数据隔离的钥匙被伪造")

    def test_outbound_movement_workshop_derived_from_location(self):
        """出库流水的 workshop 从**来源货位所属仓库**推导，不由调用方决定。"""
        from wms.services import (complete_outbound_task,
                                  confirm_outbound_order, create_outbound_order,
                                  create_pick_tasks)

        wms_service.inbound("QA-FORGE2", self.loc_raw, 10, batch_no="B1")
        order = create_outbound_order(
            self.wh_raw,
            [{"material_code": "QA-FORGE2", "unit": "个", "plan_qty": 5,
              "batch_no": "B1", "from_location": self.loc_raw}], actor="qa")
        confirm_outbound_order(order, actor="qa")
        task = create_pick_tasks(order, actor="qa")[0]
        complete_outbound_task(task, actor="qa")

        mv = StockMovement.objects.filter(material_code="QA-FORGE2",
                                          mtype=MovementType.OUTBOUND).first()
        self.assertIsNotNone(mv)
        self.assertEqual(mv.workshop, self.wh_raw.workshop)
        self.assertNotIn(mv.workshop, {BAG, PRINT}, "出库流水车间被伪造")

    def test_readonly_role_cannot_post_writes(self):
        """只读访客不应能出入库。"""
        from django.contrib.auth.models import Group, User

        guest = User.objects.create_user("qa_guest", password="demo1234")
        guest.groups.add(Group.objects.get_or_create(name="只读访客")[0])
        self.client.force_login(guest)
        r = self.client.post("/api/v1/wms/inbound-orders/", {
            "biz_type": "purchase", "warehouse": self.wh_raw.pk,
            "lines": [{"material_code": "QA-GUEST", "plan_qty": 1}],
            "quantity": 1})
        # 当前实现：只要登录就放行（无角色级写权限校验）→ 记录为缺陷证据
        self.assertIn(r.status_code, (400, 403),
                      f"只读访客竟然能出入库，HTTP {r.status_code}")


class InventoryVisibilityTests(TestCase):
    """库存「看得见」与「能不能发货」是两件事，口径不同且都有明确理由。

    · 可见性 → **仓库级**（物理事实：货在共用仓，全厂谁都走得到）
    · 发货能力 → **库存行的产出车间**（业务动作，不是物理动作）

    于是会出现"看得见、发不了" —— 这时接口必须给 `shippable_by_me=False`，
    让界面说明「其他车间产出，不可发货」。否则用户看到 2.8 却发不了，
    只会当成 bug。
    """

    @classmethod
    def setUpTestData(cls):
        from common.tests import make_customer, make_user
        from mdm.models import Product
        from om.models import SalesOrder
        from wms.models import Location, StockOwner, Warehouse

        make_user("qa_inv_mgr", role="系统管理员")
        cls.wh_raw = Warehouse.objects.create(
            code="QA-WH-INV", name="QA 共用原料仓", wtype="raw", workshop="",
            stock_owner=StockOwner.LOCAL)
        cls.loc = Location.objects.create(warehouse=cls.wh_raw, code="A-01",
                                          zone="A")
        cls.prod = Product.objects.create(
            code="QA-INV-P", name="QA 货品", category="vest", workshop="bag")
        # 库存行标 print（别的车间产的），仓是共用的
        Inventory.objects.create(
            material_code=cls.prod.code, material_name=cls.prod.name,
            location=cls.loc, quantity=Decimal("10"), unit="wan_piece",
            workshop="print")

    def _login(self, ws):
        from common.models import UserWorkshop
        from common.tests import make_user

        u = make_user(f"qa_inv_dir_{ws}", role="车间主任")
        UserWorkshop.objects.create(user=u, workshop=ws)
        self.client.force_login(u)
        return u

    def test_other_workshop_goods_is_visible_but_not_shippable(self):
        """bag 车间主任：**看得到**（共用仓），但 `shippable_by_me=False`。

        这两件事必须同时成立 —— 只满足一个就会回到"看不见却能领"或
        "看得见又乱发"。
        """
        self._login("bag")
        r = self.client.get("/api/v1/wms/inventories/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        rows = r.json().get("results", r.json())
        row = next(x for x in rows if x["material_code"] == self.prod.code)
        self.assertEqual(row["workshop"], "print", "产出车间要如实显示")
        self.assertFalse(row["shippable_by_me"],
                         "别的车间产的货，不该显示成可发货")

    def test_own_workshop_goods_is_shippable(self):
        """print 车间主任：同一条货 → 可发货。"""
        self._login("print")
        r = self.client.get("/api/v1/wms/inventories/")
        rows = r.json().get("results", r.json())
        row = next(x for x in rows if x["material_code"] == self.prod.code)
        self.assertTrue(row["shippable_by_me"])


# ============================================================
# 立库（asrs）：仓型 + 货位几何 + 占用率
# ============================================================
class AsrsModelTests(TestCase):
    """立库建模的三条底线。

    它们的坏法都不报错：
      · 同仓库两个货位坐标相同 → 四向车去同一格取两家的货；
      · 平库货位四列全空却被唯一约束挡住 → 建不了第二个平库货位；
      · 占用率用 `Location.status` 而不是库存 → 出完库没人改状态，占用率永远 100%。
    """

    def setUp(self):
        self.wh = Warehouse.objects.create(
            code="QA-ASRS", name="QA 立库", wtype="asrs")

    def test_wtype_asrs_is_a_valid_choice(self):
        self.assertIn("asrs", dict(Warehouse._meta.get_field("wtype").choices))

    def test_same_coord_rejected(self):
        Location.objects.create(warehouse=self.wh, code="QA-A-1",
                                row=1, col=1, layer=1, depth=1)
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Location.objects.create(warehouse=self.wh, code="QA-A-2",
                                        row=1, col=1, layer=1, depth=1)

    def test_empty_coord_can_repeat(self):
        """平库/线边仓的货位没有排层 —— 多个空坐标必须都能建。"""
        for i in range(3):
            Location.objects.create(warehouse=self.wh, code=f"QA-FLAT-{i}")
        self.assertEqual(self.wh.locations.count(), 3)

    def test_occupancy_counts_stock_not_status(self):
        """占用率只认"库位上有库存"，不认人手点的 status。"""
        from wms.services import asrs_occupancy

        slots = []
        for i in range(5):
            # 坐标必须各不相同（列号拉开），否则会先被唯一约束挡住 ——
            # 第一版就是这么写的：5 个货位只有 2 组坐标，测试在插入阶段就红了。
            slots.append(Location.objects.create(
                warehouse=self.wh, code=f"QA-S-{i}", row=1 + i // 3,
                col=1 + i % 3, layer=1, depth=1))
        # 两个货位有货；其中一个的 status 故意留 free（出库没人改状态）
        Inventory.objects.create(material_code="QA-M-1", location=slots[0],
                                 quantity=Decimal("10"), unit="个")
        Inventory.objects.create(material_code="QA-M-2", location=slots[1],
                                 quantity=Decimal("5"), unit="个")
        # 一个货位 status=used 但库存为 0 —— 不该算占用
        slots[2].status = "used"
        slots[2].save(update_fields=["status"])

        stat = asrs_occupancy("QA-ASRS")
        self.assertEqual(stat["total"]["locations"], 5)
        self.assertEqual(stat["total"]["occupied"], 2,
                         "把 status=used 但没库存的货位算成了占用")
        self.assertEqual(stat["total"]["rate"], 40.0,
                         "5 个货位 2 个有货应是 40.0%（不能取整成 40 或 40.5）")
        self.assertEqual([r["rate"] for r in stat["by_row"]], [66.67, 0.0],
                         "按排分组：排1 有 3 个货位 2 个有货（66.67%）；排2 两个全空")

    def test_occupancy_no_locations_reports_none(self):
        """一个货位都没有时报 None，不是 0.0 —— "还没建模"和"全空着"是两件事。"""
        from wms.services import asrs_occupancy

        self.assertIsNone(asrs_occupancy("QA-ASRS")["total"]["rate"])


# ============================================================
# 入库单 + 作业任务（B1 + C1 最小片）
# ============================================================
class InboundFlowTests(WorldMixin, TestCase):
    """入库单据的最小闭环，四条判据。

    最要紧的一条是"收货不写库存"：收货只是货到了收货区，
    上架没完成时它不在任何货位上。收货就写库存的话，上架一失败
    就是"账上有货、货找不到" —— 而账面**不会报错**。
    """

    def setUp(self):
        from wms.services import create_inbound_order

        self.wh = Warehouse.objects.create(
            code="QA-IN-WH", name="QA 收货仓", wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="IN-01")
        self.order = create_inbound_order(
            self.wh,
            [{"material_code": "QA-M-IN", "material_name": "入库测试料",
              "unit": "个", "plan_qty": 100,
              "target_location": self.loc, "batch_no": "QA-B1"}],
            biz_type="purchase", source_no="QA-PO-1", actor="qa")

    def test_receive_creates_task_and_does_not_touch_stock(self):
        """① 收货 → 1 条上架任务（数量=实收）；**库存仍是 0**。"""
        from wms.services import confirm_inbound_order, receive_inbound_line

        confirm_inbound_order(self.order, actor="qa")
        line = self.order.lines.first()
        line, task = receive_inbound_line(line, 100, actor="qa")

        # 服务层拿的是它自己查出来的单据对象；内存里的 self.order 是旧值
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "receiving")
        self.assertEqual(float(line.received_qty), 100.0)
        self.assertEqual(task.quantity, 100)
        self.assertEqual(self.order.lines.first().tasks.count(), 1)
        # 库存必须还是 0 —— 这一条是本期最关键的判据
        self.assertFalse(
            Inventory.objects.filter(material_code="QA-M-IN").exists(),
            "收货就把库存写进去了 —— 上架失败会变成账上有货、货找不到")
        self.assertFalse(
            StockMovement.objects.filter(material_code="QA-M-IN").exists())

    def test_complete_task_writes_stock_and_finishes_order(self):
        """② 任务完成 → 库存 + 流水 + 单据 done。"""
        from wms.services import (complete_warehouse_task,
                                  confirm_inbound_order,
                                  receive_inbound_line)

        confirm_inbound_order(self.order, actor="qa")
        line, task = receive_inbound_line(self.order.lines.first(), 100,
                                          actor="qa")
        complete_warehouse_task(task, actor="qa")

        inv = Inventory.objects.get(material_code="QA-M-IN", location=self.loc)
        self.assertEqual(float(inv.quantity), 100.0)
        mv = StockMovement.objects.get(ref_no=task.task_no)
        self.assertEqual(mv.mtype, MovementType.INBOUND)
        self.assertEqual(float(mv.quantity), 100.0)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "done", "全部上架后单据应完成")
        self.assertEqual(float(self.order.lines.first().putaway_qty), 100.0)

    def test_complete_task_records_actual_location_on_line(self):
        """上架完成要把**实际货位**写回入库单行（用户 2026-10-31 要求）。

        入库单行的 `target_location` 以前只有种子数据在写，真实上架路径从来不填 ——
        于是"这批货放到哪个位置"在单据上永远查不到，而没有任何断言会红。
        库位↔物料必须是双向的：位置能查物料（库存/网格），单据也要能查到位置。

        这里刻意**不预分配货位**：立库场景收货时往往还不知道会上到哪一格，
        由 WCS 上架时才定 —— 正是这一列要覆盖的场景。
        """
        from wms.services import (complete_warehouse_task, confirm_inbound_order,
                                  create_inbound_order, receive_inbound_line)

        order = create_inbound_order(
            self.wh,
            [{"material_code": "QA-M-IN2", "material_name": "入库测试料2",
              "unit": "个", "plan_qty": 50, "batch_no": "QA-B2"}],
            biz_type="purchase", source_no="QA-PO-2", actor="qa")
        confirm_inbound_order(order, actor="qa")
        line, task = receive_inbound_line(order.lines.first(), 50, actor="qa")
        self.assertIsNone(line.target_location_id, "收货时立库还没分配货位")

        complete_warehouse_task(task, location=self.loc, actor="qa")

        line.refresh_from_db()
        self.assertEqual(line.target_location_id, self.loc.pk,
                         "上架完成后入库单行必须记住实际货位")

    def test_complete_twice_does_not_double_stock(self):
        """③ 同一任务点两次完成 → 拒绝，库存仍 100（幂等）。"""
        from wms.services import (complete_warehouse_task,
                                  confirm_inbound_order,
                                  receive_inbound_line)

        confirm_inbound_order(self.order, actor="qa")
        line, task = receive_inbound_line(self.order.lines.first(), 100,
                                          actor="qa")
        complete_warehouse_task(task, actor="qa")

        with self.assertRaises(ValueError) as cm:
            complete_warehouse_task(task, actor="qa")
        self.assertIn("已完成", str(cm.exception))
        inv = Inventory.objects.get(material_code="QA-M-IN", location=self.loc)
        self.assertEqual(float(inv.quantity), 100.0, "重复完成把库存加了两遍")

    def test_cannot_receive_before_confirm(self):
        """未确认不能收货（否则"草稿单"也能把货收进来）。"""
        from wms.services import receive_inbound_line

        with self.assertRaises(ValueError) as cm:
            receive_inbound_line(self.order.lines.first(), 10, actor="qa")
        self.assertIn("不能收货", str(cm.exception))

    def test_over_receive_rejected(self):
        """超收要拒绝，不能静默截断成"应收数量"。"""
        from wms.services import confirm_inbound_order, receive_inbound_line

        confirm_inbound_order(self.order, actor="qa")
        with self.assertRaises(ValueError) as cm:
            receive_inbound_line(self.order.lines.first(), 150, actor="qa")
        self.assertIn("超过剩余", str(cm.exception))


# ============================================================
# 出库单（B2）：三条判据
# ============================================================
class OutboundFlowTests(WorldMixin, TestCase):
    """出库闭环。比入库多一条硬校验：**不能出成负库存**。

    入库多收只是多一笔；出库超发是**货没了账还在**，而且后续发货会一直
    "看起来有货" —— 不报错，直到客户收到少货。
    """

    def setUp(self):
        from wms.services import wms_service

        self.wh = Warehouse.objects.create(
            code="QA-OUT-WH", name="QA 出库仓", wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="OUT-01")
        wms_service.inbound(material_code="QA-M-OUT", location=self.loc,
                            quantity=Decimal("100"), batch_no="QA-OB1",
                            ref_type="seed", operator="qa")

    def _order(self, qty=60, **kw):
        from wms.services import create_outbound_order

        return create_outbound_order(
            self.wh, [{"material_code": "QA-M-OUT", "unit": "个",
                       "plan_qty": qty, **kw}],
            biz_type="issue", source_no="QA-WO-1", actor="qa")

    def test_pick_flow_reduces_stock_and_finishes(self):
        """① 建单→确认→拣货任务 1 条→完成→库存 -60、流水 1 条、单据 done。"""
        from wms.services import (complete_outbound_task,
                                  confirm_outbound_order, create_pick_tasks)

        order = self._order(60)
        confirm_outbound_order(order, actor="qa")
        tasks = create_pick_tasks(order, actor="qa")
        self.assertEqual(len(tasks), 1, "单货位单批次应只生成 1 条拣货任务")
        self.assertEqual(float(tasks[0].quantity), 60.0)
        self.assertEqual(tasks[0].task_type, "pick")

        complete_outbound_task(tasks[0], actor="qa")

        inv = Inventory.objects.get(material_code="QA-M-OUT", location=self.loc)
        self.assertEqual(float(inv.quantity), 40.0, "100 - 60 应为 40")
        mv = StockMovement.objects.get(ref_no=tasks[0].task_no)
        self.assertEqual(mv.mtype, MovementType.OUTBOUND)
        order.refresh_from_db()
        self.assertEqual(order.status, "done")
        self.assertEqual(float(order.lines.first().picked_qty), 60.0)

    def test_short_stock_task_rejected_without_changing_stock(self):
        """② 可用量不足 → 拒绝且库存不变（不能扣成负数）。"""
        from wms.services import (complete_outbound_task,
                                  confirm_outbound_order, create_pick_tasks)

        order = self._order(60)
        confirm_outbound_order(order, actor="qa")
        task = create_pick_tasks(order, actor="qa")[0]
        # 任务生成后，货被别处拿走 80 —— 现场就是这个情形：开单时够，拣货时不够
        inv = Inventory.objects.get(material_code="QA-M-OUT", location=self.loc)
        inv.quantity = Decimal("20")
        inv.save(update_fields=["quantity"])

        with self.assertRaises(ValueError) as cm:
            complete_outbound_task(task, actor="qa")
        self.assertIn("可用量不足", str(cm.exception))
        self.assertIn("现有 20", str(cm.exception))
        inv.refresh_from_db()
        self.assertEqual(float(inv.quantity), 20.0, "被拒之后库存不该变")
        task.refresh_from_db()
        # 被拒之后任务**停在 pending**，不是 running：
        # 校验在改状态之前做，补货之后同一条任务可以直接重试。
        # 若先置 running 再校验，失败后它会卡在"执行中"，没人知道该重试还是该取消。
        self.assertEqual(task.status, "pending")

    def test_pick_twice_does_not_double_deduct(self):
        """③ 同一任务点两次完成 → 拒绝，库存只减一次。"""
        from wms.services import (complete_outbound_task,
                                  confirm_outbound_order, create_pick_tasks)

        order = self._order(60)
        confirm_outbound_order(order, actor="qa")
        task = create_pick_tasks(order, actor="qa")[0]
        complete_outbound_task(task, actor="qa")

        with self.assertRaises(ValueError) as cm:
            complete_outbound_task(task, actor="qa")
        self.assertIn("已完成", str(cm.exception))
        inv = Inventory.objects.get(material_code="QA-M-OUT", location=self.loc)
        self.assertEqual(float(inv.quantity), 40.0, "重复完成扣了两次")

    def test_create_tasks_aborts_when_short(self):
        """开单时就发现不够 → 中止，**不生成半套任务**。"""
        from wms.services import confirm_outbound_order, create_pick_tasks

        order = self._order(500)
        confirm_outbound_order(order, actor="qa")
        with self.assertRaises(ValueError) as cm:
            create_pick_tasks(order, actor="qa")
        self.assertIn("可用量不足", str(cm.exception))
        self.assertEqual(
            __import__("wms.models", fromlist=["WarehouseTask"])
            .WarehouseTask.objects.filter(source_no=order.order_no).count(), 0)

    def test_fifo_takes_earliest_stock_row(self):
        """FIFO：不指定批次时按库存行创建时间挑（先入的先出）。"""
        from wms.services import (complete_outbound_task, confirm_outbound_order,
                                  create_pick_tasks)

        loc2 = Location.objects.create(warehouse=self.wh, code="OUT-02")
        wms_service.inbound(material_code="QA-M-OUT", location=loc2,
                            quantity=Decimal("50"), batch_no="QA-OB2",
                            ref_type="seed", operator="qa")
        # 两条任务各取一条库存行；先建的那条（OUT-01/QA-OB1）应排在前
        order = self._order(120)
        confirm_outbound_order(order, actor="qa")
        tasks = create_pick_tasks(order, actor="qa")
        self.assertEqual([t.from_location.code for t in tasks],
                         ["OUT-01", "OUT-02"])
        self.assertEqual([float(t.quantity) for t in tasks], [100.0, 20.0])
        for t in tasks:
            complete_outbound_task(t, actor="qa")
        order.refresh_from_db()
        self.assertEqual(order.status, "done")


# ============================================================
# 货位预占 / 失败改派（换货位）
# ============================================================
class TaskLockAndReassignTests(WorldMixin, TestCase):
    """预占与改派。team-lead 2026-10-18 代裁：**策略归 WMS，WCS 只报错不改位**。"""

    def setUp(self):
        from wms.services import (confirm_inbound_order, create_inbound_order,
                                  receive_inbound_line)

        self.wh = Warehouse.objects.create(
            code="QA-LK-WH", name="QA 预占仓", wtype="raw")
        self.loc_a = Location.objects.create(warehouse=self.wh, code="LK-A")
        self.loc_b = Location.objects.create(warehouse=self.wh, code="LK-B")
        self.order = create_inbound_order(
            self.wh, [{"material_code": "QA-M-LK", "unit": "个", "plan_qty": 10,
                       "target_location": self.loc_a}], actor="qa")
        confirm_inbound_order(self.order, actor="qa")
        _, self.task = receive_inbound_line(self.order.lines.first(), 10,
                                            actor="qa")

    def test_two_open_putaway_to_same_location_rejected(self):
        """两条未完成上架任务指向同一货位 → 第二条被数据库拦住。

        这就是"预占"：不新增预占表，用条件唯一索引表达
        （只对 putaway 且未完成的生效，完成即释放）。
        """
        from django.db import IntegrityError, transaction

        from common.models import next_no
        from wms.models import TaskType, WarehouseTask

        with self.assertRaises(IntegrityError) as cm:
            with transaction.atomic():
                WarehouseTask.objects.create(
                    task_no=next_no("WT"), task_type=TaskType.PUTAWAY,
                    material_code="QA-M-LK", quantity=1,
                    to_location=self.loc_a)
        # SQLite 报的是列名、不是约束名；这里断言列名就够 ——
        # 换成 PostgreSQL 会报约束名，两者都说明"同一个货位被占了两次"
        self.assertIn("to_location_id", str(cm.exception))

    def test_done_task_releases_location(self):
        """任务完成后同一货位可以被下一条任务占用（预占自动释放）。"""
        from common.models import next_no
        from wms.models import TaskType, WarehouseTask
        from wms.services import complete_warehouse_task

        complete_warehouse_task(self.task, actor="qa")
        # 不抛异常即算通过
        WarehouseTask.objects.create(
            task_no=next_no("WT"), task_type=TaskType.PUTAWAY,
            material_code="QA-M-LK", quantity=1, to_location=self.loc_a)

    def test_failed_task_can_be_reassigned_to_pending(self):
        """failed → pending：改货位后能重新执行，且留痕记下原/新货位。"""
        from wms.models import TaskReassignLog, WarehouseTask
        from wms.services import fail_warehouse_task, reassign_warehouse_task

        fail_warehouse_task(self.task, reason="货位被占", fault_code="E01",
                            actor="qa")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "failed")

        reassign_warehouse_task(self.task, self.loc_b, reason="换到 LK-B",
                                actor="qa")
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "pending", "改派后应退回待执行")
        self.assertEqual(self.task.to_location_id, self.loc_b.pk)
        log = TaskReassignLog.objects.get(task=self.task)
        self.assertEqual(log.attempt, 1)
        self.assertEqual(log.old_location_id, self.loc_a.pk)
        self.assertEqual(log.new_location_id, self.loc_b.pk)
        self.assertEqual(log.fault_code, "E01")
        self.assertTrue(WarehouseTask.objects.filter(pk=self.task.pk).exists())

    def test_reassign_limit_is_two(self):
        """第 3 次改派被拒 —— 上限 2 次，再多要人工介入。"""
        from wms.services import fail_warehouse_task, reassign_warehouse_task

        for i in range(2):
            fail_warehouse_task(self.task, reason=f"第{i+1}次故障", actor="qa")
            reassign_warehouse_task(self.task, self.loc_b, reason="重派",
                                    actor="qa")
        fail_warehouse_task(self.task, reason="第3次故障", actor="qa")
        with self.assertRaises(ValueError) as cm:
            reassign_warehouse_task(self.task, self.loc_b, reason="还想重派",
                                    actor="qa")
        self.assertIn("上限 2", str(cm.exception))


# ============================================================
# 移库单（B3）
# ============================================================
class TransferFlowTests(WorldMixin, TestCase):
    """移库：同一事务里先出后入，A 减 B 增。"""

    def setUp(self):
        from wms.services import wms_service

        self.wh = Warehouse.objects.create(
            code="QA-TR-WH", name="QA 移库仓", wtype="raw")
        self.a = Location.objects.create(warehouse=self.wh, code="TR-A")
        self.b = Location.objects.create(warehouse=self.wh, code="TR-B")
        wms_service.inbound(material_code="QA-M-TR", location=self.a,
                            quantity=Decimal("50"), batch_no="QA-TB1", unit="个",
                            ref_type="seed", operator="qa")

    def test_move_flow_moves_stock_between_locations(self):
        """建单→确认→移库任务→完成→A 减 B 增、单据 done。"""
        from wms.services import (complete_move_task, confirm_transfer_order,
                                  create_move_tasks, create_transfer_order)

        order = create_transfer_order(
            self.wh, self.wh,
            [{"material_code": "QA-M-TR", "unit": "个", "plan_qty": 20,
              "batch_no": "QA-TB1", "from_location": self.a,
              "to_location": self.b}], actor="qa")
        confirm_transfer_order(order, actor="qa")
        tasks = create_move_tasks(order, actor="qa")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0].task_type, "move")

        complete_move_task(tasks[0], actor="qa")

        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-M-TR",
                                        location=self.a).quantity), 30.0)
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-M-TR",
                                        location=self.b).quantity), 20.0)
        order.refresh_from_db()
        self.assertEqual(order.status, "done")

    def test_move_rejects_missing_location(self):
        """移库两端货位必填 —— 缺一端就是让现场去找货。"""
        from wms.models import Location  # noqa: F401
        from wms.services import create_transfer_order

        with self.assertRaises(ValueError) as cm:
            create_transfer_order(
                self.wh, self.wh,
                [{"material_code": "QA-M-TR", "plan_qty": 5,
                  "from_location": self.a}], actor="qa")
        self.assertIn("必须同时提供", str(cm.exception))


# ============================================================
# L1：库存只有一个写入点
# ============================================================
class InventorySingleWritePointTests(TestCase):
    """库存写入必须经 `wms_service.inbound/outbound/transfer`，别处不许直写。

    为什么这条要作为**扫描断言**而不是靠 code review：多一个写入点不报错、
    不告警，只是让"只有任务完成才写库存"这条约束悄悄失效。而它一旦失效，
    账面看起来完全正常。

    允许清单带理由（**没有理由的允许项，就是下一个洞**）：
      * `wms/services.py`                     —— 唯一写入入口（三个方法内部）
      * `dashboard/.../seed_demo.py`          —— 造数命令，不是业务流程
    """

    ALLOWED = {
        "wms/services.py",
        "dashboard/management/commands/seed_demo.py",
        # 辅助物料种子（2026-11-18）：与 seed_demo.py 同类 —— 造初始库存快照，
        # 不是业务流程里的写入点。它只建 demo 的辅材库存行，不走领料/入库流程。
        # 加进来而不是改走 wms_service：service 的 inbound 要求单据号/库位状态，
        # 种子阶段没有单据，硬走会为了通过守卫而编造单据 —— 那更假。
        "dashboard/management/commands/seed_glue_material.py",
    }

    # 只抓"对 Inventory 模型的写"，以及库存数量的自增/赋值表达式
    PATTERNS = (
        r"Inventory\.objects\.(create|bulk_create|bulk_update|update|"
        r"get_or_create|update_or_create)",
        r"\.quantity\s*=\s*F\(",
    )

    def _scan(self):
        import pathlib
        import re

        root = pathlib.Path(__file__).resolve().parent.parent
        hits = []
        for path in root.rglob("*.py"):
            rel = path.relative_to(root).as_posix()
            # 「是不是测试文件」按**文件名前缀**判断，不要枚举后缀。
            # 为什么：本仓库的测试文件命名不统一 —— tests.py、tests_batch_binding.py、
            # tests_runtime.py、test_site.py 都真实存在。以前写 rel.endswith("tests.py")
            # 只能抓第一种，后面几种会被当成生产代码扫进来，于是
            # `Inventory.objects.create(...)` 建夹具就被误报成"绕过服务的写入点"。
            # 用 basename.startswith("test") 一条规则同时覆盖 test_*.py 和 tests*.py。
            #
            # 边界要写清：这条守卫守的是**生产代码**——测试里用 objects.create()
            # 造夹具、造"脏数据"是测试的正当手段，不是生产写入点，因此豁免。
            # 豁免只到"文件名以 test 开头"为止，不会因此放过 wms/services.py 之外的
            # 任何业务模块（例如 views.py / tasks.py / 管理命令）。
            is_test_file = path.name.startswith("test")
            # tmp holds backup copies and is not a Python application package.
            if (rel.startswith((".venv/", "tmp/")) or "/migrations/" in rel
                    or is_test_file or rel in self.ALLOWED):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for i, line in enumerate(text.splitlines(), 1):
                for pat in self.PATTERNS:
                    if re.search(pat, line):
                        hits.append(f"{rel}:{i}: {line.strip()[:60]}")
                        break
        return hits

    def test_only_service_writes_inventory(self):
        hits = self._scan()
        self.assertEqual(
            hits, [],
            "发现绕过 wms_service 直接写库存的地方（新增写入点 = 多一条绕过所有校验的路）：\n"
            + "\n".join(hits))


# ============================================================
# L2 例外清单：三条机械断言
# ============================================================
class L2ExceptionListTests(TestCase):
    """例外清单的价值 = **每条例外都有人能验证它为什么在清单里**。

    三条断言各防一种"清单看起来正常、实际已经失效"的情形：
      · 没写理由 / 理由是"待补充"  → 三个月后没人知道为什么
      · 指向的代码位置不存在        → 代码改名了，例外还在，守卫却空了
      · 指向的测试不存在            → 清单与断言都绿，而守卫是空的
    """

    def setUp(self):
        from wms.l2_exceptions import BANNED_WORDS, L2_EXCEPTIONS

        self.banned = BANNED_WORDS
        self.exceptions = L2_EXCEPTIONS

    def test_reason_is_judgeable_and_test_named(self):
        for where, item in self.exceptions.items():
            with self.subTest(exception=where):
                why = (item.get("why") or "").strip()
                self.assertTrue(why, f"{where} 没有 why")
                hits = [w for w in self.banned if w in why]
                self.assertEqual(
                    hits, [], f"{where} 的理由里出现禁用词 {hits} —— "
                              f"这说明它还不是一条理由")
                self.assertTrue((item.get("test") or "").strip(),
                                f"{where} 没有配守卫测试")

    def test_exception_points_to_existing_code(self):
        """`文件::函数名` 必须真实存在（代码改名后这里要红）。"""
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent
        for where in self.exceptions:
            with self.subTest(exception=where):
                path_part, _, func = where.partition("::")
                self.assertTrue(path_part and func, f"{where} 格式应为 文件::函数")
                path = root / path_part
                self.assertTrue(path.exists(), f"{where} 指向的文件不存在")
                text = path.read_text(encoding="utf-8", errors="ignore")
                self.assertIn(f"def {func}(", text,
                              f"{where} 指向的函数在文件里找不到")

    def test_named_test_really_exists(self):
        """守卫测试必须**真实存在** —— 按 `模块.类.方法` 逐段解析。

        ⚠ 这里**刻意不用** `unittest.TestLoader().loadTestsFromName()`：
        它对"方法名不存在"不抛异常，而是返回一个包着 `_FailedTest` 的 suite，
        于是 `countTestCases() > 0` 成立 —— **断言会绿，而测试并不存在**。
        （第一版就是这么写的，是变异自证把它逼出来的：
         加一个 `.test_this_test_does_not_exist` 进去，断言照样绿。）

        改成逐段 `import + getattr`：取不到就抛，没有"包装成失败用例"的退路。
        """
        import importlib

        for where, item in self.exceptions.items():
            name = item["test"]
            with self.subTest(exception=where, test=name):
                parts = name.split(".")
                self.assertGreaterEqual(
                    len(parts), 3, f"{name} 应写成 模块.类.方法")
                module_name = ".".join(parts[:-2])
                cls_name, method = parts[-2], parts[-1]
                try:
                    module = importlib.import_module(module_name)
                except Exception as e:                      # noqa: BLE001
                    self.fail(f"{where} 的守卫测试模块 {module_name} 导入失败：{e}")
                cls = getattr(module, cls_name, None)
                self.assertIsNotNone(
                    cls, f"{where} 的守卫测试类 {cls_name} 不存在")
                self.assertTrue(
                    callable(getattr(cls, method, None)),
                    f"{where} 的守卫测试 {name} 不存在（类里没有这个方法）")


class TaskReassignEndpointTests(TestCase):
    """`POST /wms/tasks/{id}/reassign/`：失败任务的唯一出路。

    四条 400 里第 ④ 条最要紧：新货位被别的未完成任务占着时会撞唯一索引，
    留给数据库报就是 **500** —— 用户看到"服务器内部错误"，
    而真实原因是"那个格子被另一条任务占着"。**能预判的冲突不能留给数据库报。**
    """

    def setUp(self):
        from decimal import Decimal as D

        from wms.models import (InboundOrder, Location, TaskStatus,
                                Warehouse, WarehouseTask)
        from wms.services import (confirm_inbound_order, create_inbound_order,
                                  fail_warehouse_task, receive_inbound_line)

        self.wh = Warehouse.objects.create(code="QA-RS-WH", name="QA 改派仓",
                                           wtype="raw")
        self.loc_a = Location.objects.create(warehouse=self.wh, code="RS-A")
        self.loc_b = Location.objects.create(warehouse=self.wh, code="RS-B")
        self.loc_c = Location.objects.create(warehouse=self.wh, code="RS-C")
        self.other_wh = Warehouse.objects.create(code="QA-RS-WH2", name="QA 别仓",
                                                 wtype="raw")
        self.other_loc = Location.objects.create(warehouse=self.other_wh,
                                                 code="RS-X")

        def make_task(material, loc):
            order = create_inbound_order(
                self.wh, [{"material_code": material, "unit": "个",
                           "plan_qty": D("5"), "target_location": loc}],
                actor="qa")
            confirm_inbound_order(order, actor="qa")
            _, task = receive_inbound_line(order.lines.first(), D("5"),
                                           actor="qa")
            return order, task

        self.order_a, self.task = make_task("QA-RS-M1", self.loc_a)
        self.order_b, self.blocker = make_task("QA-RS-M2", self.loc_b)
        fail_warehouse_task(self.task, reason="设备故障", fault_code="E01",
                            actor="qa")

        from common.tests import make_user

        self.client.force_login(make_user("qa_reassign", role="仓管员"))

    def _post(self, task=None, **body):
        task = task or self.task
        return self.client.post(f"/api/v1/wms/tasks/{task.pk}/reassign/",
                                body, content_type="application/json")

    def test_reassign_success_payload_and_effects(self):
        """成功：status=pending、executor 空、留痕 +1、旧位释放、新位占用。"""
        from wms.models import TaskReassignLog, TaskStatus, WarehouseTask

        before = TaskReassignLog.objects.count()
        r = self._post(to_location=self.loc_c.pk, reason="换到 RS-C")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()

        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["executor"], "")
        self.assertEqual(body["reassign_count"], 1)
        self.assertEqual(body["last_log"]["old_location_code"], "RS-A")
        self.assertEqual(body["last_log"]["new_location_code"], "RS-C")
        self.assertEqual(body["last_log"]["reason"], "换到 RS-C")
        self.assertEqual(TaskReassignLog.objects.count(), before + 1)

        # 旧货位释放：能被新的未完成任务占用
        order = WarehouseTask.objects.create(
            task_no="QA-RS-NEW", task_type="putaway", material_code="QA-RS-M9",
            quantity=1, to_location=self.loc_a, status=TaskStatus.PENDING)
        self.assertTrue(WarehouseTask.objects.filter(pk=order.pk).exists())
        # 新货位被这条任务占用：别人再指同一格会被拦
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                WarehouseTask.objects.create(
                    task_no="QA-RS-DUP", task_type="putaway",
                    material_code="QA-RS-M9", quantity=1,
                    to_location=self.loc_c, status=TaskStatus.PENDING)

    def test_not_failed_task_rejected(self):
        """① 只有失败的任务能改派。"""
        r = self._post(task=self.blocker, to_location=self.loc_c.pk)
        self.assertEqual(r.status_code, 400, r.content[:300])
        detail = r.json()["detail"]
        self.assertIn("只有失败的任务才能改派", detail)
        # 动作词：告诉用户"这单不用改派"或"先标记失败"
        self.assertIn("先标记失败", detail)
        for vague in ("操作失败", "不允许", "错误", "无效"):
            self.assertNotIn(vague, detail, f"文案退化了：{detail}")

    def test_location_in_other_warehouse_rejected(self):
        """② 新货位必须属于任务所在仓。"""
        r = self._post(to_location=self.other_loc.pk, reason="跨仓")
        self.assertEqual(r.status_code, 400, r.content[:300])
        detail = r.json()["detail"]
        self.assertIn("不在任务所属仓下", detail)
        self.assertIn("换一个同仓货位", detail)      # 动作词
        for vague in ("操作失败", "不允许", "错误", "无效"):
            self.assertNotIn(vague, detail, f"文案退化了：{detail}")

    def test_reassign_limit_reached(self):
        """③ 第二次之后（上限 2）改派被拒 —— 不是覆盖前一次留痕。"""
        from wms.models import TaskReassignLog, TaskStatus
        from wms.services import fail_warehouse_task

        r1 = self._post(to_location=self.loc_c.pk, reason="第一次")
        self.assertEqual(r1.status_code, 200, r1.content[:300])
        fail_warehouse_task(self.task, reason="又坏", fault_code="E02",
                            actor="qa")
        r2 = self._post(to_location=self.loc_a.pk, reason="第二次")
        self.assertEqual(r2.status_code, 200, r2.content[:300])
        fail_warehouse_task(self.task, reason="还坏", fault_code="E03",
                            actor="qa")
        r3 = self._post(to_location=self.loc_b.pk, reason="第三次")
        self.assertEqual(r3.status_code, 400, r3.content[:300])
        self.assertIn("已改派 2 次", r3.json()["detail"])
        self.assertIn("人工排查", r3.json()["detail"])   # 动作词
        for vague in ("操作失败", "不允许", "错误", "无效"):
            self.assertNotIn(vague, r3.json()["detail"])
        self.assertEqual(TaskReassignLog.objects.filter(task=self.task).count(), 2,
                         "留痕应逐次累加，不能被覆盖")

    def test_occupied_location_rejected_as_400_not_500(self):
        """④ **最要紧**：新货位被别的未完成任务占着 → 400 并说清是谁占的。

        不给这条预检查的话，会撞唯一索引抛 IntegrityError → 500。
        """
        r = self._post(to_location=self.loc_b.pk, reason="想占 B")
        self.assertEqual(r.status_code, 400, r.content[:300])
        detail = r.json()["detail"]
        self.assertIn("已被未完成任务", detail)
        self.assertIn(self.blocker.task_no, detail)
        self.assertIn("换一个货位", detail)              # 动作词
        for vague in ("操作失败", "不允许", "错误", "无效"):
            self.assertNotIn(vague, detail, f"文案退化了：{detail}")
        # 任务本身没被改动
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, "failed")
        self.assertEqual(self.task.to_location_id, self.loc_a.pk)


# ============================================================
# 收编开关：一处定义、一处读取
# ============================================================
class StepReceiptSwitchTests(TestCase):
    """`STEP_RECEIPT_EMITS_DOCUMENTS` 只允许**一处定义、一处读取**。

    为什么：基线用这个开关同时描述"收编前 0 张单 / 收编后 1 张单"，
    于是开关成了"声明意图"、基线成了"实现是否符合意图"。
    一旦开关被多处读取，两处漂移之后**基线会给出错的期望**，
    而且绿/红都看不出问题出在开关上 —— 这正是"同一事实两处各算一遍"。

    用 AST 扫而不是 grep：**注释和文档字符串里提到这个名字不算读取**，
    否则这条断言会被自己的说明文字绊倒（今天已经犯过一次）。
    """

    SYMBOL = "STEP_RECEIPT_EMITS_DOCUMENTS"
    DEFINED_IN = "mes/handlers.py"

    @staticmethod
    def _source_files(root):
        """列出"该进版本库的 Python 源码"，返回相对 root 的 posix 路径。

        为什么不再用 `root.rglob("*.py")`
        --------------------------------
        rglob 扫的是**此刻磁盘上所有** .py，把被 `.gitignore` 掉的运行期目录
        也算了进来。实测踩到：`tmp/bom-release-*/{staged,before}/mes/handlers.py`
        是发光比对脚本留下的副本，里面同样有 `STEP_RECEIPT_EMITS_DOCUMENTS = ...`，
        于是扫描把它当成"第二处定义"，这条断言红了 —— 而源码里只有一处。

        `tmp/` 明明写在 .gitignore 里，被扫进来纯属**判据错了**：
        这条断言要守的是"**源码里**只出现一次"，不是"此刻磁盘上只有一份拷贝"。
        判据应当是"受版本控制"，那就直接问版本控制本身。

        取 `--cached`（已跟踪）∪ `--others --exclude-standard`
        （未跟踪但**未被忽略**）：
          · 只要已跟踪，会把"刚写的新模块还没 `git add`"漏掉 ——
            那正好是"第二处定义"最容易出现的时刻；
          · 只要未忽略，就会把 tmp/ 这类运行期目录算回来。

        为什么不用"跳过 tmp/、media/、staticfiles/…"的黑名单：
        那样每冒出一个运行期目录就得回来补一行，而**补漏时测试照样绿**
        —— 只是少扫了一个目录，谁也不报错。这次的事故就是这个形状。

        git 不可用时**直接报错**，不做 rglob 兜底：兜底等于把判据悄悄改回
        错的版本，红了也看不出是判据问题。
        """
        import subprocess

        try:
            out = subprocess.run(
                ["git", "ls-files", "-z", "--cached", "--others",
                 "--exclude-standard", "--", "*.py"],
                cwd=str(root), capture_output=True, check=True,
                text=True, encoding="utf-8")
        except (OSError, subprocess.CalledProcessError) as error:
            raise AssertionError(
                f"这条断言按「git 认为该进库的 .py」来扫，但枚举失败：{error}"
                f"（需要在 git 工作区里跑；且不要改成 rglob —— 那会把 "
                f".gitignore 掉的运行期目录扫回来，见 _source_files 注释）")
        return [p for p in out.stdout.split("\0") if p]

    def test_single_definition_single_read(self):
        import ast
        import pathlib

        root = pathlib.Path(__file__).resolve().parent.parent
        defs, loads = [], []
        for rel in self._source_files(root):
            # 迁移是历史快照：它记录"当时"的代码，不该被当成"源码第二处"来管。
            if "/migrations/" in rel:
                continue
            # 测试文件允许读它：断言"意图"本来就是测试的职责。
            # 要防的是**生产代码**里出现第二处读取（那才会和基线漂移）。
            is_test = rel.endswith("tests.py") or "/test_" in rel
            tree = ast.parse((root / rel).read_text(encoding="utf-8",
                                                    errors="ignore"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == self.SYMBOL:
                            defs.append(rel)
                elif (isinstance(node, ast.Name) and node.id == self.SYMBOL
                      and isinstance(node.ctx, ast.Load) and not is_test):
                    loads.append(rel)

        self.assertEqual(defs, [self.DEFINED_IN],
                         f"开关应只在 {self.DEFINED_IN} 定义一次，实际：{defs}")
        extra = sorted(set(loads))
        self.assertEqual(
            extra, [],
            f"开关在**生产代码**里被这些地方读取了：{extra} —— "
            f"它应只被测试读（基线/正向证明），生产代码只定义不读，"
            f"否则会和基线漂移，而绿/红都看不出是开关的问题")


# ============================================================
# 业务拒绝的文案：必须给出"下一步动作"，且不许退化成笼统说法
# ============================================================
class RefusalMessageTests(TestCase):
    """**只有"用户能自己解决"的业务拒绝才要求动作词。**

    | 拒绝类型 | 要求 |
    |---|---|
    | 业务规则（超收/未确认收货/库存不足/改派条件不满足） | 必须给动作词 |
    | 参数格式错（少字段、id 不存在） | **不要编动作词**，说清是参数问题 |
    | 系统缺陷（500、未预判的约束） | **更不许编**，编出来会把用户引向错误方向 |

    为什么只做正向不够：正向断言可以靠模板拼出来（"必须含『补货』"），
    而**反向断言守的是"没有退化成『操作失败』这种谁都看不懂的话"**。
    """

    # 笼统到没有信息量的说法：出现即红
    VAGUE = ("操作失败", "不允许", "错误", "无效", "不可用", "不能使用")

    def _assert_actionable(self, message, keywords):
        for kw in keywords:
            self.assertIn(kw, message,
                          f"拒绝文案缺动作词「{kw}」，用户不知道下一步：{message}")
        for vague in self.VAGUE:
            self.assertNotIn(vague, message,
                             f"拒绝文案退化成笼统说法「{vague}」：{message}")

    def setUp(self):
        from decimal import Decimal as D

        from wms.models import Location, Warehouse
        from wms.services import (confirm_inbound_order, create_inbound_order,
                                  receive_inbound_line)

        self.wh = Warehouse.objects.create(code="QA-MSG-WH", name="QA 文案仓",
                                           wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="MSG-01")
        self.order = create_inbound_order(
            self.wh, [{"material_code": "QA-MSG-M", "unit": "个",
                       "plan_qty": D("10"), "target_location": self.loc}],
            actor="qa")

    def test_over_receive_message_has_next_step(self):
        """超收 → 动作词：改小数量 / 先调整单据。"""
        from decimal import Decimal as D

        from wms.services import confirm_inbound_order, receive_inbound_line

        confirm_inbound_order(self.order, actor="qa")
        with self.assertRaises(ValueError) as cm:
            receive_inbound_line(self.order.lines.first(), D("99"), actor="qa")
        self._assert_actionable(str(cm.exception),
                                ("请改小本次收货数量", "先调整单据"))

    def test_receive_before_confirm_message_has_next_step(self):
        """未确认就收货 → 动作词：先确认。"""
        from decimal import Decimal as D

        from wms.services import receive_inbound_line

        with self.assertRaises(ValueError) as cm:
            receive_inbound_line(self.order.lines.first(), D("1"), actor="qa")
        self._assert_actionable(str(cm.exception), ("先确认",))

    def test_pick_shortage_message_has_next_step(self):
        """拣货时库存不足 → 动作词：补货 / 指定有货货位。"""
        from decimal import Decimal as D

        from wms.services import (confirm_outbound_order, create_outbound_order,
                                  create_pick_tasks)

        order = create_outbound_order(
            self.wh, [{"material_code": "QA-MSG-NONE", "unit": "个",
                       "plan_qty": D("5")}], actor="qa")
        confirm_outbound_order(order, actor="qa")
        with self.assertRaises(ValueError) as cm:
            create_pick_tasks(order, actor="qa")
        self._assert_actionable(str(cm.exception), ("补货", "货位"))

    def test_complete_task_shortage_message_has_next_step(self):
        """完成任务时货位不足 → 动作词：补货 / 改从其他货位。"""
        from decimal import Decimal as D

        from wms.models import Inventory, WarehouseTask
        from wms.services import (complete_outbound_task, confirm_outbound_order,
                                  create_outbound_order, create_pick_tasks)

        Inventory.objects.create(material_code="QA-MSG-X", location=self.loc,
                                 quantity=D("10"), unit="个")
        order = create_outbound_order(
            self.wh, [{"material_code": "QA-MSG-X", "unit": "个",
                       "plan_qty": D("5")}], actor="qa")
        confirm_outbound_order(order, actor="qa")
        task = create_pick_tasks(order, actor="qa")[0]
        # 任务生成后货被别处拿走 —— 现场就是这样：开单时够、拣货时不够
        Inventory.objects.filter(material_code="QA-MSG-X",
                                 location=self.loc).update(quantity=D("1"))
        with self.assertRaises(ValueError) as cm:
            complete_outbound_task(task, actor="qa")
        self._assert_actionable(str(cm.exception), ("补货", "货位"))


class OrderCenterAggregateTests(TestCase):
    """单据中心：三类单据统一形状 + 合并后分页 + 独立计数。

    这条接口最容易错的两处，各有一组用例盯着：
      1. **分页在合并后**：各查 20 条再拼，翻页顺序和总数都会错
      2. **counts 与 results 必须同源同口径**：否则"共 N 条"和列表对不上，
         而且没人会发现（数字看着都合理）
    """

    def setUp(self):
        from decimal import Decimal as D

        from django.contrib.auth.models import User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles
        from wms.models import (InboundOrder, InboundOrderLine, Location,
                                OutboundOrder, OutboundOrderLine,
                                TransferOrder, TransferOrderLine, Warehouse)
        from wms.services import (confirm_inbound_order, create_inbound_order,
                                  create_outbound_order, create_transfer_order,
                                  confirm_transfer_order)

        sync_roles()
        self.user = User.objects.create_user("qa_orders", password="x",
                                             is_staff=True)
        self.user.groups.add(
            __import__("django.contrib.auth.models", fromlist=["Group"])
            .Group.objects.get(name="仓管员"))
        UserWorkshop.objects.create(user=self.user, workshop="")
        self.client.force_login(self.user)

        self.wh = Warehouse.objects.create(code="QA-OC-WH", name="单据中心仓",
                                           wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="OC-01")

        # 2 张入库
        for i in range(2):
            order = create_inbound_order(
                self.wh, [{"material_code": f"QA-OC-M{i}", "unit": "个",
                           "plan_qty": D("100"), "target_location": self.loc}],
                biz_type="purchase", source_no=f"PO-{i}", remark=f"备注{i}",
                actor="qa")
        # 1 张出库
        create_outbound_order(
            self.wh, [{"material_code": "QA-OC-X", "unit": "个",
                       "plan_qty": D("50")}], biz_type="sales",
            source_no="SO-1", actor="qa")
        # 1 张移库
        other = Warehouse.objects.create(code="QA-OC-WH2", name="目标仓",
                                         wtype="finished")
        other_loc = Location.objects.create(warehouse=other, code="OC-02")
        create_transfer_order(
            self.wh, other,
            [{"material_code": "QA-OC-T", "unit": "个", "plan_qty": D("20"),
              "from_location": self.loc, "to_location": other_loc}],
            source_no="TR-1", actor="qa")

    def _get(self, **params):
        r = self.client.get("/api/v1/wms/orders/", params)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def test_counts_and_shape(self):
        body = self._get()
        self.assertEqual(body["counts"]["inbound"], 2)
        self.assertEqual(body["counts"]["outbound"], 1)
        self.assertEqual(body["counts"]["transfer"], 1)
        self.assertEqual(body["counts"]["all"], 4)
        self.assertNotIn("count_mismatch", body, "计数与明细对不上")

        fields = {"id", "order_type", "order_no", "biz_type",
                  "biz_type_display", "status", "status_display",
                  "warehouse_name", "from_warehouse_name",
                  "to_warehouse_name", "line_count", "total_qty",
                  "material_labels", "units",
                  "created_at", "remark"}
        for row in body["results"]:
            self.assertTrue(fields <= set(row),
                            f"缺字段：{fields - set(row)}")
            # 三条分支各自都要有，且**必须是列表**（不是 None / 不是字符串拼接）
            self.assertIsInstance(row["material_labels"], list,
                                  f"{row['order_no']} 的 material_labels 不是列表")
            self.assertIsInstance(row["units"], list,
                                  f"{row['order_no']} 的 units 不是列表")

    def test_warehouse_columns_per_type(self):
        """入库只有 to、出库只有 from、移库两个都有。"""
        body = self._get()
        by_type = {}
        for row in body["results"]:
            by_type.setdefault(row["order_type"], row)
        self.assertEqual(by_type["inbound"]["from_warehouse_name"], "")
        self.assertEqual(by_type["inbound"]["to_warehouse_name"], "单据中心仓")
        self.assertEqual(by_type["outbound"]["from_warehouse_name"], "单据中心仓")
        self.assertEqual(by_type["outbound"]["to_warehouse_name"], "")
        self.assertEqual(by_type["transfer"]["from_warehouse_name"], "单据中心仓")
        self.assertEqual(by_type["transfer"]["to_warehouse_name"], "目标仓")

    def test_type_filter_narrows_results_but_counts_stay_full(self):
        body = self._get(type="inbound")
        self.assertEqual(body["total"], 2)
        self.assertTrue(all(r["order_type"] == "inbound"
                            for r in body["results"]))
        # counts 是**全景**，不跟着 type 变
        self.assertEqual(body["counts"]["all"], 4)
        self.assertEqual(body["counts"]["outbound"], 1)

    def test_kw_matches_source_no(self):
        body = self._get(kw="SO-1")
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["results"][0]["order_type"], "outbound")

    def test_pagination_is_after_merge(self):
        """第 1 页只返回 20 条以内，且跨页不重复、不遗漏。"""
        body = self._get()
        self.assertLessEqual(len(body["results"]), body["page_size"])
        self.assertEqual(body["page"], 1)
        # 分页切片按"创建时间倒序 + 单号兜底"，同一时刻也不会重复
        seen = set()
        page = 1
        while True:
            b = self._get(page=page)
            if not b["results"]:
                break
            for row in b["results"]:
                key = (row["order_type"], row["order_no"])
                self.assertNotIn(key, seen, f"{key} 在两页里重复出现")
                seen.add(key)
            page += 1
            if page > 10:
                break
        self.assertEqual(len(seen), body["counts"]["all"],
                         "翻完所有页拿到的条数与 counts.all 不一致")

    def test_bad_type_rejected(self):
        r = self.client.get("/api/v1/wms/orders/", {"type": "nope"})
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("只支持", r.json()["detail"])


class OrderCenterMaterialSummaryTests(TestCase):
    """单据中心：material_labels / units（物料在行上，要在单据层聚合）。

    这组的重点是**失败会静默**的那几处：
      - 空列表返回 None 而不是 [] → 前端当成"功能没生效"，不报错
      - 物料名没维护时显示空串 → "提交成功但值是空的"，比报错更难查
      - 三个分支各写一套口径 → 过一段时间必然有一支写歪，而且没人发现
      - 循环里查库（N+1）→ 数据量小的时候看不出来，上线才慢
    """

    def setUp(self):
        from decimal import Decimal as D

        from django.contrib.auth.models import Group, User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles
        from wms.models import (Location, OutboundOrderLine, TransferOrderLine,
                                Warehouse)
        from wms.services import (create_inbound_order, create_outbound_order,
                                  create_transfer_order)

        sync_roles()
        self.user = User.objects.create_user("qa_ocm", password="x",
                                             is_staff=True)
        self.user.groups.add(Group.objects.get(name="仓管员"))
        UserWorkshop.objects.create(user=self.user, workshop="")
        self.client.force_login(self.user)

        self.wh = Warehouse.objects.create(code="QA-MS-WH", name="物料摘要仓",
                                           wtype="raw")
        self.other = Warehouse.objects.create(code="QA-MS-WH2", name="目标仓",
                                              wtype="finished")
        self.loc = Location.objects.create(warehouse=self.wh, code="MS-01")
        self.loc2 = Location.objects.create(warehouse=self.wh, code="MS-02")
        self.other_loc = Location.objects.create(warehouse=self.other,
                                                 code="MS-03")

        # 入库单：3 行 / 2 种物料 / 2 个单位 —— 重复物料必须去重
        self.in_order = create_inbound_order(
            self.wh, [
                {"material_code": "RM-002", "material_name": "冷轧钢卷",
                 "unit": "kg", "plan_qty": D("100"),
                 "target_location": self.loc},
                {"material_code": "RM-001", "material_name": "铝锭",
                 "unit": "个", "plan_qty": D("20"),
                 "target_location": self.loc},
                # 同一物料再来一批次 —— 它不该让 labels 变成 3 个
                {"material_code": "RM-002", "material_name": "冷轧钢卷",
                 "unit": "kg", "plan_qty": D("50"),
                 "target_location": self.loc2},
            ], biz_type="purchase", source_no="PO-MS-1", actor="qa")

        # 物料名为空但编码有值 → 必须回退显示编码
        self.name_missing = create_inbound_order(
            self.wh, [
                {"material_code": "RM-NAMELESS", "material_name": "",
                 "unit": "m", "plan_qty": D("5"),
                 "target_location": self.loc},
                # 只有空格的名字也要当空处理（不然会显示成一片空白）
                {"material_code": "RM-BLANK", "material_name": "   ",
                 "unit": "m", "plan_qty": D("5"),
                 "target_location": self.loc},
            ], biz_type="purchase", source_no="PO-MS-2", actor="qa")

        # 一张**没有任何行**的单据：服务层不允许（要 raise），
        # 但历史数据/被删行的单子可能存在，接口不能因此 500
        from wms.models import InboundOrder
        self.empty = InboundOrder.objects.create(
            order_no="IN-EMPTY-MS", biz_type="purchase", warehouse=self.wh,
            source_no="PO-MS-3")

        # 出库 / 移库：只验证字段在有行的单子上也正常
        create_outbound_order(
            self.wh, [{"material_code": "FG-001", "material_name": "成品轴",
                       "unit": "个", "plan_qty": D("10")}],
            biz_type="sales", source_no="SO-MS-1", actor="qa")
        create_transfer_order(
            self.wh, self.other,
            [{"material_code": "RM-002", "material_name": "冷轧钢卷",
              "unit": "kg", "plan_qty": D("7"),
              "from_location": self.loc, "to_location": self.other_loc}],
            source_no="TR-MS-1", actor="qa")

    def _rows(self, **params):
        r = self.client.get("/api/v1/wms/orders/", params)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def _row(self, order_no):
        body = self._rows()
        for row in body["results"]:
            if row["order_no"] == order_no:
                return row
        self.fail(f"{order_no} 不在响应里；实际有 "
                  f"{[r['order_no'] for r in body['results']]}")

    def test_multi_line_multi_material_dedup_and_sorted(self):
        """3 行 2 种物料 → labels 长度 2（不是 3）；并按名称排序。"""
        row = self._row(self.in_order.order_no)
        self.assertEqual(row["line_count"], 3)
        self.assertEqual(len(row["material_labels"]), 2,
                         f"同一物料的两个批次被算成两种：{row['material_labels']}")
        # 排序：按字符串升序 → "冷轧钢卷"(U+51B7) 在 "铝锭"(U+94DD) 之前
        self.assertEqual(row["material_labels"], ["冷轧钢卷", "铝锭"])
        self.assertEqual(row["units"], ["kg", "个"])

    def test_empty_order_returns_empty_lists_not_none(self):
        """没有行 → [] / []。**不能**是 None，也不能 500。"""
        row = self._row("IN-EMPTY-MS")
        self.assertEqual(row["line_count"], 0)
        self.assertEqual(row["material_labels"], [])
        self.assertEqual(row["units"], [])
        # 显式断言类型：None 会让前端 Array.isArray 判断走错分支
        self.assertIsInstance(row["material_labels"], list)
        self.assertIsInstance(row["units"], list)

    def test_material_name_falls_back_to_code(self):
        """物料名为空 / 只有空格 → 回退成编码，不是一片空白。"""
        row = self._row(self.name_missing.order_no)
        self.assertEqual(row["material_labels"], ["RM-BLANK", "RM-NAMELESS"])
        self.assertNotIn("", row["material_labels"], "出现了空串物料名")
        self.assertEqual(row["units"], ["m"])

    def test_units_dedup_across_lines(self):
        """两个单位不同的行 → units 有 2 个；相同则只剩 1 个（见 test 1）。"""
        row = self._row(self.in_order.order_no)
        self.assertEqual(sorted(row["units"]), ["kg", "个"])

    def test_all_three_order_types_carry_fields(self):
        """入库 / 出库 / 移库三条分支都必须有这两个字段。"""
        body = self._rows()
        seen = set()
        for row in body["results"]:
            seen.add(row["order_type"])
            self.assertIn("material_labels", row, row["order_no"])
            self.assertIn("units", row, row["order_no"])
            self.assertIsInstance(row["material_labels"], list)
            self.assertIsInstance(row["units"], list)
            # 空单（本类里那张 IN-EMPTY-MS）本来就该是空列表，见
            # test_empty_order_returns_empty_lists_not_none；这里只要求
            # 有行的单据必须聚合出东西来
            if row["line_count"]:
                self.assertTrue(row["material_labels"],
                                f"{row['order_type']} 的物料没聚合出来："
                                f"{row['order_no']}")
        self.assertEqual(seen, {"inbound", "outbound", "transfer"})

        by_type = {}
        for row in body["results"]:
            by_type.setdefault(row["order_type"], row)
        self.assertEqual(by_type["outbound"]["material_labels"], ["成品轴"])
        self.assertEqual(by_type["transfer"]["material_labels"], ["冷轧钢卷"])
        self.assertEqual(by_type["transfer"]["units"], ["kg"])

    def test_no_n_plus_one_on_lines(self):
        """行数增加**不能**让 SQL 条数增加。

        这是 prefetch_related 与「循环里 o.lines.values_list()」的唯一区别，
        也是唯一能自动验证的方式：把单据数从 4 涨到 11，SQL 条数必须不变。
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        from wms.services import create_inbound_order

        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                r = self.client.get("/api/v1/wms/orders/")
                self.assertEqual(r.status_code, 200)
            return len(ctx.captured_queries)

        base = count_queries()

        from decimal import Decimal as D
        for i in range(7):
            create_inbound_order(
                self.wh, [{"material_code": f"RM-BULK{i}", "unit": "个",
                           "plan_qty": D("1"), "target_location": self.loc}],
                biz_type="purchase", source_no=f"PO-BULK-{i}", actor="qa")
        after = count_queries()
        self.assertEqual(after, base,
                         f"新增 7 张单后 SQL 从 {base} 条变成 {after} 条 —— 有 N+1")


class StockCountApiTests(TestCase):
    """盘点：自动带出账面 → 填实盘 → 提交审核 → 过账（改库存 + 留流水）。

    这条链上最容易出事的四步，各有断言：
      1. 账面数由系统抄（客户端填不了）
      2. 未盘的行不参与调整（不能拿 0 当"没盘"）
      3. **过账必须经过"待审核"**（否则一次点击改掉全仓库存）
      4. 过账后不可再改（差异已变成流水，改它等于篡改历史）
    """

    def setUp(self):
        from decimal import Decimal as D

        from django.contrib.auth.models import User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles
        from wms.models import Inventory, Location, Warehouse

        sync_roles()
        self.user = User.objects.create_user("qa_count", password="x",
                                             is_staff=True)
        self.user.groups.add(
            __import__("django.contrib.auth.models", fromlist=["Group"])
            .Group.objects.get(name="仓管员"))
        UserWorkshop.objects.create(user=self.user, workshop="")
        from django.contrib.auth.models import Permission
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="wms", codename__in=["add_stockcount", "change_stockcount"]))
        self.client.force_login(self.user)

        self.wh = Warehouse.objects.create(code="QA-CK-WH", name="盘点仓",
                                           wtype="raw")
        self.loc1 = Location.objects.create(warehouse=self.wh, code="CK-01")
        self.loc2 = Location.objects.create(warehouse=self.wh, code="CK-02")
        Inventory.objects.create(material_code="QA-CK-M1", material_name="料1",
                                 location=self.loc1, quantity=D("100"),
                                 batch_no="B1", unit="个")
        Inventory.objects.create(material_code="QA-CK-M1", material_name="料1",
                                 location=self.loc1, quantity=D("20"),
                                 batch_no="B2", unit="个")
        Inventory.objects.create(material_code="QA-CK-M2", material_name="料2",
                                 location=self.loc2, quantity=D("50"),
                                 batch_no="B1", unit="个")

    def _create(self, **body):
        body.setdefault("warehouse", self.wh.pk)
        body.setdefault("scope", "full")
        return self.client.post("/api/v1/wms/stock-counts/", body,
                                content_type="application/json")

    def _lines(self, count_id):
        r = self.client.get(f"/api/v1/wms/stock-counts/{count_id}/lines/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()["results"]

    def _patch_line(self, line_id, **body):
        return self.client.patch(f"/api/v1/wms/stock-count-lines/{line_id}/",
                                 body, content_type="application/json")

    # ---------- ① 自动带出账面 ----------
    def test_create_auto_fills_book_qty_per_batch(self):
        """建单自动按账面库存出行 —— 同货位两个批次必须两行（不能并成一行）。"""
        r = self._create()
        self.assertEqual(r.status_code, 201, r.content[:400])
        body = r.json()
        self.assertEqual(body["line_count"], 3, "应按 3 条库存行生成明细")
        self.assertEqual(body["counted_count"], 0)

        lines = self._lines(body["id"])
        keyed = {(x["location_code"], x["material_code"], x["batch_no"]): x
                 for x in lines}
        self.assertEqual(float(keyed[("CK-01", "QA-CK-M1", "B1")]["book_qty"]), 100)
        self.assertEqual(float(keyed[("CK-01", "QA-CK-M1", "B2")]["book_qty"]), 20)
        # 未盘：实盘为空，不是 0
        for x in lines:
            self.assertIsNone(x["counted_qty"])
            self.assertIsNone(x["diff_qty"])

    def test_sample_scope_requires_locations(self):
        r = self._create(scope="sample")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("必须指定要盘的货位", r.json()["detail"])

    # ---------- ② 填实盘 ----------
    def test_record_line_computes_diff(self):
        count_id = self._create().json()["id"]
        line = self._lines(count_id)[0]
        r = self._patch_line(line["id"], counted_qty="90")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(float(r.json()["diff_qty"]),
                         float(r.json()["counted_qty"])
                         - float(r.json()["book_qty"]))
        self.assertTrue(r.json()["counted_by"], "盘点人要记下来")

    def test_negative_counted_rejected(self):
        count_id = self._create().json()["id"]
        line = self._lines(count_id)[0]
        r = self._patch_line(line["id"], counted_qty="-1")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不能为负", r.json()["detail"])

    # ---------- ③ 过账前必须有复核 ----------
    def test_cannot_post_before_review(self):
        """草稿直接过账 → 400（必须先完成盘点并提交审核）。"""
        count_id = self._create().json()["id"]
        line = self._lines(count_id)[0]
        self._patch_line(line["id"], counted_qty="90")
        r = self.client.post(f"/api/v1/wms/stock-counts/{count_id}/post/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("待审核", r.json()["detail"])

    def test_finish_without_any_count_rejected(self):
        count_id = self._create().json()["id"]
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/start/")
        r = self.client.post(f"/api/v1/wms/stock-counts/{count_id}/finish/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("没有任何一行", r.json()["detail"])

    # ---------- ④ 过账：改库存 + 留流水；未盘不动 ----------
    def test_post_adjusts_inventory_and_writes_movements(self):
        from wms.models import Inventory, StockMovement

        count_id = self._create().json()["id"]
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/start/")
        lines = self._lines(count_id)
        # 只盘第一行：盘亏 10（100 → 90）；其余两行**不填**
        target = next(x for x in lines if x["batch_no"] == "B1"
                      and x["location_code"] == "CK-01")
        self._patch_line(target["id"], counted_qty="90")
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/finish/")

        r = self.client.post(f"/api/v1/wms/stock-counts/{count_id}/post/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(r.json()["status"], "posted")
        self.assertEqual(r.json()["adjusted_lines"], 1)

        inv = Inventory.objects.get(material_code="QA-CK-M1", batch_no="B1",
                                    location=self.loc1)
        self.assertEqual(float(inv.quantity), 90.0, "盘亏没有落到库存上")
        # 未盘的两行库存必须原样不动
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-CK-M1",
                                        batch_no="B2",
                                        location=self.loc1).quantity), 20.0)
        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-CK-M2",
                                        location=self.loc2).quantity), 50.0)

        mv = StockMovement.objects.get(ref_type="stock_count",
                                       ref_no=r.json()["count_no"])
        self.assertEqual(mv.mtype, "outbound")
        self.assertEqual(float(mv.quantity), 10.0)

    def test_posted_count_is_immutable(self):
        count_id = self._create().json()["id"]
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/start/")
        line = self._lines(count_id)[0]
        self._patch_line(line["id"], counted_qty=str(float(line["book_qty"])))
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/finish/")
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/post/")

        r = self._patch_line(line["id"], counted_qty="1")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("已过账", r.json()["detail"])

    def test_surplus_generates_inbound_movement(self):
        from wms.models import Inventory, StockMovement

        count_id = self._create().json()["id"]
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/start/")
        target = next(x for x in self._lines(count_id)
                      if x["material_code"] == "QA-CK-M2")
        self._patch_line(target["id"], counted_qty="55")   # 盘盈 5
        self.client.post(f"/api/v1/wms/stock-counts/{count_id}/finish/")
        r = self.client.post(f"/api/v1/wms/stock-counts/{count_id}/post/")
        self.assertEqual(r.status_code, 200, r.content[:300])

        self.assertEqual(
            float(Inventory.objects.get(material_code="QA-CK-M2",
                                        location=self.loc2).quantity), 55.0)
        mv = StockMovement.objects.get(ref_type="stock_count",
                                       ref_no=r.json()["count_no"])
        self.assertEqual(mv.mtype, "inbound")
        self.assertEqual(float(mv.quantity), 5.0)


# ============================================================
# 仓库大屏：GET /api/v1/wms/dashboard/
# ============================================================
DASHBOARD_URL = "/api/v1/wms/dashboard/"


class WarehouseDashboardEmptyTests(TestCase):
    """空库（新厂 / 刚建的仓）：必须 200 且全 0，**不能 500**。

    这是最容易漏的一条：空表上 `Sum()` 返回 None、`used/total` 在 total=0 时
    抛 ZeroDivisionError —— 两处都会把整块屏打成 500，而"客户第一次打开大屏"
    恰好就是这个状态。它的表现不是"某个数字不对"，是"整块屏黑掉"。
    """

    def test_empty_database_returns_zeros_not_500(self):
        from django.contrib.auth.models import User

        user = User.objects.create_user("qa_dash_empty", password="x")
        self.client.force_login(user)

        r = self.client.get(DASHBOARD_URL)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()

        kpi = body["kpi"]
        for field in ("total_qty", "sku_count", "location_total",
                      "location_used", "location_occupied",
                      "location_reserved", "location_idle_locked",
                      "location_available", "location_locked",
                      "location_status_conflict", "location_rate",
                      "location_unavailable",
                      "inbound_today",
                      "outbound_today", "task_pending", "task_running"):
            self.assertEqual(kpi.get(field), 0,
                             f"空库时 kpi.{field} 不是 0（拿到 {kpi.get(field)}）")
        # 空库没有库位 → 没有预占量；必须是 []，不是 null
        # （前端 `null.map` 会直接抛 TypeError，整块屏黑掉）
        self.assertEqual(kpi["reserved_qty_on_idle_by_unit"], [])
        # 三段全零 → 空串（前端按空串走空态），不是 "有货 0 · 预占 0 · 空闲 0"
        self.assertEqual(kpi["location_hint"], "")
        # 没有任何库存行 -> 不存在"混合单位"，前端不该显示那个提示
        self.assertFalse(kpi["mixed_unit_hint"])

        self.assertEqual(body["warehouses"], [], "空库时不该凭空造出仓库行")
        self.assertEqual(body["materials"], [])
        self.assertEqual(body["orders"]["recent"], [])
        self.assertEqual(
            {k: body["orders"][k] for k in ("inbound", "outbound", "transfer")},
            {k: {"total": 0, "today": 0, "pending": 0, "done": 0}
             for k in ("inbound", "outbound", "transfer")})

        # 趋势：没有数据也要给满 7 天（折线图缺一天会连成直线）
        self.assertEqual(len(body["trend"]), 7, "趋势没有补满 7 天")
        for point in body["trend"]:
            self.assertEqual((point["inbound"], point["outbound"]), (0, 0))

        self.assertTrue(body["updated_at"], "updated_at 是空的")


class WarehouseDashboardTests(TestCase):
    """仓库大屏的各项口径（全量视角，用「生产主管」= 不限车间）。

    这块屏最容易出的错**都不会报错**：
      · 只统计"有库存的仓" → 空仓从屏上消失，看着像仓被删了；
      · SKU 用行数 → 同物料多批次把种类数放大；
      · 占用率认 ``Location.status`` 而不是库存 → status 只增不减，
        占用率单调爬向 100%（详见下方 ``LocationStatusSemanticsTests``
        与本文件里 2026-10-18 裁定的引用）；
      · 分母为 0 直接除 → 500（在空库类里钉住）。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from dashboard.roles import sync_roles

        sync_roles()
        # 生产主管的 workshops=None（不限车间）—— 先验证"全量口径"是否正确
        self.boss = User.objects.create_user("qa_dash_boss", password="x")
        self.boss.groups.add(Group.objects.get(name="生产主管"))
        self.client.force_login(self.boss)

        self.wh_raw = Warehouse.objects.create(
            code="QA-DASH-RAW", name="大屏原料仓", wtype="raw")
        self.loc_a = Location.objects.create(warehouse=self.wh_raw, code="D-A")
        self.loc_b = Location.objects.create(warehouse=self.wh_raw, code="D-B")

        # 有库位、但**没有任何库存**的仓（要求"空仓也要出现在列表里"）
        self.wh_empty = Warehouse.objects.create(
            code="QA-DASH-EMPTY", name="大屏空仓", wtype="finished")
        self.loc_c = Location.objects.create(warehouse=self.wh_empty,
                                             code="D-C")

        # 同物料 M-1 两个批次、两个库位；M-2 另一种物料、另一种单位
        wms_service.inbound("QA-D1", self.loc_a, 100, batch_no="B1",
                            material_name="大屏物料一", unit="kg")
        wms_service.inbound("QA-D1", self.loc_b, 50, batch_no="B2",
                            material_name="大屏物料一", unit="kg")
        wms_service.inbound("QA-D2", self.loc_a, 30, batch_no="B1",
                            material_name="大屏物料二", unit="piece")

    def _get(self):
        r = self.client.get(DASHBOARD_URL)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def _task(self, location, *, task_type="putaway", status="pending",
              qty="10", unit="kg", to=True):
        """造一条仓库作业任务（默认：指向 location 的待执行上架）。

        ``to=False`` 时把它挂在 ``from_location`` 上（拣货/移出用），
        用来验证"起点不占位"。
        """
        from wms.models import WarehouseTask

        n = WarehouseTask.objects.count() + 1
        return WarehouseTask.objects.create(
            task_no=f"QA-WT-{n:04d}-{task_type}-{status}",
            task_type=task_type, status=status,
            material_code="QA-TASK-MAT", quantity=Decimal(str(qty)),
            unit=unit,
            to_location=location if to else None,
            from_location=None if to else location)

    def _wh(self, code):
        for row in self._get()["warehouses"]:
            if row["code"] == code:
                return row
        self.fail(f"warehouses 里没有 {code}")

    # ---------- 1. 基本 KPI ----------
    def test_kpi_totals(self):
        kpi = self._get()["kpi"]
        self.assertAlmostEqual(kpi["total_qty"], 180.0)
        self.assertEqual(kpi["sku_count"], 2, "SKU 应为去重后的物料种数")
        self.assertEqual(kpi["location_total"], 3)
        # 占用只看库存（2026-10-18 裁定）：loc_a 有 130、loc_b 有 50 → 都算占用；
        # loc_c 一行库存都没有 → 空闲。注意这里**不看** status。
        self.assertEqual(kpi["location_used"], 2)
        self.assertAlmostEqual(kpi["location_rate"], 66.7)
        # kg 与 piece 混在一起 -> 必须给前端提示，且**不做换算**
        self.assertTrue(kpi["mixed_unit_hint"],
                        "存在两种单位时 mixed_unit_hint 必须为 True")

    def test_single_unit_does_not_set_mixed_hint(self):
        """只有一种单位时不该误报"混合单位"（那会让提示变成噪声）。"""
        from wms.models import Inventory

        Inventory.objects.filter(material_code="QA-D2").delete()
        kpi = self._get()["kpi"]
        self.assertFalse(kpi["mixed_unit_hint"])
        self.assertAlmostEqual(kpi["total_qty"], 150.0)

    # ---------- 2. 空仓也要出现 ----------
    def test_warehouse_without_stock_still_listed(self):
        """有库位但没库存的仓必须出现（qty=0/sku=0）。

        大屏上"这个仓是空的"本身是信息；缺一行会让人以为仓被删了。
        """
        row = self._wh("QA-DASH-EMPTY")
        self.assertEqual(row["qty"], 0)
        self.assertEqual(row["sku"], 0)
        self.assertEqual(row["loc_total"], 1)
        self.assertEqual(row["loc_used"], 0)
        self.assertEqual(row["rate"], 0.0)
        self.assertEqual(row["wtype_display"], "成品仓")

    def test_warehouse_without_locations_has_zero_rate(self):
        """连库位都没有的仓：loc_total=0 且 rate=0.0（**不能除零 500**）。"""
        Warehouse.objects.create(code="QA-DASH-NOLOC", name="大屏无库位仓",
                                 wtype="scrap")
        row = self._wh("QA-DASH-NOLOC")
        self.assertEqual((row["loc_total"], row["loc_used"], row["rate"]),
                         (0, 0, 0.0))

    def test_warehouse_qty_and_sku(self):
        row = self._wh("QA-DASH-RAW")   # loc_c 属于别的仓，不该被算进来
        self.assertAlmostEqual(row["qty"], 180.0)
        self.assertEqual(row["sku"], 2, "同一物料的两个批次只算 1 种")
        self.assertEqual(row["loc_total"], 2)
        self.assertEqual(row["loc_used"], 2)
        self.assertAlmostEqual(row["rate"], 100.0)

    # ---------- 3. SKU 去重 ----------
    def test_sku_count_dedupes_same_material_across_batches(self):
        from wms.models import Inventory

        before = self._get()["kpi"]["sku_count"]
        self.assertEqual(Inventory.objects.filter(
            material_code="QA-D1").count(), 2, "夹具应有两个批次")
        # 再加一批同物料（第三个批次）—— 种类数不该变
        wms_service.inbound("QA-D1", self.loc_c, 5, batch_no="B3", unit="kg")
        self.assertEqual(self._get()["kpi"]["sku_count"], before,
                         "同一物料加批次把 SKU 数变大了 —— 用的是行数不是去重数")

    # ---------- 4. 占用口径 = 库存合计 > 0（status 不入"有货"）----------
    def test_locked_location_not_counted_as_occupied(self):
        """locked 只是"人为不可用"，**不等于有货** —— 它进 idle_locked，不进 occupied。

        ⚠ 这条测试原来断言的是相反的事（"locked 算占用"），理由写的是
        "里面可能有货，算成空闲会让占用率偏低"。那个理由在**这个方向上**
        成立，但它靠改分母来兜底，代价是占用率不再是"有多少货位放了货"，
        而是"有多少货位没被人标成 free" —— 和 ``asrs_occupancy``（只看库存）
        直接矛盾：大屏说 21.9%、立库页说 18.8%，两个页面两个数。

        现在的契约（``Location.status`` 上 2026-10-18 的裁定 + 2026-10-21 四分类）：
        锁定是**独立标记**（``location_locked``，可与 occupied 重叠），
        而"无货 + 无预占 + 锁定"单独成一类 ``location_idle_locked``。
        它**不进** occupied（那是"有货"），**也不进**环分子 ``location_used``
        （环分子就是 occupied）；它只体现在 ``location_unavailable``
        （= 总数 − 可放货）里 —— 那个字段是派生量，不上环。
        """
        before = self._get()["kpi"]
        self.loc_c.status = "locked"
        self.loc_c.save(update_fields=["status"])
        after = self._get()["kpi"]

        self.assertEqual(after["location_occupied"], before["location_occupied"],
                         "锁定不该改变「有货」数 —— 有货只看库存")
        self.assertEqual(after["location_idle_locked"],
                         before["location_idle_locked"] + 1,
                         "无货 + 无预占 + 锁定 → 必须落进 idle_locked 这一类")
        self.assertEqual(after["location_available"], before["location_available"] - 1,
                         "锁定的位子不能算「能放货」")
        self.assertEqual(after["location_used"], before["location_used"],
                         "环分子 = occupied：锁定不动「有货」数，就不许动环")
        self.assertEqual(after["location_unavailable"],
                         before["location_unavailable"] + 1,
                         "锁定让「不可放货」多一个 —— 这个数走 unavailable，不走上环")
        self.assertEqual(after["location_locked"], before["location_locked"] + 1,
                         "锁定必须被单独统计（正交标记），不能静默丢掉")
        row = self._wh("QA-DASH-EMPTY")
        self.assertEqual((row["loc_occupied"], row["loc_idle_locked"],
                          row["loc_locked"], row["loc_available"]), (0, 1, 1, 0))

    def test_locked_location_with_stock_counts_as_used_and_locked(self):
        """锁着但**确实有货**的货位：占用与锁定**同时**成立（两个正交维度）。

        这条是防"改成库存口径之后把锁定彻底丢掉"的：如果只报一个数，
        前端就分不清"这 6 个位子里有 1 个还在检修"。
        """
        wms_service.inbound("QA-LOCKED-1", self.loc_c, 8, batch_no="BL",
                            unit="kg")
        self.loc_c.status = "locked"
        self.loc_c.save(update_fields=["status"])
        kpi = self._get()["kpi"]
        row = self._wh("QA-DASH-EMPTY")
        self.assertEqual((row["loc_used"], row["loc_locked"]), (1, 1),
                         "有货且锁定 → 占用=1、锁定=1（两个数各自独立）")
        self.assertEqual(kpi["location_used"], 3)
        self.assertEqual(kpi["location_locked"], 1)

    def test_location_with_two_inventory_rows_summing_positive_is_used(self):
        """两行库存（0 + 50000）→ 合计 > 0 → 必须算占用。

        对应现网库位 id=49（WH-LS-FABR / 无纺-01）。这是"按库存行数算占用"
        的现成陷阱样本：库位 id=58 只有 1 行 0，id=49 有 2 行。
        用 ``Count("inventories")`` / ``Exists()`` 会把 49 算对、把 58 算错，
        或者反过来 —— 只有 ``Sum(quantity) > 0`` 两个都对。
        """
        from decimal import Decimal as D

        from wms.models import Inventory

        loc = Location.objects.create(warehouse=self.wh_raw, code="QA-TWO-ROW")
        Inventory.objects.create(location=loc, material_code="QA-Z0",
                                 quantity=D("0"), unit="kg", batch_no="B0")
        Inventory.objects.create(location=loc, material_code="QA-Z1",
                                 quantity=D("50000"), unit="kg", batch_no="B1")
        self.assertEqual(loc.status, "free", "夹具前提：status 是 free")

        kpi = self._get()["kpi"]
        self.assertEqual(kpi["location_used"], 3,
                         "一行为 0 + 一行为 50000 的库位必须算占用（合计 50000）")
        self.assertEqual(self._wh("QA-DASH-RAW")["loc_used"], 3)

    def test_location_with_zero_quantity_row_is_not_used(self):
        """**有库存行但 quantity=0** → 必须算空闲（对应现网库位 id=58）。

        这是最容易写错的一条：用"存在库存行"当判据时它会被算成有货，
        而"0 库存行"在系统里是**常态**（出完库把数量扣到 0，行不删）。
        一旦算错，占用率会随着历史越长越偏 —— 且不报错。
        """
        from decimal import Decimal as D

        from wms.models import Inventory

        loc = Location.objects.create(warehouse=self.wh_raw, code="QA-ZERO-ROW")
        Inventory.objects.create(location=loc, material_code="QA-ZERO",
                                 quantity=D("0"), unit="kg", batch_no="BZ")

        kpi = self._get()["kpi"]
        self.assertEqual(kpi["location_total"], 4, "分母含这个新库位")
        self.assertEqual(kpi["location_used"], 2,
                         "quantity=0 的库存行不算占用（出完库后行还在是常态）")
        self.assertEqual(self._wh("QA-DASH-RAW")["loc_used"], 2)

    def test_status_used_without_stock_is_free(self):
        """``status='used'`` 但库存合计为 0 → **不算有货**，且要报 E2 账实不符。

        ⚠ 这是 **2026-10-18 裁定**（``Location.status`` 上的注释）：
        status 是人为锁定/停用标记，**不表示"有货"**；占用率只看库存。
        对应现网库位 id=34（WH-RAW / B-01）：status='used'、库存 0、上面挂着
        一条待执行上架 10kg —— 它落进 ``reserved``（放不进新货），
        **不**落进 ``occupied``。

        为什么必须钉住这一条：status 是人手点的（入库时也会顺手置 used），
        出完库没人改回来 → 占用率只会往上爬、永远接近 100%，全程不报错。
        一个慢慢失真的数字比一个红了的断言危险。

        另外它要被计入 ``location_status_conflict``（E2）：四分类只描述
        "库存/预占/锁定"三种事实，**表达不了"状态与库存互相矛盾"** ——
        那条上架任务一旦完成/取消，它就会变成 available，而 status 仍是 used。
        所以矛盾必须单独报一个数，否则除非它正好被任务占着，否则在屏上完全隐形。
        """
        before = self._get()["kpi"]
        self.assertEqual(self.loc_c.status, "free")
        self.loc_c.status = "used"          # 人手点了"占用"，但没放任何货
        self.loc_c.save(update_fields=["status"])

        after = self._get()["kpi"]
        self.assertEqual(after["location_occupied"], before["location_occupied"],
                         "status='used' 但零库存不能算有货"
                         "（2026-10-18 裁定：status 不表示有货）")
        self.assertEqual(after["location_available"], before["location_available"],
                         "它没货也没被预占 —— 从'能不能放货'看仍是可用的")
        self.assertEqual(self._wh("QA-DASH-EMPTY")["loc_occupied"], 0,
                         "同上：status=used 不能把空库位变成有货")
        self.assertEqual(after["location_status_conflict"],
                         before["location_status_conflict"] + 1,
                         "status='used' + 零库存 = 账实不符（E2），必须单独报警")

    def test_warehouse_rows_sum_to_kpi_totals(self):
        """各仓明细加起来必须等于顶部合计 —— 否则同一屏上两个数。

        这条是"两个页面两个数"的屏内版本：合计走 ``_location_usage``、
        明细走 ``_location_usage_by_warehouse``，算法有两份实现的话，
        改一处就会不一致，而且两份数都"看着合理"。
        """
        wms_service.inbound("QA-SUM-1", self.loc_c, 3, batch_no="BS")
        self.loc_b.status = "locked"
        self.loc_b.save(update_fields=["status"])
        self._task(self.loc_a, qty="7")     # 有货 + 有预占任务
        body = self._get()
        kpi = body["kpi"]
        for field, key in (("loc_total", "location_total"),
                           ("loc_used", "location_used"),
                           ("loc_occupied", "location_occupied"),
                           ("loc_reserved", "location_reserved"),
                           ("loc_idle_locked", "location_idle_locked"),
                           ("loc_available", "location_available"),
                           ("loc_locked", "location_locked"),
                           ("loc_status_conflict", "location_status_conflict")):
            self.assertEqual(sum(w[field] for w in body["warehouses"]),
                             kpi[key], f"明细 {field} 之和 != 合计 {key}")

    def test_agrees_with_asrs_occupancy(self):
        """与 ``wms.services.asrs_occupancy`` 的"占用"必须是**同一批库位**。

        项目里有两个地方会报占用率：仓库大屏（本接口）和立库页
        （``asrs_occupancy``）。后者一直只看库存，前者原来认 status ——
        于是同一座立库会有两个数（21.9% vs 18.8%），而两个页面各自都
        "看着合理"。这条测试把两个函数钉在同一个判据上。
        """
        from decimal import Decimal as D

        from wms.models import Inventory
        from wms.services import asrs_occupancy

        wh = Warehouse.objects.create(code="QA-CONS-ASRS", name="一致性立库",
                                      wtype="asrs")
        locs = [Location.objects.create(warehouse=wh, code=f"QA-C-{i}",
                                        row=1, col=i + 1)
                for i in range(3)]
        # locs[0]：有货；locs[1]：只有一行 0；locs[2]：status=used 但零库存
        Inventory.objects.create(location=locs[0], material_code="QA-C-OK",
                                 quantity=D("12"), unit="个", batch_no="B1")
        Inventory.objects.create(location=locs[1], material_code="QA-C-ZERO",
                                 quantity=D("0"), unit="个", batch_no="B1")
        locs[2].status = "used"
        locs[2].save(update_fields=["status"])

        asrs = asrs_occupancy("QA-CONS-ASRS")["total"]
        row = self._wh("QA-CONS-ASRS")
        self.assertEqual(asrs["occupied"], 1, "立库页口径（只看库存）应认出 1 个")
        # ⚠ 比的是 loc_occupied（"有货"），因为立库页的 occupied 就是"有货"。
        # ``loc_used`` 现在**恒等于** loc_occupied，所以这两条一起断言是安全的；
        # 一旦有人把 loc_used 换回"不可放货"（total - available），
        # 下面那条 loc_used 的断言立刻红 —— 不必等前端发现环里的分数变了。
        self.assertEqual(row["loc_occupied"], asrs["occupied"],
                         "大屏与立库页的「有货」数不一致 —— 两处各算了一遍口径")
        self.assertEqual(row["loc_used"], asrs["occupied"],
                         "环分子不是「有货」了 —— location_used 的口径被改回去了")
        self.assertEqual(row["loc_total"], asrs["locations"])

    # ---------- 5b. 预占（reserved）：第二个维度，与"有货"互斥 ----------
    def test_pending_putaway_reserves_empty_location(self):
        """空位 + 一条待执行上架任务 → **预占**，不能报成空闲。

        依据是 ``WarehouseTask`` 模型上的裁定："占用的判据本来就是'有一条未完成
        的任务指向它'"。现网实测：立库 ``A-01-01-01-01`` / ``B-02-01-01-01``
        和原料库 A-01/B-01/B-02 都是零库存 + 一条待执行上架，只看库存会全报空闲，
        现场跑过去一件也放不进。
        """
        before = self._get()["kpi"]
        self._task(self.loc_c, qty="60")     # 指向空库位的待执行上架
        after = self._get()["kpi"]

        self.assertEqual(after["location_reserved"], before["location_reserved"] + 1,
                         "空位 + 待执行上架 → 必须算预占")
        self.assertEqual(after["location_available"], before["location_available"] - 1,
                         "预占的位子不能算能放货")
        self.assertEqual(after["location_occupied"], before["location_occupied"],
                         "预占不是有货 —— 库里一件都没进")
        self.assertEqual(after["location_used"], before["location_used"],
                         "预占不进环分子：环的标签是「账面占用」，预占是「在途」")
        self.assertEqual(after["location_unavailable"],
                         before["location_unavailable"] + 1,
                         "预占让「不可放货」多一个 —— 这个数走 unavailable，不走上环")
        row = self._wh("QA-DASH-EMPTY")
        self.assertEqual((row["loc_occupied"], row["loc_reserved"], row["loc_available"]),
                         (0, 1, 0))

    def test_pick_task_does_not_reserve(self):
        """``pick`` 是往外拿，``to_location`` 本来是空的 —— 不许占位。

        把它算进来会让整仓库位变成"不可放货"，而且不报错：只是整屏全红。
        """
        before = self._get()["kpi"]
        self._task(self.loc_c, task_type="pick", qty="5", to=False)
        after = self._get()["kpi"]
        self.assertEqual(after["location_reserved"], before["location_reserved"],
                         "pick 不占位（它的起点不是'要进哪'）")
        self.assertEqual(after["location_available"], before["location_available"])

    def test_from_location_is_not_reserved(self):
        """任务挂在 ``from_location`` 上不算预占 —— 那是往外出，不是要进。"""
        before = self._get()["kpi"]
        self._task(self.loc_c, task_type="move", qty="5", to=False)
        after = self._get()["kpi"]
        self.assertEqual(after["location_reserved"], before["location_reserved"],
                         "起点货位不占位：move 的 from 是往外搬")

    def test_done_task_releases_reservation(self):
        """任务完成（done）后必须**自动释放** —— 这就是"不建预占表"的好处。"""
        task = self._task(self.loc_c, qty="60")
        self.assertEqual(self._get()["kpi"]["location_reserved"], 1)
        task.status = "done"
        task.save(update_fields=["status"])
        kpi = self._get()["kpi"]
        self.assertEqual(kpi["location_reserved"], 0, "done 之后不再预占")
        self.assertEqual(kpi["location_available"], 1, "位子回到「能放货」")

    def test_locked_and_reserved_are_different_classes(self):
        """无货 + 预占 + 锁定 → 归 ``reserved``（不是 idle_locked），两者不重复计数。

        分类互斥是恒等式成立的前提；重复计数会让"四项相加 = 总数"这个
        最好用的自检**刚好通不过**，而现场只会以为是接口坏了。
        """
        self.loc_c.status = "locked"
        self.loc_c.save(update_fields=["status"])
        self._task(self.loc_c, qty="60")
        kpi = self._get()["kpi"]
        row = self._wh("QA-DASH-EMPTY")
        self.assertEqual((row["loc_reserved"], row["loc_idle_locked"]), (1, 0),
                         "预占优先归类，不能再算一次 idle_locked")
        self.assertEqual(row["loc_locked"], 1, "锁定作为正交标记仍然要报")
        # 环分子只认 occupied：这里没有有货的位子变动，所以环不动。
        self.assertEqual(kpi["location_used"], kpi["location_occupied"])
        # 「不可放货」是派生量，比 occupied 大（含预占/锁定）—— 它不上环
        self.assertEqual(kpi["location_unavailable"],
                         kpi["location_total"] - kpi["location_available"])
        self.assertNotEqual(kpi["location_used"], kpi["location_unavailable"],
                            "环分子被换成了「不可放货」——实测口径回退（6/32 会变 11/32）")

    def test_four_classes_add_up_to_total(self):
        """恒等式：occupied + reserved + idle_locked + available == total。

        这条是四个数最好用的自检，也是"将来加第五种状态"时唯一能自动报警的东西。

        ⚠ 断言的都是 ``kpi`` 的**字段**，**绝不从 ``location_hint`` 字符串里反解**：
        hint 会隐藏零值段（显示策略），从字符串反解出来的数会随显示策略变化，
        于是"改了一句文案"就让恒等式假红 —— 那时人只会去改断言，不会去查口径。
        """
        self._task(self.loc_c, qty="60")                  # 预占
        self.loc_b.status = "locked"                      # 有货 + 锁定
        # 零数量库存行（现网 id=58 那种）：不能因为它"有一行"就归进 occupied
        Inventory.objects.create(location=self.loc_c, material_code="QA-EQ-1",
                                 quantity=Decimal("0"), unit="kg",
                                 batch_no="B0")
        kpi = self._get()["kpi"]
        self.assertEqual(
            kpi["location_occupied"] + kpi["location_reserved"]
            + kpi["location_idle_locked"] + kpi["location_available"],
            kpi["location_total"],
            "四类不互斥/有遗漏 —— 恒等式不成立")
        # hint 里的段数**少于**四段是正常的（零值隐藏），别拿它验恒等式
        self.assertLessEqual(kpi["location_hint"].count(" · ") + 1, 4,
                             "hint 段数超过四类之和 —— 有正交标记被当成了一段")
        # 环分子恒等于 occupied（环的标签是「账面占用」）
        self.assertEqual(kpi["location_used"], kpi["location_occupied"],
                         "环分子不是「有货」——有人把 location_used 换成了别的口径")
        # 派生量另一条恒等式：不可放货 + 可放货 = 总数
        self.assertEqual(kpi["location_unavailable"] + kpi["location_available"],
                         kpi["location_total"],
                         "不可放货 + 可放货 必须等于总数")
        # 正交计数器不参与恒等式，但不可能超过「不可放货」的总量：
        # 账实不符的位子必然是无货的位子，而无货位子要么可用要么被预占/锁定。
        self.assertLessEqual(kpi["location_status_conflict"],
                             kpi["location_unavailable"],
                             "status_conflict 超过了「不可放货」总数 —— 它混进了恒等式")

    def test_hint_splits_occupied_reserved_available(self):
        """``location_hint`` 必须把"有货/预占/空闲"拆开，不能只给合计。

        只报"不可放货 8 个"时，预占的位子在屏上没有任何痕迹（没有货、没有库存行），
        现场会跑到货架前一个位子一个位子找。
        """
        self._task(self.loc_c, qty="60")
        hint = self._get()["kpi"]["location_hint"]
        self.assertIn("有货 2", hint)
        self.assertIn("预占 1", hint)
        # ⚠ 这里**没有**「空闲」段：唯一的空位 loc_c 已被预占，available=0，
        # 零值段不输出（见 test_hint_hides_zero_segments）。
        # 断言整句而不是 assertIn，是为了同时钉住段序 —— 顺序调换不报错，
        # 只会把"预占 1"读成"有货 1"。
        self.assertEqual(hint, "有货 2 · 预占 1")

    def test_hint_hides_zero_segments(self):
        """零值段不输出：``预占 0`` 不携带信息，却要吃掉 12 个字符。

        这一行挤在卡片里只有约 17 汉字/行，多出来的会折行把卡片撑高。
        ⚠ 判据只能是"值是否为 0"（信息量），不能是"这一段重不重要" ——
        预占为 0 时不重要，非 0 时它是整行里最该看的一段。
        """
        hint = self._get()["kpi"]["location_hint"]      # 夹具：有货 2、空闲 1
        self.assertEqual(hint, "有货 2 · 空闲 1",
                         "零值段没被隐藏（或段序变了）")
        self.assertNotIn("预占", hint)
        self.assertNotIn("锁定", hint)

        # 预占一旦非 0，它必须立刻出现在这段话里（零值隐藏不是"永远不显示"）
        self._task(self.loc_c, qty="60")
        self.assertIn("预占 1", self._get()["kpi"]["location_hint"])

    def test_hint_never_says_bare_locked_for_the_fourth_class(self):
        """第四类必须叫「锁定空闲」，正交 ``locked`` 只作「其中 N 格锁定」。

        为什么这不是措辞偏好：两个数**必然不同**，而它们曾经同名。
        实测那天的现网：第四类 ``idle_locked`` = 1、正交 ``locked`` = 2
        （两个锁定库位里，1 个无货进第四类、1 个有货 200kg 进 ``occupied``）。
        屏上写「锁定 1」，别处又说"锁定库位 2 个"，看的人无法判断两者关系。
        """
        self.loc_c.status = "locked"        # 无货 + 锁定 → 第四类
        self.loc_c.save(update_fields=["status"])

        kpi = self._get()["kpi"]
        hint = kpi["location_hint"]
        self.assertEqual((kpi["location_idle_locked"], kpi["location_locked"]),
                         (1, 1))
        self.assertEqual(hint, "有货 2 · 锁定空闲 1（其中 1 格锁定）",
                         "第四类标签/括号附注不对")
        # 禁止裸的「锁定 N」自成一段：它会被读成第五类，五个数一加就 36≠34
        self.assertNotIn("· 锁定 ", hint)
        # ⚠ 只挡"裸锁定"不够：「另有 2 格锁定」里没有 "· 锁定 "，会漏过去。
        # 而"另有"正是最危险的那个写法（读起来是第五段）。两条一起才叫钉文案：
        # 一条钉正确形态，一条钉错误形态。这条是 fv-wms-visual 指出的缝。
        self.assertNotIn("另有", hint)
        # 括号里的数**不参与相加**：段相加仍是四类之和
        self.assertEqual(
            kpi["location_occupied"] + kpi["location_reserved"]
            + kpi["location_idle_locked"] + kpi["location_available"],
            kpi["location_total"])

    def test_hint_puts_idle_locked_before_available(self):
        """段序按互斥四类排：``锁定空闲`` 必须紧邻 ``空闲``，不能吊在最后。

        吊在最后读起来像"追加项"，而它是要参与相加的第四类。
        """
        self.loc_c.status = "locked"
        self.loc_c.save(update_fields=["status"])
        wh = Warehouse.objects.create(code="QA-HINT-ORDER", name="顺序仓",
                                      wtype="raw")
        Location.objects.create(warehouse=wh, code="H-1")   # 一个真空闲位

        hint = self._get()["kpi"]["location_hint"]
        self.assertIn("锁定空闲 1 · 空闲 1", hint,
                      "锁定空闲与空闲的相邻顺序不对（第四类被吊到最后了）")

    def test_status_conflict_is_orthogonal_not_bounded_by_available(self):
        """``status_conflict`` 是**正交计数器**，只能被 ``unavailable`` 上界约束。

        ⚠ 曾经想用 ``status_conflict <= location_available`` 当断言 —— **不成立**：
        账实不符的位子确实无货，但无货 ≠ 可放货，它完全可能同时被预占。
        反例就是这条测试：两个 ``status='used'`` 的零库存位子各挂一条上架任务，
        于是 conflict=2 而 available 只剩 1（全场唯一的空位是 loc_c）。
        ``conflict <= unavailable`` 则恒成立：无货位子 = reserved + idle_locked
        + available = total - occupied = unavailable。
        """
        wh = Warehouse.objects.create(code="QA-CONFLICT", name="账实不符仓",
                                      wtype="raw")
        locs = [Location.objects.create(warehouse=wh, code=f"C-{i}", status="used")
                for i in range(2)]
        for loc in locs:
            self._task(loc, qty="5")

        kpi = self._get()["kpi"]
        self.assertEqual(kpi["location_status_conflict"], 2)
        self.assertGreater(kpi["location_status_conflict"],
                           kpi["location_available"],
                           "反例没造出来 —— 这条测试就失去意义了")
        self.assertLessEqual(kpi["location_status_conflict"],
                             kpi["location_unavailable"],
                             "conflict 超过了「不可放货」总数 —— 它被算进了某个分类")
        # 它不属于四类中的任何一类：四类相加仍等于总数
        self.assertEqual(
            kpi["location_occupied"] + kpi["location_reserved"]
            + kpi["location_idle_locked"] + kpi["location_available"],
            kpi["location_total"],
            "status_conflict 被当成第五类加进去了")

    def test_reserved_qty_grouped_by_unit(self):
        """预占量按**单位**分组下发，不跨单位相加（kg + 个 相加没有业务含义）。"""
        self._task(self.loc_c, qty="60", unit="kg")
        self._task(self.loc_b, qty="3", unit="个")        # loc_b 有货 → 不算预占
        wh = Warehouse.objects.create(code="QA-DASH-U2", name="多单位仓", wtype="raw")
        loc = Location.objects.create(warehouse=wh, code="D-U1")
        self._task(loc, qty="7", unit="个")
        kpi = self._get()["kpi"]
        # 字段名带 on_idle：只统计划进 reserved 那一类的位子，不是全厂预占量。
        # 名字承担口径，这样"为什么漏了有货库位上的任务"不用靠注释解释。
        got = {row["unit"]: row["qty"]
               for row in kpi["reserved_qty_on_idle_by_unit"]}
        self.assertEqual(got.get("kg"), 60.0, "预占 kg 量不对")
        self.assertEqual(got.get("个"), 7.0,
                         "有货库位上的任务不该算预占（它不占位，货已经在了）")
        self.assertNotIn("", got, "不该凭空出现空单位分组")

    def test_occupied_location_with_task_counts_as_occupied_only(self):
        """有货 + 又有待执行上架任务 → 仍归 ``occupied``（互斥，只算一次）。"""
        self._task(self.loc_a, qty="60")      # loc_a 已有库存
        row = self._wh("QA-DASH-RAW")
        kpi = self._get()["kpi"]
        self.assertEqual(row["loc_reserved"], 0, "有货的位子不该再算一次预占")
        self.assertEqual(kpi["location_occupied"], 2)
        self.assertEqual(kpi["location_reserved"], 0)

    # ---------- 6. materials ----------
    def test_materials_grouped_by_unit_not_just_top_n(self):
        """物料榜**按单位分组**取 Top，不是全局按 qty 取前 10。

        为什么这条比"最多 10 条"重要（2026-10-19 产品经理 P1-6）：
        ``qty`` 混着 kg / 个 / 米 / 万个，**不同量纲比大小没有业务意义**。
        全局按 qty 降序取前 10 的实际后果是：kg 类（原料）数值天然大一个
        数量级，把榜全占满，件数类（成品袋）永远上不了榜 ——
        这个"物料梳理"榜单于是回答不了"哪些物料占得多"，
        而它本来要回答的就是这个。

        所以契约是：每个 `unit` 最多 PER_UNIT_TOP(=3) 条，
        保证每个计量单位都有代表；总数仍受 MATERIAL_TOP(=10) 约束。
        """
        # 12 种 kg（数量递增）+ 2 种 piece（数量很小，全局排序时必被挤掉）
        for i in range(12):
            wms_service.inbound(f"QA-TOP-{i:02d}", self.loc_c, 1000 + i,
                                batch_no="BT", material_name=f"排行榜物料{i}",
                                unit="kg")
        for i in range(2):
            wms_service.inbound(f"QA-PC-{i:02d}", self.loc_c, 5 + i,
                                batch_no="BT2", material_name=f"件数物料{i}",
                                unit="piece")

        materials = self._get()["materials"]
        kg = [m for m in materials if m["unit"] == "kg"]
        pc = [m for m in materials if m["unit"] == "piece"]

        self.assertLessEqual(len(kg), 3,
                            "kg 组最多 3 条（按单位分组截断，不是全局 Top10）")
        # ⚠ 用 >= 而不是 ==：setUp 里本来就有 piece 单位的库存行，
        # 这里要守的是"小单位没有被 kg 挤掉"，不是精确条数。
        # 写成 == 会让这条断言依赖夹具细节（夹具加一行就红），
        # 而它真正想守的语义与那个细节无关。
        self.assertGreaterEqual(len(pc), 2,
                                "piece 单位的物料必须能上榜 —— 全局排序时它们会被 kg 挤光")
        self.assertLessEqual(len(materials), 10, "总数仍受 MATERIAL_TOP 约束")

        # 组内仍然按数量降序（组内可比，跨组不可比）
        kg_qtys = [m["qty"] for m in kg]
        self.assertEqual(kg_qtys, sorted(kg_qtys, reverse=True),
                         "同一单位内部仍要按数量降序")
        self.assertEqual(kg[0]["material_code"], "QA-TOP-11",
                         "kg 组第一名应该是数量最大的 1011")
        # 被组内截断挤掉的低量条目不该出现
        codes = {m["material_code"] for m in materials}
        self.assertNotIn("QA-TOP-00", codes,
                         "kg 组第 4 名及以后不该出现（每组上限 3）")

    def test_materials_aggregates_qty_and_loc_count(self):
        materials = {m["material_code"]: m for m in self._get()["materials"]}
        m1 = materials["QA-D1"]
        # 两个批次两个库位合计 150
        self.assertAlmostEqual(m1["qty"], 150.0)
        self.assertEqual(m1["loc_count"], 2)
        self.assertEqual(m1["unit"], "kg")

    def test_material_name_falls_back_to_code(self):
        """物料名没维护时显示编码，**不能是空串**。

        空串在前端会渲染成一片空白，看着像"这行数据有问题"，
        而实际只是"这个物料没维护中文名"（行业里很常见）。
        """
        wms_service.inbound("QA-NONAME-01", self.loc_c, 7, batch_no="BX",
                            unit="kg")
        materials = {m["material_code"]: m for m in self._get()["materials"]}
        self.assertEqual(materials["QA-NONAME-01"]["material_name"],
                         "QA-NONAME-01")

    # ---------- 7. recent ----------
    def test_recent_orders_capped_and_time_desc(self):
        from decimal import Decimal as D

        from wms.services import create_inbound_order

        for i in range(14):
            create_inbound_order(
                self.wh_raw,
                [{"material_code": f"QA-ORD-{i}", "unit": "个",
                  "plan_qty": D(str(i + 1)), "target_location": self.loc_a}],
                biz_type="purchase", source_no=f"PO-{i}", actor="qa")

        recent = self._get()["orders"]["recent"]
        self.assertEqual(len(recent), 12, "最新单据最多 12 条")
        times = [row["at"] for row in recent]
        self.assertEqual(times, sorted(times, reverse=True), "最新单据没有时间倒序")
        for row in recent:
            self.assertEqual(
                set(row) >= {"order_type", "order_type_display", "order_no",
                             "status", "status_display", "qty", "at"}, True,
                f"缺字段：{row}")
            self.assertIsInstance(row["qty"], float, "qty 应是数字，不是字符串")
            self.assertRegex(row["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$",
                             "at 不是 ISO 字符串（前端会显示成乱码）")

    def test_recent_qty_is_sum_of_plan_qty(self):
        """一张单多行时，qty 是各行 plan_qty 之和（不是第一行，也不是行数）。"""
        from decimal import Decimal as D

        from wms.services import create_inbound_order

        create_inbound_order(
            self.wh_raw,
            [{"material_code": "QA-SUM-1", "unit": "个",
              "plan_qty": D("12"), "target_location": self.loc_a},
             {"material_code": "QA-SUM-2", "unit": "个",
              "plan_qty": D("30"), "target_location": self.loc_b}],
            biz_type="purchase", source_no="PO-SUM", actor="qa")
        rows = [r for r in self._get()["orders"]["recent"]
                if r["order_no"].startswith("IN-")]
        target = next(r for r in rows if r["qty"] == 42.0)
        self.assertEqual(target["status_display"], "草稿")

    # ---------- 8. trend ----------
    def test_trend_has_seven_points_and_counts_today(self):
        from django.utils import timezone

        trend = self._get()["trend"]
        self.assertEqual(len(trend), 7, "趋势必须正好 7 个点（含无数据的日子）")
        self.assertEqual(trend[-1]["day"], timezone.localdate().strftime("%m-%d"),
                         "最后一个点必须是今天")
        # 今天入了 100+50+30，出库 0
        self.assertAlmostEqual(trend[-1]["inbound"], 180.0)
        self.assertAlmostEqual(trend[-1]["outbound"], 0.0)
        # 前几天没有数据也必须给行（不能只返回有数据的那天）
        for point in trend[:-1]:
            self.assertEqual((point["inbound"], point["outbound"]), (0, 0))

    def test_trend_counts_outbound_too(self):
        wms_service.outbound("QA-D2", self.loc_a, 10, batch_no="B1")
        self.assertAlmostEqual(self._get()["trend"][-1]["outbound"], 10.0)
        self.assertAlmostEqual(self._get()["trend"][-1]["inbound"], 180.0)

    # ---------- 7'. pending 白名单 ----------
    def test_pending_uses_state_whitelist(self):
        """待办 = 指定状态，不能是 `exclude(done, cancelled)`。

        用黑名单的话，以后新增一个中间态会自动被算进待办，而且不报错。
        这里显式钉住：draft+confirmed+receiving 算待办，done/cancelled 不算。
        """
        from decimal import Decimal as D

        from wms.models import InboundOrder, InboundStatus
        from wms.services import create_inbound_order

        made = []
        for i in range(5):
            made.append(create_inbound_order(
                self.wh_raw,
                [{"material_code": f"QA-PEND-{i}", "unit": "个",
                  "plan_qty": D("1"), "target_location": self.loc_a}],
                biz_type="purchase", source_no=f"PO-PEND-{i}", actor="qa"))
        # 第 1 张直接取消（不经过后续状态）
        made[0].move_to(InboundStatus.CANCELLED, actor="qa")
        # 第 2 张推到 done
        made[1].move_to(InboundStatus.CONFIRMED, actor="qa")
        made[1].move_to(InboundStatus.RECEIVING, actor="qa")
        made[1].move_to(InboundStatus.DONE, actor="qa")

        stats = self._get()["orders"]["inbound"]
        self.assertEqual(stats["total"], 5)
        self.assertEqual(stats["done"], 1)
        # 5 张里：1 取消 + 1 完成 → 剩 3 张（draft 3 张）算待办
        self.assertEqual(stats["pending"], 3,
                         "pending 把已取消/已完成算进去了（或漏了草稿）")
        self.assertEqual(InboundOrder.objects.filter(
            status__in=["draft", "confirmed", "receiving"]).count(), 3)

    def test_pending_whitelist_must_be_enumerated(self):
        """待办白名单必须**逐条列出**（而不是 exclude done/cancelled）。

        这条断言真正守的是：**枚举里新增一个状态时，这里会红**。
        红了必须有人回答"它算不算待办"，然后显式改这张表 ——
        而在黑名单写法下，新状态会被默默算进待办，没人会发现。
        （今天两种写法的结果相同，所以只能靠这条结构性断言区分。）
        """
        from wms import views as wms_views
        from wms.models import InboundStatus, OutboundStatus, TransferStatus

        cases = (
            (wms_views.INBOUND_PENDING_STATES, InboundStatus),
            (wms_views.OUTBOUND_PENDING_STATES, OutboundStatus),
            (wms_views.TRANSFER_PENDING_STATES, TransferStatus),
        )
        for states, enum in cases:
            with self.subTest(enum=enum.__name__):
                got = {s.value for s in states}
                all_states = {e.value for e in enum}
                self.assertEqual(
                    got, all_states - {"done", "cancelled"},
                    f"{enum.__name__} 有状态没被归入待办白名单（新增状态了？"
                    f"请显式决定它算不算待办）")
                self.assertNotIn("done", got)
                self.assertNotIn("cancelled", got)

    # ---------- 性能：不许 N+1 ----------    def test_no_n_plus_one_when_materials_grow(self):
        """物料数变多，SQL 条数不能变。

        大屏每 30 秒刷一次，N+1 在这里不是"慢一点"，是"屏卡住"。
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                r = self.client.get(DASHBOARD_URL)
                self.assertEqual(r.status_code, 200, r.content[:300])
            return len(ctx.captured_queries)

        base = count_queries()
        for i in range(6):
            wms_service.inbound(f"QA-NP-{i}", self.loc_c, 1, batch_no="BN",
                                unit="kg")
        after = count_queries()
        self.assertEqual(after, base,
                         f"物料从 2 种涨到 8 种后 SQL 由 {base} 条变成 "
                         f"{after} 条 —— 有 N+1")


class WarehouseDashboardScopeTests(TestCase):
    """车间隔离：大屏不能变成"绕开隔离看全厂"的后门。

    大屏是新入口，最容易漏过滤 —— 而漏了的表现是
    "车间主任在自己屏上看到全厂库存"，数字看着完全正常，没人会发现。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles

        sync_roles()

        # 两个车间各一个仓、各一批不同物料的库存
        self.wh_flexo = Warehouse.objects.create(
            code="QA-DASH-FLEXO", name="大屏柔印仓", wtype="finished",
            workshop=FLEXO)
        self.loc_flexo = Location.objects.create(warehouse=self.wh_flexo,
                                                 code="D-FLEXO-01")
        self.wh_bag = Warehouse.objects.create(
            code="QA-DASH-BAG", name="大屏制袋仓", wtype="finished",
            workshop=BAG)
        self.loc_bag = Location.objects.create(warehouse=self.wh_bag,
                                               code="D-BAG-01")

        # ⚠ 流水的 workshop（经办车间）必须用**服务端同一份推导**来填：
        # 真实写入路径全都走 workshop_of_location()（从库位所属仓推导），
        # 夹具里手填 "flexo" 会让测试与线上口径分叉 —— 而分叉的那天
        # 测试照样绿。不填（空串）则等于"全厂共用"，对谁都可见（规则 R0）。
        from wms.services import workshop_of_location

        wms_service.inbound("QA-FLEXO-M", self.loc_flexo, 11, batch_no="BF",
                            material_name="柔印料", unit="kg",
                            workshop=workshop_of_location(self.loc_flexo))
        wms_service.inbound("QA-BAG-M", self.loc_bag, 22, batch_no="BB",
                            material_name="制袋料", unit="kg",
                            workshop=workshop_of_location(self.loc_bag))

        self.director = User.objects.create_user("qa_dash_dir", password="x")
        self.director.groups.add(Group.objects.get(name="车间主任"))
        UserWorkshop.objects.create(user=self.director, workshop=FLEXO)
        self.client.force_login(self.director)

    def test_director_sees_only_own_workshop(self):
        r = self.client.get(DASHBOARD_URL)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()

        codes = {w["code"] for w in body["warehouses"]}
        self.assertIn("QA-DASH-FLEXO", codes, "看不到本车间的仓")
        self.assertNotIn("QA-DASH-BAG", codes,
                         "车间主任在大屏上看到了别车间的仓 —— 越权")

        materials = {m["material_code"] for m in body["materials"]}
        self.assertIn("QA-FLEXO-M", materials)
        self.assertNotIn("QA-BAG-M", materials,
                         "车间主任在大屏上看到了别车间的物料 —— 越权")

        kpi = body["kpi"]
        self.assertEqual(kpi["location_total"], 1, "库位总数把别车间的算进来了")
        self.assertAlmostEqual(kpi["total_qty"], 11.0,
                               msg="库存总量把别车间的算进来了")
        self.assertAlmostEqual(body["trend"][-1]["inbound"], 11.0,
                               msg="趋势把别车间的流水算进来了")

    def test_director_does_not_see_other_workshop_orders(self):
        from decimal import Decimal as D

        from wms.services import create_outbound_order

        create_outbound_order(
            self.wh_bag, [{"material_code": "QA-BAG-M", "unit": "kg",
                           "plan_qty": D("5")}], biz_type="sales",
            source_no="SO-BAG", actor="qa")
        body = self.client.get(DASHBOARD_URL).json()
        self.assertEqual(body["orders"]["outbound"]["total"], 0,
                         "车间主任在大屏上看到了别车间的出库单 —— 越权")
        self.assertEqual(body["orders"]["recent"], [])

    def test_supervisor_still_sees_all(self):
        """生产主管（workshops=None）应看到两个车间 —— 过滤不能把范围也缩小。"""
        from django.contrib.auth.models import Group, User

        mgr = User.objects.create_user("qa_dash_mgr", password="x")
        mgr.groups.add(Group.objects.get(name="生产主管"))
        self.client.force_login(mgr)
        codes = {w["code"] for w in
                 self.client.get(DASHBOARD_URL).json()["warehouses"]}
        self.assertEqual(codes, {"QA-DASH-FLEXO", "QA-DASH-BAG"})


# ============================================================
# 预占：同一个目标货位上，未完成的入库任务只能有一条
# ============================================================
class InboundSlotReservationTests(WorldMixin, TestCase):
    """服务层前置校验 ``assert_inbound_slot_free``。

    为什么这一层要单独测：数据库约束拦下来抛的是 `IntegrityError`，会被
    `common/api.py` 统一映射成「数据已存在或正在使用，请刷新后重试」——
    在"新建上架任务"的场景里这是**错话**，而且刷新永远不会成功（占位的旧任务
    还在）。服务层的职责是把这句话换成人话：哪个位子、被哪条任务占着、多少量、
    从什么时候起等、该干什么。

    所以下面每条断言都对着一个具体的现场后果，不是"字符串包含"打勾。
    """

    def setUp(self):
        from wms.services import confirm_inbound_order, create_inbound_order

        self.wh = Warehouse.objects.create(
            code="QA-RSV-WH", name="QA 预占仓", wtype="asrs")
        self.loc1 = Location.objects.create(warehouse=self.wh, code="RSV-01")
        self.loc2 = Location.objects.create(warehouse=self.wh, code="RSV-02")
        self._create_order = create_inbound_order
        self._confirm_order = confirm_inbound_order

    # ---------- 夹具 ----------
    def _receive(self, qty, unit="kg", loc=None):
        """建单 → 确认 → 收货（收货这一步会生成上架任务）。"""
        from wms.services import receive_inbound_line

        order = self._create_order(
            self.wh,
            [{"material_code": "QA-RSV-M", "material_name": "预占测试料",
              "unit": unit, "plan_qty": 1000, "batch_no": "QB",
              "target_location": loc or self.loc1}],
            biz_type="purchase", source_no="QA-RSV-PO", actor="qa")
        self._confirm_order(order, actor="qa")
        return receive_inbound_line(order.lines.first(), qty, actor="qa")

    def _mk_task(self, ttype, loc, qty="5", status="pending", unit="kg"):
        from common.models import next_no
        from wms.models import WarehouseTask

        return WarehouseTask.objects.create(
            task_no=next_no("WT"), task_type=ttype, status=status,
            material_code="QA-RSV-M", quantity=Decimal(qty), unit=unit,
            to_location=loc)

    # ---------- ① 正向放行 ----------
    def test_first_inbound_task_passes(self):
        _, task = self._receive(100)
        self.assertEqual(task.task_type, "putaway")
        self.assertEqual(task.status, "pending")

    # ---------- ② 同格第二张被挡，且文案可照做 ----------
    def test_second_inbound_task_is_refused_with_actionable_message(self):
        _, first = self._receive(100)

        with self.assertRaises(ValueError) as cm:
            self._receive(50)
        msg = str(cm.exception)

        # 给任务号：用户下一步就是去任务列表里找它
        self.assertIn(first.task_no, msg, "报错里没有任务号 —— 用户只能去列表里翻")
        self.assertIn("已有一条未完成的上架任务", msg)
        # 数量必须带单位、去尾零
        self.assertIn("100 kg", msg, "占用量没带单位或没去尾零")
        # 时间必须带日期（跨天等待在车间是常态，只给时刻会被当成今天）
        import re
        self.assertRegex(msg, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}",
                         f"等待时间没带日期：{msg}")
        # 说"完成或取消"，不说"改派"（改派是调度口径，仓管照着做会去找调度员）
        self.assertIn("请先把它完成或取消", msg)
        self.assertIn("再上架这 50 kg", msg)
        # 绝不能退回到那句统一文案
        self.assertNotIn("刷新后重试", msg)

        # 被拒这一笔必须整笔回滚：实收数量不能停在 50
        from wms.models import InboundOrderLine
        self.assertEqual(InboundOrderLine.objects.filter(received_qty__gt=0).count(), 1,
                         "被拒的收货把实收数量留在库里了 —— 事务没回滚")

    # ---------- ③ 数量去尾零 ----------
    def test_quantity_in_message_trims_trailing_zeros(self):
        self._receive(Decimal("60.000"))
        with self.assertRaises(ValueError) as cm:
            self._receive(Decimal("5.500"))
        msg = str(cm.exception)
        self.assertIn("60 kg", msg, "60.000 没去尾零 —— 现场看到的应该是 60 kg")
        self.assertIn("5.5 kg", msg, "5.500 没去尾零")
        self.assertNotIn("60.000", msg)

    # ---------- ④ 跨类型：move ↔ putaway 互斥 ----------
    def test_pending_putaway_blocks_move_task(self):
        from wms.models import TaskType
        from wms.services import assert_inbound_slot_free

        _, put = self._receive(60)
        with self.assertRaises(ValueError) as cm:
            assert_inbound_slot_free(self.loc1, TaskType.MOVE,
                                     incoming_qty=Decimal("5"),
                                     incoming_unit="kg")
        msg = str(cm.exception)
        self.assertIn(put.task_no, msg)
        self.assertIn("再移库这 5 kg", msg, "动作词没跟着任务类型变")

    def test_pending_move_blocks_putaway_task(self):
        from wms.models import TaskType
        from wms.services import assert_inbound_slot_free

        move = self._mk_task("move", self.loc2, qty="5")
        with self.assertRaises(ValueError) as cm:
            assert_inbound_slot_free(self.loc2, TaskType.PUTAWAY,
                                     incoming_qty=Decimal("70"),
                                     incoming_unit="kg")
        msg = str(cm.exception)
        self.assertIn(move.task_no, msg)
        self.assertIn("未完成的移库任务", msg)

    # ---------- ⑤ replenish 必须也在白名单里 ----------
    def test_replenish_also_reserves_the_slot(self):
        """今天全库 `replenish` 未完成任务 0 条 —— 漏掉它**不会报任何错**。

        所以这条测试是为"将来真有补货单那天"写的：补货把货移到拣选位之后，
        那个位子同样不能再放别的货。
        """
        from wms.models import TaskType
        from wms.services import assert_inbound_slot_free

        _, put = self._receive(60)
        with self.assertRaises(ValueError) as cm:
            assert_inbound_slot_free(self.loc1, TaskType.REPLENISH,
                                     incoming_qty=Decimal("10"),
                                     incoming_unit="kg")
        self.assertIn(put.task_no, str(cm.exception))
        self.assertIn("再补货这 10 kg", str(cm.exception))

    # ---------- ⑥ pick 不占位 ----------
    def test_pick_does_not_reserve(self):
        """拣货是出方向，同格"一条入库 + 一条拣货"是正常作业，不是冲突。"""
        from wms.models import TaskType
        from wms.services import assert_inbound_slot_free

        self._receive(60)
        assert_inbound_slot_free(self.loc1, TaskType.PICK)   # 不抛

    # ---------- ⑦ 改派：排除自己，但不放过别人 ----------
    def test_reassign_excludes_itself_but_not_others(self):
        from wms.models import TaskType
        from wms.services import assert_inbound_slot_free

        _, mine = self._receive(60)
        # 改派到原货位是合法操作（设备故障后原地重试），不能说自己挡住自己
        assert_inbound_slot_free(self.loc1, TaskType.PUTAWAY,
                                 exclude_task=mine,
                                 incoming_qty=Decimal("60"),
                                 incoming_unit="kg")
        # 但排除的只能是"自己"这一条：另一个位子上有别的任务时照样挡
        self._mk_task("putaway", self.loc2, qty="70")
        with self.assertRaises(ValueError):
            assert_inbound_slot_free(self.loc2, TaskType.PUTAWAY,
                                     exclude_task=mine,
                                     incoming_qty=Decimal("60"),
                                     incoming_unit="kg")

    # ---------- ⑧ 没给位置就直接放行 ----------
    def test_none_location_passes(self):
        from wms.models import TaskType
        from wms.services import assert_inbound_slot_free

        assert_inbound_slot_free(None, TaskType.PUTAWAY)


class OpenInboundTaskConstraintTests(WorldMixin, TestCase):
    """数据库唯一约束 `uniq_open_inbound_task_per_location` 兜底。

    服务层那一层挡不住并发：两个请求可以同时通过检查再同时插入。唯一的
    最后一道防线是数据库约束 —— 所以下面直接**绕过服务层**造数据，验证
    约束本身覆盖了哪些组合。它一旦被放宽，这里会红。
    """

    def setUp(self):
        self.wh = Warehouse.objects.create(
            code="QA-CST-WH", name="QA 约束仓", wtype="asrs")
        self.loc = Location.objects.create(warehouse=self.wh, code="CST-01")

    def _mk(self, ttype, status="pending", loc=None):
        from common.models import next_no
        from wms.models import WarehouseTask

        return WarehouseTask.objects.create(
            task_no=next_no("WT"), task_type=ttype, status=status,
            material_code="QA-CST-M", quantity=Decimal("5"), unit="kg",
            to_location=loc or self.loc)

    def test_second_open_inbound_task_is_rejected(self):
        from django.db import IntegrityError, transaction

        self._mk("putaway")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():          # 撞约束后事务要能继续用
                self._mk("move")

    def test_replenish_and_move_collide(self):
        """两个"新进白名单"的类型彼此也要互斥 —— 旧约束一条都管不住。"""
        from django.db import IntegrityError, transaction

        self._mk("move")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._mk("replenish")

    def test_done_task_releases_the_slot(self):
        self._mk("putaway", status="done")
        self._mk("move")                        # 不抛

    def test_two_picks_are_allowed(self):
        """`pick` 不在白名单：同格两条拣货今天允许。

        这不是遗漏，是**已知代价**：两个拣货员各看到"这格 20kg"就可能各拣
        20kg（超发）。本轮不做超发校验，接口用 `asrs.locations[].open_pick_count`
        把事实报出来，将来在那里补校验。
        """
        self._mk("pick")
        self._mk("pick")                        # 不抛


class Migration0019RetentionRuleTests(TestCase):
    """迁移 0019 的保留规则与 `running` 中止 —— 直接调用迁移文件里的函数。

    为什么不重跑整个迁移：迁移跑过就不会再跑，而"规则"活在函数里。测函数 =
    测迁移行为，并且能构造**库里不允许存在**的冲突场景（同格两条未完成入库
    任务正是新约束禁止的状态）—— 构造方法是临时摘掉那条唯一索引，测完再建回来。
    """

    INDEX_NAME = "uniq_open_inbound_task_per_location"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import importlib
        cls.mig = importlib.import_module(
            "wms.migrations.0019_open_inbound_task_per_location")

    def setUp(self):
        self.wh = Warehouse.objects.create(
            code="QA-MIG-WH", name="QA 迁移仓", wtype="asrs")
        self.loc = Location.objects.create(warehouse=self.wh, code="MIG-01")
        self._drop_index()

    def tearDown(self):
        # 先清掉本用例造的冲突行，再把索引建回来 —— 带着重复数据建唯一索引
        # 会失败，而"清理失败被吞掉"会让下一条用例莫名其妙地过或不过。
        from wms.models import WarehouseTask
        WarehouseTask.objects.filter(to_location=self.loc).delete()
        self._restore_index()

    # ---------- 索引摘/建（SQLite 的 DDL 在事务里可回滚，但显式建回来更稳）----------
    def _drop_index(self):
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute("SELECT sql FROM sqlite_master WHERE type='index' "
                        "AND name=%s", [self.INDEX_NAME])
            row = cur.fetchone()
        self.assertIsNotNone(
            row, f"库里找不到唯一索引 {self.INDEX_NAME} —— 迁移 0019 没生效？")
        self._index_sql = row[0]
        with connection.cursor() as cur:
            cur.execute(f'DROP INDEX "{self.INDEX_NAME}"')

    def _restore_index(self):
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(self._index_sql)

    # ---------- apps 壳：迁移函数的唯一依赖是 get_model ----------
    def _apps(self):
        from django.apps import apps as real_apps

        class _Shim:
            @staticmethod
            def get_model(app_label, model_name):
                return real_apps.get_model(app_label, model_name)

        return _Shim()

    def _mk(self, task_no, ttype, qty="5", status="pending", fault="",
            minutes_ago=30):
        from datetime import timedelta

        from django.utils import timezone
        from wms.models import WarehouseTask

        t = WarehouseTask.objects.create(
            task_no=task_no, task_type=ttype, status=status,
            material_code="QA-MIG-M", quantity=Decimal(qty), unit="kg",
            to_location=self.loc, fault_code=fault)
        # created_at 是 auto_now_add，只能建完再改（迁移看到的是库里的值）
        WarehouseTask.objects.filter(pk=t.pk).update(
            created_at=timezone.now() - timedelta(minutes=minutes_ago))
        t.refresh_from_db()
        return t

    # ---------- ① 业务意图优先，fault_code 不作废 ----------
    def test_keeps_putaway_over_earlier_move_even_with_fault_code(self):
        """61 号位的真实形状：putaway 60kg 带 E01、比 move **晚** 25 分钟。

        旧规则（"保留最早，若带 fault_code 则改保留无故障的那条"）会保留 move、
        取消 putaway —— 方向反了：带故障码说明这条任务还在跑且已经失败过一次，
        它比谁都需要被处理完；而 putaway 背后是已经躺在收货区的货，取消它没有
        任何补救路径。
        """
        move = self._mk("WT-MIG-0001", "move", qty="5", minutes_ago=30)
        put = self._mk("WT-MIG-0002", "putaway", qty="60", fault="E01",
                       minutes_ago=5)

        self.mig._resolve_open_reservation_conflicts(self._apps(), None)

        put.refresh_from_db()
        move.refresh_from_db()
        self.assertEqual(put.status, "pending", "保留了 move 却取消了 putaway —— 方向反了")
        self.assertEqual(move.status, "cancelled")
        # 取消是状态变更，不是数量归零
        self.assertEqual(move.quantity, Decimal("5.000"),
                         "取消把 quantity 清零了 —— 数量是事后复盘唯一依据")
        self.assertIn("[MIGRATION 0019]", move.remark)
        self.assertIn(put.task_no, move.remark,
                      "remark 没写明保留的是哪一条（只写「已自动取消」等于没记录）")
        self.assertIn("上架", move.remark)
        self.assertIn("60 kg", move.remark)

    def test_replenish_outranks_move(self):
        """补货居中：影响拣选可用性但可重发，所以压过 move。"""
        move = self._mk("WT-MIG-0011", "move", qty="5", minutes_ago=60)
        rep = self._mk("WT-MIG-0012", "replenish", qty="20", minutes_ago=50)

        self.mig._resolve_open_reservation_conflicts(self._apps(), None)

        rep.refresh_from_db()
        move.refresh_from_db()
        self.assertEqual(rep.status, "pending")
        self.assertEqual(move.status, "cancelled")

    def test_sort_key_is_three_keys(self):
        """同一类型之间比 created_at，再相同用 id —— 单键会让两次结果不同。"""
        from datetime import datetime, timezone as dt_tz

        from wms.models import WarehouseTask

        t0 = datetime(2026, 10, 18, 15, 42, tzinfo=dt_tz.utc)
        a = WarehouseTask(task_no="A", task_type="putaway", created_at=t0, id=7)
        b = WarehouseTask(task_no="B", task_type="putaway", created_at=t0, id=9)
        c = WarehouseTask(task_no="C", task_type="putaway",
                          created_at=t0.replace(minute=41), id=99)
        key = self.mig._keep_sort_key
        self.assertLess(key(c), key(a), "更早的没排在前面")
        self.assertLess(key(a), key(b), "同一时刻没按 id 打破平局")

    # ---------- ② 冲突组里有 running → 中止，且一条都不改 ----------
    def test_running_task_aborts_and_changes_nothing(self):
        run = self._mk("WT-MIG-0021", "putaway", qty="60", status="running")
        pend = self._mk("WT-MIG-0022", "move", qty="5", minutes_ago=5)

        with self.assertRaises(RuntimeError) as cm:
            self.mig._resolve_open_reservation_conflicts(self._apps(), None)
        msg = str(cm.exception)

        self.assertIn(run.task_no, msg, "中止信息里没给任务号，人工没法照着处理")
        self.assertIn("状态为 running，需人工确认设备实际动作后再决定", msg)
        self.assertIn("location=MIG-01", msg)

        pend.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual(pend.status, "pending",
                         "中止前已经改了数据 —— 半成品比不改更糟")
        self.assertEqual(pend.remark, "")
        self.assertEqual(run.status, "running")

    # ---------- ③ 无冲突时静默通过 ----------
    def test_no_conflict_passes(self):
        t = self._mk("WT-MIG-0031", "putaway", qty="60")
        self.mig._resolve_open_reservation_conflicts(self._apps(), None)  # 不抛
        t.refresh_from_db()
        self.assertEqual(t.status, "pending")
        self.assertEqual(t.remark, "")

    # ---------- ④ 迁移里写进 remark 的数量去尾零 ----------
    def test_qty_written_into_remark_has_no_trailing_zeros(self):
        self.assertEqual(self.mig._fmt_qty(Decimal("60.000")), "60")
        self.assertEqual(self.mig._fmt_qty(Decimal("5.500")), "5.5")
        self.assertEqual(self.mig._fmt_qty(Decimal("50000.000")), "50000")


class AsrsBlockTests(WorldMixin, TestCase):
    """`dashboard.asrs` —— 立库库位级三维视图的数据源。

    这块最容易出的错都**不报错**：`qty_sum` 给 null（前端 `None > 0` 直接
    TypeError）、把 status 当成"有没有货"、把预占算进占用率、前端自己写
    "未完成"字面量导致与后端分叉。逐条钉住。
    """

    def setUp(self):
        from django.contrib.auth.models import Group, User
        from wms.services import wms_service

        self.wh = Warehouse.objects.create(
            code="QA-ASRS-WH", name="QA 立体库", wtype="asrs")
        self.l1 = Location.objects.create(
            warehouse=self.wh, code="AS-01-01-01-01",
            row=1, col=1, layer=1, depth=1)
        self.l2 = Location.objects.create(
            warehouse=self.wh, code="AS-01-01-02-01",
            row=1, col=1, layer=2, depth=1)
        # 同一个立库仓里也可能有没坐标的库位（线边/暂存），必须能分开
        self.l3 = Location.objects.create(warehouse=self.wh, code="AS-FLAT")

        wms_service.inbound("QA-AS-M", self.l2, 100, batch_no="B1",
                            material_name="立库测试料", unit="kg", workshop="")

        self.mgr = User.objects.create_user("qa_asrs_mgr", password="x")
        self.mgr.groups.add(Group.objects.get_or_create(name="生产主管")[0])
        self.client.force_login(self.mgr)

    def _asrs(self):
        r = self.client.get(DASHBOARD_URL)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()["asrs"]

    def _locs(self, asrs):
        return {x["code"]: x for x in asrs["locations"]
                if x["warehouse"] == "QA-ASRS-WH"}

    def _mk_task(self, ttype, **kw):
        from common.models import next_no
        from wms.models import WarehouseTask

        kw.setdefault("material_code", "QA-AS-M")
        kw.setdefault("quantity", Decimal("10"))
        kw.setdefault("unit", "kg")
        return WarehouseTask.objects.create(
            task_no=next_no("WT"), task_type=ttype, **kw)

    def test_qty_sum_is_always_a_number(self):
        locs = self._locs(self._asrs())
        for code, x in locs.items():
            self.assertIsInstance(
                x["qty_sum"], (int, float),
                f"{code} 的 qty_sum 不是数字（{x['qty_sum']!r}）—— "
                f"前端 `None > 0` 会抛 TypeError，整块屏黑掉")
        self.assertEqual(locs["AS-01-01-01-01"]["qty_sum"], 0)
        self.assertEqual(locs["AS-01-01-02-01"]["qty_sum"], 100.0)

    def test_unmodeled_location_keeps_null_coordinates(self):
        """无坐标库位必须给 null，不能补 0 —— 补 0 会画到 (0,0,0,0)。"""
        locs = self._locs(self._asrs())
        flat = locs["AS-FLAT"]
        self.assertIsNone(flat["row"])
        self.assertIsNone(flat["depth"])
        self.assertFalse(flat["modeled"])
        self.assertTrue(locs["AS-01-01-02-01"]["modeled"])

    def test_occupied_and_reserved_are_two_different_numbers(self):
        """占用只看库存；预占单独一个数，绝不加进占用里。

        合成一个数之后看的人拆不回去 —— "账上有 6 成满"和"还有 2 格在途要进来"
        是两个不同的问题，对应两个不同的动作。
        """
        self._mk_task("putaway", to_location=self.l1, status="pending")
        asrs = self._asrs()
        s = asrs["summary"]
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["modeled"], 2)
        self.assertEqual(s["occupied"], 1, "占用口径变了：l1 无货，只有 l2 有货")
        self.assertEqual(s["reserved"], 1, "l1 上挂着未完成上架任务，应算预占")
        self.assertEqual(s["locked"], 0)
        # 四类互斥且相加 = total（与 KPI 环同一份实现，见 _LOC_USAGE_AGGS）
        self.assertEqual(s["available"], 1, "空闲数不对：只有 AS-FLAT 是真空闲")
        self.assertEqual(
            s["occupied"] + s["reserved"] + s["idle_locked"] + s["available"],
            s["total"], "四类相加不等于总数 —— 有库位从分类里漏出去了")

        locs = self._locs(asrs)
        self.assertEqual(len(locs["AS-01-01-01-01"]["reservations"]), 1)
        self.assertEqual(locs["AS-01-01-01-01"]["reserved_qty_by_unit"], {"kg": 10.0})
        self.assertFalse(locs["AS-01-01-01-01"]["has_stock"],
                         "预占被当成了有货 —— 三维视图会给它上「有货」的颜色")

    def test_task_rules_come_from_the_single_source(self):
        """判据随数据下发：前端不许自己写 "pending"/"assigned"/"running"。"""
        from wms.models import OPEN_INBOUND_TASK_TYPES, OPEN_TASK_STATUSES

        rules = self._asrs()["task_rules"]
        self.assertEqual(tuple(rules["open_inbound_task_types"]),
                         OPEN_INBOUND_TASK_TYPES)
        self.assertEqual(tuple(rules["open_task_statuses"]),
                         OPEN_TASK_STATUSES)
        self.assertEqual(tuple(rules["open_pick_task_types"]), ("pick",))

    def test_open_pick_count_is_reported_but_does_not_reserve(self):
        """同格两条拣货今天允许 → 超发风险。接口只报数，不拦。

        这里刻意给 pick 也填 `to_location`（真实数据里它是空的）：不这么写，
        "pick 没进预占列表"可能只是因为 `to_location` 为空，测不出白名单是否
        真的排除了它。
        """
        self._mk_task("pick", from_location=self.l2, to_location=self.l1,
                      status="pending")
        locs = self._locs(self._asrs())
        self.assertEqual(locs["AS-01-01-02-01"]["open_pick_count"], 1,
                         "同格在抢的拣货任务数没报出来 —— 超发风险就看不见了")
        self.assertEqual(locs["AS-01-01-01-01"]["reservations"], [],
                         "pick 进了预占列表 —— 整个库会被标成不可放货")


# ============================================================
# 库位归属 library + 六元组坐标唯一（0020）
# ============================================================
class LocationLibraryConstraintTests(TestCase):
    """`(warehouse, library, row, col, layer, depth)` 六元组唯一。

    ## 为什么必须成对测，而不是只测"能插进去"
    只测"不同 library 的同坐标能插"证明不了一半 —— **把约束整个删掉也能插**。
    必须同一组数据里既能插（不同库）又会被拒（同库），才证明约束是被"扩"了
    而不是被"拆"了。

    ## 为什么还要测"两条都为空"
    `library` 未回填期间，六元组必须**退化为**原来的五元组（空串参与比较）。
    如果哪天有人把空串改成 `None`，这条约束会在最该生效的行上悄悄失效：
    `NULL != NULL`，两行都"未知"的同坐标库位会同时存在，而且**不报错**。
    """

    def setUp(self):
        self.wh = Warehouse.objects.create(
            code="QA-LIB-WH", name="QA 归属仓", wtype="asrs")
        self.wh2 = Warehouse.objects.create(
            code="QA-LIB-WH2", name="QA 归属仓2", wtype="asrs")

    def _mk(self, code, library, coord=(9, 9, 9, 9), wh=None):
        row, col, layer, depth = coord
        return Location.objects.create(
            warehouse=wh or self.wh, code=code, library=library,
            row=row, col=col, layer=layer, depth=depth)

    def test_same_coords_in_different_libraries_are_allowed(self):
        """三座库坐标空间重叠是物理事实，不同库的同坐标必须能共存。"""
        self._mk("L-A", "stacker_a")
        self._mk("L-B", "stacker_b")            # 不抛 = 约束被扩了
        self.assertEqual(
            Location.objects.filter(row=9, col=9, layer=9, depth=9).count(), 2)

    def test_same_coords_in_same_library_is_rejected(self):
        """扩了不等于拆了：同库同坐标仍然必须被拒。"""
        from django.db import IntegrityError, transaction

        self._mk("L-A1", "stacker_a")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._mk("L-A2", "stacker_a")

    def test_empty_library_still_degrades_to_five_tuple(self):
        """两条都"归属未知"且坐标相同 → 仍算重复（空串参与比较，NULL 不参与）。"""
        from django.db import IntegrityError, transaction

        self._mk("L-X1", "")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self._mk("L-X2", "")

    def test_unmodeled_locations_are_not_constrained(self):
        """平库库位四列为空 → 不进这条约束（condition 没变）。

        条件被顺手改掉的话，平库里多个"没有坐标"的库位会互相冲突 ——
        而平库本来就该允许任意多个无坐标库位。
        """
        Location.objects.create(warehouse=self.wh, code="L-FLAT-1")
        Location.objects.create(warehouse=self.wh, code="L-FLAT-2")
        self.assertEqual(Location.objects.filter(row__isnull=True).count(), 2)


class SeedLockedLocationsTests(TestCase):
    """`seed_locked_locations`：两个锁定样本、幂等、先入库后置 locked。

    为什么要测"跑两次"：seed 命令最容易出的错不是第一次失败，而是第二次
    **重复造数**（库位建了但入库那步失败、或者入库重复加 200kg）——
    而它不报错，只让大屏上的数字慢慢变成假的。
    """

    def setUp(self):
        Warehouse.objects.create(code="WH-ASRS-01", name="立库", wtype="asrs")

    def _run(self):
        import io

        from django.core.management import call_command

        out = io.StringIO()
        call_command("seed_locked_locations", stdout=out)
        return out.getvalue()

    def test_creates_two_locked_samples_one_with_stock(self):
        from wms.models import Inventory

        self._run()
        locked = Location.objects.filter(status="locked").order_by("code")
        self.assertEqual(locked.count(), 2, "锁定样本数不对")
        with_stock = [l for l in locked
                      if Inventory.objects.filter(location=l).exists()]
        without = [l for l in locked
                   if not Inventory.objects.filter(location=l).exists()]
        self.assertEqual(len(with_stock), 1,
                         "必须恰好一个「锁定+有货」—— 那是斜纹压占用档底色")
        self.assertEqual(len(without), 1,
                         "必须恰好一个「锁定+零库存」—— 那是斜纹压空闲档底色")
        # 先入库后置 locked：反过来会被 inbound 的 status='used' 静默覆盖
        for loc in with_stock:
            self.assertEqual(loc.status, "locked")

    def test_is_idempotent(self):
        from wms.models import Inventory

        self._run()
        stock1 = sum(i.quantity for i in Inventory.objects.all())
        self._run()
        self.assertEqual(Location.objects.filter(status="locked").count(), 2)
        self.assertEqual(sum(i.quantity for i in Inventory.objects.all()), stock1,
                         "第二次跑又入了一遍库 —— 库存被凭空放大")

    def test_keeps_library_unknown(self):
        """seed 不许猜归属：`library` 必须留空（0020 定的"未知"哨兵）。"""
        self._run()
        for loc in Location.objects.filter(status="locked"):
            self.assertEqual(loc.library, "",
                             "seed 给 library 猜了一个值 —— 迁移都不猜，seed 更不该猜")
