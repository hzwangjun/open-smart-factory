"""Dashboard 回归测试：trace 三入口 / 首页 KPI 口径一致性 / 越权防护。

本文件守的是本项目**历史上最大的漏洞**：
``dashboard_summary`` 与 ``dashboard_callback``（/admin/ 首页）曾经都是零过滤，
导致同一个账号在两处看到两套口径 —— 车间主任在列表页只看到本车间工单，
一进首页却看到全厂订单数、达成率，甚至列出别车间的客户名。

所以本文件的核心断言是**三方口径一致**：

    /api/v1/mes/work-orders/  列表页
    /api/v1/dashboard/summary  应用首页
    dashboard_callback        /admin/ 后台首页

三者对同一个用户必须给出同一组数字。

另外覆盖 trace（单据全生命周期追溯）的三个入口，以及越权防护：
车间主任查别车间单号必须 404，且**不得泄露该单据是否存在**。
"""

from decimal import Decimal

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import TestCase

from common.models import UserWorkshop
from common.tests import (BAG, FLEXO, WorldMixin, as_workshops, make_user,
                          make_work_order)
from dashboard.admin import badge_pending_orders, dashboard_callback
from mes.models import ReportRecord, WoStatus


def login_as(client, username, role, workshops=()):
    """建演示账号并登录。workshops 决定车间授权（空 = 未授权任何车间）。"""
    from dashboard.roles import sync_roles

    sync_roles()
    user = make_user(username, role=role)
    for ws in workshops:
        UserWorkshop.objects.create(user=user, workshop=ws)
    client.force_login(user)
    return user


# ============================================================
# 1. trace 三入口的返回结构
# ============================================================
class TraceStructureTests(WorldMixin, TestCase):
    """trace 返回结构必须稳定：{doc_type, doc_no, title, status, status_display,
    progress_pct, summary, stages[]}，前端才能无脑渲染时间轴。"""

    def setUp(self):
        login_as(self.client, "qa_trace_mgr", "生产主管")

    def _assert_envelope(self, body, doc_type, doc_no):
        for key in ("doc_type", "doc_no", "title", "status", "status_display",
                    "progress_pct", "summary", "stages"):
            self.assertIn(key, body, f"trace 响应缺少 {key}")
        self.assertEqual(body["doc_type"], doc_type)
        self.assertEqual(body["doc_no"], doc_no)
        self.assertIsInstance(body["summary"], dict)
        self.assertIsInstance(body["stages"], list)
        self.assertTrue(body["stages"], "stages 不应为空")
        for stage in body["stages"]:
            self.assertIn("key", stage)
            self.assertIn("title", stage)
            self.assertIn("items", stage)
            self.assertIsInstance(stage["items"], list)

    def test_trace_includes_batch_quality_balances(self):
        from mes.quality_batches import create_batch, record_event
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        dispatch = wo.dispatches.first()
        dispatch.plan_qty = 50
        dispatch.save(update_fields=["plan_qty"])
        batch = create_batch(wo, dispatch, "TRACE-LOT", 10, "个")
        first, _ = record_event(batch, kind="inspect", quantity=10, good_qty=7, request_key="i", remark="偏色")
        record_event(batch, kind="scrap", quantity=1, parent=first, request_key="s", remark="破损")
        for kind, no in (("work_order", wo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{no}/")
            self.assertEqual(response.status_code, 200)
            items = next(s["items"] for s in response.json()["stages"] if s["key"] == "batch_qc")
            row = next(item for item in items if item["batch_no"] == "TRACE-LOT")
            self.assertEqual((row["good"], row["pending_defect"], row["scrapped"]), (7, 2, 1))
            events = [item for item in next(s["items"] for s in response.json()["stages"] if s["key"] == "batch_qc_event") if item["batch_no"] == "TRACE-LOT"]
            self.assertEqual([x["remark"] for x in events], ["偏色", "破损"])
            self.assertEqual(events[1]["source_no"], events[0]["record_no"])
            self.assertIsNone(events[1]["good_qty"])

    def test_trace_timestamps_use_configured_local_timezone(self):
        from datetime import datetime, timezone as utc_timezone
        from django.test import override_settings
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        movement = StockMovement.objects.create(movement_no="TRACE-LOCAL-TIME", mtype="inbound",
            material_code="QA-TIME", location=self.loc_finished, quantity=1,
            ref_type="work_order", ref_no=wo.wo_no)
        StockMovement.objects.filter(pk=movement.pk).update(created_at=datetime(2026, 11, 6, 8, 47, tzinfo=utc_timezone.utc))
        with override_settings(TIME_ZONE="Asia/Shanghai"):
            response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200)
        rows = next(s["items"] for s in response.json()["stages"] if s["key"] == "stock_in")
        self.assertEqual(rows[0]["created_at"], "2026-11-06 16:47:00")

    def test_trace_classifies_mixed_work_order_and_sales_movements(self):
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        for no, mtype, ref_type, ref_no in (
            ("TRACE-WO-IN", "inbound", "work_order", wo.wo_no),
            ("TRACE-WO-OUT", "outbound", "work_order", wo.wo_no),
            ("TRACE-SO-OUT", "outbound", "sales_order", self.order_flexo.order_no),
            ("TRACE-SO-IN", "inbound", "sales_order", self.order_flexo.order_no),
        ):
            StockMovement.objects.create(movement_no=no, mtype=mtype, material_code=no,
                location=self.loc_flexo, quantity=1, unit="kg", workshop=FLEXO,
                ref_type=ref_type, ref_no=ref_no)
        for kind, number in (("work_order", wo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200)
            stages = {s["key"]: s["items"] for s in response.json()["stages"]}
            self.assertEqual([r["movement_no"] for r in stages["stock_in"]], ["TRACE-WO-IN"])
            self.assertEqual([r["movement_no"] for r in stages["ship"]], ["TRACE-SO-OUT"])
            self.assertEqual([r["movement_no"] for r in stages["material_issue"]], ["TRACE-WO-OUT"])

    def test_finished_receipt_includes_terminal_dispatch_not_intermediate(self):
        from mdm.models import ProcessRoute
        from mes.models import DispatchList
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty='50', with_dispatch=False)
        route = ProcessRoute.objects.get(code='QA-R-01')
        first = route.steps.create(seq=10, name='前工序', workshop=FLEXO)
        last = route.steps.create(seq=20, name='末工序', workshop=FLEXO)
        wo.route = route
        wo.good_qty = 2
        wo.save(update_fields=['route', 'good_qty'])
        for no, step in [('TRACE-INTERMEDIATE', first), ('TRACE-FINISHED', last)]:
            dispatch = DispatchList.objects.create(dispatch_no=no, work_order=wo, workshop=FLEXO, step=step, plan_qty=50)
            StockMovement.objects.create(movement_no=no, mtype='inbound', material_code=no,
                location=self.loc_flexo, quantity=1, unit='kg', workshop=FLEXO,
                ref_type='dispatch_step', ref_no=dispatch.dispatch_no)
        for kind, number in [('work_order', wo.wo_no), ('sales_order', self.order_flexo.order_no)]:
            response = self.client.get(f'/api/v1/trace/{kind}/{number}/')
            self.assertEqual(response.status_code, 200)
            rows = next(s['items'] for s in response.json()['stages'] if s['key'] == 'stock_in')
            self.assertEqual([r['movement_no'] for r in rows], ['TRACE-FINISHED'])
            work_orders = next(s['items'] for s in response.json()['stages'] if s['key'] == 'work_order')
            self.assertTrue(next(row for row in work_orders if row['doc_no'] == wo.wo_no)['received'])
            self.assertEqual(next(row for row in work_orders if row['doc_no'] == wo.wo_no)['receipt_status'], 'partial')

    def test_batch_trace_respects_dispatch_workshop(self):
        from mes.models import DispatchList
        from mes.quality_batches import create_batch, record_event
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        own = wo.dispatches.first()
        own.plan_qty = 50
        own.save(update_fields=["plan_qty"])
        other = DispatchList.objects.create(dispatch_no="QA-TRACE-BAG", work_order=wo,
                                             workshop=BAG, plan_qty=50)
        own_batch = create_batch(wo, own, "OWN", 10, "个")
        other_batch = create_batch(wo, other, "OTHER", 10, "个")
        record_event(own_batch, kind="inspect", quantity=1, good_qty=0, request_key="own", remark="可见")
        record_event(other_batch, kind="inspect", quantity=1, good_qty=0, request_key="other", remark="不可见")
        login_as(self.client, "qa_trace_batch_dir", "车间主任", workshops=[FLEXO])
        response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200)
        rows = next(s["items"] for s in response.json()["stages"] if s["key"] == "batch_qc")
        self.assertEqual([row["batch_no"] for row in rows], ["OWN"])
        events = next(s["items"] for s in response.json()["stages"] if s["key"] == "batch_qc_event")
        self.assertEqual([row["remark"] for row in events], ["可见"])

    def test_trace_sales_order_structure(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        ReportRecord.objects.create(work_order=wo, qty=Decimal("20"),
                                    good_qty=Decimal("20"))
        r = self.client.get(
            f"/api/v1/trace/sales_order/{self.order_flexo.order_no}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self._assert_envelope(body, "sales_order", self.order_flexo.order_no)

        keys = [s["key"] for s in body["stages"]]
        for expect in ("order", "work_order", "report", "qc",
                       "stock_in", "ship"):
            self.assertIn(expect, keys)
        self.assertEqual(body["summary"]["客户"], self.order_flexo.customer.name)
        self.assertEqual(body["summary"]["订单数量"], 100.0)
        wo_stage = next(s for s in body["stages"]
                        if s["key"] == "work_order")
        self.assertEqual(wo_stage["items"][0]["doc_no"], wo.wo_no)

    def test_trace_work_order_structure(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        # summary 里的"良品"取自工单自身 good_qty（不是报工流水），
        # 所以要让工单真的报过工，光建 ReportRecord 不够。
        wo.report(10, operator="zhuguan")
        ReportRecord.objects.create(work_order=wo, qty=Decimal("10"),
                                    good_qty=Decimal("10"))
        wo.refresh_from_db()
        r = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self._assert_envelope(body, "work_order", wo.wo_no)
        keys = [s["key"] for s in body["stages"]]
        for expect in ("sales_order", "work_order", "report", "qc",
                       "stock_in", "ship"):
            self.assertIn(expect, keys)
        self.assertEqual(body["summary"]["计划数量"], 50.0)
        self.assertEqual(body["summary"]["良品"], 10.0)

    def test_trace_uses_frozen_route_not_current_route(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        wo.route_snapshot = {"code": "ROUTE-OLD", "steps": [{"id": 1, "seq": 1, "name": "原印刷", "workshop": FLEXO, "work_center": "旧机台", "std_hours": "1.5", "qc_required": True}]}
        wo.save(update_fields=["route_snapshot"])
        response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        body = response.json()
        stage = next(x for x in body["stages"] if x["key"] == "route_step")
        self.assertEqual(body["summary"]["工艺路线"], "ROUTE-OLD")
        self.assertEqual(stage["title"], "派工时工艺")
        self.assertEqual(stage["items"][0]["name"], "原印刷")
        self.assertEqual(stage["items"][0]["std_hours"], 1.5)

    def test_trace_shows_actual_issue_batch_not_unrelated_movements(self):
        from mds.models import MaterialIssue
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        issue = MaterialIssue.objects.create(issue_no="TRACE-ISSUE", dispatch_no="TRACE-D", work_order_no=wo.wo_no)
        StockMovement.objects.create(movement_no="TRACE-OUT", mtype="outbound", material_code="MAT-TRACE", batch_no="BATCH-001", location=self.loc_flexo, quantity=3, unit="kg", workshop=FLEXO, ref_type="material_issue", ref_no=issue.issue_no)
        StockMovement.objects.create(movement_no="TRACE-OTHER", mtype="outbound", material_code="OTHER", location=self.loc_flexo, quantity=1, unit="kg", workshop=FLEXO, ref_type="material_issue", ref_no="OTHER-ISSUE")
        response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        stage = next(x for x in response.json()["stages"] if x["key"] == "material_issue")
        self.assertEqual([x["movement_no"] for x in stage["items"]], ["TRACE-OUT"])
        self.assertEqual(stage["items"][0]["batch_no"], "BATCH-001")
        self.assertEqual(stage["items"][0]["unit"], "kg")
        self.assertEqual(stage["items"][0]["unit_display"], "千克")

    def test_trace_output_documents_distinguish_receipt_and_putaway(self):
        from mes.models import DispatchList
        from wms.models import InboundOrder, InboundOrderLine
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        dispatch = DispatchList.objects.create(dispatch_no="TRACE-OUTPUT-D", work_order=wo, workshop=FLEXO, plan_qty=50)
        order = InboundOrder.objects.create(order_no="TRACE-OUTPUT-I", biz_type="production", source_no=dispatch.dispatch_no, warehouse=self.wh_flexo, status="confirmed")
        InboundOrderLine.objects.create(order=order, material_code="OUTPUT", batch_no="BATCH-01", plan_qty=10, received_qty=5, putaway_qty=2, unit="kg")
        response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        row = next(x for x in response.json()["stages"] if x["key"] == "step_output")["items"][0]
        self.assertEqual((row["plan_qty"], row["received_qty"], row["putaway_qty"]), (10, 5, 2))
        self.assertEqual(row["batch_no"], "BATCH-01")
        self.assertIsNone(row["moved_qty"])

    def test_direct_work_order_receipt_trace_respects_dispatch_scope(self):
        from mes.models import DispatchList, ProductionReceiptClaim, ProductionReceiptRequest
        from wms.models import InboundOrder, InboundOrderLine

        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        own = DispatchList.objects.create(dispatch_no="TRACE-DIRECT-OWN", work_order=wo, workshop=FLEXO, plan_qty=10)
        other = DispatchList.objects.create(dispatch_no="TRACE-DIRECT-OTHER", work_order=wo, workshop=BAG, plan_qty=10)
        order = InboundOrder.objects.create(order_no="TRACE-DIRECT-IN", biz_type="production",
            source_no=wo.wo_no, warehouse=self.wh_raw, status="confirmed")
        ProductionReceiptRequest.objects.create(request_key="trace-direct", work_order=wo, inbound_order=order)
        for dispatch, code in ((own, "TRACE-OWN"), (other, "TRACE-OTHER")):
            line = InboundOrderLine.objects.create(order=order, material_code=code, plan_qty=5, unit="kg")
            ProductionReceiptClaim.objects.create(work_order=wo, dispatch=dispatch, inbound_line=line)

        for kind, number in (("work_order", wo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200)
            rows = next(s['items'] for s in response.json()['stages'] if s['key'] == 'step_output')
            self.assertEqual({r['material_code'] for r in rows if r['order_no'] == order.order_no},
                             {'TRACE-OWN', 'TRACE-OTHER'})

        login_as(self.client, "qa_direct_trace_scope", "车间主任", [FLEXO])
        for kind, number in (("work_order", wo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200)
            rows = next(s['items'] for s in response.json()['stages'] if s['key'] == 'step_output')
            self.assertEqual([r['material_code'] for r in rows if r['order_no'] == order.order_no], ['TRACE-OWN'])

    def test_trace_transfer_output_shows_actual_quantity(self):
        from mes.models import DispatchList
        from wms.models import TransferOrder, TransferOrderLine
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        dispatch = DispatchList.objects.create(dispatch_no="TRACE-XFER-D", work_order=wo, workshop=FLEXO, plan_qty=50)
        order = TransferOrder.objects.create(order_no="TRACE-XFER", source_no=dispatch.dispatch_no, from_warehouse=self.wh_flexo, to_warehouse=self.wh_finished, status="confirmed")
        TransferOrderLine.objects.create(order=order, material_code="OUTPUT", batch_no="LOT-2", plan_qty=10, moved_qty=4, unit="kg", from_location=self.loc_flexo, to_location=self.loc_finished)
        response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        row = next(x for x in response.json()["stages"] if x["key"] == "step_output")["items"][0]
        self.assertEqual((row["kind"], row["plan_qty"], row["moved_qty"]), ("工序转库", 10, 4))
        self.assertIsNone(row["received_qty"])
        self.assertEqual(row["batch_no"], "LOT-2")

    def test_sales_trace_includes_visible_work_order_issues(self):
        from mds.models import MaterialIssue
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        issue = MaterialIssue.objects.create(issue_no="TRACE-SALE-I", dispatch_no="TRACE-SALE-D", work_order_no=wo.wo_no)
        StockMovement.objects.create(movement_no="TRACE-SALE-M", mtype="outbound", material_code="RAW", batch_no="LOT-S", location=self.loc_flexo, quantity=2, unit="kg", workshop=FLEXO, ref_type="material_issue", ref_no=issue.issue_no)
        response = self.client.get(f"/api/v1/trace/sales_order/{self.order_flexo.order_no}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        rows = next(x for x in response.json()["stages"] if x["key"] == "material_issue")["items"]
        self.assertEqual([(r["wo_no"], r["batch_no"]) for r in rows], [(wo.wo_no, "LOT-S")])

    def test_work_order_level_material_dispatch_is_traceable(self):
        from mds.models import MaterialDispatch
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        md = MaterialDispatch.objects.create(dispatch_no="TRACE-WO-MD", biz_type="issue",
            direction="out", source_type="work_order", source_no=wo.wo_no,
            warehouse=self.wh_flexo, workshop=FLEXO, material_code="RAW-WO", qty=2, unit="kg")
        StockMovement.objects.create(movement_no="TRACE-WO-OUT", mtype="outbound", material_code="RAW-WO",
            batch_no="LOT-WO", location=self.loc_flexo, quantity=2, unit="kg", workshop=FLEXO,
            ref_type="material_dispatch", ref_no=md.dispatch_no)
        for kind, no in (("work_order", wo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{no}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            rows = next(stage for stage in response.json()["stages"] if stage["key"] == "material_issue")["items"]
            self.assertIn(("TRACE-WO-OUT", "LOT-WO"), [(r["movement_no"], r["batch_no"]) for r in rows])

    def test_return_trace_includes_only_real_inbound_movements(self):
        from mds.models import MaterialDispatch
        from mes.models import DispatchList
        from wms.models import StockMovement
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        dispatch = DispatchList.objects.create(dispatch_no="TRACE-RETURN-D", work_order=wo, workshop=FLEXO, plan_qty=50)
        for no, source_type, source in (("TRACE-RET-W", "work_order", wo.wo_no),
                                         ("TRACE-RET-D", "dispatch", dispatch.dispatch_no)):
            md = MaterialDispatch.objects.create(dispatch_no=no, biz_type="return", direction="in", source_type=source_type,
                source_no=source, warehouse=self.wh_flexo, workshop=FLEXO, material_code="RAW-RET", qty=3, unit="kg")
            StockMovement.objects.create(movement_no=no + "-MV", mtype="inbound", material_code="RAW-RET",
                batch_no="LOT-RETURN", location=self.loc_flexo, quantity=2, unit="kg", workshop=FLEXO,
                ref_type="material_dispatch", ref_no=md.dispatch_no)
        MaterialDispatch.objects.create(dispatch_no="TRACE-RET-PENDING", biz_type="return", direction="in",
            source_type="work_order", source_no=wo.wo_no, warehouse=self.wh_flexo,
            workshop=FLEXO, material_code="RAW-RET", qty=3, unit="kg")
        for kind, no in (("work_order", wo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{no}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            rows = next(stage for stage in response.json()["stages"] if stage["key"] == "material_return")["items"]
            self.assertEqual({r["movement_no"] for r in rows}, {"TRACE-RET-W-MV", "TRACE-RET-D-MV"})
            self.assertTrue(all(r["batch_no"] == "LOT-RETURN" and r["quantity"] == 2 for r in rows))

    def test_sales_trace_batch_query_count_does_not_grow_per_work_order(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from dashboard.trace import _sales_order_work_order_trace
        from mes.models import DispatchList
        from wms.models import InboundOrder, InboundOrderLine
        work_orders = []
        for n in range(3):
            wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10", wo_no=f"TRACE-BULK-{n}")
            dispatch = DispatchList.objects.create(dispatch_no=f"TRACE-BULK-D-{n}", work_order=wo, workshop=FLEXO, plan_qty=10)
            order = InboundOrder.objects.create(order_no=f"TRACE-BULK-I-{n}", biz_type="production", source_no=dispatch.dispatch_no, warehouse=self.wh_flexo, status="confirmed")
            InboundOrderLine.objects.create(order=order, material_code="OUTPUT", plan_qty=10, unit="kg")
            work_orders.append(wo)
        with CaptureQueriesContext(connection) as one:
            _sales_order_work_order_trace(work_orders[:1])
        with CaptureQueriesContext(connection) as three:
            _, outputs = _sales_order_work_order_trace(work_orders)
        self.assertEqual(len(outputs), 3)
        self.assertLessEqual(len(three), len(one), "工单增加时不应逐单增加查询")

    def test_trace_marks_reversed_report_with_unit(self):
        from django.utils import timezone
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        ReportRecord.objects.create(work_order=wo, qty=10, unit="kg", reversed_at=timezone.now(), reverse_reason="报工录错")
        response = self.client.get(f"/api/v1/trace/work_order/{wo.wo_no}/")
        self.assertEqual(response.status_code, 200, response.content[:300])
        row = next(x for x in response.json()["stages"] if x["key"] == "report")["items"][0]
        self.assertEqual((row["qty"], row["unit"], row["status_display"], row["reverse_reason"]), (10, "千克", "已冲销", "报工录错"))

    def test_trace_product_structure(self):
        r = self.client.get(f"/api/v1/trace/product/{self.p_flexo.code}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self._assert_envelope(body, "product", self.p_flexo.code)
        keys = [s["key"] for s in body["stages"]]
        for expect in ("bom", "inventory", "movement", "order"):
            self.assertIn(expect, keys)

    def test_trace_requires_login(self):
        self.client.logout()
        r = self.client.get(
            f"/api/v1/trace/sales_order/{self.order_flexo.order_no}/")
        self.assertIn(r.status_code, (401, 403))

    def test_trace_rejects_unknown_doc_type(self):
        r = self.client.get(f"/api/v1/trace/bogus/{self.p_flexo.code}/")
        self.assertEqual(r.status_code, 400)
        self.assertIn("不支持的单据类型", str(r.json()))

    def test_trace_unknown_doc_returns_404(self):
        for doc_type in ("sales_order", "work_order", "product"):
            r = self.client.get(f"/api/v1/trace/{doc_type}/NOPE-NOT-EXIST/")
            self.assertEqual(r.status_code, 404, doc_type)

    def test_trace_empty_stages_are_lists_not_null(self):
        """空阶段必须是 []（前端直接 .map 会崩在 null 上）。"""
        r = self.client.get(
            f"/api/v1/trace/sales_order/{self.order_shared.order_no}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        for stage in r.json()["stages"]:
            self.assertIsInstance(stage["items"], list)


# ============================================================
# 2. trace 越权防护（本文件最重要的一节）
# ============================================================
class TraceScopeTests(WorldMixin, TestCase):
    """车间主任查别车间单号必须 404，且响应体不得泄露单据是否存在。"""

    def setUp(self):
        self.wo_flexo = make_work_order(self.order_flexo, FLEXO, plan_qty="50")
        self.wo_bag = make_work_order(self.order_bag, BAG, plan_qty="50")

    def test_trace_filters_other_workshop_output_and_movements(self):
        from mes.models import DispatchList
        from wms.models import InboundOrder, InboundOrderLine, StockMovement
        dispatch = DispatchList.objects.create(dispatch_no="TRACE-SCOPE-D", work_order=self.wo_flexo, workshop=FLEXO, plan_qty=10)
        for suffix, warehouse, location, workshop in [("OWN", self.wh_flexo, self.loc_flexo, FLEXO), ("OTHER", self.wh_bag, self.loc_bag, BAG)]:
            order = InboundOrder.objects.create(order_no=f"TRACE-SCOPE-{suffix}", biz_type="production", source_no=dispatch.dispatch_no, warehouse=warehouse, status="confirmed")
            InboundOrderLine.objects.create(order=order, material_code=suffix, plan_qty=1, unit="kg")
            StockMovement.objects.create(movement_no=f"TRACE-SCOPE-{suffix}", mtype="outbound", material_code=suffix, location=location, quantity=1, unit="kg", workshop=workshop, ref_type="dispatch_step", ref_no=dispatch.dispatch_no)
        login_as(self.client, "qa_trace_scope_details", "车间主任", [FLEXO])
        for kind, number in [("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)]:
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            stages = {stage["key"]: stage["items"] for stage in response.json()["stages"]}
            self.assertEqual([r["material_code"] for r in stages["material_issue"]], ["OWN"])
            self.assertEqual([r["material_code"] for r in stages["step_output"]], ["OWN"])

    def test_work_order_received_indicator_respects_scope(self):
        from wms.models import StockMovement
        StockMovement.objects.create(movement_no="TRACE-HIDDEN-IN", mtype="inbound", material_code="HIDDEN", location=self.loc_bag, quantity=1, unit="kg", workshop=BAG, ref_type="work_order", ref_no=self.wo_flexo.wo_no)
        login_as(self.client, "qa_trace_received_scope", "车间主任", [FLEXO])
        for kind, number in [("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)]:
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            items = next(stage["items"] for stage in response.json()["stages"] if stage["key"] == "work_order")
            self.assertIsNone(next(row for row in items if row["doc_no"] == self.wo_flexo.wo_no)["received"])

    def test_trace_hides_machine_from_other_workshop_on_shared_work_order(self):
        from mes.models import DispatchList
        DispatchList.objects.create(dispatch_no="TRACE-MACHINE-OTHER", work_order=self.wo_flexo, workshop=BAG, machine=self.m_bag, plan_qty=10)
        login_as(self.client, "qa_trace_machine_scope", "车间主任", [FLEXO])
        for kind, number in [("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)]:
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            self.assertNotIn(self.m_bag.name, response.content.decode())

    def test_trace_hides_other_workshop_dispatch_reports_and_qc(self):
        from mes.models import DispatchList, QualityRecord
        own = DispatchList.objects.create(dispatch_no="TRACE-QC-OWN", work_order=self.wo_flexo, workshop=FLEXO, plan_qty=10)
        other = DispatchList.objects.create(dispatch_no="TRACE-QC-OTHER", work_order=self.wo_flexo, workshop=BAG, plan_qty=10)
        for dispatch, name in [(own, "OWN-REPORT"), (other, "OTHER-REPORT")]:
            ReportRecord.objects.create(work_order=self.wo_flexo, dispatch=dispatch, qty=1, step_name=name)
            QualityRecord.objects.create(work_order=self.wo_flexo, dispatch=dispatch, qc_type="ipqc", result="pass", inspector=name)
        ReportRecord.objects.create(work_order=self.wo_flexo, qty=1, step_name="ORDER-REPORT")
        login_as(self.client, "qa_trace_record_scope", "车间主任", [FLEXO])
        for kind, number in [("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)]:
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            text = response.content.decode()
            self.assertIn("OWN-REPORT", text)
            self.assertIn("ORDER-REPORT", text)
            self.assertNotIn("OTHER-REPORT", text)

    def test_shared_warehouse_does_not_expose_other_workshop_dispatch(self):
        from mes.models import DispatchList
        from mds.models import MaterialIssue
        from wms.models import InboundOrder, InboundOrderLine, StockMovement
        other = DispatchList.objects.create(dispatch_no="TRACE-SHARED-OTHER", work_order=self.wo_flexo, workshop=BAG, plan_qty=10)
        issue = MaterialIssue.objects.create(issue_no="TRACE-SHARED-I", work_order_no=self.wo_flexo.wo_no, dispatch_no=other.dispatch_no)
        StockMovement.objects.create(movement_no="TRACE-SHARED-M", mtype="outbound", material_code="SECRET-SHARED", location=self.loc_raw, quantity=1, unit="kg", workshop="", ref_type="material_issue", ref_no=issue.issue_no)
        order = InboundOrder.objects.create(order_no="TRACE-SHARED-O", biz_type="production", source_no=other.dispatch_no, warehouse=self.wh_raw, status="confirmed")
        InboundOrderLine.objects.create(order=order, material_code="SECRET-OUTPUT", plan_qty=1, unit="kg")
        login_as(self.client, "qa_trace_shared_scope", "车间主任", [FLEXO])
        for kind, number in [("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)]:
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            self.assertNotIn("SECRET-SHARED", response.content.decode())
            self.assertNotIn("SECRET-OUTPUT", response.content.decode())

    def test_finished_receipt_hides_other_workshop_in_shared_warehouse(self):
        from mes.models import DispatchList
        from wms.models import StockMovement
        other = DispatchList.objects.create(dispatch_no='TRACE-RECEIPT-OTHER', work_order=self.wo_flexo, workshop=BAG, plan_qty=10)
        StockMovement.objects.create(movement_no='TRACE-RECEIPT-SECRET', mtype='inbound', material_code='SECRET-RECEIPT',
            location=self.loc_raw, quantity=1, unit='kg', workshop='', ref_type='dispatch_step', ref_no=other.dispatch_no)
        login_as(self.client, 'qa_trace_receipt_scope', '车间主任', [FLEXO])
        for kind, number in [('work_order', self.wo_flexo.wo_no), ('sales_order', self.order_flexo.order_no)]:
            response = self.client.get(f'/api/v1/trace/{kind}/{number}/')
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('SECRET-RECEIPT', response.content.decode())

    def test_work_order_level_issue_does_not_expose_other_workshop(self):
        from mds.models import MaterialDispatch
        from wms.models import StockMovement
        md = MaterialDispatch.objects.create(dispatch_no="TRACE-SCOPE-WO-MD", biz_type="issue",
            direction="out", source_type="work_order", source_no=self.wo_flexo.wo_no,
            warehouse=self.wh_flexo, workshop=BAG, material_code="OTHER-PRIVATE", qty=2, unit="kg")
        StockMovement.objects.create(movement_no="TRACE-SCOPE-WO-MV", mtype="outbound",
            material_code="OTHER-PRIVATE", location=self.loc_flexo, quantity=2, unit="kg", workshop=FLEXO,
            ref_type="material_dispatch", ref_no=md.dispatch_no)
        login_as(self.client, "qa_trace_issue_scope", "车间主任", [FLEXO])
        for kind, no in (("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{no}/")
            self.assertEqual(response.status_code, 200, response.content[:300])
            self.assertNotIn("OTHER-PRIVATE", response.content.decode())

    def test_direct_work_order_issue_requires_attributed_workshop(self):
        from wms.models import StockMovement
        for suffix, workshop in (("OWN", FLEXO), ("OTHER", BAG), ("UNKNOWN", "")):
            StockMovement.objects.create(movement_no="TRACE-DIRECT-" + suffix, mtype="outbound",
                material_code="MAT-" + suffix, location=self.loc_raw, quantity=1, unit="kg",
                workshop=workshop, ref_type="work_order", ref_no=self.wo_flexo.wo_no)
        login_as(self.client, "qa_trace_direct_scope", "车间主任", [FLEXO])
        for kind, number in (("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)):
            response = self.client.get(f"/api/v1/trace/{kind}/{number}/")
            self.assertEqual(response.status_code, 200)
            rows = next(s["items"] for s in response.json()["stages"] if s["key"] == "material_issue")
            self.assertEqual([row["material_code"] for row in rows], ["MAT-OWN"])
            self.assertNotIn("MAT-OTHER", response.content.decode())
            self.assertNotIn("MAT-UNKNOWN", response.content.decode())
        login_as(self.client, "qa_trace_direct_all", "生产主管")
        response = self.client.get(f"/api/v1/trace/work_order/{self.wo_flexo.wo_no}/")
        rows = next(s["items"] for s in response.json()["stages"] if s["key"] == "material_issue")
        self.assertEqual({row["material_code"] for row in rows}, {"MAT-OWN", "MAT-OTHER", "MAT-UNKNOWN"})

    def test_return_trace_excludes_other_workshop_dispatch(self):
        from mds.models import MaterialDispatch
        from wms.models import StockMovement
        md = MaterialDispatch.objects.create(dispatch_no="TRACE-RET-HIDDEN", biz_type="return",
            direction="in", source_type="work_order", source_no=self.wo_flexo.wo_no,
            warehouse=self.wh_flexo, workshop=BAG, material_code="SECRET-RETURN", qty=2, unit="kg")
        StockMovement.objects.create(movement_no="TRACE-RET-HIDDEN-M", mtype="inbound",
            material_code="SECRET-RETURN", location=self.loc_flexo, quantity=2, unit="kg", workshop=FLEXO,
            ref_type="material_dispatch", ref_no=md.dispatch_no)
        login_as(self.client, "qa_trace_return_scope", "车间主任", [FLEXO])
        for kind, no in (("work_order", self.wo_flexo.wo_no), ("sales_order", self.order_flexo.order_no)):
            r = self.client.get(f"/api/v1/trace/{kind}/{no}/")
            self.assertEqual(r.status_code, 200, r.content[:300])
            self.assertNotIn("SECRET-RETURN", r.content.decode())

    def test_flexo_user_cannot_trace_bag_order(self):
        login_as(self.client, "qa_trace_dir", "车间主任", [FLEXO])
        r = self.client.get(
            f"/api/v1/trace/sales_order/{self.order_bag.order_no}/")
        self.assertEqual(r.status_code, 404,
                         f"车间主任查别车间订单应 404，实际 {r.status_code}")

    def test_flexo_user_cannot_trace_bag_workorder(self):
        login_as(self.client, "qa_trace_dir2", "车间主任", [FLEXO])
        r = self.client.get(f"/api/v1/trace/work_order/{self.wo_bag.wo_no}/")
        self.assertEqual(r.status_code, 404, r.content[:300])

    def test_flexo_user_cannot_trace_bag_product(self):
        login_as(self.client, "qa_trace_dir3", "车间主任", [FLEXO])
        r = self.client.get(f"/api/v1/trace/product/{self.p_bag.code}/")
        self.assertEqual(r.status_code, 404, r.content[:300])

    def test_outsider_and_nonexistent_are_indistinguishable(self):
        """关键安全属性：别车间的真实单号 vs 完全不存在的单号，
        对外必须表现一致 —— 否则就泄露了"这个单号在别的车间存在"。

        注意 detail 里会回显用户自己输入的单号，那是用户自己知道的，
        不构成信息泄露；真正要保证的是：**除回显外没有任何差异**
        （状态码相同、提示模板相同、不出现"无权限"这类承认存在的措辞）。
        """
        login_as(self.client, "qa_trace_dir4", "车间主任", [FLEXO])

        r_real = self.client.get(
            f"/api/v1/trace/sales_order/{self.order_bag.order_no}/")
        r_fake = self.client.get(
            "/api/v1/trace/sales_order/QA-SO-DOES-NOT-EXIST-9999/")

        self.assertEqual(r_real.status_code, r_fake.status_code)
        self.assertEqual(r_real.status_code, 404)

        real_msg = r_real.json()["detail"].replace(self.order_bag.order_no, "<NO>")
        fake_msg = r_fake.json()["detail"].replace(
            "QA-SO-DOES-NOT-EXIST-9999", "<NO>")
        self.assertEqual(real_msg, fake_msg,
                         "越权与不存在的提示不同 -> 泄露了单据存在性")
        # 提示语也不应出现"无权限"字样（那等于承认单据存在）
        for body in (r_real.json(), r_fake.json()):
            text = str(body)
            self.assertNotIn("权限", text)
            self.assertNotIn("无权", text)

    def test_flexo_user_can_trace_own_data(self):
        login_as(self.client, "qa_trace_dir5", "车间主任", [FLEXO])
        r = self.client.get(
            f"/api/v1/trace/sales_order/{self.order_flexo.order_no}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        r2 = self.client.get(f"/api/v1/trace/work_order/{self.wo_flexo.wo_no}/")
        self.assertEqual(r2.status_code, 200, r2.content[:300])

    def test_management_can_trace_everything(self):
        login_as(self.client, "qa_trace_mgr2", "生产主管")
        for doc_type, no in (("sales_order", self.order_bag.order_no),
                             ("work_order", self.wo_bag.wo_no),
                             ("product", self.p_bag.code)):
            r = self.client.get(f"/api/v1/trace/{doc_type}/{no}/")
            self.assertEqual(r.status_code, 200, f"{doc_type}: {r.content[:200]}")


# ============================================================
# 3. 首页 dashboard_summary 的车间过滤
# ============================================================
class DashboardSummaryScopeTests(WorldMixin, TestCase):
    def setUp(self):
        self.wo_flexo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100", status=WoStatus.RUNNING)
        self.wo_bag = make_work_order(
            self.order_bag, BAG, plan_qty="200", status=WoStatus.RUNNING)

    def test_flexo_user_summary_only_counts_own_workshop(self):
        login_as(self.client, "qa_sum_dir", "车间主任", [FLEXO])
        r = self.client.get("/api/v1/dashboard/summary")
        self.assertEqual(r.status_code, 200, r.content[:300])
        stats = r.json()["stats"]
        # 本车间 1 张工单、计划 100；不含 bag 的 200
        self.assertEqual(stats["total_workorders"], 1)
        self.assertEqual(stats["plan_qty"], 100.0)
        self.assertEqual(stats["total_orders"], 2,
                         "应含 flexo 订单 + workshop='' 的共用订单")

    def test_flexo_user_recent_lists_exclude_other_workshop(self):
        """最近单据带客户名，泄露影响最大，必须严格过滤。"""
        login_as(self.client, "qa_sum_dir2", "车间主任", [FLEXO])
        body = self.client.get("/api/v1/dashboard/summary").json()

        customers = {o["customer"] for o in body["recent_orders"]}
        self.assertIn(self.order_flexo.customer.name, customers)
        self.assertNotIn(self.order_bag.customer.name, customers,
                         "首页最近订单泄露了别车间客户名")

        wo_nos = {w["wo_no"] for w in body["recent_workorders"]}
        self.assertIn(self.wo_flexo.wo_no, wo_nos)
        self.assertNotIn(self.wo_bag.wo_no, wo_nos)

    def test_flexo_user_workshop_rates_exclude_other_workshop(self):
        login_as(self.client, "qa_sum_dir3", "车间主任", [FLEXO])
        body = self.client.get("/api/v1/dashboard/summary").json()
        codes = {w["workshop"] for w in body["workshop_rates"]}
        self.assertEqual(codes, {FLEXO},
                         "车间主任的首页图表出现了别车间达成率")

    def test_no_workshops_grant_summary_is_zero(self):
        """未授权任何车间 -> 全 0，而不是全厂数据。"""
        login_as(self.client, "qa_sum_noauth", "车间主任")
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        self.assertEqual(stats["total_workorders"], 0)
        self.assertEqual(stats["total_orders"], 0)
        self.assertEqual(stats["plan_qty"], 0.0)

    def test_management_summary_sees_all(self):
        login_as(self.client, "qa_sum_mgr", "生产主管")
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        self.assertEqual(stats["total_workorders"], 2)
        self.assertEqual(stats["plan_qty"], 300.0)
        self.assertEqual(stats["total_orders"], 3)


# ============================================================
# 4. 三方口径一致性（本项目历史最大漏洞的回归网）
# ============================================================
class KpiConsistencyTests(WorldMixin, TestCase):
    """列表页 / 应用首页 / 后台首页 三者对同一用户必须给出同一组数字。

    历史缺陷：dashboard_summary 与 dashboard_callback 都曾零过滤，
    车间主任在列表页看到 1 条、首页却看到全厂 3 条 —— 同一账号两套口径。
    """

    def setUp(self):
        self.wo_flexo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100", status=WoStatus.RUNNING)
        self.wo_bag = make_work_order(
            self.order_bag, BAG, plan_qty="200", status=WoStatus.RUNNING)

    def _admin_ctx(self, workshops=None):
        """直接调用 dashboard_callback，拿到它写进模板上下文的 KPI。

        dashboard_callback 只通过 common.scope.scoped() 读 ContextVar，
        不碰 request.user —— 车间可见性完全由 ContextVar 决定。
        所以这里必须像 WorkshopScopeMiddleware 那样先把 ContextVar 设好，
        否则会拿到 None（= 不限车间），测出来的就不是"车间主任视角"了。
        """
        from django.test import RequestFactory

        rf = RequestFactory()
        request = rf.get("/admin/")
        request.user = type("U", (), {"is_superuser": False,
                                      "is_authenticated": True,
                                      "is_staff": True})()
        with as_workshops(workshops):
            return dashboard_callback(request, {})

    def test_workshop_director_three_sources_agree(self):
        login_as(self.client, "qa_kpi_dir", "车间主任", [FLEXO])

        # ① 列表页
        lst = self.client.get("/api/v1/mes/work-orders/").json()
        list_count = lst["count"]

        # ② 应用首页
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]

        # ③ 后台首页（按车间主任视角设 ContextVar，与中间件行为一致）
        ctx = self._admin_ctx({FLEXO})
        admin_count = ctx["kpi_active_wos"]

        self.assertEqual(stats["running_workorders"], 1)
        self.assertEqual(list_count, 1,
                         "列表页应只看到本车间 1 张工单")
        self.assertEqual(admin_count, 1,
                         "/admin/ 首页 KPI 与列表页口径不一致")

    def test_dashboard_summary_matches_admin_callback_kpis(self):
        """两组 KPI 的**定义**必须一一对应且数值相同。

        dashboard_summary 用 total_workorders，admin 用 kpi_active_wos
        （排除 done），所以这里构造"全部未完工"的数据让两者可比。
        """
        login_as(self.client, "qa_kpi_dir2", "车间主任", [FLEXO])
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        ctx = self._admin_ctx({FLEXO})

        self.assertEqual(stats["total_workorders"], ctx["kpi_active_wos"])
        self.assertEqual(stats["total_machines"], ctx["kpi_total_machines"])
        self.assertEqual(stats["total_products"], ctx["kpi_total_products"])
        self.assertEqual(stats["pending_orders"], ctx["kpi_pending_orders"])
        self.assertEqual(stats["plan_qty"], ctx["kpi_plan_qty"])
        self.assertEqual(stats["achievement_rate"], ctx["kpi_workshop_rate"])

    def test_single_unit_rate_is_a_real_percentage(self):
        """单位唯一时**必须仍然给百分比** —— 防"把指标砍死"。

        给跨单位置空很容易顺手写成"永远不给"，那只是从一种错换成另一种错：
        车间日常绝大多数还是单单位（只用个 / 只用米），把它们也变成「—」，
        用户会得出"这系统什么都不敢说"的结论。
        这条同时锁住"两个入口同源"：接口与 /admin/ 首页必须给同一个数。
        """
        login_as(self.client, "qa_kpi_one", "车间主任", [FLEXO])
        self.wo_flexo.good_qty = Decimal("40")
        self.wo_flexo.save(update_fields=["good_qty"])

        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        ctx = self._admin_ctx({FLEXO})

        self.assertEqual(stats["achievement_rate_units"], 1,
                         "只有一种单位时不该被当成跨单位")
        self.assertEqual(stats["achievement_rate"], 40.0,
                         "计划 100 / 良品 40 的达成率应为 40.0%")
        self.assertEqual(ctx["kpi_workshop_rate"], 40.0,
                         "/admin/ 首页必须与接口同源（同一份 dashboard/metrics.py）")
        self.assertEqual(len(stats["achievement_by_unit"]), 1)

    def test_multi_unit_rate_is_none_on_both_entries(self):
        """跨单位时**两个入口都必须给 None**（前端显示「—」）。

        为什么两个入口一起断言：这条缺陷的形态就是"同一个指标两处各算一遍"。
        只盯接口的话，/admin/ 首页可以继续显示一个把 米/卷/万个 相加相除
        出来的百分数，而且没人会发现 —— 两处不一致时，恰恰是"看得少的那处"
        长期没人核对。
        """
        from mdm.models import Product
        from om.models import SalesOrder

        # 同车间（flexo）+ 另一种计量单位 → 车间主任的可见范围里就出现 2 种单位，
        # 这正是现场的真实情形（制布按米、制袋按个）。
        p_kg = Product.objects.create(
            code="QA-KG-01", name="QA 计重测试品", workshop=FLEXO,
            category="composite", unit="kg")
        so_kg = SalesOrder.objects.create(
            order_no="QA-SO-KG-0001", customer=self.order_flexo.customer,
            product=p_kg, total_qty=Decimal("100"), delivery_date="2030-01-01")
        make_work_order(so_kg, FLEXO, plan_qty="30", good_qty=Decimal("30"))

        login_as(self.client, "qa_kpi_multi", "车间主任", [FLEXO])
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        ctx = self._admin_ctx({FLEXO})

        self.assertEqual(stats["achievement_rate_units"], 2)
        self.assertIsNone(stats["achievement_rate"],
                          "跨单位不许给百分比：米和公斤相加没有业务含义")
        self.assertIsNone(ctx["kpi_workshop_rate"],
                          "/admin/ 首页也必须置空，否则两处口径又分家")

        # 明细本身没被砍：每个单位内部的百分比是**有意义**的，必须还在
        rows = {r["unit"]: r for r in stats["achievement_by_unit"]}
        self.assertEqual(sorted(rows), ["kg", "piece"])
        self.assertEqual(rows["kg"]["rate"], 100.0)   # 计划 30 / 良品 30
        self.assertIsNotNone(rows["piece"]["rate"])

    def test_badge_pending_orders_is_scoped(self):
        """侧边栏徽标也必须过滤，否则车间主任看到全厂待排产数。

        badge_pending_orders() 和 dashboard_callback 一样只读 ContextVar，
        所以按车间主任视角设好 ContextVar 后直接断言它的返回值。
        """
        # 三张订单全是 pending：flexo / bag / 共用
        with as_workshops({FLEXO}):
            # 可见 = flexo 订单 + workshop='' 的共用订单，不含 bag
            self.assertEqual(badge_pending_orders(None), 2)
        with as_workshops({BAG}):
            # 可见 = bag 订单 + 共用订单
            self.assertEqual(badge_pending_orders(None), 2)
        with as_workshops(None):
            self.assertEqual(badge_pending_orders(None), 3)
        with as_workshops(set()):
            # 未授权任何车间 -> 连共用的都看不到
            self.assertEqual(badge_pending_orders(None), 0)

    def _run_middleware(self, user):
        """跑一次中间件，把处理请求期间的 ContextVar 值抓出来。

        WorkshopScopeMiddleware 只实现了 __call__（没有 process_request），
        所以这里用一个探针 get_response 在请求处理过程中读 ContextVar。
        """
        from common.middleware import WorkshopScopeMiddleware
        from common.models import current_workshops
        from django.contrib.auth.models import User
        from django.test import RequestFactory

        request = RequestFactory().get("/api/v1/dashboard/summary")
        request.user = User.objects.get(pk=user.pk)

        seen = {}

        def probe(_req):
            seen["value"] = current_workshops.get()
            return None

        WorkshopScopeMiddleware(probe)(request)
        return seen["value"]

    def test_middleware_sets_workshops_contextvar(self):
        """WorkshopScopeMiddleware 必须把可见车间写进 ContextVar。

        这是 scoped() 能工作的前提；若中间件失效，
        所有车间过滤都会退化成"不限车间"，是最高危的失守点。
        """
        user = login_as(self.client, "qa_kpi_ctx", "车间主任", [FLEXO])
        self.assertEqual(self._run_middleware(user=user), {FLEXO})

    def test_superuser_contextvar_is_none(self):
        user = make_user("qa_super_ctx", superuser=True)
        self.assertIsNone(self._run_middleware(user=user),
                          "超管应为 None（不限车间）")

    def test_anonymous_contextvar_is_empty_set(self):
        """未登录 -> 空集合（看不到任何车间数据），而不是 None（全放行）。"""
        from django.contrib.auth.models import AnonymousUser
        from django.test import RequestFactory

        from common.middleware import WorkshopScopeMiddleware
        from common.models import current_workshops

        request = RequestFactory().get("/api/v1/dashboard/summary")
        request.user = AnonymousUser()
        seen = {}
        WorkshopScopeMiddleware(
            lambda _r: seen.update(v=current_workshops.get()))(request)
        self.assertEqual(seen["v"], set(),
                         "匿名用户不应获得不限车间(None)")

    def test_management_three_sources_agree(self):
        login_as(self.client, "qa_kpi_mgr", "生产主管")
        lst = self.client.get("/api/v1/mes/work-orders/").json()
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        ctx = self._admin_ctx(None)

        self.assertEqual(lst["count"], 2)
        self.assertEqual(stats["total_workorders"], 2)
        self.assertEqual(ctx["kpi_active_wos"], 2)

    def test_machine_leader_three_sources_agree(self):
        """机台长（只读 + 仅 flexo）的三口径也必须一致。

        补充覆盖：原先只有车间主任验过三口径。机台长同样被限定在 flexo，
        历史上 dashboard_summary / dashboard_callback 零过滤时它也会看到全厂 KPI。
        """
        login_as(self.client, "qa_kpi_jitai", "机台长", [FLEXO])

        lst = self.client.get("/api/v1/mes/work-orders/").json()
        stats = self.client.get("/api/v1/dashboard/summary").json()["stats"]
        ctx = self._admin_ctx({FLEXO})

        self.assertEqual(stats["running_workorders"], 1)
        self.assertEqual(lst["count"], 1,
                         "机台长列表页应只看到本车间 1 张工单")
        self.assertEqual(ctx["kpi_active_wos"], 1,
                         "/admin/ 首页 KPI 与列表页口径不一致")

    def test_readonly_roles_cannot_write_through_api(self):
        """只读角色（只读访客）走 API 也必须被拒。

        机台长已于 2026-10-17 移出只读（要认领/报工派工单），
        所以这里只测真正的只读角色「只读访客」。
        """
        for i, role in enumerate(("只读访客",)):
            with self.subTest(role=role):
                login_as(self.client, f"qa_kpi_ro_{i}", role, [FLEXO])
                wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                                     wo_no=f"QA-WO-RO-{i}")
                r = self.client.post(
                    f"/api/v1/mes/work-orders/{wo.pk}/report/", {"qty": 1})
                self.assertIn(r.status_code, (400, 401, 403),
                              f"{role} 能报工，HTTP {r.status_code}")


# ============================================================
# 5. 认证与导航接口
# ============================================================
class AuthApiTests(WorldMixin, TestCase):
    def test_login_me_nav_shape(self):
        login_as(self.client, "qa_auth_mgr", "生产主管")

        me = self.client.get("/api/v1/auth/me")
        self.assertEqual(me.status_code, 200, me.content[:300])
        body = me.json()
        for key in ("username", "roles", "permissions", "menus",
                    "workshops", "workshops_all"):
            self.assertIn(key, body)
        self.assertEqual(body["username"], "qa_auth_mgr")
        self.assertTrue(body["workshops_all"])

        nav = self.client.get("/api/v1/auth/nav")
        self.assertEqual(nav.status_code, 200, nav.content[:300])
        nav_body = nav.json()
        self.assertIn("groups", nav_body)
        self.assertTrue(nav_body["groups"])
        for g in nav_body["groups"]:
            self.assertIn("title", g)
            self.assertIn("items", g)

    def test_workshop_user_reports_scoped_workshops(self):
        login_as(self.client, "qa_auth_dir", "车间主任", [FLEXO])
        body = self.client.get("/api/v1/auth/me").json()
        self.assertEqual(body["workshops"], [FLEXO])
        self.assertFalse(body["workshops_all"])

    def test_unauthorized_user_has_no_workshops(self):
        login_as(self.client, "qa_auth_noauth", "车间主任")
        body = self.client.get("/api/v1/auth/me").json()
        self.assertEqual(body["workshops"], [])
        self.assertFalse(body["workshops_all"])

    def test_me_and_nav_require_login(self):
        self.client.logout()
        for url in ("/api/v1/auth/me", "/api/v1/auth/nav",
                    "/api/v1/dashboard/summary"):
            self.assertIn(self.client.get(url).status_code, (401, 403), url)

    def test_api_login_success_and_failure(self):
        from dashboard.roles import sync_roles

        sync_roles()
        make_user("qa_login_user", role="生产主管", password="demo1234")

        ok = self.client.post("/api/v1/auth/login",
                              {"username": "qa_login_user",
                               "password": "demo1234"})
        self.assertEqual(ok.status_code, 200, ok.content[:300])
        self.assertTrue(ok.json()["ok"])

        bad = self.client.post("/api/v1/auth/login",
                               {"username": "qa_login_user", "password": "wrong"})
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.json()["ok"])


# ============================================================
# 6. MES 看板聚合接口的车间过滤
# ============================================================
class MesBoardScopeTests(WorldMixin, TestCase):
    def setUp(self):
        make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        make_work_order(self.order_bag, BAG, plan_qty="200")

    def test_workshop_board_does_not_leak_other_workshop_numbers(self):
        """车间主任的车间看板不得带出别车间的**数量**。

        这是"不泄露数量"这条安全底线的回归网，与下面那条
        （只返回可见车间）互为补充：即使将来有人把过滤改成别的写法，
        这条也能挡住"别车间数量被带出来"。
        """
        login_as(self.client, "qa_board_dir", "车间主任", [FLEXO])
        r = self.client.get("/api/v1/mes/workshop-board")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = {row["workshop"]: row for row in r.json()["workshops"]}

        self.assertIn(FLEXO, rows)
        self.assertEqual(rows[FLEXO]["wo_count"], 1)
        self.assertEqual(rows[FLEXO]["plan_qty"], 100.0)

        # 别车间：即使有行，数量也必须是 0（scoped() 生效）
        for other in (BAG, "print", "coating"):
            if other in rows:
                self.assertEqual(rows[other]["wo_count"], 0,
                                 f"{other} 车间的数据泄露给了 flexo 用户")
                self.assertEqual(rows[other]["plan_qty"], 0.0)

    def test_workshop_board_should_only_show_visible_workshops(self):
        """看板只返回可见车间（与 dashboard_summary 同一口径）。

        历史缺陷（BUG-04，原 QA-08）：workshop_board 循环的是
        ``Workshop.choices``（全部 7 个车间），车间主任只能看到 flexo
        却会收到 7 行（其中 6 行恒为 0），而首页 dashboard_summary 用的是
        visible_workshop_choices() 只返回可见车间 —— 同一个账号在首页
        看到 1 个车间、在看板看到 7 个车间，两套口径自相矛盾，
        前端图表还会多出无意义的空行。

        现在 mes/views.py 已改用 visible_workshop_choices(Workshop)，两侧统一。
        """
        login_as(self.client, "qa_board_dir2", "车间主任", [FLEXO])
        rows = {row["workshop"] for row in self.client.get(
            "/api/v1/mes/workshop-board").json()["workshops"]}
        self.assertEqual(rows, {FLEXO},
                         "车间看板应只返回可见车间（与首页口径一致）")

    def test_today_stats_is_scoped(self):
        login_as(self.client, "qa_board_dir2", "车间主任", [FLEXO])
        r = self.client.get("/api/v1/mes/today-stats")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["running"], 0)

# ============================================================
# 7. 页面冒烟：状态码 / 重定向 / 静态资源 / 响应头
# ============================================================
class PageSmokeTests(WorldMixin, TestCase):
    """页面级冒烟：能不能打开、跳转对不对、静态资源 404 会白屏。"""

    # 这些是**项目自己 static/ 目录下**的文件：任何一个丢失，对应页面就白屏/没样式，
    # 而 Django 对缺失的静态资源只会打一行日志、页面照常 200 —— 所以必须显式守。
    # 后台皮肤（unfold）的资源在 venv 的 app 目录里，不适用本清单的"项目目录"判据，
    # 由下面 test_admin_skin_static_files_resolvable 单独守。
    STATIC_FILES = (
        "/static/js/app.js",
        "/static/css/app.css",
        "/static/js/admin_embed.js",
        "/static/css/admin_embed.css",
        # unfold 的配色风格切换器。2026-10-23 换 daisy 时移出过（daisy 自带切换器），
        # 2026-10-25 换回 unfold 后重新挂上 —— 它现在由 UNFOLD["SCRIPTS"] 加载，
        # 缺失的表现是"配色按钮点了没反应"，不报错。
        "/static/unfold_palette.js",
        "/static/vendor/alpine.js",
        # 挂在 UNFOLD["STYLES"] 里的字体（中文字形与作业台一致）
        "/static/css/fonts.css",
    )

    def test_root_redirects_to_app(self):
        r = self.client.get("/")
        self.assertIn(r.status_code, (301, 302))
        self.assertEqual(r.url, "/app/")

    def test_app_requires_login_redirects(self):
        self.client.logout()
        r = self.client.get("/app/")
        self.assertIn(r.status_code, (301, 302))
        self.assertIn("/login/", r.url)

    def test_app_renders_when_logged_in(self):
        login_as(self.client, "qa_smoke_mgr", "生产主管")
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200, r.content[:300])

    def test_login_page_renders(self):
        self.client.logout()
        r = self.client.get("/login/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIn("text/html", r["Content-Type"])

    def test_login_page_while_authenticated(self):
        """已登录访问 /login/ 不应 500（应渲染"当前身份"确认页）。"""
        login_as(self.client, "qa_smoke_mgr2", "生产主管")
        r = self.client.get("/login/")
        self.assertEqual(r.status_code, 200, r.content[:300])

    def test_admin_login_page_renders(self):
        r = self.client.get("/admin/login/")
        self.assertIn(r.status_code, (200, 302), r.content[:200])

    def test_static_files_exist_on_disk(self):
        """静态文件必须真实存在于磁盘，且能被 staticfiles finder 定位。"""
        import os

        from django.contrib.staticfiles import finders
        from django.conf import settings

        for path in self.STATIC_FILES:
            rel = path[len(settings.STATIC_URL):]
            with self.subTest(path=path):
                on_disk = any(
                    os.path.exists(os.path.join(root, rel))
                    for root in settings.STATICFILES_DIRS
                    if os.path.isdir(root))
                self.assertTrue(on_disk, f"{rel} 在 STATICFILES_DIRS 中不存在")
                # finder 能定位 -> 生产环境 collectstatic 也会收进去
                self.assertIsNotNone(
                    finders.find(rel),
                    f"staticfiles finder 找不到 {rel}（生产环境会 404）")

    def test_admin_skin_static_files_resolvable(self):
        """后台皮肤（unfold）的资源必须能被 staticfiles finder 定位。

        为什么单独一条、不用 STATIC_FILES 那个清单：
        皮肤资源在 **venv 的 app 目录**里（unfold/static/...），
        不在项目的 STATICFILES_DIRS 里 —— 用"项目目录存在性"判它会永远失败。
        但"能不能被 finder 找到"这个判据对两者都成立，而且正是生产环境
        collectstatic 会 404 的真正原因。

        ⚠ 断言的是**皮肤确实是 unfold**：admin 页加载的 unfold/css/styles.css
        必须是 unfold 包里那份（实测 361KB）。2026-10-23~10-25 期间本项目短暂用过
        django-daisy，这条当时守的是 daisy 的 172KB app.css；换回 unfold 后跟着改，
        **判据本身没变**（"拿到的必须是当前皮肤包里的那份"）。

        为什么值得守：皮肤包顺序错了不会报错，但模板和 admin.site 会被两个包各抢一半，
        表现是"侧边栏中文名和图标都不生效"，极难查 —— 2026-10-23 实测踩过。
        """
        import os

        from django.contrib.staticfiles import finders

        for rel in (
            "unfold/css/styles.css",                 # unfold 整体样式（Tailwind 构建产物）
            "unfold/js/app.js",                      # 侧边栏 / 主题等交互
            "unfold/fonts/material-symbols/styles.css",
        ):
            with self.subTest(rel=rel):
                found = finders.find(rel)
                self.assertIsNotNone(
                    found, f"staticfiles finder 找不到 {rel}（生产环境会 404）")
                self.assertIn(
                    "unfold", found.replace("\\", "/"),
                    f"{rel} 命中的不是 unfold 的资源，而是 {found} —— "
                    "说明有别的 admin 皮肤排在它前面")

        # 体积佐证：Django 自带的 admin/css/base.css 约 40KB，unfold 的 styles.css
        # 是完整 Tailwind 构建产物（实测 361KB）。小于 100KB 基本可以断定拿错了文件。
        size = os.path.getsize(finders.find("unfold/css/styles.css"))
        self.assertGreater(size, 100 * 1024,
                           f"unfold/css/styles.css 只有 {size} 字节，不像完整构建产物")

    def test_admin_index_renders(self):
        """后台首页必须**真能渲染出来**（2026-10-25 换回 unfold 增补）。

        为什么这条不能省：`manage.py check` 查的是配置，**查不出模板错误**。
        而 `templates/admin/index.html` 在 2026-10-23 曾为 django-daisy 整文件重写过
        （改用 DaisyUI 语义类 + `{% dash_kpi %}`），换回 unfold 时又整文件回滚到
        unfold 版（`{% load unfold %}` + `{% component "unfold/components/card.html" %}`）。
        这种"模板跟着皮肤来回搬"的改动，配错了表现是首页 500 —— 只有真发一次请求才看得见。

        同时守一件事：`UNFOLD["DASHBOARD_CALLBACK"]` 必须仍然指向
        `dashboard.admin.dashboard_callback`。unfold 版首页的 KPI 靠它注入；
        若哪天这条配置丢了，首页不会报错，只是所有 kpi_* 变成模板里的 `|default:0` ——
        数字全变 0，看起来像"系统里没数据"。
        """
        from django.conf import settings
        from django.contrib.auth import get_user_model

        self.assertTrue(
            str(settings.UNFOLD.get("DASHBOARD_CALLBACK", "")).endswith("dashboard_callback"),
            "UNFOLD['DASHBOARD_CALLBACK'] 丢了 —— 后台首页 KPI 会静默变成全 0")

        u = get_user_model().objects.create_superuser("skin_admin", password="x")
        self.client.force_login(u)
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 200, "后台首页打不开（模板 / 皮肤配置有问题）")
        body = r.content.decode()
        self.assertIn("作业台", body,
                      "后台首页少了指向作业台的入口 —— 可能渲染的不是本项目的 index.html")

        # ---- Ant Design 观感对齐层（2026-10-25）----
        # 这两条守的是"对齐层还在生效"：
        # ① CSS 文件被加载（UNFOLD["STYLES"] 里那行被谁删了，界面会悄悄退回 unfold 默认）
        # ② 主色确实是 antd 的 colorPrimary #1677ff（而不是 unfold 默认的紫）
        # 判据都落在**渲染出来的 HTML** 上，不是读 settings —— 配置里写了不等于输出里真有。
        self.assertIn("css/admin_antd.css", body,
                      "antd 观感对齐层没被加载（检查 UNFOLD['STYLES']）")
        # ⚠ 断言用 rgb() 而不是 #1677ff：unfold 会把 COLORS 里的色值**转成 rgb()**
        #   再输出成 `--color-primary-600: rgb(22, 119, 255)`。
        #   第一次写这条时我查的是 hex，结果假红 —— 判据要按实际渲染形式写。
        self.assertIn("rgb(22, 119, 255)", body,
                      "主色不是 antd 的 colorPrimary #1677ff —— COLORS 可能被改回紫色了")

    def test_admin_x_frame_options_is_sameorigin(self):
        """/admin/ 的 X-Frame-Options 必须是 SAMEORIGIN。

        Django 默认是 DENY，会导致 /app/#admin 内嵌 iframe 空白
        （浏览器直接拒绝渲染）。这是本项目已发生过一次的回归。
        """
        r = self.client.get("/admin/login/")
        self.assertEqual(
            r.headers.get("X-Frame-Options"), "SAMEORIGIN",
            "/admin/ 的 X-Frame-Options 不是 SAMEORIGIN，"
            "/app/ 内嵌后台会空白")

    def test_login_page_renders_configured_brand(self):
        """登录页显示的品牌必须来自 SiteConfig —— 改了配置，页面要跟着变。

        ## 为什么不写成「断言不含某个旧品牌名」

        那样写有两个问题，而且第二个更隐蔽：

        1. 它把旧品牌名**永久留在代码里**。这条守卫守的是「品牌来自配置」，
           跟那个具体名字毫无关系；名字留着只会在开源/交付时成为要清理的负担。
        2. 它**只挡得住那一套旧品牌**。换第三套品牌时，这条断言又得去改一次 ——
           守卫跟着数据走，就不再是守卫了（而且改它的动作本身会被当成"例行维护"，
           某天有人顺手把断言放宽成 `>= 0` 也没人看得出问题）。

        现在改成**改配置再渲染**：把 brand_name 换成一个不可能自然出现的探针值，
        页面必须跟着变。硬编码任何名字都会红，不只是旧的那个 ——
        这才是真正守住"品牌来自配置"这个机制，而不是守住某一个字符串。
        """
        from common.models import SiteConfig

        site = SiteConfig.load()
        probe = "品牌探针-登录页-QA"
        site.brand_name = probe
        site.save()

        self.client.logout()
        html = self.client.get("/login/").content.decode("utf-8")

        # ⚠ 不能直接 `assertIn(probe, html)` —— 实测踩过两次：
        #   第 1 次：探针从 `<title>` / `<h1>` 泄漏（两处渲染 site_title，含品牌名）；
        #   第 2 次：改成"从 .lf-logo 往后 400 字符"也不行 —— 那段窗口已经跨进了
        #           紧跟着的 `<h1>{{ site_title }}</h1>`，探针又从那里漏进来，
        #           变异自证仍然是绿的。
        # 结论：必须**精确到属性值**。断言 alt 的取值就是配置里的品牌名，
        # 这样只要模板把品牌硬编码成任何别的字，窗口里就没有探针，立刻红。
        self.assertIn(
            f'alt="{probe}"', html,
            "logo 的 alt 没有用 SiteConfig.brand_name —— 品牌被硬编码在模板里了。"
            f"（期望 alt=\"{probe}\"）")

    def test_login_page_logo_has_cache_buster(self):
        """logo / 图标的 URL 必须带 ?v= 版本戳，否则改了不刷新。"""
        self.client.logout()
        html = self.client.get("/login/").content.decode("utf-8")
        self.assertIn("logo-mes.svg?v=", html,
                      "登录页 logo 未带 ?v= 缓存版本戳")

    def test_app_base_assets_have_cache_buster(self):
        """/app/ 引用的静态资源都应带 ?v= 版本戳。

        **本用例在 2026-10-17 改写过一次，原因要说清楚，否则看起来像放宽断言：**
        原来断言的是页面里出现 `logo-mes.svg?v=`。后来品牌图标从
        `<img src=".../logo-mes.svg">` 改成**内联 SVG** —— 原因是旧的
        logo-mes.svg 是 240×56 的「图标+两行文字」长条，被 `.brand` 的
        32×32 容器等比缩放后图标只剩约 7px 高（"看不清"的真实根因），
        而且 `<img>` 引 SVG 时 `currentColor` 会解析成黑色，深浅主题没法共用。

        内联之后 logo **不再产生 HTTP 请求**，也就没有"缓存戳"这个概念：
        它跟着 HTML 走，HTML 一变它就变。所以继续断言 `logo-mes.svg?v=`
        等于断言一个不该存在的引用。

        改法是**换成更一般的断言**（强度不降反升）：
          · 页面上所有 `/static/img/` 引用都必须带 `?v=` —— 逐个检查，
            而不是只盯 logo 一个文件；
          · 顺带确认 icon-mes.svg 这个真正的外部资源仍在且带戳。
        """
        login_as(self.client, "qa_smoke_mgr3", "生产主管")
        html = self.client.get("/app/").content.decode("utf-8")

        # 1) 所有 /static/img/ 的 URL，只要出现在属性里就必须带 ?v=
        import re
        urls = re.findall(r'/static/img/[A-Za-z0-9_.\-]+(\?[^"\'\s>]*)?', html)
        missing = [u for u in re.findall(
            r'/static/img/[A-Za-z0-9_.\-]+(?:\?[^"\'\s>]*)?', html)
            if "?v=" not in u]
        self.assertFalse(missing, f"这些图片资源未带缓存戳：{missing}")
        self.assertTrue(urls, "页面里应当仍有带版本戳的图片资源")

        # 2) 真正的静态资源（favicon）必须还在且带戳
        self.assertIn("icon-mes.svg?v=", html,
                      "favicon 未带 ?v= 缓存版本戳")

    def test_trace_id_header_present(self):
        """请求追踪头应存在，便于线上排障。"""
        login_as(self.client, "qa_smoke_mgr4", "生产主管")
        r = self.client.get("/api/v1/dashboard/summary")
        self.assertIn("X-Trace-Id", r.headers)
        self.assertIn("X-Response-Time-ms", r.headers)


class StaticAssetsLiveServerTests(StaticLiveServerTestCase):
    """用真实 HTTP 服务验证静态资源 200。

    为什么单独一个类：django.contrib.staticfiles 只在 runserver /
    StaticLiveServerTestCase 下才真正提供静态文件；普通 TestCase 的
    test client 不走这个链路，直接断言 test_client.get("/static/...")
    会一律 404 —— 那是测试环境的假象，不是产品缺陷。

    注意：必须请求 ``self.live_server_url``（真起一个 socket 连过去），
    **不能**用 ``self.client``。StaticLiveServerTestCase 里的 self.client
    仍然是进程内的 Django test client，它根本不经过 live server 的
    StaticFilesHandler，所以 /static/* 会走 URL 解析 -> 404。
    这是测试写法问题，不是产品缺陷（已实测：直连 live server 全部 200）。
    """

    files = PageSmokeTests.STATIC_FILES

    def _live_get(self, path):
        """对 live server 发真实 HTTP GET，返回 (status, body)。"""
        import urllib.error
        import urllib.request

        url = self.live_server_url.rstrip("/") + path
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_static_files_return_200(self):
        for path in self.files:
            with self.subTest(path=path):
                status, _ = self._live_get(path)
                self.assertEqual(status, 200, f"{path} -> {status}")

    def test_static_files_return_non_empty_body(self):
        """200 但空 body 同样是白屏（如占位文件被清空）。"""
        for path in self.files:
            with self.subTest(path=path):
                status, body = self._live_get(path)
                self.assertEqual(status, 200, f"{path} -> {status}")
                self.assertGreater(len(body), 0, f"{path} 返回了空内容")

    def test_missing_static_returns_404(self):
        """反向校验：确认上面不是"任何路径都 200"的假阳性。"""
        status, _ = self._live_get("/static/definitely-not-here-xyz.js")
        self.assertEqual(status, 404)


class AppEntryNoCacheTests(TestCase):
    """`/app/` 的 HTML 必须 no-store。

    为什么这条值得单独测
    -------------------
    这个 HTML 是 SPA 入口，它引用的 `app.js` 会随开发不断变化。
    实测原本响应里**没有任何 Cache-Control / ETag / Last-Modified** ——
    没有验证器时浏览器会做**启发式缓存**，于是"改了前端、刷新看不到效果"。

    今天因此产生了两次假结论：
      · 报 smoke 有语法错误（其实读到半写文件）
      · 报深链高亮渲不出来（其实拿到旧模板的 HTML：新 app.js 有
        `isDeepHit`，旧 HTML 里根本没调用它 —— 状态全对但类名 0）

    断言写成"必须包含 no-store 且 max-age=0"，而不是"必须有 Cache-Control"：
    `Cache-Control: public, max-age=600` 也能通过后者，但那是反的。
    """

    def setUp(self):
        from common.tests import make_user

        u = make_user("qa_nocache")
        u.is_superuser = True
        u.save(update_fields=["is_superuser"])
        self.client.force_login(u)

    def test_app_entry_is_not_cached(self):
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        cc = r.headers.get("Cache-Control", "")
        self.assertIn("no-store", cc, f"/app/ 的 Cache-Control 必须含 no-store，实际：{cc!r}")
        self.assertIn("max-age=0", cc, f"max-age 必须为 0，实际：{cc!r}")


class TwinMenuConsolidationTests(TestCase):
    def test_config_menu_hidden_but_model_assets_remain(self):
        from django.contrib.auth import get_user_model
        from dashboard.roles import user_profile
        user=get_user_model().objects.create_superuser('twin-menu-check',password='test')
        ids={entry['id'] for entry in user_profile(user)['menus']}
        self.assertIn('twin_assets',ids)
        self.assertNotIn('twin_config',ids)


class MenuSourcesAgreementTests(TestCase):
    """`/auth/me` 的 menus 与 `/auth/nav` 的 groups[].items **必须是同一份事实**。

    为什么需要这条守卫
    ------------------
    前端侧边栏用 `/auth/nav` 渲染分组，而页面级鉴权/菜单配置用 `/auth/me` 的
    `menus`（`common/menu-layout` 也是按 me 的可见菜单校验）。两个接口各算一遍，
    只要其中一处漏了新菜单，表现就是"菜单在分组里有、但被 me 过滤掉"——
    侧边栏不显示，而所有单元测试仍然全绿（没人断言两者一致）。

    这是本项目反复踩的那条：**同一个事实不要在两处各算一遍**。
    这里不重构两个接口（它们形状不同、各有用途），而是用断言把它们钉在一起。
    """

    def _ids(self, username):
        """返回 (me 的菜单 id 列表, nav 展开后的 id 列表, me 的行, nav 的行)。"""
        from django.contrib.auth.models import User

        user = User.objects.get(username=username)
        self.client.force_login(user)
        me = self.client.get("/api/v1/auth/me")
        nav = self.client.get("/api/v1/auth/nav")
        self.assertEqual(me.status_code, 200, me.content[:300])
        self.assertEqual(nav.status_code, 200, nav.content[:300])
        me_rows = me.json()["menus"]
        nav_rows = [i for g in nav.json()["groups"] for i in g["items"]]
        return ([m["id"] for m in me_rows], [i["id"] for i in nav_rows],
                me_rows, nav_rows)

    def test_superuser_menu_sources_agree(self):
        from django.contrib.auth.models import User

        admin = User.objects.filter(is_superuser=True).first()
        if admin is None:
            admin = User.objects.create_superuser("qa_menu_root", password="x")
        me_ids, nav_ids, me_rows, nav_rows = self._ids(admin.username)
        self.assertEqual(sorted(me_ids), sorted(nav_ids),
                         "超管的两份菜单集合不一致（有菜单只出现在其中一个接口）")
        # 每一条的 title/group/icon 也必须一致：只对齐 id 不够 ——
        # 分组改名后 nav 会跟着变、me 不会，那种偏差同样让人找不到菜单
        me_meta = {m["id"]: (m["title"], m["group"], m["icon"]) for m in me_rows}
        nav_meta = {i["id"]: (i["title"], i["group"], i["icon"]) for i in nav_rows}
        self.assertEqual(me_meta, nav_meta, "两份菜单的标题/分组/图标不一致")

    def test_every_role_menu_sources_agree(self):
        """逐角色核对（仓管员/生产主管/计划员…）—— 角色白名单是最容易漏的地方。"""
        from dashboard.roles import ROLES

        for role in ROLES:
            with self.subTest(role=role):
                created = self._make_user_with_role(role)
                if created is None:
                    continue
                me_ids, nav_ids, _, _ = self._ids(created)
                self.assertEqual(
                    sorted(me_ids), sorted(nav_ids),
                    f"角色「{role}」的两份菜单不一致："
                    f"只在 me={sorted(set(me_ids) - set(nav_ids))}，"
                    f"只在 nav={sorted(set(nav_ids) - set(me_ids))}")

    def test_every_menu_key_used_by_roles_is_defined(self):
        """角色白名单里引用的 key 必须在 MENUS 里有定义。

        否则 `user_profile` 会**静默丢掉**它（`if m in MENUS` 那一句）：
        菜单不显示、不报错 —— 而角色配置看起来是"已经加过了"。
        """
        from dashboard.roles import MENUS, ROLES

        for role, cfg in ROLES.items():
            missing = [m for m in cfg["menus"] if m not in MENUS]
            self.assertEqual(missing, [],
                             f"角色「{role}」引用了不存在的菜单：{missing}")

    def _make_user_with_role(self, role):
        from django.contrib.auth.models import Group, User
        from dashboard.roles import sync_roles

        sync_roles()
        group = Group.objects.filter(name=role).first()
        if group is None:
            return None
        username = f"qa_menu_{abs(hash(role)) % 100000}"
        user = User.objects.create_user(username, password="x", is_staff=True)
        user.groups.add(group)
        return username


class DemoAccountWorkshopScopeTests(WorldMixin, TestCase):
    """演示账号的车间归属必须落在**有派工单**的车间上。

    「配置与数据不匹配」这一类缺陷：不报错、只表现为空列表。
    实测（2026-10-21 现网）：``chejian`` 授在 ``flexo``，而 74 张派工单里
    没有一张 flexo（bag 78 / fabric 29 / print 10 / coating 8 / '' 2）→
    排产概览 0 条、工单页 0 条，演示时一定会被当成"数据丢了"。
    而 ``mdm/.../seed_org.py`` 里 chejian 对应的是「唐志刚 / T-BAG / 车间主任」——
    组织主数据早就说是制袋，与 ``flexo`` 本来就矛盾。

    所以这里测的是**探测器**（``workshop_scope_gaps``），不是某一版数据：
    数据会变（换种子、换演示车间），探测器必须一直能响。
    """

    def setUp(self):
        from mes.models import DispatchList

        # 只有 flexo 有派工单的现状（用 make_work_order 自带的派工单）
        make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                        wo_no="QA-WS-FLEXO")
        self.assertEqual(DispatchList.objects.filter(workshop=FLEXO).count(), 1)
        self.assertEqual(DispatchList.objects.filter(workshop=BAG).count(), 0)

    def test_gap_reported_when_workshop_has_no_dispatch(self):
        from dashboard.management.commands.seed_demo import workshop_scope_gaps

        self.assertEqual(
            workshop_scope_gaps([("qa_demo", "车间主任", "x", [BAG])]),
            [("qa_demo", "bag")],
            "车间没有派工单却没被报出来 —— 账号登录后只会看到空列表")

    def test_no_gap_when_workshop_has_dispatch(self):
        from dashboard.management.commands.seed_demo import workshop_scope_gaps

        self.assertEqual(
            workshop_scope_gaps([("qa_demo", "车间主任", "x", [FLEXO])]), [],
            "有派工单的车间被误报 —— 那这个检查会被当成噪声然后删掉")

    def test_users_declare_only_valid_workshop_codes(self):
        """``USERS`` 里的车间码必须是真的枚举值（拼错会静默变成空集合）。"""
        from common.enums import WORKSHOP_CODES
        from dashboard.management.commands.seed_demo import USERS

        for username, _role, _pwd, shops in USERS:
            for code in (shops or []):
                self.assertIn(code, WORKSHOP_CODES,
                              f"{username} 的车间码 {code!r} 不是合法枚举值")


# ============================================================
# 开源字体许可声明页（/licenses/fonts/）与 /app 页脚
# ============================================================
class FontLicensePageTests(TestCase):
    """字体许可全文必须能被看到。

    Noto Sans SC（SIL OFL 1.1）要求随分发提供声明与许可全文。字体是本地 vendor 的（static/vendor/fonts/），所以这一页
    一旦坏了/被登录墙挡住，就构成许可违约 —— 而它坏掉时系统照常能用，
    没人会主动发现。所以这里钉死三条：
      ① 匿名可访问（拿到分发包的人未必有账号）
      ② 字体许可**原文**在页面里（不是只写个字体名）
      ③ 找不到文件时给出明确提示，而不是 500 或空白
    """

    URL = "/licenses/fonts/"

    def test_anonymous_can_read_license_page(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, "许可声明页不该要求登录")

    def test_license_rendered_in_full(self):
        body = self.client.get(self.URL).content.decode("utf-8")
        self.assertIn("Noto Sans SC", body)
        self.assertIn("Inter", body)
        self.assertNotIn("HarmonyOS Sans", body)
        # 许可证正文的关键句（各自 LICENSE 文件里的真实内容，不是我们编的标题）
        self.assertIn("SIL OPEN FONT LICENSE", body.upper())
        self.assertNotIn("Huawei Device Co., Ltd.", body)
        # 正文读出来了就不会出现"文件缺失"提示
        self.assertNotIn("未找到许可文件", body,
                         "LICENSE 文件没被读到 —— 字体许可全文缺失，不满足分发条件")

    def test_raw_license_files_are_linked(self):
        body = self.client.get(self.URL).content.decode("utf-8")
        self.assertIn("vendor/fonts/noto-sans-sc/LICENSE", body)
        self.assertIn("vendor/inter/LICENSE", body)
        self.assertNotIn("vendor/fonts/harmonyos-sans/LICENSE.txt", body)

    def test_missing_file_is_reported_not_crashing(self):
        """文件缺失时给提示、不要 500：这是版权声明，最不该炸的地方。"""
        from unittest import mock

        from dashboard import views as dash_views

        with mock.patch.object(dash_views, "_FONT_LICENSES",
                               ({"name": "X", "license_name": "Y",
                                  "copyright": "Z", "usage": "u",
                                  "path": "vendor/fonts/does-not-exist/LICENSE"},
                                )):
            r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200)
        self.assertIn("未找到许可文件", r.content.decode("utf-8"))

    def test_app_footer_has_copyright_and_font_link(self):
        """页脚必须同时有版权行和指向许可页的链接（缺一个，声明就断链）。

        2026-10-24：版权行改为读 SiteConfig（模板里是 `{{ site.copyright_text }}`）。
        所以这里断言"模板仍引用该变量"，**不再断言某个字面品牌名** ——
        断字面名的版本在换品牌时会红，而那恰恰是它该守的东西（曾漏改一轮）。
        """
        from django.conf import settings

        html = (settings.BASE_DIR / "templates" / "app" / "base.html").read_text(
            encoding="utf-8")
        self.assertIn("{{ site.copyright_text }}", html,
                      "/app 页脚没有引用品牌配置（版权行必须来自 SiteConfig）")
        # 这里原本还有一条「不得出现旧品牌字面量」的断言，已删除。
        # 理由：上面那条**正面**断言（必须引用 site.copyright_text）守的是同一件事，
        # 而把旧品牌名写进断言，等于让那个名字永久留在源码里 —— 与这条守卫的目的相反。
        # 渲染层"配置改了页面要跟着变"由 test_app_page_renders_configured_brand 负责。
        self.assertIn('class="app-footer"', html, "页脚容器类名变了（样式会失效）")
        self.assertIn('href="/licenses/fonts/"', html,
                      "页脚没有指向许可声明页的链接")
        self.assertIn("Noto Sans SC", html)
        self.assertNotIn("HarmonyOS Sans", html)

    def test_app_page_renders_configured_brand(self):
        """渲染级回归：改了 SiteConfig 的品牌，/app 渲染结果必须跟着变。

        为什么模板级断言不够：模板里写的是 `{{ site.copyright_text }}`，
        但**数据库里那条 SiteConfig 若还是旧值**，模板测试全绿、页面照样显示旧名字。
        所以必须真渲染一次 —— 而且必须**真的改一次配置**，否则等于在测常量。

        原版是「断言渲染结果不含旧品牌字面量」。换成探针值之后守卫变强了：
        它不再只认"那一套旧品牌"，而是要求「页面显示的品牌 == 配置里的品牌」，
        硬编码任何名字都会红。
        """
        from common.models import SiteConfig
        from django.contrib.auth import get_user_model
        from django.test import Client

        site = SiteConfig.load()
        probe = "品牌探针-作业台-QA"
        site.brand_name = probe
        site.save()

        # 测试库是空的，必须自己造账号 —— 直接取 first() 会拿到 None，
        # 报出来的是 force_login(None) 的 TypeError，看起来像"页面坏了"。
        user = get_user_model().objects.create_superuser(
            username="qa_brand_check", password="qa-brand-check-pwd",
            email="qa@example.invalid")
        # ⚠ 必须用默认的 SERVER_NAME（"testserver"），不能写 "127.0.0.1"。
        # 原因：本项目 ALLOWED_HOSTS 默认是**空列表**（见 config/settings.py 的注释，
        # 刻意不用 ["*"]），而 Django 跑测试时强制 DEBUG=False ——
        # 此时只有 "testserver" 会被 django.test 自动放进 ALLOWED_HOSTS。
        # 写 "127.0.0.1" 会拿到 **400 Bad Request 页面**，而不是 /app 的 HTML。
        #
        # 这正是这条测试原先"永远是绿的"的原因：它当时断言的是
        # `assertNotIn(旧品牌名, html)`，而一个 400 错误页当然不含旧品牌名 ——
        # 断言通过，但它从头到尾没渲染过一次 /app。换成"必须看到探针值"之后，
        # 拿 400 页就会立刻红，问题才暴露出来。
        # 教训：**否定式断言在错误页面上恒真**，它挡不住"页面根本没渲染"这件事。
        c = Client()
        c.force_login(user)
        html = c.get("/app/").content.decode("utf-8", "replace")

        # 同登录页那条：必须精确到具体片段，不能全文搜探针 ——
        # `/app` 的 <title> 渲染 {{ site.title }}（同样含品牌名），
        # 全文断言会被它掩盖掉侧边栏的硬编码（登录页那条实测踩过两次）。
        self.assertIn(
            f"<b>{probe}</b>", html,
            "侧边栏品牌块没有用 SiteConfig.brand_name —— 品牌被硬编码在模板里了。"
            f"（期望 <b>{probe}</b>）")

    def test_license_text_has_no_padding_garbage(self):
        """许可页面不得包含 NUL 填充。

        回归：不清 NUL 时页面末尾会跟着两万多个不可见字符 —— 看起来像
        "许可页下面一大片空白、滚不到底"，而 HTML 合法、断言"含关键词"也全绿。
        """
        body = self.client.get(self.URL).content.decode("utf-8")
        self.assertNotIn("\x00", body, "许可证正文里还留着 NUL 填充")
        self.assertLess(len(body), 20000,
                        "页面体积异常（正文只有 4~6KB，超了多半是填充没清）")
        # 正文最后一句必须在（证明尾部没被 padding 顶掉）
        self.assertIn("SIL OPEN FONT LICENSE", body.upper())
