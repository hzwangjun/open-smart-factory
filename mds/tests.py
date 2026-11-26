"""物料搬运（MHS）回归测试：拆单规则 / 本地执行 / 外部仓守卫。

这组测试钉的是"解耦"这件事的三条底线：
  ① 一条调度单只对一个仓（多源必须拆单，不能做跨系统事务）；
  ② 线边仓优先（线边仓存在的意义就是少搬一趟）；
  ③ 外部 WMS 管的仓，MES 绝不写它的 Inventory —— 而且是在**最底层**拦住。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import BAG, FLEXO, WorldMixin
from mds import services as mds
from mds.adapters import WmsNotConfigured
from mds.models import (BizType, DispatchStatus, MaterialDispatch, SourceType)
from wms.models import Inventory, Location, StockOwner, Warehouse
from wms.services import wms_service


class DispatchFixture(WorldMixin, TestCase):
    """在 WorldMixin 之上补一个线边仓（WorldMixin 里没有这类仓）。"""

    MAT = "QA-MAT-FABRIC"

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # 线边仓：按车间建，内部按物料大类分区（这里只建"无纺布区"一个区）
        cls.wh_line = Warehouse.objects.create(
            code="QA-WH-LS", name="QA 柔印线边仓", wtype="line_side",
            workshop=FLEXO, stock_owner=StockOwner.LOCAL)
        cls.loc_line = Location.objects.create(
            warehouse=cls.wh_line, code="LS-FABRIC", zone="无纺布区")
        # 外部 WMS 管的立库：本系统不能直接写它
        cls.wh_rack = Warehouse.objects.create(
            code="QA-WH-RACK", name="QA 立体库", wtype="raw",
            workshop="", stock_owner=StockOwner.EXTERNAL,
            external_code="WMS-A-01")
        cls.loc_rack = Location.objects.create(
            warehouse=cls.wh_rack, code="RK-01", zone="A区")

    def stock_in(self, loc, qty, batch="B1"):
        return wms_service.inbound(self.MAT, loc, Decimal(str(qty)),
                                   batch_no=batch, workshop=FLEXO)


class SplitRulesTests(DispatchFixture):
    """拆单规则：一条单一个仓、线边优先、不足报缺。"""

    def test_line_side_first_then_others(self):
        """线边 200 + 原料仓 800，要 1000 → 两条单，线边那条在前且只拿 200。

        "线边优先"不是界面排序，它决定了取货顺序：先去离机台最近的那一层，
        不够再走远的那一层。反过来的话，线边仓永远清不掉、立库永远拥堵。
        """
        self.stock_in(self.loc_line, 200)
        self.stock_in(self.loc_raw, 800)

        res = mds.create_issue_request(
            source_no="QA-WO-0001", material_code=self.MAT, qty=1000,
            workshop=FLEXO, source_type=SourceType.WORK_ORDER)
        ds = res["dispatches"]

        self.assertEqual(len(ds), 2, "跨两个仓应拆成两条调度单")
        self.assertEqual(float(ds[0].qty), 200.0, "第一条应取线边仓的 200")
        self.assertEqual(ds[0].warehouse_id, self.wh_line.pk,
                         "线边仓必须排在前面")
        self.assertEqual(float(ds[1].qty), 800.0)
        self.assertEqual(float(res["shortage"]), 0.0)

    def test_locked_stock_is_not_available_for_issue(self):
        self.stock_in(self.loc_line, 5)
        self.loc_line.status = 'locked'
        self.loc_line.save(update_fields=['status'])
        result = mds.create_issue_request(source_no='QA-LOCKED', material_code=self.MAT,
                                          qty=5, workshop=FLEXO)
        self.assertEqual(result['dispatches'], [])
        self.assertEqual(result['shortage'], 5)

    def test_dispatch_selects_unlocked_location(self):
        self.stock_in(self.loc_line, 5)
        self.loc_line.status = 'locked'
        self.loc_line.save(update_fields=['status'])
        free = Location.objects.create(warehouse=self.wh_line, code='ZZ-OPEN', zone='无纺布区')
        self.stock_in(free, 5)
        result = mds.create_issue_request(source_no='QA-UNLOCKED', material_code=self.MAT,
                                          qty=5, workshop=FLEXO)
        d = mds.submit(result['dispatches'][0])
        self.assertEqual(d.status, DispatchStatus.DONE)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 5)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=free).quantity, 0)

    def test_location_locked_after_selection_is_not_deducted(self):
        from unittest.mock import patch
        from mds.adapters import LocalWmsAdapter

        self.stock_in(self.loc_line, 5)
        d = mds.create_issue_request(source_no='QA-LATE-LOCK', material_code=self.MAT,
                                     qty=5, workshop=FLEXO)['dispatches'][0]

        def lock_after_selection(adapter, dispatch):
            Location.objects.filter(pk=self.loc_line.pk).update(status='locked')
            return self.loc_line

        with patch.object(LocalWmsAdapter, '_pick_location', autospec=True, side_effect=lock_after_selection):
            result = mds.submit(d)
        self.assertEqual(result.status, DispatchStatus.FAILED)
        self.assertIn('已锁定', result.fail_reason)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 5)

    def test_one_dispatch_per_warehouse(self):
        """每条调度单只能挂一个仓 —— 这是"不做跨系统事务"的物理保证。"""
        self.stock_in(self.loc_line, 100)
        self.stock_in(self.loc_raw, 100)
        res = mds.create_issue_request(
            source_no="QA-WO-0002", material_code=self.MAT, qty=200,
            workshop=FLEXO)
        wh_ids = [d.warehouse_id for d in res["dispatches"]]
        self.assertEqual(len(wh_ids), len(set(wh_ids)),
                         "同一个仓不应出现两条单（否则是拆单逻辑写错了）")
        self.assertEqual(len(set(d.request_no for d in res["dispatches"])), 1,
                         "同一次申请的拆单要共用 request_no，否则看不出是一件事")

    def test_shortage_reported_not_silently_zero(self):
        """料不够时要报缺数量，不能静默少给。

        静默少给的后果：报工照常、工单照常，等到要做的时候发现料没了，
        而系统里一切正常 —— 这是最难查的一类问题。
        """
        self.stock_in(self.loc_line, 50)
        res = mds.create_issue_request(
            source_no="QA-WO-0003", material_code=self.MAT, qty=200,
            workshop=FLEXO)
        self.assertEqual(float(res["shortage"]), 150.0,
                         "应报出缺 150")

    def test_issue_excludes_finished_warehouse(self):
        """领料不能从成品仓出（成品是卖出去的，不是领走的）。"""
        self.stock_in(self.loc_finished, 500)   # 成品仓里有货
        res = mds.create_issue_request(
            source_no="QA-WO-0004", material_code=self.MAT, qty=10,
            workshop=FLEXO, biz_type=BizType.ISSUE)
        whs = {d.warehouse_id for d in res["dispatches"]}
        self.assertNotIn(self.wh_finished.pk, whs,
                         "领料不应把成品仓当库存源")


class LocalExecuteTests(DispatchFixture):
    """本地仓：提交即执行（同一事务里扣减 + 记流水）。"""

    def test_work_order_and_dispatch_issue_cannot_overlap(self):
        from common.tests import make_work_order
        from mes.models import DispatchList
        self.stock_in(self.loc_line, 100)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='50')
        step = DispatchList.objects.create(dispatch_no='QA-CROSS-STEP', work_order=wo, workshop=FLEXO, plan_qty=10)
        def make_dispatch(number, source_type, source_no):
            return MaterialDispatch.objects.create(dispatch_no=number, biz_type='issue', direction='out',
                source_type=source_type, source_no=source_no, warehouse=self.wh_line,
                material_code=self.MAT, qty=2, unit='kg')
        first = make_dispatch('QA-CROSS-WO', SourceType.WORK_ORDER, wo.wo_no)
        mds.submit(first)
        second = make_dispatch('QA-CROSS-DISP', SourceType.DISPATCH, step.dispatch_no)
        with self.assertRaisesRegex(mds.DispatchError, '工单级调度领料'):
            mds.submit(second)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 98)

    def test_dispatch_issue_blocks_work_order_issue(self):
        from common.tests import make_work_order
        from mes.models import DispatchList
        self.stock_in(self.loc_line, 100)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='50')
        step = DispatchList.objects.create(dispatch_no='QA-REVERSE-STEP', work_order=wo, workshop=FLEXO, plan_qty=10)
        first = MaterialDispatch.objects.create(dispatch_no='QA-REVERSE-DISP', biz_type='issue', direction='out',
            source_type=SourceType.DISPATCH, source_no=step.dispatch_no, warehouse=self.wh_line,
            material_code=self.MAT, qty=2, unit='kg')
        mds.submit(first)
        second = MaterialDispatch.objects.create(dispatch_no='QA-REVERSE-WO', biz_type='issue', direction='out',
            source_type=SourceType.WORK_ORDER, source_no=wo.wo_no, warehouse=self.wh_line,
            material_code=self.MAT, qty=2, unit='kg')
        with self.assertRaisesRegex(mds.DispatchError, '派工级调度领料'):
            mds.submit(second)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 98)

    def test_manual_issue_blocks_existing_work_order_issue(self):
        from common.tests import make_work_order
        from mes.models import DispatchList
        from mds.models import MaterialIssue, MaterialIssueLine
        self.stock_in(self.loc_line, 100)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='50')
        step = DispatchList.objects.create(dispatch_no='QA-MANUAL-STEP', work_order=wo, workshop=FLEXO, plan_qty=10)
        dispatch = MaterialDispatch.objects.create(dispatch_no='QA-MANUAL-WO', biz_type='issue', direction='out',
            source_type=SourceType.WORK_ORDER, source_no=wo.wo_no, warehouse=self.wh_line,
            material_code=self.MAT, qty=2, unit='kg')
        mds.submit(dispatch)
        issue = MaterialIssue.objects.create(issue_no='QA-MANUAL-ISSUE', dispatch_no=step.dispatch_no,
            work_order_no=wo.wo_no, workshop=FLEXO, plan_qty=10)
        MaterialIssueLine.objects.create(issue=issue, material_code=self.MAT, need_qty=2, unit='kg')
        with self.assertRaisesRegex(ValueError, '工单级调度领料'):
            mds.issue_stock(issue)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 98)

    def test_submit_executes_and_deducts(self):
        self.stock_in(self.loc_line, 100)
        res = mds.create_issue_request(
            source_no="QA-WO-0010", material_code=self.MAT, qty=30,
            workshop=FLEXO)
        d = mds.submit(res["dispatches"][0])

        self.assertEqual(d.status, DispatchStatus.DONE)
        self.assertEqual(float(d.executed_qty), 30.0)

        left = Inventory.objects.get(material_code=self.MAT,
                                     location=self.loc_line)
        self.assertEqual(float(left.quantity), 70.0, "库存应扣减 30")

        from wms.models import StockMovement
        mv = StockMovement.objects.filter(
            ref_type="material_dispatch", ref_no=d.dispatch_no)
        self.assertEqual(mv.count(), 1, "必须留一条流水（账实可追溯的铁律）")
        self.assertEqual(float(mv.first().quantity), 30.0)

    def test_work_order_issue_rejects_existing_step_backflush(self):
        from common.tests import make_work_order
        from mes.models import DispatchList
        from wms.models import StockMovement
        self.stock_in(self.loc_line, 100)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        step = DispatchList.objects.create(dispatch_no="QA-WO-CONFLICT-STEP", work_order=wo, workshop=FLEXO, plan_qty=10)
        StockMovement.objects.create(movement_no="QA-WO-CONFLICT-MV", mtype="outbound", material_code=self.MAT, location=self.loc_line, quantity=1, unit="kg", workshop=FLEXO, ref_type="dispatch_step", ref_no=step.dispatch_no)
        item = MaterialDispatch.objects.create(dispatch_no="QA-WO-CONFLICT-MDS", biz_type="issue", direction="out", source_type="work_order", source_no=wo.wo_no, warehouse=self.wh_line, material_code=self.MAT, qty=2, unit="kg")
        with self.assertRaisesRegex(mds.DispatchError, "已发生工序倒扣"):
            mds.submit(item)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 100)

    def test_submit_twice_rejected(self):
        """已结束的单不能重复提交 —— 否则库存会被扣两次。"""
        self.stock_in(self.loc_line, 100)
        d = mds.create_issue_request(
            source_no="QA-WO-0011", material_code=self.MAT, qty=10,
            workshop=FLEXO)["dispatches"][0]
        mds.submit(d)
        with self.assertRaises(mds.DispatchError):
            mds.submit(d)

    def test_stale_object_cannot_submit_twice(self):
        self.stock_in(self.loc_line, 100)
        d = mds.create_issue_request(source_no="QA-WO-STALE", material_code=self.MAT,
                                     qty=10, workshop=FLEXO)["dispatches"][0]
        stale = MaterialDispatch.objects.select_related('warehouse').get(pk=d.pk)
        mds.submit(d)
        with self.assertRaises(mds.DispatchError):
            mds.submit(stale)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT,
                                               location=self.loc_line).quantity, 90)

    def test_cross_location_failure_rolls_back_earlier_deduction(self):
        from unittest.mock import patch
        from wms.services import outbound_across

        self.stock_in(self.loc_line, 4)
        self.stock_in(self.loc_raw, 3)
        original = wms_service.outbound
        calls = []

        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise ValueError('模拟第二库位失败')
            return original(*args, **kwargs)

        with patch.object(wms_service, 'outbound', side_effect=fail_second):
            with self.assertRaisesRegex(ValueError, '第二库位'):
                outbound_across(self.MAT, 7, ref_type='material_issue', ref_no='QA-ROLLBACK')
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 4)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_raw).quantity, 3)
        from wms.models import StockMovement
        self.assertFalse(StockMovement.objects.filter(ref_no='QA-ROLLBACK').exists())

    def test_cross_location_issue_excludes_locked_and_external_stock(self):
        from wms.services import outbound_across

        self.stock_in(self.loc_line, 3)
        locked = Location.objects.create(warehouse=self.wh_line, code='QA-LOCKED', status='locked')
        Inventory.objects.create(material_code=self.MAT, location=locked, quantity=100, unit='kg')
        Inventory.objects.create(material_code=self.MAT, location=self.loc_rack, quantity=100, unit='kg')
        _, gap = outbound_across(self.MAT, 5, workshop=FLEXO)
        self.assertEqual(gap, 2)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=locked).quantity, 100)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_rack).quantity, 100)

    def test_cross_location_does_not_add_unlike_units(self):
        from wms.services import outbound_across

        Inventory.objects.create(material_code=self.MAT, location=self.loc_line, quantity=4, unit='kg')
        Inventory.objects.create(material_code=self.MAT, location=self.loc_raw, quantity=3, unit='m')
        with self.assertRaisesRegex(ValueError, '单位'):
            outbound_across(self.MAT, 5, workshop=FLEXO, unit='kg')
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_line).quantity, 4)
        self.assertEqual(Inventory.objects.get(material_code=self.MAT, location=self.loc_raw).quantity, 3)

    def test_external_submitted_dispatch_cannot_be_sent_again(self):
        from unittest.mock import Mock, patch
        adapter = Mock()
        adapter.submit.return_value = 'EXT-1'
        d = MaterialDispatch.objects.create(dispatch_no='QA-EXT-REPEAT',
            biz_type=BizType.ISSUE, direction='out', source_type=SourceType.MANUAL,
            warehouse=self.wh_rack, material_code=self.MAT, qty=10,
            status=DispatchStatus.PENDING)
        stale = MaterialDispatch.objects.select_related('warehouse').get(pk=d.pk)
        with patch('mds.services.get_adapter', return_value=adapter):
            mds.submit(d)
            with self.assertRaisesRegex(mds.DispatchError, '已提交'):
                mds.submit(stale)
        self.assertEqual(adapter.submit.call_count, 1)

    def test_submit_capability_follows_server_state(self):
        from mds.serializers import MaterialDispatchSerializer
        d = MaterialDispatch.objects.create(dispatch_no='QA-SUBMIT-CAPABILITY',
            biz_type=BizType.ISSUE, direction='out', source_type=SourceType.MANUAL,
            warehouse=self.wh_rack, material_code=self.MAT, qty=10,
            status=DispatchStatus.PENDING)
        self.assertTrue(MaterialDispatchSerializer(d).data['can_submit'])
        for status in (DispatchStatus.SUBMITTED, DispatchStatus.EXECUTING,
                       DispatchStatus.DONE, DispatchStatus.FAILED, DispatchStatus.CANCELLED):
            d.status = status
            self.assertFalse(MaterialDispatchSerializer(d).data['can_submit'], status)

    def test_external_receipt_arriving_during_send_is_not_overwritten(self):
        from unittest.mock import Mock, patch
        d = MaterialDispatch.objects.create(dispatch_no='QA-EXT-EARLY-RECEIPT',
            biz_type=BizType.ISSUE, direction='out', source_type=SourceType.MANUAL,
            warehouse=self.wh_rack, material_code=self.MAT, qty=10,
            status=DispatchStatus.PENDING)
        adapter = Mock()

        def early_receipt(sent):
            mds.apply_receipt(sent, 4, 'EXT-2')
            return 'EXT-2'

        adapter.submit.side_effect = early_receipt
        with patch('mds.services.get_adapter', return_value=adapter):
            result = mds.submit(d)
        self.assertEqual(result.status, DispatchStatus.DONE)
        self.assertEqual(result.executed_qty, 4)
        self.assertEqual(result.wms_doc_no, 'EXT-2')

    def test_external_timeout_stays_unconfirmed_and_not_resent(self):
        from unittest.mock import Mock, patch
        d = MaterialDispatch.objects.create(dispatch_no='QA-EXT-TIMEOUT',
            biz_type=BizType.ISSUE, direction='out', source_type=SourceType.MANUAL,
            warehouse=self.wh_rack, material_code=self.MAT, qty=10,
            status=DispatchStatus.PENDING)
        adapter = Mock()
        adapter.submit.side_effect = TimeoutError('timeout')
        with patch('mds.services.get_adapter', return_value=adapter):
            result = mds.submit(d)
            self.assertEqual(result.status, DispatchStatus.SUBMITTED)
            self.assertIn('未确认', result.fail_reason)
            with self.assertRaises(mds.DispatchError):
                mds.submit(d)
        self.assertEqual(adapter.submit.call_count, 1)
        result = mds.apply_receipt(result, 4, 'EXT-3')
        self.assertEqual(result.status, DispatchStatus.DONE)
        self.assertEqual(result.fail_reason, '')


class ExternalReceiptTests(DispatchFixture):
    def setUp(self):
        self.dispatch = MaterialDispatch.objects.create(
            dispatch_no='QA-EXTERNAL-RECEIPT', biz_type=BizType.ISSUE,
            direction='out', source_type=SourceType.DISPATCH, source_no='QA-DISPATCH',
            warehouse=self.wh_rack, material_code=self.MAT, qty=10,
            status=DispatchStatus.SUBMITTED, wms_doc_no='EXT-1')

    def test_partial_receipt_can_be_replayed_but_not_changed(self):
        stale = MaterialDispatch.objects.get(pk=self.dispatch.pk)
        result = mds.apply_receipt(self.dispatch, 4, 'EXT-1')
        self.assertEqual(result.executed_qty, 4)
        self.assertEqual(result.status, DispatchStatus.DONE)
        self.assertEqual(mds.apply_receipt(stale, 4, 'EXT-1').executed_qty, 4)
        with self.assertRaisesRegex(mds.DispatchError, '不一致'):
            mds.apply_receipt(stale, 5, 'EXT-1')
        self.dispatch.refresh_from_db()
        self.assertEqual(self.dispatch.executed_qty, 4)

    def test_invalid_quantity_and_pending_are_rejected(self):
        for qty in (-1, 11, Decimal('NaN')):
            with self.assertRaises(mds.DispatchError):
                mds.apply_receipt(self.dispatch, qty)
        self.dispatch.status = DispatchStatus.PENDING
        self.dispatch.save(update_fields=['status'])
        with self.assertRaisesRegex(mds.DispatchError, '尚未提交'):
            mds.apply_receipt(self.dispatch, 1)
        self.dispatch.refresh_from_db()
        self.assertEqual(self.dispatch.executed_qty, 0)

    def test_local_warehouse_cannot_receive_external_receipt(self):
        self.dispatch.warehouse = self.wh_line
        self.dispatch.save(update_fields=['warehouse'])
        with self.assertRaisesRegex(mds.DispatchError, '本地仓'):
            mds.apply_receipt(self.dispatch, 1)

    def test_receipt_api_rejects_conflict_and_preserves_actual_quantity(self):
        from common.tests import make_user

        user = make_user('qa_receipt_operator')
        user.is_superuser = True
        user.save(update_fields=['is_superuser'])
        self.client.force_login(user)
        url = f'/api/v1/mds/dispatches/{self.dispatch.pk}/receipt/'
        first = self.client.post(url, {'executed_qty': '4', 'wms_doc_no': 'EXT-1'},
                                 content_type='application/json')
        self.assertEqual(first.status_code, 200, first.content)
        second = self.client.post(url, {'executed_qty': '5', 'wms_doc_no': 'EXT-1'},
                                  content_type='application/json')
        self.assertEqual(second.status_code, 400, second.content)
        self.assertIn('不一致', str(second.json()))
        self.dispatch.refresh_from_db()
        self.assertEqual(self.dispatch.executed_qty, 4)


class ZonePickingTests(TestCase):
    """按库区选执行库位 —— 2026-10-18 那个"账上有货却报缺料"的缺陷。

    缺陷原状：执行时恒取 `warehouse.locations.order_by("code").first()`，
    与"哪个区有货"无关。所以油墨在 A-02、胶水在 A-03 时，
    领它们都会去 A-01 找 → StockShortage:「@A-01 可用 0」。
    **它的表现是"缺料"，一线会去补料/催采购，没人会想到系统扣错了库位。**
    """

    MAT = "M-INK-QA"

    @classmethod
    def setUpTestData(cls):
        cls.wh = Warehouse.objects.create(
            code="QA-WH-ZONE", name="QA 分区原料仓", wtype="raw", workshop="",
            stock_owner=StockOwner.LOCAL)
        # 故意让"编码最小的库位"里**没有**该物料 —— 这正是原缺陷的触发条件
        cls.loc_a1 = Location.objects.create(
            warehouse=cls.wh, code="A-01", zone="A")
        cls.loc_a2 = Location.objects.create(
            warehouse=cls.wh, code="A-02", zone="A")
        cls.loc_b1 = Location.objects.create(
            warehouse=cls.wh, code="B-01", zone="B")
        # 油墨放 A-02；A-01 放别的料（模拟"第一个库位没这种料"）
        wms_service.inbound(cls.MAT, cls.loc_a2, Decimal("85"),
                            batch_no="QB1", workshop="")
        wms_service.inbound("M-OTHER-QA", cls.loc_a1, Decimal("50"),
                            batch_no="QB2", workshop="")

    def _dispatch(self, zone, qty="5", material=None):
        from mds.models import BizType, DispatchDirection, DispatchStatus
        from mds.models import MaterialDispatch as MD

        return MD.objects.create(
            dispatch_no=MD.next_no(), biz_type=BizType.ISSUE,
            direction=DispatchDirection.OUTBOUND, source_no="QA-ZONE-1",
            warehouse=self.wh, zone=zone,
            material_code=material or self.MAT, qty=Decimal(str(qty)),
            workshop="", status=DispatchStatus.PENDING)

    def test_submit_deducts_from_the_zone_location(self):
        """① 正常按区扣：zone=A-02 的物料在 A-02 → 扣 A-02，不动 A-01。

        断言看 **StockMovement.location**，不看返回值 ——
        原来的 bug 返回值也"成功"，错的是扣哪个库位。
        """
        from wms.models import StockMovement

        d = self._dispatch(zone="A")
        mds.submit(d)

        d.refresh_from_db()
        # 失败时把 fail_reason 带进断言消息 —— 否则只看到 'failed' != 'done'，
        # 还得再跑一次才知道为什么（这条是给下一个调它的人省时间）
        self.assertEqual(d.status, DispatchStatus.DONE, d.fail_reason)
        mv = StockMovement.objects.get(ref_type="material_dispatch",
                                       ref_no=d.dispatch_no)
        # A 区的库位有两个（A-01/A-02），A-01 没有该物料 —— 必须落在 A-02
        self.assertEqual(mv.location_id, self.loc_a2.pk,
                         "必须扣有货的那个库位，不能按编码取第一个")
        self.assertEqual(
            float(Inventory.objects.get(material_code=self.MAT,
                                        location=self.loc_a2).quantity), 80.0)
        self.assertFalse(Inventory.objects.filter(
            material_code=self.MAT, location=self.loc_a1).exists(),
            "A-01 本来就没有该物料，不该凭空出现或被扣")

    def test_empty_zone_falls_back_with_warning(self):
        """② zone 为空（历史单据）→ 降级取第一个库位，且**必须留 warning**。

        降级是兼容路径，不是正常路径：要能在日志里查出来，
        否则"为什么这单扣到了 A-01"永远没人说得清。
        """
        d = self._dispatch(zone="")
        with self.assertLogs("mds.adapters", level="WARNING") as logs:
            mds.submit(d)
        self.assertTrue(any("未指定库区" in line for line in logs.output),
                        f"必须记 warning，实际日志：{logs.output}")

    def test_material_missing_in_zone_raises(self):
        """③ 区内没有该物料 → 必须报错，**绝不静默退回第一个库位**。

        退回就等于重新制造原 bug，而且这次是"静默扣错"—— 比报错危险得多。
        """
        from mds.adapters import WmsError

        # 油墨只在 A 区；指定 B 区 → B-01 有库位但没有油墨
        d = self._dispatch(zone="B")
        # ⚠ 走 mds.submit()（用户真实路径）：它把 WmsError 转成 FAILED + fail_reason，
        # 不往上抛 —— 这是既有设计（一条单失败不该让同批其他单一起回滚）。
        # 所以这里断言状态与原因，而不是 assertRaises。
        d = mds.submit(d)
        self.assertEqual(d.status, DispatchStatus.FAILED)
        self.assertIn("库区 B 下没有物料", d.fail_reason)
        # 关键：库存一动没动（失败不能留下半扣的账）
        self.assertEqual(
            float(Inventory.objects.get(material_code=self.MAT,
                                        location=self.loc_a2).quantity), 85.0)

    def test_zone_without_any_location_raises(self):
        """④ 指定的库区在这个仓里根本不存在 → 报错，别默默取别的区。"""
        from mds.adapters import WmsError

        d = self._dispatch(zone="不存在的区")
        d = mds.submit(d)
        self.assertEqual(d.status, DispatchStatus.FAILED)
        self.assertIn("没有库区为", d.fail_reason)

    def test_create_issue_request_carries_zone(self):
        """⑤ 建单时 zone 必须从 StockLine 带过来（断点就在这一跳）。"""
        res = mds.create_issue_request(
            source_no="QA-ZONE-2", material_code=self.MAT, qty=5, workshop="")
        d = res["dispatches"][0]
        self.assertEqual(d.zone, "A",
                         "可用量是按(仓,区)聚合的，建单不带上区就丢了")


class ExternalWarehouseGuardTests(DispatchFixture):
    """外部仓的护栏：查不通要如实报，写不进要拦住。"""

    def test_mes_cannot_write_external_warehouse(self):
        """owner=external 的仓，wms_service 必须拒绝写入。

        这条是整个解耦的最后一道栅栏。没有它，两套库存真值会互相覆盖，
        而且**不会报错**——只会慢慢错开，等对账时已经无从判定谁对。
        """
        with self.assertRaises(ValueError) as ctx:
            wms_service.outbound(self.MAT, self.loc_rack, Decimal("1"))
        self.assertIn("外部 WMS", str(ctx.exception))

        with self.assertRaises(ValueError):
            wms_service.inbound(self.MAT, self.loc_rack, Decimal("1"))

    def test_external_query_reports_unconfigured_not_zero(self):
        """没配对接时要报"拿不到"，不能返回 0 库存。

        "拿不到"和"没有"是两件事。混在一起，机台操作工看到 0 会以为仓库空了，
        白跑一趟或者误报缺料 —— 而实际上只是接口没配。
        """
        from mds.adapters import get_adapter

        adapter = get_adapter(self.wh_rack)
        with self.assertRaises(WmsNotConfigured):
            adapter.query_stock(self.MAT, [self.wh_rack.pk])

    def test_available_stock_collects_warning(self):
        """外部仓查不通时，可用量结果里要带 warning，不能默默少一行。"""
        self.stock_in(self.loc_line, 100)
        lines, warnings = mds.available_stock(self.MAT, workshop=FLEXO)
        self.assertTrue(any(d.warehouse_id == self.wh_line.pk for d in lines),
                        "本地线边仓的库存应被算出来")
        self.assertTrue(warnings, "外部仓未配置适配器时应给出 warning")


class SubmitShortageTests(TestCase):
    """提交调度单时库存不足，必须是 **400 + 人话**，不能是 500。

    为什么单独钉这条
    ----------------
    服务层扣库存不够时抛 `StockShortage`。这个异常此前只在 `om/views.py`
    的发货路径被接住，调度单提交这条路漏了 —— 于是同一个异常在两条路径上
    表现不同：一个 400「库存不足：可用 0，需 49.69」，一个 500
    「服务器内部错误，请联系管理员」。

    后者会让用户去联系管理员，而真实原因只是"这个料没库存"，
    是**用户自己就能处置**的（改数量 / 换批次 / 补料）。
    前端也做不到"提示用户改数量"，因为它只拿到一个 500。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        from common.tests import make_user

        sync_roles()
        u = make_user("qa_shortage")
        u.is_superuser = True
        u.save(update_fields=["is_superuser"])
        self.client.force_login(u)

    def test_submit_without_stock_returns_400(self):
        from decimal import Decimal

        from mds.models import MaterialDispatch
        from wms.models import Warehouse

        # 测试库里没有 seed 数据，必须自己建仓库（Warehouse.warehouse 是 NOT NULL）
        wh, _ = Warehouse.objects.get_or_create(
            code="WH-QA-SHORT", defaults={"name": "QA 缺料仓", "wtype": "raw"})
        d = MaterialDispatch.objects.create(
            dispatch_no="MD-QA-SHORT-1",
            request_no="LA-QA-SHORT-1",
            biz_type="issue", direction="out",
            source_type="work_order", source_no="WO-QA-NOSTOCK",
            workshop="bag", warehouse=wh,
            material_code="RM-NOT-EXIST-QA", material_name="无库存物料",
            unit="piece", qty=Decimal("10.00"),
            status="pending")

        r = self.client.post(f"/api/v1/mds/dispatches/{d.pk}/submit/")
        body = r.content[:400]

        # 真实契约（实测得来，不是推断）：
        #   本地仓提交时适配层会把"库存不足"吞成 status=failed + fail_reason，
        #   HTTP 仍是 200；如果哪天改成抛异常，那就必须是 400 + 人话。
        # 两种都可接受，**唯一不可接受的是 5xx** —— 那会让用户去"联系管理员"，
        # 而真实原因只是这个料没库存，是用户自己就能处置的。
        self.assertLess(r.status_code, 500,
                        f"库存不足不该变成 5xx（用户会以为要联系管理员）：{body}")
        self.assertIn(r.status_code, (200, 400), f"意外状态码：{body}")

        if r.status_code == 200:
            d.refresh_from_db()
            self.assertEqual(d.status, "failed",
                             "库存不足必须落成 failed，不能停在 submitted/executing")
            self.assertTrue((d.fail_reason or "").strip(),
                            "失败必须留下可读原因，否则前端只能显示一个空错误")
        else:
            self.assertTrue(r.json().get("detail", "").strip(),
                            "400 必须带可读原因")


class MaterialIssueTests(WorldMixin, TestCase):
    """生产投料单（material issue note）—— 2026-10-27。

    钉四件事，每件都是"算错不会报错"的类型：
      ① 应投量按 **BOM × 工序 × 计划量** 算，且**单位折算**（根行 1 万个 vs 报工按个）；
      ② 一行绑一道工序 —— 这是"按工序扣料"的落地点；
      ③ 领料只扣**未领部分**，重复领不重复扣；库存不足的行不阻断整单；
      ④ 已领过料的派工单不再倒扣（同一批料只扣一次）。
    """

    def setUp(self):
        from mdm.models import (Bom, BomHeader, BomStatus, Operation,
                                ProcessRoute)
        from mdm.models import Machine
        from mes.models import DispatchList
        from common.tests import make_work_order

        self.raw = Warehouse.objects.create(code="QA-TL-RAW", name="QA 原料仓",
                                            wtype="raw")
        self.loc = Location.objects.create(warehouse=self.raw, code="TL-R01")
        Inventory.objects.create(material_code="QA-TL-MAT", location=self.loc,
                                 quantity=Decimal("1000"), unit="kg")
        Inventory.objects.create(material_code="QA-TL-INK", location=self.loc,
                                 quantity=Decimal("500"), unit="kg")

        self.bag = Operation.objects.get(code="BAG")
        self.print_op = Operation.objects.get(code="PRINT")
        route = ProcessRoute.objects.create(
            code="QA-TL-R", name="QA 投料路线", product=self.p_flexo)
        self.step = route.steps.create(seq=1, name="制袋", workshop=BAG,
                                       output_mode="none", operation=self.bag)

        # BOM 根行「1 万个」，报工按「个」—— 单位折算就在这里被考
        root = Bom.objects.create(product=self.p_flexo, quantity=Decimal("1"),
                                  unit="万个")
        Bom.objects.create(product=self.p_flexo, parent=root,
                           material_code="QA-TL-MAT", material_name="测试料",
                           quantity=Decimal("2"), unit="kg",
                           operation=self.bag)
        Bom.objects.create(product=self.p_flexo, parent=root,
                           material_code="QA-TL-INK", material_name="测试油墨",
                           quantity=Decimal("5"), unit="kg",
                           operation=self.print_op)
        # 存量 BOM 是 save() 兜底建出来的 draft 单 → 投料前必须已审核
        header = BomHeader.objects.get(product=self.p_flexo)
        header.status = BomStatus.AUDITED
        header.is_default = True
        header.save(update_fields=["status", "is_default"])

        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="10000",
                                  with_dispatch=False)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.d = DispatchList.objects.create(
            dispatch_no="QA-TL-BAG", work_order=self.wo, step=self.step,
            workshop=BAG,
            machine=Machine.objects.get_or_create(
                code=f"QA-M-{BAG}",
                defaults={"name": "QA 制袋机台", "workshop": BAG})[0],
            plan_qty=Decimal("10000"))

    def _stock(self, code):
        row = Inventory.objects.filter(material_code=code).first()
        return float(row.quantity) if row else 0.0

    def test_lines_are_grouped_by_operation_and_converted(self):
        """应投量 = 净用量 × 计划量 / 根行数量，且单位折算正确。

        计划 10000 个 = 1 万个；根行是「1 万个」→ ratio = 1。
        所以「每 1 万个用 2 kg」→ 应投 2 kg（不是 20000 kg）。
        单位没折算的话这里会是 20000，而**不报错**。
        """
        from mds.models import MaterialIssue

        issue, created = mds.generate_issue_for_dispatch(self.d, actor="qa")
        self.assertTrue(created)
        lines = list(issue.lines.all())
        self.assertEqual(len(lines), 1, lines)
        by_mat = {l.material_code: l for l in lines}
        self.assertEqual(float(by_mat["QA-TL-MAT"].need_qty), 2.0)
        # 一行一道工序
        self.assertEqual(by_mat["QA-TL-MAT"].operation_id, self.bag.pk)
        self.assertNotIn("QA-TL-INK", by_mat)
        # 幂等
        again, created2 = mds.generate_issue_for_dispatch(self.d, actor="qa")
        self.assertFalse(created2, "重复生成建了第二张投料单")
        self.assertEqual(again.pk, issue.pk)

    def test_issue_pending_indicator_does_not_sum_different_materials(self):
        from common.tests import make_user
        from dashboard.roles import sync_roles
        from mds.models import MaterialIssueLine
        sync_roles()
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor="qa")
        MaterialIssueLine.objects.create(issue=issue, operation=self.bag,
            material_code="QA-OVER", unit="米", need_qty=1, issued_qty=4)
        self.client.force_login(make_user("qa_pending_lines", role="生产主管"))
        url = f"/api/v1/mds/issues/{issue.pk}/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertLess(Decimal(response.json()["pending_qty"]), 0)
        self.assertTrue(response.json()["has_pending_lines"])
        listing = self.client.get("/api/v1/mds/issues/").json()["results"]
        self.assertTrue(next(row for row in listing if row["id"] == issue.pk)["has_pending_lines"])
        from django.db.models import F
        issue.lines.update(issued_qty=F("need_qty"))
        self.assertFalse(self.client.get(url).json()["has_pending_lines"])

    def test_issue_endpoints_respect_workshop_scope(self):
        from common.tests import make_user
        from dashboard.roles import sync_roles
        from mds.models import MaterialIssue
        sync_roles()
        other = MaterialIssue.objects.create(issue_no="QA-TL-OTHER", dispatch_no=self.d.dispatch_no,
            work_order_no=self.wo.wo_no, workshop=BAG, plan_qty=1)
        self.client.force_login(make_user("qa_tl_scope", role="车间主任", workshops=[FLEXO]))
        listing = self.client.get("/api/v1/mds/issues/")
        self.assertEqual(listing.status_code, 200, listing.content[:300])
        self.assertNotIn(other.issue_no, [item["issue_no"] for item in listing.json()["results"]])
        self.assertEqual(self.client.get(f"/api/v1/mds/issues/{other.pk}/").status_code, 404)
        self.assertEqual(self.client.post("/api/v1/mds/issues/generate/",
            {"dispatch_no": self.d.dispatch_no}, content_type="application/json").status_code, 404)

    def test_missing_issue_has_recovery_action_until_generated(self):
        from common.tests import make_user
        from dashboard.roles import sync_roles
        sync_roles()
        self.d.status = "running"
        self.d.save(update_fields=["status"])
        self.client.force_login(make_user("qa_issue_retry", role="生产主管"))
        url = f"/api/v1/mes/dispatches/{self.d.pk}/"
        self.assertTrue(self.client.get(url).json()["can_generate_issue"])
        r = self.client.post("/api/v1/mds/issues/generate/",
            {"dispatch_no": self.d.dispatch_no}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertTrue(r.json()["created"])
        self.assertFalse(self.client.get(url).json()["can_generate_issue"])

    def test_issue_generation_reads_latest_dispatch_quantity(self):
        from mes.models import DispatchList
        stale = DispatchList.objects.get(pk=self.d.pk)
        DispatchList.objects.filter(pk=self.d.pk).update(plan_qty=Decimal("5000"))
        issue, _ = mds.generate_issue_for_dispatch(stale, actor="qa")
        self.assertEqual(issue.plan_qty, Decimal("5000"))
        self.assertEqual(issue.lines.get().need_qty, Decimal("1"))

    def test_issue_deducts_stock_and_is_idempotent(self):
        self.assertEqual(self._stock("QA-TL-MAT"), 1000.0)
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor="qa")

        issue, rows, short = mds.issue_stock(issue, actor="qa")
        self.assertEqual(short, [], short)
        self.assertEqual(len(rows), 1)
        self.assertEqual(self._stock("QA-TL-MAT"), 998.0, "领料没扣库存")
        self.assertEqual(issue.status, "issued")

        # 再点一次不重复扣
        issue, rows2, _ = mds.issue_stock(issue, actor="qa")
        self.assertEqual(rows2, [])
        self.assertEqual(self._stock("QA-TL-MAT"), 998.0, "重复领料把库存扣了两遍")

    def test_legacy_cross_operation_issue_cannot_deduct(self):
        from mds.models import MaterialIssueLine
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor='qa')
        MaterialIssueLine.objects.create(issue=issue, operation=self.print_op,
            material_code='QA-TL-INK', unit='kg', need_qty=5)
        with self.assertRaisesRegex(ValueError, '不属于当前工序'):
            mds.issue_stock(issue, actor='qa')
        self.assertEqual(self._stock('QA-TL-MAT'), 1000)
        self.assertEqual(self._stock('QA-TL-INK'), 500)
        with self.assertRaisesRegex(ValueError, '已有投料单含'):
            mds.generate_issue_for_dispatch(self.d, actor='qa')

    def test_rebuild_corrects_unissued_legacy_issue(self):
        from mds.models import MaterialIssueLine
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor='qa')
        MaterialIssueLine.objects.create(issue=issue, operation=self.print_op,
            material_code='QA-TL-INK', unit='kg', need_qty=5)
        rebuilt = mds.rebuild_unissued_issue(issue, actor='qa')
        self.assertEqual(rebuilt.pk, issue.pk)
        self.assertEqual(list(rebuilt.lines.values_list('material_code', flat=True)), ['QA-TL-MAT'])
        mds.issue_stock(rebuilt, actor='qa')
        with self.assertRaisesRegex(ValueError, '仅未领料'):
            mds.rebuild_unissued_issue(rebuilt, actor='qa')

    def test_rebuild_failure_preserves_existing_lines(self):
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor='qa')
        before = list(issue.lines.values_list('id', 'material_code'))
        self.step.operation = self.print_op
        self.step.save(update_fields=['operation'])
        from mdm.models import Bom
        Bom.objects.filter(product=self.p_flexo, operation=self.print_op).delete()
        with self.assertRaisesRegex(ValueError, '没有归属当前工序'):
            mds.rebuild_unissued_issue(issue, actor='qa')
        self.assertEqual(list(issue.lines.values_list('id', 'material_code')), before)

    def test_short_stock_does_not_block_other_lines(self):
        """缺料的行跳过，其余行照常领 —— 现场就是这样。"""
        from mdm.models import Bom
        Bom.objects.create(product=self.p_flexo, parent=Bom.objects.get(product=self.p_flexo, parent__isnull=True),
                           material_code="QA-TL-INK", material_name="测试油墨", quantity=5, unit="kg", operation=self.bag)
        Inventory.objects.filter(material_code="QA-TL-INK").update(
            quantity=Decimal("0"))
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor="qa")
        issue, rows, short = mds.issue_stock(issue, actor="qa")
        self.assertEqual(len(rows), 1, rows)
        self.assertTrue(short, "库存不足却没报缺口")
        self.assertEqual(self._stock("QA-TL-MAT"), 998.0, "有货的行没领出来")
        self.assertEqual(issue.status, "confirmed", "没领完不该标已领料")

    def test_unaudited_default_bom_is_rejected(self):
        """默认 BOM 没审核 → 不许作为投料依据。

        否则会按一套没人审过的 BOM 领料，而账面看不出任何异常。
        """
        from mdm.models import BomHeader

        BomHeader.objects.filter(product=self.p_flexo).update(status="draft")
        with self.assertRaises(ValueError) as ctx:
            mds.generate_issue_for_dispatch(self.d, actor="qa")
        self.assertIn("还没审核", str(ctx.exception))

    def test_backflush_skips_after_material_issued(self):
        """已领过料的派工单，完工时不再倒扣 —— 同一批料只扣一次。"""
        from mes.handlers import receive_for_step

        issue, _ = mds.generate_issue_for_dispatch(self.d, actor="qa")
        mds.issue_stock(issue, actor="qa")
        before = self._stock("QA-TL-MAT")

        # 完工处理看的是派工单的 good_qty；这里不走完整报工，直接给量。
        # 不给的话 receive_for_step 第一步就返回「良品为 0」，
        # 而这句会把"已领料不倒扣"的判据整个跳过 —— 断言会假通过。
        from mes.models import DispatchList

        DispatchList.objects.filter(pk=self.d.pk).update(
            good_qty=Decimal("10000"), done_qty=Decimal("10000"))
        self.d.refresh_from_db()

        moves, err = receive_for_step(self.d, actor="qa")
        self.assertEqual(moves, [], "已领料还倒扣，同一批料扣了两遍")
        self.assertIn("已领过料", err)
        self.assertEqual(self._stock("QA-TL-MAT"), before)


class IssueAcrossLocationsTests(WorldMixin, TestCase):
    """领料/倒扣必须**跨库位扣**（2026-10-27 修）。

    实测踩到的：油墨 A-02 有 85、A-01 有 45.9，投料单要 109.08。
    原实现只取"库存最大的那一行"（85），不够就报"可用 85，需 109" ——
    而仓里其实有 130.9。表现是"明明有料却领不出来"，一线只会去催采购。
    """

    def setUp(self):
        from mdm.models import Bom, BomHeader, BomStatus, Operation, ProcessRoute
        from mdm.models import Machine
        from mes.models import DispatchList
        from common.tests import make_work_order

        self.raw = Warehouse.objects.create(code="QA-XL-RAW", name="QA 原料仓",
                                            wtype="raw")
        loc1 = Location.objects.create(warehouse=self.raw, code="XL-01")
        loc2 = Location.objects.create(warehouse=self.raw, code="XL-02")
        # 同一个料散在两个库位：小的先建，保证"按 quantity 降序"不会等价于按 id
        Inventory.objects.create(material_code="QA-XL-MAT", location=loc1,
                                 quantity=Decimal("45.9"), unit="kg")
        Inventory.objects.create(material_code="QA-XL-MAT", location=loc2,
                                 quantity=Decimal("85"), unit="kg")

        op = Operation.objects.get(code="BAG")
        route = ProcessRoute.objects.create(code="QA-XL-R", name="QA 跨库位路线",
                                            product=self.p_flexo)
        step = route.steps.create(seq=1, name="制袋", workshop=BAG,
                                  output_mode="none", operation=op)
        root = Bom.objects.create(product=self.p_flexo, quantity=Decimal("1"),
                                  unit="万个")
        Bom.objects.create(product=self.p_flexo, parent=root,
                           material_code="QA-XL-MAT", material_name="跨库位料",
                           quantity=Decimal("109.08"), unit="kg", operation=op)
        BomHeader.objects.filter(product=self.p_flexo).update(status=BomStatus.AUDITED,
                                                             is_default=True)
        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="10000",
                                  with_dispatch=False)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.d = DispatchList.objects.create(
            dispatch_no="QA-XL-BAG", work_order=self.wo, step=step, workshop=BAG,
            machine=Machine.objects.get_or_create(
                code=f"QA-M-{BAG}", defaults={"name": "QA 制袋机台",
                                              "workshop": BAG})[0],
            plan_qty=Decimal("10000"))

    def test_issue_across_locations(self):
        issue, _ = mds.generate_issue_for_dispatch(self.d, actor="qa")
        issue, rows, short = mds.issue_stock(issue, actor="qa")
        self.assertEqual(short, [], "跨库位后应该够领，不该报缺口")
        self.assertEqual(len(rows), 1)
        total = sum(float(i.quantity) for i in
                    Inventory.objects.filter(material_code="QA-XL-MAT"))
        self.assertAlmostEqual(total, 130.9 - 109.08, places=2,
                               msg="没跨库位扣：合计数不对")
        self.assertEqual(issue.status, "issued")

    def test_backflush_across_locations(self):
        """倒扣同样要跨库位 —— 否则报工那一刻会误报"库存只够 85"。"""
        from mes.handlers import receive_for_step
        from mes.models import DispatchList

        DispatchList.objects.filter(pk=self.d.pk).update(
            good_qty=Decimal("10000"), done_qty=Decimal("10000"))
        self.d.refresh_from_db()

        moves, err = receive_for_step(self.d, actor="qa")
        self.assertNotIn("差", err or "", err)
        total = sum(float(i.quantity) for i in
                    Inventory.objects.filter(material_code="QA-XL-MAT"))
        self.assertAlmostEqual(total, 130.9 - 109.08, places=2)
