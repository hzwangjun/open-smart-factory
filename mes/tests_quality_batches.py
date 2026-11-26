from decimal import Decimal

from django.test import TestCase
from common.tests import FLEXO, WorldMixin, make_work_order
from mes.models import DispatchList
from mes.quality_batches import batch_totals, create_batch, record_event


class QualityBatchLedgerTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        self.dispatch = DispatchList.objects.create(dispatch_no="QA-QB-D", work_order=self.wo,
            workshop=FLEXO, plan_qty=100)
        self.batch = create_batch(self.wo, self.dispatch, "LOT-001", "100", "个")

    def test_partial_inspection_rework_and_scrap_balance(self):
        first, _ = record_event(self.batch, kind="inspect", quantity=100, good_qty=80, request_key="i1")
        work, _ = record_event(self.batch, kind="rework", quantity=15, parent=first, request_key="work")
        recheck, _ = record_event(self.batch, kind="reinspect", quantity=15, good_qty=12, parent=work, request_key="r1")
        record_event(self.batch, kind="scrap", quantity=5, parent=first, request_key="s1")
        record_event(self.batch, kind="scrap", quantity=3, parent=recheck, request_key="s2")
        self.assertEqual(batch_totals(self.batch), {"quantity": Decimal("100"), "uninspected": Decimal("0"),
            "good": Decimal("92"), "scrapped": Decimal("8"), "pending_defect": Decimal("0")})
        with self.assertRaisesRegex(ValueError, "超过"):
            record_event(self.batch, kind="rework", quantity=1, parent=first, request_key="r2")
        with self.assertRaisesRegex(ValueError, "超过"):
            record_event(self.batch, kind="inspect", quantity=1, request_key="i2")

    def test_disposition_errors_explain_the_required_correction(self):
        first, _ = record_event(self.batch, kind="inspect", quantity=10, good_qty=0, request_key="error-inspect")
        with self.assertRaisesRegex(ValueError, "请在复检时登记合格数量"):
            record_event(self.batch, kind="rework", quantity=5, good_qty=1, parent=first, request_key="error-rework")
        with self.assertRaisesRegex(ValueError, "报废不能包含合格品"):
            record_event(self.batch, kind="scrap", quantity=5, good_qty=1, parent=first, request_key="error-scrap")
        with self.assertRaisesRegex(ValueError, "合格数量不能大于处理数量"):
            record_event(self.batch, kind="reinspect", quantity=1, good_qty=2, request_key="error-over")
        self.assertEqual(self.batch.events.count(), 1)

    def test_reinspection_requires_rework_and_respects_remaining_quantity(self):
        first, _ = record_event(self.batch, kind="inspect", quantity=100, good_qty=80, request_key="first")
        with self.assertRaisesRegex(ValueError, "返工"):
            record_event(self.batch, kind="reinspect", quantity=1, good_qty=1, parent=first, request_key="direct")
        work, created = record_event(self.batch, kind="rework", quantity=10, parent=first, request_key="work")
        duplicate, created_again = record_event(self.batch, kind="rework", quantity=10, parent=first, request_key="work")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(duplicate.pk, work.pk)
        record_event(self.batch, kind="scrap", quantity=3, parent=work, request_key="scrap-work")
        with self.assertRaisesRegex(ValueError, "超过"):
            record_event(self.batch, kind="reinspect", quantity=8, good_qty=8, parent=work, request_key="too-many")
        record_event(self.batch, kind="reinspect", quantity=7, good_qty=6, parent=work, request_key="recheck")
        totals = batch_totals(self.batch)
        self.assertEqual((totals["good"], totals["scrapped"], totals["pending_defect"]),
                         (Decimal("86"), Decimal("3"), Decimal("11")))

    def test_source_link_tracks_actual_input_and_prevents_overallocation(self):
        from mdm.models import ProcessRoute
        from mes.models import ReportRecord
        from mes.quality_batches import link_batch_source
        route = ProcessRoute.objects.create(code="QA-SRC", name="来源测试", product=self.wo.product)
        first = route.steps.create(seq=1, name="印刷", workshop=FLEXO)
        last = route.steps.create(seq=2, name="制袋", workshop=FLEXO)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.dispatch.step = first
        self.dispatch.save(update_fields=["step"])
        self.batch.unit = "米"
        self.batch.save(update_fields=["unit"])
        next_dispatch = DispatchList.objects.create(dispatch_no="QA-SRC-NEXT", work_order=self.wo,
            step=last, workshop=FLEXO, plan_qty=100)
        downstream = create_batch(self.wo, next_dispatch, "OUT", 50, "个")
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.dispatch,
            quality_batch=self.batch, qty=30, good_qty=30, unit="米")
        link = link_batch_source(downstream, self.batch, 20, "qa")
        self.assertEqual(link.quantity, Decimal("20"))
        from mes.models import IllegalTransition
        from mes.services import withdraw_dispatch
        with self.assertRaisesRegex(IllegalTransition, "下道工序投入"):
            withdraw_dispatch(self.dispatch.pk, actor="qa")
        with self.assertRaisesRegex(ValueError, "重复"):
            link_batch_source(downstream, self.batch, 1)
        other = create_batch(self.wo, next_dispatch, "OUT-2", 50, "个")
        with self.assertRaisesRegex(ValueError, "剩余合格"):
            link_batch_source(other, self.batch, 11)
        with self.assertRaisesRegex(ValueError, "上道工序"):
            link_batch_source(self.batch, other, 1)

    def test_batch_quantity_cannot_exceed_dispatch_plan(self):
        with self.assertRaisesRegex(ValueError, "不能超过"):
            create_batch(self.wo, self.dispatch, "LOT-EXCESS", "1", "个")
        from mes.services import change_dispatch_qty
        with self.assertRaisesRegex(ValueError, "已有质检批次"):
            change_dispatch_qty(self.dispatch, "90")
        self.dispatch.refresh_from_db()
        self.assertEqual(self.dispatch.plan_qty, Decimal("100"))

    def test_report_consumes_only_checked_good_and_disposed_scrap(self):
        from mes.models import ReportRecord
        from mes.services import WorkOrderService
        from mes.tests import qa_machine
        self.dispatch.machine = qa_machine(FLEXO)
        self.dispatch.status = "assigned"
        self.dispatch.save(update_fields=["machine", "status"])
        first, _ = record_event(self.batch, kind="inspect", quantity=100, good_qty=80, request_key="i")
        record_event(self.batch, kind="scrap", parent=first, quantity=20, request_key="s")
        WorkOrderService.report_progress(self.wo.pk, qty=50, good=40, scrap=10,
                                        dispatch_id=self.dispatch.pk, quality_batch_id=self.batch.pk)
        row = ReportRecord.objects.get(work_order=self.wo)
        self.assertEqual(row.quality_batch_id, self.batch.pk)
        with self.assertRaisesRegex(ValueError, "合格数量不足"):
            WorkOrderService.report_progress(self.wo.pk, qty=41, good=41, scrap=0,
                                            dispatch_id=self.dispatch.pk, quality_batch_id=self.batch.pk)
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.finished_qty, Decimal("50"))
        WorkOrderService.report_progress(self.wo.pk, qty=50, good=40, scrap=10,
                                        dispatch_id=self.dispatch.pk, quality_batch_id=self.batch.pk)
        self.assertEqual(ReportRecord.objects.filter(quality_batch=self.batch).count(), 2)

    def test_full_inspection_uses_batch_good_after_reinspection(self):
        from mes.services import WorkOrderService
        from mes.tests import qa_machine
        self.wo.inspection_mode = "full"
        self.wo.save(update_fields=["inspection_mode"])
        self.dispatch.machine = qa_machine(FLEXO)
        self.dispatch.status = "assigned"
        self.dispatch.save(update_fields=["machine", "status"])
        first, _ = record_event(self.batch, kind="inspect", quantity=100, good_qty=80, request_key="full-i")
        self.assertEqual(self.wo.qc_gate_detail(80)["done_qty"], Decimal("80"))
        self.assertFalse(self.wo.qc_gate_detail(81)["allowed"])
        work, _ = record_event(self.batch, kind="rework", quantity=10, parent=first, request_key="full-work")
        record_event(self.batch, kind="reinspect", quantity=10, good_qty=8, parent=work, request_key="full-r")
        record_event(self.batch, kind="scrap", quantity=10, parent=first, request_key="full-s")
        self.assertEqual(self.wo.qc_progress()["done_qty"], Decimal("88"))
        WorkOrderService.report_progress(self.wo.pk, qty=98, good=88, scrap=10,
                                        dispatch_id=self.dispatch.pk, quality_batch_id=self.batch.pk)
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.good_qty, Decimal("88"))

    def test_preview_matches_batch_balance_and_submission(self):
        from common.tests import make_user
        from mes.services import WorkOrderService
        from mes.tests import qa_machine
        self.client.force_login(make_user("qa_batch_preview", superuser=True))
        self.dispatch.machine = qa_machine(FLEXO)
        self.dispatch.status = "assigned"
        self.dispatch.save(update_fields=["machine", "status"])
        first, _ = record_event(self.batch, kind="inspect", quantity=100, good_qty=80, request_key="preview-i")
        record_event(self.batch, kind="scrap", parent=first, quantity=10, request_key="preview-s")
        url = f"/api/v1/mes/work-orders/{self.wo.pk}/qc-gate/?dispatch={self.dispatch.pk}"
        self.assertFalse(self.client.get(url + "&qty=1").json()["qc_gate"]["allowed"])
        base = url + f"&quality_batch={self.batch.pk}"
        gate = self.client.get(base + "&qty=50&good_qty=40&scrap_qty=10").json()["qc_gate"]
        self.assertTrue(gate["allowed"])
        self.assertEqual(Decimal(gate["batch_remaining_good"]), Decimal("80"))
        self.assertEqual(Decimal(gate["batch_remaining_scrap"]), Decimal("10"))
        WorkOrderService.report_progress(self.wo.pk, qty=50, good=40, scrap=10,
                                        dispatch_id=self.dispatch.pk, quality_batch_id=self.batch.pk)
        gate = self.client.get(base + "&qty=41&good_qty=41&scrap_qty=0").json()["qc_gate"]
        self.assertFalse(gate["allowed"])
        self.assertEqual(Decimal(gate["batch_remaining_good"]), Decimal("40"))
        with self.assertRaisesRegex(ValueError, "合格数量不足"):
            WorkOrderService.report_progress(self.wo.pk, qty=41, good=41, scrap=0,
                                            dispatch_id=self.dispatch.pk, quality_batch_id=self.batch.pk)
        self.assertEqual(self.client.get(base + "&qty=1&scrap_qty=NaN").status_code, 400)

    def test_full_batch_mode_rejects_unbatched_other_dispatch(self):
        from mes.services import WorkOrderService
        self.wo.inspection_mode = "full"
        self.wo.save(update_fields=["inspection_mode"])
        other = DispatchList.objects.create(dispatch_no="QA-FULL-OTHER", work_order=self.wo,
            workshop=FLEXO, plan_qty=10)
        with self.assertRaisesRegex(ValueError, "成品已使用批次检验"):
            WorkOrderService.report_progress(self.wo.pk, qty=1, dispatch_id=other.pk)

    def test_full_gate_rejects_historical_mixed_reports_and_units(self):
        from mes.models import ReportRecord
        self.wo.inspection_mode = "full"
        self.wo.save(update_fields=["inspection_mode"])
        record_event(self.batch, kind="inspect", quantity=10, good_qty=10, request_key="unit-i")
        self.batch.unit = "kg"
        self.batch.save(update_fields=["unit"])
        self.assertIn("单位不一致", self.wo.qc_gate_detail(1)["message"])
        self.batch.unit = "个"
        self.batch.save(update_fields=["unit"])
        other = DispatchList.objects.create(dispatch_no="QA-MIXED-OLD", work_order=self.wo,
            workshop=FLEXO, plan_qty=10)
        ReportRecord.objects.create(work_order=self.wo, dispatch=other, qty=1, good_qty=1)
        self.assertIn("有批次和无批次", self.wo.qc_gate_detail(1)["message"])

    def test_create_terminal_batch_requires_product_unit(self):
        other = DispatchList.objects.create(dispatch_no="QA-UNIT-NEW", work_order=self.wo,
            workshop=FLEXO, plan_qty=10)
        with self.assertRaisesRegex(ValueError, "单位须与产品单位一致"):
            create_batch(self.wo, other, "NEW-UNIT", 10, "kg")

    def test_reject_batch_after_other_terminal_unbatched_report(self):
        from mes.models import ReportRecord
        other = DispatchList.objects.create(dispatch_no="QA-FULL-OLD", work_order=self.wo,
            workshop=FLEXO, plan_qty=10)
        ReportRecord.objects.create(work_order=self.wo, dispatch=other, qty=1, good_qty=1)
        another = DispatchList.objects.create(dispatch_no="QA-FULL-NEW", work_order=self.wo,
            workshop=FLEXO, plan_qty=10)
        with self.assertRaisesRegex(ValueError, "未关联批次的成品报工"):
            create_batch(self.wo, another, "NEW", 10, "个")

    def test_whole_order_receipt_preserves_batch_identity_and_is_idempotent(self):
        from mes.handlers import receive_for_work_order
        from mes.models import ReportRecord
        from wms.models import StockMovement
        self.wo.route = None
        self.wo.good_qty = 1
        self.wo.save(update_fields=["route", "good_qty"])
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.dispatch,
            quality_batch=self.batch, qty=1, good_qty=1, unit="个")
        record_event(self.batch, kind="inspect", quantity=1, good_qty=1, request_key="receipt-i")
        before = StockMovement.objects.count()
        movement, message = receive_for_work_order(self.wo, "qa")
        self.assertIsNotNone(movement, message)
        self.assertEqual(movement.batch_no, "LOT-001")
        second, message = receive_for_work_order(self.wo, "qa")
        self.assertEqual(second.pk, movement.pk)
        self.assertIn("已入库", message)
        self.assertEqual(StockMovement.objects.count(), before + 1)

    def test_whole_order_multiple_lots_roll_back_on_failure(self):
        from unittest.mock import patch
        from mes.handlers import receive_for_work_order, wms_service
        from mes.models import ReportRecord
        from wms.models import StockMovement
        self.batch.quantity = 60
        self.batch.save(update_fields=["quantity"])
        other = create_batch(self.wo, self.dispatch, "LOT-002", 40, "个")
        for batch, quantity in ((self.batch, 60), (other, 40)):
            record_event(batch, kind="inspect", quantity=quantity, good_qty=quantity, request_key="i")
            ReportRecord.objects.create(work_order=self.wo, dispatch=self.dispatch,
                quality_batch=batch, qty=quantity, good_qty=quantity, unit="个")
        self.wo.good_qty = 100
        self.wo.save(update_fields=["good_qty"])
        original = wms_service.inbound
        def fail_second(**kwargs):
            if kwargs["batch_no"] == "LOT-002":
                raise ValueError("模拟第二批次失败")
            return original(**kwargs)
        with patch.object(wms_service, "inbound", side_effect=fail_second):
            movement, message = receive_for_work_order(self.wo, "qa")
        self.assertIsNone(movement)
        self.assertIn("异常", message)
        self.assertFalse(StockMovement.objects.filter(ref_type="work_order", ref_no=self.wo.wo_no).exists())
        movement, message = receive_for_work_order(self.wo, "qa")
        self.assertIsNotNone(movement, message)
        rows = StockMovement.objects.filter(ref_type="work_order", ref_no=self.wo.wo_no)
        self.assertEqual(set(rows.values_list("batch_no", flat=True)), {"LOT-001", "LOT-002"})
        self.assertEqual(rows.count(), 2)
        receive_for_work_order(self.wo, "qa")
        self.assertEqual(rows.count(), 2)

    def test_batch_dispatch_cannot_report_without_batch(self):
        from mes.services import WorkOrderService
        with self.assertRaisesRegex(ValueError, "请选择对应批次"):
            WorkOrderService.report_progress(self.wo.pk, qty=1, dispatch_id=self.dispatch.pk)
        self.wo.refresh_from_db()
        self.assertEqual(self.wo.finished_qty, 0)

    def test_report_rejects_batch_from_other_dispatch(self):
        from mes.services import WorkOrderService
        other = DispatchList.objects.create(dispatch_no="QA-QB-OTHER", work_order=self.wo,
            workshop=FLEXO, plan_qty=100)
        with self.assertRaisesRegex(ValueError, "不属于当前派工"):
            WorkOrderService.report_progress(self.wo.pk, qty=1, dispatch_id=other.pk,
                                            quality_batch_id=self.batch.pk)

    def test_batch_identity_may_continue_to_another_process(self):
        other = DispatchList.objects.create(dispatch_no="QA-QB-NEXT", work_order=self.wo,
            workshop=FLEXO, plan_qty=100)
        carried = create_batch(self.wo, other, "LOT-001", "100", "个")
        self.assertNotEqual(carried.pk, self.batch.pk)
        with self.assertRaisesRegex(ValueError, "已存在"):
            create_batch(self.wo, other, "LOT-001", "1", "个")

    def test_cannot_add_batch_after_unlinked_reports(self):
        from mes.models import ReportRecord
        other = DispatchList.objects.create(dispatch_no="QA-QB-LEGACY", work_order=self.wo,
            workshop=FLEXO, plan_qty=100)
        ReportRecord.objects.create(work_order=self.wo, dispatch=other, qty=1, good_qty=1)
        with self.assertRaisesRegex(ValueError, "未关联批次"):
            create_batch(self.wo, other, "NEW", 10, "个")

    def test_repeated_request_is_idempotent_but_conflicting_request_fails(self):
        first, created = record_event(self.batch, kind="inspect", quantity=20, good_qty=18, request_key="same")
        again, created_again = record_event(self.batch, kind="inspect", quantity=20, good_qty=18, request_key="same")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, again.pk)
        with self.assertRaisesRegex(ValueError, "请求标识"):
            record_event(self.batch, kind="inspect", quantity=21, good_qty=18, request_key="same")
        self.assertEqual(batch_totals(self.batch)["uninspected"], Decimal("80"))

    def test_invalid_amount_and_cross_batch_parent_are_rejected(self):
        for quantity in ("NaN", "-1", "1.234"):
            with self.assertRaises(ValueError):
                record_event(self.batch, kind="inspect", quantity=quantity, request_key="invalid")
        other_dispatch = DispatchList.objects.create(dispatch_no="QA-QB-D2", work_order=self.wo,
            workshop=FLEXO, plan_qty=10)
        other = create_batch(self.wo, other_dispatch, "LOT-002", "10", "个")
        first, _ = record_event(other, kind="inspect", quantity=10, good_qty=0, request_key="initial")
        with self.assertRaisesRegex(ValueError, "本批次"):
            record_event(self.batch, kind="scrap", quantity=1, parent=first, request_key="cross")
        self.assertEqual(self.batch.events.count(), 0)


class QualityBatchApiTests(WorldMixin, TestCase):
    def setUp(self):
        from common.tests import make_user
        from dashboard.roles import sync_roles
        sync_roles()
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100", with_dispatch=False)
        self.dispatch = DispatchList.objects.create(dispatch_no="QA-QB-API", work_order=self.wo,
            workshop=FLEXO, plan_qty=100)
        self.client.force_login(make_user("qa_qb_mgr", role="生产主管"))

    def test_batch_lifecycle_and_duplicate_event(self):
        import json
        base = "/api/v1/mes/quality-batches/"
        response = self.client.post(base, json.dumps({"work_order": self.wo.pk, "dispatch": self.dispatch.pk,
            "batch_no": "API-LOT", "quantity": "10", "unit": "个"}), content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content[:400])
        batch_id = response.json()["id"]
        url = f"{base}{batch_id}/events/"
        event = {"kind": "inspect", "quantity": "10", "good_qty": "8", "request_key": "abc", "remark": "印刷偏色"}
        first = self.client.post(url, json.dumps(event), content_type="application/json")
        self.assertEqual(first.status_code, 201, first.content[:400])
        duplicate = self.client.post(url, json.dumps(event), content_type="application/json")
        self.assertEqual(duplicate.status_code, 200)
        self.assertFalse(duplicate.json()["created"])
        self.assertEqual(first.json()["event"]["remark"], "印刷偏色")
        conflict = self.client.post(url, json.dumps({**event, "remark": "其他原因"}), content_type="application/json")
        self.assertEqual(conflict.status_code, 400)
        self.assertEqual(Decimal(str(duplicate.json()["batch"]["totals"]["pending_defect"])), Decimal("2"))
        parent = first.json()["event"]["id"]
        self.assertEqual(Decimal(str(first.json()["event"]["remaining_defect"])), Decimal("2"))
        listed = self.client.get(base + f"?dispatch={self.dispatch.pk}")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["count"], 1)
        self.assertEqual(listed.json()["results"][0]["events"][0]["remark"], "印刷偏色")
        self.assertEqual(Decimal(str(listed.json()["results"][0]["events"][0]["remaining_defect"])), Decimal("2"))
        scrap = self.client.post(url, json.dumps({"kind": "scrap", "parent": parent,
            "quantity": "3", "request_key": "scrap"}), content_type="application/json")
        self.assertEqual(scrap.status_code, 400)
        self.assertIn("超过", scrap.json()["detail"])

    def test_source_api_records_visible_upstream_only(self):
        from mdm.models import ProcessRoute
        from mes.models import ReportRecord
        route = ProcessRoute.objects.create(code="QA-SOURCE-API", name="来源接口", product=self.wo.product)
        first = route.steps.create(seq=1, name="印刷", workshop=FLEXO)
        last = route.steps.create(seq=2, name="制袋", workshop=FLEXO)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.dispatch.step = first
        self.dispatch.save(update_fields=["step"])
        target_dispatch = DispatchList.objects.create(dispatch_no="QA-SOURCE-API-LAST", work_order=self.wo,
            step=last, workshop=FLEXO, plan_qty=100)
        source = create_batch(self.wo, self.dispatch, "SOURCE", 100, "米")
        target = create_batch(self.wo, target_dispatch, "TARGET", 100, "个")
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.dispatch,
            quality_batch=source, qty=20, good_qty=20, unit="米")
        url = f"/api/v1/mes/quality-batches/{target.pk}/sources/"
        before = self.client.get(url).json()
        self.assertEqual(before["candidates"][0]["available"], "20")
        response = self.client.post(url, {"source": source.pk, "quantity": "12"}, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        after = self.client.get(url).json()
        self.assertEqual(after["links"][0]["unit"], "米")
        self.assertEqual(after["candidates"], [])
        duplicate = self.client.post(url, {"source": source.pk, "quantity": "1"}, content_type="application/json")
        self.assertEqual(duplicate.status_code, 400)
        self.assertIn("重复", duplicate.json()["detail"])
        trace = self.client.get(f"/api/v1/trace/work_order/{self.wo.wo_no}/")
        self.assertEqual(trace.status_code, 200)
        rows = next(s["items"] for s in trace.json()["stages"] if s["key"] == "batch_source")
        self.assertEqual((rows[0]["source_batch"], rows[0]["target_batch"], rows[0]["quantity"], rows[0]["unit"]),
                         ("SOURCE", "TARGET", 12, "米"))
        link_id = after["links"][0]["id"]
        revoke_url = url + f"{link_id}/revoke/"
        self.assertEqual(self.client.post(revoke_url, {"reason": ""}, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(revoke_url, {"reason": "录入错误"}, content_type="application/json").status_code, 200)
        reverted = self.client.get(url).json()
        self.assertTrue(reverted["links"][0]["revoked_at"])
        self.assertEqual(Decimal(reverted["candidates"][0]["available"]), Decimal("20"))
        self.assertEqual(self.client.post(url, {"source": source.pk, "quantity": "8"}, content_type="application/json").status_code, 201)
        active_link = self.client.get(url).json()["links"][-1]
        ReportRecord.objects.create(work_order=self.wo, dispatch=target_dispatch,
            quality_batch=target, qty=1, good_qty=1, unit="个")
        blocked = self.client.post(url + f"{active_link['id']}/revoke/", {"reason": "纠正"}, content_type="application/json")
        self.assertEqual(blocked.status_code, 400)
        self.assertIn("已有有效报工", blocked.json()["detail"])

    def test_source_api_cannot_link_hidden_workshop(self):
        from common.tests import BAG, make_user
        from mdm.models import ProcessRoute
        from mes.models import ReportRecord
        route = ProcessRoute.objects.create(code="QA-SOURCE-SCOPE", name="来源范围", product=self.wo.product)
        first = route.steps.create(seq=1, name="印刷", workshop=FLEXO)
        last = route.steps.create(seq=2, name="制袋", workshop=BAG)
        self.wo.route = route
        self.wo.save(update_fields=["route"])
        self.dispatch.step = first
        self.dispatch.save(update_fields=["step"])
        target_dispatch = DispatchList.objects.create(dispatch_no="QA-SOURCE-SCOPE-LAST", work_order=self.wo,
            step=last, workshop=BAG, plan_qty=100)
        source = create_batch(self.wo, self.dispatch, "PRIVATE", 100, "米")
        target = create_batch(self.wo, target_dispatch, "TARGET", 100, "个")
        ReportRecord.objects.create(work_order=self.wo, dispatch=self.dispatch,
            quality_batch=source, qty=10, good_qty=10, unit="米")
        self.client.force_login(make_user("qa_source_bag", role="车间主任", workshops=[BAG]))
        url = f"/api/v1/mes/quality-batches/{target.pk}/sources/"
        self.assertEqual(self.client.get(url).json()["candidates"], [])
        self.assertEqual(self.client.post(url, {"source": source.pk, "quantity": "1"},
                                          content_type="application/json").status_code, 404)

    def test_other_workshop_cannot_see_or_create_batch(self):
        from common.tests import BAG, make_user
        batch = create_batch(self.wo, self.dispatch, "SCOPED", "10", "个")
        other = make_user("qa_qb_other", role="车间主任", workshops=[BAG])
        self.client.force_login(other)
        base = "/api/v1/mes/quality-batches/"
        r = self.client.get(base)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertNotIn(batch.pk, [row["id"] for row in r.json()["results"]])
        self.assertEqual(self.client.get(f"{base}{batch.pk}/").status_code, 404)
        r = self.client.post(base, {"work_order": self.wo.pk, "dispatch": self.dispatch.pk,
            "batch_no": "OTHER", "quantity": "10", "unit": "个"}, content_type="application/json")
        self.assertIn(r.status_code, (403, 404))

    def test_machine_leader_can_select_own_batch_without_quality_access(self):
        from common.tests import BAG, make_user
        batch = create_batch(self.wo, self.dispatch, "REPORT-LOT", "10", "个")
        record_event(batch, kind="inspect", quantity=10, good_qty=9, request_key="i")
        leader = make_user("qa_batch_leader", role="机台长", workshops=[FLEXO])
        self.client.force_login(leader)
        response = self.client.get(f"/api/v1/mes/dispatches/{self.dispatch.pk}/report-batches/")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json(), [{"id": batch.pk, "batch_no": "REPORT-LOT", "unit": "个"}])
        self.assertEqual(self.client.get("/api/v1/mes/quality-batches/").status_code, 403)
        other = make_user("qa_batch_other_leader", role="机台长", workshops=[BAG])
        self.client.force_login(other)
        self.assertEqual(self.client.get(f"/api/v1/mes/dispatches/{self.dispatch.pk}/report-batches/").status_code, 404)

    def test_report_batch_list_does_not_allow_readonly_role(self):
        from common.tests import make_user
        self.client.force_login(make_user("qa_batch_sales", role="销售员"))
        self.assertEqual(self.client.get(f"/api/v1/mes/dispatches/{self.dispatch.pk}/report-batches/").status_code, 403)
