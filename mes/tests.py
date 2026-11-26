"""MES 回归测试：工单状态机 / 报工数量校验 / 达标自动完工 / 完工自动入库。

状态机是 mes/models.py 里**唯一权威**的流转表（_TRANSITIONS）：
    not_started → running ⇄ paused → done
任何绕过它的流转都算缺陷，所以这里穷举合法与非法组合。

报工的三条业务规则：
    1. 数量不能为负
    2. 良品 + 报废 ≤ 报工数量
    3. 已完工工单不得再报工（必须 400，不是 500）

第 3 条是历史踩过的坑：以前 IllegalTransition 没被捕获，用户看到的是堆栈页。
"""

from decimal import Decimal

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from common.models import clear_setting_cache
from common.tests import (BAG, FLEXO, WorldMixin, make_work_order,
                          make_user)
from mes import qc_config
from mes.handlers import receive_for_work_order
from mes.models import (DispatchList, IllegalTransition, QualityRecord,
                        ReportRecord, WoStatus, WorkOrder)
from mes.services import WorkOrderService
from wms.models import Inventory, StockMovement


# ============================================================
# 1. 状态机：合法流转
# ============================================================
def qa_machine(workshop):
    """测试用机台：按车间 get_or_create。

    `DispatchList.claim()` 从 2026-10-19 起要求"必须有本车间的机台"，
    所以凡是直接 objects.create() 造派工单的用例都要给一台 ——
    否则报工（会自动 claim）会直接抛。按车间复用，不刷一堆机台。
    """
    from mdm.models import Machine

    machine, _ = Machine.objects.get_or_create(
        code=f"QA-M-{workshop}",
        defaults={"name": f"QA {workshop} 机台", "workshop": workshop})
    return machine
class StateMachineLegalTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")

    def test_initial_status_is_not_started(self):
        self.assertEqual(self.wo.status, WoStatus.NOT_STARTED)
        self.assertIsNone(self.wo.actual_start)
        self.assertIsNone(self.wo.actual_end)

    def test_release_sets_running_and_actual_start(self):
        self.wo.release()
        self.wo.save()
        self.assertEqual(self.wo.status, WoStatus.RUNNING)
        self.assertIsNotNone(self.wo.actual_start)

    def test_pause_then_resume(self):
        self.wo.release(); self.wo.save()
        self.wo.pause("等料")
        self.assertEqual(self.wo.status, WoStatus.PAUSED)
        self.assertIn("等料", self.wo.remark)
        self.wo.resume()
        self.assertEqual(self.wo.status, WoStatus.RUNNING)

    def test_pause_without_reason_does_not_append_remark(self):
        self.wo.release(); self.wo.save()
        before = self.wo.remark
        self.wo.pause()
        self.assertEqual(self.wo.remark, before)

    def test_finish_from_running(self):
        self.wo.release(); self.wo.save()
        self.wo.finish(); self.wo.save()
        self.assertEqual(self.wo.status, WoStatus.DONE)
        self.assertIsNotNone(self.wo.actual_end)

    def test_finish_from_paused(self):
        self.wo.release(); self.wo.save()
        self.wo.pause(); self.wo.save()
        self.wo.finish(); self.wo.save()
        self.assertEqual(self.wo.status, WoStatus.DONE)


# ============================================================
# 2. 状态机：非法流转必须抛 IllegalTransition
# ============================================================
class StateMachineIllegalTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")

    def test_cannot_pause_before_start(self):
        with self.assertRaises(IllegalTransition):
            self.wo.pause()

    def test_cannot_resume_before_start(self):
        with self.assertRaises(IllegalTransition):
            self.wo.resume()

    def test_cannot_finish_before_start(self):
        """not_started 不能直接完工 —— 必须先开工，否则工时统计失真。"""
        with self.assertRaises(IllegalTransition):
            self.wo.finish()

    def test_cannot_double_release(self):
        self.wo.release()
        with self.assertRaises(IllegalTransition):
            self.wo.release()

    def test_cannot_finish_twice(self):
        self.wo.release(); self.wo.save()
        self.wo.finish(); self.wo.save()
        with self.assertRaises(IllegalTransition):
            self.wo.finish()

    def test_cannot_pause_after_done(self):
        self.wo.release(); self.wo.save()
        self.wo.finish(); self.wo.save()
        with self.assertRaises(IllegalTransition):
            self.wo.pause()

    def test_cannot_resume_after_done(self):
        self.wo.release(); self.wo.save()
        self.wo.finish(); self.wo.save()
        with self.assertRaises(IllegalTransition):
            self.wo.resume()

    def test_illegal_transition_does_not_mutate_object(self):
        """非法流转必须"先校验后改状态"，异常后对象状态不能被改坏。"""
        before = self.wo.status
        with self.assertRaises(IllegalTransition):
            self.wo.finish()
        self.assertEqual(self.wo.status, before)


# ============================================================
# 3. 报工数量校验（模型层）
# ============================================================
class ReportValidationTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")

    def test_negative_qty_rejected(self):
        with self.assertRaises(ValueError):
            self.wo.report(qty=-1)
        self.assertEqual(float(self.wo.finished_qty), 0.0)

    def test_negative_good_rejected(self):
        with self.assertRaises(ValueError):
            self.wo.report(qty=10, good=-1)

    def test_negative_scrap_rejected(self):
        with self.assertRaises(ValueError):
            self.wo.report(qty=10, good=10, scrap=-1)

    def test_good_plus_scrap_greater_than_qty_rejected(self):
        with self.assertRaises(ValueError):
            self.wo.report(qty=10, good=8, scrap=5)

    def test_good_plus_scrap_equal_to_qty_allowed(self):
        self.wo.report(qty=10, good=8, scrap=2)
        self.assertEqual(float(self.wo.good_qty), 8.0)
        self.assertEqual(float(self.wo.scrap_qty), 2.0)
        self.assertEqual(float(self.wo.finished_qty), 10.0)

    def test_good_none_means_all_good(self):
        self.wo.report(qty=10)
        self.assertEqual(float(self.wo.good_qty), 10.0)
        self.assertEqual(float(self.wo.scrap_qty), 0.0)

    def test_all_scrap_allowed(self):
        self.wo.report(qty=10, good=0, scrap=10)
        self.assertEqual(float(self.wo.good_qty), 0.0)
        self.assertEqual(float(self.wo.scrap_qty), 10.0)


# ============================================================
# 4. 报工累计 / 派生指标 / 达标自动完工
# ============================================================
class ReportAccumulationTests(WorldMixin, TestCase):
    def test_reports_accumulate_across_calls(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        wo.report(qty=30, good=28, scrap=2)
        wo.report(qty=20, good=20)
        self.assertEqual(float(wo.finished_qty), 50.0)
        self.assertEqual(float(wo.good_qty), 48.0)
        self.assertEqual(float(wo.scrap_qty), 2.0)
        self.assertEqual(wo.status, WoStatus.RUNNING)

    def test_first_report_auto_releases(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        wo.report(qty=10)
        self.assertEqual(wo.status, WoStatus.RUNNING,
                         "首次报工应自动开工（not_started -> running）")

    def test_reaching_plan_qty_auto_finishes(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        wo.report(qty=20)
        self.assertEqual(wo.status, WoStatus.RUNNING)
        wo.report(qty=30)
        self.assertEqual(wo.status, WoStatus.DONE, "报工达标应自动完工")

    def test_exceeding_plan_qty_also_finishes(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        wo.report(qty=60)
        self.assertEqual(wo.status, WoStatus.DONE)

    def test_partial_report_does_not_finish(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        wo.report(qty=99.99)
        self.assertEqual(wo.status, WoStatus.RUNNING)

    def test_derived_metrics(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        wo.report(qty=40, good=38, scrap=2)
        self.assertEqual(wo.progress_pct, 40.0)
        self.assertEqual(wo.good_rate, 95.0)
        self.assertEqual(wo.achievement_rate, 38.0)
        self.assertEqual(wo.remaining_qty, 60.0)

    def test_derived_metrics_on_empty_workorder(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        self.assertEqual(wo.progress_pct, 0)
        self.assertEqual(wo.good_rate, 0)
        self.assertEqual(wo.achievement_rate, 0)
        self.assertEqual(wo.remaining_qty, 100.0)

    def test_remaining_qty_never_negative(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.report(qty=15)
        self.assertEqual(wo.remaining_qty, 0.0)


# ============================================================
# 5. 服务层 WorkOrderService：流水落库 + 完工触发入库
# ============================================================
class WorkOrderServiceTests(WorldMixin, TestCase):
    def test_report_creates_report_record(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        WorkOrderService.report_progress(
            wo.pk, qty=30, good=28, scrap=2, operator="工人甲",
            seq=1, step_name="印刷", remark="首件合格", actor="zhuguan")
        rec = ReportRecord.objects.get(work_order=wo)
        self.assertEqual(float(rec.qty), 30.0)
        self.assertEqual(float(rec.good_qty), 28.0)
        self.assertEqual(float(rec.scrap_qty), 2.0)
        self.assertEqual(rec.operator, "工人甲")
        self.assertEqual(rec.seq, 1)
        self.assertEqual(rec.step_name, "印刷")
        self.assertEqual(rec.remark, "首件合格")

    def test_report_good_none_records_qty_as_good(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        WorkOrderService.report_progress(wo.pk, qty=25)
        rec = ReportRecord.objects.get(work_order=wo)
        self.assertEqual(float(rec.good_qty), 25.0)

    def test_report_rejects_negative_without_writing_record(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        with self.assertRaises(ValueError):
            WorkOrderService.report_progress(wo.pk, qty=-1)
        self.assertEqual(ReportRecord.objects.count(), 0)
        wo.refresh_from_db()
        self.assertEqual(float(wo.finished_qty), 0.0)

    def test_report_on_done_workorder_raises_and_is_atomic(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10", with_dispatch=False)
        WorkOrderService.report_progress(wo.pk, qty=10)
        wo.refresh_from_db()
        self.assertEqual(wo.status, WoStatus.DONE)
        before_rec = ReportRecord.objects.count()

        with self.assertRaises(IllegalTransition):
            WorkOrderService.report_progress(wo.pk, qty=5)

        self.assertEqual(ReportRecord.objects.count(), before_rec,
                         "已完工工单再报工竟然写了报工流水")
        wo.refresh_from_db()
        self.assertEqual(float(wo.finished_qty), 10.0,
                         "已完工工单再报工竟然改了完工数量")

    # ---------------- 完工与入库的边界（2026-11-12 更新到当前设计）----------------
    #
    # `mes/services.py` 的收尾注释写得很明确：「完工只记录生产结果；成品由
    # 现场发起入库申请」。更早的版本是"完工 on_commit 自动入成品仓"，后来
    # 改成工序级入库，现在收归现场申请 —— 下面这几条用例是按第一版写的，
    # 测的是**已经不存在的行为**。它们红了不代表产品坏了。
    #
    # 但也不能一删了之："账面不能比实物早"这条不变式仍要守，所以改成断言
    # 「完工那一刻库存 / 流水 / on_commit 回调必须全为零」。入库本身的覆盖
    # 交给下面显式调用 `receive_for_work_order` 的幂等用例。

    def test_finish_does_not_auto_inbound(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="40",
                             with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True) as cbs:
            WorkOrderService.report_progress(wo.pk, qty=40, actor="zhuguan")
        self.assertFalse(cbs, "完工不该注册自动入库回调（新口径：现场申请）")
        self.assertFalse(
            StockMovement.objects.filter(ref_type="work_order",
                                         ref_no=wo.wo_no).exists(),
            "完工就产生流水了 —— 货还在收货区，账面不该动")
        self.assertFalse(
            Inventory.objects.filter(material_code=self.p_flexo.code,
                                     batch_no=wo.wo_no).exists(),
            "完工就把成品库存加上了")
        wo.refresh_from_db()
        self.assertEqual(float(wo.finished_qty), 40.0, "完工本身仍要生效")

    def test_finish_does_not_move_good_or_scrap_to_stock(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True):
            WorkOrderService.report_progress(wo.pk, qty=100, good=95, scrap=5)
        self.assertFalse(
            Inventory.objects.filter(material_code=self.p_flexo.code,
                                     batch_no=wo.wo_no).exists(),
            "良品/报废品都不该在完工那一刻进账")
        wo.refresh_from_db()
        self.assertEqual(float(wo.good_qty), 95.0)
        self.assertEqual(float(wo.scrap_qty), 5.0)

    def test_partial_report_does_not_inbound(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True) as cbs:
            WorkOrderService.report_progress(wo.pk, qty=50)
        self.assertFalse(cbs, "未完工却注册了自动入库回调")
        self.assertFalse(
            StockMovement.objects.filter(ref_type="work_order",
                                         ref_no=wo.wo_no).exists(),
            "未完工就入库了")

    def test_finish_with_dispatch_does_not_auto_inbound(self):
        """带派工单的完工同样不自动入账：工序级产出由现场申请触发。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        dispatch = wo.dispatches.first()
        with self.captureOnCommitCallbacks(execute=True) as cbs:
            WorkOrderService.report_progress(wo.pk, qty=10,
                                             dispatch_id=dispatch.pk)
        self.assertFalse(cbs, "带派工单的完工也不该注册自动入库回调")
        self.assertFalse(
            StockMovement.objects.filter(ref_type="work_order",
                                         ref_no=wo.wo_no).exists())

    def test_explicit_receive_is_idempotent(self):
        """入库仍可显式补做，且同一工单只允许一条流水（重复触发不翻倍）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="40",
                             with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True):
            WorkOrderService.report_progress(wo.pk, qty=40)
        wo.refresh_from_db()
        receive_for_work_order(wo, "cang")
        receive_for_work_order(wo, "cang")
        self.assertEqual(
            StockMovement.objects.filter(ref_type="work_order",
                                         ref_no=wo.wo_no).count(), 1)
        inv = Inventory.objects.get(material_code=self.p_flexo.code,
                                    batch_no=wo.wo_no)
        self.assertEqual(float(inv.quantity), 40.0,
                         "重复补入库把成品库存翻倍了")


# ============================================================
# 6. 完工补入库入口 receive_for_work_order
# ============================================================
class ReceiveHandlerTests(WorldMixin, TestCase):
    def test_returns_error_when_no_finished_location(self):
        """找不到成品库位时返回 (None, 原因)，绝不抛异常把工单事务带崩。"""
        from wms.models import Warehouse

        Warehouse.objects.all().delete()      # 拆掉所有成品仓
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.good_qty = Decimal("10")
        wo.save()
        mv, err = receive_for_work_order(wo, "cang")
        self.assertIsNone(mv)
        self.assertIn("成品仓", err)

    def test_returns_message_when_good_qty_zero(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.good_qty = Decimal("0")
        wo.save()
        mv, err = receive_for_work_order(wo, "cang")
        self.assertIsNone(mv)
        self.assertIn("无需入库", err)

    def test_falls_back_to_shared_finished_warehouse(self):
        """本车间没有成品仓时回退到全厂共用成品仓（handlers.py 三级回退）。"""
        from wms.models import Warehouse

        Warehouse.objects.exclude(code="QA-WH-FG").delete()
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.good_qty = Decimal("10")
        wo.save()
        mv, err = receive_for_work_order(wo, "cang")
        self.assertIsNotNone(mv, f"全厂回退失败：{err}")
        self.assertEqual(mv.location_id, self.loc_finished.pk)

    def test_second_call_reports_already_received(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.good_qty = Decimal("10")
        wo.save()
        first, err1 = receive_for_work_order(wo, "cang")
        self.assertEqual(err1, "")
        second, err2 = receive_for_work_order(wo, "cang")
        self.assertEqual(second.pk, first.pk)
        self.assertIn("已入库", err2)


# ============================================================
# 7. MES HTTP 接口层
# ============================================================
class MesApiTests(WorldMixin, TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles
        sync_roles()
        self.user = make_user("qa_zhuguan", role="生产主管")
        self.client.force_login(self.user)

    def test_list_requires_login(self):
        self.client.logout()
        self.assertIn(
            self.client.get("/api/v1/mes/work-orders/").status_code,
            (401, 403))

    def test_terminal_dispatch_receipt_updates_work_order_status_and_filter(self):
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='1')
        wo.status = WoStatus.DONE
        wo.good_qty = 1
        wo.save(update_fields=['status', 'good_qty'])
        dispatch = wo.dispatches.first()
        before = self.client.get('/api/v1/dashboard/summary').json()['stats']['unreceived_wo_count']
        StockMovement.objects.create(movement_no='QA-WO-TERM-RECEIPT', material_code=wo.product.code,
            location=self.loc_finished, mtype='inbound', quantity=1, unit='个',
            ref_type='dispatch_step', ref_no=dispatch.dispatch_no)
        response = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/')
        self.assertEqual(response.status_code, 200, response.content[:500])
        data = response.json()
        self.assertTrue(data['received'])
        self.assertEqual(Decimal(str(data['received_qty'])), Decimal('1'))
        self.assertEqual(data['receipt_status'], 'full')
        response = self.client.get('/api/v1/mes/work-orders/', {'unreceived': '1', 'kw': wo.wo_no})
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertFalse(any(row['id'] == wo.pk for row in response.json()['results']))
        after = self.client.get('/api/v1/dashboard/summary').json()['stats']['unreceived_wo_count']
        self.assertEqual(after, before - 1)

    def test_receipt_quantity_sums_work_order_and_terminal_dispatch(self):
        from wms.models import StockMovement
        WorkOrder.objects.update(status=WoStatus.RUNNING)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='5')
        wo.good_qty = 5
        wo.status = WoStatus.DONE
        wo.save(update_fields=['good_qty', 'status'])
        dispatch = wo.dispatches.first()
        for no, kind, ref, qty in [('QA-SUM-WO', 'work_order', wo.wo_no, 1),
                                   ('QA-SUM-DP', 'dispatch_step', dispatch.dispatch_no, 2)]:
            StockMovement.objects.create(movement_no=no, material_code=wo.product.code,
                location=self.loc_finished, mtype='inbound', quantity=qty, unit='个', ref_type=kind, ref_no=ref)
        data = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/').json()
        self.assertEqual(Decimal(str(data['received_qty'])), Decimal('3'))
        self.assertEqual(Decimal(str(data['unreceived_qty'])), Decimal('2'))
        self.assertEqual(data['receipt_status'], 'partial')
        filtered = self.client.get('/api/v1/mes/work-orders/', {'unreceived':'1', 'kw':wo.wo_no})
        self.assertTrue(any(row['id'] == wo.pk for row in filtered.json()['results']))
        stats = self.client.get('/api/v1/dashboard/summary').json()['stats']
        self.assertEqual(stats['unreceived_wo_count'], 1)
        self.assertEqual(stats['unreceived_wo_qty'], 2)
        from mdm.models import Product
        Product.objects.filter(pk=self.p_bag.pk).update(unit='kg')
        other = make_work_order(self.order_bag, BAG, plan_qty='1')
        other.good_qty = 1
        other.status = WoStatus.DONE
        other.save(update_fields=['good_qty', 'status'])
        stats = self.client.get('/api/v1/dashboard/summary').json()['stats']
        self.assertEqual(stats['unreceived_wo_count'], 2)
        self.assertIsNone(stats['unreceived_wo_qty'])
        self.assertIn('单位不同', stats['unreceived_wo_qty_reason'])

    def test_intermediate_dispatch_receipt_is_not_finished_receipt(self):
        from mdm.models import ProcessRoute
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='5')
        route = ProcessRoute.objects.get(code='QA-R-01')
        first = route.steps.create(seq=10, name='前工序', workshop=FLEXO)
        last = route.steps.create(seq=20, name='末工序', workshop=FLEXO)
        wo.route = route
        wo.frozen_terminal_step = last
        wo.good_qty = 5
        wo.save(update_fields=['route', 'frozen_terminal_step', 'good_qty'])
        dispatch = wo.dispatches.first()
        dispatch.step = first
        dispatch.save(update_fields=['step'])
        StockMovement.objects.create(movement_no='QA-INTERMEDIATE-MV', material_code=wo.product.code,
            location=self.loc_finished, mtype='inbound', quantity=2, ref_type='dispatch_step', ref_no=dispatch.dispatch_no)
        data = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/').json()
        self.assertFalse(data['received'])
        self.assertEqual(Decimal(str(data['received_qty'])), Decimal('0'))

    def test_receipt_does_not_count_other_workshop_dispatch(self):
        from common.models import UserWorkshop
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='5')
        wo.good_qty = 5
        wo.status = WoStatus.DONE
        wo.save(update_fields=['good_qty', 'status'])
        other = DispatchList.objects.create(dispatch_no='QA-OTHER-RECEIPT-DP', work_order=wo, workshop=BAG, plan_qty=5)
        StockMovement.objects.create(movement_no='QA-OTHER-RECEIPT-MV', material_code=wo.product.code,
            location=self.loc_finished, mtype='inbound', quantity=2, ref_type='dispatch_step', ref_no=other.dispatch_no)
        user = make_user('qa_receipt_scoped', role='车间主任')
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        response = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertIsNone(response.json()['received'])
        self.assertIsNone(response.json()['received_qty'])
        self.assertIsNone(response.json()['unreceived_qty'])
        self.assertIsNone(response.json()['receipt_status'])
        filtered = self.client.get('/api/v1/mes/work-orders/', {'unreceived': '1', 'kw': wo.wo_no})
        self.assertEqual(filtered.status_code, 200)
        row = next(row for row in filtered.json()['results'] if row['id'] == wo.pk)
        self.assertIsNone(row['receipt_status'])
        stats = self.client.get('/api/v1/dashboard/summary').json()['stats']
        self.assertGreaterEqual(stats['unreceived_wo_scope_unknown_count'], 1)
        self.assertIsNone(stats['unreceived_wo_qty'])

    def test_start_endpoint(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/start/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], WoStatus.RUNNING)

    def test_finish_before_start_returns_400_not_500(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/finish/")
        self.assertEqual(r.status_code, 400,
                         f"非法流转应 400，实际 {r.status_code}")
        self.assertIn("detail", r.json())

    def test_pause_twice_returns_400(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/start/")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/pause/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        r2 = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/pause/")
        self.assertEqual(r2.status_code, 400)

    def test_resume_from_not_started_returns_400(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/resume/")
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_report_negative_qty_returns_400(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                             {"qty": -5})
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_report_good_plus_scrap_exceeds_returns_400(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                             {"qty": 10, "good_qty": 8, "scrap_qty": 5})
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_report_missing_qty_returns_400(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/", {})
        self.assertEqual(r.status_code, 400)

    def test_report_on_done_workorder_returns_400_not_500(self):
        """核心回归：已完工再报工必须 400（历史上是 500 堆栈页）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="20", with_dispatch=False)
        ok = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                              {"qty": 20})
        self.assertEqual(ok.status_code, 200, ok.content[:300])

        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                             {"qty": 5})
        self.assertEqual(r.status_code, 400,
                         f"已完工再报工应 400，实际 {r.status_code}")
        self.assertIn("detail", r.json())

    def test_report_response_contains_progress(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                             {"qty": 25, "good_qty": 25, "operator": "甲"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        # DRF 默认 COERCE_DECIMAL_TO_STRING=True，DecimalField 序列化成字符串
        # （"25.00"）。这是刻意的：避免 JSON 浮点丢精度。前端用 fmtNum 消费，
        # 所以这里按数值比较而不是按类型比较。
        self.assertEqual(Decimal(str(body["finished_qty"])), Decimal("25"))
        self.assertEqual(Decimal(str(body["good_qty"])), Decimal("25"))
        self.assertEqual(body["progress_pct"], 25.0)
        self.assertEqual(body["report_count"], 1)
        self.assertEqual(body["status"], WoStatus.RUNNING)

    def test_reports_subresource_lists_records(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                         {"qty": 10, "operator": "甲"})
        self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/report/",
                         {"qty": 15, "operator": "乙"})
        r = self.client.get(f"/api/v1/mes/work-orders/{wo.pk}/reports/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()
        self.assertEqual(len(rows), 2)
        self.assertEqual({x["operator"] for x in rows}, {"甲", "乙"})

    def test_unreceived_filter_lists_only_pending_receipt(self):
        """待入库清单：已完工但还没入成品仓的工单。

        完工入库挂在 transaction.on_commit 上，Django TestCase 默认不会执行
        on_commit 回调，所以两处报工都要用 captureOnCommitCallbacks(execute=True)
        显式触发，否则"已入库"那一张也会被误判成待入库。
        """
        done_received = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                                        wo_no="QA-WO-REC-1",
                                        with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True):
            WorkOrderService.report_progress(done_received.pk, qty=10)
        done_pending = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                                       wo_no="QA-WO-REC-2",
                                       with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True):
            WorkOrderService.report_progress(done_pending.pk, qty=10)
        StockMovement.objects.create(movement_no='QA-RECEIVED-MV', material_code=done_received.product.code,
            location=self.loc_finished, mtype='inbound', quantity=10, ref_type='work_order', ref_no=done_received.wo_no)

        r = self.client.get("/api/v1/mes/work-orders/?unreceived=1")
        self.assertEqual(r.status_code, 200, r.content[:300])
        nos = {row["wo_no"] for row in r.json()["results"]}
        self.assertEqual(nos, {"QA-WO-REC-2"})

    def test_receive_endpoint_is_idempotent(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10", with_dispatch=False)
        WorkOrderService.report_progress(wo.pk, qty=10)
        r1 = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/receive/")
        self.assertEqual(r1.status_code, 410, r1.content[:300])
        r2 = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/receive/")
        self.assertEqual(r2.status_code, 410, r2.content[:300])

        self.assertFalse(Inventory.objects.filter(material_code=self.p_flexo.code, batch_no=wo.wo_no).exists())

    def test_receive_rejects_unfinished_work_order_without_stock_change(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10", with_dispatch=False)
        wo.good_qty = Decimal("5")
        wo.finished_qty = Decimal("5")
        wo.save(update_fields=["good_qty", "finished_qty"])
        for state in ("not_started", "running", "paused"):
            wo.status = state
            wo.save(update_fields=["status"])
            response = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/receive/")
            self.assertEqual(response.status_code, 410, response.content[:300])
            self.assertFalse(StockMovement.objects.filter(ref_type="work_order", ref_no=wo.wo_no).exists())
            self.assertFalse(Inventory.objects.filter(material_code=wo.product.code, batch_no=wo.wo_no).exists())

    def test_receive_without_finished_location_returns_400(self):
        from wms.models import Warehouse

        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo.good_qty = Decimal("10")
        wo.save()
        Warehouse.objects.all().delete()
        r = self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/receive/")
        self.assertEqual(r.status_code, 410, r.content[:300])

    def test_workshop_query_param_narrows_results(self):
        wo_f = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        wo_b = make_work_order(self.order_bag, BAG, plan_qty="10")
        r = self.client.get("/api/v1/mes/work-orders/?workshop=flexo")
        self.assertEqual(r.status_code, 200, r.content[:300])
        # 工单没有 workshop 字段了，车间是**派工单派生**的（Exists 子查询）。
        # 2026-10-19：原来这里断言 `x["dispatch_workshops"] == [FLEXO]`，
        # 但那个字段已随「派工车间」列一起移除（它每行查一次库 = N+1）。
        # 改成直接断言工单**身份**：要守的是"过滤对不对"，不是"字段在不在"。
        ids = [x["id"] for x in r.json()["results"]]
        self.assertIn(wo_f.pk, ids, "?workshop=flexo 应包含柔印车间的工单")
        self.assertNotIn(wo_b.pk, ids, "?workshop=flexo 不应包含制袋车间的工单")

    def test_status_query_param_filters(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        self.client.post(f"/api/v1/mes/work-orders/{wo.pk}/start/")
        r = self.client.get("/api/v1/mes/work-orders/?status=running")
        self.assertEqual([x["id"] for x in r.json()["results"]], [wo.pk])
        r2 = self.client.get("/api/v1/mes/work-orders/?status=paused")
        self.assertEqual(r2.json()["results"], [])

    def test_board_and_today_stats_endpoints(self):
        """/mes/workshop-board 与 /mes/today-stats 必须可访问（不 500）。

        已知缺陷 QA-05：这两个视图引用了未定义的 WorkOrderRepo，会抛 NameError。
        """
        r = self.client.get("/api/v1/mes/workshop-board")
        r2 = self.client.get("/api/v1/mes/today-stats")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r2.status_code, 200, r2.content[:300])


# ============================================================
# 8. MES 车间数据范围（车间主任 / 机台长）
# ============================================================
class MesScopeApiTests(WorldMixin, TestCase):
    def setUp(self):
        from django.contrib.auth.models import Group, Permission

        from common.models import UserWorkshop

        self.user = make_user("qa_dir_wo", role="车间主任")
        # 2026-11-18：d0f807f0「Enforce report and alarm write boundaries」给
        # report 动作加了一道 `mes.change_workorder` 功能权限门，且**放在
        # get_object() 之前**。而本类只测「车间数据范围」，role 建的组是空的
        # （make_user 不分配权限），于是一进来就被 403 拦住 —— 越权用例根本
        # 走不到作用域过滤那一步，测试反而测不到它想测的东西。
        #
        # 这里补上功能权限，让断言继续落在 404 上。不是放宽门槛：
        # 「无该权限 → 403」由 tests_report_permissions.py 单独覆盖。
        self.user.user_permissions.add(
            Permission.objects.get(content_type__app_label="mes",
                                   codename="change_workorder"))
        UserWorkshop.objects.create(user=self.user, workshop=FLEXO)
        self.client.force_login(self.user)

        self.wo_flexo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        self.wo_bag = make_work_order(self.order_bag, BAG, plan_qty="10")

    def test_list_only_shows_own_workshop(self):
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        ids = {x["id"] for x in r.json()["results"]}
        self.assertIn(self.wo_flexo.pk, ids)
        self.assertNotIn(self.wo_bag.pk, ids, "车间主任看到了别的车间工单 —— 越权")

    def test_detail_of_other_workshop_returns_404(self):
        r = self.client.get(f"/api/v1/mes/work-orders/{self.wo_bag.pk}/")
        self.assertEqual(r.status_code, 404,
                         f"越权访问应 404，实际 {r.status_code}")

    def test_action_on_other_workshop_returns_404(self):
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo_bag.pk}/start/")
        self.assertEqual(r.status_code, 404,
                         f"车间主任能操作别的车间工单，HTTP {r.status_code}")

    def test_report_on_other_workshop_returns_404(self):
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo_bag.pk}/report/",
                             {"qty": 1})
        self.assertEqual(r.status_code, 404)
        self.wo_bag.refresh_from_db()
        self.assertEqual(float(self.wo_bag.finished_qty), 0.0)

    def test_missing_workshop_grant_shows_nothing(self):
        from common.models import UserWorkshop

        UserWorkshop.objects.filter(user=self.user).delete()
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.json()["count"], 0,
                         "撤销授权后仍能看到工单 —— 越权")


class ReadonlyRoleWriteTests(WorldMixin, TestCase):
    """只读角色（只读访客）尝试 POST 写操作必须被拒。

    机台长已于 2026-10-17 移出只读（要认领/报工派工单）。
    后端由 common.api.DenyReadonlyRoleWrites 全局兜底，
    按 HTTP 方法白名单判定，只读访客的写请求一律 403。
    """

    def setUp(self):
        from dashboard.roles import sync_roles
        sync_roles()
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")

    def _login(self, username, role):
        user = make_user(username, role=role)
        self.client.force_login(user)
        return user

    def test_guest_cannot_report_work(self):
        self._login("qa_guest_mes", "只读访客")
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
                             {"qty": 10})
        self.assertIn(r.status_code, (401, 403),
                      f"只读访客能报工，HTTP {r.status_code}")
        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.finished_qty), 0.0)

    def test_guest_cannot_start_workorder(self):
        self._login("qa_guest_mes2", "只读访客")
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo.pk}/start/")
        self.assertIn(r.status_code, (401, 403),
                      f"只读访客能开工单，HTTP {r.status_code}")

    def test_machine_leader_can_report_work(self):
        """机台长已移出只读（2026-10-17）：执行层应能报本车间工单。"""
        from common.models import UserWorkshop

        user = self._login("qa_jitai", "机台长")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
                             {"qty": 10,
                              "dispatch_id": self.wo.dispatches.first().pk})
        self.assertEqual(r.status_code, 200,
                         f"机台长应能报本车间工单，HTTP {r.status_code}")

    def test_guest_can_still_read(self):
        """只读 ≠ 不能读：读接口必须放行。"""
        self._login("qa_guest_mes3", "只读访客")
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.status_code, 200)

# ============================================================
# 9. 派工单 DispatchList
# ============================================================
class DispatchTests(WorldMixin, TestCase):
    """派工单（生产工单的子单）回归测试。

    派工单与工单的关键差别：
        - 多一个 PENDING → ASSIGNED（刚建出来还没到机台）
        - 多一个 ASSIGNED → RUNNING（机台"认领"后才算真正开工）
        - 有独立的 plan/done/good/scrap 四组数量，报工可挂到派工单上

    四条必须钉死的规则：
        1. 防超派：已派 + 本次 <= 工单 plan_qty，且失败时**不能留下半张单**
        2. 状态机：待派工 → 已派工 → 执行中 ⇄ 暂停 → 已完工，非法流转必须 400
        3. F() 累加：带 dispatch_id 报工，派工单与工单两侧数量同步
        4. 车间越权：车间主任看不到别车间的派工单
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_disp_mgr", role="生产主管")
        self.client.force_login(self.user)
        # 派工用例自己管理派工单：夹具**不**自动补那张"表示车间归属"的单，
        # 否则它会占掉计划量、也会让"子资源只看到本车间"这类断言多出一条
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)

    # ---------- 工具 ----------
    def _dispatch(self, plans):
        import json

        return self.client.post(
            f"/api/v1/mes/work-orders/{self.wo.pk}/dispatch/",
            data=json.dumps({"plans": plans}),
            content_type="application/json")

    def test_dispatch_rejects_machine_from_other_workshop(self):
        machine = qa_machine(BAG)
        result = self._dispatch([{'workshop': FLEXO, 'machine_id': machine.pk, 'plan_qty': 1}])
        self.assertEqual(result.status_code, 400, result.content)
        self.assertIn('不属于派工车间', result.json()['detail'])
        self.assertFalse(self.wo.dispatches.exists())

    def test_dispatch_batch_rolls_back_on_machine_workshop_mismatch(self):
        result = self._dispatch([
            {'workshop': FLEXO, 'machine_id': qa_machine(FLEXO).pk, 'plan_qty': 1},
            {'workshop': FLEXO, 'machine_id': qa_machine(BAG).pk, 'plan_qty': 1},
        ])
        self.assertEqual(result.status_code, 400, result.content)
        self.assertFalse(self.wo.dispatches.exists())
        self.wo.refresh_from_db()
        self.assertFalse(self.wo.route_snapshot)

    def test_edit_dispatch_rejects_machine_from_other_workshop(self):
        dispatch = self._mk_dispatch()
        response = self.client.patch(f'/api/v1/mes/dispatches/{dispatch.pk}/',
            {'machine': qa_machine(BAG).pk}, content_type='application/json')
        self.assertEqual(response.status_code, 400, response.content)
        dispatch.refresh_from_db()
        self.assertEqual(dispatch.machine.workshop, FLEXO)

    def test_claim_reports_issue_generation_failure_without_undoing_start(self):
        dispatch = self._mk_dispatch()
        response = self.client.post(f'/api/v1/mes/dispatches/{dispatch.pk}/claim/',
                                    {}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('未生成投料单', response.json()['issue_warning'])
        dispatch.refresh_from_db()
        self.assertEqual(dispatch.status, 'running')

    def _mk_dispatch(self, qty="30", workshop=None, status="assigned",
                     suffix=""):
        """直接建一张派工单（绕开 HTTP，用于状态机/越权用例的前置）。

        dispatch_no 必须给且唯一：models 里虽然 save() 会兜底生成，
        但直接 objects.create() 绕过了那个钩子，撞 UNIQUE 约束。
        这里显式带后缀，保证同一用例里建多张也不冲突。
        """
        from mes.models import DispatchList, DispatchStatus

        n = DispatchList.objects.count() + 1
        return DispatchList.objects.create(
            dispatch_no=f"QA-DP-{n:04d}{suffix}",
            work_order=self.wo,
            workshop=workshop or FLEXO, machine=qa_machine(workshop or FLEXO),
            plan_qty=Decimal(qty),
            status=DispatchStatus(status))

    # ---------- ① 防超派 ----------
    def test_dispatch_within_plan_is_created(self):
        # ⚠ 2026-10-22 口径变更后，**plans 里必须带 machine_id 才是"已派工"**：
        # 业务口径是"生产工单按工序分配到设备才能成功生成派工单"，
        # 不带机台的计划会落成「待派工」（见 test_dispatch_without_machine_*）。
        # 这个用例验的是"防超派 + 派工成功"，所以给一台机台，
        # 让它继续验原来那件事，而不是顺带验状态口径。
        r = self._dispatch([{"workshop": FLEXO, "plan_qty": "60",
                             "machine_id": qa_machine(FLEXO).pk}])
        self.assertEqual(r.status_code, 201, r.content[:300])
        created = r.json()["created"]
        self.assertEqual(len(created), 1)
        self.assertEqual(Decimal(str(created[0]["plan_qty"])), Decimal("60"))
        # 带机台派出去的单直接是"已派工"，不用再点一次派工按钮
        # （DispatchCreatedSerializer 只回摘要字段，状态查库确认）
        from mes.models import DispatchList

        self.assertEqual(
            DispatchList.objects.get(pk=created[0]["id"]).status, "assigned")

    def test_dispatch_without_machine_lands_as_pending(self):
        """不带机台派工：**建单成功但状态是待派工**（不是 400，也不是已派工）。

        为什么是 pending 而不是直接拒绝：现场确实存在"活先落到车间、机台明天定"
        的场景，把这种单挡在系统外，计划员就只能记在纸上。
        pending 这个状态本来就是为"还没落实到机台"准备的。
        """
        from mes.models import DispatchList

        r = self._dispatch([{"workshop": FLEXO, "plan_qty": "60"}])
        self.assertEqual(r.status_code, 201, r.content[:300])
        d = DispatchList.objects.get(pk=r.json()["created"][0]["id"])
        self.assertEqual(d.status, "pending")
        self.assertIsNone(d.machine_id)

    def test_dispatch_exceeding_plan_rejected(self):
        r = self._dispatch([{"workshop": FLEXO, "plan_qty": "101"}])
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("超出工单计划数量", r.json()["detail"])

    def test_dispatch_accumulated_exceeding_plan_rejected(self):
        """已派 60，再派 50（合计 110 > 100）必须被拒 —— 防超派要看累计。"""
        self.assertEqual(
            self._dispatch([{"workshop": FLEXO, "plan_qty": "60"}])
            .status_code, 201)
        r = self._dispatch([{"workshop": FLEXO, "plan_qty": "50"}])
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("超出工单计划数量", r.json()["detail"])

    def test_dispatch_twice_on_same_step_allowed(self):
        """同一道工序可以**多次派单**（用户口径："生产工单也可以多次派单"）。

        现场常态：先派 60 给甲班，明天再派 40。第一次派工成功后，
        第二次不能被"已经派过"挡住 —— 唯一的限制是**同一工序累计不超计划量**。
        （上一条用例验的是超量的那一半，这条验放行的那一半。）
        """
        from mes.models import DispatchList

        r1 = self._dispatch([{"workshop": FLEXO, "plan_qty": "60",
                              "machine_id": qa_machine(FLEXO).pk}])
        self.assertEqual(r1.status_code, 201, r1.content[:300])
        r2 = self._dispatch([{"workshop": FLEXO, "plan_qty": "40",
                              "machine_id": qa_machine(FLEXO).pk}])
        self.assertEqual(r2.status_code, 201, r2.content[:300])

        rows = DispatchList.objects.filter(work_order=self.wo)
        self.assertEqual(rows.count(), 2, "第二次派工应当独立建出一张新派工单")
        self.assertEqual(
            sum(float(d.plan_qty) for d in rows), 100.0,
            "两次派工合计等于工单计划量")

    def test_failed_batch_leaves_no_partial_dispatch(self):
        """批量派工中途失败，**不能留下半张派工单**（事务原子性）。

        第 1 条合法、第 2 条超量：整批必须一条都不建。
        这是最容易出事的地方 —— 用户看到"派了 1 条"，
        实际上工单已经被吃掉一部分计划量，下次再派就永远派不满。
        """
        from mes.models import DispatchList

        r = self._dispatch([
            {"workshop": FLEXO, "plan_qty": "60"},
            {"workshop": FLEXO, "plan_qty": "60"},   # 合计 120 > 100
        ])
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertEqual(
            DispatchList.objects.filter(work_order=self.wo).count(), 0,
            "批量派工失败后仍留下了半张派工单 —— 事务没有回滚")

    def test_dispatch_invalid_workshop_rejected(self):
        r = self._dispatch([{"workshop": "不存在车间", "plan_qty": "10"}])
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_dispatch_empty_plan_rejected(self):
        r = self._dispatch([])
        self.assertEqual(r.status_code, 400, r.content[:300])

    # ---------- ② 状态机 ----------
    def test_dispatch_claim_records_operator_and_start_time(self):
        d = self._mk_dispatch()
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/claim/",
                             {"operator_name": "张三"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["status"], "running")
        self.assertEqual(body["operator_name"], "张三")
        self.assertTrue(body["actual_start"],
                        "认领后必须记实际开始时间（做工时统计要用）")

    def test_dispatch_pause_then_resume(self):
        """暂停 → 恢复。

        注意：DispatchListViewSet 目前只暴露 claim/start/pause/finish
        四个动作，**没有 resume 端点**（恢复走 start 或模型层）。
        所以这里 pause 走 HTTP（验证留痕），resume 直接调模型方法
        （验证状态机本身），不依赖不存在的 HTTP 路由。
        """
        d = self._mk_dispatch(status="running")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/pause/",
                             {"reason": "等物料"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], "paused")
        d.refresh_from_db()
        self.assertIn("等物料", d.remark, "暂停原因必须留痕")

        d.resume()
        d.save()
        self.assertEqual(d.status, "running")

    def test_dispatch_finish_marks_done_and_end_time(self):
        from mes.services import WorkOrderService

        d = self._mk_dispatch(status="running")
        # 先报工：本轮补了"0 产量不许完工"的守卫，直接 finish 会被拒
        WorkOrderService.report_progress(
            d.work_order_id, qty=1, good=1, dispatch_id=d.pk, actor="qa")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/finish/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["status"], "done")
        self.assertTrue(r.json()["actual_end"], "完工必须记实际完工时间")

    def test_dispatch_pending_cannot_finish(self):
        """待派工（pending）不能直接完工 —— 必须先派到机台。

        注意区分：``assigned → done`` 在流转表里是**合法**的
        （尾数不足计划量时允许强制收尾，见 DispatchListViewSet.finish 注释），
        所以"没开工就 finish 返回 200"是设计如此，不是缺陷。
        真正非法的是 ``pending → done``：单还没派出去就不该能收尾。
        """
        d = self._mk_dispatch(status="pending")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/finish/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        d.refresh_from_db()
        self.assertEqual(d.status, "pending", "非法流转后状态被改了")

    def test_dispatch_cannot_pause_when_done(self):
        """已完工的派工单不能再暂停（done 是终态）。"""
        d = self._mk_dispatch(status="done")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/pause/", {})
        self.assertEqual(r.status_code, 400, r.content[:300])
        d.refresh_from_db()
        self.assertEqual(d.status, "done", "非法流转后状态被改了")

    def test_dispatch_cannot_finish_twice(self):
        """已完工再点完工必须 400，不能静默改 actual_end。"""
        from django.utils import timezone

        d = self._mk_dispatch(status="done")
        d.actual_end = timezone.now()
        d.save()
        first_end = d.actual_end
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/finish/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        d.refresh_from_db()
        self.assertEqual(d.actual_end, first_end,
                         "重复完工改写了 actual_end")

    def test_dispatch_cannot_resume_when_not_paused(self):
        """执行中的单谈"恢复"是误操作，应报错而不是静默开工。"""
        d = self._mk_dispatch(status="running")
        with self.assertRaises(IllegalTransition):
            d.resume()

    def test_dispatch_cannot_claim_twice(self):
        d = self._mk_dispatch(status="running")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/claim/",
                             {"operator_name": "李四"})
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_dispatch_cannot_pause_after_done(self):
        d = self._mk_dispatch(status="done")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/pause/", {})
        self.assertEqual(r.status_code, 400, r.content[:300])

    # ---------- ③ F() 累加与同步 ----------
    def test_report_with_dispatch_id_syncs_both_sides(self):
        """带 dispatch_id 报工：派工单与工单两侧数量都要更新。"""
        d = self._mk_dispatch(qty="40")
        self.client.post(f"/api/v1/mes/dispatches/{d.pk}/claim/",
                         {"operator_name": "张三"})
        r = self.client.post(
            f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
            {"qty": 30, "good_qty": 28, "scrap_qty": 2,
             "dispatch_id": d.pk},
        )
        self.assertEqual(r.status_code, 200, r.content[:300])

        d.refresh_from_db()
        self.wo.refresh_from_db()
        self.assertEqual(float(d.done_qty), 30.0, "派工单完成数量没同步")
        self.assertEqual(float(d.good_qty), 28.0, "派工单良品数量没同步")
        self.assertEqual(float(d.scrap_qty), 2.0, "派工单报废数量没同步")
        self.assertEqual(float(self.wo.finished_qty), 30.0, "工单完成数量没更新")
        self.assertEqual(float(self.wo.good_qty), 28.0, "工单良品数量没更新")

        self.assertTrue(
            ReportRecord.objects.filter(work_order=self.wo,
                                        dispatch=d).exists(),
            "报工流水没有关联到派工单")

    def test_report_on_done_dispatch_rejected(self):
        """已完工的派工单不得继续报工（DONE 是终态，脏数据无法回退）。"""
        d = self._mk_dispatch(qty="40", status="done")
        r = self.client.post(
            f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
            {"qty": 1, "dispatch_id": d.pk},
        )
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.finished_qty), 0.0,
                         "被拒绝的报工竟然改动了工单数量")

    def test_report_rejects_dispatch_of_other_workorder(self):
        """派工单必须属于这张工单，不能张冠李戴。"""
        from mes.models import DispatchList

        other_wo = make_work_order(self.order_bag, BAG, plan_qty="50",
                                   wo_no="QA-WO-DISP-OTHER")
        # 派工单挂在**另一张**工单上，却拿去给 other_wo 报工 —— 必须被拒。
        # 如果这里错挂成 other_wo，接口返回 200 是正确的，不是缺陷。
        d = DispatchList.objects.create(
            dispatch_no="QA-DP-MISMATCH", work_order=self.wo, workshop=FLEXO, machine=qa_machine(FLEXO),
            plan_qty=Decimal("10"), status="assigned")
        r = self.client.post(
            f"/api/v1/mes/work-orders/{other_wo.pk}/report/",
            {"qty": 1, "dispatch_id": d.pk},
        )
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_dispatch_auto_finishes_when_plan_reached(self):
        """派工单报工达标后自动完工。"""
        d = self._mk_dispatch(qty="20", status="running")
        self.client.post(
            f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
            {"qty": 20, "dispatch_id": d.pk},
        )
        d.refresh_from_db()
        self.assertEqual(d.status, "done",
                         "派工单报满计划量后应自动完工")

    def test_report_without_dispatch_id_still_works(self):
        """不传 dispatch_id 的整批报工照常工作（dispatch 是可空 FK）。"""
        r = self.client.post(
            f"/api/v1/mes/work-orders/{self.wo.pk}/report/", {"qty": 5})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(ReportRecord.objects.filter(work_order=self.wo).count(), 1)

    def test_dispatch_list_pagination_is_deterministic(self):
        """派工单列表分页必须稳定排序。

        缺陷（BUG-06，P2）：``DispatchListViewSet.get_queryset()`` 结尾是
        ``qs.annotate(report_count=Count("reports"))``，而 Django 在
        ``annotate()`` 之后会**丢掉 Meta.ordering** —— 于是这个 queryset
        没有 ORDER BY，分页 LIMIT/OFFSET 在没有唯一排序键时
        可能出现"同一条记录在第 1、2 页都出现"或"某条被跳过"。

        对比：工单下的派工单子资源（list_dispatches）显式写了
        ``qs.order_by("-id")`` 并注释说明"annotate() 之后要再 order_by"，
        说明这个问题在子资源那里已经修过，主列表这里漏了。

        断言方式：同一个 queryset 连续求值两次应给出相同的 dispatch_no 序列；
        若缺排序，数据库不保证两次结果一致（本用例在有 ORDER BY 时恒绿）。
        """
        for i in range(5):
            self._mk_dispatch(qty=str(10 + i), suffix=f"-P{i}")

        def page1():
            r = self.client.get("/api/v1/mes/dispatches/")
            self.assertEqual(r.status_code, 200, r.content[:300])
            return [row["id"] for row in r.json()["results"]]

        first, second = page1(), page1()
        self.assertTrue(first, "列表不应为空（造了 5 张派工单）")
        self.assertEqual(first, second,
                         "派工单列表分页两次结果不一致 —— queryset 缺 ORDER BY")
        self.assertEqual(first, sorted(first, reverse=True),
                         "派工单列表未按 -id 倒序（与子资源接口口径应一致）")

    # ---------- ④ 车间越权 ----------
    def _login_dir(self, name, workshops=(FLEXO,)):
        from common.models import UserWorkshop

        user = make_user(name, role="车间主任")
        for ws in workshops:
            UserWorkshop.objects.create(user=user, workshop=ws)
        self.client.force_login(user)
        return user

    def test_dispatch_list_filters_by_workshop(self):
        self._mk_dispatch(workshop=FLEXO)
        self._mk_dispatch(workshop=BAG)
        self._login_dir("qa_disp_dir")
        r = self.client.get("/api/v1/mes/dispatches/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        shops = {row["workshop"] for row in r.json()["results"]}
        self.assertEqual(shops, {FLEXO},
                         "车间主任在派工单列表里看到了别车间的派工单")

    def test_dispatch_detail_of_other_workshop_returns_404(self):
        d = self._mk_dispatch(workshop=BAG)
        self._login_dir("qa_disp_dir2")
        r = self.client.get(f"/api/v1/mes/dispatches/{d.pk}/")
        self.assertEqual(r.status_code, 404,
                         "车间主任能直接 GET 别车间派工单详情")

    def test_dispatch_action_on_other_workshop_returns_404(self):
        """别车间的派工单连动作接口也必须 404（不能只拦读）。"""
        d = self._mk_dispatch(workshop=BAG, status="assigned")
        self._login_dir("qa_disp_dir3")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/claim/",
                             {"operator_name": "越权者"})
        self.assertEqual(r.status_code, 404,
                         "车间主任能认领别车间的派工单")
        d.refresh_from_db()
        self.assertEqual(d.status, "assigned", "越权操作竟然改动了状态")

    def test_workorder_dispatches_subresource_is_scoped(self):
        """工单下的派工单子资源也要过滤（派工单车间可与工单不同）。"""
        self._mk_dispatch(workshop=BAG)
        self._login_dir("qa_disp_dir4")
        r = self.client.get(f"/api/v1/mes/work-orders/{self.wo.pk}/dispatches/")
        # 新层级下这条断言**更严**了（不是放宽）：该工单没有任何 flexo 派工单
        # → 这张工单对 flexo 车间主任根本不可见 → 必须 404。
        # 旧规则下是"200 但列表为空"；现在连工单本身都看不到，泄露面更小。
        self.assertEqual(r.status_code, 404,
                         "该工单对 flexo 车间主任不可见，应为 404")

    def test_readonly_role_cannot_dispatch(self):
        """只读角色不得派工（派工=改数据，不是只读动作）。"""
        from common.models import UserWorkshop

        guest = make_user("qa_disp_guest", role="只读访客")
        UserWorkshop.objects.create(user=guest, workshop=FLEXO)
        self.client.force_login(guest)
        r = self._dispatch([{"workshop": FLEXO, "plan_qty": "10"}])
        self.assertIn(r.status_code, (400, 401, 403),
                      f"只读访客竟然能派工，HTTP {r.status_code}")

    def test_dispatch_serializer_contains_step_name(self):
        """step_name 必须带 source="step.name"，否则序列化出来恒为 null。

        历史缺陷：DispatchListSerializer.step_name 只写了 read_only=True
        却漏写 source="step.name"，导致派工单的"工序名"永远序列化成 null，
        前端列表只能显示"—"。这个断言钉住修复，防止回退。
        """
        from mdm.models import ProcessStep

        step = ProcessStep.objects.create(
            route=self.route, seq=1, name="印刷", workshop=FLEXO)
        d = self._mk_dispatch()
        d.step = step
        d.save()
        r = self.client.get(f"/api/v1/mes/dispatches/{d.pk}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["step_name"], "印刷",
                         "step_name 序列化丢了工序名（检查 source=\"step.name\"）")


class ApiWritableMatrixTests(WorldMixin, TestCase):
    """A14 旁路回归网：serializer 的写白名单必须挡住所有"绕过业务规则"的字段。

    为什么要有这张表
    ----------------
    两个 ModelViewSet 原来是黑名单（read_only_fields 只列了 6 个），实际可写
    13（工单）/ 11（派工）个字段。其中：
      · over_delivery_rate → 改交付上限，防超发 CAS 会忠实放行
      · plan_qty（派工）→ 改计划量，防超派全部校验失效
      · workshop → 把单扔到别车间，数据隔离失效
      · work_order / sales_order / product → 单据改挂，两张单同时失真
      · status → 产量 0 直接完工，状态机失效
      · operator_name → 冒名认领，计件工资错

    所以改成白名单，并用这张矩阵钉住 —— 将来加字段默认只读，要开放必须
    显式加进 WRITABLE_FIELDS，并想清楚"这个入口该不该能写"。

    注意：read_only 是**静默忽略**（HTTP 200 但值未变），
    所以断言是"200 且未变"，不能期望 400。
    """

    # ---- 按"哪个状态下不该可写"分成两组 ----
    #
    # 这里在 2026-10-17 做过一次**断言修正**，原因必须写清楚，
    # 否则看起来像"为了让测试变绿而放宽断言"：
    #
    # 原来这三类字段全塞在 FORBIDDEN 里，用 `ser_cls()`（创建态）断言只读。
    # 但 product / sales_order 在模型上是 NOT NULL —— 创建态也锁死它们，
    # 就等于**永远建不出工单**。真实表现是 POST 时字段被静默丢弃 →
    # IntegrityError → 被中间件映射成 409「数据已存在」，看起来像单号重复。
    # 也就是：这条断言把 bug 当成了正确行为，还把 P0 藏了整整一轮。
    #
    # 真正要防的风险是"**改挂**"（把已存在的工单换个产品/来源订单，
    # 让两张单同时失真），那是**改单态**的问题。所以拆开：
    #   ALWAYS_FORBIDDEN                —— 创建和改单都不许写
    #   CREATE_ALLOWED_UPDATE_FORBIDDEN —— 建单必填（否则建不出来），改单锁死
    ALWAYS_FORBIDDEN = {
        "workorder": ["status", "over_delivery_rate", "finished_qty",
                      "good_qty", "scrap_qty", "actual_start", "actual_end",
                      "wo_no"],
        "dispatch": ["status", "plan_qty", "work_order", "step", "done_qty",
                     "good_qty", "scrap_qty", "actual_start", "actual_end",
                     "dispatch_no"],
    }
    # 建单可写、改单必须只读 —— 改单态由 test_create_allowed_fields_locked_on_update 钉住
    CREATE_ALLOWED_UPDATE_FORBIDDEN = {
        # workshop / machine 已从工单删除（派工才指定），矩阵里相应去掉
        "workorder": ["product", "sales_order", "route"],
        "dispatch": [],
    }

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.client.force_login(make_user("qa_patch_admin", role="生产主管"))

    def test_forbidden_fields_are_read_only(self):
        """创建态 + 改单态：ALWAYS_FORBIDDEN 都必须只读。"""
        from mes.serializers import DispatchListSerializer, WorkOrderSerializer

        cases = [(WorkOrderSerializer, self.ALWAYS_FORBIDDEN["workorder"]),
                 (DispatchListSerializer, self.ALWAYS_FORBIDDEN["dispatch"])]
        for ser_cls, names in cases:
            for state, s in (("创建态", ser_cls()),
                             ("改单态", ser_cls(instance=object()))):
                for name in names:
                    self.assertIn(name, s.fields,
                                  f"{ser_cls.__name__} 缺字段 {name}")
                    self.assertTrue(
                        s.fields[name].read_only,
                        f"{ser_cls.__name__}.{name} 在{state}可写 —— 这是一个业务旁路")

    def test_create_allowed_fields_locked_on_update(self):
        """建单必填的外键，在**改单态**必须锁死。

        这条是补上来的（原来漏了）：上面那条只查创建态，于是"改单能不能换产品"
        根本没人测。而换产品等于换一张工单 —— 已排的工艺、已领的料、
        已报的工全部作废，且不会报错。
        """
        from mes.serializers import DispatchListSerializer, WorkOrderSerializer

        cases = [(WorkOrderSerializer,
                  self.CREATE_ALLOWED_UPDATE_FORBIDDEN["workorder"]),
                 (DispatchListSerializer,
                  self.CREATE_ALLOWED_UPDATE_FORBIDDEN["dispatch"])]
        for ser_cls, names in cases:
            s = ser_cls(instance=object())
            for name in names:
                self.assertIn(name, s.fields, f"{ser_cls.__name__} 缺字段 {name}")
                self.assertTrue(
                    s.fields[name].read_only,
                    f"{ser_cls.__name__}.{name} 在改单态可写 —— 等于允许改挂单据")

    def test_patch_status_is_ignored(self):
        """PATCH 改状态：返回 200 但状态不变（read_only 是静默忽略）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             status="running", wo_no="QA-PATCH-ST")
        r = self.client.patch(f"/api/v1/mes/work-orders/{wo.pk}/",
                              {"status": "done"}, content_type="application/json")
        self.assertIn(r.status_code, (200, 400))
        wo.refresh_from_db()
        self.assertEqual(wo.status, "running",
                         "PATCH 改动了工单状态 —— 状态机被绕过")

    def test_patch_over_delivery_rate_is_ignored(self):
        """PATCH 改超交率必须无效（否则防超发的上限可被自己调高）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                             status="running", wo_no="QA-PATCH-ODR")
        r = self.client.patch(f"/api/v1/mes/work-orders/{wo.pk}/",
                              {"over_delivery_rate": "200"},
                              content_type="application/json")
        self.assertIn(r.status_code, (200, 400))
        wo.refresh_from_db()
        self.assertEqual(float(wo.over_delivery_rate), 0.0,
                         "PATCH 改动了超交率 —— 防超发上限可被自己调高")


class QualityApiTests(WorldMixin, TestCase):
    """质检记录 API（迭代 2 新增）：列表 / 过滤 / 车间隔离 / 只读。"""
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_qc_admin", role="系统管理员")
        # 业务校验用例必须持有动作权限，才能到达数量与首检校验。
        from django.contrib.auth.models import Permission
        self.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="mes", codename__in=["add_qualityrecord", "change_qualityrecord"]))
        self.client.force_login(self.user)
        self.wo_flexo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100", wo_no="QA-QC-WO-1")
        self.wo_bag = make_work_order(
            self.order_bag, BAG, plan_qty="100", wo_no="QA-QC-WO-2")
        QualityRecord.objects.create(
            work_order=self.wo_flexo, qc_type="ipqc", result="pass",
            qty_checked=10, qty_defect=0, inspector="QA检验员")

    def test_quality_records_and_writes_respect_dispatch_workshop(self):
        other_dispatch = DispatchList.objects.create(dispatch_no="QA-QC-OTHER-SHOP",
            work_order=self.wo_flexo, workshop=BAG, plan_qty=10)
        hidden = QualityRecord.objects.create(work_order=self.wo_flexo, dispatch=other_dispatch,
            qc_type="ipqc", result="pass", qty_checked=10)
        self.client.force_login(make_user("qa_qc_scope", role="车间主任", workshops=[FLEXO]))
        listing = self.client.get("/api/v1/mes/quality-records/")
        self.assertEqual(listing.status_code, 200)
        self.assertNotIn(hidden.pk, [row["id"] for row in listing.json()["results"]])
        self.assertEqual(self.client.get(f"/api/v1/mes/quality-records/{hidden.pk}/").status_code, 404)
        r = self.client.post("/api/v1/mes/quality-records/", {
            "work_order": self.wo_flexo.pk, "dispatch": other_dispatch.pk,
            "qc_type": "ipqc", "result": "pass", "qty_checked": "1"}, content_type="application/json")
        self.assertIn(r.status_code, (400, 403))
        self.assertEqual(QualityRecord.objects.filter(dispatch=other_dispatch).count(), 1)
        r = self.client.post("/api/v1/mes/quality-records/", {
            "work_order": self.wo_bag.pk, "qc_type": "ipqc", "result": "pass",
            "qty_checked": "1"}, content_type="application/json")
        self.assertIn(r.status_code, (400, 403))
        self.assertFalse(self.wo_bag.qc_records.exists())

    def test_quality_writable_fields_reject_other_workshop_even_for_writer(self):
        from common.tests import as_workshops
        from mes.serializers import QualityRecordSerializer
        other = DispatchList.objects.create(dispatch_no="QA-QC-WRITE-OTHER",
            work_order=self.wo_flexo, workshop=BAG, plan_qty=1)
        payload = {"work_order": self.wo_flexo.pk, "dispatch": other.pk,
                   "qc_type": "ipqc", "result": "pass", "qty_checked": "1"}
        with as_workshops({FLEXO}):
            serializer = QualityRecordSerializer(data=payload, context={"request": object()})
            self.assertFalse(serializer.is_valid())
            self.assertIn("dispatch", serializer.errors)
            payload.pop("dispatch")
            serializer = QualityRecordSerializer(data=payload, context={"request": object()})
            self.assertTrue(serializer.is_valid(), serializer.errors)
            payload["work_order"] = self.wo_bag.pk
            serializer = QualityRecordSerializer(data=payload, context={"request": object()})
            self.assertFalse(serializer.is_valid())
            self.assertIn("work_order", serializer.errors)

    def test_quality_patch_cannot_save_invalid_quantities(self):
        record = self.wo_flexo.qc_records.get()
        for payload in ({"qty_defect": "-1"}, {"qty_defect": "11"}, {"qty_checked": "-1"}):
            response = self.client.patch(f"/api/v1/mes/quality-records/{record.pk}/", payload, content_type="application/json")
            self.assertEqual(response.status_code, 400, response.content)
        record.refresh_from_db()
        self.assertEqual(record.qty_checked, 10)
        self.assertEqual(record.qty_defect, 0)

    def test_quality_patch_cannot_bypass_pass_quantity_and_first_inspection(self):
        self.wo_flexo.inspection_mode = "sampling"
        self.wo_flexo.save(update_fields=["inspection_mode"])
        record = self.wo_flexo.qc_records.get()
        response = self.client.patch(f"/api/v1/mes/quality-records/{record.pk}/", {"qty_checked": "0"}, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        QualityRecord.objects.create(work_order=self.wo_flexo, qc_type="fai", result="fail")
        response = self.client.patch(f"/api/v1/mes/quality-records/{record.pk}/", {"qc_type": "fai"}, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        record.refresh_from_db()
        self.assertEqual(record.qc_type, "ipqc")
        self.assertEqual(record.qty_checked, 10)

    def test_quality_api_rejects_all_defective_pass_on_create_and_update(self):
        self.wo_flexo.inspection_mode = 'sampling'
        self.wo_flexo.save(update_fields=['inspection_mode'])
        payload = {'work_order': self.wo_flexo.pk, 'qc_type': 'ipqc', 'result': 'pass',
                   'qty_checked': '10', 'qty_defect': '10'}
        created = self.client.post('/api/v1/mes/quality-records/', payload, content_type='application/json')
        self.assertEqual(created.status_code, 400, created.content)
        record = self.wo_flexo.qc_records.get()
        changed = self.client.patch(f'/api/v1/mes/quality-records/{record.pk}/',
                                    {'qty_defect': '10'}, content_type='application/json')
        self.assertEqual(changed.status_code, 400, changed.content)
        record.refresh_from_db()
        self.assertEqual(record.qty_defect, 0)

    def test_quality_list_has_wo_no(self):
        r = self.client.get("/api/v1/mes/quality-records/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 1)
        row = r.json()["results"][0]
        self.assertEqual(row["wo_no"], self.wo_flexo.wo_no)
        self.assertEqual(row["qc_type_display"], "巡检")
        self.assertEqual(row["result_display"], "合格")

    def test_quality_filter_by_qc_type(self):
        r = self.client.get("/api/v1/mes/quality-records/?qc_type=ipqc")
        self.assertEqual(r.json()["count"], 1)
        r2 = self.client.get("/api/v1/mes/quality-records/?qc_type=fqc")
        self.assertEqual(r2.json()["count"], 0)

    def test_workshop_user_sees_only_own_workorder_quality(self):
        from common.models import UserWorkshop

        user = make_user("qa_qc_dir", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        r = self.client.get("/api/v1/mes/quality-records/")
        nos = {row["wo_no"] for row in r.json()["results"]}
        self.assertIn(self.wo_flexo.wo_no, nos)
        self.assertNotIn(self.wo_bag.wo_no, nos,
                         "车间主任看到了别车间工单的质检记录")

    def test_readonly_role_cannot_create_quality(self):
        user = make_user("qa_qc_guest", role="只读访客")
        self.client.force_login(user)
        r = self.client.post(
            "/api/v1/mes/quality-records/",
            {"work_order": self.wo_flexo.pk, "qc_type": "ipqc",
             "result": "pass"},
            content_type="application/json")
        self.assertIn(r.status_code, (401, 403),
                      f"只读访客能建质检记录，HTTP {r.status_code}")


# ============================================================
# 工单建单（API 级）与派工单号父子关联
# ============================================================
class WorkOrderCreateApiTests(WorldMixin, TestCase):
    """**必须走 API 而不是直接 create 模型。**

    这一组是补上来的，因为一个真实缺陷逃过了全部单元测试：
    `product` / `sales_order` 是 NOT NULL，但白名单没登记它们，
    POST 时被静默丢弃 → IntegrityError → 中间件映射成 409「数据已存在」。
    单元测试直接 `WorkOrder.objects.create(...)`，根本碰不到序列化器，
    所以永远发现不了。**"能建对象"不代表"能通过接口建"。**
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_wo_create", role="计划员")
        self.client.force_login(self.user)

    def test_create_work_order_via_api(self):
        r = self.client.post(
            "/api/v1/mes/work-orders/",
            {"product": str(self.p_flexo.pk),
             "sales_order": str(self.order_flexo.pk),
             "workshop": FLEXO,
             "plan_qty": "5",
             "plan_start": "2030-01-01",
             "plan_end": "2030-01-02"},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:500])
        body = r.json()
        self.assertTrue(body["wo_no"].startswith("WO-"))
        self.assertEqual(body["product"], self.p_flexo.pk)


class DispatchNoTests(WorldMixin, TestCase):
    """派工单号 = 工单号 + 两位数序号，编号本身带出父子关系。"""

    def test_dispatch_no_contains_parent_wo_no(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        rows = DispatchList.dispatch_from_work_order(
            wo, [{"workshop": FLEXO, "plan_qty": 40},
                 {"workshop": FLEXO, "plan_qty": 30}], actor="qa")
        nos = [d.dispatch_no for d in rows]
        self.assertEqual(len(nos), 2)
        for no in nos:
            self.assertTrue(
                no.startswith(wo.wo_no + "-"),
                f"派工单号应带出工单号前缀，实际是 {no}")
        self.assertEqual(nos[0][-2:], "01")
        self.assertEqual(nos[1][-2:], "02")

    def test_second_batch_continues_sequence(self):
        """同一工单再补派一次，序号要接着走，不能从 01 重来（否则撞唯一约束）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        DispatchList.dispatch_from_work_order(
            wo, [{"workshop": FLEXO, "plan_qty": 30}], actor="qa")
        rows = DispatchList.dispatch_from_work_order(
            wo, [{"workshop": FLEXO, "plan_qty": 20}], actor="qa")
        self.assertEqual(rows[0].dispatch_no[-2:], "02")


class DispatchQtyChangeTests(WorldMixin, TestCase):
    """改派工计划量：唯一入口 + 防超派。

    为什么不能靠 PATCH
    ------------------
    plan_qty 不在序列化器白名单里是**故意的**。如果放开，改数量就是一条普通
    PATCH，"同一工单下派工之和 ≤ 工单计划量"这条约束直接失效，
    而且改完不报错，等到报工/入库才以"超产"形式炸出来。
    所以改数量必须走 `services.change_dispatch_qty`。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.client.force_login(make_user("qa_qty", role="生产主管"))
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        # ⚠ 夹具必须带机台（2026-10-22）：新口径下"状态越过 pending 却没机台"
        # 是**非法组合**，数据库有 CheckConstraint 兜底。
        # `test_cannot_shrink_below_done_qty` 要把 d1 改成 running，
        # 没有机台那一步就会被数据库拒绝 —— 那不是被测逻辑错，是夹具造了非法数据。
        machine_id = qa_machine(FLEXO).pk
        self.rows = DispatchList.dispatch_from_work_order(
            self.wo, [{"workshop": FLEXO, "plan_qty": 60,
                       "machine_id": machine_id},
                      {"workshop": FLEXO, "plan_qty": 40,
                       "machine_id": machine_id}], actor="qa")
        self.d1, self.d2 = self.rows[0], self.rows[1]

    def _post(self, d, qty):
        return self.client.post(
            f"/api/v1/mes/dispatches/{d.pk}/change-qty/",
            {"plan_qty": qty}, content_type="application/json")

    def test_overdispatch_is_rejected(self):
        """60 + 40 = 100 已满额，再把 40 提到 41 就是超派。"""
        r = self._post(self.d2, "41")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("超出工单计划数量", r.json()["detail"])
        self.d2.refresh_from_db()
        self.assertEqual(float(self.d2.plan_qty), 40)

    def test_shrink_is_allowed_and_totals_stay_consistent(self):
        r = self._post(self.d2, "30")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["old_qty"], "40.00")
        self.assertEqual(body["dispatched_total"], "90.00")
        self.assertTrue(body["ok"])

    def test_other_operation_is_not_counted_against_this_operation(self):
        from mdm.models import ProcessRoute
        route = ProcessRoute.objects.create(code="QTY-ROUTE", name="数量测试路线", product=self.wo.product)
        first = route.steps.create(seq=1, name="第一道", workshop=FLEXO)
        second = route.steps.create(seq=2, name="第二道", workshop=FLEXO)
        self.d1.step = first
        self.d1.save(update_fields=["step"])
        self.d2.step = second
        self.d2.save(update_fields=["step"])
        r = self._post(self.d2, "90")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["dispatched_total"], "90.00")
        self.d2.refresh_from_db()
        self.assertEqual(self.d2.plan_qty, Decimal("90"))
        DispatchList.objects.create(dispatch_no="QTY-SAME-STEP", work_order=self.wo,
            step=second, workshop=FLEXO, plan_qty=Decimal("10"))
        self.assertEqual(self._post(self.d2, "91").status_code, 400)

    def test_issue_snapshot_prevents_quantity_change(self):
        from mds.models import MaterialIssue
        MaterialIssue.objects.create(issue_no="QTY-ISSUE", dispatch_no=self.d1.dispatch_no,
            work_order_no=self.wo.wo_no, plan_qty=self.d1.plan_qty)
        r = self._post(self.d1, "50")
        self.assertEqual(r.status_code, 400)
        self.assertIn("已有投料单", r.json()["detail"])
        self.d1.refresh_from_db()
        self.assertEqual(self.d1.plan_qty, Decimal("60"))

    def test_zero_or_negative_rejected(self):
        for bad in ("0", "-5"):
            r = self._post(self.d2, bad)
            self.assertEqual(r.status_code, 400, f"{bad} 应被拒绝")

    def test_cannot_shrink_below_done_qty(self):
        """已完工量大于新计划量必须拒绝 —— 已经生产出来的东西不能被抹掉。"""
        self.d1.done_qty = Decimal("50")
        self.d1.status = "running"
        self.d1.save(update_fields=["done_qty", "status"])
        r = self._post(self.d1, "20")
        self.assertEqual(r.status_code, 400)
        self.assertIn("已完工", r.json()["detail"])

    def test_patch_plan_qty_is_still_ignored(self):
        """PATCH 仍不能改 plan_qty（白名单守着），否则上面这套校验全成摆设。"""
        r = self.client.patch(
            f"/api/v1/mes/dispatches/{self.d2.pk}/",
            {"plan_qty": "39"}, content_type="application/json")
        self.assertIn(r.status_code, (200, 400))
        self.d2.refresh_from_db()
        self.assertEqual(float(self.d2.plan_qty), 40,
                         "PATCH 改动了 plan_qty —— 防超派被绕过")

    def test_workorder_filter_by_machine(self):
        """工单列表支持 ?machine= 筛选（给「机台 → 查看工单」用）。"""
        from mdm.models import Machine

        m = Machine.objects.filter(workshop=FLEXO).first()
        # 机台在派工单上（工单没有 machine 字段了）：给这张工单派一张带机台的单
        from mes.models import DispatchList

        DispatchList.objects.create(
            dispatch_no=f"QA-DP-M-{self.wo.wo_no}", work_order=self.wo,
            workshop=FLEXO, machine=m, plan_qty=Decimal("0"),
            status="assigned")
        self.client.force_login(make_user("qa_qty2", role="生产主管"))
        r = self.client.get(f"/api/v1/mes/work-orders/?machine={m.pk}")
        self.assertEqual(r.status_code, 200)
        nos = [x["wo_no"] for x in r.json()["results"]]
        self.assertIn(self.wo.wo_no, nos)


# ============================================================
# ReportRecord.unit：报工数量的单位（无量纲的量不能汇总）
# ============================================================
class ReportUnitTests(WorldMixin, TestCase):
    """报工数量必须有单位 —— 否则 300 是 300kg 还是 300 个？

    这条不是展示需求：没有单位，`qty` 就是个**无量纲的数**，
    一汇总就会把 kg / 米 / 个 直接相加，而"不跨单位求和"是硬约束。

    留空的语义是**沿用产品单位**（`Product.unit`），不是"无单位" ——
    所以接口同时下发 `unit`（原始，可能为空）与 `effective_unit`（生效值）。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.client.force_login(make_user("qa_unit_mgr", role="生产主管"))

    def test_report_with_unit_round_trips(self):
        # 这条验的是"单位能不能存回来"，与派工无关 → 用未派工工单
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             with_dispatch=False)
        r = self.client.post(
            f"/api/v1/mes/work-orders/{wo.pk}/report/",
            {"qty": 10, "unit": "kg"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])

        rec = ReportRecord.objects.get(work_order=wo)
        self.assertEqual(rec.unit, "kg")

        # 读侧：报工明细要能读回单位（ReportRecord 没有独立列表路由，
        # 通过工单的 reports 子资源读）
        r2 = self.client.get(f"/api/v1/mes/work-orders/{wo.pk}/reports/")
        self.assertEqual(r2.status_code, 200, r2.content[:200])
        body = r2.json()
        rows = body["results"] if isinstance(body, dict) else body   # 该子资源直接返回数组
        self.assertEqual(rows[0]["unit"], "kg")
        self.assertEqual(rows[0]["effective_unit"], "kg")

    def test_empty_unit_falls_back_to_product_unit(self):
        """不传 unit → 存空串，但 `effective_unit` 回落到产品单位。

        为什么不存产品单位：那会把"当时用的单位"固化下来，
        产品单位改了以后历史报工还显示旧值 —— 而这两件事的语义不同。
        """
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             with_dispatch=False)
        r = self.client.post(
            f"/api/v1/mes/work-orders/{wo.pk}/report/",
            {"qty": 5}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])

        rec = ReportRecord.objects.get(work_order=wo)
        self.assertEqual(rec.unit, "", "没填就必须留空，不能伪装成产品单位")
        self.assertTrue(rec.effective_unit)  # 回落到产品单位（非空）


class RebuildDispatchesCommandTests(WorldMixin, TestCase):
    """`rebuild_dispatches` 是**数据操作**，它的正确性就是三条：
    结果对、重跑不变、有引用的不删。

    为什么这个命令必须有测试：它在生产上是"跑一次改一片数据"的东西，
    而它的两个最容易犯的错都不报错 ——
      ① 重跑把刚建好的行删掉重建（单号天天变，看着像正常）；
      ② 为了凑"派工数 == 工序数"把有领料追溯的行删了。
    """

    def setUp(self):
        import tempfile
        from pathlib import Path

        from django.core.management import call_command

        from mdm.models import ProcessRoute

        # 导出文件必须指到临时目录：命令默认写 `_deleted_dispatches.json`，
        # 跑测试会用夹具数据把它**覆盖掉**（真跑时那是 46 条历史派工的原值）。
        # 第一版就踩了这个坑：测试跑完，现场证据被测试数据顶掉了。
        self.export = str(Path(tempfile.mkdtemp()) / "deleted.json")

        self.call = call_command
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        for seq, name in enumerate(["制布", "制袋"], start=1):
            self.route.steps.create(seq=seq, name=name,
                                    workshop="fabric" if seq == 1 else "bag")
        self.wo = WorkOrder.objects.create(
            wo_no="QA-WO-RB-1", sales_order=self.order_flexo,
            product=self.p_flexo, route=None, plan_qty=Decimal("10"))
        # 一条"历史"派工单：没挂工序、没有引用 → 应被删掉重建
        self.stale = DispatchList.objects.create(
            dispatch_no="QA-DP-STALE-1", work_order=self.wo,
            workshop="bag", machine=qa_machine("bag"), plan_qty=Decimal("10"))

    def test_rebuild_then_rerun_is_stable(self):
        self.call("rebuild_dispatches", verbosity=0, export=self.export)
        self.wo.refresh_from_db()
        self.assertIsNotNone(self.wo.route_id, "工单路线没被回填")
        first = list(self.wo.dispatches.order_by("step__seq")
                     .values_list("dispatch_no", "step__name"))
        self.assertEqual([n for _no, n in first], ["制布", "制袋"])

        # 重跑：行数和单号都不许变
        self.call("rebuild_dispatches", verbosity=0, export=self.export)
        second = list(self.wo.dispatches.order_by("step__seq")
                      .values_list("dispatch_no", "step__name"))
        self.assertEqual(first, second,
                         "重跑把派工单删了重建 —— 单号变了，追溯就断了")

    def test_referenced_dispatch_is_kept(self):
        report = ReportRecord.objects.create(
            work_order=self.wo, dispatch=self.stale, qty=Decimal("1"),
            unit="个")
        self.call("rebuild_dispatches", verbosity=0, export=self.export)
        self.assertTrue(
            DispatchList.objects.filter(pk=self.stale.pk).exists(),
            "有报工记录的派工单被删了 —— 报工会变成孤儿")
        self.assertTrue(ReportRecord.objects.filter(pk=report.pk).exists())


class LegacyDispatchCountTests(WorldMixin, TestCase):
    """工单列表要能显示「派工 4 张（含 3 张历史）」。

    7 张工单在 2026-10-18 工艺重配后多出旧派工单（有领料记录不能删）。
    只显示「派工 4 张」，用户会以为系统按 4 道工序派的 —— 而它只有 1 道工序。
    所以要给一个**只读计数**（不是状态、不是新流程）：没挂工序的派工单张数。
    """

    def setUp(self):
        from dashboard.roles import sync_roles
        from mdm.models import ProcessRoute

        sync_roles()
        self.client.force_login(make_user("qa_legacy_viewer", role="生产主管"))
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.step = self.route.steps.create(seq=1, name="质检入库",
                                           workshop="bag")
        self.wo = WorkOrder.objects.create(
            wo_no="QA-WO-LEG-1", sales_order=self.order_flexo,
            product=self.p_flexo, route=self.route, plan_qty=Decimal("10"))
        DispatchList.objects.create(dispatch_no="QA-DP-LEG-NEW",
                                    work_order=self.wo, step=self.step,
                                    workshop="bag", machine=qa_machine("bag"), plan_qty=Decimal("10"))
        for i in (1, 2):
            DispatchList.objects.create(dispatch_no=f"QA-DP-LEG-OLD{i}",
                                        work_order=self.wo, workshop="bag", machine=qa_machine("bag"),
                                        plan_qty=Decimal("10"))

    def test_counts_split_new_and_legacy(self):
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        row = next(x for x in r.json()["results"] if x["wo_no"] == "QA-WO-LEG-1")
        self.assertEqual(row["dispatch_count"], 3)
        self.assertEqual(row["legacy_dispatch_count"], 2,
                         "没挂工序的旧派工单没被数出来 —— "
                         "列表会显示「派工 3 张」，而实际只有 1 道工序")


# ============================================================
# 工序级入库（两条硬约束）
# ============================================================
class StepLevelReceiptTests(WorldMixin, TestCase):
    """工序完工按配置入库；**未检品不得进可用库存**、**凹印油墨必须有出口**。

    这两条是业务侧点名的硬约束，写在《工序产出物与入库仓配置.md》末尾。
    它们都属于"结构上可能成立、但改一行代码就会破"的类型 ——
    所以必须用测试钉住，不能靠"现在是对的"。
    """

    def setUp(self):
        from mdm.models import ProcessRoute
        from wms.models import Location, Warehouse

        self.line = Warehouse.objects.create(
            code="QA-WH-LS-BAG", name="QA 制袋线边仓", wtype="line_side",
            workshop=BAG)
        self.line_loc = Location.objects.create(warehouse=self.line, code="LS-01")
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.step_bag = self.route.steps.create(
            seq=1, name="制袋", workshop=BAG,
            output_product=self.p_flexo, output_warehouse=self.line,
            output_mode="inbound")
        self.step_qc = self.route.steps.create(
            seq=2, name="质检入库", workshop=BAG,
            output_product=self.p_flexo, output_warehouse=self.wh_finished,
            output_mode="transfer")
        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="100",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        self.d_bag = DispatchList.objects.create(
            dispatch_no="QA-DP-STEP-BAG", work_order=self.wo,
            step=self.step_bag, workshop=BAG, machine=qa_machine(BAG), plan_qty=Decimal("100"))
        self.d_qc = DispatchList.objects.create(
            dispatch_no="QA-DP-STEP-QC", work_order=self.wo,
            step=self.step_qc, workshop=BAG, machine=qa_machine(BAG), plan_qty=Decimal("100"))

    def _report(self, dispatch, qty):
        from mes.services import WorkOrderService

        return WorkOrderService.report_progress(
            self.wo.pk, qty=qty, good=qty, dispatch_id=dispatch.pk, actor="qa")

    def _confirm(self, dispatch_no, executor="qa:confirm"):
        """确认入库（扫码与后台按单号是同一条实现）。"""
        from wms.models import InboundOrder
        from wms.services import receive_all_and_putaway

        order = InboundOrder.objects.get(biz_type="production",
                                         source_no=dispatch_no)
        return receive_all_and_putaway(order, actor="qa", executor=executor,
                                       ref_type="dispatch_step",
                                       ref_no=dispatch_no)

    def _apply_new(self, dispatch):
        from mes.receipt_applications import create_turnover_label, create_receipt_application
        dispatch.refresh_from_db()
        label = create_turnover_label(self.wo.pk, dispatch_id=dispatch.pk, quantity=dispatch.good_qty)
        order = create_receipt_application(self.wo.pk, dispatch_id=dispatch.pk,
            turnover_label_id=label.pk, quantity=label.quantity, request_key='test-' + dispatch.dispatch_no)
        return label, order

    def _finish_new(self, order):
        from wms.services import complete_move_task, complete_warehouse_task
        line = order.lines.get()
        task = line.tasks.get()
        if task.task_type == 'move':
            complete_move_task(task, actor='qa')
        else:
            complete_warehouse_task(task, location=line.target_location, actor='qa')
        order.refresh_from_db()
        return order

    def test_T21_uninspected_cannot_enter_available_stock(self):
        """制袋完工 → 线边仓 100；可用量 **0**；质检入库转完 → 可用量 100。

        为什么"可用量 0"这一条要单独测：`finished_stock_available` 现在按
        `warehouse.wtype='finished'` 过滤，结构上本来就成立 ——
        但只要有人把它改成"按物料汇总"或"把 line_side 也算上"，
        未检品就会进发货候选，而**发货不会报错**，只是把没检的货发出去。
        """
        from om.services import finished_stock_available
        from wms.models import Inventory

        self._report(self.d_bag, 100)

        # 2026-10-26 新口径：完工**只建单**，货还在收货区 —— 线边仓此时是空的。
        # 这一条同时说明"没扫码之前，任何可用量都不会出现"，比原来多挡一层。
        self.assertFalse(
            Inventory.objects.filter(material_code=self.p_flexo.code,
                                     location=self.line_loc).exists(),
            "还没确认入库，线边仓就已经有货了")

        label, bag_order = self._apply_new(self.d_bag)
        self._finish_new(bag_order)

        bag_stock = Inventory.objects.get(material_code=self.p_flexo.code,
                                          location=self.line_loc)
        self.assertEqual(float(bag_stock.quantity), 100.0)
        self.assertEqual(
            float(finished_stock_available(self.p_flexo.code)), 0.0,
            "线边仓（待检）的成品被算进了可用库存 —— 未检品会被发走")

        self._report(self.d_qc, 100)
        self.assertEqual(float(finished_stock_available(self.p_flexo.code)), 0.0)
        label, qc_order = self._apply_new(self.d_qc)
        self._finish_new(qc_order)
        self.assertEqual(
            float(finished_stock_available(self.p_flexo.code)), 100.0,
            "质检入库转库后成品仓仍不可用（转库没生效）")

    def test_T22_no_double_receipt_into_finished(self):
        """两道工序都完工、工单也完工 → 成品仓只有 100，不是 200。

        工单完工时原来会整体再入一次成品仓。工序级入库接管后必须互斥，
        否则"仓库里凭空多 100 件"——而且多出来的那 100 件不会报任何错。
        """
        from mes.handlers import receive_for_work_order
        from om.services import finished_stock_available

        self._report(self.d_bag, 100)
        # 制袋完工不入库 ⇒ 线边仓没货 ⇒ 质检入库没有可转的货。
        # 所以必须先把制袋那批收货（现场就是"先扫码上架，再检"）。
        label, bag_order = self._apply_new(self.d_bag)
        self._finish_new(bag_order)
        self._report(self.d_qc, 100)
        label, qc_order = self._apply_new(self.d_qc)
        self._finish_new(qc_order)
        # 报工走的是服务层，内存里的 self.wo 是旧值；不刷新会读到"良品 0"
        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.good_qty), 100.0,
                         "工单良品数应等于最后一道工序（质检入库）的报工量，"
                         "不是四道工序累加")
        _, err = receive_for_work_order(self.wo, actor="qa")
        self.assertIn("工序级入库", err)
        self.assertEqual(float(finished_stock_available(self.p_flexo.code)),
                         100.0, "整体入库又加了一遍，成品仓翻倍")


class StepBackflushTests(WorldMixin, TestCase):
    """凹印不入库，但吃油墨 —— 报工必须倒扣，否则油墨只进不出。"""

    def setUp(self):
        from mdm.models import Bom, ProcessRoute
        from wms.models import (Inventory, Location, MovementType,
                                StockMovement, Warehouse)

        self.raw = Warehouse.objects.create(
            code="QA-WH-RAW2", name="QA 原料仓", wtype="raw")
        self.raw_loc = Location.objects.create(warehouse=self.raw, code="R-01")
        StockMovement.objects.create(
            movement_no="QA-MV-INK", material_code="QA-M-INK",
            location=self.raw_loc, mtype=MovementType.INBOUND,
            quantity=Decimal("10"), ref_type="seed", operator="qa")
        Inventory.objects.create(material_code="QA-M-INK", location=self.raw_loc,
                                 quantity=Decimal("10"), unit="kg")

        # 2026-10-27：倒扣改成**按工序**扣，所以夹具必须把"这行料在哪道工序吃"
        # 标出来 —— 这正是这次改动的核心语义。`Operation` 由迁移 0024 建成，
        # 测试库里已经有了（6 条），这里直接取。
        from mdm.models import Operation

        print_op = Operation.objects.get(code="PRINT")

        # BOM：根行 1 万个成品，叶子「凹版油墨」2 kg（损耗 0），挂在「凹印」下
        root = Bom.objects.create(product=self.p_flexo, quantity=Decimal("1"))
        Bom.objects.create(product=self.p_flexo, parent=root,
                           material_code="QA-M-INK", material_name="凹版油墨",
                           quantity=Decimal("2"), unit="kg",
                           operation=print_op)
        root.header.audit('qa')  # Production consumption requires an approved version.

        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.step = self.route.steps.create(
            seq=1, name="凹印", workshop=FLEXO, output_mode="none",
            operation=print_op)
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="1",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        self.d = DispatchList.objects.create(
            dispatch_no="QA-DP-PRINT", work_order=self.wo, step=self.step,
            workshop=FLEXO, machine=qa_machine(FLEXO), plan_qty=Decimal("1"))

    def test_T23b_skips_backflush_when_material_already_issued(self):
        """**已有执行完成的领料单 → 倒扣必须不生效**（这条分支的"否"方向）。

        为什么这条必须存在：`_backflush_materials` 里有一句
        `if already_issued: return`，而它此前**没有任何测试走过**。
        一个没有守卫的分支，等于没有这个分支 —— 谁把这段删了都不会红。

        它守的业务含义：料耗的**正主是领料单**，倒扣只是"没领料时补一笔"。
        若边界失效，同一批料会被扣两次，而账面上看不出任何异常。
        """
        from mds.models import MaterialDispatch
        from wms.models import Inventory, StockMovement

        MaterialDispatch.objects.create(
            dispatch_no="QA-MD-DONE-1", request_no="QA-LA-DONE-1",
            biz_type="issue", direction="out",
            source_type="dispatch", source_no=self.d.dispatch_no,
            workshop=FLEXO, warehouse=self.raw,
            material_code="QA-M-INK", material_name="凹版油墨",
            unit="kg", qty=Decimal("2.00"), executed_qty=Decimal("2.00"), status="done")

        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=1, good=1, dispatch_id=self.d.pk, actor="qa")

        ink = Inventory.objects.get(material_code="QA-M-INK",
                                    location=self.raw_loc)
        self.assertEqual(float(ink.quantity), 10.0,
                         "已有领料单却仍然倒扣 → 同一批料被扣两次")
        self.assertEqual(
            StockMovement.objects.filter(ref_no=self.d.dispatch_no).count(), 0,
            "已有领料单却产生了倒扣流水")

    def test_cancelled_dispatch_with_execution_does_not_backflush_again(self):
        from mds.models import MaterialDispatch
        from mes.services import WorkOrderService
        MaterialDispatch.objects.create(
            dispatch_no='QA-MD-CANCELLED', request_no='QA-LA-CANCELLED',
            biz_type='issue', direction='out', source_type='dispatch', source_no=self.d.dispatch_no,
            workshop=FLEXO, warehouse=self.raw, material_code='QA-M-INK',
            material_name='凹版油墨', unit='kg', qty=Decimal('2'),
            executed_qty=Decimal('1'), status='cancelled')
        result = WorkOrderService.report_progress(self.wo.pk, qty=1, good=1, dispatch_id=self.d.pk, actor='qa')
        self.assertEqual(Inventory.objects.get(material_code='QA-M-INK', location=self.raw_loc).quantity, Decimal('10'))
        self.assertFalse(StockMovement.objects.filter(ref_no=self.d.dispatch_no).exists())
        self.assertFalse(result.backflush_notice['ok'])
        self.assertIn('已有调度领料', result.backflush_notice['reason'])

    def test_T23_print_step_consumes_ink(self):
        """凹印完工：入库单 0 张，油墨库存必须减少。

        "不入库"不等于"什么都不做"：它消耗油墨。只进不出的话，油墨库存会
        永久虚高，而且**不会报错** —— 没人对账就永远发现不了。
        """
        from wms.models import Inventory, MovementType, StockMovement
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=1, good=1, dispatch_id=self.d.pk, actor="qa")

        self.assertFalse(
            StockMovement.objects.filter(ref_no=self.d.dispatch_no,
                                         mtype=MovementType.INBOUND).exists(),
            "凹印产出了入库单 —— 它没有产出物，不该入库")
        ink = Inventory.objects.get(material_code="QA-M-INK",
                                    location=self.raw_loc)
        self.assertEqual(float(ink.quantity), 8.0,
                         f"凹印完工后油墨没被扣减（{ink.quantity}），只进不出")


class StepReceiptViaDocumentsTests(WorldMixin, TestCase):
    """收编后：工序完工**必须**经过"单据 + 任务"，且任务自动完成。

    这是"必须变"那一栏的正向证明 —— 基线只说明"收编前是 0"，
    这里说明"收编后是 1，而且那 1 张单/1 条任务真的跑完了"。
    """

    def setUp(self):
        from mdm.models import ProcessRoute
        from wms.models import Location, Warehouse

        self.line_wh = Warehouse.objects.create(
            code="QA-DOC-LS", name="QA 制袋线边仓", wtype="line_side",
            workshop=BAG)
        self.line_loc = Location.objects.create(warehouse=self.line_wh,
                                                code="DOC-LS-01")
        self.fin_wh = Warehouse.objects.create(
            code="QA-DOC-FIN", name="QA 成品仓", wtype="finished")
        self.fin_loc = Location.objects.create(warehouse=self.fin_wh,
                                               code="DOC-FIN-01")
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.s_bag = self.route.steps.create(
            seq=1, name="制袋", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.line_wh, output_mode="inbound")
        self.s_qc = self.route.steps.create(
            seq=2, name="质检入库", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.fin_wh, output_mode="transfer")
        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="100",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        self.d_bag = DispatchList.objects.create(
            dispatch_no="QA-DOC-BAG", work_order=self.wo, step=self.s_bag,
            workshop=BAG, machine=qa_machine(BAG), plan_qty=Decimal("100"))
        self.d_qc = DispatchList.objects.create(
            dispatch_no="QA-DOC-QC", work_order=self.wo, step=self.s_qc,
            workshop=BAG, machine=qa_machine(BAG), plan_qty=Decimal("100"))

    def test_retired_output_is_not_advertised_as_retryable(self):
        from mes.models import DispatchStatus
        from mes.serializers import DispatchListSerializer

        self.d_bag.status = DispatchStatus.DONE
        self.d_bag.good_qty = Decimal('10')
        self.d_bag.save(update_fields=['status', 'good_qty'])
        self.assertFalse(DispatchListSerializer(self.d_bag).data['can_retry_output'])

    def test_batch_output_creates_distinct_inbound_lines(self):
        from common.dicts import label_of
        from mes.handlers import receive_for_step_report
        from mes.models import QualityBatch, ReportRecord
        from wms.models import InboundOrder
        unit = label_of("uom", self.p_flexo.unit)
        for number, qty in (("LOT-A", 6), ("LOT-B", 4)):
            batch = QualityBatch.objects.create(work_order=self.wo, dispatch=self.d_bag,
                                                batch_no=number, quantity=qty, unit=unit)
            ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_bag, quality_batch=batch,
                                        qty=qty, good_qty=qty, unit=unit)
        self.d_bag.good_qty = self.d_bag.done_qty = 10
        self.d_bag.save(update_fields=["good_qty", "done_qty"])
        result = receive_for_step_report(self.d_bag, "qa")
        self.assertTrue(result["output"]["ok"], result)
        order = InboundOrder.objects.get(source_no=self.d_bag.dispatch_no)
        self.assertEqual(set(order.lines.values_list("batch_no", "plan_qty")),
                         {("LOT-A", Decimal("6")), ("LOT-B", Decimal("4"))})
        from wms.models import Inventory
        self._confirm(self.d_bag.dispatch_no)
        self.assertEqual(set(Inventory.objects.filter(location=self.line_loc).values_list("batch_no", "quantity")),
                         {("LOT-A", Decimal("6")), ("LOT-B", Decimal("4"))})
        self._confirm(self.d_bag.dispatch_no)
        self.assertEqual(Inventory.objects.filter(location=self.line_loc).count(), 2)

    def test_unbatched_output_rejects_different_report_unit(self):
        from mes.handlers import receive_for_step_report
        from mes.models import ReportRecord
        from wms.models import InboundOrder
        self.d_bag.good_qty = self.d_bag.done_qty = 10
        self.d_bag.save(update_fields=['good_qty', 'done_qty'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_bag,
                                    qty=10, good_qty=10, unit='kg')
        result = receive_for_step_report(self.d_bag, 'qa')
        self.assertFalse(result['output']['ok'])
        self.assertIn('单位不一致', result['output']['reason'])
        self.assertFalse(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())

    def test_work_order_output_rejects_different_report_unit(self):
        from mes.handlers import _work_order_output_lots
        from mes.models import ReportRecord
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc,
                                    qty=10, good_qty=10, unit='kg')
        with self.assertRaisesRegex(ValueError, '单位不一致'):
            _work_order_output_lots(self.wo, Decimal('10'))

    def test_batch_transfer_preserves_source_and_destination_lots(self):
        from common.dicts import label_of
        from mes.handlers import receive_for_step_report
        from mes.models import QualityBatch, ReportRecord
        from wms.models import Inventory, TransferOrder
        from wms.services import wms_service
        unit = label_of("uom", self.p_flexo.unit)
        for number, qty in (("LOT-A", 6), ("LOT-B", 4)):
            wms_service.inbound(self.p_flexo.code, self.line_loc, qty, batch_no=number,
                                unit=unit, workshop=BAG, operator="qa")
            batch = QualityBatch.objects.create(work_order=self.wo, dispatch=self.d_qc,
                                                batch_no=number, quantity=qty, unit=unit)
            ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, quality_batch=batch,
                                        qty=qty, good_qty=qty, unit=unit)
        self.d_qc.good_qty = self.d_qc.done_qty = 10
        self.d_qc.save(update_fields=["good_qty", "done_qty"])
        result = receive_for_step_report(self.d_qc, "qa")
        self.assertTrue(result["output"]["ok"], result)
        orders = TransferOrder.objects.filter(source_no=self.d_qc.dispatch_no)
        self.assertEqual(orders.count(), 2)
        self.assertEqual({item for order in orders for item in order.lines.values_list("batch_no", "moved_qty")},
                         {("LOT-A", Decimal("6")), ("LOT-B", Decimal("4"))})
        self.assertEqual(set(Inventory.objects.filter(location=self.fin_loc).values_list("batch_no", "quantity")),
                         {("LOT-A", Decimal("6")), ("LOT-B", Decimal("4"))})

    def test_batch_transfer_rolls_back_all_if_one_lot_missing(self):
        from common.dicts import label_of
        from mes.handlers import receive_for_step_report
        from mes.models import QualityBatch, ReportRecord
        from wms.models import Inventory, TransferOrder
        from wms.services import wms_service
        unit = label_of("uom", self.p_flexo.unit)
        wms_service.inbound(self.p_flexo.code, self.line_loc, 6, batch_no="LOT-A", unit=unit, workshop=BAG)
        for number, qty in (("LOT-A", 6), ("LOT-B", 4)):
            batch = QualityBatch.objects.create(work_order=self.wo, dispatch=self.d_qc,
                                                batch_no=number, quantity=qty, unit=unit)
            ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, quality_batch=batch,
                                        qty=qty, good_qty=qty, unit=unit)
        self.d_qc.good_qty = self.d_qc.done_qty = 10
        self.d_qc.save(update_fields=["good_qty", "done_qty"])
        with self.assertRaises(ValueError):
            receive_for_step_report(self.d_qc, "qa")
        self.assertFalse(TransferOrder.objects.filter(source_no=self.d_qc.dispatch_no).exists())
        self.assertEqual(Inventory.objects.get(location=self.line_loc, batch_no="LOT-A").quantity, Decimal("6"))
        self.assertFalse(Inventory.objects.filter(location=self.fin_loc).exists())

    def test_batch_output_rejects_unlinked_good_report(self):
        from common.dicts import label_of
        from mes.handlers import receive_for_step_report
        from mes.models import QualityBatch, ReportRecord
        from wms.models import InboundOrder
        unit = label_of("uom", self.p_flexo.unit)
        batch = QualityBatch.objects.create(work_order=self.wo, dispatch=self.d_bag,
                                            batch_no="LOT-A", quantity=6, unit=unit)
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_bag, quality_batch=batch,
                                    qty=6, good_qty=6, unit=unit)
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_bag, qty=4, good_qty=4, unit=unit)
        self.d_bag.good_qty = self.d_bag.done_qty = 10
        self.d_bag.save(update_fields=["good_qty", "done_qty"])
        result = receive_for_step_report(self.d_bag, "qa")
        self.assertFalse(result["output"]["ok"])
        self.assertIn("未关联批次", result["output"]["reason"])
        self.assertFalse(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())

    def test_batch_output_rejects_mixed_or_inconsistent_units(self):
        from mes.handlers import receive_for_step_report
        from mes.models import QualityBatch, ReportRecord
        from wms.models import InboundOrder
        batch = QualityBatch.objects.create(work_order=self.wo, dispatch=self.d_bag,
                                            batch_no="BAD-UNIT", quantity=10, unit="错误单位")
        self.d_bag.good_qty = self.d_bag.done_qty = 10
        self.d_bag.save(update_fields=["good_qty", "done_qty"])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_bag, quality_batch=batch,
                                    qty=10, good_qty=10, unit="错误单位")
        result = receive_for_step_report(self.d_bag, "qa")
        self.assertFalse(result["output"]["ok"])
        self.assertIn("单位不一致", result["output"]["reason"])
        self.assertFalse(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())

    def _report(self, dispatch, qty):
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=qty, good=qty, dispatch_id=dispatch.pk, actor="qa")

    def _confirm(self, dispatch_no, executor="qa:confirm"):
        """确认入库 —— 与**扫码/后台按单号**是同一条实现（2026-10-26 收口）。"""
        from wms.models import InboundOrder
        from wms.services import receive_all_and_putaway

        order = InboundOrder.objects.get(biz_type="production",
                                         source_no=dispatch_no)
        return receive_all_and_putaway(order, actor="qa", executor=executor,
                                       ref_type="dispatch_step",
                                       ref_no=dispatch_no)

    _apply_new = StepLevelReceiptTests._apply_new
    _finish_new = StepLevelReceiptTests._finish_new

    def test_inbound_step_creates_order_but_stock_untouched(self):
        from wms.models import InboundOrder
        self._report(self.d_bag, 100)
        self.assertFalse(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())
        label, order = self._apply_new(self.d_bag)
        self.assertEqual(order.status, 'confirmed')
        line = order.lines.get()
        self.assertEqual(line.received_qty, 0)
        self.assertEqual(line.putaway_qty, 0)
        self.assertEqual(line.tasks.count(), 1)
        self.assertFalse(Inventory.objects.filter(material_code=self.p_flexo.code, location=self.line_loc).exists())

    def test_confirm_inbound_puts_stock_in(self):
        self._report(self.d_bag, 100)
        label, order = self._apply_new(self.d_bag)
        line = order.lines.get()
        self.assertEqual(line.received_qty, 0)
        self._finish_new(order)
        order.refresh_from_db(); line.refresh_from_db()
        self.assertEqual(order.status, 'done')
        self.assertEqual(line.received_qty, 100)
        self.assertEqual(line.putaway_qty, 100)
        self.assertEqual(line.tasks.get().status, 'done')
        self.assertEqual(Inventory.objects.get(material_code=self.p_flexo.code, location=self.line_loc).quantity, 100)
        mv = StockMovement.objects.get(ref_no=self.d_bag.dispatch_no, mtype='inbound')
        self.assertEqual(mv.ref_type, 'dispatch_step')
        from wms.services import complete_warehouse_task
        with self.assertRaises(ValueError):
            complete_warehouse_task(line.tasks.get(), location=self.line_loc, actor='qa')
        self.assertEqual(Inventory.objects.get(material_code=self.p_flexo.code, location=self.line_loc).quantity, 100)

    def test_qc_step_creates_transfer_order_and_finishes_task(self):
        self._report(self.d_bag, 100)
        _, order = self._apply_new(self.d_bag)
        self._finish_new(order)
        self._report(self.d_qc, 100)
        self.assertFalse(Inventory.objects.filter(material_code=self.p_flexo.code, location=self.fin_loc).exists())
        _, transfer = self._apply_new(self.d_qc)
        self.assertEqual(Inventory.objects.get(material_code=self.p_flexo.code, location=self.line_loc).quantity, 100)
        self._finish_new(transfer)
        self.assertEqual(Inventory.objects.get(material_code=self.p_flexo.code, location=self.fin_loc).quantity, 100)
        self.assertEqual(Inventory.objects.get(material_code=self.p_flexo.code, location=self.line_loc).quantity, 0)

    def test_repeat_report_does_not_create_second_order(self):
        from mes.receipt_applications import create_receipt_application
        from wms.models import InboundOrder
        self._report(self.d_bag, 100)
        label, order = self._apply_new(self.d_bag)
        repeat = create_receipt_application(self.wo.pk, dispatch_id=self.d_bag.pk,
            turnover_label_id=label.pk, quantity=100, request_key='test-' + self.d_bag.dispatch_no)
        self.assertEqual(order.pk, repeat.pk)
        self.assertEqual(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).count(), 1)

    def test_prior_outbound_does_not_hide_missing_output(self):
        from mes.handlers import receive_for_step_report
        from wms.models import InboundOrder, MovementType, StockMovement

        self.d_bag.good_qty = self.d_bag.done_qty = Decimal('10')
        self.d_bag.save(update_fields=['good_qty', 'done_qty'])
        StockMovement.objects.create(movement_no='QA-OLD-BACKFLUSH',
            material_code='QA-OLD-RAW', location=self.line_loc,
            mtype=MovementType.OUTBOUND, quantity=Decimal('1'),
            ref_type='dispatch_step', ref_no=self.d_bag.dispatch_no)
        result = receive_for_step_report(self.d_bag, actor='qa')
        self.assertFalse(result['backflush']['ok'])
        self.assertIn('核对', result['backflush']['reason'])
        self.assertTrue(result['output']['ok'])
        self.assertEqual(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).count(), 1)
        receive_for_step_report(self.d_bag, actor='qa')
        self.assertEqual(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).count(), 1)
        self.assertEqual(StockMovement.objects.filter(ref_no=self.d_bag.dispatch_no,
                                                       mtype=MovementType.OUTBOUND).count(), 1)

    def test_retry_output_api_requires_done_and_creates_only_one_order(self):
        from common.tests import make_user
        from wms.models import InboundOrder
        user = make_user('qa_retry_output')
        user.is_superuser = True
        user.save(update_fields=['is_superuser'])
        self.client.force_login(user)
        url = f'/api/v1/mes/dispatches/{self.d_bag.pk}/retry-output/'
        self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 410)
        self._report(self.d_bag, 100)
        self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 410)
        self.assertFalse(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())
        _, order = self._apply_new(self.d_bag)
        self.assertEqual(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).count(), 1)


class ProgressConsistencyTests(WorldMixin, TestCase):
    """进度的三条一致性守卫（用户报"进度不跟着数据走"的根因）。"""

    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)
        self.d = DispatchList.objects.create(
            dispatch_no="QA-PC-01", work_order=self.wo, workshop=FLEXO, machine=qa_machine(FLEXO),
            plan_qty=Decimal("100"))

    def test_finish_rejects_zero_output(self):
        """`running → done` 且 done_qty=0 必须被拒（原来是能完工的后门）。

        后门比 assigned→done 更隐蔽：actual_start 有值，看起来真开过工。
        """
        from mes.models import IllegalTransition, WoStatus  # noqa: F401

        self.d.assign()
        self.d.save()
        self.d.claim("qa")
        self.d.save()
        self.assertEqual(self.d.status, "running")
        with self.assertRaises(IllegalTransition) as cm:
            self.d.finish()
        self.assertIn("一件都没报工", str(cm.exception))
        # 文案里的两个操作必须都能做：删除派工单 / 先报工
        self.assertIn("删除该派工单", str(cm.exception))
        self.assertIn("请先报工", str(cm.exception))
        self.d.refresh_from_db()
        self.assertEqual(self.d.status, "running", "被拒之后状态不该变")

    def test_report_requires_dispatch_when_dispatched(self):
        """有派工单却不指定 dispatch_id → 报错（视图里映射成 400）。

        允许不传的话，产量只加在工单上：工单 100%、派工单全 0%，
        而两边都不报错 —— 看起来只是"进度没刷新"。
        """
        from mes.services import WorkOrderService

        with self.assertRaises(ValueError) as cm:
            WorkOrderService.report_progress(self.wo.pk, qty=10, good=10,
                                             actor="qa")
        self.assertIn("报工必须指定是哪一张派工单", str(cm.exception))

    def test_report_with_dispatch_updates_dispatch_progress(self):
        """给了 dispatch_id → 派工单 done_qty 与进度都要涨（正方向）。"""
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(self.wo.pk, qty=40, good=40,
                                         dispatch_id=self.d.pk, actor="qa")
        self.d.refresh_from_db()
        self.assertEqual(float(self.d.done_qty), 40.0)
        self.assertEqual(self.d.progress_pct, 40.0)

    def test_report_without_dispatch_allowed_when_not_dispatched(self):
        """**还没派工**的工单允许整批报工（兼容场景，别一刀切）。"""
        from mes.services import WorkOrderService

        wo2 = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                              with_dispatch=False)
        WorkOrderService.report_progress(wo2.pk, qty=10, good=10, actor="qa")
        wo2.refresh_from_db()
        self.assertEqual(float(wo2.finished_qty), 10.0)


class DispatchMachineGuardTests(WorldMixin, TestCase):
    """派工单绑机台：`assign()` 和 `claim()` 都要求机台。

    用户规则是「派工单绑机台才有生产动作」。这条规则原来只写在文档里：
    `claim()` 一行校验都没有，于是无机台的派工单能一路开工 → 领料 → 报工 →
    入库，全部发生在"不知道在哪台机器上"的单上，而账面完全正常。

    ⚠ 2026-10-22 口径再次收紧（业务方裁定）：
      旧口径：`assign()` 可以无机台（"活先派到班组，机台稍后落实到设备"）。
      新口径：**已派工必须有设备** —— "生产工单按工序分配到设备才能成功生成派工单"。
      所以下面凡是"无机台 + assigned"的夹具都**改掉了**（那种组合现在是非法数据，
      数据库层有 CheckConstraint 会直接拒绝），改成从 pending 起步。
      约束本身的正反向用例在 mes/tests_dispatch_machine.py。
    """

    def setUp(self):
        from mdm.models import Machine

        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                                  with_dispatch=False)
        self.machine = Machine.objects.create(
            code="QA-GUARD-M1", name="柔印 1 号机", workshop=FLEXO)
        self.other_machine = Machine.objects.create(
            code="QA-GUARD-M2", name="制袋 1 号机", workshop=BAG)

    def _dispatch(self, machine=None, workshop=FLEXO):
        from mes.models import DispatchList

        # 默认状态 pending（模型默认值）：这是"没有机台"唯一合法的落点。
        return DispatchList.objects.create(
            dispatch_no=f"QA-GUARD-{DispatchList.objects.count() + 1:03d}",
            work_order=self.wo, workshop=workshop, machine=machine,
            plan_qty=Decimal("10"))

    def test_claim_without_machine_rejected(self):
        """① 无机台不能开工，且状态**没被改掉**（还是待派工）。

        夹具说明：这张单只能是 pending —— 新口径下"assigned + 无机台"根本
        写不进数据库，所以"点了开工"的正确画像是
        "一张还没派到机台的待派工单被点了开工"。
        claim() 的机台守卫排在状态机之前，所以抛的是"还没指定机台"，
        而不是"待派工 → 执行中 非法流转"（后者会盖住真正的原因）。
        """
        from mes.models import IllegalTransition

        d = self._dispatch(machine=None)
        self.assertEqual(d.status, "pending")
        with self.assertRaises(IllegalTransition) as cm:
            d.claim("张三")
        message = str(cm.exception)
        self.assertIn("还没指定机台", message)
        # 文案指向的操作必须真的存在：派工单 PATCH 能改 machine（见 WRITABLE_FIELDS）
        self.assertIn("请先在派工单上选择机台", message)
        d.refresh_from_db()
        self.assertEqual(d.status, "pending", "被拒之后状态不该变成 running")
        self.assertIsNone(d.actual_start, "被拒之后不该记实际开始时间")

    def test_claim_with_machine_from_other_workshop_rejected(self):
        """② 跨车间开工被拒，且文案用中文车间名（不把 fabric/print 甩给用户）。"""
        from mes.models import IllegalTransition

        d = self._dispatch(machine=self.other_machine)
        d.assign()
        d.save()
        with self.assertRaises(IllegalTransition) as cm:
            d.claim("张三")
        message = str(cm.exception)
        self.assertIn("柔印车间", message)
        self.assertIn("制袋车间", message)
        self.assertIn("不能跨车间开工", message)
        # 反向断言：不许把码直接甩出来
        self.assertNotIn("FLEXO", message)
        self.assertNotIn("BAG", message)
        d.refresh_from_db()
        self.assertEqual(d.status, "assigned")

    def test_claim_with_correct_machine_succeeds(self):
        """③ 正方向：有机台且车间一致 → 正常开工（别只顾加守卫把正常路径堵了）。"""
        d = self._dispatch(machine=self.machine)
        d.assign()
        d.save()
        d.claim("张三")
        d.save()
        d.refresh_from_db()
        self.assertEqual(d.status, "running")
        self.assertIsNotNone(d.actual_start)
        self.assertEqual(d.operator_name, "张三")

    def test_assign_without_machine_rejected(self):
        """④ `assign()` 无机台必须被拒 —— 这条断言在 2026-10-22 **反过来了**。

        原来的用例叫 `test_assign_without_machine_still_allowed`，
        断言"派工时可以不给机台，那是合法中间态"。业务方裁定后这个口径作废：
        已派工必须有设备。断言反向不是"跟着实现改测试"，而是**业务口径变了** ——
        如果哪天有人把这道守卫去掉，这条会红，提醒他先说服业务方。
        """
        from mes.models import IllegalTransition

        d = self._dispatch(machine=None)
        with self.assertRaises(IllegalTransition) as cm:
            d.assign()
        self.assertIn("没有指定机台", str(cm.exception))
        d.refresh_from_db()
        self.assertEqual(d.status, "pending")
        self.assertIsNone(d.machine_id)

    def test_dispatch_patch_can_set_machine(self):
        """⑤ 报错文案说"先在派工单上选择机台"—— 这个操作必须真的存在。

        用 PATCH 实测：给待派工单改 machine 成功，之后 assign + claim 都通。
        如果哪天 PATCH 的 machine 被移出白名单，这条会红，
        提示那句文案已经指向一个不存在的操作。
        """
        from django.contrib.auth.models import User

        from common.models import UserWorkshop
        from dashboard.roles import sync_roles

        sync_roles()
        user = User.objects.create_user("qa_guard_patch", password="x",
                                        is_staff=True)
        # 派工单列表走 scoped(workshop)：没有本车间授权会 404（看不到这张单）
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        user.groups.add(__import__("django.contrib.auth.models",
                                   fromlist=["Group"]).Group.objects.get(name="车间主任"))
        self.client.force_login(user)

        d = self._dispatch(machine=None)
        r = self.client.patch(f"/api/v1/mes/dispatches/{d.pk}/",
                              {"machine": self.machine.pk},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        d.refresh_from_db()
        self.assertEqual(d.machine_id, self.machine.pk)
        # 设好机台之后才能派工、才能开工（新口径：机台是派工的前提）
        d.assign()
        d.save()
        self.assertEqual(d.status, "assigned")
        d.claim("张三")
        self.assertEqual(d.status, "running")


# ============================================================
# 派工状态（2026-10-19：父行「派工车间」列换成「派工状态」）
# ============================================================
class DispatchStatusTests(WorldMixin, TestCase):
    """工单「派工状态」四态。

    为什么是四态而不是三态
    ----------------------
    待派工 / 部分派工 / 完全派工 之外多一个 **超派**。
    超派在正常流程里会被 WorkOrder.dispatch_from_work_order 当场拒绝，
    但它仍可能从历史数据、两人并发派工、或直接改库产生。
    把它并进「完全派工」等于把异常藏起来 —— 现场看列表会以为
    "计划 100 / 已派 120" 是正常的，而多出的 20 会实打实变成库存差异。

    判据是"已派计划量之和 vs 计划量"，**不是数张数**：
    一张 50 的派工单和一张 322 的派工单都是一张，张数答不了"派够了没有"。

    为什么直接测序列化器而不走 HTTP
    ------------------------------
    判据本身是纯函数；走接口只会让失败信息变成"列表某一行不对"。
    HTTP 层另有一条 test_list_api_exposes_fields，专门守"字段真的下发了"
    —— 判据写对但字段名拼错，前端拿到的就是一片空。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_zhuguan", role="生产主管")
        self.client.force_login(self.user)
        # with_dispatch=False：夹具不自动补那张"表示车间归属"的派工单，
        # 否则它已经占掉了一部分计划量，四个状态的起点就对不齐了
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                                  with_dispatch=False)

    def _mk(self, qty, suffix=""):
        """直接建派工单（绕开 HTTP 的防超派校验，正是为了造"超派"）。"""
        n = DispatchList.objects.count() + 1
        return DispatchList.objects.create(
            dispatch_no=f"QA-DS-{n:04d}{suffix}",
            work_order=self.wo, workshop=FLEXO, machine=qa_machine(FLEXO),
            plan_qty=Decimal(qty), status="assigned")

    def _ser(self):
        from mes.serializers import WorkOrderSerializer

        return WorkOrderSerializer(self.wo).data

    def test_none_when_no_dispatch(self):
        d = self._ser()
        self.assertEqual(d["dispatch_status"], "none")
        self.assertEqual(d["dispatch_status_display"], "待派工")
        self.assertEqual(Decimal(str(d["dispatched_qty"])), Decimal("0"))

    def test_partial_when_below_plan(self):
        self._mk("40")
        d = self._ser()
        self.assertEqual(d["dispatch_status"], "partial")
        self.assertEqual(d["dispatch_status_display"], "部分派工")

    def test_full_when_reaches_plan(self):
        self._mk("40", suffix="a")
        self._mk("60", suffix="b")
        d = self._ser()
        self.assertEqual(d["dispatch_status"], "full")
        self.assertEqual(d["dispatch_status_display"], "完全派工")

    def test_full_actually_accumulates(self):
        """两张单必须**相加**才算 100：逐张比较会得出错误结论，
        Count(distinct) 与 Sum 混用翻倍也会在这里露出来（会变成 200 -> over）。"""
        self._mk("40", suffix="a")
        self._mk("60", suffix="b")
        self.assertEqual(Decimal(str(self._ser()["dispatched_qty"])),
                         Decimal("100"))

    def test_over_when_exceeds_plan(self):
        self._mk("120")
        d = self._ser()
        self.assertEqual(d["dispatch_status"], "over")
        self.assertEqual(d["dispatch_status_display"], "超派")

    def test_zero_plan_is_not_over(self):
        """计划量为 0 的异常工单不该因为 "0 > 0" 被标成超派。

        这类工单本身就不该存在，但库是允许的；如果判据写成
        `done > plan` 而不先拦 plan<=0，一张空工单只要派了工就永远显示"超派"。
        """
        self.wo.plan_qty = Decimal("0")
        self.wo.save(update_fields=["plan_qty"])
        self._mk("10")
        self.assertEqual(self._ser()["dispatch_status"], "full")

    def test_list_api_exposes_fields(self):
        self._mk("40")
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        row = next(x for x in rows if x["id"] == self.wo.pk)
        self.assertEqual(row["dispatch_status"], "partial")
        self.assertEqual(row["dispatch_status_display"], "部分派工")
        self.assertEqual(Decimal(str(row["dispatched_qty"])), Decimal("40"))

    def test_remaining_qty_closes_the_loop(self):
        """计划产量 - 已派单量 = 剩余派单量，三列必须闭环。

        用户实测场景（2026-10-19）：工单 322 / 派工单 322，开工前把派工单
        改成 300 之后，界面上看不出"还剩 22 没派" —— 这 22 既不会再派、
        也不会被计划修掉，成了没人管的尾巴。三个数并排摆出来，缺口才看得见。
        """
        self.wo.plan_qty = Decimal("322")
        self.wo.save(update_fields=["plan_qty"])
        self._mk("300")
        d = self._ser()
        self.assertEqual(Decimal(str(d["plan_qty"])), Decimal("322"))
        self.assertEqual(Decimal(str(d["dispatched_qty"])), Decimal("300"))
        self.assertEqual(Decimal(str(d["dispatch_remaining_qty"])), Decimal("22"),
                         "剩余派单量 = 计划产量 - 已派单量")
        self.assertEqual(d["dispatch_status"], "partial",
                         "还剩 22 没派 -> 部分派工（与剩余量口径一致）")

    def test_remaining_qty_negative_when_over(self):
        """超派时剩余量是**负数**，不夹成 0。

        夹成 0 会让"超了 20"和"刚好派完"长得一模一样，
        而这两种情况要采取的动作完全不同（一个要删派工单，一个不用动）。
        """
        self._mk("120")            # 计划 100
        d = self._ser()
        self.assertEqual(Decimal(str(d["dispatch_remaining_qty"])), Decimal("-20"))
        self.assertEqual(d["dispatch_status"], "over")

    def test_remaining_qty_zero_when_exactly_matched(self):
        self._mk("100")
        d = self._ser()
        self.assertEqual(Decimal(str(d["dispatch_remaining_qty"])), Decimal("0"))
        self.assertEqual(d["dispatch_status"], "full")

    def test_dispatched_qty_uses_annotation(self):
        """已派数量必须优先用 annotate 带出的值，不能退化成按行查库。

        为什么用"给对象挂属性"来测，而不是数 SQL 条数
        ------------------------------------------
        数 SQL 会被**既有**的 N+1 干扰：`report_count`（source="reports.count"）
        和入库数量的三个 SUM 目前仍是按行查的（20 行 ≈ 60+ 条查询）。
        那些不在本次改动范围内，数出来的红会指向别处，让人误以为新字段有问题
        —— 这正是"否定侧断言首跑红要先定位标记落点"的典型场景。
        这里直接守契约：挂了 annotate 属性就必须用属性。

        （既有 N+1 已记入挂账，见 mes/serializers.py 的注释。）
        """
        self._mk("40")
        self.wo.dispatched_qty = Decimal("77")   # 模拟列表接口 annotate 的结果
        d = self._ser()
        self.assertEqual(Decimal(str(d["dispatched_qty"])), Decimal("77"),
                         "有 annotate 值时直接用，不再查库")
        self.assertEqual(d["dispatch_status"], "partial",
                         "状态判定也走同一个值（77 < 100）")


# ============================================================
# 质检方案门禁（A8，2026-10-19 落地）
# ============================================================
# 默认免检是因为存量 66 张工单在加本字段前就建了 —— 若默认抽检，
# 它们会在下一次报工时被全盘门禁挡住（现场没有"补质检"入口，参考
# InspectionMode 类注释）。本测试类用新建工单显式打开各模式。
class InspectionModeTests(WorldMixin, TestCase):
    """A8 质检方案门禁（2026-10-19 落地）。

    关键设计：门禁挂在 WorkOrderService.report_progress，不在
    WorkOrder.report()。model.report() 是底层"累加数量 + 状态机"
    的原语（tests.py 里很多用例直接调它做"纯数量"测试）—— 把
    门禁放进去会把**所有**旧测试都污染到（要每张工单都配质检）。
    service.report_progress 才是"现实报工路径"：视图层 → 门禁 →
    落库。下面的测试**全部**走 service，确保契约在真实路径上成立。
    """

    def setUp(self):
        from mes.services import WorkOrderService
        self.WorkOrderService = WorkOrderService
        # with_dispatch=False：工单**不**自动建派工单 —— service 路径
        # 此时走"无派工"分支，dispatch_id 留空，counts_for_wo=True，
        # 门禁自然生效（见 mes/services.py::report_progress 的判据）。
        # 若用默认的 make_work_order，工单会被自动建派工单，service
        # 路径会要求传 dispatch_id（"已派工必须指定派工单"），门禁就
        # 走不到 —— 那不是门禁没生效，是 service 的另一道守卫先拦。
        self.wo_none = make_work_order(self.order_flexo, FLEXO,
                                       plan_qty="100", wo_no="A8-WO-NONE",
                                       with_dispatch=False)
        self.wo_full = make_work_order(self.order_flexo, FLEXO,
                                       plan_qty="100", wo_no="A8-WO-FULL",
                                       with_dispatch=False)
        self.wo_sample = make_work_order(self.order_flexo, FLEXO,
                                         plan_qty="100", wo_no="A8-WO-SAMPLE",
                                         with_dispatch=False)
        self.wo_patrol = make_work_order(self.order_flexo, FLEXO,
                                         plan_qty="100", wo_no="A8-WO-PATROL",
                                         with_dispatch=False)
        self.wo_full.inspection_mode = "full"
        self.wo_full.save(update_fields=["inspection_mode"])
        self.wo_sample.inspection_mode = "sampling"
        self.wo_sample.sample_ratio = 10   # 100 * 10% = lot 10，每 10 件应检 1 次
        self.wo_sample.save(update_fields=["inspection_mode", "sample_ratio"])
        self.wo_patrol.inspection_mode = "patrol"
        self.wo_patrol.patrol_interval_min = 60
        self.wo_patrol.save(update_fields=["inspection_mode", "patrol_interval_min"])

    def test_none_no_gate(self):
        """免检（默认）：无 qc_records 也能报工。门禁放行。"""
        self.WorkOrderService.report_progress(self.wo_none.id, qty=10)
        self.wo_none.refresh_from_db()
        self.assertEqual(float(self.wo_none.finished_qty), 10.0)

    def test_quality_rejects_negative_quantities(self):
        for checked, defect in [(10, -1), (-1, 0)]:
            with self.subTest(checked=checked, defect=defect):
                with self.assertRaisesRegex(ValueError, "有效数字"):
                    QualityRecord.create_quality_record(
                        work_order=self.wo_full, qc_type="fqc", result="fail",
                        qty_checked=checked, qty_defect=defect)
        self.assertFalse(self.wo_full.qc_records.exists())

    def test_quality_pass_cannot_be_all_defective(self):
        for wo in (self.wo_full, self.wo_sample):
            with self.subTest(mode=wo.inspection_mode):
                with self.assertRaisesRegex(ValueError, '至少需要一件合格品'):
                    QualityRecord.create_quality_record(work_order=wo, qc_type='fqc',
                        result='pass', qty_checked=10, qty_defect=10)

    def test_full_blocks_without_qc(self):
        """全检：没有合格质检记录 → 门禁拦，文案含"全检"。"""
        with self.assertRaises(ValueError) as cm:
            self.WorkOrderService.report_progress(self.wo_full.id, qty=10)
        self.assertIn("全检", str(cm.exception))
        self.wo_full.refresh_from_db()
        self.assertEqual(float(self.wo_full.finished_qty), 0.0,
                         "被门禁拦下时不应写产量")

    def test_full_gate_excludes_legacy_all_defective_pass(self):
        QualityRecord.objects.create(work_order=self.wo_full, qc_type='fqc', result='pass',
                                     qty_checked=10, qty_defect=10)
        self.assertFalse(self.wo_full.qc_gate_detail(1)['allowed'])
        self.assertEqual(self.wo_full.qc_progress()['done_qty'], 0)

    def test_full_passes_with_enough_qc(self):
        """全检：补足合格记录覆盖完工量 → 放行。"""
        QualityRecord.create_quality_record(
            work_order=self.wo_full, qc_type="fqc", result="pass",
            qty_checked=10, qty_defect=0, inspector="qa")
        self.WorkOrderService.report_progress(self.wo_full.id, qty=10)
        self.wo_full.refresh_from_db()
        self.assertEqual(float(self.wo_full.finished_qty), 10.0)

    def test_full_inspection_counts_good_not_defects_and_reports_scrap(self):
        QualityRecord.create_quality_record(work_order=self.wo_full, qc_type="fqc", result="pass",
                                            qty_checked=10, qty_defect=2)
        gate = self.wo_full.qc_gate_detail(10, 8)
        self.assertTrue(gate["allowed"])
        self.assertEqual(gate["done_qty"], Decimal("8"))
        self.assertFalse(self.wo_full.qc_gate_detail(10, 9)["allowed"])
        self.WorkOrderService.report_progress(self.wo_full.id, qty=10, good=8, scrap=2)
        self.wo_full.refresh_from_db()
        self.assertEqual(self.wo_full.good_qty, Decimal("8"))
        self.assertTrue(self.wo_full.qc_gate_detail(0)["allowed"])

    def test_sampling_blocks_until_records_enough(self):
        """抽检：plan 100 / ratio 10 = lot 10，adding 10 应检 1 次，当前 0 → 拦。"""
        with self.assertRaises(ValueError) as cm:
            self.WorkOrderService.report_progress(self.wo_sample.id, qty=10)
        self.assertIn("抽检", str(cm.exception))

    def test_sampling_passes_after_one_record(self):
        """抽检：补 1 条 pass 记录后报工 10（== 1 个 lot）→ 放行。"""
        QualityRecord.create_quality_record(
            work_order=self.wo_sample, qc_type="ipqc", result="pass",
            qty_checked=10, qty_defect=0, inspector="qa")
        self.WorkOrderService.report_progress(self.wo_sample.id, qty=10)
        self.wo_sample.refresh_from_db()
        self.assertEqual(float(self.wo_sample.finished_qty), 10.0)

    def test_sampling_fail_records_dont_count(self):
        """抽检：fail 不算 —— 门禁只数 pass，1 条 fail 不应放行。

        为什么这是单测必覆盖项：抽检判据是 `passed.count()`，不是
        `qc_records.count()`，区别只在这一行写错就会让"全 fail"放行。
        """
        QualityRecord.create_quality_record(
            work_order=self.wo_sample, qc_type="ipqc", result="fail",
            qty_checked=10, qty_defect=5, inspector="qa")
        with self.assertRaises(ValueError):
            self.WorkOrderService.report_progress(self.wo_sample.id, qty=10)

    def test_patrol_blocks_without_records(self):
        """巡检：没有合格巡检记录 → 拦。"""
        with self.assertRaises(ValueError) as cm:
            self.WorkOrderService.report_progress(self.wo_patrol.id, qty=1)
        self.assertIn("巡检", str(cm.exception))

    def test_patrol_passes_when_just_inspected(self):
        """巡检：刚巡检过（inspected_at=now）→ 距 now < 60 分钟 → 放行。

        这是用户实际报工时序：巡检 → 立即报工。create_quality_record
        默认 inspected_at=timezone.now()，所以"刚巡检"是默认状态。
        """
        QualityRecord.create_quality_record(
            work_order=self.wo_patrol, qc_type="ipqc", result="pass",
            qty_checked=0, qty_defect=0, inspector="qa")
        self.WorkOrderService.report_progress(self.wo_patrol.id, qty=1)
        self.wo_patrol.refresh_from_db()
        self.assertEqual(float(self.wo_patrol.finished_qty), 1.0)

    def test_requirement_field_for_serializer(self):
        """序列化器下发的 inspection_requirement：full/sampling/patrol 各自形态。

        这是"前端不用自己算"契约 —— 算一次 backend，前端只负责渲染。
        漏发这个字段或字段不对，质检记录页会显示"本单要求"是空。
        """
        from mes.serializers import WorkOrderSerializer
        s_full = WorkOrderSerializer(self.wo_full).data
        self.assertIsNotNone(s_full["inspection_requirement"])
        self.assertEqual(s_full["inspection_requirement"]["mode"], "full")
        self.assertEqual(s_full["inspection_requirement"]["label"], "全检")
        # qty 是 Decimal，序列化器应转 str（DRF 默认转 str，但显式契约更稳）
        self.assertEqual(s_full["inspection_requirement"]["qty"], "100")

        s_sample = WorkOrderSerializer(self.wo_sample).data
        self.assertEqual(s_sample["inspection_requirement"]["mode"], "sampling")
        # lot = plan 100 * ratio 10 / 100 = 10
        self.assertEqual(s_sample["inspection_requirement"]["lot"], "10")

        s_patrol = WorkOrderSerializer(self.wo_patrol).data
        self.assertEqual(s_patrol["inspection_requirement"]["mode"], "patrol")
        self.assertEqual(s_patrol["inspection_requirement"]["interval_min"], 60)

        # 免检工单必须返回 None（不是空 dict 也不是 "免检" 字串）
        s_none = WorkOrderSerializer(self.wo_none).data
        self.assertIsNone(s_none["inspection_requirement"])


# ============================================================
# 12.5 质检门禁的"凭证可伪造"与"完工逃逸"（2026-10-30 用户实报）
# ============================================================
class SamplingGateIntegrityTests(WorldMixin, TestCase):
    """用户报的原话：报工 WO-20261019-0012-02 被挡住 ——

        本工单要求【抽检】每 30.5000 抽 1 次：累计完工 250.00 应有 9 次
        质检记录，当前只有 7 次。请先补录质检记录再报工。

    实测那张单：计划 305、抽检 10% → 批次 30.5；已完工 200；
    7 条合格记录里 **5 条 `qty_checked=0`**（其中 3 条是 4 秒内连着录的）。
    所以这里盯四件事：

      A. 数量为 0 的"合格"记录**不算一次抽检** —— 否则门禁可以被连点刷过去；
      B. 报工后的累计量跨过批次边界时，缺口要**说清还差几次**（而不是只说"当前 7 次"）；
      C. 完工必须设卡 —— 否则可以带着缺口收尾，收尾后这张单再也不报工，
         质检要求就凭空消失；
      D. 门禁与"待检清单/预检"必须是**同一份判据**，不许各算一遍。

    造数说明：本类的记录全部用 `QualityRecord.objects.create()` 直接建，
    故意绕过 `create_quality_record()` 的入口校验 —— 模拟**修复前已经存进库的**
    历史脏数据（真实库里就有 5 条），验证门禁侧自己也挡得住。
    """

    def _sample_wo(self, plan="305", ratio="10", finished="200"):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty=plan,
                             wo_no=f"QA-QCG-{WorkOrder.objects.count() + 1:03d}",
                             with_dispatch=False)
        wo.inspection_mode = "sampling"
        wo.sample_ratio = Decimal(ratio)
        wo.finished_qty = Decimal(finished)
        wo.good_qty = Decimal(finished)
        wo.status = WoStatus.RUNNING
        wo.save()
        return wo

    def _pass(self, wo, qty):
        return QualityRecord.objects.create(
            work_order=wo, qc_type="ipqc", result="pass",
            qty_checked=Decimal(str(qty)), inspector="qa")

    def test_all_defective_sample_does_not_count_as_pass(self):
        wo = self._sample_wo(finished='0')
        QualityRecord.objects.create(work_order=wo, qc_type='ipqc', result='pass',
                                     qty_checked=10, qty_defect=10)
        self.assertEqual(wo.qc_gate_detail(1)['done_times'], 0)
        self.assertFalse(wo.qc_gate_detail(1)['allowed'])
        self.assertEqual(wo.qc_progress()['done_times'], 0)

    def test_batch_is_30_point_5_and_need_is_ceiling(self):
        """305 × 10% = 30.5；已完工 200 → 应检 ceil(200/30.5)=7 次。"""
        wo = self._sample_wo(finished="200")
        detail = wo.qc_gate_detail(0)
        self.assertEqual(detail["lot"], Decimal("30.5"))
        self.assertEqual(detail["need_times"], 7)
        self.assertEqual(detail["done_times"], 0)
        self.assertTrue(detail["allowed"] is False)

    def test_report_across_boundary_says_how_many_more(self):
        """用户那一单的复现：7 次合格 + 报 50 → 需 9 次，**文案必须说还差 2 次**。

        只说"当前只有 7 次"时，用户不知道该补 1 次还是 7 次 ——
        而"还差几次"才是要执行的动作。
        """
        wo = self._sample_wo(finished="200")
        for _ in range(7):
            self._pass(wo, "10")
        detail = wo.qc_gate_detail(Decimal("50"))
        self.assertEqual(detail["need_times"], 9)
        self.assertEqual(detail["done_times"], 7)
        self.assertEqual(detail["gap_times"], 2)
        self.assertFalse(detail["allowed"])
        self.assertIn("还差 2 次", detail["message"])
        self.assertIn("本次报工 50", detail["message"])

    def test_zero_qty_records_do_not_count_as_inspection(self):
        """5 条 0 数量 + 2 条真检 = **只算 2 次**（0 数量证明不了检过货）。

        反例（修复前）：连点 7 次质检、数量全留空就能把门禁刷过去，
        而那 7 条记录里没有一条能回答"检了哪批货"。
        """
        wo = self._sample_wo(finished="200")
        for qty in ("91.5", "10", "0", "0", "0", "0", "0"):
            self._pass(wo, qty)
        detail = wo.qc_gate_detail(Decimal("50"))
        self.assertEqual(detail["done_times"], 2)
        self.assertEqual(detail["gap_times"], 7)
        self.assertFalse(detail["allowed"])
        self.assertIn("当前只有 2 次", detail["message"])

    def test_zero_qty_pass_rejected_for_sampling(self):
        """入口就拦：抽检的合格记录必须填「检验数量」。

        入口拦的是**未来**产生的假数据；门禁过滤只能"少算"，
        拦不住假记录继续往库里长。
        """
        wo = self._sample_wo(finished="0")
        with self.assertRaises(ValueError) as cm:
            QualityRecord.create_quality_record(
                work_order=wo, qc_type="ipqc", result="pass", qty_checked=0)
        self.assertIn("检验数量", str(cm.exception))
        self.assertEqual(QualityRecord.objects.filter(work_order=wo).count(), 0)

    def test_zero_qty_pass_rejected_for_full(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             wo_no="QA-QCG-FULL", with_dispatch=False)
        wo.inspection_mode = "full"
        wo.save(update_fields=["inspection_mode"])
        with self.assertRaises(ValueError):
            QualityRecord.create_quality_record(
                work_order=wo, qc_type="fqc", result="pass", qty_checked=0)

    def test_zero_qty_pass_allowed_for_patrol(self):
        """巡检按时钟判，现场"走一圈看一眼"未必记数量 —— 不拦。

        这条是**防止把规矩用过头**的守卫：一刀切要求"所有合格记录都要数量"
        会让巡检录不进去，而巡检恰恰是最常发生的那种质检。
        """
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             wo_no="QA-QCG-PATROL", with_dispatch=False)
        wo.inspection_mode = "patrol"
        wo.patrol_interval_min = 60
        wo.save(update_fields=["inspection_mode", "patrol_interval_min"])
        rec = QualityRecord.create_quality_record(
            work_order=wo, qc_type="ipqc", result="pass", qty_checked=0)
        self.assertIsNotNone(rec.pk)

    def test_fail_records_still_do_not_count(self):
        """不合格记录仍然不算（与 pass 的区分不能被这次改动带坏）。"""
        wo = self._sample_wo(finished="200")
        QualityRecord.objects.create(work_order=wo, qc_type="ipqc",
                                     result="fail",
                                     qty_checked=Decimal("10"),
                                     qty_defect=Decimal("3"))
        self.assertEqual(wo.qc_gate_detail(0)["done_times"], 0)

    def test_message_lot_has_no_trailing_zeros(self):
        """文案里的批次要写 30.5，不能写 30.5000（用户截图里的那条）。

        ⚠ 也别用 `rstrip("0")` 修：那会把 40 变成 4、100 变成 1
        （`om/services.py::_fmt` 踩过同一个坑）。
        """
        wo = self._sample_wo(finished="200")
        msg = wo.qc_gate_detail(Decimal("50"))["message"]
        self.assertIn("每 30.5 抽 1 次", msg)
        self.assertNotIn("30.5000", msg)

        # 整数批次不能被削成"4"：305 计划、100% → 批次 305
        wo100 = self._sample_wo(plan="40", ratio="100", finished="0")
        msg2 = wo100.qc_gate_detail(Decimal("1"))["message"]
        self.assertIn("每 40 抽 1 次", msg2)

    def test_gate_detail_is_the_only_judgement(self):
        """`qc_gate_error` 与 `qc_gate_detail` 必须是同一份判断。

        两处各算一遍的后果，正是这次用户踩到的"清单说缺 0 次、报工要求再补 2 次"。
        """
        wo = self._sample_wo(finished="200")
        for _ in range(7):
            self._pass(wo, "10")
        for qty in ("0", "1", "30.5", "50", "61"):
            d = wo.qc_gate_detail(Decimal(qty))
            self.assertEqual(d["allowed"], wo.qc_gate_error(Decimal(qty)) is None,
                             f"qty={qty} 时两种取法结论不一致")

    def test_qc_progress_uses_same_evidence(self):
        """待检清单（qc_progress）与门禁口径**在 qty=0 时必须一致**。

        qty=0 表示"按已完工量看检够没有" —— 这是清单的问题；
        报工门禁问的是"加上本次报工量"（另一个问题），所以两者可以不等。
        但"算不算一次"这份判据必须同一份：0 数量的记录两边都不认。
        """
        wo = self._sample_wo(finished="200")
        for qty in ("91.5", "0", "0"):
            self._pass(wo, qty)
        prog = wo.qc_progress()
        detail = wo.qc_gate_detail(0)
        self.assertEqual(prog["done_times"], detail["done_times"])
        self.assertEqual(prog["done_times"], 1)
        self.assertEqual(prog["need_times"], detail["need_times"])

    def test_finish_is_blocked_by_qc_gap(self):
        """**完工逃逸**：带着质检缺口不许收尾。

        为什么必须设卡（而不是只在报工拦）：完工后这张单再也不报工，
        它的质检要求就**凭空消失**了 —— 不报错、不告警，待检清单里也没有它。
        """
        wo = self._sample_wo(finished="200")
        self._pass(wo, "10")                       # 只检了 1 次，远远不够
        with self.assertRaises(IllegalTransition) as cm:
            wo.finish()
        self.assertIn("质检", str(cm.exception))
        wo.refresh_from_db()
        self.assertEqual(wo.status, WoStatus.RUNNING)

    def test_finish_allowed_when_qc_cleared(self):
        wo = self._sample_wo(finished="200")
        for _ in range(7):
            self._pass(wo, "10")
        wo.finish()
        wo.save()
        self.assertEqual(wo.status, WoStatus.DONE)

    def test_finish_without_inspection_requirement_is_unaffected(self):
        """免检工单完工**不受影响**（默认免检，存量行为零变化）。"""
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                             wo_no="QA-QCG-NONE", with_dispatch=False,
                             status="running")
        wo.finish()
        wo.save()
        self.assertEqual(wo.status, WoStatus.DONE)


class QcGatePreviewApiTests(WorldMixin, TestCase):
    """`GET /api/v1/mes/work-orders/<pk>/qc-gate/?qty=` —— 报工前的预检。

    存在的意义只有一个：**别让用户填完数量点提交才被告知不行**。
    所以它必须和报工门禁同源（同一方法），并且只读。
    """

    def setUp(self):
        self.user = make_user("qa_qc_gate_su", superuser=True)
        self.client.force_login(self.user)
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="305",
                                  wo_no="QA-QCG-API", with_dispatch=False)
        self.wo.inspection_mode = "sampling"
        self.wo.sample_ratio = Decimal("10")
        self.wo.finished_qty = Decimal("200")
        self.wo.good_qty = Decimal("200")
        self.wo.status = WoStatus.RUNNING
        self.wo.save()
        for _ in range(7):
            QualityRecord.objects.create(
                work_order=self.wo, qc_type="ipqc", result="pass",
                qty_checked=Decimal("10"))

    def url(self, qty=None):
        u = f"/api/v1/mes/work-orders/{self.wo.pk}/qc-gate/"
        return u + (f"?qty={qty}" if qty is not None else "")

    def test_preview_blocks_and_explains(self):
        r = self.client.get(self.url("50"))
        self.assertEqual(r.status_code, 200)
        gate = r.json()["qc_gate"]
        self.assertFalse(gate["allowed"])
        self.assertEqual(gate["need_times"], 9)
        self.assertEqual(gate["done_times"], 7)
        self.assertEqual(gate["gap_times"], 2)
        self.assertIn("还差 2 次", gate["message"])

    def test_preview_rejects_non_finite_quantities(self):
        for value in ('NaN', 'Infinity', '-Infinity'):
            with self.subTest(value=value):
                response = self.client.get(self.url(value))
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('有效数字', response.json()['detail'])

    def test_full_preview_uses_good_quantity_and_rejects_invalid(self):
        self.wo.inspection_mode = "full"
        self.wo.finished_qty = 0
        self.wo.good_qty = 0
        self.wo.save(update_fields=["inspection_mode", "finished_qty", "good_qty"])
        self.wo.qc_records.all().delete()
        QualityRecord.objects.create(work_order=self.wo, qc_type="fqc", result="pass",
                                     qty_checked=10, qty_defect=2)
        ok = self.client.get(self.url("10") + "&good_qty=8")
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["qc_gate"]["allowed"])
        self.assertFalse(self.client.get(self.url("10") + "&good_qty=9").json()["qc_gate"]["allowed"])
        self.assertEqual(self.client.get(self.url("10") + "&good_qty=11").status_code, 400)

    def test_preview_matches_intermediate_and_final_dispatch_gate(self):
        from mdm.models import ProcessRoute
        route = ProcessRoute.objects.create(code="QC-PREVIEW-ROUTE", name="质检预检路线", product=self.wo.product)
        first = route.steps.create(seq=1, name="印刷", workshop=FLEXO)
        last = route.steps.create(seq=2, name="末道", workshop=FLEXO)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        first_dispatch = DispatchList.objects.create(dispatch_no="QC-PREVIEW-FIRST", work_order=self.wo,
            step=first, workshop=FLEXO, plan_qty=100)
        final_dispatch = DispatchList.objects.create(dispatch_no="QC-PREVIEW-LAST", work_order=self.wo,
            step=last, workshop=FLEXO, plan_qty=100)
        first_result = self.client.get(self.url("50") + f"&dispatch={first_dispatch.pk}")
        self.assertEqual(first_result.status_code, 200)
        self.assertTrue(first_result.json()["qc_gate"]["allowed"])
        self.assertEqual(first_result.json()["qc_gate"]["mode"], "intermediate")
        last_result = self.client.get(self.url("50") + f"&dispatch={final_dispatch.pk}")
        self.assertFalse(last_result.json()["qc_gate"]["allowed"])
        self.assertEqual(self.client.get(self.url("50") + "&dispatch=bad").status_code, 400)

    def test_preview_defaults_to_current_output(self):
        """不传 qty = 问"按当前完工量够了吗" → 放行（此时缺口 0）。"""
        gate = self.client.get(self.url()).json()["qc_gate"]
        self.assertTrue(gate["allowed"])
        self.assertIsNone(gate["message"])

    def test_preview_rejects_bad_qty(self):
        self.assertEqual(self.client.get(self.url("abc")).status_code, 400)
        self.assertEqual(self.client.get(self.url("-5")).status_code, 400)

    def test_preview_is_readonly(self):
        """预检不许改任何数据（只看不写）。"""
        before = (self.wo.finished_qty, QualityRecord.objects.count())
        self.client.get(self.url("50"))
        self.wo.refresh_from_db()
        self.assertEqual((self.wo.finished_qty, QualityRecord.objects.count()),
                         before)

    def test_preview_respects_workshop_scope(self):
        """别的车间的人看不到这张单 → 404（与报工接口同口径）。"""
        other = make_user("qa_qc_gate_bag", workshops=[BAG])
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url("50")).status_code, 404)

    def test_pending_dispatch_rows_carry_inspection_info(self):
        """待检清单的**派工单行**也要带本单质检要求（2026-10-30 补）。

        为什么：质检员是从「派工单级待检」点进质检弹窗的。原来那条行只有
        单号/机台/数量，前端拿不到 inspection_requirement —— 于是
        ① 没法预填「检验数量」；② 看不到"还差几次"。
        实测那 5 条 0 数量记录，就是"不知道该填什么"造出来的。
        """
        DispatchList.objects.create(
            dispatch_no="QA-QCG-DP-1", work_order=self.wo, workshop=FLEXO,
            machine=qa_machine(FLEXO), plan_qty=Decimal("100"),
            status="running")
        # 待检清单只收**有缺口**的工单：把完工量推到 250（需 9 次、只有 7 次），
        # 否则清单里连工单都没有，更不会有它的派工单行。
        self.wo.finished_qty = Decimal("250")
        self.wo.save(update_fields=["finished_qty"])
        r = self.client.get("/api/v1/mes/quality/pending/")
        self.assertEqual(r.status_code, 200)
        rows = [x for x in r.json()["dispatches"]
                if x["dispatch_no"] == "QA-QCG-DP-1"]
        self.assertEqual(len(rows), 1, "派工单级待检里应该有这张开机单")
        row = rows[0]
        self.assertEqual(row["inspection_mode"], "sampling")
        self.assertEqual(row["inspection_mode_display"], "抽检")
        self.assertEqual(row["inspection_requirement"]["lot"], "30.5000")
        self.assertEqual(Decimal(row["inspection_requirement"]["lot"]),
                         Decimal("30.5"))
        self.assertEqual(row["qc_progress"]["need_times"], 9)
        self.assertEqual(row["qc_progress"]["done_times"], 7)


# ============================================================
# 12.6 质检的生效边界（2026-10-31 用户拍板：按工单开工日）
# ============================================================
class QcGoLiveTests(WorldMixin, TestCase):
    """质检是后上线的功能，历史单不能追溯。

    用户原话：「实际业务上没有要求质检的时间段，完成的工单，不可能去刷质检」。

    拍板的四条：
      1. 上线日 = 2026-10-31（存 `common.SystemSetting`，界面上可改）；
      2. 判据按**工单开工日**（实际开工 → 计划开工 → 建单时间，取第一个有值）；
      3. 上线前开工的单打「豁免质检」标记（落库，`WorkOrder.qc_exempt`）；
      4. 豁免单：不拦报工、不拦完工、不进待检清单、`qc_progress` 为 None。

    ⚠ 这里不写死日期：上线日取"今天"，历史单取"今天-20 天"，未来单取"今天+30 天"。
    写死日期会让这套测试在某个具体的一天之后集体失效（而它们恰好是用来防回归的）。
    """

    def setUp(self):
        self.user = make_user("qa_golive_su", superuser=True)
        self.client.force_login(self.user)
        clear_setting_cache()                       # 配置有进程内缓存，逐例清
        self.go_live = timezone.localdate()
        qc_config.set_go_live_date(self.go_live.isoformat(), user=self.user)

    def tearDown(self):
        clear_setting_cache()

    def _wo(self, no, start_days, mode="sampling", status=WoStatus.RUNNING,
            finished="200"):
        """建一张工单。``start_days`` 相对今天的天数（负=历史，正=未来）。"""
        start = timezone.now() + timedelta(days=start_days)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="305",
                             wo_no=no, with_dispatch=False,
                             plan_start=start)
        wo.inspection_mode = mode
        wo.sample_ratio = Decimal("10")
        wo.finished_qty = Decimal(finished)
        wo.good_qty = Decimal(finished)
        wo.status = status
        # actual_start 留空 → 走 plan_start 回落（这正是 78% 的现场数据形态）
        wo.save()
        return wo

    # ---------- 判据：开工日三级回落 ----------
    def test_start_date_prefers_actual_start(self):
        wo = self._wo("QA-GL-ACT", -20)
        wo.actual_start = timezone.now() + timedelta(days=1)   # 明天才真开工
        wo.save(update_fields=["actual_start"])
        self.assertEqual(qc_config.wo_start_date(wo),
                         (timezone.localdate() + timedelta(days=1)))

    def test_start_date_falls_back_to_plan_then_created(self):
        wo = self._wo("QA-GL-PLAN", -20)
        self.assertEqual(qc_config.wo_start_date(wo),
                         (timezone.localdate() - timedelta(days=20)))
        # 计划开工也清掉 → 回落到建单时间（建单时间就是今天）
        WorkOrder.objects.filter(pk=wo.pk).update(plan_start=None)
        wo.refresh_from_db()
        self.assertEqual(qc_config.wo_start_date(wo), timezone.localdate())

    # ---------- 豁免之后：门禁 / 进度 / 清单 / 完工 ----------
    def test_exempt_allows_gate_and_explains(self):
        """豁免单报工放行，并给出**一句能显示的原因**（不是静默放过）。"""
        wo = self._wo("QA-GL-EX", -20)
        wo.qc_exempt = True
        wo.qc_exempt_reason = "质检上线前开工"
        wo.save()
        d = wo.qc_gate_detail(Decimal("50"))
        self.assertTrue(d["allowed"])
        self.assertTrue(d["exempt"])
        self.assertIsNone(d["message"])
        self.assertIn("豁免质检", d["note"])
        self.assertIsNone(wo.qc_gate_error(Decimal("50")))

    def test_exempt_progress_is_none(self):
        """豁免单没有质检义务 → ``qc_progress`` 是 None（不是"已满足"）。

        反例：返回 gap=0 的字典会让它在待检清单里以"已满足"出现 ——
        清单是"要干的活"，历史单永远不该出现在那里。
        """
        wo = self._wo("QA-GL-PROG", -20)
        wo.qc_exempt = True
        wo.save()
        self.assertIsNone(wo.qc_progress())

    def test_exempt_can_finish(self):
        wo = self._wo("QA-GL-FIN", -20)
        wo.qc_exempt = True
        wo.save()
        wo.finish()
        wo.save()
        self.assertEqual(wo.status, WoStatus.DONE)

    def test_not_exempt_still_gated(self):
        """未来开工的单**照旧**被拦 —— 别让豁免变成"全局放行"。"""
        wo = self._wo("QA-GL-NEW", 30)
        d = wo.qc_gate_detail(Decimal("50"))
        self.assertFalse(d["allowed"])
        self.assertFalse(d["exempt"])
        with self.assertRaises(IllegalTransition):
            wo.finish()

    # ---------- 待检清单 ----------
    def test_pending_excludes_exempt_and_done(self):
        """待检清单只列"还会开工/在产"的单：已完工与被豁免的都不进。"""
        exempt = self._wo("QA-GL-P1", -20)
        exempt.qc_exempt = True
        exempt.save()
        done = self._wo("QA-GL-P2", 30, status=WoStatus.DONE)
        alive = self._wo("QA-GL-P3", 30)

        r = self.client.get("/api/v1/mes/quality/pending/")
        self.assertEqual(r.status_code, 200)
        nos = [x["wo_no"] for x in r.json()["workorders"]]
        self.assertNotIn(exempt.wo_no, nos, "被豁免的历史单不该进待检")
        self.assertNotIn(done.wo_no, nos, "已完工的单不该进待检（做不掉的红点）")
        self.assertIn(alive.wo_no, nos, "未来开工的单仍在待检里")

    # ---------- 设置接口 ----------
    def test_settings_get_reports_go_live_and_counts(self):
        d = self.client.get("/api/v1/mes/quality/settings/").json()
        self.assertEqual(d["go_live_date"], self.go_live.isoformat())
        self.assertEqual(d["exempt_count"], 0)
        self.assertEqual(d["history"]["total"], 0)   # 还没建历史单

    def test_settings_put_writes_and_returns_same_shape(self):
        new_day = (timezone.localdate() + timedelta(days=7)).isoformat()
        d = self.client.put("/api/v1/mes/quality/settings/",
                            data={"go_live_date": new_day},
                            content_type="application/json").json()
        self.assertEqual(d["go_live_date"], new_day)
        self.assertEqual(qc_config.go_live_date().isoformat(), new_day)

    def test_settings_rejects_bad_date(self):
        r = self.client.put("/api/v1/mes/quality/settings/",
                            data={"go_live_date": "2026/10/31"},
                            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("YYYY-MM-DD", r.json()["detail"])

    # ---------- 批量打标 ----------
    def test_exempt_history_dry_run_writes_nothing(self):
        self._wo("QA-GL-D1", -20)
        self._wo("QA-GL-D2", -10)
        r = self.client.post("/api/v1/mes/quality/exempt-history/",
                             data={"dry_run": True},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        h = r.json()["history"]
        self.assertEqual(h["total"], 2)
        self.assertEqual(h["would_change"], 2)
        # 关键：预览**不写库**
        self.assertEqual(WorkOrder.objects.filter(qc_exempt=True).count(), 0)

    def test_exempt_history_apply_then_idempotent(self):
        self._wo("QA-GL-A1", -20)
        self._wo("QA-GL-A2", 30)                     # 未来单不该被标
        r = self.client.post("/api/v1/mes/quality/exempt-history/",
                             data={"dry_run": False},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["result"]["exempted"], 1)
        self.assertEqual(r.json()["exempt_count"], 1)
        self.assertTrue(WorkOrder.objects.get(wo_no="QA-GL-A1").qc_exempt)
        self.assertFalse(WorkOrder.objects.get(wo_no="QA-GL-A2").qc_exempt)

        # 再点一次：0 条变更（幂等），而且不覆盖已写的原因
        r2 = self.client.post("/api/v1/mes/quality/exempt-history/",
                              data={"dry_run": False, "reason": "改个原因"},
                              content_type="application/json")
        self.assertEqual(r2.json()["result"]["exempted"], 0)
        self.assertNotIn("改个原因",
                         WorkOrder.objects.get(wo_no="QA-GL-A1").qc_exempt_reason)

    # ---------- 序列化器 ----------
    def test_serializer_exposes_exempt_fields(self):
        wo = self._wo("QA-GL-SER", -20)
        wo.qc_exempt = True
        wo.qc_exempt_reason = "历史单"
        wo.save()
        d = self.client.get(f"/api/v1/mes/work-orders/{wo.pk}/").json()
        self.assertTrue(d["qc_exempt"])
        self.assertEqual(d["qc_exempt_reason"], "历史单")
        self.assertIsNone(d["qc_progress"])


# ============================================================
# 13. 待检清单（质检人员的入口）+ 质检记录挂派工单
# ============================================================
class QualityPendingTests(WorldMixin, TestCase):
    """GET /api/v1/mes/quality/pending/ 与 QualityRecord.dispatch。

    需求原话：「工单可以配置质检方法，但**质检人员没有入口**；
    【质检记录】改为【质量管理】，页面上增加**待检 工单/派工单**，
    可以点击质检，填写质检表，生成质检记录，并**同步至派工单**。」

    所以这里测两件事：
      A. 待检清单的**判据**（进不进清单）与**口径**（缺口是多少）；
      B. 质检记录能不能挂到派工单上、能不能从派工单反查回来。

    造数注意：本类**不在 setUp 里建工单** —— 空库用例要求
    "一条工单都没有"时接口返回空数组，setUp 里建了就跑不出来。
    `make_work_order` 会自动建一张派工单（status=assigned），
    所以凡是断言"派工单清单里有几条"的用例都传 with_dispatch=False，
    自己按需要的状态建派工单。
    """

    URL = "/api/v1/mes/quality/pending/"

    # ---------- 夹具小工具 ----------
    def _login(self, username="qa_pending_su", role=None, workshops=(),
               superuser=True):
        """登录。默认超管（workshops=None → 看全厂），隔离用例再切角色。"""
        from common.models import UserWorkshop

        user = make_user(username, role=role, superuser=superuser)
        for ws in workshops:
            UserWorkshop.objects.create(user=user, workshop=ws)
        self.client.force_login(user)
        return user

    def _wo(self, mode, *, wo_no, plan="100", finished="0", ratio=10,
            interval=60, order=None):
        """建一张指定检验方式的工单（不带派工单）。

        finished_qty 直接写进 create：抽检的"应检次数"是按**完工量**除批量
        算出来的（见 WorkOrder.qc_progress），完工量 0 时缺口恒为 0，
        所以想造出"有缺口"的抽检工单，必须先有完工量。
        """
        wo = make_work_order(order or self.order_flexo, FLEXO,
                             plan_qty=plan, wo_no=wo_no,
                             finished_qty=Decimal(finished),
                             with_dispatch=False)
        wo.inspection_mode = mode
        wo.sample_ratio = Decimal(str(ratio))
        wo.patrol_interval_min = interval
        wo.save(update_fields=["inspection_mode", "sample_ratio",
                              "patrol_interval_min"])
        return wo

    def _dispatch(self, wo, *, no, status, workshop=FLEXO, qty="100"):
        """直接建一张指定状态的派工单。

        ⚠ 绕过状态机（objects.create 直接写 status）是**测试夹具**的特权：
        生产代码里 status 只能经 claim/finish 等流转改。这里这么写是为了
        一次把 running/paused/done/pending 四种状态都摆出来。
        """
        return DispatchList.objects.create(
            dispatch_no=no, work_order=wo, workshop=workshop,
            machine=qa_machine(workshop), plan_qty=Decimal(qty),
            status=status)

    def _get(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def _wo_ids(self, data):
        return [row["id"] for row in data["workorders"]]

    # ---------- A. 待检判据 ----------
    def test_mode_none_never_in_pending(self):
        """免检工单**不进**待检清单。

        这是清单能不能用的前提：全厂存量工单默认都是免检，
        混进来的话这个页面就退化成"工单列表"，质检员根本找不到要检的活。
        """
        self._login()
        wo = self._wo("none", wo_no="QP-NONE", finished="30")
        data = self._get()
        self.assertNotIn(wo.id, self._wo_ids(data))
        self.assertEqual(data["counts"]["workorders"], 0)

    def test_sampling_without_gap_not_in_pending(self):
        """抽检：记录已经够了（缺口 0）→ 不进清单。

        故意造"已完工 30 / 批量 10 → 应检 3 次，正好有 3 条 pass"，
        而不是造"一件没做"那种平凡的 0 —— 后者测不出"会不会把够了的
        误判成待检"。
        """
        self._login()
        wo = self._wo("sampling", wo_no="QP-SAMP-OK", finished="30")
        for _ in range(3):
            QualityRecord.create_quality_record(
                work_order=wo, qc_type="ipqc", result="pass",
                qty_checked=10, inspector="qa")
        self.assertEqual(wo.qc_progress()["gap_times"], 0,
                         "夹具没造对：应检 3 次、已检 3 次，缺口应为 0")
        data = self._get()
        self.assertNotIn(wo.id, self._wo_ids(data))

    def test_sampling_with_gap_in_pending(self):
        """抽检：有缺口 → 进清单，且 qc_progress.gap_times > 0。

        判据必须和报工门禁同源（qc_gate_error 也是"pass 记录条数"），
        否则会出现"清单说该检、报工却放行"或反过来。
        """
        self._login()
        wo = self._wo("sampling", wo_no="QP-SAMP-GAP", finished="30")
        data = self._get()
        self.assertIn(wo.id, self._wo_ids(data))
        row = next(r for r in data["workorders"] if r["id"] == wo.id)
        self.assertEqual(row["qc_progress"]["gap_times"], 3,
                         "完工 30 / 批量 10 → 应检 3 次、已检 0 次，缺口应为 3")
        self.assertGreater(row["qc_progress"]["gap_times"], 0)
        # 前端要能直接显示"抽检"中文，而不是自己维护 code→中文 映射
        self.assertEqual(row["inspection_mode"], "sampling")
        self.assertEqual(row["inspection_mode_display"], "抽检")
        # lot 的形态沿用现有 qc_progress 口径（Decimal 直接 str）：10.0000
        # 不是笔误 —— plan_qty 是 decimal_places=2、再乘除 100 后多出两位小数。
        self.assertEqual(Decimal(row["inspection_requirement"]["lot"]),
                         Decimal("10"))
        self.assertEqual(row["wo_no"], "QP-SAMP-GAP")
        # 数量字段统一转成字符串（与列表接口口径一致）
        self.assertEqual(row["plan_qty"], "100.00")

    def test_full_mode_gap_is_qty_not_times(self):
        """全检：判据是**数量**缺口（gap_qty），不是次数。

        三种方式约束的东西不同（全检=量、抽检=次、巡检=时间）。用错判据
        不会报错，只会让清单里出现"还差 0 次但还差 100 件"的行。
        """
        self._login()
        wo = self._wo("full", wo_no="QP-FULL", plan="100", finished="40")
        data = self._get()
        self.assertIn(wo.id, self._wo_ids(data))
        row = next(r for r in data["workorders"] if r["id"] == wo.id)
        # 数值用 Decimal 比较，不断言字符串形态（Decimal 的 str 会带尾随零，
        # 断言字符串等于把"格式化细节"也锁死，改一次格式化就要改一堆测试）
        self.assertEqual(Decimal(row["qc_progress"]["need_qty"]), Decimal("100"))
        self.assertEqual(Decimal(row["qc_progress"]["done_qty"]), Decimal("0"))
        self.assertGreater(Decimal(row["qc_progress"]["gap_qty"]), 0)

    def test_patrol_overdue_in_pending(self):
        """巡检：从未巡检过 → 进清单（判据是时间，不是数量）。"""
        self._login()
        wo = self._wo("patrol", wo_no="QP-PATROL", interval=60)
        data = self._get()
        self.assertIn(wo.id, self._wo_ids(data))
        row = next(r for r in data["workorders"] if r["id"] == wo.id)
        self.assertIsNone(row["qc_progress"]["minutes_ago"],
                          "从未巡检时 minutes_ago 应为 null（不是 0）")
        self.assertEqual(row["qc_progress"]["interval_min"], 60)

    def test_patrol_recently_inspected_not_in_pending(self):
        """巡检：刚巡检过（未超间隔）→ 不进清单。"""
        self._login()
        wo = self._wo("patrol", wo_no="QP-PATROL-OK", interval=60)
        QualityRecord.create_quality_record(
            work_order=wo, qc_type="ipqc", result="pass", inspector="qa")
        data = self._get()
        self.assertNotIn(wo.id, self._wo_ids(data))

    def test_workorders_sorted_by_gap_desc(self):
        """缺口大的排前面：抽检的优先级高于全检（巡检 > 抽检 > 全检）。"""
        self._login()
        wo_full = self._wo("full", wo_no="QP-SORT-FULL", finished="10")
        wo_samp = self._wo("sampling", wo_no="QP-SORT-SAMP", finished="30")
        ids = self._wo_ids(self._get())
        self.assertLess(ids.index(wo_samp.id), ids.index(wo_full.id),
                        "抽检（差 3 次）应排在只有数量缺口的前面")

    # ---------- A. 派工单清单 ----------
    def test_dispatch_list_only_running_and_paused(self):
        """派工单清单只含 running / paused；done 与 pending 不出现。

        为什么排除：
          · pending/assigned = 还没开机，一件没生产，没有检的对象；
          · done = 已收工，该在完工那一刻检完，混进"现场待办"会让人
            分不清哪张真的要现在处理。
        """
        self._login()
        wo = self._wo("sampling", wo_no="QP-DP", finished="30")
        d_run = self._dispatch(wo, no="QP-DP-RUN", status="running")
        d_pause = self._dispatch(wo, no="QP-DP-PAUSE", status="paused")
        d_done = self._dispatch(wo, no="QP-DP-DONE", status="done")
        d_pending = self._dispatch(wo, no="QP-DP-PENDING", status="pending")

        data = self._get()
        ids = [d["id"] for d in data["dispatches"]]
        self.assertIn(d_run.id, ids)
        self.assertIn(d_pause.id, ids)
        self.assertNotIn(d_done.id, ids, "已完工的派工单不该出现在待检清单里")
        self.assertNotIn(d_pending.id, ids,
                         "还没开工的派工单没有检的对象，不该出现在待检清单里")
        self.assertEqual(data["counts"]["dispatches"], 2)

        row = next(d for d in data["dispatches"] if d["id"] == d_run.id)
        self.assertEqual(row["dispatch_no"], "QP-DP-RUN")
        self.assertEqual(row["wo_no"], "QP-DP")
        self.assertEqual(row["work_order"], wo.id)
        self.assertEqual(row["workshop"], FLEXO)
        self.assertEqual(row["workshop_display"], "柔印车间")
        self.assertEqual(row["machine_code"], qa_machine(FLEXO).code)
        self.assertEqual(row["status_display"], "执行中")

    def test_dispatch_of_non_pending_wo_not_listed(self):
        """派工单属于**有缺口**的工单才进清单；工单已检够了，它的单也不该出现。"""
        self._login()
        wo = self._wo("sampling", wo_no="QP-DP-OK", finished="10")
        QualityRecord.create_quality_record(
            work_order=wo, qc_type="ipqc", result="pass", qty_checked=10,
            inspector="qa")
        self._dispatch(wo, no="QP-DP-OK-RUN", status="running")
        data = self._get()
        self.assertEqual(data["counts"]["dispatches"], 0,
                         "工单已检够，它的派工单不该还在待检清单里")

    # ---------- B. 空库 / 隔离 ----------
    def test_empty_returns_200_with_empty_arrays(self):
        """空库：两个数组都是 []、counts 全 0、HTTP 200（不是 500）。"""
        self._login()
        data = self._get()
        self.assertEqual(data["workorders"], [])
        self.assertEqual(data["dispatches"], [])
        self.assertEqual(data["counts"], {"workorders": 0, "dispatches": 0})

    def test_workshop_isolation(self):
        """车间主任只看到本车间：工单清单与派工单清单都要隔离。

        为什么两条都断言：工单清单走 `visible_work_orders()`（Exists 子查询），
        派工单清单走 `scoped(DispatchList, "workshop")` —— 两条路径不同，
        只测其中一条，另一条漏过滤也发现不了。
        """
        from common.models import UserWorkshop

        wo_flexo = self._wo("sampling", wo_no="QP-ISO-FLEXO", finished="30")
        self._dispatch(wo_flexo, no="QP-ISO-FLEXO-RUN", status="running")
        wo_bag = self._wo("sampling", wo_no="QP-ISO-BAG", finished="30",
                          order=self.order_bag)
        self._dispatch(wo_bag, no="QP-ISO-BAG-RUN", status="running",
                       workshop=BAG)

        user = make_user("qa_pending_dir", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)

        data = self._get()
        self.assertEqual([r["wo_no"] for r in data["workorders"]],
                         ["QP-ISO-FLEXO"],
                         "车间主任看到了别车间的待检工单")
        self.assertEqual([d["workshop"] for d in data["dispatches"]],
                         [FLEXO], "车间主任看到了别车间的待检派工单")

    # ---------- C. 质检记录挂派工单 ----------
    def test_create_record_rejects_other_work_order_dispatch(self):
        """把 A 工单的质检挂到 B 工单的派工单上 → ValueError。

        为什么要单测这条：work_order 和 dispatch 是两个独立外键，
        数据库层面表达不了"dispatch 必须属于 work_order"。对不上时，
        工单 A 的门禁会把这条记录算成"检过了"，而它讲的其实是 B 的货
        —— 两个方向都不报错。
        """
        wo_a = self._wo("sampling", wo_no="QP-MIX-A", finished="10")
        wo_b = self._wo("sampling", wo_no="QP-MIX-B", finished="10")
        d_b = self._dispatch(wo_b, no="QP-MIX-B-RUN", status="running")

        with self.assertRaises(ValueError) as cm:
            QualityRecord.create_quality_record(
                work_order=wo_a, dispatch=d_b, qc_type="ipqc",
                result="pass", qty_checked=10, inspector="qa")
        self.assertIn("不能挂到别的工单的派工单上", str(cm.exception))
        self.assertEqual(QualityRecord.objects.count(), 0,
                         "校验失败时不该留下任何记录")

    def test_api_create_with_foreign_dispatch_returns_400(self):
        """接口路径（POST /quality-records/）也要 400，不能冒成 500。

        接口走的是 ModelSerializer.save()，**不经过** create_quality_record，
        所以模型层那条 ValueError 保护不到它 —— 必须在序列化器里也校验。
        """
        user = self._login(username="qa_pending_admin", role="系统管理员",
                           superuser=False)
        from django.contrib.auth.models import Permission
        user.user_permissions.add(Permission.objects.get(content_type__app_label="mes", codename="add_qualityrecord"))
        wo_a = self._wo("sampling", wo_no="QP-API-A", finished="10")
        wo_b = self._wo("sampling", wo_no="QP-API-B", finished="10")
        d_b = self._dispatch(wo_b, no="QP-API-B-RUN", status="running")
        r = self.client.post(
            "/api/v1/mes/quality-records/",
            {"work_order": wo_a.pk, "dispatch": d_b.pk, "qc_type": "ipqc",
             "result": "pass", "qty_checked": 10},
            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        # 统一异常包装：错误原因在 message 里，且带字段名（用户改哪一格能看懂）
        body = r.json()
        self.assertIn("派工单 QP-API-B-RUN 属于工单 QP-API-B",
                      body["message"])

    def test_record_with_dispatch_is_queryable_from_dispatch(self):
        """建一条带 dispatch 的质检记录 → 派工单的 qc_records 能查到它。

        这就是"同步至派工单"的落地形态：派工单详情页查自己的质检历史，
        不需要拿工单号再去筛（那会把同工单下别的派工单的记录一起带出来）。
        """
        wo = self._wo("sampling", wo_no="QP-SYNC", finished="30")
        d = self._dispatch(wo, no="QP-SYNC-RUN", status="running")
        record = QualityRecord.create_quality_record(
            work_order=wo, dispatch=d, qc_type="ipqc", result="pass",
            qty_checked=10, qty_defect=0, inspector="张检")

        self.assertEqual(d.qc_records.count(), 1)
        self.assertEqual(d.qc_records.first().pk, record.pk)
        self.assertEqual(record.dispatch_id, d.id)
        # 反向也要成立：工单视角仍能看到这条（工单级汇总不受影响）
        self.assertEqual(wo.qc_records.count(), 1)

        # 派工单维度的"检够了没有"也因为这条记录变了（抽检 30/10 要 3 次）
        self.assertEqual(wo.qc_progress()["gap_times"], 2)

        from mes.serializers import QualityRecordSerializer
        data = QualityRecordSerializer(record).data
        self.assertEqual(data["dispatch"], d.id)
        self.assertEqual(data["dispatch_no"], "QP-SYNC-RUN")

    def test_serializer_dispatch_no_is_null_when_detached(self):
        """只挂工单（dispatch=None）时 dispatch_no 必须是 null，不能 500。

        `source="dispatch.dispatch_no"` 在 dispatch 为空时会抛 AttributeError，
        全靠字段上的 allow_null=True 兜住。漏了它，一张整批终检记录就能让
        整个质检记录列表 500 —— 而列表页是常用页面。
        """
        wo = self._wo("sampling", wo_no="QP-NODP", finished="10")
        record = QualityRecord.create_quality_record(
            work_order=wo, qc_type="fqc", result="pass", qty_checked=10)
        from mes.serializers import QualityRecordSerializer
        data = QualityRecordSerializer(record).data
        self.assertIsNone(data["dispatch"])
        self.assertIsNone(data["dispatch_no"])

    def test_quality_records_filter_by_dispatch(self):
        """`?dispatch=N` 只返回这张派工单的质检记录（派工单详情页要用）。"""
        self._login()
        wo = self._wo("sampling", wo_no="QP-FILTER", finished="30")
        d1 = self._dispatch(wo, no="QP-FILTER-1", status="running")
        d2 = self._dispatch(wo, no="QP-FILTER-2", status="running")
        QualityRecord.create_quality_record(
            work_order=wo, dispatch=d1, qc_type="ipqc", result="pass",
            qty_checked=10)
        QualityRecord.create_quality_record(
            work_order=wo, dispatch=d2, qc_type="ipqc", result="pass",
            qty_checked=10)

        r = self.client.get(
            f"/api/v1/mes/quality-records/?dispatch={d1.id}")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["dispatch"], d1.id)


# ============================================================
# 排产应用（scheduling_apply）：历史派工单认领
# ============================================================
class SchedulingApplyTests(WorldMixin, TestCase):
    """应用排产结果时，**没挂工序的历史派工单必须被认领，而不是另建一张**。

    背景（2026-10-19 真实缺陷）：
    `scheduling_apply` 用 `(工单, 工序)` 定位派工单。早期派工单的 `step`
    是 NULL（那时还没有"派工单挂工序"的改造），于是永远匹配不上 →
    每次都"新建"，实测一张工单应用后从 3 张变成 7 张：
    同一道工序两张单、派工量虚增，而旧单的机台/计划一个字没动。
    用户看到的现象是「点了应用，但工单没排上」。

    这里的用例**不依赖 OR-Tools**：直接造一条 ScheduleRun(preview) 的
    result 快照，测的是应用逻辑本身（求解器另有专门的可用性探测）。
    """

    def setUp(self):
        from mdm.models import ProcessStep
        from mes.models import ScheduleMode, SchedulingPolicy

        self.wo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100",
            wo_no="QA-WO-SCH-0001", route=self.route,
            schedule_mode=ScheduleMode.AUTO, with_dispatch=False)
        # 两道工序，都配了工时（否则"缺工时"与"能否应用"会混在一起）
        self.st1 = ProcessStep.objects.create(
            route=self.route, seq=1, name="QA 印刷", workshop=FLEXO,
            std_hours=Decimal("1"), std_rate=Decimal("100"))
        self.st2 = ProcessStep.objects.create(
            route=self.route, seq=2, name="QA 制袋", workshop=BAG,
            std_hours=Decimal("2"), std_rate=Decimal("50"))

        self.m1 = qa_machine(FLEXO)
        self.m2 = qa_machine(BAG)

        self.policy = SchedulingPolicy.objects.create(
            name="QA 策略", objective="total_tardiness", is_default=True)
        # ⚠ 必须带角色：没有角色/车间授权的账号拿到的是**空集合**
        # （common/scope.py 的三态之一），而 apply / discard 现在按
        # visible_work_orders() 判范围 —— 空集合 = 一条也看不见 = 一律 404。
        # 这条测试考的是"认领旧派工单"，不是权限，所以给它一个能写全厂的账号。
        self.client.force_login(make_user(username="qa_sched", role="生产主管"))

    def _run(self, rows, status="preview"):
        """造一条排产记录（省掉求解器，直接给结果快照）。"""
        from mes.models import ScheduleRun

        return ScheduleRun.objects.create(
            policy=self.policy, status=status,
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=1, op_count=len(rows), result=rows)

    def _rows(self):
        return [
            {"wo_id": self.wo.id, "wo_no": self.wo.wo_no, "step_seq": 1,
             "step_name": "QA 印刷", "machine_id": self.m1.id,
             "machine_code": self.m1.code, "workshop": FLEXO,
             "start": 0, "end": 60, "minutes": 60},
            {"wo_id": self.wo.id, "wo_no": self.wo.wo_no, "step_seq": 2,
             "step_name": "QA 制袋", "machine_id": self.m2.id,
             "machine_code": self.m2.code, "workshop": BAG,
             "start": 60, "end": 120, "minutes": 60},
        ]

    def _apply(self, run):
        return self.client.post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")

    def test_claims_legacy_dispatch_instead_of_creating_duplicate(self):
        """没挂工序的旧派工单：被认领 + 补挂工序，不新增第二张。"""
        from mes.models import DispatchList

        legacy = DispatchList.objects.create(
            dispatch_no=f"{self.wo.wo_no}-01", work_order=self.wo,
            step=None, plan_qty=Decimal("100"),
            machine=self.m1, status="assigned")

        run = self._run([self._rows()[0]])   # 只排第 1 道
        r = self._apply(run)

        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(DispatchList.objects.filter(work_order=self.wo).count(), 1,
                         "旧单被认领，不该多出一张")
        legacy.refresh_from_db()
        self.assertEqual(legacy.step_id, self.st1.id,
                         "认领后必须补挂工序（否则下次又认不出来）")
        self.assertEqual(legacy.schedule_run_id, run.id,
                         "认领的派工单要挂上本次排产（AUTO 角标的事实来源）")
        self.assertEqual(r.json()["claimed"], 1, "返回里要如实说明认领了几张")

    def test_does_not_claim_reported_legacy_dispatch(self):
        """报过工的旧派工单**不许**认领：改它的工序等于篡改追溯链。"""
        from mes.models import DispatchList, ReportRecord

        legacy = DispatchList.objects.create(
            dispatch_no=f"{self.wo.wo_no}-01", work_order=self.wo,
            step=None, plan_qty=Decimal("100"),
            machine=self.m1, status="assigned")
        ReportRecord.objects.create(
            work_order=self.wo, dispatch=legacy, qty=Decimal("10"),
            good_qty=Decimal("10"))

        run = self._run([self._rows()[0]])
        r = self._apply(run)

        self.assertEqual(r.status_code, 200, r.content[:400])
        legacy.refresh_from_db()
        self.assertIsNone(legacy.step_id, "报过工的旧单不能被改写工序")
        self.assertIsNone(legacy.schedule_run_id, "也不该被算成本次排产的产物")
        self.assertEqual(
            DispatchList.objects.filter(work_order=self.wo).count(), 2,
            "既然不能认领，就只能新健一张（这是刻意接受的重复，不是漏改）")

    def test_started_workorder_is_blocked_once(self):
        """已开工的工单：被拦下，且**只报一条**（不是每道工序一条）。"""
        from mes.models import DispatchList, WoStatus

        self.wo.status = WoStatus.RUNNING
        self.wo.save(update_fields=["status"])

        run = self._run(self._rows())        # 两道工序 → 两行结果
        r = self._apply(run)

        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(len(body["blocked"]), 1,
                         "同一张工单只该出现在 blocked 里一次")
        self.assertEqual(DispatchList.objects.filter(work_order=self.wo).count(), 0,
                         "已开工的工单不能新增派工单")


class SchedulingMachineGuardTests(WorldMixin, TestCase):
    """排产必须校验机台可用性（2026-10-19 用户要求）。

    两处校验，判据必须一致（都只认 running / standby）：
      1. 求解阶段：候选机台只从可用机台里取（见 mes/views.py::_machines_by_workshop）；
      2. **应用阶段**：预览到应用之间机台可能刚变成故障/保养 ——
         这种情况必须整单拦下，不能把计划写到一台做不了的机器上。
    这里测第 2 条（第 1 条由求解器用例覆盖）。

    ## ⚠ 本类**不验车间权限** —— 见 ``SchedulingWriteScopeTests``
    本类账号故意用**不限车间**的生产主管，理由：让工单"属于某个车间"的唯一办法是
    给它挂一张该车间的派工单，而派工单一挂上，``apply`` 就会走"认领旧单"分支
    （``created`` 0 / ``claimed`` 1）—— 本类这三条机台断言全部失真。
    那等于为了补权限夹具，把机台判据测掉了。
    所以：**一个测试类只验一个契约**，权限的正向通过 + 越权 404 都在
    ``SchedulingWriteScopeTests`` 里（那边的工单本来就带派工单）。

    看到"账号不限车间"**不要顺手补权限用例** —— 那会把两件事又合回同一个夹具，
    将来认领逻辑变了，红的会是机台那几条，而报告上它们长得一样。
    """

    def setUp(self):
        from mdm.models import ProcessStep
        from mes.models import SchedulingPolicy

        self.wo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100",
            wo_no="QA-WO-MG-0001", route=self.route, with_dispatch=False)
        self.step = ProcessStep.objects.create(
            route=self.route, seq=1, name="QA 印刷", workshop=FLEXO,
            std_hours=Decimal("1"), std_rate=Decimal("100"))
        self.machine = qa_machine(FLEXO)
        self.policy = SchedulingPolicy.objects.create(
            name="QA 机台策略", objective="total_tardiness", is_default=True)
        # ⚠ 必须带角色：无角色账号的车间范围是**空集合**，而 apply 现在按
        # visible_work_orders() 判范围 —— 空集合 = 一律 404，这三条用例会
        # 在 404 上失败，看起来像"机台校验坏了"。本类考的是机台判据，不是权限。
        self.client.force_login(make_user(username="qa_mguard", role="生产主管"))

    def _run(self):
        from mes.models import ScheduleRun

        return ScheduleRun.objects.create(
            policy=self.policy, status="preview",
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=1, op_count=1,
            result=[{"wo_id": self.wo.id, "wo_no": self.wo.wo_no,
                     "step_seq": 1, "step_name": "QA 印刷",
                     "machine_id": self.machine.id,
                     "machine_code": self.machine.code,
                     "workshop": FLEXO,
                     "start": 0, "end": 60, "minutes": 60}])

    def _run_for(self, wo, machine, workshop):
        """任意工单/机台/车间的同一形状 run（越权对照用）。"""
        from mes.models import ScheduleRun

        return ScheduleRun.objects.create(
            policy=self.policy, status="preview",
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=1, op_count=1,
            result=[{"wo_id": wo.id, "wo_no": wo.wo_no,
                     "step_seq": 1, "step_name": "QA 工序",
                     "machine_id": machine.id,
                     "machine_code": machine.code,
                     "workshop": workshop,
                     "start": 0, "end": 60, "minutes": 60}])

    def test_fault_machine_blocks_whole_workorder(self):
        """机台在应用前变成故障 → 整单不落库，并在返回里说清楚是哪台。"""
        from mes.models import DispatchList

        self.machine.status = "fault"
        self.machine.save(update_fields=["status"])

        run = self._run()
        r = self.client.post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")

        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["created"], 0, "故障机台上不能新建派工单")
        self.assertEqual(body["updated"], 0, "也不该更新任何派工单")
        self.assertEqual(len(body["blocked"]), 1, "该工单要被明确拦下")
        self.assertIn("机台不可用", body["blocked"][0]["reason"])
        self.assertIn(self.machine.code, body["blocked"][0]["reason"],
                      "提示里要点名是哪台机台（否则用户还得自己找）")
        self.assertEqual(
            DispatchList.objects.filter(work_order=self.wo).count(), 0,
            "整单不落库：不能只写一半计划")

    def test_maintenance_machine_also_blocked(self):
        """保养中的机台同样不可用（与故障同一判据）。"""
        self.machine.status = "maintenance"
        self.machine.save(update_fields=["status"])
        run = self._run()
        body = self.client.post(
            f"/api/v1/mes/scheduling/runs/{run.id}/apply/").json()
        self.assertEqual(len(body["blocked"]), 1)
        self.assertIn("保养", body["blocked"][0]["reason"])

    def test_running_machine_applies_normally(self):
        """对照：机台运行中 → 正常落库（证明上面两条不是"永远拦"）。"""
        from mes.models import DispatchList

        self.machine.status = "running"
        self.machine.save(update_fields=["status"])
        run = self._run()
        body = self.client.post(
            f"/api/v1/mes/scheduling/runs/{run.id}/apply/").json()
        self.assertEqual(body["created"], 1, body)
        self.assertEqual(len(body["blocked"]), 0)
        d = DispatchList.objects.get(work_order=self.wo)
        self.assertEqual(d.machine_id, self.machine.id)

    def test_other_workshop_director_is_404_on_apply(self):
        """配对：别的车间的车间主任对这条 run **404**（权限收紧的那一半）。

        ⚠ 为什么本类的 ``self.wo`` 不带车间归属、账号用不限车间的生产主管：
        让工单"属于 FLEXO"的唯一办法是给它挂一张 FLEXO 派工单，而派工单一挂上，
        ``apply`` 就会走"认领旧单"分支 → ``created`` 变 0、``claimed`` 变 1，
        上面三条机台断言的 ``{created:0, updated:0}`` 与 ``created == 1`` 全部失真。
        那等于为了补权限夹具，把本类唯一的价值（机台判据）测掉了。

        所以职责分开：
          · 本类（机台判据）用不限车间的账号，保证一定能走到业务校验；
          · 越权的正/负对照放在 ``SchedulingWriteScopeTests``
            （``test_apply_own_workshop_still_works`` 200 / 本条 404），
            那里的工单本来就带派工单，计数断言也按"挂上本次 run"写。
        """
        from mes.models import ScheduleMode

        bag_wo = make_work_order(self.order_bag, BAG, plan_qty="100",
                                 wo_no="QA-WO-MG-BAG", schedule_mode=ScheduleMode.AUTO)
        bag_m = qa_machine(BAG)
        run = self._run_for(bag_wo, bag_m, BAG)

        # 本车间（BAG）的主任能应用 —— 证明这条 run 本身是好的，不是"永远 404"
        self.client.force_login(
            make_user("qa_mg_bag_dir", role="车间主任", workshops=[BAG]))
        ok = self.client.post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")
        self.assertEqual(ok.status_code, 200, ok.content[:400])

        # 换成了 flexo 的主任 → 这条 run 里的工单不在他范围内
        run2 = self._run_for(bag_wo, bag_m, BAG)
        self.client.force_login(
            make_user("qa_mg_flexo_dir", role="车间主任", workshops=[FLEXO]))
        r = self.client.post(f"/api/v1/mes/scheduling/runs/{run2.id}/apply/")
        self.assertEqual(r.status_code, 404, r.content[:400])


class ScheduleModeDerivedTests(WorldMixin, TestCase):
    """「排产方式」由事实派生，不是一个可以勾的选项（2026-10-19 用户拍板）。

    规则（用户原话）：
      · 通过自动排产算法排产到机台 → 自动排产
      · 通过手动点【派工】选机台   → 人工排产
      · 一张派工单都没有           → 未排产
    """

    def setUp(self):
        from mes.models import SchedulingPolicy

        self.wo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100",
            wo_no="QA-WO-SM-0001", route=self.route, with_dispatch=False)
        self.machine = qa_machine(FLEXO)
        self.policy = SchedulingPolicy.objects.create(
            name="QA 派生策略", objective="total_tardiness", is_default=False)

    def _facts(self):
        from mes.serializers import WorkOrderSerializer

        ser = WorkOrderSerializer(self.wo)
        return ser.data["schedule_mode"], ser.data["schedule_mode_display"]

    def test_no_dispatch_means_unscheduled(self):
        self.assertEqual(self._facts(), ("", "未排产"))

    def test_manual_dispatch_means_manual(self):
        DispatchList.objects.create(
            dispatch_no=f"{self.wo.wo_no}-01", work_order=self.wo,
            step=None, plan_qty=Decimal("100"),
            machine=self.machine, status="assigned", schedule_run=None)
        self.assertEqual(self._facts(), ("manual", "人工排产"))

    def test_auto_dispatch_means_auto(self):
        from mes.models import ScheduleRun

        run = ScheduleRun.objects.create(
            policy=self.policy, status="applied",
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=1, op_count=1, result=[])
        DispatchList.objects.create(
            dispatch_no=f"{self.wo.wo_no}-01", work_order=self.wo,
            step=None, plan_qty=Decimal("100"),
            machine=self.machine, status="assigned", schedule_run=run)
        self.assertEqual(self._facts(), ("auto", "自动排产"))

    def test_schedule_mode_is_read_only(self):
        """接口层面不能再写它：改下拉框不会改变任何机台安排。"""
        from mes.serializers import WorkOrderSerializer

        self.assertTrue(WorkOrderSerializer().fields["schedule_mode"].read_only,
                        "排产方式必须只读（由派工事实派生）")


# ============================================================
# 排产结果明细（GET /api/v1/mes/scheduling/runs/<pk>/）：甘特图数据源
# ============================================================
class SchedulingRunDetailTests(WorldMixin, TestCase):
    """排产方案明细接口的契约。

    这块最容易出的三个错，都**不报错**：
      · 把 ``result`` 里的 ``start``/``end`` 当成 ISO 时间 —— 那是**相对求解
        时刻的分钟偏移**（见 mes/scheduling.py::solve_schedule 的 docstring），
        当时间用会把整张甘特图画到 1970 年附近；
      · 历史 JSON 里一条脏数据让整页 500（而这条记录在概览列表里看着正常）；
      · 知道 pk 就能读到别车间的排产结果。
    """

    def setUp(self):
        from mdm.models import ProcessStep
        from mes.models import ScheduleMode, SchedulingPolicy

        self.st1 = ProcessStep.objects.create(
            route=self.route, seq=1, name="QA 印刷", workshop=FLEXO,
            std_hours=Decimal("1"), std_rate=Decimal("100"))
        self.wo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100",
            wo_no="QA-WO-DTL-0001", route=self.route,
            schedule_mode=ScheduleMode.AUTO)
        self.m1 = qa_machine(FLEXO)
        self.policy = SchedulingPolicy.objects.create(
            name="QA 明细策略", objective="total_tardiness", is_default=True)
        # 生产主管 = 不限车间（roles 里 workshops=None）。没有角色/车间授权的账号
        # 拿到的是**空集合**，本接口对它一律 404 —— 那是刻意的，见数据范围那条用例。
        self.user = make_user("qa_run_detail", role="生产主管")
        self.client.force_login(self.user)

    def _run(self, rows, *, solve_ms=0, status="preview"):
        from mes.models import ScheduleRun

        return ScheduleRun.objects.create(
            policy=self.policy, status=status,
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=1, op_count=len(rows), result=rows, solve_ms=solve_ms)

    def _rows(self):
        return [
            {"wo_id": self.wo.id, "wo_no": self.wo.wo_no, "step_seq": 1,
             "step_name": "QA 印刷", "machine_id": self.m1.id,
             "machine_code": self.m1.code, "machine_status": "running",
             "machine_status_display": "运行", "workshop": FLEXO,
             "start": 0, "end": 90, "minutes": 90},
            {"wo_id": self.wo.id, "wo_no": self.wo.wo_no, "step_seq": 2,
             "step_name": "QA 印刷续", "machine_id": self.m1.id,
             "machine_code": self.m1.code, "machine_status": "running",
             "machine_status_display": "运行", "workshop": FLEXO,
             "start": 90, "end": 150, "minutes": 60},
        ]

    def _get(self, pk):
        return self.client.get(f"/api/v1/mes/scheduling/runs/{pk}/")

    # ---------- 1. 正常路径 ----------
    def test_returns_ops_with_required_fields(self):
        run = self._run(self._rows())
        r = self._get(run.id)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()

        self.assertEqual(len(body["ops"]), 2)
        for row in body["ops"]:
            self.assertTrue(
                {"wo_id", "wo_no", "step_seq", "step_name", "machine_id",
                 "machine_code", "workshop", "start", "end", "minutes",
                 "start_at", "end_at"} <= set(row), f"缺字段：{row}")
            self.assertIsInstance(row["start"], int,
                                  "start 原样透传的是**分钟偏移**（整数）")
            self.assertRegex(row["start_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
        self.assertEqual(body["run"]["id"], run.id)
        self.assertEqual(body["run"]["status_display"], "待确认")
        self.assertEqual(body["run"]["policy_name"], self.policy.name)
        self.assertEqual(body["skipped"], 0)
        self.assertEqual(body["hidden"], 0)

    def test_range_is_min_start_max_end(self):
        run = self._run(self._rows())
        body = self._get(run.id).json()
        self.assertEqual(body["range"]["start"], body["ops"][0]["start_at"],
                         "range.start 应取所有 ops 里最早的 start")
        self.assertEqual(body["range"]["end"], body["ops"][1]["end_at"],
                         "range.end 应取所有 ops 里最晚的 end")

    def test_absolute_times_are_offsets_from_base_time(self):
        """start_at = base_time + start 分钟（不是"start 当绝对时间"）。"""
        import datetime as dt

        run = self._run(self._rows(), solve_ms=3000)
        body = self._get(run.id).json()
        base = dt.datetime.strptime(body["base_time"], "%Y-%m-%dT%H:%M:%S")
        first = dt.datetime.strptime(body["ops"][0]["start_at"],
                                     "%Y-%m-%dT%H:%M:%S")
        self.assertEqual((first - base).total_seconds(), 0,
                         "start=0 的那条应正好落在 base_time")
        second = dt.datetime.strptime(body["ops"][1]["end_at"],
                                      "%Y-%m-%dT%H:%M:%S")
        self.assertEqual((second - base).total_seconds(), 150 * 60,
                         "end=150 分钟的那条应落在 base_time+150min")

    def test_machines_list_only_those_in_ops(self):
        """泳道用的机台表：只含 ops 里出现过的，按车间+编码排序。"""
        other = qa_machine(BAG)
        run = self._run(self._rows())          # 只用到 flexo 的机台
        body = self._get(run.id).json()
        codes = [m["code"] for m in body["machines"]]
        self.assertEqual(codes, [self.m1.code])
        self.assertNotIn(other.code, codes, "没用到的机台不该出现在泳道表里")
        self.assertEqual(body["machines"][0]["workshop"], FLEXO)
        self.assertTrue(body["machines"][0]["name"])

    # ---------- 2. 历史脏数据：跳过并计数，不 500 ----------
    def test_dirty_row_missing_end_is_skipped_not_500(self):
        """缺 ``end`` 的历史行 → 200 + skipped>=1，且不画进 ops。"""
        rows = self._rows()
        rows.append({"wo_id": self.wo.id, "wo_no": self.wo.wo_no,
                     "step_seq": 9, "step_name": "脏数据行",
                     "machine_id": self.m1.id, "machine_code": self.m1.code,
                     "workshop": FLEXO, "start": 200, "minutes": 30})
        run = self._run(rows)

        r = self._get(run.id)
        self.assertEqual(r.status_code, 200,
                         "一条脏数据不该让整张甘特图 500")
        body = r.json()
        self.assertEqual(body["skipped"], 1)
        self.assertEqual(len(body["ops"]), 2, "缺 end 的那条不能出现在 ops 里")
        self.assertIn("跳过", body["note"], "跳过了却不说，等于静默丢数据")
        self.assertNotIn("1970", str(body["range"]))

    def test_unparsable_start_is_skipped_not_500(self):
        rows = self._rows()
        rows.append({"wo_id": self.wo.id, "machine_code": self.m1.code,
                     "start": "不是数字", "end": None, "minutes": 10})
        run = self._run(rows)
        r = self._get(run.id)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertGreaterEqual(r.json()["skipped"], 1)

    def test_empty_ops_gives_null_range(self):
        """空方案（现网 71 条里有 23 条）→ range 必须是 null，不是 1970 年。"""
        run = self._run([])
        body = self._get(run.id).json()
        self.assertIsNone(body["range"],
                          "空 ops 时 range 必须为 null —— 给 1970 会让时间轴跨 56 年")
        self.assertEqual(body["ops"], [])
        self.assertEqual(body["machines"], [])

    # ---------- 3. 404 ----------
    def test_unknown_pk_is_404(self):
        r = self._get(999999)
        self.assertEqual(r.status_code, 404)

    # ---------- 4. 数据范围 ----------
    def test_run_of_other_workshop_is_404(self):
        """别的车间的 run：**404 而不是 403**（403 等于确认这个 id 存在）。

        ⚠ 必须 force_login（不能用 force_authenticate）：车间隔离靠
        ``WorkshopScopeMiddleware`` 读 request.user，force_authenticate 绕过
        session 认证会让它看到 AnonymousUser → 空集合 → 假 404（见
        common/tests.py::AuthMethodScopeTests）。
        """
        bag_wo = make_work_order(
            self.order_bag, BAG, plan_qty="100", wo_no="QA-WO-DTL-BAG")
        bag_m = qa_machine(BAG)
        run = self._run([{"wo_id": bag_wo.id, "wo_no": bag_wo.wo_no,
                          "step_seq": 1, "step_name": "QA 制袋",
                          "machine_id": bag_m.id, "machine_code": bag_m.code,
                          "workshop": BAG, "start": 0, "end": 30,
                          "minutes": 30}])

        # 不限车间的账号能看（证明这条 run 本身是好的，不是"永远 404"）
        self.assertEqual(self._get(run.id).status_code, 200)

        self.client.force_login(
            make_user("qa_dir_flexo", role="车间主任", workshops=[FLEXO]))
        r = self._get(run.id)
        self.assertEqual(r.status_code, 404,
                         "车间主任不该因为知道 pk 就读到别车间的排产结果")

    def test_own_workshop_run_is_visible_to_director(self):
        """反向对照：本车间的 run 必须能看到（不能"一律 404"糊过去）。"""
        run = self._run(self._rows())
        self.client.force_login(
            make_user("qa_dir_flexo2", role="车间主任", workshops=[FLEXO]))
        r = self._get(run.id)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(len(r.json()["ops"]), 2)

    def test_mixed_run_only_returns_my_workshop_ops(self):
        """跨车间的 run：车间用户只看到自己那几条，其余计入 hidden。"""
        bag_wo = make_work_order(
            self.order_bag, BAG, plan_qty="100", wo_no="QA-WO-DTL-MIX")
        bag_m = qa_machine(BAG)
        rows = self._rows() + [
            {"wo_id": bag_wo.id, "wo_no": bag_wo.wo_no, "step_seq": 1,
             "step_name": "QA 制袋", "machine_id": bag_m.id,
             "machine_code": bag_m.code, "workshop": BAG,
             "start": 0, "end": 45, "minutes": 45}]
        run = self._run(rows)

        self.client.force_login(
            make_user("qa_dir_flexo3", role="车间主任", workshops=[FLEXO]))
        body = self._get(run.id).json()
        self.assertEqual(len(body["ops"]), 2, "只该返回 flexo 的两条")
        self.assertEqual(body["hidden"], 1)
        self.assertTrue(all(o["workshop"] == FLEXO for o in body["ops"]))
        self.assertIn("数据范围", body["note"])
        self.assertNotIn(bag_m.code, [m["code"] for m in body["machines"]],
                         "过滤掉的 op 的机台不该出现在泳道表里")


class SchedulingWriteScopeTests(WorldMixin, TestCase):
    """排产的**写**路径（apply / discard）与概览列表的数据范围。

    2026-10-21 的三个缺口（都是"看着正常、不报错"的那一类）：
      · ``apply`` 只校验 run 存在 + status=preview，**不看车间** ——
        知道 pk 就能把别的车间的派工单改写掉；
      · ``discard`` 同理，车间账号能把一条全厂排产标成"已放弃"；
      · ``overview.runs`` 是全表最近 10 条 —— ``pending`` 按车间过滤、
        ``runs`` 却全给，等于在同一屏上开了个后门。

    判据一律走 ``visible_work_orders()``（工单所属车间），
    越权回 **404**（403 等于确认 id 存在）。每条正向用例都是必需的：
    没有它，"把判据写死成 404"也能让越权用例变绿。
    """

    def setUp(self):
        from mdm.models import ProcessStep
        from mes.models import ScheduleMode, SchedulingPolicy

        self.st1 = ProcessStep.objects.create(
            route=self.route, seq=1, name="QA 印刷", workshop=FLEXO,
            std_hours=Decimal("1"), std_rate=Decimal("100"))
        # ⚠ 两张工单都必须带派工单（`make_work_order` 默认就建一张，别传
        # with_dispatch=False）：工单上已经没有 workshop 字段了，车间归属的
        # **唯一**来源是 ``DispatchList.workshop``。没有派工单的工单对任何
        # 车间账号都是不可见的（visible_work_orders 用 Exists 子查询），
        # 于是本套用例会全部退化成"一律 404" —— 那正是最该防的假绿。
        self.wo_flexo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100",
            wo_no="QA-WO-SC-FLEXO", route=self.route,
            schedule_mode=ScheduleMode.AUTO)
        self.wo_bag = make_work_order(
            self.order_bag, BAG, plan_qty="100",
            wo_no="QA-WO-SC-BAG", route=self.route,
            schedule_mode=ScheduleMode.AUTO)
        self.m_flexo = qa_machine(FLEXO)
        self.m_bag = qa_machine(BAG)
        self.policy = SchedulingPolicy.objects.create(
            name="QA 范围策略", objective="total_tardiness", is_default=True)

        # 不限车间（roles 里 workshops=None）—— 正向对照用它
        self.boss = make_user("qa_sc_boss", role="生产主管")
        # 只管柔印车间 —— 越权用例用它
        self.flexo_dir = make_user("qa_sc_flexo", role="车间主任",
                                   workshops=[FLEXO])

    # ---------- 夹具 ----------
    def _run(self, rows, status="preview"):
        from mes.models import ScheduleRun

        return ScheduleRun.objects.create(
            policy=self.policy, status=status,
            objective="total_tardiness", solver_status="OPTIMAL",
            wo_count=len({r["wo_id"] for r in rows}), op_count=len(rows),
            result=rows)

    def _row(self, wo, machine, workshop):
        return {"wo_id": wo.id, "wo_no": wo.wo_no, "step_seq": 1,
                "step_name": self.st1.name, "machine_id": machine.id,
                "machine_code": machine.code, "machine_status": "running",
                "workshop": workshop, "start": 0, "end": 60, "minutes": 60}

    def _flexo_run(self):
        return self._run([self._row(self.wo_flexo, self.m_flexo, FLEXO)])

    def _bag_run(self):
        return self._run([self._row(self.wo_bag, self.m_bag, BAG)])

    def _mixed_run(self):
        return self._run([self._row(self.wo_flexo, self.m_flexo, FLEXO),
                          self._row(self.wo_bag, self.m_bag, BAG)])

    def _post(self, url):
        return self.client.post(url)

    # ---------- 1. apply：正向对照 ----------
    def test_apply_own_workshop_still_works(self):
        """反向对照：本车间的 run 必须**还能**应用。

        没有这条，把判据改成"一律 404"也能让下面两条越权用例变绿 ——
        那种"修绿"比不修更糟：车间永远不会再能确认排产，而且没人报错。
        """
        from mes.models import DispatchList

        run = self._flexo_run()
        self.client.force_login(self.flexo_dir)
        r = self._post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(
            DispatchList.objects.filter(work_order=self.wo_flexo,
                                        schedule_run=run).count(), 1,
            "本车间的排产应用后必须真的落下派工单（挂上本次 run）")
        run.refresh_from_db()
        self.assertEqual(run.status, "applied")

    # ---------- 2. apply：越权 404 且**一个字节都没写** ----------
    def test_apply_other_workshop_is_404_and_writes_nothing(self):
        from mes.models import DispatchList

        run = self._bag_run()
        self.client.force_login(self.flexo_dir)
        r = self._post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")

        self.assertEqual(r.status_code, 404,
                         "车间主任不该因为知道 pk 就把别车间的派工单改掉")
        self.assertEqual(
            DispatchList.objects.filter(schedule_run=run).count(), 0,
            "越权请求不该落下任何派工单（schedule_run 是本次 run 的产物标记）")
        run.refresh_from_db()
        self.assertEqual(run.status, "preview",
                         "校验失败时 run 状态必须原样 —— 改了一半比不改更糟")

    def test_apply_mixed_run_is_404_not_partial(self):
        """跨车间 run：**整条不给**，不是"只应用我车间那半"。

        写是原子的。放行一半会让现场拿到一张做了一半的计划
        （静默丢弃），而管理层那边以为整份方案都生效了。
        """
        from mes.models import DispatchList

        run = self._mixed_run()
        self.client.force_login(self.flexo_dir)
        r = self._post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")

        self.assertEqual(r.status_code, 404,
                         "混合 run 含别的车间的工单 —— 越权就必须 404")
        self.assertEqual(DispatchList.objects.filter(schedule_run=run).count(), 0,
                         "不许出现「只应用了一半」的派工单")
        run.refresh_from_db()
        self.assertEqual(run.status, "preview")

    def test_unscoped_user_can_apply_mixed_run(self):
        """管理层（不限车间）仍可应用混合 run —— 否则就是把所有人一起限死。"""
        from mes.models import DispatchList

        run = self._mixed_run()
        self.client.force_login(self.boss)
        r = self._post(f"/api/v1/mes/scheduling/runs/{run.id}/apply/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(DispatchList.objects.filter(schedule_run=run).count(), 2,
                         "两张工单都该落下派工单（管理层不受车间限制）")

    # ---------- 3. discard：正向 + 越权 ----------
    def test_discard_own_workshop_still_works(self):
        run = self._flexo_run()
        self.client.force_login(self.flexo_dir)
        r = self._post(f"/api/v1/mes/scheduling/runs/{run.id}/discard/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        run.refresh_from_db()
        self.assertEqual(run.status, "discarded")

    def test_discard_other_workshop_is_404(self):
        run = self._bag_run()
        self.client.force_login(self.flexo_dir)
        r = self._post(f"/api/v1/mes/scheduling/runs/{run.id}/discard/")

        self.assertEqual(r.status_code, 404)
        run.refresh_from_db()
        self.assertEqual(run.status, "preview",
                         "别车间的账号把全厂排产标成「已放弃」，管理层只会看到结果")
        self.assertNotIn("已放弃", run.note or "")

    # ---------- 4. overview 列表 ----------
    def test_overview_lists_only_my_workshop_runs(self):
        mine, other = self._flexo_run(), self._bag_run()

        self.client.force_login(self.flexo_dir)
        ids = [x["id"] for x in self.client.get(
            "/api/v1/mes/scheduling/overview/").json()["runs"]]
        self.assertIn(mine.id, ids, "自己车间的排产必须出现在概览里")
        self.assertNotIn(other.id, ids,
                         "别的车间的排产记录不该出现在概览里")

    def test_overview_hides_unattributable_runs_from_scoped_user(self):
        """判不出归属的 run（空 result）对车间账号不显示。

        漏一条有人会来问，错给一条没人知道 —— 空 result 判不出是哪个车间，
        所以按"不给"处理。管理层仍能看到（那是他们的排产历史）。
        """
        empty = self._run([])

        self.client.force_login(self.flexo_dir)
        ids = [x["id"] for x in self.client.get(
            "/api/v1/mes/scheduling/overview/").json()["runs"]]
        self.assertNotIn(empty.id, ids, "判不出车间就不给车间账号看")

        self.client.force_login(self.boss)
        ids = [x["id"] for x in self.client.get(
            "/api/v1/mes/scheduling/overview/").json()["runs"]]
        self.assertIn(empty.id, ids, "管理层仍应看到空方案的记录（它不是脏数据）")

    def test_overview_mixed_run_is_listed_for_both_workshops(self):
        """混合 run 对两个车间都可见 —— 读允许"部分可见"，与写不同。"""
        mixed = self._mixed_run()

        self.client.force_login(self.flexo_dir)
        self.assertIn(mixed.id, [x["id"] for x in self.client.get(
            "/api/v1/mes/scheduling/overview/").json()["runs"]])

        bag_dir = make_user("qa_sc_bag", role="车间主任", workshops=[BAG])
        self.client.force_login(bag_dir)
        self.assertIn(mixed.id, [x["id"] for x in self.client.get(
            "/api/v1/mes/scheduling/overview/").json()["runs"]])



class WithdrawDispatchTests(WorldMixin, TestCase):
    """撤回派工单（含冲销报工）—— 2026-10-26 用户口径。

    用户原话：「撤回指的是'取消'，状态回退到上一步：派工单从设备上撤回车间，
    处于待分配状态」；「也能撤执行中（需冲销报工）」。

    这里钉四件事：
      ① 已派工（未开工）撤回 → 回「待派工」+ 机台清空；
      ② 执行中（有报工）撤回 → 报工被**标记冲销**、工单产量**回减**；
      ③ 已完工不能撤回（既成事实）；
      ④ 已入库不能撤回（库存已加，本版不做入库红冲）。
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from mes.models import DispatchList

        cls.user = make_user("qa_withdraw", role="生产主管")
        cls.wo = make_work_order(cls.order_flexo, FLEXO, plan_qty="100",
                                 with_dispatch=False)
        cls.d_assigned = DispatchList.objects.create(
            dispatch_no="QA-WD-ASSIGNED", work_order=cls.wo, workshop=FLEXO,
            machine=qa_machine(FLEXO), plan_qty=Decimal("100"),
            status="assigned")
        cls.d_running = DispatchList.objects.create(
            dispatch_no="QA-WD-RUNNING", work_order=cls.wo, workshop=FLEXO,
            machine=qa_machine(FLEXO), plan_qty=Decimal("100"),
            status="running")

    def setUp(self):
        self.client.force_login(self.user)

    def _withdraw(self, dispatch, reason="QA 撤回"):
        return self.client.post(f"/api/v1/mes/dispatches/{dispatch.pk}/withdraw/",
                                {"reason": reason}, format="json")

    def test_assigned_back_to_pending_and_machine_cleared(self):
        r = self._withdraw(self.d_assigned)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.d_assigned.refresh_from_db()
        self.assertEqual(self.d_assigned.status, "pending")
        self.assertIsNone(self.d_assigned.machine, "撤回必须把机台清掉，回到车间")
        self.assertIsNone(self.d_assigned.actual_start)
        self.assertIn("撤回", self.d_assigned.remark)

    def test_running_withdraw_reverses_reports(self):
        from mes.services import WorkOrderService
        from mes.models import ReportRecord

        WorkOrderService.report_progress(
            self.wo.pk, qty=40, good=40, dispatch_id=self.d_running.pk, actor="qa")
        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.finished_qty), 40.0)

        r = self._withdraw(self.d_running)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()["withdraw_summary"]
        self.assertEqual(body["reversed_reports"], 1)
        self.assertEqual(float(body["reversed_qty"]), 40.0)

        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.finished_qty), 0.0, "工单产量没回减")
        self.assertEqual(float(self.wo.good_qty), 0.0)

        rep = ReportRecord.objects.get(dispatch=self.d_running)
        self.assertIsNotNone(rep.reversed_at, "报工必须被标记冲销（不删凭证）")
        self.assertEqual(rep.reversed_by, "qa_withdraw")

        self.d_running.refresh_from_db()
        self.assertEqual(self.d_running.status, "pending")
        self.assertEqual(float(self.d_running.done_qty), 0.0)

    def test_done_dispatch_cannot_be_withdrawn(self):
        self.d_assigned.status = "done"
        self.d_assigned.save(update_fields=["status"])
        r = self._withdraw(self.d_assigned)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("已完工", r.json()["detail"])

    def test_inbound_started_blocks_withdraw(self):
        from wms.models import InboundOrder

        InboundOrder.objects.create(
            order_no="QA-WD-IN-1", biz_type="production",
            source_no=self.d_assigned.dispatch_no, warehouse=self.wh_flexo,
            status="confirmed")
        r = self._withdraw(self.d_assigned)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("入库单", r.json()["detail"])

    def test_finished_stock_movement_blocks_terminal_withdraw(self):
        from wms.services import wms_service
        wms_service.inbound(self.wo.product.code, self.loc_finished, 1,
                            ref_type="work_order", ref_no=self.wo.wo_no)
        response = self._withdraw(self.d_running)
        self.assertEqual(response.status_code, 400)
        self.assertIn("入库流水", response.json()["detail"])

    def test_confirmed_transfer_blocks_withdraw(self):
        from wms.models import TransferOrder
        TransferOrder.objects.create(order_no="QA-WD-TRANSFER", source_no=self.d_running.dispatch_no,
            from_warehouse=self.wh_flexo, to_warehouse=self.wh_finished, status="confirmed")
        response = self._withdraw(self.d_running)
        self.assertEqual(response.status_code, 400)
        self.assertIn("移库单", response.json()["detail"])

    def test_withdraw_intermediate_report_does_not_reduce_finished_goods(self):
        from mdm.models import ProcessRoute
        from mes.models import ReportRecord
        from mes.services import WorkOrderService
        route = ProcessRoute.objects.create(code="QA-WD-ROUTE", name="撤回测试", product=self.wo.product)
        first = route.steps.create(seq=1, name="上道", workshop=FLEXO)
        route.steps.create(seq=2, name="末道", workshop=FLEXO)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.d_running.step = first
        self.d_running.save(update_fields=["step"])
        WorkOrderService.report_progress(self.wo.pk, qty=10, good=10, dispatch_id=self.d_running.pk)
        response = self._withdraw(self.d_running)
        self.assertEqual(response.status_code, 200, response.content)
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.finished_qty, 0)
        self.assertIsNotNone(ReportRecord.objects.get(dispatch=self.d_running).reversed_at)


class DocumentQrTests(WorldMixin, TestCase):
    """工单 / 派工单二维码（2026-10-26）：接口出 SVG，扫码页只读且无需登录。"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from mes.models import DispatchList

        cls.user = make_user("qa_qr", role="生产主管")
        cls.wo = make_work_order(cls.order_flexo, FLEXO, plan_qty="10",
                                 with_dispatch=False)
        cls.dp = DispatchList.objects.create(
            dispatch_no="QA-QR-DP-1", work_order=cls.wo, workshop=FLEXO,
            machine=qa_machine(FLEXO), plan_qty=Decimal("10"))

    def setUp(self):
        self.client.force_login(self.user)

    def test_workorder_qr_and_page(self):
        r = self.client.get(f"/api/v1/mes/work-orders/{self.wo.pk}/qr/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        d = r.json()
        self.assertIn("<svg", d["svg"])
        token = d["url"].rstrip("/").split("/")[-1]
        page = self.client.get(f"/scan/object/{token}/")   # 未登录
        self.assertEqual(page.status_code, 200, page.content[:300])
        self.assertIn(self.wo.wo_no, page.content.decode())

    def test_dispatch_qr_and_page(self):
        r = self.client.get(f"/api/v1/mes/dispatches/{self.dp.pk}/qr/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        d = r.json()
        token = d["url"].rstrip("/").split("/")[-1]
        page = self.client.get(f"/scan/object/{token}/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(self.dp.dispatch_no, page.content.decode())

    def test_tampered_token_404(self):
        self.assertEqual(self.client.get("/scan/object/bad/").status_code, 404)


# ============================================================
# 生产入库的两个入口：扫码 / 后台按单号（2026-10-26）
# ============================================================
class InboundEntryTests(WorldMixin, TestCase):
    """完工只建单之后，把货推完的两条路：现场扫码、办公室按单号。

    钉三件事：
      ① 两个入口走**同一条实现**（`receive_all_and_putaway`）—— 库存口径只有一份，
         否则迟早出现"扫码按应收收、人工按实收收"，而两边都不报错；
      ② 幂等：仓管会连点、单子会被重复扫，重复确认不能把库存翻倍；
      ③ 待入库清单只认生产入库单 —— 采购来料有自己的流程，混进来
         会让仓管以为漏收了。
    """

    def setUp(self):
        from dashboard.roles import sync_roles
        from mdm.models import ProcessRoute
        from wms.models import Location, Warehouse

        sync_roles()
        self.user = make_user("qa_inbound_entry", role="生产主管")
        self.client.force_login(self.user)

        self.line_wh = Warehouse.objects.create(
            code="QA-IE-LS", name="QA 制袋线边仓", wtype="line_side",
            workshop=BAG)
        self.line_loc = Location.objects.create(warehouse=self.line_wh,
                                                code="IE-LS-01")
        self.fin_wh = Warehouse.objects.create(
            code="QA-IE-FIN", name="QA 成品仓", wtype="finished")
        Location.objects.create(warehouse=self.fin_wh, code="IE-FIN-01")
        route = ProcessRoute.objects.get(code="QA-R-01")
        self.step = route.steps.create(
            seq=1, name="制袋", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.line_wh, output_mode="inbound")
        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="100",
                                  with_dispatch=False)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.d = DispatchList.objects.create(
            dispatch_no="QA-IE-BAG", work_order=self.wo, step=self.step,
            workshop=BAG, machine=qa_machine(BAG), plan_qty=Decimal("100"))

    def _report(self, qty=100):
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=qty, good=qty, dispatch_id=self.d.pk, actor="qa")

    def _line_stock(self):
        from wms.models import Inventory

        row = Inventory.objects.filter(material_code=self.p_flexo.code,
                                       location=self.line_loc).first()
        return float(row.quantity) if row else 0.0

    def _apply(self):
        from mes.receipt_applications import create_turnover_label, create_receipt_application
        self.d.refresh_from_db()
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d.pk, quantity=100)
        order = create_receipt_application(self.wo.pk, dispatch_id=self.d.pk,
            turnover_label_id=label.pk, quantity=100, request_key='ie-apply', source_station='车间交接口')
        return label, order

    def test_scan_confirm_posts_stock_and_is_idempotent(self):
        from django.contrib.auth import get_user_model
        self._report()
        self.assertEqual(self._line_stock(), 0.0)
        label, order = self._apply()
        task = order.lines.get().tasks.get()
        self.assertEqual(self._line_stock(), 0.0)
        user = get_user_model().objects.create_superuser('ie-warehouse', 'ie@example.test', 'test')
        self.client.force_login(user)
        base = f'/api/v1/wms/tasks/{task.pk}/'
        r = self.client.post(base+'production-destination/', {'location':self.line_loc.pk})
        self.assertEqual(r.status_code, 200, r.content)
        payload = {'label_no':label.label_no, 'location_code':self.line_loc.code}
        r = self.client.post(base+'production-arrival/', payload)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self._line_stock(), 100.0)
        r = self.client.post(base+'production-arrival/', payload)
        self.assertTrue(r.json()['already'])
        self.assertEqual(self._line_stock(), 100.0)

    def test_api_confirm_by_order_no(self):
        self._report()
        label, order = self._apply()
        r = self.client.post('/api/v1/mes/inbound/confirm/', {'order_no': order.order_no})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(self._line_stock(), 0.0, '旧单号入口不能绕过搬运任务')

    def test_api_confirm_rejects_blank_and_unknown(self):
        r = self.client.post("/api/v1/mes/inbound/confirm/", {"order_no": "  "})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/v1/mes/inbound/confirm/",
                             {"order_no": "IN-NOT-EXIST"})
        self.assertEqual(r.status_code, 404)

    def test_api_pending_lists_production_only(self):
        """待入库清单：只给生产入库单，采购来料不混进来。"""
        from wms.services import confirm_inbound_order, create_inbound_order

        self._report()
        self._apply()
        # 一张采购入库单（草稿→确认），它不该出现在待入库清单里
        po = create_inbound_order(
            self.fin_wh,
            [{"material_code": "QA-IE-MAT", "material_name": "来料",
              "unit": "个", "plan_qty": Decimal("5")}],
            biz_type="purchase", source_no="PO-1", actor="qa")
        confirm_inbound_order(po, actor="qa")

        r = self.client.get("/api/v1/mes/inbound/pending/")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["count"], 1, body)
        self.assertEqual(body["rows"][0]["source_no"], self.d.dispatch_no)
        self.assertEqual(body["rows"][0]["pending_qty"], "100")

    def test_api_confirm_rejects_purchase_order(self):
        from wms.services import confirm_inbound_order, create_inbound_order

        po = create_inbound_order(
            self.fin_wh,
            [{"material_code": "QA-IE-MAT2", "material_name": "来料",
              "unit": "个", "plan_qty": Decimal("5")}],
            biz_type="purchase", source_no="PO-2", actor="qa")
        confirm_inbound_order(po, actor="qa")
        r = self.client.post("/api/v1/mes/inbound/confirm/",
                             {"order_no": po.order_no})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("不是生产入库单", r.json()["detail"])


class BackflushByOperationTests(WorldMixin, TestCase):
    """倒扣按**工序**扣（2026-10-27 用户拍板「BOM 行挂工序」之后的新口径）。

    钉两件事，每件都对应一个改之前真实存在的漏洞：

      ① **完工入库的工序也要扣料**。改之前只在「原位流转（不入库）」时扣，
         于是制布吃粒子、制袋吃布和提手全都不扣 —— 实测全库
         `dispatch_step` 的**出库流水 0 条**，料耗这条链从没走通过。

      ② **只扣挂在本工序下的行**。改之前按"该产品 BOM 的全部采购料"扣，
         一条路线有两道原位流转工序时（保鲜袋：提手 + 凹印）会各扣一遍全料。
    """

    def setUp(self):
        from mdm.models import Bom as BomModel, Operation, ProcessRoute
        from wms.models import (Inventory, Location, Warehouse)

        Bom_ = BomModel
        self.bag_op = Operation.objects.get(code="BAG")
        self.print_op = Operation.objects.get(code="PRINT")

        self.raw = Warehouse.objects.create(code="QA-BF-RAW", name="QA 原料仓",
                                            wtype="raw")
        self.raw_loc = Location.objects.create(warehouse=self.raw, code="BF-R01")
        self.fin = Warehouse.objects.create(code="QA-BF-FIN", name="QA 成品仓",
                                            wtype="finished")
        self.fin_loc = Location.objects.create(warehouse=self.fin, code="BF-F01")
        Inventory.objects.create(material_code="QA-BF-MAT", location=self.raw_loc,
                                 quantity=Decimal("100"), unit="kg")

        self.route = ProcessRoute.objects.get(code="QA-R-01")
        # 一道「完工入库」的工序 —— 重点是它**不是**原位流转，改之前根本不扣料
        self.step = self.route.steps.create(
            seq=1, name="制袋", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.fin, output_mode="inbound",
            operation=self.bag_op)
        # 另一道凹印（原位流转），用来验证"只扣本工序的行"
        self.step_print = self.route.steps.create(
            seq=2, name="凹印", workshop=BAG, output_product=self.p_flexo,
            output_warehouse=self.fin, output_mode="none",
            operation=self.print_op)

        root = Bom_.objects.create(product=self.p_flexo, quantity=Decimal("1"),
                                   unit="个")
        # 这行挂在「制袋」：报工 10 个、每 1 个用 2 kg → 应扣 20 kg
        Bom_.objects.create(product=self.p_flexo, parent=root,
                            material_code="QA-BF-MAT", material_name="测试料",
                           quantity=Decimal("2"), unit="kg",
                           operation=self.bag_op)
        # 这行挂在「凹印」：制袋完工时**不该**扣它
        Bom_.objects.create(product=self.p_flexo, parent=root,
                            material_code="QA-BF-INK", material_name="测试油墨",
                           quantity=Decimal("5"), unit="kg",
                           operation=self.print_op)
        Inventory.objects.create(material_code="QA-BF-INK", location=self.raw_loc,
                                 quantity=Decimal("50"), unit="kg")
        root.header.audit('qa')

        self.wo = make_work_order(self.order_flexo, BAG, plan_qty="10",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        self.d = DispatchList.objects.create(
            dispatch_no="QA-BF-BAG", work_order=self.wo, step=self.step,
            workshop=BAG, machine=qa_machine(BAG), plan_qty=Decimal("10"))

    def _stock(self, code):
        from wms.models import Inventory

        row = Inventory.objects.filter(material_code=code).first()
        return float(row.quantity) if row else 0.0

    def test_inbound_step_also_backflushes(self):
        """① 完工入库的工序也要扣料（改之前它一分钱都不扣）。"""
        from mes.services import WorkOrderService

        self.assertEqual(self._stock("QA-BF-MAT"), 100.0, "夹具初始库存")
        WorkOrderService.report_progress(
            self.wo.pk, qty=10, good=10, dispatch_id=self.d.pk, actor="qa")

        self.assertEqual(self._stock("QA-BF-MAT"), 80.0,
                         "完工入库的工序没有扣料 —— 料耗这条链等于没接上")

    def test_only_own_operation_rows_are_deducted(self):
        """② 制袋完工只扣「制袋」下的行，不碰「凹印」的油墨。"""
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=10, good=10, dispatch_id=self.d.pk, actor="qa")

        self.assertEqual(self._stock("QA-BF-INK"), 50.0,
                         "把别的工序的料也扣了 —— 两道工序会各扣一遍全料")

    def test_backflush_movement_points_to_dispatch(self):
        """流水的业务来源仍是派工单 —— 现场对账靠它，不是靠任务号。"""
        from mes.services import WorkOrderService

        WorkOrderService.report_progress(
            self.wo.pk, qty=10, good=10, dispatch_id=self.d.pk, actor="qa")
        mv = StockMovement.objects.filter(ref_no=self.d.dispatch_no,
                                          mtype="outbound").first()
        self.assertIsNotNone(mv, "没有产生倒扣出库流水")
        self.assertEqual(mv.ref_type, "dispatch_step")
        self.assertEqual(float(mv.quantity), 20.0)
