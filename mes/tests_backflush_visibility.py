"""静默失效守卫：报工成功、但**扣料没执行**时，必须有人说话。

## 这条测试守的是哪一件真事

产品的 BOM 只有一张 draft 单头（没有唯一一张已审核的 BOM）时，
`mes/handlers.py::_backflush_for_operation` 会在 `production_header()` 处
整段放弃、料一点没扣；而 `mes/services.py::report_progress` 把
`receive_for_step` 的返回值 `(moves, err)` **整个丢掉**。于是：

    HTTP 200 · 页面显示报工成功 · 库存一点没动 · 日志里一个字都没有

这类"数字不对但没人报错"的失效，是本项目最贵的一种：
它不会让人停手，只会让人在两天后拿着一张对不上的账互相怀疑。
（原话：一条测试红了两天没人看懂。）

## 四条断言各守一件事

1. **HTTP 200** —— 回滚语义没变。业务上"报工成功但扣料失败"是允许的，
   不准因为扣料失败就把已经发生的报工退回去（车间确实干完了）。
2. **响应里有可读原因** —— 前端据此提示"本次报工已完成，但**扣料未执行**"。
   没这句话，用户只能自己发现库存没动。
3. **日志里有 WARNING 且带产品编码/工单号/工序** —— 能定位到具体哪张单。
   只写"倒扣失败"的日志等于没写：现场一天几十张单。
4. **库存数量不变** —— 证明"没动"是真的（而不是夹具把数造错了）。
   它同时是②③的对照：说出来了，但数确实没动，两边不矛盾。

另有一条**正向对照**（`test_audited_bom_backflush_reports_ok`）：
BOM 审核通过时必须既扣料、又报 `ok: true`。
没有它，把 `ok` 恒写成 False 也能让上面四条全绿 —— 那就是假修复。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import FLEXO, WorldMixin, make_user, make_work_order
from mes.models import DispatchList
from wms.models import Inventory, StockMovement


def _machine(workshop):
    """测试用机台（按车间 get_or_create）。

    `DispatchList.claim()` 要求"必须有本车间的机台"，报工时服务层会自动
    claim，所以直接 objects.create() 造派工单必须给一台 —— 否则报工根本
    走不到倒扣那一步，测试会以"没有机台"的方式假绿。
    """
    from mdm.models import Machine

    machine, _ = Machine.objects.get_or_create(
        code=f"QA-M-{workshop}",
        defaults={"name": f"QA {workshop} 机台", "workshop": workshop})
    return machine


class BackflushVisibilityTests(WorldMixin, TestCase):
    """报工成功但倒扣料耗没执行时，接口/日志/库存三方必须自洽。"""

    def setUp(self):
        from mdm.models import Bom, Operation, ProcessRoute
        from wms.models import Location, MovementType, Warehouse

        from dashboard.roles import sync_roles

        sync_roles()
        # 报工要走 HTTP 接口，得有一个能写、能看见 flexo 车间的账号。
        # 用「生产主管」而不是超级用户：这条链上的车间范围过滤也要一起走。
        self.user = make_user("qa_be_silent", role="生产主管")
        self.client.force_login(self.user)

        # 原料仓 + 油墨 10kg（与 mes/tests.py::StepBackflushTests 同构，
        # 那套夹具证明"能扣"，这里只需要换掉 BOM 的审核状态）
        self.raw = Warehouse.objects.create(
            code="QA-WH-RAW-SF", name="QA 原料仓（静默失效）", wtype="raw")
        self.raw_loc = Location.objects.create(warehouse=self.raw, code="SF-R-01")
        StockMovement.objects.create(
            movement_no="QA-MV-INK-SF", material_code="QA-M-INK-SF",
            location=self.raw_loc, mtype=MovementType.INBOUND,
            quantity=Decimal("10"), ref_type="seed", operator="qa")
        Inventory.objects.create(material_code="QA-M-INK-SF",
                                 location=self.raw_loc,
                                 quantity=Decimal("10"), unit="kg")

        self.print_op = Operation.objects.get(code="PRINT")

        # BOM：根行 1 个成品，叶子「凹版油墨」2 kg 挂在「凹印」工序下。
        # ⚠ 这里**故意不 audit 单头** —— 这就是被报障的那个现场状态：
        #   BOM 行都在，只是单头还是 draft。
        self.root = Bom.objects.create(product=self.p_flexo,
                                       quantity=Decimal("1"))
        Bom.objects.create(product=self.p_flexo, parent=self.root,
                           material_code="QA-M-INK-SF", material_name="凹版油墨",
                           quantity=Decimal("2"), unit="kg",
                           operation=self.print_op)

        # 凹印：output_mode=none（不产出不入库），所以这个场景里
        # 唯一该发生的库存动作就是"扣 2kg 油墨"。
        self.route = ProcessRoute.objects.get(code="QA-R-01")
        self.step = self.route.steps.create(
            seq=1, name="凹印", workshop=FLEXO, output_mode="none",
            operation=self.print_op)
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="1",
                                  with_dispatch=False)
        self.wo.route = self.route
        self.wo.save(update_fields=["route"])
        self.dispatch = DispatchList.objects.create(
            dispatch_no="QA-DP-SILENT", work_order=self.wo, step=self.step,
            workshop=FLEXO, machine=_machine(FLEXO), plan_qty=Decimal("1"))

    # ---------- 工具 ----------
    def _report_via_api(self, expect_status=200):
        r = self.client.post(
            f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
            {"qty": "1", "good_qty": "1",
             "dispatch_id": self.dispatch.pk, "operator": "qa"},
            content_type="application/json")
        self.assertEqual(r.status_code, expect_status, r.content[:500])
        return r.json()

    def _ink_qty(self):
        return float(Inventory.objects.get(material_code="QA-M-INK-SF",
                                           location=self.raw_loc).quantity)

    # ---------- 主用例：静默失效的现场 ----------
    def test_backflush_skipped_is_announced_not_swallowed(self):
        """BOM 单头是 draft → 报工 200，但必须明说"扣料未执行 + 原因"。"""
        with self.assertLogs("mes.services", level="WARNING") as logs:
            payload = self._report_via_api()

        # ① 报工本身必须成功：扣料失败不许把已经发生的报工回滚掉
        self.assertEqual(payload["wo_no"], self.wo.wo_no)

        # ② 响应里必须有可读的未扣料原因
        self.assertIn("backflush", payload,
                      "报工成功了，但响应里没有一个字提到扣料没执行 —— "
                      f"前端只能显示成功。实际响应键：{sorted(payload)}")
        self.assertFalse(payload["backflush"]["ok"],
                         f"料一点没扣，却说扣成功了：{payload['backflush']}")
        reason = payload["backflush"]["reason"]
        self.assertTrue(reason, "backflush.reason 是空的，用户看不到原因")
        self.assertIn("审核", reason,
                      f"原因里看不出是 BOM 审核问题：{reason!r}")

        # ③ 日志里必须有一条 WARNING，且能定位到单（产品编码 + 工单号 + 工序）
        text = "\n".join(logs.output)
        self.assertIn(self.p_flexo.code, text, f"日志里没有产品编码：\n{text}")
        self.assertIn(self.wo.wo_no, text, f"日志里没有工单号：\n{text}")
        self.assertIn("凹印", text, f"日志里没有工序名：\n{text}")

        # ④ 库存确实没动 —— "说出来了"和"数是没变"必须同时成立
        self.assertEqual(self._ink_qty(), 10.0,
                         "倒扣居然执行了？那这条用例的前提（扣不动）就不成立")
        self.assertFalse(
            StockMovement.objects.filter(ref_no=self.dispatch.dispatch_no).exists(),
            "扣不动的情况下产生了库存流水，说明有别的路径在偷偷改库存")

    # ---------- 正向对照：真扣成了也要说 ok ----------
    def test_audited_bom_backflush_reports_ok(self):
        """BOM 审核通过 → 既扣料，响应里 backflush.ok 也是 True。

        这条是防"假修复"的：把 `ok` 恒写成 False 也能让上面四条全绿，
        但那样的提示是噪声，第二次出现就没人看了。
        """
        self.root.header.audit("qa")     # 单头审核通过（唯一一张）

        payload = self._report_via_api()

        self.assertIn("backflush", payload)
        self.assertTrue(payload["backflush"]["ok"],
                        f"料扣成功了却报未扣：{payload['backflush']}")
        self.assertEqual(self._ink_qty(), 8.0,
                         f"油墨应从 10 扣到 8，实际 {self._ink_qty()}")

    def test_scrap_consumes_material_by_total_reported_quantity(self):
        self.root.header.audit('qa')
        response = self.client.post(
            f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
            {'qty': '1', 'good_qty': '0.6', 'scrap_qty': '0.4',
             'dispatch_id': self.dispatch.pk, 'operator': 'qa'},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertTrue(response.json()['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 8.0)

    def test_mismatched_report_unit_does_not_backflush(self):
        self.root.header.audit('qa')
        response = self.client.post(
            f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
            {'qty': '1', 'good_qty': '1', 'unit': 'kg',
             'dispatch_id': self.dispatch.pk, 'operator': 'qa'},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertFalse(response.json()['backflush']['ok'])
        self.assertIn('单位不一致', response.json()['backflush']['reason'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_matching_explicit_report_unit_backflushes(self):
        from common.dicts import label_of
        self.root.header.audit('qa')
        response = self.client.post(
            f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
            {'qty': '1', 'good_qty': '1', 'unit': label_of('uom', self.p_flexo.unit),
             'dispatch_id': self.dispatch.pk, 'operator': 'qa'},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertTrue(response.json()['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 8.0)

    def test_manual_finish_processes_partial_report_and_backflush(self):
        self.root.header.audit('qa')
        response = self.client.post(
            f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
            {'qty': '0.5', 'good_qty': '0.5', 'dispatch_id': self.dispatch.pk},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertEqual(self._ink_qty(), 10.0)
        response = self.client.post(f'/api/v1/mes/dispatches/{self.dispatch.pk}/finish/',
                                    {}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertTrue(response.json()['finish_processing']['ok'], response.content)
        self.assertEqual(self._ink_qty(), 9.0)
        again = self.client.post(f'/api/v1/mes/dispatches/{self.dispatch.pk}/finish/',
                                 {}, content_type='application/json')
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self._ink_qty(), 9.0)

    def test_manual_finish_exposes_failed_backflush(self):
        self.client.post(f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
                         {'qty': '0.5', 'good_qty': '0.5', 'dispatch_id': self.dispatch.pk},
                         content_type='application/json')
        response = self.client.post(f'/api/v1/mes/dispatches/{self.dispatch.pk}/finish/',
                                    {}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertFalse(response.json()['finish_processing']['ok'])
        self.assertIn('审核', response.json()['finish_processing']['detail'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_manual_finish_does_not_automatically_create_inbound(self):
        from wms.models import InboundOrder, Location, Warehouse
        warehouse = Warehouse.objects.create(code='QA-FINISH-OUT', name='测试产出仓', wtype='finished')
        Location.objects.create(warehouse=warehouse, code='QA-FINISH-LOC')
        self.step.output_mode = 'inbound'
        self.step.output_warehouse = warehouse
        self.step.output_product = self.p_flexo
        self.step.save(update_fields=['output_mode', 'output_warehouse', 'output_product'])
        self.root.header.audit('qa')
        self.client.post(f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
                         {'qty': '0.5', 'good_qty': '0.4', 'scrap_qty': '0.1',
                          'dispatch_id': self.dispatch.pk}, content_type='application/json')
        response = self.client.post(f'/api/v1/mes/dispatches/{self.dispatch.pk}/finish/',
                                    {}, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertTrue(response.json()['finish_processing']['ok'], response.content)
        self.assertEqual(self._ink_qty(), 9.0)
        self.assertFalse(InboundOrder.objects.filter(source_no=self.dispatch.dispatch_no).exists())

    def test_all_scrap_still_consumes_material_without_output(self):
        from mes.handlers import receive_for_step_report
        from wms.models import InboundOrder, Location, Warehouse
        warehouse = Warehouse.objects.create(code='QA-ALL-SCRAP', name='测试产出仓', wtype='finished')
        Location.objects.create(warehouse=warehouse, code='QA-ALL-SCRAP-LOC')
        self.step.output_mode = 'inbound'
        self.step.output_warehouse = warehouse
        self.step.output_product = self.p_flexo
        self.step.save(update_fields=['output_mode', 'output_warehouse', 'output_product'])
        self.root.header.audit('qa')
        response = self.client.post(
            f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
            {'qty': '1', 'good_qty': '0', 'scrap_qty': '1',
             'dispatch_id': self.dispatch.pk, 'operator': 'qa'},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertTrue(response.json()['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 8.0)
        self.assertFalse(InboundOrder.objects.filter(source_no=self.dispatch.dispatch_no).exists())
        self.dispatch.refresh_from_db()
        result = receive_for_step_report(self.dispatch, 'qa')
        self.assertTrue(result['output']['ok'])
        self.assertEqual(self._ink_qty(), 8.0)

    def test_scrap_backflush_uses_total_without_automatic_inbound(self):
        from wms.models import InboundOrder, Location, Warehouse
        warehouse = Warehouse.objects.create(code='QA-SCRAP-OUT', name='测试产出仓', wtype='finished')
        Location.objects.create(warehouse=warehouse, code='QA-SCRAP-LOC')
        self.step.output_mode = 'inbound'
        self.step.output_warehouse = warehouse
        self.step.output_product = self.p_flexo
        self.step.save(update_fields=['output_mode', 'output_warehouse', 'output_product'])
        self.root.header.audit('qa')
        response = self.client.post(
            f'/api/v1/mes/work-orders/{self.wo.pk}/report/',
            {'qty': '1', 'good_qty': '0.6', 'scrap_qty': '0.4',
             'dispatch_id': self.dispatch.pk, 'operator': 'qa'},
            content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content[:500])
        self.assertTrue(response.json()['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 8.0)
        self.assertFalse(InboundOrder.objects.filter(source_no=self.dispatch.dispatch_no).exists())

    def test_shortage_reports_actual_deduction_not_remaining_balance(self):
        self.root.header.audit('qa')
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertIn('库存只够 1', payload['backflush']['reason'])
        self.assertIn('差 1', payload['backflush']['reason'])
        self.assertEqual(self._ink_qty(), 0)

    def test_retry_only_deducts_remaining_shortage_and_is_idempotent(self):
        from mes.handlers import retry_backflush
        self.root.header.audit('qa')
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        line = self.dispatch.backflush_plan.lines.get()
        self.assertEqual(line.required_qty, Decimal('2'))
        self.assertEqual(line.deducted_qty, Decimal('1'))
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=3)
        self.assertEqual(retry_backflush(self.dispatch.pk, 'qa'), [])
        self.assertEqual(self._ink_qty(), 2.0)
        self.assertEqual(retry_backflush(self.dispatch.pk, 'qa'), [])
        self.assertEqual(self._ink_qty(), 2.0)

    def test_retry_refuses_unreconciled_movements(self):
        from mes.handlers import retry_backflush
        from wms.models import MovementType
        self.root.header.audit('qa')
        self._report_via_api()
        StockMovement.objects.create(movement_no='QA-UNEXPECTED', material_code='QA-M-INK-SF',
            location=self.raw_loc, mtype=MovementType.OUTBOUND, quantity=1, unit='kg',
            ref_type='dispatch_step', ref_no=self.dispatch.dispatch_no)
        with self.assertRaisesRegex(ValueError, '流水不一致'):
            retry_backflush(self.dispatch.pk, 'qa')

    def test_retry_api_requires_stock_permission_then_deducts_once(self):
        self.root.header.audit('qa')
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        self._report_via_api()
        url = f'/api/v1/mes/dispatches/{self.dispatch.pk}/retry-backflush/'
        self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 403)
        self.user.is_superuser = True
        self.user.save(update_fields=['is_superuser'])
        self.client.force_login(self.user)
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=3)
        detail = self.client.get(f'/api/v1/mes/dispatches/{self.dispatch.pk}/').json()
        self.assertTrue(detail['can_retry_backflush'])
        result = self.client.post(url, {}, content_type='application/json')
        self.assertEqual(result.status_code, 200, result.content[:500])
        self.assertTrue(result.json()['complete'])
        self.assertEqual(self._ink_qty(), 2.0)
        self.assertFalse(self.client.get(f'/api/v1/mes/dispatches/{self.dispatch.pk}/').json()['can_retry_backflush'])
        self.assertEqual(self.client.post(url, {}, content_type='application/json').status_code, 200)
        self.assertEqual(self._ink_qty(), 2.0)

    def test_dispatch_list_fetches_backflush_state_without_per_row_queries(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.user.is_superuser = True
        self.user.save(update_fields=['is_superuser'])
        self.client.force_login(self.user)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get('/api/v1/mes/dispatches/')
        self.assertEqual(response.status_code, 200, response.content[:500])
        standalone = [q['sql'] for q in queries.captured_queries
                      if q['sql'].lstrip().upper().startswith('SELECT')
                      and 'FROM "mes_backflushfailure"' in q['sql']
                      and 'FROM "mes_dispatchlist"' not in q['sql']]
        self.assertEqual(standalone, [], standalone)

    def test_retry_refuses_existing_manual_issue(self):
        from mes.handlers import retry_backflush
        from mds.models import MaterialIssue, MaterialIssueLine
        self.root.header.audit('qa')
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        self._report_via_api()
        issue = MaterialIssue.objects.create(issue_no='QA-RETRY-ISSUE',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
                                         operation=self.print_op, need_qty=2, issued_qty=1, unit='kg')
        with self.assertRaisesRegex(ValueError, '人工领料'):
            retry_backflush(self.dispatch.pk, 'qa')
        self.assertEqual(self._ink_qty(), 0)

    def test_retry_database_conflict_reports_retryable_error(self):
        from django.db import OperationalError
        from unittest.mock import patch
        self.user.is_superuser = True
        self.user.save(update_fields=['is_superuser'])
        self.client.force_login(self.user)
        with patch('mes.handlers.retry_backflush', side_effect=OperationalError('database is locked')):
            response = self.client.post(f'/api/v1/mes/dispatches/{self.dispatch.pk}/retry-backflush/',
                                        {}, content_type='application/json')
        self.assertEqual(response.status_code, 503)
        self.assertIn('刷新', response.json()['detail'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_retry_after_bom_approval_recovers_without_existing_plan(self):
        from mes.handlers import retry_backflush
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertTrue(hasattr(self.dispatch, 'backflush_failure'))
        self.root.header.audit('qa')
        self.assertEqual(retry_backflush(self.dispatch.pk, 'qa'), [])
        self.assertEqual(self._ink_qty(), 8.0)
        self.assertFalse(type(self.dispatch.backflush_failure).objects.filter(dispatch=self.dispatch).exists())
        self.assertEqual(retry_backflush(self.dispatch.pk, 'qa'), [])
        self.assertEqual(self._ink_qty(), 8.0)

    def test_backflush_uses_operation_frozen_at_dispatch(self):
        from mdm.models import Operation

        self.root.header.audit('qa')
        self.dispatch.delete()
        self.dispatch = DispatchList.dispatch_from_work_order(
            self.wo, [{'step_id': self.step.pk, 'workshop': FLEXO,
                       'machine_id': _machine(FLEXO).pk, 'plan_qty': 1}])[0]
        self.step.operation = Operation.objects.create(code='QA-CHANGED', name='新工序类型')
        self.step.name = '更改后的工序'
        self.step.save(update_fields=['operation', 'name'])
        payload = self._report_via_api()
        self.assertTrue(payload['backflush']['ok'], payload['backflush'])
        self.assertEqual(self._ink_qty(), 8.0)
        self.assertTrue(StockMovement.objects.filter(ref_no=self.dispatch.dispatch_no).exists())
        report = self.wo.reports.get(dispatch=self.dispatch)
        self.assertEqual((report.seq, report.step_name), (1, '凹印'))

    def test_partial_manual_issue_reports_pending_without_double_deduction(self):
        from mds.models import MaterialIssue, MaterialIssueLine

        issue = MaterialIssue.objects.create(issue_no='QA-PARTIAL-ISSUE',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            material_name='凹版油墨', unit='kg', need_qty=Decimal('2'), issued_qty=Decimal('1'))
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertIn('已部分领料', payload['backflush']['reason'])
        self.assertIn('QA-M-INK-SF', payload['backflush']['reason'])
        self.assertIn('补领', payload['backflush']['reason'])
        self.assertEqual(self._ink_qty(), 10.0)
        self.assertFalse(StockMovement.objects.filter(ref_no=self.dispatch.dispatch_no).exists())

    def test_manual_replenishment_clears_partial_failure_after_ledger_reconciliation(self):
        from mds.models import MaterialIssue, MaterialIssueLine
        from mds.services import issue_stock
        from mes.models import BackflushFailure

        issue = MaterialIssue.objects.create(issue_no='QA-RECONCILE',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no, workshop=FLEXO)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=Decimal('2'), operation=self.print_op)
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        _, _, short = issue_stock(issue, actor='qa')
        self.assertTrue(short)
        payload = self._report_via_api()
        self.assertIn('已部分领料', payload['backflush']['reason'])
        self.assertTrue(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        _, _, short = issue_stock(issue, actor='qa')
        self.assertFalse(short)
        self.assertFalse(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())
        self.assertEqual(self._ink_qty(), 0)
        moves = StockMovement.objects.filter(ref_type='material_issue', ref_no=issue.issue_no, mtype='outbound')
        self.assertEqual(sum((m.quantity for m in moves), Decimal(0)), Decimal('2'))
        self.assertFalse(StockMovement.objects.filter(ref_type='dispatch_step', ref_no=self.dispatch.dispatch_no).exists())
        listing = self.client.get('/api/v1/mes/dispatches/', {'search': self.dispatch.dispatch_no})
        self.assertFalse(listing.json()['results'][0]['can_retry_backflush'])

    def test_manual_reconciliation_keeps_failure_when_ledger_does_not_match(self):
        from mds.models import MaterialIssue, MaterialIssueLine
        from mds.services import issue_stock
        from mes.models import BackflushFailure

        issue = MaterialIssue.objects.create(issue_no='QA-RECONCILE-MISMATCH',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no, workshop=FLEXO)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=Decimal('2'), issued_qty=Decimal('1'), operation=self.print_op)
        self._report_via_api()
        issue_stock(issue, actor='qa')
        self.assertTrue(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())

    def test_manual_reconciliation_keeps_failure_when_return_pending(self):
        from mds.models import MaterialIssue, MaterialIssueLine, MaterialDispatch
        from mds.services import issue_stock
        from mes.models import BackflushFailure

        issue = MaterialIssue.objects.create(issue_no='QA-RECONCILE-RETURN',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no, workshop=FLEXO)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=Decimal('2'), operation=self.print_op)
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        issue_stock(issue, actor='qa')
        self._report_via_api()
        MaterialDispatch.objects.create(dispatch_no='QA-RECONCILE-RETURN-D', biz_type='return',
            direction='in', source_type='dispatch', source_no=self.dispatch.dispatch_no,
            warehouse=self.raw, material_code='QA-M-INK-SF', unit='kg', qty=1, status='submitted')
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        issue_stock(issue, actor='qa')
        self.assertTrue(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())

    def test_manual_reconciliation_keeps_failure_when_work_order_return_pending(self):
        from mds.models import MaterialIssue, MaterialIssueLine, MaterialDispatch
        from mds.services import issue_stock
        from mes.models import BackflushFailure

        issue = MaterialIssue.objects.create(issue_no='QA-RECONCILE-WO-RETURN',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no, workshop=FLEXO)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=Decimal('2'), operation=self.print_op)
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        issue_stock(issue, actor='qa')
        self._report_via_api()
        MaterialDispatch.objects.create(dispatch_no='QA-RECONCILE-WO-RETURN-D', biz_type='return',
            direction='in', source_type='work_order', source_no=self.wo.wo_no,
            warehouse=self.raw, material_code='QA-M-INK-SF', unit='kg', qty=1, status='submitted')
        Inventory.objects.filter(material_code='QA-M-INK-SF', location=self.raw_loc).update(quantity=1)
        issue_stock(issue, actor='qa')
        self.assertTrue(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())

    def test_complete_manual_issue_is_not_reported_as_missing(self):
        from mds.models import MaterialIssue, MaterialIssueLine

        issue = MaterialIssue.objects.create(issue_no='QA-COMPLETE-ISSUE',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=Decimal('2'), issued_qty=Decimal('2'))
        payload = self._report_via_api()
        self.assertTrue(payload['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_return_after_full_manual_issue_requires_reconciliation(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        self.root.header.audit("qa")
        issue = MaterialIssue.objects.create(issue_no="QA-RETURN-MANUAL", dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code="QA-M-INK-SF", unit="kg", need_qty=Decimal("2"), issued_qty=Decimal("2"))
        MaterialDispatch.objects.create(dispatch_no="QA-RETURN-AFTER-ISSUE", biz_type="return", direction="in", source_type="dispatch", source_no=self.dispatch.dispatch_no, warehouse=self.raw, material_code="QA-M-INK-SF", unit="kg", qty=1, executed_qty=1, status="done")
        payload = self._report_via_api()
        self.assertFalse(payload["backflush"]["ok"])
        self.assertIn("退料", payload["backflush"]["reason"])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_pending_return_after_manual_issue_needs_confirmation(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        self.root.header.audit("qa")
        issue = MaterialIssue.objects.create(issue_no="QA-RETURN-PENDING-I", dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code="QA-M-INK-SF", unit="kg", need_qty=2, issued_qty=2)
        MaterialDispatch.objects.create(dispatch_no="QA-RETURN-PENDING", biz_type="return", direction="in", source_type="dispatch", source_no=self.dispatch.dispatch_no, warehouse=self.raw, material_code="QA-M-INK-SF", unit="kg", qty=1, executed_qty=0, status="submitted")
        payload = self._report_via_api()
        self.assertFalse(payload["backflush"]["ok"])
        self.assertIn("退料", payload["backflush"]["reason"])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_closed_partially_issued_note_is_not_backflushed_again(self):
        from mds.models import IssueStatus, MaterialIssue, MaterialIssueLine

        self.root.header.audit('qa')
        issue = MaterialIssue.objects.create(issue_no='QA-CLOSED-PARTIAL',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no,
            status=IssueStatus.CLOSED)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=Decimal('2'), issued_qty=Decimal('1'))
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertIn('已关闭', payload['backflush']['reason'])
        self.assertIn('QA-M-INK-SF', payload['backflush']['reason'])
        self.assertEqual(self._ink_qty(), 10.0)
        self.assertFalse(StockMovement.objects.filter(ref_no=self.dispatch.dispatch_no).exists())

    def test_issue_after_backflush_cannot_deduct_stock_again(self):
        from mds.models import MaterialIssue, MaterialIssueLine
        from mds.services import issue_stock

        self.root.header.audit('qa')
        self._report_via_api()
        self.assertEqual(self._ink_qty(), 8.0)
        issue = MaterialIssue.objects.create(issue_no='QA-LATE-ISSUE',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no,
            workshop=FLEXO)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            operation=self.print_op, unit='kg', need_qty=Decimal('2'), issued_qty=Decimal('0'))
        with self.assertRaisesRegex(ValueError, '已发生报工倒扣'):
            issue_stock(issue)
        self.assertEqual(self._ink_qty(), 8.0)
        self.assertEqual(issue.lines.get().issued_qty, 0)

    def test_database_error_rolls_back_backflush_but_keeps_report(self):
        from unittest.mock import patch
        from django.db import DatabaseError
        from wms.services import outbound_across

        self.root.header.audit('qa')

        def fail_after_deduction(*args, **kwargs):
            outbound_across(*args, **kwargs)
            raise DatabaseError('测试库存事务失败')

        with patch('wms.services.outbound_across', side_effect=fail_after_deduction):
            payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 10.0)
        self.assertFalse(StockMovement.objects.filter(ref_no=self.dispatch.dispatch_no).exists())
        self.assertTrue(self.wo.reports.filter(dispatch=self.dispatch).exists())
        from mes.models import BackflushFailure
        from mes.handlers import retry_backflush
        self.assertTrue(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())
        self.assertEqual(retry_backflush(self.dispatch.pk, 'qa'), [])
        self.assertEqual(self._ink_qty(), 8.0)
        self.assertFalse(BackflushFailure.objects.filter(dispatch=self.dispatch).exists())

    def test_database_error_rolls_back_manual_issue(self):
        from unittest.mock import patch
        from django.db import DatabaseError
        from mds.models import MaterialIssue, MaterialIssueLine
        from mds.services import issue_stock
        from wms.services import outbound_across

        issue = MaterialIssue.objects.create(issue_no='QA-FAIL-ISSUE',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no, workshop=FLEXO)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            operation=self.print_op, unit='kg', need_qty=Decimal('2'))

        def fail_after_deduction(*args, **kwargs):
            outbound_across(*args, **kwargs)
            raise DatabaseError('测试库存事务失败')

        with patch('wms.services.outbound_across', side_effect=fail_after_deduction):
            with self.assertRaises(DatabaseError):
                issue_stock(issue)
        self.assertEqual(self._ink_qty(), 10.0)
        self.assertEqual(issue.lines.get().issued_qty, 0)

    def test_work_order_issue_prevents_duplicate_step_backflush(self):
        from mds.models import MaterialDispatch
        self.root.header.audit("qa")
        MaterialDispatch.objects.create(dispatch_no="QA-WO-ISSUE", biz_type="issue", direction="out", source_type="work_order", source_no=self.wo.wo_no, warehouse=self.raw, material_code="QA-M-INK-SF", unit="kg", qty=2, executed_qty=2, status="done")
        payload = self._report_via_api()
        self.assertFalse(payload["backflush"]["ok"])
        self.assertIn("工单级领料", payload["backflush"]["reason"])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_partial_dispatch_issue_requires_reconciliation(self):
        from mds.models import MaterialDispatch

        self.root.header.audit('qa')
        MaterialDispatch.objects.create(dispatch_no='QA-MDS-PARTIAL',
            biz_type='issue', direction='out', source_type='dispatch',
            source_no=self.dispatch.dispatch_no, warehouse=self.raw,
            material_code='QA-M-INK-SF', qty=2, executed_qty=1, status='done')
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertIn('核对', payload['backflush']['reason'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_zero_quantity_or_other_business_does_not_suppress_backflush(self):
        from mds.models import MaterialDispatch

        self.root.header.audit('qa')
        for number, business, quantity in [('ZERO', 'issue', 0), ('RETURN', 'return', 1)]:
            MaterialDispatch.objects.create(dispatch_no='QA-MDS-' + number,
                biz_type=business, direction='out', source_type='dispatch',
                source_no=self.dispatch.dispatch_no, warehouse=self.raw,
                material_code='QA-M-INK-SF', qty=2, executed_qty=quantity, status='done')
        payload = self._report_via_api()
        self.assertTrue(payload['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 8.0)

    def test_manual_issue_rejects_existing_dispatch_issue(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        from mds.services import issue_stock

        MaterialDispatch.objects.create(dispatch_no='QA-MDS-ISSUED',
            biz_type='issue', direction='out', source_type='dispatch',
            source_no=self.dispatch.dispatch_no, warehouse=self.raw,
            material_code='QA-M-INK-SF', qty=2, executed_qty=1, status='done')
        issue = MaterialIssue.objects.create(issue_no='QA-MDS-ISSUE-CONFLICT',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            operation=self.print_op, unit='kg', need_qty=Decimal('2'))
        with self.assertRaisesRegex(ValueError, '已有调度领料'):
            issue_stock(issue)
        self.assertEqual(self._ink_qty(), 10.0)

    def test_pending_external_issue_blocks_backflush(self):
        from mds.models import MaterialDispatch

        self.root.header.audit('qa')
        MaterialDispatch.objects.create(dispatch_no='QA-MDS-INFLIGHT',
            biz_type='issue', direction='out', source_type='dispatch',
            source_no=self.dispatch.dispatch_no, warehouse=self.raw,
            material_code='QA-M-INK-SF', qty=2, executed_qty=0, status='submitted')
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertIn('正在执行', payload['backflush']['reason'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_failed_external_issue_with_executed_quantity_blocks_backflush(self):
        from mds.models import MaterialDispatch

        self.root.header.audit('qa')
        MaterialDispatch.objects.create(dispatch_no='QA-MDS-FAILED-PARTIAL',
            biz_type='issue', direction='out', source_type='dispatch',
            source_no=self.dispatch.dispatch_no, warehouse=self.raw,
            material_code='QA-M-INK-SF', qty=2, executed_qty=1, status='failed')
        payload = self._report_via_api()
        self.assertFalse(payload['backflush']['ok'])
        self.assertEqual(self._ink_qty(), 10.0)

    def test_dispatch_issue_after_backflush_is_rejected(self):
        from mds.models import MaterialDispatch
        from mds.services import DispatchError, submit

        self.root.header.audit('qa')
        self._report_via_api()
        d = MaterialDispatch.objects.create(dispatch_no='QA-MDS-LATE',
            biz_type='issue', direction='out', source_type='dispatch',
            source_no=self.dispatch.dispatch_no, warehouse=self.raw,
            material_code='QA-M-INK-SF', qty=2, status='pending')
        with self.assertRaisesRegex(DispatchError, '已发生报工倒扣'):
            submit(d)
        self.assertEqual(self._ink_qty(), 8.0)

    def test_dispatch_issue_after_manual_issue_is_rejected(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        from mds.services import DispatchError, submit

        issue = MaterialIssue.objects.create(issue_no='QA-ISSUE-BEFORE-MDS',
            dispatch_no=self.dispatch.dispatch_no, work_order_no=self.wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code='QA-M-INK-SF',
            unit='kg', need_qty=2, issued_qty=1)
        d = MaterialDispatch.objects.create(dispatch_no='QA-MDS-AFTER-ISSUE',
            biz_type='issue', direction='out', source_type='dispatch',
            source_no=self.dispatch.dispatch_no, warehouse=self.raw,
            material_code='QA-M-INK-SF', qty=2, status='pending')
        with self.assertRaisesRegex(DispatchError, '已有投料领料'):
            submit(d)
        self.assertEqual(self._ink_qty(), 10.0)

    # ---------- 边界：没走到产出那一步时不该硬塞提示 ----------
    def test_report_that_does_not_finish_dispatch_has_no_backflush_key(self):
        """派工单还没完工 → 根本没尝试倒扣，不该凭空给出 backflush。

        为什么这条要存在：报工是能分多次的，只有**完工那一刻**才触发产出处理。
        若每次报工都带一个 backflush，用户会以为"每次报工都该扣料"，
        那条真正有价值的提示就被稀释成背景噪声。
        """
        self.dispatch.plan_qty = Decimal("10")
        self.dispatch.save(update_fields=["plan_qty"])

        with self.assertLogs("mes.services", level="INFO") as logs:
            payload = self._report_via_api()

        self.assertNotIn("backflush", payload,
                         f"没完工也没扣料，却塞了 backflush：{payload.get('backflush')}")
        self.assertFalse(
            any(r.levelname == "WARNING" for r in logs.records),
            "一次正常的未完工报工不该产生 WARNING")
        self.assertEqual(self._ink_qty(), 10.0)
