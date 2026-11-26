"""批次追溯页（ISA-95 MaterialLot）的契约回归。

四条对应"不报错但会误导"的地方：
  1. 四个筛选各自只返回该筛的子集（拼错参数名会静默返回全量）
  2. 没有有效期时 days_to_expiry 是 None，不是 0（0 会被读成"今天到期"）
  3. 页面只读：POST 应 405（放行/拒收是质量动作）
  4. 模型不绑死物料种类（用户要求支持其它物料）
"""

from datetime import date, timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from mdm.models import LotStatus, MaterialLot


class MaterialLotApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("qa_lot", password="x")
        self.client.force_login(self.user)
        today = timezone.localdate()
        # 胶水：一条待检且缺 COA；一条临期；一条正常
        MaterialLot.objects.create(
            lot_no="T-GLUE-01", material_code="GLUE-WB-01", material_name="水性胶",
            category="胶粘剂", supplier_name="演示化工",
            produced_at=today - timedelta(days=30), expiry_at=today + timedelta(days=200),
            coa_no="", coa_ok=False, status=LotStatus.QUARANTINE,
            qty=100, unit="kg")
        MaterialLot.objects.create(
            lot_no="T-GLUE-02", material_code="GLUE-HM-01", material_name="热熔胶",
            category="胶粘剂", supplier_name="演示树脂",
            produced_at=today - timedelta(days=300), expiry_at=today + timedelta(days=10),
            coa_no="COA-1", coa_ok=True, status=LotStatus.RELEASED,
            qty=50, unit="kg")
        # 其它物料：证明分类通用
        MaterialLot.objects.create(
            lot_no="T-INK-01", material_code="INK-WB-01", material_name="水性油墨",
            category="油墨", supplier_name="演示油墨",
            produced_at=today, expiry_at=today + timedelta(days=365),
            coa_no="COA-2", coa_ok=True, status=LotStatus.RELEASED,
            qty=20, unit="kg")
        # 无有效期
        MaterialLot.objects.create(
            lot_no="T-PACK-01", material_code="PACK-CTN-01", material_name="纸箱",
            category="包材", coa_no="COA-3", coa_ok=True, status=LotStatus.RECEIVED,
            qty=10, unit="piece")

    def _rows(self, qs):
        r = self.client.get("/api/v1/mdm/material-lots/" + qs)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        return body.get("results", body) if isinstance(body, dict) else body

    def test_filters_narrow_correctly(self):
        self.assertEqual(len(self._rows("")), 4)
        glue = self._rows("?category=胶粘剂")
        self.assertEqual(len(glue), 2, "分类筛选没生效")
        q = self._rows("?status=quarantine")
        self.assertEqual([x["lot_no"] for x in q], ["T-GLUE-01"])
        exp = self._rows("?expiring=30")
        self.assertEqual([x["lot_no"] for x in exp], ["T-GLUE-02"],
                         "临期筛选没生效（含已过期应≤30天）")
        coa = self._rows("?coa_missing=1")
        self.assertEqual([x["lot_no"] for x in coa], ["T-GLUE-01"])

    def test_missing_expiry_is_none_not_zero(self):
        row = next(x for x in self._rows("?kw=PACK") if x["lot_no"] == "T-PACK-01")
        self.assertIsNone(row["days_to_expiry"], "没有有效期应返回 None，不是 0")
        self.assertFalse(row["is_expiring"])

    def test_coa_state_three_values(self):
        rows = {x["lot_no"]: x["coa_state"] for x in self._rows("")}
        self.assertEqual(rows["T-GLUE-01"], "missing")   # 无编号
        self.assertEqual(rows["T-GLUE-02"], "ok")        # 有编号且合格

    def test_page_is_read_only(self):
        r = self.client.post("/api/v1/mdm/material-lots/", {})
        self.assertEqual(r.status_code, 405, "批次台账应为只读（放行走质量管理）")

    def test_expiring_includes_expired(self):
        """已过期批次必须出现在临期列表里 —— 否则过期料会被漏掉。"""
        old = MaterialLot.objects.create(
            lot_no="T-EXP-01", material_code="GLUE-HM-01", category="胶粘剂",
            expiry_at=date(2020, 1, 1), status=LotStatus.EXPIRED, qty=1, unit="kg")
        lots = [x["lot_no"] for x in self._rows("?expiring=30")]
        self.assertIn(old.lot_no, lots)


class LotTraceTests(TestCase):
    """成品→原料批次反向谱系（ISA-95 backward genealogy）。

    造一条完整链，验证四件：
      · 能按成品/工单反查到领料物料与批次
      · 批次能带出供应商/COA/有效期（食物接触合规的关键字段）
      · 领料无批次必须进 gaps（不能静默省略 —— 少一行会被读成"没用这个料"）
      · 只读 + 空结果给明确说明
    """

    def setUp(self):
        from datetime import timedelta

        from django.utils import timezone
        from mds.models import MaterialIssue
        from wms.models import Location, MovementType, StockMovement, Warehouse

        self.user = User.objects.create_superuser("qa_trace", password="x")
        self.client.force_login(self.user)
        today = timezone.localdate()

        self.lot = MaterialLot.objects.create(
            lot_no="LOT-GLUE-A", material_code="GLUE-WB-01",
            material_name="水性胶（食品级）", category="胶粘剂",
            supplier_name="演示化工", produced_at=today - timedelta(days=20),
            expiry_at=today + timedelta(days=200), coa_no="COA-A",
            coa_ok=True, status=LotStatus.RELEASED, qty=100, unit="kg")

        self.warehouse = Warehouse.objects.create(code="WH-T", name="测试仓",
                                                 wtype="raw")
        self.loc = Location.objects.create(warehouse=self.warehouse, code="WH-T-01")

        self.issue = MaterialIssue.objects.create(
            issue_no="TL-T-001", dispatch_no="DP-T-001",
            work_order_no="WO-T-001", plan_qty=100)

        # 两条领料：一条有批次（能连到 lot），一条无批次（应进 gaps）
        StockMovement.objects.create(
            movement_no="MV-T-001", mtype=MovementType.OUTBOUND,
            material_code="GLUE-WB-01", material_name="水性胶（食品级）",
            batch_no="LOT-GLUE-A", location=self.loc, quantity=30, unit="kg",
            ref_type="material_issue", ref_no="TL-T-001")
        StockMovement.objects.create(
            movement_no="MV-T-002", mtype=MovementType.OUTBOUND,
            material_code="INK-WB-01", material_name="水性油墨",
            batch_no="", location=self.loc, quantity=5, unit="kg",
            ref_type="material_issue", ref_no="TL-T-001")

        # 成品入库（反查起点）
        StockMovement.objects.create(
            movement_no="MV-T-100", mtype=MovementType.INBOUND,
            material_code="BOX-001", material_name="彩盒",
            batch_no="FIN-LOT-001", location=self.loc, quantity=100, unit="piece",
            ref_type="work_order", ref_no="WO-T-001")

    def _get(self, qs):
        r = self.client.get("/api/v1/mdm/material-lots/trace/" + qs)
        return r.status_code, r.json()

    def test_trace_by_work_order(self):
        code, body = self._get("?wo_no=WO-T-001")
        self.assertEqual(code, 200)
        self.assertEqual(body["summary"]["orders"], 1)
        order = body["orders"][0]
        self.assertEqual(order["wo_no"], "WO-T-001")
        self.assertEqual([i["issue_no"] for i in order["issues"]], ["TL-T-001"])
        codes = {m["material_code"] for m in order["materials"]}
        self.assertEqual(codes, {"GLUE-WB-01", "INK-WB-01"})

    def test_trace_brings_lot_compliance_fields(self):
        _, body = self._get("?wo_no=WO-T-001")
        glue = next(m for m in body["orders"][0]["materials"]
                    if m["material_code"] == "GLUE-WB-01")
        self.assertIsNotNone(glue["lot"], "有批次的领料没带出批次主数据")
        self.assertEqual(glue["lot"]["supplier"], "演示化工")
        self.assertEqual(glue["lot"]["coa_no"], "COA-A")
        self.assertTrue(glue["lot"]["coa_ok"])

    def test_missing_batch_goes_to_gaps_not_silently_dropped(self):
        _, body = self._get("?wo_no=WO-T-001")
        order = body["orders"][0]
        self.assertGreaterEqual(body["summary"]["gaps"], 1)
        self.assertTrue(any("未记批次" in g for g in order["gaps"]),
                        "无批次的领料必须报进 gaps，不能静默省略")
        # 物料行仍然保留（告诉用户"用了这个料，但批次没记"）
        self.assertIn("INK-WB-01", {m["material_code"] for m in order["materials"]})

    def test_trace_by_product(self):
        code, body = self._get("?product_code=BOX-001")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(body["summary"]["orders"], 1)

    def test_empty_result_explains_why(self):
        code, body = self._get("?product_code=NO-SUCH-PRODUCT")
        self.assertEqual(code, 200)
        self.assertEqual(body["orders"], [])
        self.assertIn("没有入库记录", body.get("message", ""),
                      "空结果必须说明原因，不能只给空白")

    def test_trace_requires_a_key(self):
        code, _ = self._get("")
        self.assertEqual(code, 400, "既没工单也没成品编码应 400")

    def test_trace_is_read_only(self):
        r = self.client.post("/api/v1/mdm/material-lots/trace/", {})
        self.assertIn(r.status_code, (405, 400), "谱系查询应是只读")
