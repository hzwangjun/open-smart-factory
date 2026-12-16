"""TOC M2a 按单生产缓冲（PB）口径守卫（`dashboard/toc_buffer.py`）。

锁住规划 `docs/toc_product_roadmap.md` §3 M2a / §9.2 / §9.7 里最容易被悄悄改坏的几件事：

1. PB 单位与公式：PB = 承诺交期 − 放行时刻（小时）；穿透比 =（PB − 距交期剩余）÷ PB；
2. 三色边界 1/3 等分：绿 <1/3、黄 1/3~2/3（含两端）、红 >2/3、黑 ≥100%（到期/超期）；
3. 黑单必须计入红单占比（否则超期单从占比里漏掉）；
4. 不得用代理放行时间：没有 `released_at` 的单（哪怕 `actual_start` / `created_at` 有值）
   必须进 `no_release` 剔除，**不能参与计算**；
5. 剔除按原因分组计数且守恒（counted + 各组之和 == total）；
6. 排序：穿透比高的先做；空数据时 `red_ratio = null`（未知不是 0）并如实标出；
7. 红单原因码尚未建模 → 只报占比，不编原因。
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
import ast
from pathlib import Path

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from common.enums import Workshop
from common.tests import make_user
from dashboard import toc_buffer as tb
from mdm.models import Machine, Product, ProductCategory, ProductType
from mes.models import DispatchList, DispatchStatus, WoStatus, WorkOrder
from om.models import Customer, SalesOrder


def _aware(y, m, d, hh=0, mm=0):
    return timezone.make_aware(
        datetime(y, m, d, hh, mm), timezone.get_current_timezone())


def _record(no, released_at, due_date, status=DispatchStatus.ASSIGNED,
            **extra):
    rec = {
        "dispatch_no": no,
        "work_order_no": "QA-WO-1",
        "sales_order_no": "QA-SO-1",
        "workshop": Workshop.BAG,
        "status": status,
        "released_at": released_at,
        "due_date": due_date,
    }
    rec.update(extra)
    return rec


# ==================== 纯计算：公式 / 三色边界 / 剔除 / 排序 ====================
class PbMathTests(SimpleTestCase):
    # 2026-12-31 的承诺交期 → 截止时刻 = 2027-01-01 00:00（本地）
    DUE = date(2026, 12, 31)

    def _due_at(self):
        return tb.due_at_for(self.DUE)

    def test_pb_and_remaining_are_calendar_hours(self):
        """PB = 承诺交期 − 放行时刻；剩余 = 承诺交期 − 当前；单位小时。"""
        # 2026-12-20 交付 → 截止 2026-12-21 00:00；12-16 00:00 放行 → PB = 120h
        due = date(2026, 12, 20)
        released = _aware(2026, 12, 16)
        now = _aware(2026, 12, 17)
        out = tb.evaluate([_record("D1", released, due)], now)
        row = out["rows"][0]
        self.assertEqual(row["due_date"], "2026-12-20")
        self.assertEqual(row["due_at"], "2026-12-21T00:00:00+08:00")
        self.assertEqual(row["released_at"], "2026-12-16T00:00:00+08:00")
        self.assertEqual(row["pb_hours"], 120.0)
        self.assertEqual(row["remaining_hours"], 96.0)
        self.assertEqual(row["penetration"], 0.2)
        self.assertEqual(row["color"], "green")
        self.assertFalse(row["is_red"])
        self.assertEqual(row["priority_rank"], 1)

    def test_color_third_boundaries_inclusive(self):
        """三色 1/3 等分：绿 <1/3；黄含 1/3 与 2/3；红 >2/3；黑 >=100%。"""
        due_at = self._due_at()
        released = due_at - timedelta(hours=300)       # PB = 300h
        cases = (
            # (elapsed hours, expected penetration relation, expected color)
            (99.99, "lt_third", "green"),
            (100.0, "eq_third", "yellow"),             # 恰好 1/3 → 黄
            (200.0, "eq_two_thirds", "yellow"),        # 恰好 2/3 → 黄
            (200.01, "gt_two_thirds", "red"),
            (300.0, "eq_one", "black"),                # 恰好 100% → 黑
            (301.0, "gt_one", "black"),                # 超期 → 黑
        )
        for elapsed, label, expected in cases:
            with self.subTest(label=label):
                now = released + timedelta(hours=elapsed)
                out = tb.evaluate([_record("D1", released, self.DUE)], now)
                row = out["rows"][0]
                self.assertEqual(row["color"], expected)
                self.assertEqual(row["is_red"], expected in ("red", "black"))

        # 直接锁分类器：边界值本身（不受时间舍入影响）
        self.assertEqual(tb.classify_color(1 / 3 - 1e-9, 100.0), "green")
        self.assertEqual(tb.classify_color(1 / 3, 100.0), "yellow")
        self.assertEqual(tb.classify_color(2 / 3, 100.0), "yellow")
        self.assertEqual(tb.classify_color(2 / 3 + 1e-9, 100.0), "red")
        self.assertEqual(tb.classify_color(1.0, 1.0), "black")

    def test_nonpositive_pb_is_black_without_fabricating_ratio(self):
        """PB ≤ 0（放行不早于交期）：穿透比不可算 → None，不编数；仍是黑单。"""
        due_at = self._due_at()
        released = due_at + timedelta(hours=2)         # 放行时已过期 2h
        now = released + timedelta(hours=1)
        out = tb.evaluate([_record("D1", released, self.DUE)], now)
        row = out["rows"][0]
        self.assertIsNone(row["penetration"], "分母非正不得编一个穿透比")
        self.assertEqual(row["color"], "black")
        self.assertTrue(row["is_red"])
        self.assertIn("不可算", row["note"])
        self.assertLess(row["pb_hours"], 0)

    def test_sort_by_penetration_desc_and_rank(self):
        """排序：穿透比高的先做（红 → 黄 → 绿）。"""
        due_at = self._due_at()
        remaining_h = 50.0
        now = due_at - timedelta(hours=remaining_h)
        # 固定 now、固定交期：穿透比 = remaining_elapsed / PB
        # 选 PB 使穿透比分别为 0.2 / 0.9 / 0.5：PB = remaining / (1 - p)
        specs = (
            ("D-GREEN", 0.2),
            ("D-RED", 0.9),
            ("D-YELLOW", 0.5),
        )
        records = []
        for no, p in specs:
            pb = remaining_h / (1.0 - p)
            released = due_at - timedelta(hours=pb)
            records.append(_record(no, released, self.DUE))
        out = tb.evaluate(records, now)
        self.assertEqual([r["dispatch_no"] for r in out["rows"]],
                         ["D-RED", "D-YELLOW", "D-GREEN"])
        self.assertEqual([r["priority_rank"] for r in out["rows"]], [1, 2, 3])
        self.assertEqual([r["color"] for r in out["rows"]],
                         ["red", "yellow", "green"])
        self.assertEqual(out["summary"]["red_count"], 1)

    def test_nonpositive_pb_sorts_before_overdue_black(self):
        """PB≤0 的黑单排最前；同为黑单，超期越多越前（黑单都先于其它色）。"""
        due_at = self._due_at()
        now = due_at + timedelta(hours=10)             # 已到期 10h
        overdue = _record("D-OVERDUE", due_at - timedelta(hours=100), self.DUE)
        nonpositive = _record("D-PB0", due_at + timedelta(hours=1), self.DUE)
        out = tb.evaluate([overdue, nonpositive], now)
        self.assertEqual([r["dispatch_no"] for r in out["rows"]],
                         ["D-PB0", "D-OVERDUE"])
        self.assertTrue(all(r["color"] == "black" for r in out["rows"]))
        self.assertTrue(all(r["is_red"] for r in out["rows"]))
        self.assertEqual(out["summary"]["red_count"], 2)

    def test_exclusion_groups_mutually_exclusive_and_conserved(self):
        """剔除按原因分组计数：完工 → 缺交期 → 未放行，互斥且守恒。"""
        now = _aware(2026, 12, 16, 12)
        released = now - timedelta(hours=2)
        records = [
            _record("D-DONE-REL", released, date(2026, 12, 20),
                    status=DispatchStatus.DONE),
            # 已完工但老数据没放行时刻：只算「已完工」，不得再算「未放行」
            _record("D-DONE-NOREL", None, date(2026, 12, 20),
                    status=DispatchStatus.DONE),
            # 缺交期优先于未放行（仍只进一组）
            _record("D-NODUE", None, None, status=DispatchStatus.RUNNING),
            # 未放行：即使 actual_start / created_at 有值也不算（§9.7）
            _record("D-NOREL", None, date(2026, 12, 20),
                    status=DispatchStatus.ASSIGNED),
            _record("D-OK", released, date(2026, 12, 20),
                    status=DispatchStatus.RUNNING),
        ]
        out = tb.evaluate(records, now)
        groups = {g["code"]: g for g in out["excluded_groups"]}
        self.assertEqual(groups["completed"]["count"], 2)
        self.assertEqual(groups["no_due_date"]["count"], 1)
        self.assertEqual(groups["no_release"]["count"], 1)
        self.assertEqual([i["dispatch_no"] for i in groups["no_release"]["items"]],
                         ["D-NOREL"])
        self.assertEqual([i["dispatch_no"] for i in groups["no_due_date"]["items"]],
                         ["D-NODUE"])
        for g in out["excluded_groups"]:
            self.assertEqual(g["count"], len(g["items"]))
        summary = out["summary"]
        self.assertEqual(summary["total"], 5)
        self.assertEqual(summary["counted"], 1)
        self.assertEqual(summary["excluded_total"], 4)
        self.assertEqual(summary["counted"] + summary["excluded_total"], 5)
        self.assertEqual([r["dispatch_no"] for r in out["rows"]], ["D-OK"])
        self.assertTrue(any("缺承诺交期" in gap for gap in summary["data_gaps"]))

    def test_empty_is_unknown_not_zero(self):
        out = tb.evaluate([], _aware(2026, 12, 16, 12))
        summary = out["summary"]
        self.assertEqual(out["rows"], [])
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["counted"], 0)
        self.assertFalse(summary["has_data"])
        self.assertIsNone(summary["red_ratio"], "没有可计算的单 → 占比未知，不是 0")
        self.assertEqual(summary["red_ratio_status"], "no_data")
        self.assertEqual(summary["color_counts"],
                         {"green": 0, "yellow": 0, "red": 0, "black": 0})
        self.assertTrue(summary["data_gaps"])
        self.assertTrue(all(g["count"] == 0 for g in summary["excluded_groups"]))

    def test_red_ratio_status_bands(self):
        """红单占比目标 3~10%：低于下限 / 区间内 / 高于上限三档。"""
        now = _aware(2026, 12, 16, 12)
        due = date(2026, 12, 16)                      # 截止 12-17 00:00 → 剩余 12h

        def make(no, color):
            # 反推 released_at 使穿透比落在对应区间（PB 均 > 0）
            # 固定 now、交期截止 = now + 12h：穿透比 = elapsed / (elapsed + 12)
            if color == "green":
                elapsed = 1.0              # 1/13 ≈ 0.077 < 1/3
            elif color == "yellow":
                elapsed = 6.0              # 6/18 = 1/3
            else:                          # red
                elapsed = 30.0             # 30/42 ≈ 0.714 > 2/3
            # 固定 now：elapsed = now - released；PB = due_at - released
            released = now - timedelta(hours=elapsed)
            return _record(no, released, due)

        # 1/20 红 = 5%（目标区间内）
        recs = [make(f"R{i}", "red") for i in range(1)] + \
               [make(f"G{i}", "green") for i in range(19)]
        out = tb.evaluate(recs, now)
        self.assertEqual(out["summary"]["counted"], 20)
        self.assertEqual(out["summary"]["red_count"], 1)
        self.assertEqual(out["summary"]["red_ratio"], 0.05)
        self.assertEqual(out["summary"]["red_ratio_status"], "in_target")

        # 0/20 红 = 0% → below_target（缓冲可能偏松）
        out0 = tb.evaluate([make(f"G{i}", "green") for i in range(20)], now)
        self.assertEqual(out0["summary"]["red_ratio"], 0.0)
        self.assertEqual(out0["summary"]["red_ratio_status"], "below_target")

        # 3/20 红 = 15% → above_target（先查原因）
        recs3 = [make(f"R{i}", "red") for i in range(3)] + \
                [make(f"G{i}", "green") for i in range(17)]
        out3 = tb.evaluate(recs3, now)
        self.assertEqual(out3["summary"]["red_ratio"], 0.15)
        self.assertEqual(out3["summary"]["red_ratio_status"], "above_target")

    def test_black_counts_toward_red_ratio(self):
        """黑单（超期）必须计入红单占比，否则超期越严重占比反而越低。"""
        now = _aware(2026, 12, 16, 12)
        past_due = date(2026, 12, 15)                 # 截止 12-16 00:00 → 已到期 12h
        due_at = tb.due_at_for(past_due)
        overdue = _record("D-OVERDUE", due_at - timedelta(hours=48), past_due)
        green = _record("D-GREEN", now - timedelta(hours=1), date(2026, 12, 25))
        out = tb.evaluate([overdue, green], now)
        self.assertEqual(out["summary"]["color_counts"]["black"], 1)
        self.assertEqual(out["summary"]["red_count"], 1)
        self.assertEqual(out["summary"]["red_ratio"], 0.5)
        self.assertEqual(out["summary"]["red_ratio_status"], "above_target")

    def test_red_reason_available_empty_state_is_honest(self):
        """原因码已建模（available=True）；无红单时六类计数全 0、填写率 None。"""
        now = _aware(2026, 12, 16, 12)
        out = tb.evaluate([_record("D1", now - timedelta(hours=2),
                                   date(2026, 12, 20))], now)
        s = out["summary"]
        self.assertIs(s["red_reason_available"], True)
        self.assertEqual(s["red_count"], 0)
        self.assertEqual(s["red_reason_filled"], 0)
        self.assertIsNone(s["red_reason_fill_rate"],
                          "无红单时填写率是未知，不是 0%")
        self.assertEqual(
            s["red_reason_counts"],
            {"material_shortage": 0, "equipment_failure": 0, "changeover": 0,
             "waiting_material": 0, "no_order": 0, "planned_downtime": 0},
            "无红单时按原因计数全 0，不编原因")
        self.assertIn("没有红单", s["red_reason_note"])
        self.assertNotIn("red_reason", s["red_reason_note"])

    def test_red_reason_distribution_counts_red_and_black_only(self):
        """红单原因分布/填写率只统计红单（含黑单），非红单填的原因不入分布。"""
        due = date(2026, 12, 31)
        due_at = tb.due_at_for(due)
        now = due_at - timedelta(hours=12)          # 距交期剩余 12h
        # 穿透比 = 1 − 剩余/PB；PB=60 → 0.8 红；PB=120 → 0.9 红；PB=48 → 0.75 红
        red1 = _record("R1", due_at - timedelta(hours=60), due,
                       red_reason="material_shortage",
                       red_reason_note="等 BOPP 膜")
        red2 = _record("R2", due_at - timedelta(hours=120), due,
                       red_reason="equipment_failure")
        red3 = _record("R3", due_at - timedelta(hours=48), due)
        # 黑单（已到期）也计入红单占比 —— 其原因同样进分布
        black = _record("B1", due_at + timedelta(hours=2), due,
                        red_reason="planned_downtime")
        # 绿单：即使填了原因，也不进「红单原因分布」
        green = _record("G1", now - timedelta(hours=1), due,
                        red_reason="no_order")
        out = tb.evaluate([red1, red2, red3, black, green], now)
        s = out["summary"]
        self.assertEqual(s["color_counts"]["red"], 3)
        self.assertEqual(s["color_counts"]["black"], 1)
        self.assertEqual(s["red_count"], 4)
        self.assertEqual(s["red_reason_filled"], 3)
        self.assertEqual(s["red_reason_fill_rate"], 0.75)
        self.assertEqual(s["red_reason_counts"], {
            "material_shortage": 1, "equipment_failure": 1, "changeover": 0,
            "waiting_material": 0, "no_order": 0, "planned_downtime": 1,
        })
        self.assertIn("3 / 4", s["red_reason_note"])
        self.assertIn("75.0%", s["red_reason_note"])
        self.assertIn("还有 1 张未填", s["red_reason_note"])

        rows = {r["dispatch_no"]: r for r in out["rows"]}
        self.assertEqual(rows["R1"]["red_reason"], "material_shortage")
        self.assertEqual(rows["R1"]["red_reason_display"], "缺料")
        self.assertEqual(rows["R1"]["red_reason_note"], "等 BOPP 膜")
        self.assertEqual(rows["B1"]["red_reason_display"], "计划停机")
        self.assertEqual(rows["G1"]["red_reason_display"], "无单", "非红单也读回原因")
        self.assertIsNone(rows["R3"]["red_reason"])
        self.assertIsNone(rows["R3"]["red_reason_display"])

    def test_red_reason_none_filled_reports_zero_rate_not_unknown(self):
        """有红单但一张都没填：填写率是 0.0%（不是 None），提示目标。"""
        due = date(2026, 12, 31)
        due_at = tb.due_at_for(due)
        now = due_at - timedelta(hours=12)
        out = tb.evaluate([_record("R1", due_at - timedelta(hours=60), due)], now)
        s = out["summary"]
        self.assertEqual(s["red_count"], 1)
        self.assertEqual(s["red_reason_filled"], 0)
        self.assertEqual(s["red_reason_fill_rate"], 0.0)
        self.assertIn("0 / 1", s["red_reason_note"])
        self.assertIn("0.0%", s["red_reason_note"])

    def test_source_never_reads_proxy_timestamps(self):
        """§9.7 静态守卫：实现源码不得读取任何代理放行时间字段。

        行为测试能证明「没放行时刻的单不算」，但挡不住有人在 `_load_dispatches`
        里多取一列 `actual_start` 再在别处兜底。这里扫 AST 里的属性名与字符串
        常量（注释/文档串不是精确等于这三个词，不受影响）。
        """
        source = Path(tb.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        forbidden = {"created_at", "actual_start", "reported_at"}
        hits = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in forbidden:
                hits.append(f"属性 {node.attr} @ line {node.lineno}")
            if isinstance(node, ast.Constant) and node.value in forbidden:
                hits.append(f"字段名 {node.value!r} @ line {node.lineno}")
        self.assertEqual(hits, [], "PB 计算读取了代理放行时间字段：" + "；".join(hits))

    def test_human_facing_text_has_no_field_keys(self):
        """C-005：给人看的文案（reason / note / data_gaps）不许出现英文字段名。"""
        now = _aware(2026, 12, 16, 12)
        due_at = tb.due_at_for(date(2026, 12, 16))
        records = [
            _record("D1", None, date(2026, 12, 20)),
            _record("D2", None, None),
            _record("D3", due_at + timedelta(hours=1), date(2026, 12, 16)),
        ]
        out = tb.evaluate(records, now)
        texts = [g["reason"] for g in out["excluded_groups"]]
        texts += out["summary"]["data_gaps"]
        texts += [r["note"] for r in out["rows"] if r.get("note")]
        for text in texts:
            for bad in ("released_at", "delivery_date", "status", "penetration"):
                self.assertNotIn(bad, text, f"给人看的文案出现字段名：{text}")


# ==================== API（数据库 + 权限 + 真实端点） ====================
class TocBufferApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_superuser("qa_pb_admin", password="x")
        cls.product = Product.objects.create(
            code="QA-PB-P1", name="PB 测试成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个",
            workshop=Workshop.BAG)
        cls.customer = Customer.objects.create(code="QA-PB-C1", name="PB 客户")
        cls.machine = Machine.objects.create(
            code="QA-PB-M1", name="PB 制袋机", workshop=Workshop.BAG)

    def setUp(self):
        self.client.force_login(self.user)

    def _order(self, no, due_days=10):
        return SalesOrder.objects.create(
            order_no=no, customer=self.customer, product=self.product,
            total_qty=Decimal("100"), unit="个",
            delivery_date=timezone.localdate() + timedelta(days=due_days))

    def _wo(self, order, no, status=WoStatus.RUNNING):
        return WorkOrder.objects.create(
            wo_no=no, sales_order=order, product=self.product,
            plan_qty=Decimal("100"), status=status)

    def _dispatch(self, wo, no, status=DispatchStatus.ASSIGNED,
                  released_at="auto", machine=None, workshop=Workshop.BAG,
                  **extra):
        if released_at == "auto":
            released_at = timezone.now()
        return DispatchList.objects.create(
            dispatch_no=no, work_order=wo, workshop=workshop,
            machine=self.machine if machine is None else machine,
            plan_qty=Decimal("100"), status=status,
            released_at=released_at, **extra)

    def _get(self, url="/api/v1/dashboard/toc-buffer"):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def test_both_url_forms_route_to_same_payload(self):
        a = self._get("/api/v1/dashboard/toc-buffer")
        b = self._get("/api/v1/dashboard/toc-buffer/")
        self.assertEqual(a["summary"], b["summary"])
        self.assertEqual(a["rows"], b["rows"])

    def test_empty_state_is_honest(self):
        body = self._get()
        self.assertEqual(body["rows"], [])
        summary = body["summary"]
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["counted"], 0)
        self.assertFalse(summary["has_data"])
        self.assertIsNone(summary["red_ratio"])
        self.assertEqual(summary["red_ratio_status"], "no_data")
        self.assertTrue(summary["data_gaps"])
        self.assertEqual(body["meta"]["unit"], "dispatch")
        self.assertEqual(body["meta"]["time_basis"], "calendar_hours")
        self.assertIn("basis", body["meta"])
        self.assertTrue(body["as_of"])

    def test_released_unfinished_dispatch_is_counted(self):
        order = self._order("QA-PB-SO-OK", due_days=10)
        wo = self._wo(order, "QA-PB-WO-OK")
        now = timezone.now()
        d = self._dispatch(wo, "QA-PB-DP-OK", released_at=now - timedelta(days=2))
        body = self._get()
        self.assertEqual(len(body["rows"]), 1)
        row = body["rows"][0]
        self.assertEqual(row["dispatch_no"], "QA-PB-DP-OK")
        self.assertEqual(row["work_order_no"], "QA-PB-WO-OK")
        self.assertEqual(row["sales_order_no"], "QA-PB-SO-OK")
        self.assertEqual(row["due_date"], order.delivery_date.isoformat())
        self.assertEqual(row["released_at"], tb._iso(d.released_at))
        self.assertEqual(row["color"], "green")
        self.assertFalse(row["is_red"])
        self.assertEqual(row["priority_rank"], 1)

        due_at = tb.due_at_for(order.delivery_date)
        exp_pb = (due_at - d.released_at).total_seconds() / 3600.0
        exp_rem = (due_at - timezone.now()).total_seconds() / 3600.0
        exp_pen = (exp_pb - exp_rem) / exp_pb
        self.assertAlmostEqual(row["pb_hours"], exp_pb, delta=0.02)
        self.assertAlmostEqual(row["remaining_hours"], exp_rem, delta=0.02)
        self.assertAlmostEqual(row["penetration"], exp_pen, delta=0.002)
        summary = body["summary"]
        self.assertEqual(summary["counted"], 1)
        self.assertEqual(summary["color_counts"]["green"], 1)
        self.assertEqual(summary["red_ratio"], 0.0)
        self.assertEqual(summary["red_ratio_status"], "below_target")

    def test_red_reason_readback_on_rows_and_summary(self):
        """DB 端到端：toc-buffer 行带出原因码与中文标签，summary 给分布/填写率。"""
        # 空库时也如实：原因码已建模、无红单 → 六类计数全 0
        empty = self._get()
        self.assertIs(empty["summary"]["red_reason_available"], True)
        self.assertEqual(set(empty["summary"]["red_reason_counts"]), {
            "material_shortage", "equipment_failure", "changeover",
            "waiting_material", "no_order", "planned_downtime"})
        self.assertTrue(all(v == 0
                            for v in empty["summary"]["red_reason_counts"].values()))
        self.assertIsNone(empty["summary"]["red_reason_fill_rate"])
        self.assertIn("没有红单", empty["summary"]["red_reason_note"])

        # 红单：交期 3 天后，10 天前放行 → PB≈13.5 天、剩余≈3.5 天、穿透比≈0.74 红
        order = self._order("QA-PB-SO-RED", due_days=3)
        wo = self._wo(order, "QA-PB-WO-RED")
        now = timezone.now()
        self._dispatch(wo, "QA-PB-DP-RED1", released_at=now - timedelta(days=10),
                       red_reason="material_shortage",
                       red_reason_note="等膜",
                       red_reason_by=self.user,
                       red_reason_at=now)
        # 绿单（刚放行，填了原因也不进红单分布）
        self._dispatch(wo, "QA-PB-DP-GREEN1", released_at=now - timedelta(hours=1),
                       red_reason="no_order")
        body = self._get()
        rows = {r["dispatch_no"]: r for r in body["rows"]}
        red_row = rows["QA-PB-DP-RED1"]
        self.assertEqual(red_row["color"], "red")
        self.assertEqual(red_row["red_reason"], "material_shortage")
        self.assertEqual(red_row["red_reason_display"], "缺料")
        self.assertEqual(red_row["red_reason_note"], "等膜")
        self.assertEqual(red_row["red_reason_by_name"], self.user.username)
        self.assertIsNotNone(red_row["red_reason_at"])
        green_row = rows["QA-PB-DP-GREEN1"]
        self.assertEqual(green_row["color"], "green")
        self.assertEqual(green_row["red_reason"], "no_order")
        self.assertEqual(green_row["red_reason_display"], "无单")

        s = body["summary"]
        self.assertIs(s["red_reason_available"], True)
        self.assertEqual(s["red_count"], 1)
        self.assertEqual(s["red_reason_filled"], 1)
        self.assertEqual(s["red_reason_fill_rate"], 1.0)
        self.assertEqual(s["red_reason_counts"]["material_shortage"], 1)
        self.assertEqual(s["red_reason_counts"]["no_order"], 0,
                         "非红单填的原因不进红单原因分布")
        self.assertIn("1 / 1", s["red_reason_note"])

    def test_no_release_is_excluded_even_with_proxy_timestamps(self):
        """不得用代理字段：created_at / actual_start 有值也不算，必须进 no_release。"""
        order = self._order("QA-PB-SO-PROXY", due_days=5)
        wo = self._wo(order, "QA-PB-WO-PROXY")
        now = timezone.now()
        proxy = self._dispatch(wo, "QA-PB-DP-PROXY", status=DispatchStatus.RUNNING,
                               released_at=None,
                               actual_start=now - timedelta(hours=3))
        # 把 created_at 拨到 30 天前（若代码误用 created_at，PB 会变成负/超大）
        DispatchList.objects.filter(pk=proxy.pk).update(
            created_at=now - timedelta(days=30))
        proxy.refresh_from_db()

        body = self._get()
        self.assertEqual(body["rows"], [], "没有 released_at 的单不得进入计算")
        group = {g["code"]: g for g in body["summary"]["excluded_groups"]}
        self.assertEqual(group["no_release"]["count"], 1)
        self.assertEqual(group["no_release"]["items"][0]["dispatch_no"],
                         "QA-PB-DP-PROXY")
        self.assertEqual(body["summary"]["counted"], 0)
        self.assertIsNone(body["summary"]["red_ratio"])

    def test_pb_uses_released_at_not_actual_start_or_created_at(self):
        """放行时刻只认 released_at：PB 必须由它算出，不能是代理值。"""
        order = self._order("QA-PB-SO-REAL", due_days=8)
        wo = self._wo(order, "QA-PB-WO-REAL")
        now = timezone.now()
        released = now - timedelta(days=2)
        actual_start = now - timedelta(days=6)
        created = now - timedelta(days=20)
        d = self._dispatch(wo, "QA-PB-DP-REAL", status=DispatchStatus.RUNNING,
                           released_at=released, actual_start=actual_start)
        DispatchList.objects.filter(pk=d.pk).update(created_at=created)

        body = self._get()
        row = body["rows"][0]
        due_at = tb.due_at_for(order.delivery_date)
        exp_pb = (due_at - released).total_seconds() / 3600.0
        self.assertAlmostEqual(row["pb_hours"], exp_pb, delta=0.02)
        self.assertNotAlmostEqual(row["pb_hours"],
                                  (due_at - actual_start).total_seconds() / 3600.0,
                                  delta=1.0)
        self.assertNotAlmostEqual(row["pb_hours"],
                                  (due_at - created).total_seconds() / 3600.0,
                                  delta=1.0)
        self.assertEqual(row["released_at"], tb._iso(released))

    def test_excluded_reason_counts_and_conservation(self):
        order = self._order("QA-PB-SO-MIX", due_days=7)
        wo = self._wo(order, "QA-PB-WO-MIX")
        now = timezone.now()
        self._dispatch(wo, "D-DONE-1", status=DispatchStatus.DONE,
                       released_at=now - timedelta(days=2))
        self._dispatch(wo, "D-DONE-2", status=DispatchStatus.DONE,
                       released_at=None)
        self._dispatch(wo, "D-NOREL", status=DispatchStatus.ASSIGNED,
                       released_at=None)
        self._dispatch(wo, "D-ACTIVE", status=DispatchStatus.RUNNING,
                       released_at=now - timedelta(days=1))

        body = self._get()
        groups = {g["code"]: g for g in body["summary"]["excluded_groups"]}
        self.assertEqual(groups["completed"]["count"], 2)
        self.assertEqual(groups["no_release"]["count"], 1)
        self.assertEqual(groups["no_due_date"]["count"], 0)
        self.assertEqual([r["dispatch_no"] for r in body["rows"]], ["D-ACTIVE"])
        s = body["summary"]
        self.assertEqual(s["total"], 4)
        self.assertEqual(s["counted"], 1)
        self.assertEqual(s["excluded_total"], 3)
        self.assertEqual(s["counted"] + s["excluded_total"], s["total"])
        for g in s["excluded_groups"]:
            self.assertEqual(g["count"], len(g["items"]))
        self.assertTrue(any("尚未确认放行" in gap for gap in s["data_gaps"]))

    def test_rows_sorted_by_penetration_desc_across_db(self):
        """DB 端到端也按穿透比降序：同一交期下越早放行越靠前。"""
        order = self._order("QA-PB-SO-SORT", due_days=3)
        wo = self._wo(order, "QA-PB-WO-SORT")
        now = timezone.now()
        # 三个放行时刻：越早放行 → 穿透比越高
        self._dispatch(wo, "D-LOW", released_at=now - timedelta(hours=1))
        self._dispatch(wo, "D-HIGH", released_at=now - timedelta(hours=70))
        self._dispatch(wo, "D-MID", released_at=now - timedelta(hours=30))
        body = self._get()
        self.assertEqual([r["dispatch_no"] for r in body["rows"]],
                         ["D-HIGH", "D-MID", "D-LOW"])
        self.assertEqual([r["priority_rank"] for r in body["rows"]], [1, 2, 3])
        pens = [r["penetration"] for r in body["rows"]]
        self.assertEqual(pens, sorted(pens, reverse=True))
        self.assertTrue(body["rows"][0]["penetration"] > body["rows"][-1]["penetration"])

    def test_workshop_scope_and_explicit_filter(self):
        """车间主任只能看到本车间派工单；传不可见车间 → 403（不是空）。"""
        flexo_machine = Machine.objects.create(
            code="QA-PB-M2", name="PB 柔印机", workshop=Workshop.FLEXO)
        order = self._order("QA-PB-SO-SCOPE", due_days=7)
        wo = self._wo(order, "QA-PB-WO-SCOPE")
        now = timezone.now()
        self._dispatch(wo, "D-BAG", released_at=now - timedelta(hours=2))
        self._dispatch(wo, "D-FLEXO", released_at=now - timedelta(hours=2),
                       machine=flexo_machine, workshop=Workshop.FLEXO)

        director = make_user("qa_pb_director", workshops=(Workshop.BAG,))
        self.client.force_login(director)
        body = self._get()
        self.assertEqual([r["dispatch_no"] for r in body["rows"]], ["D-BAG"])
        self.assertEqual(body["meta"]["scope"]["workshops"], [Workshop.BAG])
        self.assertFalse(body["meta"]["scope"]["scope_full"])

        forbidden = self.client.get(
            "/api/v1/dashboard/toc-buffer?workshop=%s" % Workshop.FLEXO)
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(forbidden.json()["code"], "workshop_not_visible")

        # 超管可按车间过滤
        self.client.force_login(self.user)
        only_flexo = self._get(
            "/api/v1/dashboard/toc-buffer?workshop=%s" % Workshop.FLEXO)
        self.assertEqual([r["dispatch_no"] for r in only_flexo["rows"]],
                         ["D-FLEXO"])
        self.assertEqual(only_flexo["meta"]["scope"]["workshop"], Workshop.FLEXO)
        self.assertTrue(only_flexo["meta"]["scope"]["is_filtered"])


# ==================== M2a 写回：优先序落点 DispatchList.toc_priority ====================
class TocBufferWritebackTests(TestCase):
    """写回守卫（规划 §3 M2a「把优先序写回派工排序」）：

    1. POST /api/v1/dashboard/toc-buffer/apply/ 把本次计入单的 priority_rank
       写进 DispatchList.toc_priority（1 = 最先做），并记 toc_priority_applied_at；
    2. 幂等：重复 apply 不改值、不刷新写回时刻、written=0；
    3. 未计入（已完工/未放行）单的旧值**不被清空/改动**；
    4. 权限：只读角色 403；无派工写权限的登录账号 403 apply_forbidden；
       车间范围外的 workshop → 403 workshop_not_visible；未知车间 400；
    5. 空数据（counted=0）apply 不报错、写 0 条；
    6. 读回：GET 行带 toc_priority / toc_priority_applied_at /
       toc_priority_matches_rank（与当前 rank 不一致如实标 False）；
    7. 手调/清空：PATCH /api/v1/mes/dispatches/{id}/ 传 toc_priority 或 null，
       序列化器清零 applied_at；0/负数 400；派工列表序列化输出并支持
       ?ordering=toc_priority（NULL 排最后）。
    """

    APPLY = "/api/v1/dashboard/toc-buffer/apply/"
    LIST = "/api/v1/dashboard/toc-buffer"

    @classmethod
    def setUpTestData(cls):
        from dashboard.roles import sync_roles

        sync_roles()
        cls.admin = User.objects.create_superuser("qa_tcw_su", password="x")
        cls.planner = make_user("qa_tcw_plan", role="计划员")
        cls.bag_director = make_user("qa_tcw_bag", role="车间主任",
                                     workshops=(Workshop.BAG,))
        cls.guest = make_user("qa_tcw_guest", role="只读访客")
        cls.sales = make_user("qa_tcw_sales", role="销售员")
        cls.product = Product.objects.create(
            code="QA-TCW-P1", name="写回测试成品", category=ProductCategory.VEST,
            product_type=ProductType.FINISHED, unit="个",
            workshop=Workshop.BAG)
        cls.customer = Customer.objects.create(code="QA-TCW-C1", name="写回客户")
        cls.bag_machine = Machine.objects.create(
            code="QA-TCW-MB", name="写回制袋机", workshop=Workshop.BAG)
        cls.flexo_machine = Machine.objects.create(
            code="QA-TCW-MF", name="写回柔印机", workshop=Workshop.FLEXO)

    def setUp(self):
        self.client.force_login(self.planner)

    # ---- 夹具 ----
    def _order(self, no, due_days=10):
        return SalesOrder.objects.create(
            order_no=no, customer=self.customer, product=self.product,
            total_qty=Decimal("100"), unit="个",
            delivery_date=timezone.localdate() + timedelta(days=due_days))

    def _wo(self, order, no, status=WoStatus.RUNNING):
        return WorkOrder.objects.create(
            wo_no=no, sales_order=order, product=self.product,
            plan_qty=Decimal("100"), status=status)

    def _dispatch(self, wo, no, status=DispatchStatus.ASSIGNED,
                  released_at="auto", machine="auto", workshop=Workshop.BAG,
                  **extra):
        if released_at == "auto":
            released_at = timezone.now()
        if machine == "auto":
            machine = (self.flexo_machine if workshop == Workshop.FLEXO
                       else self.bag_machine)
        return DispatchList.objects.create(
            dispatch_no=no, work_order=wo, workshop=workshop, machine=machine,
            plan_qty=Decimal("100"), status=status,
            released_at=released_at, **extra)

    def _post_apply(self, payload=None, url=None, params=None):
        target = url or self.APPLY
        if params:
            target = target + "?" + "&".join(f"{k}={v}" for k, v in params.items())
        return self.client.post(target, payload or {},
                                content_type="application/json")

    def _get_list(self, url=None):
        r = self.client.get(url or self.LIST)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    # ---- 1. 写回 + 读回 ----
    def test_apply_writes_priority_rank_and_get_reads_back(self):
        order = self._order("QA-TCW-SO-1")
        wo = self._wo(order, "QA-TCW-WO-1")
        now = timezone.now()
        d_high = self._dispatch(wo, "QA-TCW-HIGH",
                                released_at=now - timedelta(days=3))
        d_low = self._dispatch(wo, "QA-TCW-LOW",
                               released_at=now - timedelta(hours=1))

        before = self._get_list()
        self.assertEqual([r["dispatch_no"] for r in before["rows"]],
                         ["QA-TCW-HIGH", "QA-TCW-LOW"])
        for row in before["rows"]:
            self.assertIsNone(row["toc_priority"], "写回前 toc_priority 应为空")
            self.assertIsNone(row["toc_priority_applied_at"])
            self.assertFalse(row["toc_priority_matches_rank"])

        r = self._post_apply()
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["counted"], 2)
        self.assertEqual(body["written"], 2)
        self.assertEqual(body["unchanged"], 0)
        self.assertEqual(body["excluded_untouched"], 0)
        self.assertEqual(body["missing"], 0)
        self.assertTrue(body["applied_at"])
        self.assertEqual(
            [(x["dispatch_no"], x["priority_rank"], x["previous_toc_priority"],
              x["toc_priority"], x["changed"]) for x in body["rows"]],
            [("QA-TCW-HIGH", 1, None, 1, True),
             ("QA-TCW-LOW", 2, None, 2, True)])

        d_high.refresh_from_db()
        d_low.refresh_from_db()
        self.assertEqual(d_high.toc_priority, 1)
        self.assertEqual(d_low.toc_priority, 2)
        self.assertIsNotNone(d_high.toc_priority_applied_at)
        self.assertEqual(tb._iso(d_high.toc_priority_applied_at),
                         body["applied_at"])
        self.assertEqual(tb._iso(d_low.toc_priority_applied_at),
                         body["applied_at"])

        after = self._get_list()
        rows = {r["dispatch_no"]: r for r in after["rows"]}
        self.assertEqual(rows["QA-TCW-HIGH"]["toc_priority"], 1)
        self.assertEqual(rows["QA-TCW-LOW"]["toc_priority"], 2)
        self.assertTrue(rows["QA-TCW-HIGH"]["toc_priority_matches_rank"])
        self.assertTrue(rows["QA-TCW-LOW"]["toc_priority_matches_rank"])
        self.assertEqual(rows["QA-TCW-HIGH"]["toc_priority_applied_at"],
                         body["applied_at"])
        self.assertEqual(after["rows"][0]["priority_rank"], 1)

    # ---- 2. 幂等 ----
    def test_apply_is_idempotent_and_does_not_refresh_applied_at(self):
        order = self._order("QA-TCW-SO-2")
        wo = self._wo(order, "QA-TCW-WO-2")
        now = timezone.now()
        d1 = self._dispatch(wo, "QA-TCW-I1", released_at=now - timedelta(days=2))
        d2 = self._dispatch(wo, "QA-TCW-I2", released_at=now - timedelta(hours=1))

        first = self._post_apply()
        self.assertEqual(first.status_code, 200, first.content[:400])
        self.assertEqual(first.json()["written"], 2)
        d1.refresh_from_db()
        d2.refresh_from_db()
        first_at = d1.toc_priority_applied_at
        self.assertIsNotNone(first_at)

        # 第二次走无尾斜杠别名，且不刷新写回时刻
        second = self._post_apply(
            url="/api/v1/dashboard/toc-buffer/apply")
        self.assertEqual(second.status_code, 200, second.content[:400])
        body = second.json()
        self.assertEqual(body["counted"], 2)
        self.assertEqual(body["written"], 0, "重复 apply 应写 0 条（幂等）")
        self.assertEqual(body["unchanged"], 2)
        self.assertEqual([x["changed"] for x in body["rows"]], [False, False])
        self.assertEqual([x["previous_toc_priority"] for x in body["rows"]],
                         [1, 2])

        d1.refresh_from_db()
        d2.refresh_from_db()
        self.assertEqual((d1.toc_priority, d2.toc_priority), (1, 2))
        self.assertEqual(d1.toc_priority_applied_at, first_at,
                         "值一致时不得刷新 applied_at（否则幂等不成立）")

    # ---- 3. 未计入的单不被改动 ----
    def test_excluded_rows_keep_old_toc_priority_untouched(self):
        order = self._order("QA-TCW-SO-3")
        wo = self._wo(order, "QA-TCW-WO-3")
        now = timezone.now()
        old_at = now - timedelta(days=5)

        ok = self._dispatch(wo, "QA-TCW-OK", released_at=now - timedelta(days=1))
        done = self._dispatch(wo, "QA-TCW-DONE", status=DispatchStatus.DONE,
                              released_at=now - timedelta(days=2))
        norelease = self._dispatch(wo, "QA-TCW-NOREL", status=DispatchStatus.ASSIGNED,
                                   released_at=None)
        DispatchList.objects.filter(pk__in=[ok.pk, done.pk]).update(
            toc_priority=7, toc_priority_applied_at=old_at)
        DispatchList.objects.filter(pk=done.pk).update(toc_priority=5)
        DispatchList.objects.filter(pk=norelease.pk).update(toc_priority=3)

        r = self._post_apply()
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["counted"], 1)
        self.assertEqual(body["written"], 1)
        self.assertEqual(body["excluded_untouched"], 2)
        self.assertEqual([x["dispatch_no"] for x in body["rows"]], ["QA-TCW-OK"])
        self.assertEqual(body["rows"][0]["previous_toc_priority"], 7)

        ok.refresh_from_db()
        done.refresh_from_db()
        norelease.refresh_from_db()
        self.assertEqual(ok.toc_priority, 1, "计入单应被重写为当前 rank")
        self.assertEqual(done.toc_priority, 5, "已完工单（未计入）旧值不得被清/改")
        self.assertEqual(done.toc_priority_applied_at, old_at)
        self.assertEqual(norelease.toc_priority, 3, "未放行单（未计入）旧值不得被清/改")
        self.assertIsNone(norelease.toc_priority_applied_at)

        rows = self._get_list()["rows"]
        self.assertEqual([x["dispatch_no"] for x in rows], ["QA-TCW-OK"])
        self.assertTrue(rows[0]["toc_priority_matches_rank"])

    # ---- 4. 空数据 / counted=0 ----
    def test_apply_with_no_counted_rows_writes_zero_without_error(self):
        r = self._post_apply()
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assertEqual(body["counted"], 0)
        self.assertEqual(body["written"], 0)
        self.assertEqual(body["unchanged"], 0)
        self.assertEqual(body["missing"], 0)
        self.assertEqual(body["rows"], [])
        self.assertIn("未计入", body["message"])

        # 不带 body / 不带 content-type 的裸 POST 也应正常返回（不 415/400）
        bare = self.client.post(self.APPLY)
        self.assertEqual(bare.status_code, 200, bare.content[:300])
        self.assertEqual(bare.json()["written"], 0)

        # 只有 excluded（未放行）时也不报错、不写、不清理它的旧值
        order = self._order("QA-TCW-SO-4")
        wo = self._wo(order, "QA-TCW-WO-4")
        pending = self._dispatch(wo, "QA-TCW-PENDING",
                                 status=DispatchStatus.PENDING, released_at=None)
        DispatchList.objects.filter(pk=pending.pk).update(toc_priority=4)

        r2 = self._post_apply()
        self.assertEqual(r2.status_code, 200, r2.content[:400])
        body2 = r2.json()
        self.assertEqual(body2["counted"], 0)
        self.assertEqual(body2["written"], 0)
        self.assertEqual(body2["excluded_untouched"], 1)
        pending.refresh_from_db()
        self.assertEqual(pending.toc_priority, 4)

    # ---- 5. 权限 ----
    def test_apply_requires_dispatch_write_permission(self):
        order = self._order("QA-TCW-SO-5")
        wo = self._wo(order, "QA-TCW-WO-5")
        d = self._dispatch(wo, "QA-TCW-PERM", released_at=timezone.now() - timedelta(days=1))

        # 只读访客：DenyReadonlyRoleWrites 先拦（POST 403），GET 仍可读
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(self.LIST).status_code, 200)
        r = self._post_apply()
        self.assertEqual(r.status_code, 403, r.content[:300])
        d.refresh_from_db()
        self.assertIsNone(d.toc_priority, "只读角色的 apply 不得写入")

        # 已登录但无派工写权限（销售员）：403 apply_forbidden
        self.client.force_login(self.sales)
        self.assertEqual(self.client.get(self.LIST).status_code, 200)
        r = self._post_apply()
        self.assertEqual(r.status_code, 403, r.content[:300])
        body = r.json()
        self.assertEqual(body["code"], "apply_forbidden")
        self.assertIsNone(body["data"])
        self.assertIn("权限", body["message"])
        d.refresh_from_db()
        self.assertIsNone(d.toc_priority, "无派工写权限的账号不得写入")

        # 未登录：401/403，不写入
        self.client.logout()
        r = self._post_apply()
        self.assertIn(r.status_code, (401, 403))
        d.refresh_from_db()
        self.assertIsNone(d.toc_priority)

        # 有派工写权限的计划员：200 且写入
        self.client.force_login(self.planner)
        r = self._post_apply()
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["written"], 1)
        d.refresh_from_db()
        self.assertEqual(d.toc_priority, 1)

    def test_apply_respects_workshop_visibility_and_unknown_workshop(self):
        order = self._order("QA-TCW-SO-6")
        wo = self._wo(order, "QA-TCW-WO-6")
        now = timezone.now()
        d_bag = self._dispatch(wo, "QA-TCW-BAG",
                               released_at=now - timedelta(hours=2))
        d_flexo = self._dispatch(wo, "QA-TCW-FLEXO", workshop=Workshop.FLEXO,
                                 released_at=now - timedelta(hours=2))

        # 制袋车间主任：写别车间 → 403 workshop_not_visible，且不写任何行
        self.client.force_login(self.bag_director)
        r = self._post_apply({"workshop": Workshop.FLEXO})
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertEqual(r.json()["code"], "workshop_not_visible")
        d_bag.refresh_from_db()
        d_flexo.refresh_from_db()
        self.assertIsNone(d_bag.toc_priority)
        self.assertIsNone(d_flexo.toc_priority)

        # 不传 workshop：只算/只写自己车间，别车间不动
        r = self._post_apply()
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["counted"], 1)
        self.assertEqual(body["written"], 1)
        self.assertEqual(body["scope"]["workshops"], [Workshop.BAG])
        self.assertEqual(body["rows"][0]["dispatch_no"], "QA-TCW-BAG")
        d_bag.refresh_from_db()
        d_flexo.refresh_from_db()
        self.assertEqual(d_bag.toc_priority, 1)
        self.assertIsNone(d_flexo.toc_priority)

        # 管理层（计划员）带 ?workshop=flexo：只写 flexo、序位在 flexo 内从 1 起
        self.client.force_login(self.planner)
        r = self._post_apply(params={"workshop": Workshop.FLEXO})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["counted"], 1)
        self.assertEqual(body["written"], 1)
        self.assertEqual(body["scope"]["workshop"], Workshop.FLEXO)
        self.assertTrue(body["scope"]["is_filtered"])
        self.assertEqual(body["rows"][0]["dispatch_no"], "QA-TCW-FLEXO")
        self.assertEqual(body["rows"][0]["toc_priority"], 1)
        d_bag.refresh_from_db()
        d_flexo.refresh_from_db()
        self.assertEqual(d_bag.toc_priority, 1, "带 workshop 过滤时不得改别车间")
        self.assertEqual(d_flexo.toc_priority, 1)

        # 未知车间码 → 400（不当作空范围静默成功）
        r = self._post_apply({"workshop": "no_such_shop"})
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertEqual(r.json()["code"], "unknown_workshop")

        # 超管可按 body workshop 指定车间
        self.client.force_login(self.admin)
        r = self._post_apply({"workshop": Workshop.BAG})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["counted"], 1)
        self.assertEqual(r.json()["written"], 0)
        self.assertEqual(r.json()["unchanged"], 1)

    # ---- 6. 手调 / 清空 ----
    def test_manual_patch_adjusts_or_clears_toc_priority(self):
        order = self._order("QA-TCW-SO-7")
        wo = self._wo(order, "QA-TCW-WO-7")
        now = timezone.now()
        d1 = self._dispatch(wo, "QA-TCW-M1", released_at=now - timedelta(days=3))
        d2 = self._dispatch(wo, "QA-TCW-M2", released_at=now - timedelta(hours=1))
        self.assertEqual(self._post_apply().status_code, 200)
        d1.refresh_from_db()
        self.assertEqual(d1.toc_priority, 1)
        self.assertIsNotNone(d1.toc_priority_applied_at)

        url = f"/api/v1/mes/dispatches/{d1.pk}/"
        # 手调为更大的序位：applied_at 清零（不再是 TOC 写回值）
        r = self.client.patch(url, {"toc_priority": 5}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        data = r.json()
        self.assertEqual(data["toc_priority"], 5)
        self.assertIsNone(data["toc_priority_applied_at"])
        d1.refresh_from_db()
        self.assertEqual(d1.toc_priority, 5)
        self.assertIsNone(d1.toc_priority_applied_at)

        rows = {x["dispatch_no"]: x for x in self._get_list()["rows"]}
        self.assertEqual(rows["QA-TCW-M1"]["toc_priority"], 5)
        self.assertFalse(rows["QA-TCW-M1"]["toc_priority_matches_rank"])
        self.assertTrue(rows["QA-TCW-M2"]["toc_priority_matches_rank"])

        # 清空（null）
        r = self.client.patch(url, {"toc_priority": None}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIsNone(r.json()["toc_priority"])
        d1.refresh_from_db()
        self.assertIsNone(d1.toc_priority)
        rows = {x["dispatch_no"]: x for x in self._get_list()["rows"]}
        self.assertIsNone(rows["QA-TCW-M1"]["toc_priority"])
        self.assertFalse(rows["QA-TCW-M1"]["toc_priority_matches_rank"])

        # 0 / 负数不是合法序位 → 400，不写库
        for bad in (0, -2):
            r = self.client.patch(url, {"toc_priority": bad},
                                  content_type="application/json")
            self.assertEqual(r.status_code, 400, f"{bad}: {r.content[:300]}")
        d1.refresh_from_db()
        self.assertIsNone(d1.toc_priority)

        # 再 apply：人工清空/改过的单被写回为当前 rank，applied_at 恢复
        self.assertEqual(self._post_apply().json()["written"], 1)
        d1.refresh_from_db()
        d2.refresh_from_db()
        self.assertEqual(d1.toc_priority, 1)
        self.assertIsNotNone(d1.toc_priority_applied_at)
        self.assertEqual(d2.toc_priority, 2)

        # 不带 toc_priority 的 PATCH 不动写回值与写回时刻
        applied_at = d1.toc_priority_applied_at
        r = self.client.patch(url, {"remark": "只改备注"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        d1.refresh_from_db()
        self.assertEqual(d1.toc_priority, 1)
        self.assertEqual(d1.toc_priority_applied_at, applied_at)

    # ---- 7. 派工列表：暴露字段 + 按 toc_priority 排序 ----
    def test_dispatch_list_exposes_and_orders_by_toc_priority(self):
        order = self._order("QA-TCW-SO-8")
        wo = self._wo(order, "QA-TCW-WO-8")
        now = timezone.now()
        d_a = self._dispatch(wo, "QA-TCW-ORD-A", released_at=now - timedelta(hours=1))
        d_b = self._dispatch(wo, "QA-TCW-ORD-B", released_at=now - timedelta(hours=1))
        d_c = self._dispatch(wo, "QA-TCW-ORD-C", released_at=now - timedelta(hours=1))
        DispatchList.objects.filter(pk=d_a.pk).update(toc_priority=3)
        DispatchList.objects.filter(pk=d_b.pk).update(toc_priority=1)
        DispatchList.objects.filter(pk=d_c.pk).update(toc_priority=None)

        self.client.force_login(self.admin)
        r = self.client.get("/api/v1/mes/dispatches/", {"ordering": "toc_priority"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()["results"]
        self.assertEqual([x["dispatch_no"] for x in rows],
                         ["QA-TCW-ORD-B", "QA-TCW-ORD-A", "QA-TCW-ORD-C"],
                         "按 toc_priority 升序（1 最先），NULL 排最后")
        for row in rows:
            self.assertIn("toc_priority", row)
            self.assertIn("toc_priority_applied_at", row)
        self.assertEqual([x["toc_priority"] for x in rows], [1, 3, None])

        # 反向
        r = self.client.get("/api/v1/mes/dispatches/", {"ordering": "-toc_priority"})
        self.assertEqual([x["dispatch_no"] for x in r.json()["results"]],
                         ["QA-TCW-ORD-A", "QA-TCW-ORD-B", "QA-TCW-ORD-C"])

        # 不传 ordering 仍按 -id（不改既有列表顺序）
        r = self.client.get("/api/v1/mes/dispatches/")
        self.assertEqual([x["dispatch_no"] for x in r.json()["results"]],
                         ["QA-TCW-ORD-C", "QA-TCW-ORD-B", "QA-TCW-ORD-A"])
