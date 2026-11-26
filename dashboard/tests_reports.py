"""报表壳后端回归测试（dashboard/reports.py）。

守什么
------
契约 `docs/report_contract.md` 是唯一来源，本文件按 §1/§2 逐条钉：

1. **响应结构**：report/kpis/blocks/warnings 的必备字段、KPI 固定 7/6 个且顺序固定、
   每个 KPI/block 都带 definition（前端不自己写业务定义）。
2. **未知 code → 404**，且响应体就是 `{"detail": "未知报表"}`（不能是空报表：
   空报表与"这个 code 不存在"长得一样，前端分不清）。
3. **days 夹取**：默认 30、夹 1..365、非数字回落 30、绝不 500。
4. **车间隔离**：受限账号只看到本车间（+全厂共用 R0），看不到别车间；
   未授权任何车间 → 0，而不是全量。夹具与登录方式照 dashboard/tests.py。
5. **空窗口不 500**：没有任何库存/流水/工单时，页面结构仍完整，
   0 就显示 0，不可算的比率显示 null + hint（null 与 0 是两件事）。
6. **混单位**：数量可以求和但必须 `flags=["mixed_unit"]` + warning；
   达成率 / 周转天数这类比率一律 value=null、status="unknown"、hint 有说明。
7. **口径只有一份**：reports.py 必须复用 counts_for_wo_output / last_step_ids /
   visible_work_orders / scope_by_work_order / workshop_map / achievement_by_unit，
   不许自己手写"末道工序比较"（那是 6 倍产量 bug 的病根，见 tests_charts.py）。
8. **CSV 导出（v1.2）**：`?format=csv` 与页面**同一份 payload**（行数按摊法算得出），
   UTF-8 BOM 开头、`text/csv`、附件名 ASCII；未知 code 仍 404，`format=别的值` 仍 JSON。
9. **呆滞阈值可配置（v1.2）**：优先级 URL > SiteConfig > 常量 30；来源随响应下发；
   配置读不出来时回落 30 而不是 500；写配置只有管理员能改，非法值 400 不静默夹取。
10. **契约 ↔ 实现同步（v1.2，2026-10-30）**：`docs/report_contract.md` 是唯一契约，
    它的版本号、点名的字段/端点/CSV 声明必须与真实响应/路由对齐，**两个方向都守**。
    只写"改字段先改契约"这句话挡不住 —— 那一次真的倒挂了，所以补了会红的 `ReportContractSyncTests`。

测试环境：`manage.py test dashboard.tests_reports --noinput`（.venv）。
"""

import csv
import datetime
import io
import pathlib
import re
import subprocess
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.template import TemplateDoesNotExist
from django.template.loader import get_template
from django.test import TestCase
from django.urls import resolve, reverse
from django.utils import timezone

from common.models import SiteConfig, UserWorkshop
from common.tests import BAG, FLEXO, WorldMixin, make_user, make_work_order
from dashboard.roles import sync_roles
from mes.models import ReportRecord, WoStatus, WorkOrder
from wms.models import Inventory, MovementType, StockMovement

REPORT_KEYS = {"code", "title", "subtitle", "period", "generated_at",
               "scope", "definitions"}
# 2026-10-29 新增的两个**按报表不同**的头部字段（契约 docs/report_contract.md）：
#   warehouse  → stale_days（呆滞阈值）
#   production → plan_window_basis（计划量窗口基准）
REPORT_KEYS_WAREHOUSE = REPORT_KEYS | {"stale_days"}
REPORT_KEYS_PRODUCTION = REPORT_KEYS | {"plan_window_basis"}
KPI_KEYS = {"key", "label", "value", "unit", "status", "definition",
            "hint", "flags"}
BLOCK_KEYS = {"kind", "key", "title", "unit", "definition", "flags"}

# 契约 §2：两张报表的 KPI / block 固定顺序（顺序即展示顺序）
WAREHOUSE_KPIS = ["total_qty", "sku_count", "warehouse_count", "inbound_qty",
                  "outbound_qty", "turnover_days", "stale_sku_count"]
WAREHOUSE_BLOCKS = ["io_trend", "stock_by_warehouse", "stale_materials"]
PRODUCTION_KPIS = ["plan_qty", "good_qty", "scrap_qty", "finished_wo",
                   "achievement_rate", "reported_qty"]
PRODUCTION_BLOCKS = ["output_trend", "workshop_achievement", "by_unit",
                     "scrap_top"]

URL_WAREHOUSE = "/api/v1/reports/warehouse/"
URL_PRODUCTION = "/api/v1/reports/production/"
# v1.2：呆滞阈值的站点配置（不是报表 code，所以放在 `<str:code>/` 之前注册）
URL_SETTINGS = "/api/v1/reports/settings/"


# ============================================================
# 夹具工具
# ============================================================
def login_as(client, username, role=None, workshops=(), superuser=False):
    """建账号并登录。**必须用 force_login**（不是 force_authenticate）。

    原因见 common/tests.py::AuthMethodScopeTests：WorkshopScopeMiddleware 跑在
    DRF 认证之前，force_authenticate 会让中间件把用户看成 AnonymousUser，
    于是 scoped() 返回空集 —— 用它测"越权应被拒"会得到假绿。
    """
    sync_roles()
    user = make_user(username, role=role, workshops=workshops,
                     superuser=superuser)
    client.force_login(user)
    return user


def make_inventory(location, material_code, qty, unit="kg", name="",
                   workshop=""):
    return Inventory.objects.create(
        material_code=material_code, material_name=name or material_code,
        location=location, quantity=Decimal(str(qty)), unit=unit,
        workshop=workshop)


def make_movement(movement_no, mtype, material_code, location, qty,
                  unit="kg", workshop="", when=None):
    """建一条库存流水；when 用于把 created_at 挪到窗口外（auto_now_add 不能直接传）。"""
    mv = StockMovement.objects.create(
        movement_no=movement_no, mtype=mtype, material_code=material_code,
        location=location, quantity=Decimal(str(qty)), unit=unit,
        workshop=workshop)
    if when is not None:
        StockMovement.objects.filter(pk=mv.pk).update(created_at=when)
    return mv


def set_unit(product, unit):
    """改产品计量单位（WorldMixin 的夹具产品默认单位不一定适合本文件）。"""
    from mdm.models import Product

    Product.objects.filter(pk=product.pk).update(unit=unit)
    product.refresh_from_db()
    return product


def move_created_at(wo, when):
    """把工单创建时间挪出/挪入窗口。

    `created_at` 是 `auto_now_add`：create() 时传不进去，只能在落库后 update。
    用来构造"plan_start 与 created_at 不在同一窗口"的用例。
    """
    WorkOrder.objects.filter(pk=wo.pk).update(created_at=when)
    return wo


def days_ago(n):
    """n 天前的 aware datetime（东八区当前时刻往前推）。"""
    return timezone.localtime() - datetime.timedelta(days=n)


class ReportAssertMixin:
    """契约 §1 的结构断言，供各用例复用。"""

    def assert_report_envelope(self, body, code):
        self.assertEqual(set(body), {"report", "kpis", "blocks", "warnings"},
                         f"顶层字段不符契约：{sorted(body)}")
        report = body["report"]
        expect_keys = (REPORT_KEYS_WAREHOUSE if code == "warehouse"
                       else REPORT_KEYS_PRODUCTION)
        self.assertTrue(expect_keys <= set(report),
                        f"report 缺字段：{expect_keys - set(report)}")
        self.assertEqual(report["code"], code)
        self.assertTrue(report["title"])
        self.assertTrue(report["subtitle"])

        # 按报表不同的两个头部字段（2026-10-29 新增，契约 docs/report_contract.md）
        if code == "warehouse":
            self.assertIsInstance(report["stale_days"], int)
            self.assertGreaterEqual(report["stale_days"], 1)
            self.assertLessEqual(report["stale_days"], 365)
            # v1.2：阈值来源必须跟着值一起下发（否则用户不知道 45 是谁设的）
            self.assertIn(report["stale_days_source"],
                          ("query", "site", "default"))
            self.assertTrue(report["stale_days_source_label"],
                            "来源要有中文文案（前端不维护第二份映射表）")
            self.assertNotIn("plan_window_basis", report,
                             "plan_window_basis 只属于生产报表")
        else:
            self.assertEqual(report["plan_window_basis"], "plan_start",
                             "生产报表必须声明计划量窗口基准")
            self.assertNotIn("stale_days", report,
                             "stale_days 只属于仓储报表（生产忽略该参数）")

        period = report["period"]
        self.assertEqual(set(period), {"days", "start", "end"})
        self.assertGreaterEqual(period["days"], 1)
        self.assertLessEqual(period["days"], 365)
        self.assertEqual(period["end"], timezone.localdate().strftime("%Y-%m-%d"),
                         "窗口终点必须是今天（含今天）")
        start = datetime.date.fromisoformat(period["start"])
        end = datetime.date.fromisoformat(period["end"])
        self.assertEqual((end - start).days, period["days"] - 1)

        self.assertTrue(report["generated_at"].endswith("+08:00"),
                        "generated_at 必须是东八区带偏移的 ISO 时间")

        scope = report["scope"]
        self.assertEqual(set(scope), {"all", "workshops", "labels"})
        self.assertIsInstance(scope["all"], bool)
        self.assertIsInstance(scope["workshops"], list)
        self.assertIsInstance(scope["labels"], list)
        self.assertEqual(len(scope["workshops"]), len(scope["labels"]))
        if scope["all"]:
            self.assertEqual(scope["workshops"], [])
            self.assertEqual(scope["labels"], [])

        self.assertTrue(report["definitions"], "页面顶部口径区不能为空")
        for d in report["definitions"]:
            self.assertEqual(set(d), {"key", "label", "unit", "formula"})
            self.assertTrue(d["label"])
            self.assertTrue(d["formula"], "每条口径必须有中文公式说明")

        self._assert_kpis(body["kpis"])
        self._assert_blocks(body["blocks"])
        self._assert_warnings(body["warnings"])

    def _assert_kpis(self, kpis):
        self.assertTrue(kpis, "KPI 不能为空")
        for kpi in kpis:
            self.assertTrue(KPI_KEYS <= set(kpi),
                            f"KPI {kpi.get('key')} 缺字段：{KPI_KEYS - set(kpi)}")
            self.assertIn(kpi["status"], ("ok", "empty", "unknown"))
            self.assertTrue(kpi["definition"], f"{kpi['key']} 缺中文口径")
            self.assertIsInstance(kpi["flags"], list)
            if kpi["status"] != "ok":
                # 契约 §1：status != ok 时 hint 必填（给用户可执行的解释）
                self.assertTrue(kpi["hint"], f"{kpi['key']} 非 ok 却没有 hint")
            if kpi["status"] == "unknown":
                # 契约 §0：不可算就是 null，不许用 0 冒充
                self.assertIsNone(kpi["value"],
                                  f"{kpi['key']} 标了 unknown 却给了数值")

    def _assert_blocks(self, blocks):
        self.assertTrue(blocks, "blocks 不能为空")
        for block in blocks:
            self.assertTrue(BLOCK_KEYS <= set(block),
                            f"block {block.get('key')} 缺字段："
                            f"{BLOCK_KEYS - set(block)}")
            self.assertTrue(block["definition"],
                            f"{block['key']} 缺中文口径")
            self.assertIsInstance(block["flags"], list)
            kind = block["kind"]
            self.assertIn(kind, ("trend", "bars", "table"))
            if kind == "trend":
                self.assertIsInstance(block["x"], list)
                self.assertIsInstance(block["series"], list)
                for s in block["series"]:
                    self.assertTrue({"name", "data", "type"} <= set(s))
                    self.assertEqual(len(s["data"]), len(block["x"]),
                                     "trend 每个系列必须与 X 轴等长（缺失日要补 0）")
            elif kind == "bars":
                self.assertIsInstance(block["items"], list)
                for item in block["items"]:
                    self.assertTrue({"label", "sublabel", "value"} <= set(item))
                    if item["value"] is not None:
                        self.assertIsInstance(item["value"], (int, float))
            else:
                self.assertIsInstance(block["columns"], list)
                self.assertIsInstance(block["rows"], list)
                col_keys = {c["key"] for c in block["columns"]}
                self.assertTrue(col_keys, "table 必须有列定义")
                for row in block["rows"]:
                    self.assertTrue(col_keys <= set(row),
                                    f"{block['key']} 行缺列：{col_keys - set(row)}")

    def _assert_warnings(self, warnings):
        self.assertIsInstance(warnings, list)
        for w in warnings:
            self.assertEqual(set(w), {"code", "severity", "message"})
            self.assertIn(w["severity"], ("info", "warn", "danger"))
            self.assertTrue(w["message"])

    # ---------- 取一个 KPI / block 的小工具 ----------
    def kpi(self, body, key):
        for k in body["kpis"]:
            if k["key"] == key:
                return k
        self.fail(f"报表里没有 KPI {key}")

    def block(self, body, key):
        for b in body["blocks"]:
            if b["key"] == key:
                return b
        self.fail(f"报表里没有 block {key}")


# ============================================================
# 1. 结构 / 固定内容 / 未知 code / 鉴权
# ============================================================
class ReportSchemaTests(ReportAssertMixin, WorldMixin, TestCase):
    """契约 §1/§2：结构稳定 + 两张报表的固定 KPI/块清单与顺序。"""

    def setUp(self):
        self.user = login_as(self.client, "qa_rpt_mgr", superuser=True)

    def test_warehouse_schema_and_fixed_kpis(self):
        r = self.client.get(URL_WAREHOUSE)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assert_report_envelope(body, "warehouse")
        self.assertEqual([k["key"] for k in body["kpis"]], WAREHOUSE_KPIS,
                         "KPI 顺序就是展示顺序，不能改")
        self.assertEqual([b["key"] for b in body["blocks"]], WAREHOUSE_BLOCKS)

    def test_production_schema_and_fixed_kpis(self):
        r = self.client.get(URL_PRODUCTION)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assert_report_envelope(body, "production")
        self.assertEqual([k["key"] for k in body["kpis"]], PRODUCTION_KPIS)
        self.assertEqual([b["key"] for b in body["blocks"]], PRODUCTION_BLOCKS)

    def test_unknown_code_is_404_with_contract_body(self):
        r = self.client.get("/api/v1/reports/nope/")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json(), {"detail": "未知报表"},
                         "未知 code 的响应体必须与契约 §3 一字不差")

    def test_requires_login(self):
        self.client.logout()
        for url in (URL_WAREHOUSE, URL_PRODUCTION):
            r = self.client.get(url)
            self.assertIn(r.status_code, (401, 403),
                          f"未登录访问 {url} 返回 {r.status_code}")

    def test_readonly_role_can_read(self):
        """只读角色能读（契约 §3：登录态 + 只读角色可读，与 charts 一致）。"""
        login_as(self.client, "qa_rpt_guest", "只读访客")
        r = self.client.get(URL_WAREHOUSE)
        self.assertEqual(r.status_code, 200, r.content[:300])

    def test_urls_are_contract_paths(self):
        self.assertEqual(reverse("report-page"), "/app/report/")
        self.assertEqual(reverse("api-report", args=["warehouse"]),
                         "/api/v1/reports/warehouse/")


# ============================================================
# 2. days 参数夹取 / 回落
# ============================================================
class ReportDaysTests(ReportAssertMixin, WorldMixin, TestCase):
    """契约 §3：days 默认 30，夹 1..365；非法值回落 30，不许 500。"""

    def setUp(self):
        login_as(self.client, "qa_rpt_days", superuser=True)

    def test_days_clamped_and_invalid_falls_back(self):
        cases = {
            None: 30,        # 不传 = 默认 30
            "abc": 30,       # 非数字 = 回落 30
            "": 30,          # 空串 = 回落 30
            "0": 1,          # 下夹到 1
            "-5": 1,
            "366": 365,      # 上夹到 365
            "999999": 365,
            "7": 7,          # 合法值原样
            "365": 365,
        }
        for raw, expect in cases.items():
            with self.subTest(days=raw):
                params = {} if raw is None else {"days": raw}
                r = self.client.get(URL_WAREHOUSE, params)
                self.assertEqual(r.status_code, 200, r.content[:300])
                body = r.json()
                self.assertEqual(body["report"]["period"]["days"], expect)
                # 补零后的趋势必须与窗口天数等长（少了就是"漏补 0"）
                trend = self.block(body, "io_trend")
                self.assertEqual(len(trend["x"]), expect)

    def test_days_applies_to_production_too(self):
        r = self.client.get(URL_PRODUCTION, {"days": "3"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["report"]["period"]["days"], 3)
        self.assertEqual(len(self.block(body, "output_trend")["x"]), 3)


# ============================================================
# 3. 空窗口：不 500，0 与 null 严格区分
# ============================================================
class ReportEmptyDataTests(ReportAssertMixin, WorldMixin, TestCase):
    """没有任何库存/流水/工单时：结构完整、0 就是 0、不可算就是 null。"""

    def setUp(self):
        login_as(self.client, "qa_rpt_empty", superuser=True)

    def test_warehouse_empty_window(self):
        r = self.client.get(URL_WAREHOUSE)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assert_report_envelope(body, "warehouse")

        total = self.kpi(body, "total_qty")
        self.assertEqual(total["value"], 0)          # 0 就是 0
        self.assertEqual(total["status"], "empty")   # 但确实没有数据
        self.assertTrue(total["hint"])

        turnover = self.kpi(body, "turnover_days")
        self.assertIsNone(turnover["value"], "无出库时分母为 0，必须 null 不是 0")
        self.assertEqual(turnover["status"], "unknown")
        self.assertIn("estimated", turnover["flags"])

        codes = {w["code"] for w in body["warnings"]}
        self.assertIn("no_data", codes, "空窗口必须有 no_data 提示")

        # 趋势块：每一天都在，值全 0（不补零会连错点）
        trend = self.block(body, "io_trend")
        self.assertEqual(len(trend["x"]), 30)
        for s in trend["series"]:
            self.assertTrue(all(v == 0 for v in s["data"]))

    def test_production_empty_window(self):
        r = self.client.get(URL_PRODUCTION)
        self.assertEqual(r.status_code, 200, r.content[:400])
        body = r.json()
        self.assert_report_envelope(body, "production")
        self.assertEqual(self.kpi(body, "plan_qty")["value"], 0)
        self.assertEqual(self.kpi(body, "plan_qty")["status"], "empty")
        rate = self.kpi(body, "achievement_rate")
        self.assertIsNone(rate["value"])
        self.assertEqual(rate["status"], "unknown")
        self.assertTrue(rate["hint"])
        self.assertIn("no_data", {w["code"] for w in body["warnings"]})


# ============================================================
# 4. 混合单位：数量可加 + flags/warning；比率类一律 null
# ============================================================
class ReportMixedUnitTests(ReportAssertMixin, WorldMixin, TestCase):
    """契约 §0 铁律：跨单位数量可求和但必须标记；比率类（达成率/周转）给 null。"""

    def setUp(self):
        login_as(self.client, "qa_rpt_mixed", superuser=True)

    def test_warehouse_mixed_unit_flags_and_turnover_null(self):
        make_inventory(self.loc_finished, "QA-MIX-1", 100, unit="kg")
        make_inventory(self.loc_finished, "QA-MIX-2", 50, unit="个")

        body = self.client.get(URL_WAREHOUSE).json()
        total = self.kpi(body, "total_qty")
        self.assertEqual(total["value"], 150)
        self.assertIn("mixed_unit", total["flags"],
                      "跨单位求和必须带 flags=mixed_unit")
        self.assertTrue(total["hint"], "混单位时 hint 要说明不可换算")

        turnover = self.kpi(body, "turnover_days")
        self.assertIsNone(turnover["value"],
                          "混单位时周转天数必须 null（不许硬算）")
        self.assertEqual(turnover["status"], "unknown")
        self.assertTrue(turnover["hint"])
        self.assertIn("mixed_unit", turnover["flags"])

        warnings = {w["code"] for w in body["warnings"]}
        self.assertIn("mixed_unit", warnings)

    def test_production_mixed_unit_achievement_is_unknown(self):
        set_unit(self.p_flexo, "个")
        set_unit(self.p_bag, "kg")
        make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                        status=WoStatus.RUNNING, good_qty=Decimal("50"))
        make_work_order(self.order_bag, BAG, plan_qty="200",
                        status=WoStatus.RUNNING, good_qty=Decimal("100"))

        body = self.client.get(URL_PRODUCTION).json()
        plan = self.kpi(body, "plan_qty")
        self.assertEqual(plan["value"], 300)     # 数量直接求和（既有做法）
        self.assertIn("mixed_unit", plan["flags"])

        rate = self.kpi(body, "achievement_rate")
        self.assertIsNone(rate["value"],
                          "跨单位达成率必须 null —— 不能把 个 和 kg 相加后相除")
        self.assertEqual(rate["status"], "unknown")
        self.assertIn("mixed_unit", rate["flags"])
        self.assertTrue(rate["hint"])
        self.assertIn("mixed_unit", {w["code"] for w in body["warnings"]})

        by_unit = self.block(body, "by_unit")
        self.assertEqual(len(by_unit["rows"]), 2, "两种单位应各有 1 行")
        self.assertIn("mixed_unit", by_unit["flags"])
        # 单单位内部的达成率仍然有意义（不能被一刀切砍掉）
        for row in by_unit["rows"]:
            self.assertEqual(row["rate"], 50.0)

    def test_single_unit_achievement_has_value(self):
        set_unit(self.p_flexo, "个")
        set_unit(self.p_bag, "个")
        make_work_order(self.order_flexo, FLEXO, plan_qty="100",
                        status=WoStatus.RUNNING, good_qty=Decimal("50"))
        make_work_order(self.order_bag, BAG, plan_qty="200",
                        status=WoStatus.RUNNING, good_qty=Decimal("100"))
        body = self.client.get(URL_PRODUCTION).json()
        rate = self.kpi(body, "achievement_rate")
        self.assertEqual(rate["status"], "ok")
        self.assertEqual(rate["value"], 50.0,
                         "单单位时 150/300 = 50%，必须给出真实值")
        self.assertEqual(rate["flags"], [])


# ============================================================
# 4.5 生产报表计划量窗口：plan_start 优先，缺失回退 created_at（2026-10-29）
# ============================================================
class ReportPlanWindowTests(ReportAssertMixin, WorldMixin, TestCase):
    """计划量窗口基准从 created_at 改成 plan_start 的回归网。

    规则（契约 docs/report_contract.md §2 production）：
      · `plan_start` 落在窗口 → 计入；
      · `plan_start` 为空 → 回退 `created_at` 并计入，同时发 `plan_start_missing`
        （severity=info）—— 静默丢单比错算更难发现；
      · 两者都不在窗口 → 不计。
    同一批工单必须同时决定 plan_qty/good_qty/scrap_qty/达成率 —— 否则分子分母
    不是同一批工单，达成率毫无意义。
    """

    def setUp(self):
        login_as(self.client, "qa_rpt_planwin", superuser=True)

    def _wo(self, order, ws, plan="100", good="60", scrap="5",
            plan_start=None, created_days_ago=None):
        wo = make_work_order(
            order, ws, plan_qty=plan, status=WoStatus.RUNNING,
            good_qty=Decimal(good), scrap_qty=Decimal(scrap),
            plan_start=plan_start)
        if created_days_ago is not None:
            move_created_at(wo, days_ago(created_days_ago))
        return wo

    def test_plan_start_inside_window_wins_over_old_created_at(self):
        """plan_start 在窗口、created_at 在窗口外 → 必须计入（看的是 plan_start）。"""
        self._wo(self.order_flexo, FLEXO, plan_start=days_ago(5),
                 created_days_ago=100)
        body = self.client.get(URL_PRODUCTION).json()
        self.assert_report_envelope(body, "production")
        self.assertEqual(body["report"]["plan_window_basis"], "plan_start")
        self.assertEqual(self.kpi(body, "plan_qty")["value"], 100)
        self.assertNotIn("plan_start_missing",
                         {w["code"] for w in body["warnings"]})

    def test_created_at_inside_window_but_plan_start_outside_is_excluded(self):
        """created_at 在窗口、plan_start 在窗口外 → 不计入（没有退回 created_at）。"""
        self._wo(self.order_flexo, FLEXO, plan_start=days_ago(100),
                 created_days_ago=0)
        body = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(body, "plan_qty")["value"], 0)
        self.assertEqual(self.kpi(body, "plan_qty")["status"], "empty")

    def test_missing_plan_start_falls_back_to_created_at_with_warning(self):
        """plan_start 为空 → 按 created_at 归属，并给 plan_start_missing(info)。"""
        self._wo(self.order_flexo, FLEXO, plan_start=None, created_days_ago=0)
        body = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(body, "plan_qty")["value"], 100)
        warnings = {w["code"]: w for w in body["warnings"]}
        self.assertIn("plan_start_missing", warnings)
        self.assertEqual(warnings["plan_start_missing"]["severity"], "info")
        self.assertIn("1 张工单", warnings["plan_start_missing"]["message"])

    def test_missing_plan_start_and_old_created_at_is_excluded(self):
        """两者都不在窗口 → 不计；也不该发"回退"warning（根本没回退进窗口）。"""
        self._wo(self.order_flexo, FLEXO, plan_start=None, created_days_ago=100)
        body = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(body, "plan_qty")["value"], 0)
        self.assertNotIn("plan_start_missing",
                         {w["code"] for w in body["warnings"]})

    def test_plan_good_scrap_and_by_unit_share_one_workorder_set(self):
        """plan/good/scrap/达成率/by_unit 必须来自同一批工单（不许各按各的窗口）。"""
        # A：plan_start 在窗口、created 在窗口外 → 计入
        self._wo(self.order_flexo, FLEXO, plan="100", good="60", scrap="5",
                 plan_start=days_ago(3), created_days_ago=100)
        # B：plan_start 在窗口外、created 在窗口内 → 不计入
        self._wo(self.order_flexo, FLEXO, plan="999", good="888", scrap="77",
                 plan_start=days_ago(200), created_days_ago=0)
        # C：plan_start 为空、created 在窗口内 → 回退计入
        self._wo(self.order_flexo, FLEXO, plan="50", good="30", scrap="2",
                 plan_start=None, created_days_ago=0)

        body = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(body, "plan_qty")["value"], 150)
        self.assertEqual(self.kpi(body, "good_qty")["value"], 90)
        self.assertEqual(self.kpi(body, "scrap_qty")["value"], 7)
        by_unit = self.block(body, "by_unit")
        self.assertEqual(len(by_unit["rows"]), 1)
        row = by_unit["rows"][0]
        self.assertEqual(row["workorders"], 2, "同一批工单应是 A+C 两张")
        self.assertEqual((row["plan"], row["good"]), (150.0, 90.0))
        self.assertEqual(row["rate"], 60.0)
        self.assertEqual(self.kpi(body, "achievement_rate")["value"], 60.0)
        warnings = {w["code"]: w for w in body["warnings"]}
        self.assertIn("plan_start_missing", warnings)
        self.assertIn("1 张工单", warnings["plan_start_missing"]["message"])


# ============================================================
# 5. 仓储口径：周转天数 / 呆滞表
# ============================================================
class ReportWarehouseMetricTests(ReportAssertMixin, WorldMixin, TestCase):
    def setUp(self):
        login_as(self.client, "qa_rpt_wh", superuser=True)

    def test_turnover_days_single_unit_computed(self):
        """单单位且有出库：周转 = 期末库存 ÷ (窗口出库 ÷ 窗口天数)。"""
        make_inventory(self.loc_finished, "QA-TURN-1", 100, unit="kg")
        make_movement("QA-MV-TURN-1", MovementType.OUTBOUND, "QA-TURN-1",
                      self.loc_finished, 10, unit="kg")

        body = self.client.get(URL_WAREHOUSE).json()
        turnover = self.kpi(body, "turnover_days")
        self.assertEqual(turnover["status"], "ok")
        # 100 ÷ (10 ÷ 30) = 300 天
        self.assertEqual(turnover["value"], 300.0)
        self.assertIn("estimated", turnover["flags"])

    def test_stale_materials_sorted_and_null_first(self):
        """呆滞表：窗口内无出库的物料；从未出库排最前且 last_out/days_idle 为 null。"""
        make_inventory(self.loc_finished, "QA-STALE-NEVER", 100, unit="kg")
        make_inventory(self.loc_finished, "QA-STALE-40D", 20, unit="kg")
        # 40 天前出过库 → 窗口外，算呆滞；停滞天数 = 40
        old = timezone.now() - datetime.timedelta(days=40)
        make_movement("QA-MV-STALE-1", MovementType.OUTBOUND, "QA-STALE-40D",
                      self.loc_finished, 5, unit="kg", when=old)
        # 窗口内出过库的物料不算呆滞
        make_inventory(self.loc_finished, "QA-STALE-ACTIVE", 30, unit="kg")
        make_movement("QA-MV-STALE-2", MovementType.OUTBOUND, "QA-STALE-ACTIVE",
                      self.loc_finished, 5, unit="kg")

        body = self.client.get(URL_WAREHOUSE).json()
        stale = self.block(body, "stale_materials")
        codes = [row["material_code"] for row in stale["rows"]]
        self.assertNotIn("QA-STALE-ACTIVE", codes, "窗口内有出库的不算呆滞")
        self.assertEqual(codes[0], "QA-STALE-NEVER",
                         "从未出库的物料（days_idle=null）应排最前")
        self.assertIsNone(stale["rows"][0]["last_out"])
        self.assertIsNone(stale["rows"][0]["days_idle"])
        second = next(r for r in stale["rows"]
                      if r["material_code"] == "QA-STALE-40D")
        self.assertEqual(second["days_idle"], 40)
        self.assertIsNotNone(second["last_out"])
        self.assertEqual(self.kpi(body, "stale_sku_count")["value"], 2)


# ============================================================
# 5.5 仓储呆滞阈值 stale_days（2026-10-29 新增查询参数）
# ============================================================
class ReportStaleDaysTests(ReportAssertMixin, WorldMixin, TestCase):
    """`?stale_days=` 的边界与效果：默认 30、夹 1..365、非法回落 30。

    判据 = 当前有库存 且 最近 stale_days 天内无出库流水；只影响
    `stale_sku_count` KPI 与 `stale_materials` Top10，不影响报表窗口 days。
    """

    def setUp(self):
        login_as(self.client, "qa_rpt_stale", superuser=True)
        # M-45D：45 天前出过库 —— 45>30 算呆滞；45<60 不算呆滞
        make_inventory(self.loc_finished, "QA-STALE-45D", 20, unit="kg")
        make_movement("QA-MV-45D", MovementType.OUTBOUND, "QA-STALE-45D",
                      self.loc_finished, 5, unit="kg",
                      when=days_ago(45))
        # M-NEVER：从未出库 —— 任何阈值下都呆滞
        make_inventory(self.loc_finished, "QA-STALE-NEVER2", 10, unit="kg")

    def _body(self, params=None):
        return self.client.get(URL_WAREHOUSE, params or {}).json()

    def test_default_is_30(self):
        body = self._body()
        self.assertEqual(body["report"]["stale_days"], 30)
        self.assertEqual(self.kpi(body, "stale_sku_count")["value"], 2)
        codes = [r["material_code"]
                 for r in self.block(body, "stale_materials")["rows"]]
        self.assertIn("QA-STALE-45D", codes)

    def test_stale_days_60_excludes_45d_material(self):
        """阈值 60 天：45 天前出过库 → 不算呆滞；KPI 与 Top10 同时生效。"""
        body = self._body({"stale_days": "60"})
        self.assertEqual(body["report"]["stale_days"], 60)
        self.assertEqual(self.kpi(body, "stale_sku_count")["value"], 1)
        codes = [r["material_code"]
                 for r in self.block(body, "stale_materials")["rows"]]
        self.assertNotIn("QA-STALE-45D", codes)
        self.assertIn("QA-STALE-NEVER2", codes)
        # definition 必须写明阈值（前端下拉切换后用户要知道看的是哪档）
        kpi_def = next(k["definition"] for k in body["kpis"]
                       if k["key"] == "stale_sku_count")
        self.assertIn("60", kpi_def)
        block_def = self.block(body, "stale_materials")["definition"]
        self.assertIn("60", block_def)

    def test_stale_days_clamped_and_invalid_falls_back(self):
        cases = {
            None: 30,
            "abc": 30,     # 非法 → 回落 30
            "": 30,
            "0": 1,        # 下夹
            "-9": 1,
            "999": 365,    # 上夹
            "999999": 365,
            "90": 90,      # 合法原样
        }
        for raw, expect in cases.items():
            with self.subTest(stale_days=raw):
                params = {} if raw is None else {"stale_days": raw}
                body = self._body(params)
                self.assertEqual(body["report"]["stale_days"], expect)
                # 夹到 365 时，45 天前出库的行落在阈值外 → 不算呆滞
                if expect == 365:
                    self.assertEqual(
                        self.kpi(body, "stale_sku_count")["value"], 1)

    def test_stale_days_independent_of_report_days(self):
        """stale_days 不跟着 days 变：days=7 的趋势窗口 + stale_days=60 的呆滞阈值。"""
        body = self._body({"days": "7", "stale_days": "60"})
        self.assertEqual(body["report"]["period"]["days"], 7)
        self.assertEqual(body["report"]["stale_days"], 60)
        self.assertEqual(len(self.block(body, "io_trend")["x"]), 7)
        self.assertEqual(self.kpi(body, "stale_sku_count")["value"], 1)

    def test_production_ignores_stale_days(self):
        """生产报表忽略该参数（不报错、不下发 stale_days）。"""
        r = self.client.get(URL_PRODUCTION, {"stale_days": "999"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertNotIn("stale_days", body["report"])
        self.assert_report_envelope(body, "production")


# ============================================================
# 6. 车间隔离：受限账号只看到本车间（+R0 全厂共用）
# ============================================================
class ReportWorkshopScopeTests(ReportAssertMixin, WorldMixin, TestCase):
    """与 dashboard/tests.py 的夹具同风格：UserWorkshop 授权 + force_login。

    仓储按 `location__warehouse__workshop` / `StockMovement.workshop` 过滤，
    生产按 `visible_work_orders()` 过滤；两者都必须叠加规则 R0
    （workshop='' 的全厂共用数据对所有车间可见）。
    """

    def setUp(self):
        # 三个仓各放一条库存：flexo 专属 / bag 专属 / 全厂共用（R0）
        make_inventory(self.loc_flexo, "QA-ISO-FLEXO", 100, unit="kg")
        make_inventory(self.loc_bag, "QA-ISO-BAG", 500, unit="kg")
        make_inventory(self.loc_finished, "QA-ISO-SHARED", 50, unit="kg")
        make_movement("QA-MV-ISO-1", MovementType.INBOUND, "QA-ISO-FLEXO",
                      self.loc_flexo, 100, unit="kg", workshop=FLEXO)
        make_movement("QA-MV-ISO-2", MovementType.INBOUND, "QA-ISO-BAG",
                      self.loc_bag, 500, unit="kg", workshop=BAG)
        make_movement("QA-MV-ISO-3", MovementType.INBOUND, "QA-ISO-SHARED",
                      self.loc_finished, 50, unit="kg", workshop="")

        self.wo_flexo = make_work_order(
            self.order_flexo, FLEXO, plan_qty="100", status=WoStatus.RUNNING)
        self.wo_bag = make_work_order(
            self.order_bag, BAG, plan_qty="200", status=WoStatus.RUNNING)
        ReportRecord.objects.create(work_order=self.wo_flexo,
                                    qty=Decimal("40"),
                                    good_qty=Decimal("40"))
        ReportRecord.objects.create(work_order=self.wo_bag,
                                    qty=Decimal("70"),
                                    good_qty=Decimal("70"))

    def test_flexo_user_sees_only_own_workshop(self):
        login_as(self.client, "qa_rpt_scope_dir", "车间主任", [FLEXO])

        wh = self.client.get(URL_WAREHOUSE).json()
        self.assertFalse(wh["report"]["scope"]["all"])
        self.assertEqual(wh["report"]["scope"]["workshops"], [FLEXO])
        self.assertEqual(wh["report"]["scope"]["labels"], ["柔印车间"])
        # 库存 = 本车间 100 + 全厂共用 50；不含 bag 的 500
        self.assertEqual(self.kpi(wh, "total_qty")["value"], 150)
        self.assertEqual(self.kpi(wh, "inbound_qty")["value"], 150)
        labels = {it["label"] for it in self.block(wh, "stock_by_warehouse")["items"]}
        self.assertIn("QA 柔印成品仓", labels)
        self.assertNotIn("QA 制袋成品仓", labels, "看到了别车间的仓")

        prod = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(prod, "plan_qty")["value"], 100,
                         "生产报表泄露了别车间工单")
        self.assertEqual(self.kpi(prod, "reported_qty")["value"], 40,
                         "报工量泄露了别车间工单")
        labels = {it["label"] for it in
                  self.block(prod, "workshop_achievement")["items"]}
        self.assertEqual(labels, {"柔印车间"})

    def test_no_grant_sees_nothing_not_everything(self):
        """未授权任何车间 -> 0（绝不是全量）。"""
        login_as(self.client, "qa_rpt_scope_none", "车间主任")
        wh = self.client.get(URL_WAREHOUSE).json()
        self.assertEqual(wh["report"]["scope"]["workshops"], [])
        self.assertEqual(self.kpi(wh, "total_qty")["value"], 0)
        self.assertEqual(self.kpi(wh, "total_qty")["status"], "empty")
        prod = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(prod, "plan_qty")["value"], 0)
        self.assertEqual(self.kpi(prod, "reported_qty")["value"], 0)
        self.assertEqual(self.kpi(prod, "reported_qty")["status"], "empty")

    def test_management_sees_all_workshops(self):
        login_as(self.client, "qa_rpt_scope_mgr", "生产主管")
        wh = self.client.get(URL_WAREHOUSE).json()
        self.assertTrue(wh["report"]["scope"]["all"])
        self.assertEqual(self.kpi(wh, "total_qty")["value"], 650)
        prod = self.client.get(URL_PRODUCTION).json()
        self.assertEqual(self.kpi(prod, "plan_qty")["value"], 300)
        self.assertEqual(self.kpi(prod, "reported_qty")["value"], 110)


# ============================================================
# 7. 页面 /app/report/
# ============================================================
class ReportPageTests(TestCase):
    def test_anonymous_is_redirected_to_login_with_next(self):
        r = self.client.get("/app/report/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        self.assertIn("next=/app/report/", r["Location"],
                      "登录后要回到报表页，不能掉回首页")

    def test_logged_in_renders_report_template(self):
        try:
            get_template("app/report.html")
        except TemplateDoesNotExist:
            # 模板由前端同事并行创建；还没落盘时跳过而不是假红/假绿。
            self.skipTest("templates/app/report.html 尚未创建（前端并行开发中）")
        sync_roles()
        user = make_user("qa_rpt_page", superuser=True)
        self.client.force_login(user)
        r = self.client.get("/app/report/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIn("no-store", r["Cache-Control"],
                      "@never_cache 必须生效（否则改前端刷新看不到）")


# ============================================================
# 8. 口径只有一份：结构守卫（不测数字，测"有没有长出第二套实现"）
# ============================================================
class ReportReuseGuardTests(TestCase):
    """reports.py 必须复用现有口径函数，不许自己手写。

    这不是"重复测试"：第 6 倍的产量 bug 就是"图表自己写了一份末道判定"
    长出来的。`tests_charts.py` 对全项目扫过一次，这里再对 reports.py
    单独钉一次，避免只改报表时绕过那条全局守卫（比如把判定写在别的函数里）。
    """

    def test_reuses_shared_scope_and_rule_functions(self):
        from dashboard import reports

        src = pathlib.Path(reports.__file__).read_text(encoding="utf-8")
        for token in (
            "counts_for_wo_output",          # 末道工序判定：只有一份
            "last_step_ids",                 # 批量取末道工序（避免 N+1）
            "visible_work_orders",           # 工单可见性
            "scope_by_work_order",           # 报工按"它的工单"过滤
            "workshop_map",                  # 车间归属不摊派
            "achievement_by_unit",           # 达成率只有一份算法
            'scoped(Inventory, "location__warehouse__workshop", shared=True)',
            'scoped(StockMovement, "workshop", shared=True)',
        ):
            self.assertIn(token, src, f"reports.py 没有复用 {token} —— 出现了第二套口径")

        # 手写末道判定是这个项目付过学费的病根，出现在这里就是回归。
        self.assertNotIn("dispatch_step_id ==", src,
                         "reports.py 手写了末道判定，必须调 counts_for_wo_output")

    def test_csv_export_reuses_the_same_payload(self):
        """导出不许自带取数与组装（v1.2）。

        这条守的是"两处显示只写一份算法"的延伸：CSV 必须是同一份 payload 的
        另一个出口，而不是第二套组装。三个具体判据：
          · 不引 openpyxl（新依赖要登记 OPTIONAL_DEPS，不在本轮范围）；
          · 不许 import wms/mes 的模型去重新查数（模型 import 是真取数的前提）；
          · 生成 CSV 的函数必须吃 payload（参数名钉住），不能吃 request。
        """
        from dashboard import reports

        src = pathlib.Path(reports.__file__).read_text(encoding="utf-8")
        # 只看 import 语句：文件里**注释**提到 openpyxl 是正常的（说明为什么不用它）
        for token in ("import openpyxl", "from openpyxl"):
            self.assertNotIn(token, src,
                             "本轮只做 CSV：xlsx 要引可选依赖，先别加")
        # CSV 段里的函数只允许拿到 payload（+ 行数计数），**不许拿 request**：
        # 拿到 request 就意味着它可能"自己再去取一次数"，那就长出第二套组装了。
        for name, params in (("_csv_rows", ["payload"]),
                             ("_csv_text", ["payload"]),
                             ("_csv_comment_lines", ["payload", "row_count"])):
            func = getattr(reports, name)
            actual = list(func.__code__.co_varnames[:func.__code__.co_argcount])
            self.assertEqual(actual, params,
                             f"{name} 的入参应只有 {params}（导出不许重新取数），"
                             f"实际是 {actual}")


# ============================================================
# 9. 呆滞阈值可配置（SiteConfig）—— 2026-10-30
# ============================================================
def set_site_stale_days(value):
    """把站点配置的呆滞阈值写成 value（管理员在设置页做的同一件事）。"""
    cfg = SiteConfig.load()
    cfg.stale_days = value
    cfg.save()
    return cfg


class ReportStaleDaysConfigTests(ReportAssertMixin, WorldMixin, TestCase):
    """优先级：URL `?stale_days=` > `SiteConfig.stale_days` > 常量 30。

    为什么这块必须断言**数字本身**而不是只看 `report.stale_days`：
    阈值是那种"看起来改了、其实没生效"的配置 —— 前端下拉、URL 参数、站点配置
    三条路都指向同一个数字，哪条断了报表照样出数（只是按旧阈值出），
    没有报错、只有数字不同。所以夹具里放一条"40 天前出过库"的物料：
    30 天阈值下它是呆滞（计数 1），45 天阈值下不是（计数 0）——
    一个物料就能把阈值焊死在结果上。
    """

    def setUp(self):
        login_as(self.client, "qa_rpt_cfg", superuser=True)
        make_inventory(self.loc_finished, "QA-CFG-40D", 20, unit="kg")
        make_movement("QA-MV-CFG-40D", MovementType.OUTBOUND, "QA-CFG-40D",
                      self.loc_finished, 5, unit="kg", when=days_ago(40))

    def _body(self, params=None):
        r = self.client.get(URL_WAREHOUSE, params or {})
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def test_no_param_uses_site_config(self):
        """不传参数时阈值 = 站点配置值（改成 45 后验证 45），且来源标成 site。"""
        set_site_stale_days(45)
        body = self._body()
        report = body["report"]
        self.assertEqual(report["stale_days"], 45)
        self.assertEqual(report["stale_days_source"], "site")
        self.assertEqual(report["stale_days_source_label"], "站点配置")
        # 40 天前出过库 → 45 天阈值内 → 不算呆滞（配置真的生效了，不只是回显）
        self.assertEqual(self.kpi(body, "stale_sku_count")["value"], 0)
        # 口径文案也要跟着变：只改数字不改文案，用户会以为还是 30 天
        kpi_def = self.kpi(body, "stale_sku_count")["definition"]
        self.assertIn("45", kpi_def)
        self.assertIn("站点配置", kpi_def)

    def test_site_config_changes_the_number(self):
        """同一份数据，只改配置：30 → 呆滞 1 种；45 → 呆滞 0 种。"""
        set_site_stale_days(30)
        self.assertEqual(
            self.kpi(self._body(), "stale_sku_count")["value"], 1)
        set_site_stale_days(45)
        self.assertEqual(
            self.kpi(self._body(), "stale_sku_count")["value"], 0)

    def test_url_overrides_site_config(self):
        """`?stale_days=30` 覆盖站点配置 45，来源是 query。"""
        set_site_stale_days(45)
        body = self._body({"stale_days": "30"})
        self.assertEqual(body["report"]["stale_days"], 30)
        self.assertEqual(body["report"]["stale_days_source"], "query")
        self.assertEqual(body["report"]["stale_days_source_label"], "URL 参数")
        self.assertEqual(self.kpi(body, "stale_sku_count")["value"], 1)

    def test_url_still_clamped_to_range(self):
        """URL 值照样夹 1..365（夹取不能因为有了站点配置就省掉）。"""
        set_site_stale_days(45)
        cases = {"0": 1, "-9": 1, "999": 365, "999999": 365, "90": 90}
        for raw, expect in cases.items():
            with self.subTest(stale_days=raw):
                body = self._body({"stale_days": raw})
                self.assertEqual(body["report"]["stale_days"], expect)
                self.assertEqual(body["report"]["stale_days_source"], "query")

    def test_url_invalid_falls_back_to_site_config_not_constant(self):
        """非法 URL 值回落到**站点配置**（45），而不是硬跳常量 30。

        理由：用户手改 URL 写成 abc 时想说的是"给我这张报表"，不是
        "把阈值重置成系统默认"。跳 30 会让报表数字与设置页对不上。
        """
        set_site_stale_days(45)
        for raw in ("abc", "", "  "):
            with self.subTest(stale_days=repr(raw)):
                body = self._body({"stale_days": raw})
                self.assertEqual(body["report"]["stale_days"], 45)
                self.assertEqual(body["report"]["stale_days_source"], "site")

    def test_site_config_read_failure_falls_back_to_30(self):
        """配置读不出来时回落常量 30，**不许整页 500**（报表页宁可退化）。

        用 monkeypatch 模拟"列还不存在 / 表被删 / 查询炸了"这一类故障：
        真实故障（OperationalError）在测试库里造不出来，但断言的容错点在
        `reports._int_stale_days` 那一层的 try/except，patch 到同一层即可。
        """
        set_site_stale_days(45)
        with mock.patch("dashboard.reports._site_stale_days",
                        side_effect=RuntimeError("模拟 SiteConfig 查询失败")):
            body = self._body()
        self.assertEqual(body["report"]["stale_days"], 30)
        self.assertEqual(body["report"]["stale_days_source"], "default")
        self.assertEqual(body["report"]["stale_days_source_label"], "系统默认")
        # 报表仍然完整（降级只影响阈值，不牵连其它块）
        self.assert_report_envelope(body, "warehouse")

    def test_no_site_config_row_is_default_30(self):
        """库里没有这一行（新库 / 被清过）→ 30 + source=default，不是 500。

        ⚠ 也钉住"读报表不写库"：报表是 GET，不能顺手 get_or_create 一行配置。
        """
        SiteConfig.objects.all().delete()
        body = self._body()
        self.assertEqual(body["report"]["stale_days"], 30)
        self.assertEqual(body["report"]["stale_days_source"], "default")
        self.assertEqual(SiteConfig.objects.count(), 0,
                         "报表接口是只读的，不许顺手建 SiteConfig 行")

    def test_production_has_no_stale_source_fields(self):
        """生产报表不下发阈值相关字段（呆滞是仓储概念）。"""
        body = self.client.get(URL_PRODUCTION).json()
        for key in ("stale_days", "stale_days_source",
                    "stale_days_source_label"):
            self.assertNotIn(key, body["report"])


# ============================================================
# 10. CSV 导出 —— 2026-10-30
# ============================================================
def parse_csv(text):
    """CSV 文本 → (表头, 数据行, 末尾注释行)。

    注释行按"第一个单元格以 # 开头"识别 —— 与 reports.py 里的写法对齐。
    用 csv.reader 而不是 split(",")：本测试要证明的正是"逗号/引号被正确转义了"，
    用 split 解析等于承认转义没生效。
    """
    parsed = [row for row in csv.reader(io.StringIO(text)) if row]
    header, rows, comments = parsed[0], [], []
    for row in parsed[1:]:
        (comments if row[0].startswith("#") else rows).append(row)
    return header, rows, comments


def expected_csv_rows(payload):
    """按 reports.py 文档里的摊法**独立**算一遍数据行数（不调 reports 内部函数）。

    公式（写死在测试里，改摊法必须同步改这里 —— 这是刻意的摩擦）：
        KPI   → len(kpis)
        trend → len(x) × len(series)
        bars  → len(items)
        table → len(rows) × len(columns)
    """
    n = len(payload["kpis"])
    for block in payload["blocks"]:
        if block["kind"] == "trend":
            n += len(block["x"]) * len(block["series"])
        elif block["kind"] == "bars":
            n += len(block["items"])
        else:
            n += len(block["rows"]) * len(block["columns"])
    return n


class ReportCsvExportTests(ReportAssertMixin, WorldMixin, TestCase):
    """`?format=csv`：与页面同一份 payload 的另一个出口。

    要守的四件事：
      1. 响应头对（text/csv + BOM + attachment 文件名 ASCII）——BOM 丢了中文在
         Excel 里就是乱码，而且**只有 Windows 双击才复现**，浏览器预览看不出来；
      2. 行数 = 摊法算出来的数（少行=丢数据，多行=重复），不是"非空"就算过；
      3. 含逗号/引号的单元格按 RFC 4180 转义（解析回来必须与原值一字不差）；
      4. 未知 code 仍 404、`format=别的值` 仍 JSON（向后兼容，不许新增 500）。
    """

    def setUp(self):
        login_as(self.client, "qa_rpt_csv", superuser=True)
        # 从未出库 → 一定出现在呆滞表里（保证 table 块有行可摊）
        make_inventory(self.loc_finished, "QA-CSV-NEVER", 10, unit="kg")
        # 逗号 + 双引号都齐了：RFC 4180 下应变成 "QA 逗号,含""引号""物料"
        self.comma_name = 'QA 逗号,含"引号"物料'
        make_inventory(self.loc_finished, "QA-CSV-COMMA", 5, unit="kg",
                       name=self.comma_name)
        make_movement("QA-MV-CSV-IN", MovementType.INBOUND, "QA-CSV-NEVER",
                      self.loc_finished, 10, unit="kg")

    def _csv(self, url=URL_WAREHOUSE, params=None):
        query = {"format": "csv"}
        query.update(params or {})
        r = self.client.get(url, query)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r

    def _text(self, response):
        # 用 utf-8-sig 解码：BOM 被吃掉，正文才是纯文本（这里也在验 BOM 存在）
        return response.content.decode("utf-8-sig")

    def test_response_is_csv_with_bom_and_attachment(self):
        r = self._csv()
        self.assertIn("text/csv", r["Content-Type"])
        self.assertIn("charset=utf-8", r["Content-Type"])
        self.assertTrue(r.content.startswith(b"\xef\xbb\xbf"),
                        "缺 UTF-8 BOM：Windows Excel 双击会按 GBK 解码，中文全乱码")
        disposition = r["Content-Disposition"]
        self.assertTrue(disposition.startswith("attachment;"),
                        "必须触发下载而不是让浏览器直接显示")
        self.assertIn('filename="warehouse_report_', disposition)
        self.assertTrue(disposition.rstrip('"').endswith(".csv"))
        # 文件名必须纯 ASCII（中文文件名在部分浏览器/下载器里会乱码或截断）
        disposition.encode("ascii")

    def test_row_count_equals_payload_entries(self):
        """行数 = KPI 数 + 各块摊出来的条数（先算预期再断言）。"""
        payload = self.client.get(URL_WAREHOUSE).json()
        expect = expected_csv_rows(payload)
        header, rows, comments = parse_csv(self._text(self._csv()))
        self.assertEqual(header, ["区块", "指标", "数值", "单位"])
        self.assertEqual(len(rows), expect,
                         f"CSV 数据行 {len(rows)} ≠ payload 摊出来的 {expect}")
        # 每个区块都要有归属：KPI 归「关键指标」，其余用 block 的标题
        titles = {row[0] for row in rows}
        self.assertIn("关键指标", titles)
        for block in payload["blocks"]:
            self.assertIn(block["title"], titles)
        self.assertTrue(comments, "末尾必须有口径注释（文件离开系统后没人能解释数字）")

    def test_row_count_equals_payload_entries_production(self):
        payload = self.client.get(URL_PRODUCTION).json()
        expect = expected_csv_rows(payload)
        r = self._csv(URL_PRODUCTION)
        header, rows, comments = parse_csv(self._text(r))
        self.assertEqual(header, ["区块", "指标", "数值", "单位"])
        self.assertEqual(len(rows), expect)
        # 生产报表没有呆滞阈值，注释里不该出现那一行
        self.assertFalse([c for c in comments if "呆滞阈值" in c[0]])

    def test_comma_and_quote_cells_are_escaped(self):
        """含逗号/引号的文案按 RFC 4180 转义，解析回来必须与原值一字不差。"""
        text = self._text(self._csv())
        quoted = '"QA 逗号,含""引号""物料"'
        self.assertIn(quoted, text,
                      "含逗号/引号的单元格没有被引号包裹并双写内部引号")
        header, rows, _ = parse_csv(text)
        names = [row[2] for row in rows
                 if row[1].endswith("物料名称") and row[0] == "呆滞物料 Top 10"]
        self.assertIn(self.comma_name, names,
                      "转义后的单元格解析回来变了样（RFC 4180 往返失败）")

    def test_null_value_is_empty_not_zero(self):
        """不可算（null）在 CSV 里是空串，不是 0 —— 契约 §0 的同一铁律。"""
        header, rows, _ = parse_csv(self._text(self._csv()))
        # 无出库时周转天数是 null；这里造了入库流水、没有出库 → turnover 不可算
        turnover = [r for r in rows
                    if r[0] == "关键指标" and r[1] == "库存周转天数"]
        self.assertEqual(len(turnover), 1)
        self.assertEqual(turnover[0][2], "",
                         "null 被写成了 0（或其它值）—— 会被当成真实数字求和")

    def test_comment_block_is_at_the_end_and_bounded(self):
        """口径注释在文件末尾、连续不超过 5 行（放顶部会把表头挤到第二行）。"""
        text = self._text(self._csv())
        lines = [ln for ln in text.split("\r\n") if ln]
        tail = []
        for line in reversed(lines):
            if not line.startswith("#"):
                break
            tail.append(line)
        self.assertTrue(tail, "末尾没有口注")
        self.assertLessEqual(len(tail), 5,
                             "末尾注释超过 5 行，脚本解析时不好跳")
        self.assertFalse(lines[0].startswith("#"), "注释跑到文件开头了")
        self.assertEqual(lines[0], "区块,指标,数值,单位")

    def test_comment_declares_exact_data_row_count(self):
        """页脚第一行的「共 N 行数据」必须等于**实际写出去的数据行数**（2026-10-30）。

        为什么这条必须存在：那一行是给人"数 Excel 行数对账"用的 ——
        它存在的理由是「后端若在点击瞬间 500，`<a download>` 会把错误 JSON
        存成 .csv」（download 不看 Content-Type），所以要让假文件**可发现**。
        如果 N 是另算一遍的（另一次 count 查询/另一套公式），
        并发下就会与实际行数不一致，而不一致的样子正好长得像"文件被截断" ——
        比没有这一行更糟。所以这条测试断言的是"N 与真实数据行数相等"，
        而不是"N 存在"。
        """
        text = self._text(self._csv())
        _header, rows, comments = parse_csv(text)
        self.assertTrue(comments, "末尾没有口径注释")
        first = comments[0][0]
        declared = int(re.search(r"共 (\d+) 行数据", first).group(1))

        self.assertEqual(declared, len(rows),
                         f"页脚声明 {declared} 行数据，实际写出 {len(rows)} 行 —— "
                         f"用户拿它数 Excel 行数会得出「文件被截断」的错误结论")
        # Excel 行号语义：第 1 行是表头，数据占第 2 ~ N+1 行
        self.assertIn("第 2–%d 行" % (declared + 1), first,
                      "要把 Excel 行号范围写死，否则用户还得自己减两次")

    def test_declared_row_count_matches_production_too(self):
        """生产报表同样要对得上（别只在仓储那条路径上算对）。"""
        _h, rows, comments = parse_csv(self._text(self._csv(URL_PRODUCTION)))
        declared = int(re.search(r"共 (\d+) 行数据", comments[0][0]).group(1))
        self.assertEqual(declared, len(rows))

    def test_unknown_code_is_still_404_json(self):
        """未知 code 仍按契约 404（导出参数不改变这条）。"""
        r = self.client.get("/api/v1/reports/nope/", {"format": "csv"})
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json(), {"detail": "未知报表"})

    def test_other_format_values_fall_back_to_json(self):
        """`format` 只认 csv，其它值按 JSON 返回（不报错，向后兼容）。"""
        for raw in ("json", "xlsx", "CSV2", "随便写"):
            with self.subTest(format=raw):
                r = self.client.get(URL_WAREHOUSE, {"format": raw})
                self.assertEqual(r.status_code, 200, r.content[:300])
                self.assertIn("application/json", r["Content-Type"])
                self.assertIn("kpis", r.json())

    def test_csv_requires_login(self):
        self.client.logout()
        r = self.client.get(URL_WAREHOUSE, {"format": "csv"})
        self.assertIn(r.status_code, (401, 403))


# ============================================================
# 11. 设置端点：呆滞阈值「改得动、记得住」—— 2026-10-30
# ============================================================
class ReportSettingsTests(WorldMixin, TestCase):
    """GET/PUT /api/v1/reports/settings/

    权限与写入口的语义是本文件的重点：
      · 读：任何登录用户（报表页要显示"本次生效 N 天"）；
      · 写：**仅管理员**（全厂一份的口径，一个人改所有人的数字）；
      · 非法值：400 并把允许范围说出来 —— 绝不静默夹成 1 再返回 200。
    """

    def setUp(self):
        self.admin = login_as(self.client, "qa_rpt_set_admin", superuser=True)

    def _get(self):
        r = self.client.get(URL_SETTINGS)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def _put(self, **body):
        return self.client.put(URL_SETTINGS, body,
                               content_type="application/json")

    def test_get_shape_and_default_source(self):
        body = self._get()
        self.assertEqual(set(body),
                         {"stale_days", "source", "source_label", "min", "max"})
        self.assertEqual(body["stale_days"], 30)
        self.assertEqual(body["source"], "default",
                         "没人配过时要说 clear 是系统默认，而不是假装配过 30")
        self.assertEqual((body["min"], body["max"]), (1, 365))

    def test_admin_put_persists_and_get_returns_same_shape(self):
        r = self._put(stale_days=45)
        self.assertEqual(r.status_code, 200, r.content[:300])
        put_body = r.json()
        self.assertEqual(put_body["stale_days"], 45)
        self.assertEqual(put_body["source"], "site")
        get_body = self._get()
        self.assertEqual(get_body, put_body,
                         "PUT 与 GET 的响应体必须一致（否则前端覆盖状态会丢字段）")
        # 落库了且只有一行（单例）
        self.assertEqual(SiteConfig.objects.count(), 1)
        self.assertEqual(SiteConfig.load().stale_days, 45)

    def test_saved_setting_drives_the_report(self):
        """设置页改的 45 必须真的进到报表的 report.stale_days 里。"""
        self._put(stale_days=45)
        body = self.client.get(URL_WAREHOUSE).json()
        self.assertEqual(body["report"]["stale_days"], 45)
        self.assertEqual(body["report"]["stale_days_source"], "site")

    def test_non_admin_put_is_403(self):
        """车间主任有写权限，但改的是全厂口径 → 403 + 中文说明。"""
        login_as(self.client, "qa_rpt_set_boss", "车间主任")
        r = self._put(stale_days=45)
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.assertIn("只有管理员能改呆滞阈值", r.json()["detail"])
        # 没被改：库里仍然没有这一行（或仍是原值）
        self.assertFalse(
            SiteConfig.objects.filter(pk=SiteConfig.SINGLETON_PK,
                                      stale_days=45).exists(),
            "403 之后配置被改了 —— 权限判断必须放在写入之前")

    def test_readonly_role_put_is_403(self):
        login_as(self.client, "qa_rpt_set_guest", "只读访客")
        r = self._put(stale_days=45)
        self.assertEqual(r.status_code, 403, r.content[:300])

    def test_invalid_values_are_400_with_range(self):
        """非法值一律 400，且文案里带出允许范围（不静默夹取）。"""
        cases = [{"stale_days": 0}, {"stale_days": 366},
                 {"stale_days": -1}, {"stale_days": "abc"},
                 {"stale_days": 45.5}, {"stale_days": None},
                 {"stale_days": ""}, {}]
        for body in cases:
            with self.subTest(body=body):
                r = self._put(**body)
                self.assertEqual(r.status_code, 400,
                                 f"{body} 应被拒，实际 {r.status_code}")
                detail = r.json()["detail"]
                self.assertIn("1", detail)
                self.assertIn("365", detail)
        # 一条都没写进库
        self.assertFalse(
            SiteConfig.objects.filter(pk=SiteConfig.SINGLETON_PK).exists(),
            "校验失败却落了库")

    def test_boundary_values_are_accepted(self):
        for value in (1, 365):
            with self.subTest(stale_days=value):
                r = self._put(stale_days=value)
                self.assertEqual(r.status_code, 200, r.content[:300])
                self.assertEqual(self._get()["stale_days"], value)

    def test_settings_route_is_not_shadowed_by_code_route(self):
        """/reports/settings/ 不能被 /reports/<code>/ 吃掉（顺序错了就是永久 404）。"""
        self.assertEqual(reverse("api-report-settings"),
                         "/api/v1/reports/settings/")
        self.assertEqual(self._get()["stale_days"], 30)

    def test_requires_login(self):
        self.client.logout()
        self.assertIn(self.client.get(URL_SETTINGS).status_code, (401, 403))
        self.assertIn(self._put(stale_days=45).status_code, (401, 403))


# ============================================================
# 12. 后台可改性守卫：SiteConfigAdmin.fieldsets 白名单 —— 2026-10-30
# ============================================================
class SiteConfigAdminFieldsetTests(TestCase):
    """`SiteConfigAdmin.fieldsets` 是白名单：每个可编辑字段都必须登记。

    这条守卫来自一次**静默失效**：给 `SiteConfig` 加了 `stale_days`（呆滞阈值），
    模型加了、迁移跑了、报表与设置接口读写都正常、单测全绿 ——
    但后台编辑页里**根本没有这个输入框**。Django 对 `fieldsets` 里没列出的字段
    既不报错也不提示，就是不存在；管理员只能得出"这东西没法改"。

    这类故障的共性是**没有任何一处报错**，注释也挡不住下一次漏登记，
    所以用反向遍历把它钉死：模型上能编辑的字段，fieldsets 里必须都有。
    """

    def _declared(self):
        """已注册的 admin 类里，fieldsets 声明过的字段名（拍平成一个集合）。"""
        from django.contrib import admin as dj_admin

        from common.models import SiteConfig

        # 取**注册表里那一个**而不是直接 import SiteConfigAdmin：
        # 万一以后有人换了 admin 类或换了注册方式，守卫要跟着实际生效的那个走。
        admin_cls = dj_admin.site._registry[SiteConfig].__class__
        return {name for _title, opts in admin_cls.fieldsets
                for name in opts["fields"]}

    def test_every_editable_field_is_in_a_fieldset(self):
        from common.models import SiteConfig

        # auto_created 排除自增主键 id（它不该出现在 fieldsets 里）；
        # editable=False 的字段后台本来就编辑不了，要求它进表单是假警报。
        editable = {f.name for f in SiteConfig._meta.fields
                    if not f.auto_created and f.editable}
        missing = editable - self._declared()
        self.assertEqual(
            missing, set(),
            "这些字段在 SiteConfig 模型上可编辑，但没登记到 "
            "SiteConfigAdmin.fieldsets —— 后台编辑页里看不到它们，"
            f"而且不会报任何错。缺：{sorted(missing)}")

    def test_fieldsets_only_mention_real_fields(self):
        """反向也要守：fieldsets 里写了不存在的字段名，打开页面会 FieldError 500。"""
        from django.contrib import admin as dj_admin

        from common.models import SiteConfig

        admin_cls = dj_admin.site._registry[SiteConfig].__class__
        real = {f.name for f in SiteConfig._meta.fields}
        # 后台自定义的只读展示方法（@admin.display，带 short_description）
        # 不是模型字段，但允许出现在 fieldsets 里。
        callables_ = {name for name in dir(admin_cls)
                      if getattr(getattr(admin_cls, name, None),
                                 "short_description", None) is not None}
        unknown = self._declared() - real - callables_
        self.assertEqual(unknown, set(),
                         f"fieldsets 里写了不存在的字段：{sorted(unknown)}")

    def test_stale_days_is_editable_in_admin(self):
        """呆滞阈值必须能在后台改（否则管理员只有 API 一条路）。"""
        self.assertIn("stale_days", self._declared(),
                      "呆滞阈值没进后台 fieldsets：管理员无法修改全厂默认口径")


# ============================================================
# 13. 契约 ↔ 实现同步守卫（2026-10-30）
# ============================================================
CONTRACT_PATH = pathlib.Path(settings.BASE_DIR) / "docs" / "report_contract.md"

# 契约承诺过的 `report` 段元信息键（**白名单，故意写死**）。
#
# 为什么写死名单而不是"遍历响应里所有键"：反过来做的话，以后加一个业务字段
# （比如某个新指标被塞进 report 段）也会误红，而这条守卫关心的只是
# "契约答应过的东西还在不在"。名单写死的代价是**新增元信息键不会自动被守**，
# 所以下面还有一条"白名单里每个键都必须真的出现在某个报表的 report 段里"，
# 防止名单自己烂成一份谁都不用的清单。
CONTRACT_META_KEYS = (
    "code", "title", "subtitle", "period", "generated_at", "scope",
    "definitions", "stale_days", "stale_days_source",
    "stale_days_source_label", "plan_window_basis",
)

# #142 触摸判据在**三份文件**里各存一份 —— 这个冗余是功能，不是债务：
#   · `docs/report_contract.md` §3.1 —— 给前后端（验收依据）
#   · `docs/reports.md` §1.6        —— 给维护者（实现说明 + 踩坑史）
#   · `docs/report_touch_acceptance.md` —— 给现场（车间同事在触摸屏前照着填）
# 现场那份不能改成"见契约 §3.1"：让填表的人翻第二份文档，他就不会填了。
#
# 但**冗余必然各自演化**：本轮已经分叉过一次（`13 个都 ≥44` vs `13 个宽高均 ≥44`），
# 而且是靠人工 grep 才发现的。纪律挡不住"下一个不知道有三份的人"，所以把 grep 写成测试。
#
# ⚠ **下面这份字符串清单本身是第 4 份副本（机器副本）**：
#   改判据措辞 = 改 3 份文档 + 改这份清单。
#   如果只改了文档而本条红了，**不要删清单里的字符串** —— 去改文档。
#   删清单等于让守卫变成"跟着文档漂"的橡皮章，它就不再守任何东西。
CRITERION_FILES = (
    "docs/report_contract.md",
    "docs/reports.md",
    "docs/report_touch_acceptance.md",
)
CRITERION_STRINGS = (
    "44×44 CSS px",
    "(pointer: coarse)",
    "max-width:1366px",
    "误触 0、丢点 0",
    "宽高均 ≥44 且误触 0、丢点 0",
)


class ReportContractSyncTests(ReportAssertMixin, WorldMixin, TestCase):
    """`docs/report_contract.md`（唯一契约）与实现的**双向**守卫。

    ## 为什么需要这组测试

    2026-10-29~30 出过一次真实事故：契约自称"唯一来源"，却落后实现三处
    （`stale_days_source`/`_label`、`?format=csv`、`/reports/settings/`），
    而实现文档 `reports.md` 反过来写着"以我为准" —— **权威倒挂**。
    当时所有人（包括写代码的人）都以为"改字段先改契约"这句话够了，
    直到有人真的照契约去实现才暴露。结论：
    **只写"请遵守"的条款等于没有条款，可机读的契约内容必须配一条会红的测试。**

    ## 守的是两个方向（缺一个方向就等于只守一半）

    · **文档说了、实现没做** → 用户/前端照文档写，运行时才发现字段不存在；
    · **实现了、文档没写** → 下一个读文档的人不知道有这个字段，也可能把它删掉。

    ## 明确**不**在这里守的东西

    指标算法（KPI/block 的数字对不对）在 §1~§5 的用例里，不在本组。
    本组只看"契约的文件头、字段名、端点、CSV 声明"这些**能机读**的部分；
    契约里那些散文（为什么这么算、业务背景）机器判不了，只能靠 review。
    """

    def setUp(self):
        login_as(self.client, "qa_rpt_contract", superuser=True)

    # ---------- 小工具 ----------
    def contract(self):
        """读契约正文。**读不到直接红，不许 skip** —— skip 等于这条守卫不存在。"""
        self.assertTrue(
            CONTRACT_PATH.exists(),
            f"契约文件不存在：{CONTRACT_PATH}。"
            f"契约是唯一来源，它不在了就没有任何东西可守（也不要 skip 掩盖）")
        return CONTRACT_PATH.read_text(encoding="utf-8")

    def assert_in_contract(self, needle, why):
        """断言契约正文里有 `needle`。

        ⚠ 刻意用 `assertTrue(... in ...)` 而不是 `assertIn(needle, text)`：
        后者失败时会把**整份契约**（十几 KB）打印进报错，一次变异输出能刷满屏，
        真正要看的那句提示被淹掉。守卫要"红得可读" —— 报错信息是给下一个人的第一手材料。
        """
        self.assertTrue(needle in self.contract(), why)

    def report_of(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()["report"]

    # ---------- a) 版本号可解析且不落后 ----------
    def test_contract_exists_and_version_is_parseable_and_current(self):
        """契约首行的版本号必须能解析，且 ≥ v1.2（本轮实现的最低契约版本）。"""
        first_line = self.contract().splitlines()[0]
        matched = re.match(r"^# 报表壳契约（v(\d+)\.(\d+)", first_line)
        self.assertIsNotNone(
            matched,
            f"契约首行解析不出「# 报表壳契约（vX.Y」：{first_line!r}。"
            f"改标题格式会让这条守卫和所有引用版本号的地方一起失效")
        version = (int(matched.group(1)), int(matched.group(2)))
        self.assertGreaterEqual(
            version, (1, 2),
            f"契约版本 {version} 落后于实现（实现有 v1.2 的三处新增）。"
            f"实现先行、契约不动 = 下一份文档分叉")

    # ---------- b) 契约点名的字段，实现里真的存在 ----------
    def test_contract_fields_exist_in_the_response(self):
        """双向：契约文本里有这三个字段，响应 `report` 段里也必须真有。"""
        text = self.contract()
        report = self.report_of(URL_WAREHOUSE)
        for key in ("stale_days", "stale_days_source", "stale_days_source_label"):
            self.assertTrue(key in text,
                            f"契约没写 `{key}` —— 实现里有但文档没记，")

            self.assertIn(key, report,
                          f"契约写了 `{key}` 但响应里没有 —— "
                          f"前端照契约写会拿到 undefined")

    def test_contract_states_default_source_semantics(self):
        """`default` 的语义必须写死：是"库里没配置过"，不是"配成 30"。

        这条不是文字洁癖：两者对用户是同一件事、对排障不是 ——
        把"没人配过"显示成"有人配成 30"会让人白找一遍改配置的人。
        """
        text = self.contract()
        self.assert_in_contract("default", "契约没写 default 这个取值")
        self.assert_in_contract(
            "没配置过",
            "契约没写清 default = 库里没配置过（不是配成 30）")

    # ---------- c) 契约点名的端点都真的可路由 ----------
    def test_contract_endpoints_are_really_routable(self):
        """契约写的三个入口都必须真能路由到；顺序问题也在这条里守。"""
        text = self.contract()
        self.assert_in_contract("?format=csv", "契约没写 CSV 导出入口")
        self.assert_in_contract("/api/v1/reports/settings/", "契约没写设置端点")

        # 报表端点（两个 code）
        for code in ("warehouse", "production"):
            self.assertEqual(reverse("api-report", kwargs={"code": code}),
                             f"/api/v1/reports/{code}/")
            self.assertEqual(resolve(f"/api/v1/reports/{code}/").url_name,
                             "api-report")

        # CSV 导出**必须挂在同一个端点**（只加查询参数，不新增 path）
        csv_target = reverse("api-report", kwargs={"code": "warehouse"})
        self.assertEqual(resolve(csv_target).url_name, "api-report",
                         "CSV 导出另开了 path —— 导出必须与页面同一次取数")

        # 设置端点，且必须**先于** `<str:code>` 匹配
        self.assertEqual(reverse("api-report-settings"), URL_SETTINGS)
        matched = resolve(URL_SETTINGS)
        self.assertEqual(
            matched.url_name, "api-report-settings",
            f"/api/v1/reports/settings/ 被 <str:code> 通配吃掉了"
            f"（实际命中 {matched.url_name}，code={matched.kwargs.get('code')!r}）"
            f"—— 路由顺序错了，设置页会永久 404 未知报表")
        self.assertEqual(matched.kwargs, {},
                         "命中 settings 时不应该带 code 参数")

    # ---------- d) CSV 页脚的声明与契约一致 ----------
    def test_csv_footer_declaration_named_in_contract_exists(self):
        """契约要求 CSV 页脚第一行声明数据行数 —— 响应里必须真有这一行。

        与 `test_comment_declares_exact_data_row_count` 互补：
        那条守"数对不对"，这条守"契约说的东西存在不存在"。
        """
        self.assert_in_contract(
            "本文件共",
            "契约没写 CSV 页脚要声明数据行数 —— 那条注释就没了依据")
        r = self.client.get(URL_WAREHOUSE, {"format": "csv"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIn("text/csv", r["Content-Type"])
        text = r.content.decode("utf-8-sig")
        comments = [ln for ln in text.split("\r\n") if ln.startswith("#")]
        self.assertTrue(comments, "CSV 末尾没有口径说明段")
        self.assertIn("本文件共", comments[0],
                      f"契约要求第一行声明数据行数，实际第一行是：{comments[0][:60]!r}")

    # ---------- e) 反向：实现的元信息键都必须写进契约 ----------
    def test_every_report_meta_key_is_documented(self):
        """实现里 `report` 段的每个键都必须出现在契约文本里。

        为什么这里可以遍历 `report` 的全部键（而不像 KPI/block 那样要白名单）：
        `report` 段按契约设计**只放元信息**，业务数字都在 `kpis`/`blocks` 里。
        如果哪天有人往 `report` 里塞了一个业务字段，这条会红 —— 那次红是**对的**：
        要么写进契约，要么别放这里。
        """
        text = self.contract()
        warehouse = self.report_of(URL_WAREHOUSE)
        production = self.report_of(URL_PRODUCTION)
        for key in sorted(warehouse):
            self.assertTrue(key in text,
                            f"`report.{key}` 在实现里有、契约里没写 —— "
                            f"请先改契约（契约先行）而不是删掉这条断言")
        for key in sorted(production):
            self.assertTrue(key in text,
                            f"`report.{key}`（生产）在实现里有、契约里没写")

    def test_meta_key_whitelist_has_not_rotted(self):
        """白名单自己也要守：里面每个键都必须真的出现在某个报表的 report 段里。

        否则这份名单会烂成"列了一堆不存在的字段"，而上一组测试还在为它们背书。
        """
        warehouse = self.report_of(URL_WAREHOUSE)
        production = self.report_of(URL_PRODUCTION)
        actually_present = set(warehouse) | set(production)
        phantom = set(CONTRACT_META_KEYS) - actually_present
        self.assertEqual(
            phantom, set(),
            f"CONTRACT_META_KEYS 里有实现中不存在的键：{sorted(phantom)} —— "
            f"契约与守卫名单都该跟着实现一起改（或这个键真的被删了）")

    # ---------- f) #142 触摸判据的三份副本必须逐字一致 ----------
    def _criterion_diagnostics(self):
        """失败时附带的**证据**：三份文件的 mtime/size + 现在几点 + `git status` 相关行。

        为什么把证据写进失败文案（2026-10-30 加）：
        这条守卫读的是**工作区**文件，所以别人正在写/恢复这三份文件时会误报。
        那次定性成"并发误报"，是因为有人手动跑了 `stat` 与 `git status`。
        下一个看到红的人如果没有这些数字，只会怀疑"是不是真的不一致"，然后跑去改文档 ——
        方向从一开始就是错的。把证据放在他眼前，5 秒就能判断。

        刻意**不**在这里做任何重试/sleep（team-lead 的要求）：
        自动重试会把"真的分叉"也一起吞掉 —— 那是"跳过=假绿"的另一种写法。
        误报只能靠人复跑，不能靠测试自己再跑一遍。
        """
        lines = [f"现在 {datetime.datetime.now().strftime('%H:%M:%S')}"]
        for rel in CRITERION_FILES:
            path = pathlib.Path(settings.BASE_DIR) / rel
            if not path.exists():
                lines.append(f"  {rel}: **不存在**")
                continue
            st = path.stat()
            mtime = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S")
            lines.append(f"  {rel}: mtime={mtime} size={st.st_size}")
        try:
            done = subprocess.run(
                ["git", "status", "--porcelain", "--", *CRITERION_FILES],
                cwd=str(settings.BASE_DIR),
                capture_output=True, text=True, timeout=10)
            out = (done.stdout or "").strip()
            lines.append("git status --porcelain -- <三份文件>："
                         + (out if out else "（干净：无 M / D / ??）"))
            # 只给 status 不够：**内容没变的 M（只是 mtime 变了）**会让人白查一遍"谁改了文档"。
            # `git diff --stat` 为空 = 内容与 HEAD 一致，这一行直接把那种误判掐掉。
            diff = subprocess.run(
                ["git", "diff", "--stat", "--", *CRITERION_FILES],
                cwd=str(settings.BASE_DIR),
                capture_output=True, text=True, timeout=10)
            diff_out = (diff.stdout or "").strip()
            lines.append("git diff --stat -- <三份文件>："
                         + (diff_out if diff_out else "（空 = 内容与 HEAD 一致，不必查『谁改的』）"))
        except Exception as exc:                      # git 不在或超时都不该掩盖原问题
            lines.append(f"git status/diff 取不到（{exc.__class__.__name__}），跳过这两行")
        return "\n".join(lines)

    def test_race_detection_helper(self):
        """`_read_criterion` 必须能识别"读取期间被写入"，且不把它当措辞问题。

        为什么单独测这个小函数：它是【并发写入，无法判定】这一分支的唯一入口。
        真并发在测试里没法稳定复现，但可以用 mock 把两次 `stat()` 造成不同的
        `st_mtime_ns` —— 这测的正是"判据本身能不能分辨撞车"，不是撞车本身。
        """
        path = pathlib.Path(settings.BASE_DIR) / CRITERION_FILES[0]
        real_ns = path.stat().st_mtime_ns

        # 用最小替身代替 os.stat_result：`_read_criterion` 只读 st_mtime_ns 一个字段，
        # 而 os.stat_result 是不可变结构（Py3.14 上是 __replace__，跨版本写法不一致），
        # 造替身比"改一个字段"更稳、也更说明我们只依赖这一个字段。
        same = mock.Mock(st_mtime_ns=real_ns)
        moved = mock.Mock(st_mtime_ns=real_ns + 1)

        # ① 读前读后 mtime_ns 不同 → raced=True（模拟"读取期间被写入"）
        with mock.patch.object(pathlib.Path, "stat", side_effect=[same, moved]):
            _text, raced, before_ns, after_ns = self._read_criterion(path)
        self.assertTrue(raced, "读前读后 mtime_ns 变了却没识别成【并发写入】")
        self.assertNotEqual(before_ns, after_ns)

        # ② 读前读后一致 → raced=False（不能把正常读取也报成并发）
        with mock.patch.object(pathlib.Path, "stat", return_value=same):
            _text, raced, before_ns, after_ns = self._read_criterion(path)
        self.assertFalse(raced, "没发生并发写入却报【并发写入】—— 会掩盖真的措辞分叉")
        self.assertEqual(before_ns, after_ns)

    @staticmethod
    def _read_criterion(path):
        """读一份判据文件，并**检测"读取期间是否被写入"**。返回 `(text, raced, before_ns, after_ns)`。

        为什么要在读之前/之后各记一次 `st_mtime_ns`（2026-10-30 加，team-lead 要求）：
        守卫读的是**工作区**文件，别人在同一瞬间写/恢复它时，读到可能是半个文件，
        于是报出一个"措辞不一致"——**方向是错的**：没人改措辞，只是撞车了。

        这条把"撞车"变成**机器可判**的第三种结论，而不是靠读文案的人记得去复跑
        （"红了先复跑"这句话在焦虑时最容易被跳过）。

        ⚠ 用 `st_mtime_ns` 而不是 `st_mtime`：后者是浮点秒，同一秒内的两次写可能相等；
        `ns` 版本在 Windows 上也能分辨毫秒级写入。

        ⚠ **检测到并发写入仍然是 FAIL**（由调用方报【并发写入，无法判定】），
        不是 `skipTest`、不是 pass、也不是自动重试 —— 那三种做法都是"跳过=假绿"的变体。
        """
        before_ns = path.stat().st_mtime_ns
        text = path.read_text(encoding="utf-8")
        after_ns = path.stat().st_mtime_ns
        return text, before_ns != after_ns, before_ns, after_ns

    def test_touch_criterion_is_identical_in_all_copies(self):
        """触摸判据在「契约 / 实现说明 / 真机台账」三处必须逐字一致（2026-10-30）。

        ## 为什么要守一份"文档之间的一致性"

        这三份是给三种读者的：契约给前后端当验收依据、实现说明给维护者、
        台账给车间同事在触摸屏前照着填。**冗余在这里是功能** —— 现场那份若改成
        "判据见契约 §3.1"，填表的人就会去翻第二份文档，然后不填了。

        但冗余必然各自演化：本轮已经分叉过一次（`13 个都 ≥44` vs `13 个宽高均 ≥44`），
        是人工逐条 grep 才发现的。而"改一处要记得改三处"这种纪律，**挡不住
        下一个不知道有三份的人**。所以把那次人工 grep 固化成这条测试。

        ## 三种结论互斥、各自可 grep（2026-10-30 加第三种）

        | 输出标记 | 含义 | 该怎么办 |
        |---|---|---|
        | `【路径问题】` | 文件不在（移动/改名/删除） | 同步 `CRITERION_FILES` + `docs/reports.md` 指针 |
        | `【并发写入，无法判定】` | 读的同一瞬间有人写它，读到可能不完整 | **复跑一次**（连两次才是持续在写） |
        | `【措辞问题】` | 文件在、某句被改了 | 改文档，**不是**改/删 `CRITERION_STRINGS` |

        第三种是这一分支存在的理由：它和"措辞分叉"看起来一模一样（都是缺句），
        但修法完全相反 —— 按措辞问题去改文档，会把本来正确的句子改错。

        ⚠ `【并发写入，无法判定】` 是**失败**，不是跳过、不是 pass、不是自动重试。
        "这次判不了" ≠ "没问题"；用 skip 表示它，就是"跳过=假绿"的另一种写法。

        ## 报错要求：点名到"哪个文件缺哪一句"

        刻意**不** compare 整段文本 —— 那会和 `assertIn(x, 十几 KB 的契约全文)` 一样
        把整份文档刷进报错，真正要看的那行被淹掉。这里逐句 `in` 判断，失败时只列
        "文件 : 缺句"，一次就能看清要补哪儿。

        **两种红必须分开报**（修法完全不同，混在一起会把人引向错误方向）：
          · **文件不在** → 是路径问题：台账被移动/改名了。要同步 `docs/reports.md`
            里那行指针，以及本文件 `CRITERION_FILES` 的路径。
          · **文件在、某句缺** → 是措辞问题：三处里有一处被改了措辞。
        若两种都报成"acceptance.md 缺 X 句"，下一个人会去改措辞，而真正的问题在路径。
        ## 为什么不改成读 `git show HEAD:<path>`（有人会提这个建议）

        那样确实**永不误报**，但代价是把"提交前发现分叉"换成"推送后才发现" ——
        而这条守卫存在的全部意义就是**在文件还没进库的时候**抓住分叉
        （本轮三次分叉全都是提交前抓到的：`13 个都 ≥44`、`?format=csv` 的字段、
        `default` 语义）。为了消除误报而放弃主要能力，是拿功能换安静。
        正确做法是**误报时带着证据让人复跑**，而不是让测试自己变安静。

        **本守卫不做任何自动重试 / sleep**：自动重试会把"真的分叉"一起吞掉，
        那是"跳过=假绿"的另一种写法。
        """
        missing_files, raced, missing_strings = [], [], []
        for rel in CRITERION_FILES:
            path = pathlib.Path(settings.BASE_DIR) / rel
            if not path.exists():
                # 删掉台账/说明书时必须同步删本条测试，否则守卫会替一个不存在的
                # 文件背书 —— 那是"假绿"的另一种形态
                missing_files.append(
                    f"{rel}：文件不存在 → 这份被判据守卫读取的文件被**移动/改名/删除了**。"
                    f"请同步三处：① 本文件 CRITERION_FILES 里的路径；"
                    f"② `docs/reports.md` §1.6 指向它的那行指针；"
                    f"③ 若确已废弃，则同时删掉本条测试（别留一条替不存在文件背书的守卫）")
                continue
            text, was_raced, before_ns, after_ns = self._read_criterion(path)
            if was_raced:
                # 读到一半文件被改了 → 这一次**判不了**。但仍算 FAIL（见 docstring：
                # "判不了"不等于"没问题"），只是不给错误方向。
                raced.append(f"{rel}：读取期间被写入（mtime_ns {before_ns} → {after_ns}）")
                continue
            for needle in CRITERION_STRINGS:
                if needle not in text:
                    missing_strings.append(f"{rel}：缺 {needle!r}")

        if missing_files or raced or missing_strings:
            parts = []
            if missing_files:
                parts.append("【路径问题】\n  " + "\n  ".join(missing_files))
            if raced:
                parts.append(
                    "【并发写入，无法判定】下面这些文件在**本测试读取的同一瞬间**被写入，"
                    "读到的可能不是完整内容 —— 这次判不了，**但仍然是失败**"
                    "（不是跳过：跳过等于假绿）。**请复跑一次**；"
                    "连续两次都报【并发写入】才说明有人持续在写：\n  "
                    + "\n  ".join(raced))
            if missing_strings:
                parts.append(
                    "【措辞问题】三处副本里有一处被改了措辞，"
                    "把文档改回与 `docs/report_contract.md` §3.1 逐字一致"
                    "（改判据 = 改 3 份文档 + CRITERION_STRINGS）；"
                    "**不要**靠删清单里的字符串来让它变绿：\n  "
                    + "\n  ".join(missing_strings))
            self.fail(
                "触摸判据守卫不通过：\n" + "\n".join(parts)
                + "\n\n【并发误报排查】本守卫读的是**工作区**文件：若他人此刻正在写/恢复"
                  "这三份文件，会误报。看下面的 mtime 与 git status —— "
                  "**mtime 就在刚才、或 git status 里有 M/D，先复跑一次**；"
                  "连跑两次都红才是真的措辞分叉。\n"
                  "（本守卫不会自动重试：自动重试会把真分叉一起吞掉。）\n"
                + self._criterion_diagnostics())
