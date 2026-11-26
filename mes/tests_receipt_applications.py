from django.test import TestCase
from common.tests import FLEXO, WorldMixin, make_work_order
from mes.models import DispatchList, DispatchStatus, ReportRecord, WoStatus
from mes.receipt_applications import create_receipt_application, create_turnover_label
from wms.models import Inventory, StockMovement
from wms.services import complete_warehouse_task, receive_all_and_putaway, assign_task_to_equipment


class ReceiptApplicationTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False)
        self.wo.status = WoStatus.DONE
        self.wo.good_qty = 9
        self.wo.save(update_fields=['status', 'good_qty'])
        ReportRecord.objects.create(work_order=self.wo, qty=10, good_qty=9, scrap_qty=1)

    def test_partial_application_then_warehouse_receipt(self):
        first = create_receipt_application(self.wo.pk, quantity=4, request_key='first', actor='qa')
        self.assertEqual(first.pk, create_receipt_application(self.wo.pk, quantity=4, request_key='first').pk)
        with self.assertRaisesRegex(ValueError, '不同的申请'):
            create_receipt_application(self.wo.pk, quantity=3, request_key='first')
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())
        second = create_receipt_application(self.wo.pk, quantity=5, request_key='second', actor='qa')
        with self.assertRaisesRegex(ValueError, '超过可申请'):
            create_receipt_application(self.wo.pk, quantity=1, request_key='third')
        for order in (first, second):
            line = order.lines.get()
            task = line.tasks.get()
            self.assertEqual(line.received_qty, 0)
            complete_warehouse_task(task, location=line.target_location, actor='qa')
        self.assertEqual(Inventory.objects.get(material_code=self.wo.product.code, batch_no=self.wo.wo_no).quantity, 9)

    def test_legacy_output_blocks_label_before_creating_it(self):
        from mes.models import ProductionTurnoverLabel
        StockMovement.objects.create(movement_no='QA-LEGACY-LABEL', mtype='inbound',
            material_code=self.wo.product.code, location=self.loc_finished, quantity=1,
            ref_type='work_order', ref_no=self.wo.wo_no)
        with self.assertRaisesRegex(ValueError, '历史产出或入库记录'):
            create_turnover_label(self.wo.pk, quantity=1)
        self.assertFalse(ProductionTurnoverLabel.objects.filter(work_order=self.wo).exists())

    def test_arrival_rechecks_reversed_or_reduced_report(self):
        from django.utils import timezone
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='recheck')
        line = order.lines.get()
        task = line.tasks.get()
        report = self.wo.reports.get()
        report.reversed_at = timezone.now()
        report.save(update_fields=['reversed_at'])
        with self.assertRaisesRegex(ValueError, '有效合格报工不存在'):
            complete_warehouse_task(task, location=line.target_location, actor='qa')
        report.reversed_at = None
        report.good_qty = 3
        report.save(update_fields=['reversed_at', 'good_qty'])
        with self.assertRaisesRegex(ValueError, '已有申请数量超过有效报工数量'):
            complete_warehouse_task(task, location=line.target_location, actor='qa')
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())
        line.refresh_from_db()
        self.assertEqual(line.received_qty, 0)

    def test_arrival_rechecks_quality_batch_release(self):
        from common.dicts import label_of
        from mes.models import QualityBatch, QualityBatchEvent
        dispatch = DispatchList.objects.create(dispatch_no='QA-QC-RECHECK', work_order=self.wo,
            workshop=FLEXO, machine=self.m_flexo, plan_qty=10, status=DispatchStatus.DONE)
        self.wo.reports.all().delete()
        unit = label_of('uom', self.wo.product.unit)
        batch = QualityBatch.objects.create(work_order=self.wo, dispatch=dispatch,
            batch_no='QA-QC-BATCH', quantity=10, unit=unit)
        event = QualityBatchEvent.objects.create(batch=batch, kind=QualityBatchEvent.INSPECT,
            quantity=10, good_qty=9, request_key='inspection')
        ReportRecord.objects.create(work_order=self.wo, dispatch=dispatch, quality_batch=batch,
            qty=9, good_qty=9, unit=unit)
        label = create_turnover_label(self.wo.pk, dispatch_id=dispatch.pk, batch_id=batch.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, dispatch_id=dispatch.pk,
            turnover_label_id=label.pk, quantity=4, request_key='qc-recheck')
        line = order.lines.get()
        event.good_qty = 3
        event.save(update_fields=['good_qty'])
        with self.assertRaisesRegex(ValueError, '超过已检验合格数量'):
            complete_warehouse_task(line.tasks.get(), location=line.target_location, actor='qa')
        self.assertFalse(StockMovement.objects.filter(material_code=self.wo.product.code, mtype='inbound').exists())

    def test_full_inspection_rechecked_before_label_and_arrival(self):
        from mes.models import QualityRecord
        self.wo.inspection_mode = 'full'
        self.wo.save(update_fields=['inspection_mode'])
        inspection = QualityRecord.objects.create(work_order=self.wo, qc_type='fqc', result='pass', qty_checked=9, qty_defect=0)
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='full-recheck')
        inspection.qty_checked = 3
        inspection.save(update_fields=['qty_checked'])
        with self.assertRaisesRegex(ValueError, '超过当前检验合格数量'):
            create_turnover_label(self.wo.pk, quantity=1)
        line = order.lines.get()
        with self.assertRaisesRegex(ValueError, '超过当前检验合格数量'):
            complete_warehouse_task(line.tasks.get(), location=line.target_location, actor='qa')
        line.refresh_from_db()
        self.assertEqual(line.received_qty, 0)
        self.assertFalse(StockMovement.objects.filter(material_code=self.wo.product.code, mtype='inbound').exists())

    def test_legacy_anonymous_report_qr_cannot_confirm_stock(self):
        from mes.scan import report_token
        report = self.wo.reports.get()
        response = self.client.post('/api/v1/scan/report/' + report_token(report.pk) + '/receive/',
                                    data='{}', content_type='application/json')
        self.assertEqual(response.status_code, 410)
        self.assertFalse(StockMovement.objects.filter(ref_no=self.wo.wo_no, mtype='inbound').exists())

    def test_manual_arrival_requires_matching_label_and_is_idempotent(self):
        from django.contrib.auth import get_user_model
        from mes.receipt_views import _label_path
        user = get_user_model().objects.create_superuser('warehouse-admin', 'warehouse@example.test', 'test')
        self.client.force_login(user)
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='manual')
        line = order.lines.get()
        task = line.tasks.get()
        self.assertFalse(self.client.get(_label_path(label)).context['label_info']['can_confirm_arrival'])
        pool = self.client.get('/api/v1/wms/task-pool/')
        self.assertEqual(pool.status_code, 200, pool.content)
        task_row = next(row for row in pool.json()['tasks'] if row['id'] == task.pk)
        self.assertEqual(task_row['production_warehouse'], order.warehouse_id)
        base = f'/api/v1/wms/tasks/{task.pk}/'
        r = self.client.post(base + 'production-destination/', {'location': line.target_location_id}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(self.client.get(_label_path(label)).context['label_info']['can_confirm_arrival'])
        task.executor = 'wcs:AGV-1'
        task.save(update_fields=['executor'])
        self.assertFalse(self.client.get(_label_path(label)).context['label_info']['can_confirm_arrival'])
        task.executor = ''
        task.save(update_fields=['executor'])
        r = self.client.post(base + 'production-arrival/', {'label_no': 'wrong', 'location_code': line.target_location.code}, content_type='application/json')
        self.assertEqual(r.status_code, 400, r.content)
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())
        r = self.client.post(base + 'production-arrival/', {'label_no': label.label_no, 'location_code': line.target_location.code}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()['already'])
        r = self.client.post(base + 'production-arrival/', {'label_no': label.label_no, 'location_code': line.target_location.code}, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()['already'])
        self.assertFalse(self.client.get(_label_path(label)).context['label_info']['can_confirm_arrival'])
        self.assertEqual(Inventory.objects.get(material_code=self.wo.product.code, batch_no=self.wo.wo_no).quantity, 4)

    def test_printed_label_qr_requires_login_and_displays_live_state(self):
        from django.contrib.auth import get_user_model
        from django.test import override_settings
        from urllib.parse import urlsplit
        user = get_user_model().objects.create_superuser('label-qr-admin', 'qr@example.test', 'test')
        label = create_turnover_label(self.wo.pk, quantity=4)
        self.client.force_login(user)
        with override_settings(MES_TURNOVER_SCAN_BASE_URL='http://192.0.2.110:8000'):
            qr = self.client.get(f'/api/v1/mes/turnover-labels/{label.pk}/qr/')
        self.assertEqual(qr.status_code, 200, qr.content)
        page_path = urlsplit(qr.json()['url']).path
        self.client.logout()
        self.assertEqual(self.client.get(page_path).status_code, 302)
        self.client.force_login(user)
        page = self.client.get(page_path)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '周转标签')
        self.assertContains(page, label.label_no)
        with override_settings(MES_TURNOVER_SCAN_BASE_URL='http://192.0.2.110:8000'):
            page = self.client.get(page_path)
        self.assertContains(page, 'aria-label="扫码查看周转标签"')
        self.assertContains(page, '<svg')
        response = self.client.post(f'/api/v1/mes/turnover-labels/{label.pk}/application/',
            {'request_key': 'qr-apply', 'source_station': '车间 A'}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        from wms.models import WarehouseTask
        task = WarehouseTask.objects.get(inbound_line__order__order_no=response.json()['order_no'])
        self.assertEqual(response.json()['task_no'], task.task_no)
        self.assertEqual(response.json()['task_status'], task.get_status_display())
        retry = self.client.post(f'/api/v1/mes/turnover-labels/{label.pk}/application/',
            {'request_key': 'qr-apply', 'source_station': '车间 A'}, content_type='application/json')
        self.assertEqual((retry.status_code, retry.json()['task_no']), (200, task.task_no))
        page = self.client.get(page_path)
        self.assertContains(page, response.json()['order_no'])

    def test_scan_url_requires_configured_non_loopback_origin(self):
        from django.contrib.auth import get_user_model
        from django.test import override_settings
        from unittest.mock import patch
        user = get_user_model().objects.create_superuser('scan-config-admin', 'scan@example.test', 'test')
        self.client.force_login(user)
        label = create_turnover_label(self.wo.pk, quantity=2)
        for base in ('', 'http://127.0.0.1:8000', 'http://localhost:8000', 'http://[::1]:8000', 'ftp://example.com', 'http://u:p@example.com'):
            with self.subTest(base=base), override_settings(MES_TURNOVER_SCAN_BASE_URL=base), patch.dict('os.environ', {'MES_TURNOVER_SCAN_BASE_URL': ''}):
                self.assertEqual(self.client.get(f'/api/v1/mes/turnover-labels/{label.pk}/qr/').status_code, 503)
                page = self.client.get(f'/scan/turnover-label/{label.pk}/print/')
                self.assertContains(page, '请管理员配置手持设备可访问的系统地址')
                self.assertNotContains(page, 'id="scanLink"')
                self.assertNotContains(page, '打印标签</button>')
                self.assertContains(page, 'id="pcReceiptLink"')
                pc_path = page.context['pc_url']
                self.assertTrue(pc_path.startswith('/scan/turnover/'))
                self.assertContains(self.client.get(pc_path), label.label_no)
                label_page = self.client.get(pc_path)
                self.assertContains(label_page, '扫码暂不可用')
                self.assertNotContains(label_page, 'aria-label="扫码查看周转标签"')
        with override_settings(MES_TURNOVER_SCAN_BASE_URL='http://192.0.2.110:8000'):
            response = self.client.get(f'/api/v1/mes/turnover-labels/{label.pk}/qr/')
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['url'].startswith('http://192.0.2.110:8000/'))
            self.assertIn('<svg', response.json()['svg'])
            page = self.client.get(f'/scan/turnover-label/{label.pk}/print/')
            self.assertTrue(page.context['scan_url'].startswith('http://192.0.2.110:8000/'))
            self.assertContains(page, 'aria-label="扫码查看周转标签并申请入库"')
            self.assertContains(page, 'id="pcReceiptLink"')

    def test_retried_label_creation_does_not_create_another_label(self):
        a = create_turnover_label(self.wo.pk, quantity=4, request_key='create-label')
        b = create_turnover_label(self.wo.pk, quantity=4, request_key='create-label')
        self.assertEqual(a.pk, b.pk)
        with self.assertRaisesRegex(ValueError, '不同内容'):
            create_turnover_label(self.wo.pk, quantity=3, request_key='create-label')

    def test_physical_labels_are_unique_and_cannot_exceed_good_output(self):
        a = create_turnover_label(self.wo.pk, quantity=4)
        b = create_turnover_label(self.wo.pk, quantity=5)
        self.assertNotEqual(a.label_no, b.label_no)
        with self.assertRaisesRegex(ValueError, "超过尚未制签"):
            create_turnover_label(self.wo.pk, quantity=1)

    def test_label_application_cannot_repeat_or_bypass_label(self):
        label = create_turnover_label(self.wo.pk, quantity=4)
        first = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='label-1')
        self.assertEqual(first.pk, create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='label-1').pk)
        with self.assertRaisesRegex(ValueError, '已有有效入库申请'):
            create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='label-2')
        with self.assertRaisesRegex(ValueError, '请选择标签'):
            create_receipt_application(self.wo.pk, quantity=1, request_key='direct')

    def test_wcs_completion_posts_inventory_once_and_records_actual_arrival(self):
        from wcs.services import report_task_event
        order = create_receipt_application(self.wo.pk, quantity=4, request_key='agv', source_station='车间交接口')
        line = order.lines.get()
        task = line.tasks.get()
        self.assertEqual(line.received_qty, 0)
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())
        with self.assertRaisesRegex(ValueError, '搬运任务'):
            receive_all_and_putaway(order, actor='qa')
        task.to_location = line.target_location
        task.save(update_fields=['to_location'])
        with self.assertRaisesRegex(ValueError, '站点映射'):
            assign_task_to_equipment(task, 'AGV-001', operator='qa')
        # 仅验证 WCS 完成处理；真实派发在站点映射完成前必须被拦截。
        task.status = 'assigned'
        task.executor = 'wcs:AGV-001'
        task.save(update_fields=['status', 'executor'])
        report_task_event(task, 'accept', operator='AGV-001')
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())
        report_task_event(task, 'done', operator='AGV-001')
        line.refresh_from_db()
        self.assertEqual(line.received_qty, 4)
        self.assertEqual(line.putaway_qty, 4)
        self.assertEqual(Inventory.objects.get(material_code=self.wo.product.code, batch_no=self.wo.wo_no).quantity, 4)
        duplicate = report_task_event(task, 'done', operator='AGV-001')
        self.assertEqual(duplicate.status, 'done')
        self.assertEqual(Inventory.objects.get(material_code=self.wo.product.code, batch_no=self.wo.wo_no).quantity, 4)

    def test_cancelled_partial_receipt_keeps_received_quantity_reserved(self):
        first = create_receipt_application(self.wo.pk, quantity=6, request_key='part')
        line = first.lines.get()
        line.received_qty = 3
        line.save(update_fields=['received_qty'])
        first.status = 'cancelled'
        first.save(update_fields=['status'])
        with self.assertRaisesRegex(ValueError, '超过可申请'):
            create_receipt_application(self.wo.pk, quantity=7, request_key='over')
        second = create_receipt_application(self.wo.pk, quantity=6, request_key='rest')
        self.assertEqual(second.lines.get().plan_qty, 6)

    def test_label_cancel_releases_task_and_allows_new_application(self):
        from django.contrib.auth import get_user_model
        from wms.models import WarehouseTask
        user = get_user_model().objects.create_superuser('cancel-admin', 'cancel@example.test', 'test')
        self.client.force_login(user)
        label = create_turnover_label(self.wo.pk, quantity=4)
        url = f'/api/v1/mes/turnover-labels/{label.pk}/application/'
        body = {'request_key': 'cancel-old', 'source_station': '车间 A'}
        first = self.client.post(url, body, content_type='application/json')
        self.assertEqual(first.status_code, 200, first.content)
        self.assertTrue(first.json()['can_cancel'])
        cancel_url = f'/api/v1/mes/turnover-labels/{label.pk}/cancel-application/'
        cancel_body = {'order_no': first.json()['order_no']}
        cancelled = self.client.post(cancel_url, cancel_body, content_type='application/json')
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        self.assertEqual(WarehouseTask.objects.get(task_no=first.json()['task_no']).status, 'cancelled')
        self.assertTrue(self.client.post(cancel_url, cancel_body, content_type='application/json').json()['already'])
        replay = self.client.post(url, body, content_type='application/json')
        self.assertEqual((replay.status_code, replay.json()['code']), (409, 'application_cancelled'))
        second = self.client.post(url, {'request_key': 'cancel-new', 'source_station': '车间 A'}, content_type='application/json')
        self.assertEqual(second.status_code, 200, second.content)
        self.assertNotEqual(first.json()['order_no'], second.json()['order_no'])
        self.assertTrue(self.client.post(cancel_url, cancel_body, content_type='application/json').json()['already'])
        self.assertEqual(WarehouseTask.objects.get(task_no=second.json()['task_no']).status, 'pending')
        self.assertFalse(Inventory.objects.filter(material_code=self.wo.product.code, batch_no=self.wo.wo_no).exists())

    def test_label_cancel_rejects_assigned_or_received_task(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('cancel-block-admin', 'block@example.test', 'test')
        self.client.force_login(user)
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='cancel-block')
        task = order.lines.get().tasks.get()
        task.executor = 'wcs:AGV-1'
        task.save(update_fields=['executor'])
        url = f'/api/v1/mes/turnover-labels/{label.pk}/cancel-application/'
        from mes.receipt_views import _label_path
        self.assertFalse(self.client.get(_label_path(label)).context['label_info']['can_cancel'])
        self.assertEqual(self.client.post(url, {'order_no': order.order_no}, content_type='application/json').status_code, 400)
        task.executor = ''
        task.save(update_fields=['executor'])
        line = order.lines.get()
        line.received_qty = 1
        line.save(update_fields=['received_qty'])
        self.assertEqual(self.client.post(url, {'order_no': order.order_no}, content_type='application/json').status_code, 400)
        order.refresh_from_db()
        self.assertEqual(order.status, 'confirmed')

    def test_label_cancel_requires_authorization(self):
        from django.contrib.auth import get_user_model
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='cancel-perm')
        user = get_user_model().objects.create_user('cancel-no-permission', password='test')
        self.client.force_login(user)
        response = self.client.post(f'/api/v1/mes/turnover-labels/{label.pk}/cancel-application/',
                                    {'order_no': order.order_no}, content_type='application/json')
        self.assertIn(response.status_code, (403, 404))
        order.refresh_from_db()
        self.assertEqual(order.status, 'confirmed')

    def test_cancelled_label_partially_received_cannot_be_reused(self):
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='a')
        line = order.lines.get()
        line.received_qty = 1
        line.save(update_fields=['received_qty'])
        order.status = 'cancelled'
        order.save(update_fields=['status'])
        with self.assertRaisesRegex(ValueError, '已有有效入库申请'):
            create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='b')

    def test_work_order_and_terminal_dispatch_share_output_quota(self):
        dispatch = DispatchList.objects.create(dispatch_no='QA-TERM-001', work_order=self.wo,
                                               workshop=FLEXO, machine=self.m_flexo, plan_qty=10, status=DispatchStatus.DONE)
        self.wo.reports.update(dispatch=dispatch)
        create_receipt_application(self.wo.pk, quantity=4, request_key='wo')
        with self.assertRaisesRegex(ValueError, '超过可申请'):
            create_receipt_application(self.wo.pk, dispatch_id=dispatch.pk, quantity=6, request_key='dp-over')
        order = create_receipt_application(self.wo.pk, dispatch_id=dispatch.pk, quantity=5, request_key='dp')
        self.assertEqual(order.lines.get().plan_qty, 5)

    def test_authenticated_operator_can_create_label_and_apply(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('receipt-admin', 'receipt@example.test', 'test')
        self.client.force_login(user)
        response = self.client.post(f'/api/v1/mes/work-orders/{self.wo.pk}/turnover-labels/',
                                    {'quantity': '4', 'request_key': 'label-create'}, content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content)
        label_id = response.json()['id']
        pools = self.client.get(f'/api/v1/mes/work-orders/{self.wo.pk}/turnover-pools/')
        self.assertEqual(pools.status_code, 200, pools.content)
        self.assertEqual(float(pools.json()['rows'][0]['available']), 5)
        from django.test import override_settings
        with override_settings(MES_TURNOVER_SCAN_BASE_URL='http://192.0.2.110:8000'):
            printable = self.client.get(f'/scan/turnover-label/{label_id}/print/')
        self.assertEqual(printable.status_code, 200, printable.content)
        self.assertContains(printable, '打印标签')
        response = self.client.post(f'/api/v1/mes/turnover-labels/{label_id}/application/',
                                    {'request_key': 'phone-request', 'source_station': '制袋车间'}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['order_no'])
        self.assertFalse(StockMovement.objects.filter(ref_no=self.wo.wo_no, mtype='inbound').exists())


from mes.tests import StepLevelReceiptTests
from unittest.mock import patch

class CompletionDoesNotReceiveTests(StepLevelReceiptTests):
    def test_step_completion_backflush_does_not_create_receipt_or_transfer(self):
        from wms.models import InboundOrder, TransferOrder
        with patch('mes.handlers._backflush_for_operation', return_value=([], '', True)) as backflush:
            self._report(self.d_bag, 100)
        self.assertEqual(backflush.call_count, 1)
        self.assertFalse(InboundOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())
        self.assertFalse(TransferOrder.objects.filter(source_no=self.d_bag.dispatch_no).exists())
        self.assertFalse(StockMovement.objects.filter(ref_type='dispatch_step', ref_no=self.d_bag.dispatch_no, mtype='inbound').exists())

    def test_finished_order_does_not_automatically_receive(self):
        from mes.services import WorkOrderService
        from wms.models import InboundOrder
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False)
        with self.captureOnCommitCallbacks(execute=True):
            WorkOrderService.report_progress(wo.pk, qty=10)
        self.assertFalse(InboundOrder.objects.filter(source_no=wo.wo_no).exists())
        self.assertFalse(StockMovement.objects.filter(ref_type='work_order', ref_no=wo.wo_no).exists())



class ProductionTransferApplicationTests(StepLevelReceiptTests):
    def test_cancelled_partial_transfer_keeps_original_claim_reserved(self):
        from common.dicts import label_of
        from mes.receipt_applications import _pools
        from wms.services import wms_service
        unit = label_of('uom', self.p_flexo.unit)
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.save(update_fields=['status'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        wms_service.inbound(material_code=self.p_flexo.code, location=self.line_loc,
            quantity=10, batch_no=self.wo.wo_no, unit=unit, material_name=self.p_flexo.name)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        order = create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
            turnover_label_id=label.pk, quantity=10, request_key='partial-transfer')
        line = order.lines.get()
        line.moved_qty = 4
        line.save(update_fields=['moved_qty'])
        order.status = 'cancelled'
        order.save(update_fields=['status'])
        self.assertEqual(_pools(self.wo, self.d_qc, self.p_flexo)[0]['available'], 0)
        from wms.services import complete_move_task
        with self.assertRaisesRegex(ValueError, '生产转库申请已取消'):
            complete_move_task(line.tasks.get(), actor='qa')
        with self.assertRaisesRegex(ValueError, '已取消的转库申请'):
            create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
                turnover_label_id=label.pk, quantity=10, request_key='partial-retry')
    def test_transfer_request_keeps_stock_until_manual_completion(self):
        from common.dicts import label_of
        from wms.services import wms_service, complete_move_task
        unit = label_of('uom', self.p_flexo.unit)
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.good_qty = self.d_qc.done_qty = 10
        self.d_qc.save(update_fields=['status', 'good_qty', 'done_qty'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        wms_service.inbound(material_code=self.p_flexo.code, location=self.line_loc,
            quantity=10, batch_no=self.wo.wo_no, unit=unit, material_name=self.p_flexo.name)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        order = create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
            turnover_label_id=label.pk, quantity=10, request_key='transfer')
        self.assertEqual(order.pk, create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
            turnover_label_id=label.pk, quantity=10, request_key='transfer').pk)
        source = Inventory.objects.get(location=self.line_loc, material_code=self.p_flexo.code, batch_no=self.wo.wo_no)
        self.assertEqual(source.quantity, 10)
        self.assertFalse(Inventory.objects.filter(location=self.loc_finished, material_code=self.p_flexo.code).exists())
        task = order.lines.get().tasks.get()
        with self.assertRaisesRegex(ValueError, '站点映射'):
            assign_task_to_equipment(task, 'AGV-001', operator='qa')
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('transfer-admin', 'transfer@example.test', 'test')
        self.client.force_login(user)
        from mes.receipt_views import _label_path
        self.assertTrue(self.client.get(_label_path(label)).context['label_info']['can_confirm_arrival'])
        url = f'/api/v1/wms/tasks/{task.pk}/manual-complete/'
        wrong = self.client.post(url, {'label_no':'wrong', 'location_code':task.to_location.code}, content_type='application/json')
        self.assertEqual(wrong.status_code, 400)
        wrong_target = self.client.post(url, {'label_no':label.label_no, 'location_code':'wrong'}, content_type='application/json')
        self.assertEqual(wrong_target.status_code, 400)
        source.refresh_from_db()
        self.assertEqual(source.quantity, 10)
        response = self.client.post(url, {'label_no':label.label_no, 'location_code':task.to_location.code}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(self.client.get(_label_path(label)).context['label_info']['can_confirm_arrival'])
        repeated = self.client.post(url, {'label_no':label.label_no, 'location_code':task.to_location.code}, content_type='application/json')
        self.assertEqual(repeated.status_code, 200, repeated.content)
        self.assertTrue(repeated.json()['already'])
        source.refresh_from_db()
        self.assertEqual(source.quantity, 0)
        self.assertEqual(Inventory.objects.get(location=self.loc_finished, material_code=self.p_flexo.code).quantity, 10)
        with self.assertRaises(ValueError):
            complete_move_task(task, actor='qa')

    def test_transfer_rejects_locked_source_or_destination_before_creating_order(self):
        from common.dicts import label_of
        from wms.models import TransferOrder, WarehouseTask
        from wms.services import wms_service
        unit = label_of('uom', self.p_flexo.unit)
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.save(update_fields=['status'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        wms_service.inbound(material_code=self.p_flexo.code, location=self.line_loc,
            quantity=10, batch_no=self.wo.wo_no, unit=unit, material_name=self.p_flexo.name)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        for loc, label_text in [(self.line_loc, '来源库位'), (self.loc_finished, '目标库位')]:
            with self.subTest(location=label_text):
                loc.status = 'locked'
                loc.save(update_fields=['status'])
                with self.assertRaisesRegex(ValueError, label_text + '.*已锁定'):
                    create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
                        turnover_label_id=label.pk, quantity=10, request_key='locked-'+str(loc.pk))
                self.assertFalse(TransferOrder.objects.filter(source_no=self.d_qc.dispatch_no).exists())
                self.assertFalse(WarehouseTask.objects.filter(transfer_line__order__source_no=self.d_qc.dispatch_no).exists())
                loc.status = 'free'
                loc.save(update_fields=['status'])
        order = create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
            turnover_label_id=label.pk, quantity=10, request_key='after-unlock')
        self.assertTrue(order.lines.get().tasks.exists())

    def test_transfer_uses_matching_stock_in_another_source_location(self):
        from common.dicts import label_of
        from wms.models import Location
        from wms.services import wms_service, complete_move_task
        unit = label_of('uom', self.p_flexo.unit)
        other = Location.objects.create(warehouse=self.line_loc.warehouse, code='ZZ-TRANSFER-SOURCE')
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.save(update_fields=['status'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        wms_service.inbound(material_code=self.p_flexo.code, location=other,
            quantity=10, batch_no=self.wo.wo_no, unit=unit, material_name=self.p_flexo.name)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        order = create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
            turnover_label_id=label.pk, quantity=10, request_key='other-source')
        task = order.lines.get().tasks.get()
        self.assertEqual(task.from_location_id, other.pk)
        self.assertEqual(task.batch_no, self.wo.wo_no)
        complete_move_task(task, actor='qa')
        self.assertEqual(Inventory.objects.get(location=other, material_code=self.p_flexo.code).quantity, 0)
        self.assertEqual(Inventory.objects.get(location=self.loc_finished, material_code=self.p_flexo.code).quantity, 10)

    def test_transfer_respects_other_open_outbound_reservations(self):
        from common.dicts import label_of
        from wms.models import WarehouseTask, TransferOrder
        from wms.services import wms_service
        unit = label_of('uom', self.p_flexo.unit)
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.save(update_fields=['status'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        wms_service.inbound(material_code=self.p_flexo.code, location=self.line_loc,
            quantity=10, batch_no=self.wo.wo_no, unit=unit, material_name=self.p_flexo.name)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        for kind, batch in [('pick', self.wo.wo_no), ('replenish', ''), ('move', '')]:
            with self.subTest(kind=kind, batch=batch):
                task = WarehouseTask.objects.create(task_no='QA-RESERVE-'+kind, task_type=kind,
                    material_code=self.p_flexo.code, quantity=2, unit=unit, batch_no=batch,
                    from_location=self.line_loc)
                with self.assertRaisesRegex(ValueError, '库存不足或已被待搬运任务占用'):
                    create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
                        turnover_label_id=label.pk, quantity=10, request_key='reserved-'+kind)
                self.assertFalse(TransferOrder.objects.filter(source_no=self.d_qc.dispatch_no).exists())
                task.delete()

    def test_transfer_rejects_reservation_with_incompatible_unit(self):
        from common.dicts import label_of
        from wms.models import WarehouseTask
        from wms.services import wms_service
        unit = label_of('uom', self.p_flexo.unit)
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.save(update_fields=['status'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        wms_service.inbound(material_code=self.p_flexo.code, location=self.line_loc,
            quantity=10, batch_no=self.wo.wo_no, unit=unit, material_name=self.p_flexo.name)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        WarehouseTask.objects.create(task_no='QA-RESERVE-UNIT', task_type='pick',
            material_code=self.p_flexo.code, quantity=2, unit='未知单位', batch_no=self.wo.wo_no,
            from_location=self.line_loc)
        with self.assertRaisesRegex(ValueError, '占用任务单位不一致'):
            create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
                turnover_label_id=label.pk, quantity=10, request_key='reserved-unit')

    def test_transfer_insufficient_stock_does_not_create_order(self):
        from common.dicts import label_of
        from wms.models import TransferOrder
        unit = label_of('uom', self.p_flexo.unit)
        self.d_qc.status = DispatchStatus.DONE
        self.d_qc.good_qty = self.d_qc.done_qty = 10
        self.d_qc.save(update_fields=['status', 'good_qty', 'done_qty'])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.d_qc, qty=10, good_qty=10, unit=unit)
        label = create_turnover_label(self.wo.pk, dispatch_id=self.d_qc.pk, quantity=10)
        with self.assertRaisesRegex(ValueError, '库存不足'):
            create_receipt_application(self.wo.pk, dispatch_id=self.d_qc.pk,
                turnover_label_id=label.pk, quantity=10, request_key='short')
        self.assertFalse(TransferOrder.objects.filter(source_no=self.d_qc.dispatch_no).exists())


from django.test import TransactionTestCase, Client
from django.db import close_old_connections, DatabaseError
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

class ReceiptConcurrencyTests(WorldMixin, TransactionTestCase):
    def setUp(self):
        type(self).setUpTestData()
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False)
        self.wo.status = WoStatus.DONE
        self.wo.good_qty = 9
        self.wo.save(update_fields=['status', 'good_qty'])
        ReportRecord.objects.create(work_order=self.wo, qty=10, good_qty=9, scrap_qty=1)

    def test_parallel_applications_do_not_exceed_good_quantity(self):
        barrier = Barrier(2)
        def attempt(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    result = create_receipt_application(self.wo.pk, quantity=6, request_key='race-' + str(index))
                    return ('ok', result.pk)
                except (DatabaseError, ValueError):
                    return ('rejected', None)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, (1, 2)))
        self.assertEqual(sum(status == 'ok' for status, _ in outcomes), 1, outcomes)
        from mes.models import ProductionReceiptClaim
        from django.db.models import Sum
        self.assertEqual(ProductionReceiptClaim.objects.filter(work_order=self.wo).aggregate(s=Sum('inbound_line__plan_qty'))['s'], 6)

    def test_parallel_workorder_and_dispatch_applications_share_limit(self):
        self.wo.reports.all().delete()
        dispatch = DispatchList.objects.create(dispatch_no='QA-RACE-DP', work_order=self.wo,
            workshop=FLEXO, machine=self.m_flexo, plan_qty=10, status=DispatchStatus.DONE)
        ReportRecord.objects.create(work_order=self.wo, dispatch=dispatch, qty=10, good_qty=9, scrap_qty=1)
        barrier = Barrier(2)
        def attempt(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    order = create_receipt_application(self.wo.pk, dispatch_id=dispatch.pk if index else None,
                        quantity=6, request_key='cross-' + str(index))
                    return ('ok', order.pk)
                except (DatabaseError, ValueError):
                    return ('rejected', None)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, (0, 1)))
        self.assertEqual(sum(status == 'ok' for status, _ in outcomes), 1, outcomes)

    def test_parallel_arrival_updates_inventory_only_once(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_superuser('race-admin', 'race@example.test', 'test')
        label = create_turnover_label(self.wo.pk, quantity=4)
        order = create_receipt_application(self.wo.pk, turnover_label_id=label.pk, quantity=4, request_key='race-label')
        line = order.lines.get(); task = line.tasks.get(); task.to_location = line.target_location
        task.save(update_fields=['to_location'])
        clients = [Client(), Client()]
        for c in clients: c.force_login(user)
        barrier = Barrier(2)
        def attempt(index):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                try:
                    response = clients[index].post(f'/api/v1/wms/tasks/{task.pk}/production-arrival/',
                        {'label_no':label.label_no, 'location_code':line.target_location.code})
                    return response.status_code
                except DatabaseError:
                    return 409
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, (0, 1)))
        self.assertIn(200, outcomes, outcomes)
        self.assertEqual(Inventory.objects.get(material_code=self.wo.product.code, batch_no=self.wo.wo_no).quantity, 4)
        self.assertEqual(StockMovement.objects.filter(material_code=self.wo.product.code, mtype='inbound').count(), 1)
