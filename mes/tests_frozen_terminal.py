from django.test import TestCase
from common.tests import WorldMixin, make_work_order, make_user, FLEXO
from mdm.models import ProcessStep
from mes.models import DispatchList
from mes.services import _last_step_id, last_step_ids
from mes.tests import SchedulingApplyTests
from mes.route_signature import route_signature


class FrozenTerminalStepTests(WorldMixin, TestCase):
    def test_finished_work_order_rejects_partial_and_intermediate_reporting(self):
        from mes.models import IllegalTransition, ReportRecord, WoStatus
        from mes.services import WorkOrderService
        from mes.tests_backflush_visibility import _machine

        first = ProcessStep.objects.create(route=self.route, seq=1, name='前道', workshop=FLEXO)
        last = ProcessStep.objects.create(route=self.route, seq=2, name='末道', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        machine = _machine(FLEXO)
        dispatches = DispatchList.dispatch_from_work_order(wo, [
            {'step_id': first.pk, 'workshop': FLEXO, 'machine_id': machine.pk, 'plan_qty': 10},
            {'step_id': last.pk, 'workshop': FLEXO, 'machine_id': machine.pk, 'plan_qty': 10},
        ])
        wo.refresh_from_db()
        wo.status = WoStatus.RUNNING
        wo.save(update_fields=['status'])
        wo.finish()
        wo.save()
        self.client.force_login(make_user('report_finished_guard', superuser=True))
        listing = self.client.get('/api/v1/mes/dispatches/', {'work_order': wo.pk})
        self.assertEqual(listing.status_code, 200, listing.content)
        self.assertEqual(len(listing.json()['results']), 2)
        for row in listing.json()['results']:
            self.assertEqual(row['report_block_reason'], '工单已完工，不能继续报工。')
        nested = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/dispatches/')
        self.assertEqual(nested.status_code, 200, nested.content)
        self.assertTrue(all(row['report_block_reason'] for row in nested.json()['results']))
        from mes.models import DispatchStatus
        from mds.models import MaterialIssue
        first_dispatch, last_dispatch = dispatches
        DispatchList.objects.filter(pk=first_dispatch.pk).update(status=DispatchStatus.ASSIGNED)
        DispatchList.objects.filter(pk=last_dispatch.pk).update(status=DispatchStatus.RUNNING, done_qty=1)
        for dispatch, actions in [(first_dispatch, ('claim', 'start')), (last_dispatch, ('finish',))]:
            for action in actions:
                response = self.client.post(f'/api/v1/mes/dispatches/{dispatch.pk}/{action}/', {}, content_type='application/json')
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn('工单已完工', response.json()['detail'])
        response = self.client.post('/api/v1/mds/issues/generate/',
            {'dispatch_no': last_dispatch.dispatch_no}, content_type='application/json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('工单已完工', response.json()['detail'])
        self.assertFalse(MaterialIssue.objects.filter(dispatch_no=last_dispatch.dispatch_no).exists())
        DispatchList.objects.filter(pk=last_dispatch.pk).update(status=DispatchStatus.PAUSED, done_qty=0)
        response = self.client.post(f'/api/v1/mes/dispatches/{last_dispatch.pk}/resume/', {}, content_type='application/json')
        self.assertEqual(response.status_code, 400, response.content)
        DispatchList.objects.filter(pk=last_dispatch.pk).update(status=DispatchStatus.RUNNING, done_qty=0)
        for dispatch in dispatches:
            response = self.client.post(f'/api/v1/mes/work-orders/{wo.pk}/report/',
                {'dispatch_id': dispatch.pk, 'qty': '1'}, content_type='application/json')
            self.assertEqual(response.status_code, 400, response.content)
            self.assertIn('工单已完工', response.json()['detail'])
            dispatch.refresh_from_db()
            self.assertEqual(dispatch.done_qty, 0)
        with self.assertRaises(IllegalTransition):
            WorkOrderService.report_progress(wo.pk, qty=1, dispatch_id=dispatches[0].pk)
        with self.assertRaises(IllegalTransition):
            wo.report(qty=1)
        wo.refresh_from_db()
        self.assertEqual(wo.finished_qty, 0)
        self.assertFalse(ReportRecord.objects.filter(work_order=wo).exists())

    def test_intermediate_report_rejects_invalid_quantities_without_side_effects(self):
        from mes.models import ReportRecord
        from mes.services import WorkOrderService
        from mes.tests_backflush_visibility import _machine

        first = ProcessStep.objects.create(route=self.route, seq=1, name='前道', workshop=FLEXO)
        ProcessStep.objects.create(route=self.route, seq=2, name='末道', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        dispatch = DispatchList.dispatch_from_work_order(
            wo, [{'step_id': first.pk, 'workshop': FLEXO, 'machine_id': _machine(FLEXO).pk, 'plan_qty': 10}])[0]
        self.client.force_login(make_user('report_validate_intermediate', superuser=True))
        endpoint = f'/api/v1/mes/work-orders/{wo.pk}/report/'
        for qty, good, scrap in [('0', '0', '0'), ('-1', '0', '0'), ('5', '-1', '0'), ('5', '4', '2')]:
            with self.subTest(qty=qty, good=good, scrap=scrap):
                response = self.client.post(endpoint, {'dispatch_id': dispatch.pk, 'qty': qty,
                    'good_qty': good, 'scrap_qty': scrap}, content_type='application/json')
                self.assertEqual(response.status_code, 400, response.content)
                dispatch.refresh_from_db(); wo.refresh_from_db()
                self.assertEqual(dispatch.done_qty, 0)
                self.assertEqual(wo.finished_qty, 0)
                self.assertFalse(ReportRecord.objects.filter(work_order=wo).exists())
        with self.assertRaises(ValueError):
            WorkOrderService.report_progress(wo.pk, qty='NaN', dispatch_id=dispatch.pk)
        with self.assertRaisesRegex(ValueError, '大于 0'):
            wo.report(qty=0)
        with self.assertRaisesRegex(ValueError, '大于 0'):
            dispatch.report(qty=0)
        preview = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/qc-gate/', {'qty': '0', 'dispatch': dispatch.pk})
        self.assertEqual(preview.status_code, 200, preview.content)
        response = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/qc-gate/', {
            'qty': '5', 'good_qty': '4', 'scrap_qty': '2', 'dispatch': dispatch.pk})
        self.assertEqual(response.status_code, 400, response.content)
        response = self.client.post(endpoint, {'dispatch_id': dispatch.pk, 'qty': '5',
            'good_qty': '4', 'scrap_qty': '1'}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        dispatch.refresh_from_db()
        self.assertEqual((dispatch.done_qty, dispatch.good_qty, dispatch.scrap_qty), (5, 4, 1))

    def test_multi_step_reports_follow_frozen_sequence_after_route_reorder(self):
        from mes.tests_backflush_visibility import _machine
        from mes.models import ReportRecord

        first = ProcessStep.objects.create(route=self.route, seq=1, name='印刷', workshop=FLEXO)
        last = ProcessStep.objects.create(route=self.route, seq=2, name='制袋', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        machine = _machine(FLEXO)
        initial = DispatchList.dispatch_from_work_order(wo, [
            {'step_id': first.pk, 'workshop': FLEXO, 'machine_id': machine.pk, 'plan_qty': 10}])[0]
        first.seq = 3
        first.name = '新名称'
        first.save(update_fields=['seq', 'name'])
        last.seq = 1
        last.save(update_fields=['seq'])
        first.seq = 2
        first.save(update_fields=['seq'])
        terminal = DispatchList.dispatch_from_work_order(wo, [
            {'step_id': last.pk, 'workshop': FLEXO, 'machine_id': machine.pk, 'plan_qty': 10}])[0]
        self.client.force_login(make_user('multi_frozen_report', superuser=True))
        with self.assertLogs('mes.services', level='WARNING') as logs:
            response = self.client.post(f'/api/v1/mes/work-orders/{wo.pk}/report/', {
                'dispatch_id': initial.pk, 'qty': '10', 'good_qty': '10'},
                content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('工序 印刷 /', '\n'.join(logs.output))
        self.assertNotIn('工序 新名称 /', '\n'.join(logs.output))
        wo.refresh_from_db()
        self.assertEqual(wo.finished_qty, 0)
        self.assertNotEqual(wo.status, 'done')
        response = self.client.post(f'/api/v1/mes/work-orders/{wo.pk}/report/', {
            'dispatch_id': terminal.pk, 'qty': '10', 'good_qty': '10'},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        wo.refresh_from_db()
        self.assertEqual(wo.finished_qty, 10)
        self.assertEqual(wo.status, 'done')
        self.assertEqual(list(ReportRecord.objects.filter(work_order=wo).order_by('id')
                              .values_list('seq', 'step_name')), [(1, '印刷'), (2, '制袋')])

    def test_dispatch_requires_step_and_rolls_back_first_freeze(self):
        step = ProcessStep.objects.create(route=self.route, seq=1, name='印刷', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        self.client.force_login(make_user('dispatch_requires_step', superuser=True))
        response = self.client.post(
            f'/api/v1/mes/work-orders/{wo.pk}/dispatch/',
            {'plans': [{'workshop': FLEXO, 'plan_qty': 5}]}, content_type='application/json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('请选择工单固定工艺中的工序', response.json()['detail'])
        wo.refresh_from_db()
        self.assertEqual(wo.route_snapshot, {})
        self.assertFalse(wo.frozen_route_steps.exists())
        self.assertFalse(wo.dispatches.exists())
        response = self.client.post(
            f'/api/v1/mes/work-orders/{wo.pk}/dispatch/',
            {'plans': [{'step_id': step.pk, 'workshop': FLEXO, 'plan_qty': 5}]},
            content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content)
        response = self.client.post(
            f'/api/v1/mes/work-orders/{wo.pk}/dispatch/',
            {'plans': [{'workshop': FLEXO, 'plan_qty': 1}]}, content_type='application/json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(wo.dispatches.count(), 1)

    def test_cannot_delete_unassigned_step_in_frozen_route(self):
        first = ProcessStep.objects.create(route=self.route, seq=1, name='前道', workshop=FLEXO)
        last = ProcessStep.objects.create(route=self.route, seq=2, name='末道', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        DispatchList.dispatch_from_work_order(
            wo, [{'step_id': last.pk, 'workshop': FLEXO, 'plan_qty': 10}])
        from django.db.models.deletion import ProtectedError
        self.assertEqual(set(wo.frozen_route_steps.values_list('step_id', flat=True)),
                         {first.pk, last.pk})
        with self.assertRaises(ProtectedError):
            first.delete()
        self.client.force_login(make_user('frozen_delete_test', superuser=True))
        response = self.client.delete(f'/api/v1/mdm/steps/{first.pk}/')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('固定工艺', str(response.content, 'utf-8'))
        self.assertTrue(ProcessStep.objects.filter(pk=first.pk).exists())
        dispatched = DispatchList.dispatch_from_work_order(
            wo, [{'step_id': first.pk, 'workshop': FLEXO, 'plan_qty': 10}])
        self.assertEqual(dispatched[0].step_id, first.pk)

    def test_unreferenced_step_can_still_be_deleted(self):
        step = ProcessStep.objects.create(route=self.route, seq=1, name='未使用工序', workshop=FLEXO)
        self.client.force_login(make_user('unreferenced_delete_test', superuser=True))
        response = self.client.delete(f'/api/v1/mdm/steps/{step.pk}/')
        self.assertEqual(response.status_code, 204, response.content)
        self.assertFalse(ProcessStep.objects.filter(pk=step.pk).exists())

    def test_work_order_creation_validates_product_route(self):
        from mdm.models import ProcessRoute
        from mes.serializers import WorkOrderSerializer

        other = ProcessRoute.objects.create(code='QA-OTHER-ROUTE', name='其他路线',
                                            product=self.p_flexo)
        payload = {'product': self.order_flexo.product_id, 'sales_order': self.order_flexo.pk,
                   'route': other.pk, 'plan_qty': '10'}
        serializer = WorkOrderSerializer(data=payload)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data['route'], other)
        self.client.force_login(make_user('create_route_user', superuser=True))
        response = self.client.post('/api/v1/mes/work-orders/', payload, content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()['route'], other.pk)
        wrong_product = dict(payload, product=self.order_bag.product_id,
                             sales_order=self.order_bag.pk)
        serializer = WorkOrderSerializer(data=wrong_product)
        self.assertFalse(serializer.is_valid())
        self.assertIn('route', serializer.errors)
        other.is_active = False
        other.save(update_fields=['is_active'])
        serializer = WorkOrderSerializer(data=payload)
        self.assertFalse(serializer.is_valid())
        self.assertIn('route', serializer.errors)

    def test_work_order_rejects_product_mismatching_sales_order(self):
        from mdm.models import ProcessRoute
        from mes.models import WorkOrder

        route = ProcessRoute.objects.create(code='QA-BAG-ROUTE', name='制袋路线',
                                            product=self.order_bag.product)
        self.client.force_login(make_user('order_product_validation', superuser=True))
        before = WorkOrder.objects.count()
        response = self.client.post('/api/v1/mes/work-orders/', {
            'sales_order': self.order_flexo.pk, 'product': self.order_bag.product_id,
            'route': route.pk, 'plan_qty': '10',
        }, content_type='application/json')
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn('产品与销售订单的产品不一致', str(response.content, 'utf-8'))
        self.assertEqual(WorkOrder.objects.count(), before)

    def test_manual_dispatch_api_saves_selected_step(self):
        step = ProcessStep.objects.create(route=self.route, seq=1, name='印刷', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        self.client.force_login(make_user('manual_step_dispatch', superuser=True))
        response = self.client.post(
            f'/api/v1/mes/work-orders/{wo.pk}/dispatch/',
            {'plans': [{'step_id': step.pk, 'workshop': FLEXO, 'plan_qty': 5}]},
            content_type='application/json')
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(wo.dispatches.get().step_id, step.pk)
        wo.refresh_from_db()
        self.assertEqual(wo.route_snapshot['steps'][0]['id'], step.pk)

    def test_scan_shows_frozen_step_and_warehouse(self):
        from mes import scan
        from mes.models import ReportRecord
        from wms.models import Warehouse

        old = Warehouse.objects.create(code='QA-SCAN-OLD', name='原产出仓')
        new = Warehouse.objects.create(code='QA-SCAN-NEW', name='新产出仓')
        step = ProcessStep.objects.create(route=self.route, seq=1, name='原工序',
                                          output_warehouse=old, output_mode='inbound')
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        dispatch = DispatchList.dispatch_from_work_order(
            wo, [{'step_id': step.pk, 'workshop': FLEXO, 'plan_qty': 10}])[0]
        report = ReportRecord.objects.create(work_order=wo, dispatch=dispatch, qty=1, good_qty=1)
        step.name, step.output_warehouse = '新工序', new
        step.save(update_fields=['name', 'output_warehouse'])
        response = self.client.get(f'/api/v1/scan/report/{scan.report_token(report.pk)}/')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['step_name'], '原工序')
        self.assertEqual(response.json()['warehouse'], '原产出仓')

    def test_step_output_uses_frozen_configuration_after_route_edit(self):
        from unittest.mock import patch
        from mes.handlers import receive_for_step_report
        from wms.models import Warehouse

        original = Warehouse.objects.create(code='QA-FROZEN-WH', name='原产出仓')
        replacement = Warehouse.objects.create(code='QA-CHANGED-WH', name='新产出仓')
        step = ProcessStep.objects.create(route=self.route, seq=1, name='原工序',
                                          workshop=FLEXO, output_product=self.p_flexo,
                                          output_warehouse=original, output_mode='inbound')
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='100', with_dispatch=False, route=self.route)
        dispatch = DispatchList.dispatch_from_work_order(
            wo, [{'step_id': step.pk, 'workshop': FLEXO, 'plan_qty': 10}])[0]
        dispatch.good_qty = 10
        step.name = '新工序'
        step.output_warehouse = replacement
        step.output_mode = 'none'
        step.save(update_fields=['name', 'output_warehouse', 'output_mode'])
        dispatch = DispatchList.objects.select_related('step', 'work_order').get(pk=dispatch.pk)
        dispatch.done_qty = dispatch.good_qty = 10
        with patch('mes.handlers._backflush_for_operation', return_value=([], '', True)), \
             patch('mes.handlers.resolve_warehouse_location', return_value=object()) as resolve, \
             patch('mes.handlers._receive_via_inbound_document', return_value=([], '')) as receive:
            result = receive_for_step_report(dispatch)
        self.assertTrue(result['output']['ok'])
        self.assertEqual(resolve.call_args.args[0].pk, original.pk)
        self.assertEqual(receive.call_args.args[1].name, '原工序')
        self.assertEqual(receive.call_args.args[1].output_mode, 'inbound')

    def test_transfer_uses_nearest_prior_inbound_warehouse(self):
        from mes.handlers import _upstream_line_side
        from wms.models import Warehouse

        prior = Warehouse.objects.create(code='QA-UPSTREAM', name='上游仓')
        nearest = Warehouse.objects.create(code='QA-NEAREST', name='最近上游仓')
        later = Warehouse.objects.create(code='QA-DOWNSTREAM', name='下游仓')
        ProcessStep.objects.create(route=self.route, seq=1, name='上游入库',
                                   output_product=self.p_flexo, output_warehouse=prior,
                                   output_mode='inbound')
        ProcessStep.objects.create(route=self.route, seq=2, name='最近入库',
                                   output_product=self.p_flexo, output_warehouse=nearest,
                                   output_mode='inbound')
        transfer = ProcessStep.objects.create(route=self.route, seq=3, name='转库',
                                              output_product=self.p_flexo, output_mode='transfer')
        ProcessStep.objects.create(route=self.route, seq=4, name='下游入库',
                                   output_product=self.p_flexo, output_warehouse=later,
                                   output_mode='inbound')
        self.assertEqual(_upstream_line_side(transfer), nearest)
        self.route.steps.filter(seq__lt=3).delete()
        self.assertIsNone(_upstream_line_side(transfer))

    def test_transfer_uses_frozen_upstream_after_route_edit(self):
        from mes.handlers import _upstream_line_side
        from mes.route_signature import execution_step
        from wms.models import Warehouse

        original = Warehouse.objects.create(code='QA-OLD-SOURCE', name='原线边仓')
        replacement = Warehouse.objects.create(code='QA-NEW-SOURCE', name='新线边仓')
        inbound = ProcessStep.objects.create(route=self.route, seq=1, name='入库',
                                             output_product=self.p_flexo, output_warehouse=original,
                                             output_mode='inbound')
        transfer = ProcessStep.objects.create(route=self.route, seq=2, name='转库',
                                              output_product=self.p_flexo, output_mode='transfer')
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='10', with_dispatch=False, route=self.route)
        dispatch = DispatchList.dispatch_from_work_order(
            wo, [{'step_id': transfer.pk, 'workshop': FLEXO, 'plan_qty': 10}])[0]
        inbound.output_warehouse = replacement
        inbound.save(update_fields=['output_warehouse'])
        dispatch = DispatchList.objects.select_related('step', 'work_order').get(pk=dispatch.pk)
        step = execution_step(dispatch)
        self.assertEqual(_upstream_line_side(step, dispatch.work_order.route_snapshot), original)

    def test_snapshot_keeps_work_center_name_not_fk_pk(self):
        """工作中心 FK 化后，快照必须仍存**名字字符串**（2026-11-20 P1-4）。

        为什么这是守卫点：若快照误存 pk，老工单快照里是名字、新工单是数字，
        同一条路线两种格式 → 指纹口径漂移 → 排产预览误判"路线变了"而整单跳过。
        """
        from mdm.models import WorkCenter
        from mes.route_signature import snapshot_steps

        # 测试库里已由迁移/seed 建过同名中心，get_or_create 避免撞 name 唯一约束
        wc, _ = WorkCenter.objects.get_or_create(
            name='包装台', defaults={'code': 'QA-PACK'})
        ProcessStep.objects.create(route=self.route, seq=1, name='工序',
                                   workshop=FLEXO, work_center=wc)
        rows = snapshot_steps(self.route.steps.all())
        self.assertEqual(rows[0]['work_center'], '包装台')
        self.assertNotEqual(rows[0]['work_center'], wc.pk)

    def test_failed_dispatch_does_not_freeze_route(self):
        ProcessStep.objects.create(route=self.route, seq=1, name='工序', workshop=FLEXO)
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='100', with_dispatch=False, route=self.route)
        with self.assertRaises(ValueError):
            DispatchList.dispatch_from_work_order(wo, [{'workshop': FLEXO, 'plan_qty': 0}])
        wo.refresh_from_db()
        self.assertIsNone(wo.frozen_terminal_step_id)
        self.assertEqual(wo.route_snapshot, {})
        self.assertFalse(wo.frozen_route_steps.exists())
        self.assertFalse(wo.dispatches.exists())

    def test_first_dispatch_freezes_terminal_and_list_uses_it_after_route_changes(self):
        first=ProcessStep.objects.create(route=self.route,seq=1,name='前道',workshop=FLEXO)
        last=ProcessStep.objects.create(route=self.route,seq=2,name='末道',workshop=FLEXO)
        wo=make_work_order(self.order_flexo,FLEXO,plan_qty='100',with_dispatch=False,route=self.route)
        DispatchList.dispatch_from_work_order(wo,[{'step_id':last.pk,'workshop':FLEXO,'plan_qty':40}])
        wo.refresh_from_db();self.assertEqual(wo.frozen_terminal_step_id,last.pk)
        self.assertEqual([s['id'] for s in wo.route_snapshot['steps']], [first.pk, last.pk])
        self.assertEqual(wo.route_snapshot['steps'][-1]['name'], '末道')
        ProcessStep.objects.create(route=self.route,seq=3,name='新末道',workshop=FLEXO)
        new_step = self.route.steps.get(seq=3)
        with self.assertRaisesRegex(ValueError, '不在工单已固定'):
            DispatchList.dispatch_from_work_order(wo, [{'step_id': new_step.pk, 'workshop': FLEXO, 'plan_qty': 5}])
        last.name = '修改后的末道'
        last.save(update_fields=['name'])
        wo.refresh_from_db()
        self.assertEqual(wo.route_snapshot['steps'][-1]['name'], '末道')
        self.assertEqual(_last_step_id(wo),last.pk)
        self.assertEqual(last_step_ids([wo.pk])[wo.pk],last.pk)
        self.client.force_login(make_user('frozen_route_test',superuser=True))
        response=self.client.get('/api/v1/mes/work-orders/')
        self.assertEqual(response.status_code,200,response.content)
        rows=response.json().get('results',response.json().get('data',{}).get('results',[]))
        row=next(item for item in rows if item['id']==wo.pk)
        self.assertEqual(float(row['dispatched_qty']),40)
        self.assertEqual([step['name'] for step in row['execution_route']['steps']], ['前道', '末道'])
        self.assertEqual([step['id'] for step in row['execution_route']['steps']], [first.pk, last.pk])
        self.assertEqual(row['execution_route']['version'], self.route.version)
        response = self.client.get(f'/api/v1/mes/work-orders/{wo.pk}/dispatches/')
        self.assertEqual(response.status_code, 200, response.content)
        dispatches = response.json().get('results', [])
        self.assertEqual(dispatches[0]['step_name'], '末道')

    def test_existing_dispatch_is_not_assigned_a_guessed_snapshot(self):
        ProcessStep.objects.create(route=self.route,seq=1,name='工序',workshop=FLEXO)
        wo=make_work_order(self.order_flexo,FLEXO,plan_qty='100',route=self.route)
        DispatchList.dispatch_from_work_order(wo,[{'workshop':FLEXO,'plan_qty':10}])
        wo.refresh_from_db();self.assertIsNone(wo.frozen_terminal_step_id)


class SchedulingFrozenTerminalTests(SchedulingApplyTests):
    def test_schedule_does_not_change_previously_frozen_route(self):
        DispatchList.dispatch_from_work_order(
            self.wo, [{'step_id': self.st1.pk, 'workshop': FLEXO, 'plan_qty': 10}])
        self.st1.std_hours = 3
        self.st1.save(update_fields=['std_hours'])
        response = self._apply(self._run(self._rows()))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('工艺路线与派工时不一致', response.json()['blocked'][0]['reason'])
        self.assertEqual(self.wo.dispatches.count(), 1)

    def test_changed_parameter_invalidates_signed_preview(self):
        rows = self._rows()
        signature = route_signature([self.st1, self.st2])
        for row in rows:
            row['route_signature'] = signature
        run = self._run(rows)
        self.st1.std_rate = 75
        self.st1.save(update_fields=['std_rate'])
        response = self._apply(run)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('重新生成排产预览', response.json()['blocked'][0]['reason'])
        self.assertFalse(self.wo.dispatches.exists())

    def test_unchanged_signed_preview_applies(self):
        rows = self._rows()
        signature = route_signature([self.st1, self.st2])
        for row in rows:
            row['route_signature'] = signature
        response = self._apply(self._run(rows))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()['blocked'])
        self.assertEqual(self.wo.dispatches.count(), 2)

    def test_changed_route_does_not_apply_stale_preview(self):
        run = self._run(self._rows())
        self.st1.name = '替换后的工序'
        self.st1.save(update_fields=['name'])
        response = self._apply(run)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn('重新生成排产预览', response.json()['blocked'][0]['reason'])
        self.wo.refresh_from_db()
        self.assertIsNone(self.wo.frozen_terminal_step_id)
        self.assertFalse(self.wo.dispatches.exists())

    def test_auto_schedule_freezes_first_dispatch_terminal(self):
        run = self._run(self._rows())
        response = self._apply(run)
        self.assertEqual(response.status_code, 200, response.content)
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.frozen_terminal_step_id, self.st2.pk)
        self.assertEqual([s['id'] for s in self.wo.route_snapshot['steps']],
                         [self.st1.pk, self.st2.pk])
        ProcessStep.objects.create(route=self.route, seq=3, name='新末道', workshop=FLEXO)
        self.assertEqual(_last_step_id(self.wo), self.st2.pk)

    def test_unavailable_machine_does_not_freeze(self):
        self.m1.status = 'fault'
        self.m1.save(update_fields=['status'])
        response = self._apply(self._run(self._rows()))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()['blocked'])
        self.wo.refresh_from_db()
        self.assertIsNone(self.wo.frozen_terminal_step_id)
        self.assertFalse(self.wo.dispatches.exists())
