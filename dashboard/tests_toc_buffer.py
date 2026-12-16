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

    def test_red_reason_not_fabricated(self):
        """当前没有红单原因码字段 → 只报占比，不输出伪造原因。"""
        now = _aware(2026, 12, 16, 12)
        out = tb.evaluate([_record("D1", now - timedelta(hours=2),
                                   date(2026, 12, 20))], now)
        self.assertIs(out["summary"]["red_reason_available"], False)
        self.assertNotIn("red_reason_counts", out["summary"])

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
