"""空间树 / 楼栋指标（``mdm/site_api.py``）的回归测试。

契约：``report/twin_space_api_contract.md``（任务 #2），口径：``report/twin_metrics_spec.md``（任务 #3）。
本文件的核心是**五条不变式**，不是字段快照：

1. **权限只在 tree 下发一次**，metrics 里"有没有数字"与"有没有权限"必须可区分
   —— ``access=="none"`` 时数字是 ``null``（不是 ``0``）。
2. **``machine_count`` / ``display_mode`` 不按权限过滤**（结构事实），
   ``access`` / ``hidden_zone_count`` 按权限过滤。若前者被套上 ``scoped()``，
   受限用户会看到满屏"机台未录入"。
3. **``display_mode`` 不看 ``Building.kind``** —— ``4#`` 的 kind 是 asrs，
   但它装着 80 台制袋机。按 kind 判会把全厂最大的楼标成"仓库"。
4. **工单归属锚在 ``Machine.space_zone``**，且**归属不唯一时不摊派**
   （整批进 ``unattributed``）。漏计有角标，错计没有。
5. **``revision`` 覆盖到 ``FloorLevel`` / ``SpaceZone``** —— 这两张表没有
   ``updated_at``，所以"取 max(updated_at)"这条常规路子在这里是错的。
"""

import json
from datetime import datetime, time
from decimal import Decimal
from unittest import mock

from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext, override_settings
from django.utils import timezone

from common.tests import make_customer, make_user
from mdm.models import (Building, BuildingKind, FloorLevel, Machine, Product,
                        SpaceZone, Uom, ZoneKind)
from mdm.site_api import (ATTRIB_DECLARATION, ATTRIB_MACHINE, ATTRIB_NONE,
                          MODE_MACHINE_MISSING, MODE_NON_PRODUCTION,
                          MODE_PRODUCTION, _revision)
from mes.models import (DispatchList, ReportRecord, WoStatus, WorkOrder)

TREE = "/api/v1/mdm/site/tree/"
METRICS = "/api/v1/mdm/site/metrics/"


def _login(username):
    c = Client()
    c.force_login(username if hasattr(username, "pk")
                  else make_user(username, role="生产主管"))
    return c


class SiteFixture:
    """一套最小的厂区：3 栋楼 —— 有机台的 / 纯仓储 / 有业务但没机台。

    刻意**不用** ``WorldMixin``：它造的机台没有 ``space_zone``，
    会污染本文件要断言的机台归属与 ``machine_count``。
    """

    @classmethod
    def build(cls):
        # ---- 楼栋 ----
        cls.b_prod = Building.objects.create(
            code="1#", name="1#楼（生产）", kind=BuildingKind.PRODUCTION,
            batch="一期", floor_count=1, cx=100000, cy=100000,
            width=60000, depth=40000)
        cls.b_wh = Building.objects.create(
            code="2#", name="2#楼（仓储）", kind=BuildingKind.WAREHOUSE,
            floor_count=1, cx=200000, cy=100000, width=50000, depth=30000)
        cls.b_missing = Building.objects.create(
            code="3#", name="3#楼（有业务无机台）",
            kind=BuildingKind.PRODUCTION, floor_count=1,
            cx=300000, cy=100000, width=50000, depth=30000)
        # 4#：故意用 asrs（立体库）但装生产机台 —— 复刻真实数据里 4# 的坑
        cls.b_asrs = Building.objects.create(
            code="4#", name="4#楼（立库+制袋）", kind=BuildingKind.ASRS,
            floor_count=2, cx=400000, cy=100000, width=60000, depth=40000,
            props={"linked_to": ["1#"], "link_kind": "连廊"})

        # ---- 楼层 ----
        cls.f1 = FloorLevel.objects.create(building=cls.b_prod, level=0,
                                           name="1F", height=8000)
        cls.f2 = FloorLevel.objects.create(building=cls.b_wh, level=0,
                                           name="1F", height=6000)
        cls.f3 = FloorLevel.objects.create(building=cls.b_missing, level=0,
                                           name="1F", height=8000)
        cls.f4a = FloorLevel.objects.create(building=cls.b_asrs, level=0,
                                            name="1F", height=8000)
        cls.f4b = FloorLevel.objects.create(building=cls.b_asrs, level=1,
                                            name="2F", height=8000)

        # ---- 区域 ----
        # z_fabric：声明 fabric 且真的装着 fabric 机台 → R1 归属
        cls.z_fabric = SpaceZone.objects.create(
            floor=cls.f1, code="fabric", name="制布车间",
            kind=ZoneKind.MACHINE, workshop="fabric",
            ox=400, oy=400, w=28000, h=19000)
        # z_bag：声明 bag 但一台机都没有，且 bag 只在这里被声明 → R3 归属
        cls.z_bag = SpaceZone.objects.create(
            floor=cls.f1, code="bag", name="制袋区",
            kind=ZoneKind.MACHINE, workshop="bag",
            ox=30000, oy=400, w=28000, h=19000)
        # z_store：库区，workshop='' → 规则 R0，对所有人可见，但没有工单口径
        cls.z_store = SpaceZone.objects.create(
            floor=cls.f2, code="fg", name="成品仓",
            kind=ZoneKind.STORAGE, workshop="",
            ox=400, oy=400, w=48000, h=28000)
        # z_flexo：声明 flexo 且无机台 → machine_missing 的区级形态
        cls.z_flexo = SpaceZone.objects.create(
            floor=cls.f3, code="flexo", name="柔印区",
            kind=ZoneKind.MACHINE, workshop="flexo",
            ox=400, oy=400, w=28000, h=19000)
        # z_print：在 4# 2F，装着 print 机台（跨楼栋的第二个车间）
        cls.z_print = SpaceZone.objects.create(
            floor=cls.f4b, code="print", name="凹印车间",
            kind=ZoneKind.MACHINE, workshop="print",
            ox=400, oy=400, w=28000, h=19000)

        # ---- 机台 ----
        cls.m1 = Machine.objects.create(
            code="QA-S-F1", name="制布机1", workshop="fabric",
            status="running", space_zone=cls.z_fabric)
        cls.m2 = Machine.objects.create(
            code="QA-S-F2", name="制布机2", workshop="fabric",
            status="standby", space_zone=cls.z_fabric)
        cls.m3 = Machine.objects.create(
            code="QA-S-P1", name="凹印机1", workshop="print",
            status="fault", space_zone=cls.z_print)
        # 未挂区的机台：machine_count 不应把它算进任何楼栋，且序列化不能炸
        cls.m_orphan = Machine.objects.create(
            code="QA-S-ORPHAN", name="未归属机台", workshop="fabric")

        # ---- 产品 / 订单 / 工单 ----
        # category 必填：mdm.Product 的 CheckConstraint 要求成品有袋型
        cls.p_wan = Product.objects.create(
            code="QA-S-PROD-WAN", name="万个计量品", workshop="fabric",
            unit=Uom.WAN_PIECE, category="roll")
        cls.p_piece = Product.objects.create(
            code="QA-S-PROD-PC", name="个计量品", workshop="fabric",
            unit=Uom.PIECE, category="roll")
        cls.so_wan = _make_order(cls.p_wan, "QA-S-SO-WAN")
        cls.so_piece = _make_order(cls.p_piece, "QA-S-SO-PC")

        cls.wo_f1 = _make_wo(cls.so_wan, "fabric", "QA-S-WO-1",
                             status=WoStatus.RUNNING)
        cls.wo_f2 = _make_wo(cls.so_wan, "fabric", "QA-S-WO-2",
                             status=WoStatus.NOT_STARTED,
                             plan_end=timezone.now() - timezone.timedelta(days=1))
        cls.wo_bag = _make_wo(cls.so_piece, "bag", "QA-S-WO-3",
                              status=WoStatus.NOT_STARTED)
        # composite：没有任何区声明它、也没有机台 → 必须进 unattributed
        cls.wo_un = _make_wo(cls.so_piece, "composite", "QA-S-WO-4",
                             status=WoStatus.RUNNING)


def _make_order(product, no):
    from om.models import SalesOrder
    return SalesOrder.objects.create(
        order_no=no, customer=make_customer("QA-S 客户"),
        product=product, total_qty=Decimal("100"), delivery_date="2030-01-01")


def _make_wo(order, workshop, no, **extra):
    """建工单 + 一张对应车间的派工单（工单本身无车间字段了）。

    数字孪生的指标接口要按车间归属统计工单，所以夹具必须给出车间 ——
    新层级里这个信息在派工单上，所以这里补一张。

    ⚠ 派工单用 ``pending`` 而不是 ``assigned``：
    2026-10-22 加了数据库约束 ``dispatch_machine_required_after_assigned``
    （已派工及之后必须有机器）。本夹具只关心**车间归属**，不关心派工状态，
    而造机器会污染"机台总数 == 已归属机台数"那类断言（多出来的机台没有区域）。
    所以这里停在「待派工」—— 既满足约束，也不给机台表添噪声。
    """
    from mes.models import DispatchList

    wo = WorkOrder.objects.create(
        wo_no=no, sales_order=order, product=order.product,
        plan_qty=Decimal("50"), **extra)
    DispatchList.objects.create(dispatch_no=f"QA-DP-{no}", work_order=wo,
                                workshop=workshop, plan_qty=Decimal("50"),
                                status="pending")
    return wo


# ============================================================
# 1. tree：形状、精度、形态
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteTreeShapeTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_site_admin", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)

    def _tree(self):
        r = self.client.get(TREE)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def test_top_level_contract(self):
        d = self._tree()
        self.assertEqual(d["unit"], "mm")
        # 原点必须是西南角；服务器不会把人画到右上角去
        self.assertEqual(d["origin"], "site_sw")
        self.assertEqual(d["axes"],
                         {"x": "east", "y": "north", "y_screen": "down"})
        self.assertEqual(len(d["revision"]), 16)
        self.assertEqual(len(d["buildings"]), 4)

    def test_bounds_equals_building_bbox(self):
        """bounds 必须等于由 buildings 现算的包围盒（自证，不接受写死）。"""
        d = self._tree()
        xs_min = min(b["cx"] - b["width"] // 2 for b in d["buildings"])
        xs_max = max(b["cx"] + b["width"] // 2 for b in d["buildings"])
        ys_min = min(b["cy"] - b["depth"] // 2 for b in d["buildings"])
        ys_max = max(b["cy"] + b["depth"] // 2 for b in d["buildings"])
        self.assertEqual(d["bounds"], {"min_x": xs_min, "min_y": ys_min,
                                       "max_x": xs_max, "max_y": ys_max})

    def test_rotation_is_number_not_string(self):
        """``Building.rotation`` 是 DecimalField，序列化成 "0.00" 会让前端
        ``rotation.toFixed(2)`` 抛 TypeError —— 契约钉死 number。"""
        for b in self._tree()["buildings"]:
            self.assertIsInstance(b["rotation"], float, b["code"])

    def test_floor_count_is_len_not_column(self):
        """``floor_count`` 用行数而不是表字段：两者不一致时画的是行数。"""
        b4 = Building.objects.get(code="4#")
        self.assertEqual(b4.floor_count, 2)
        FloorLevel.objects.create(building=b4, level=2, name="3F")
        d = self._tree()
        b = [x for x in d["buildings"] if x["code"] == "4#"][0]
        self.assertEqual(b["floor_count"], 3)
        self.assertEqual(len(b["floors"]), 3)
        self.assertIn("floor_count_mismatch",
                      [w["code"] for w in d["warnings"]])

    def test_precision_flags_present(self):
        """楼栋长宽是假设值 —— 必须能被界面读出来（否则 L2 的等分网格
        会被当成真图纸）。"""
        for b in self._tree()["buildings"]:
            self.assertEqual(b["precision"], {
                "position": "assumed", "footprint": "assumed",
                "rotation": "unverified", "layout": "synthetic"})

    def test_links_from_props_whitelist(self):
        """连廊只从 props 白名单化输出，不直吐 props。"""
        d = self._tree()
        b4 = [x for x in d["buildings"] if x["code"] == "4#"][0]
        self.assertEqual(b4["links"], [{"to": "1#", "kind": "连廊"}])
        self.assertNotIn("props", b4)

    def test_zone_key_components_present(self):
        """``(level, code)`` 才是唯一约束 —— code 只在楼层内唯一，
        所以前端必须能拿到 building + level 才能还原键。"""
        d = self._tree()
        for b in d["buildings"]:
            for f in b["floors"]:
                self.assertIsInstance(f["level"], int)
                for z in f["zones"]:
                    self.assertTrue(z["code"])
                    self.assertIn(z["display_mode"],
                                  (MODE_PRODUCTION, MODE_MACHINE_MISSING,
                                   MODE_NON_PRODUCTION))

    def test_declared_without_equipment_warning(self):
        """声明了车间但无设备必须出告警（今天真数据里有 10 处）。"""
        codes = [w["code"] for w in self._tree()["warnings"]]
        self.assertIn("declared_without_equipment", codes)


# ============================================================
# 2. display_mode：不看 Building.kind
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteTreeDisplayModeTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_site_admin2", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)
        d = self.client.get(TREE).json()
        self.by_code = {b["code"]: b for b in d["buildings"]}

    def test_asrs_kind_with_machines_is_production(self):
        """4# 的 kind 是 asrs，但 2F 装着打印车间 —— 必须是 production。"""
        self.assertEqual(self.by_code["4#"]['kind'], BuildingKind.ASRS)
        self.assertEqual(self.by_code["4#"]["display_mode"], MODE_PRODUCTION)
        self.assertEqual(self.by_code["4#"]["machine_count"], 1)

    def test_machine_zone_without_machine_is_machine_missing(self):
        """3#：有 kind=machine 的区，但 0 台机 → 「机台未录入」，不是 0 也不是 —。"""
        self.assertEqual(self.by_code["3#"]["display_mode"],
                         MODE_MACHINE_MISSING)
        self.assertEqual(self.by_code["3#"]["machine_count"], 0)

    def test_warehouse_is_non_production(self):
        self.assertEqual(self.by_code["2#"]["display_mode"],
                         MODE_NON_PRODUCTION)

    def test_zone_level_display_mode(self):
        d = self.client.get(TREE).json()
        b3 = [x for x in d["buildings"] if x["code"] == "3#"][0]
        zone = b3["floors"][0]["zones"][0]
        self.assertEqual(zone["display_mode"], MODE_MACHINE_MISSING)
        b2 = [x for x in d["buildings"] if x["code"] == "2#"][0]
        self.assertEqual(b2["floors"][0]["zones"][0]["display_mode"],
                         MODE_NON_PRODUCTION)

    def test_orphan_machine_not_counted(self):
        """没挂区的机台不进任何楼栋的 machine_count（否则 4 栋加起来不等于总数）。"""
        total = sum(b["machine_count"] for b in self.by_code.values())
        assigned = Machine.objects.exclude(space_zone=None).count()
        self.assertEqual(total, assigned)


# ============================================================
# 3. 权限：access / hidden_zone_count 过滤，machine_count 不过滤
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteTreePermissionTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()
        make_user("qa_site_chief", role="车间主任", workshops=["fabric"])

    def test_partial_full_none(self):
        """fabric-only 用户：
        1# = partial（fabric 在授权内、bag 在外）；2# = full（库区走 R0）；
        4# = none（只有 print）。
        """
        c = Client()
        c.force_login(make_user("qa_site_chief2", role="车间主任",
                                workshops=["fabric"]))
        d = c.get(TREE).json()
        by = {b["code"]: b for b in d["buildings"]}
        self.assertEqual(by["1#"]["access"], "partial")
        self.assertEqual(by["1#"]["hidden_zone_count"], 1)
        self.assertEqual(by["2#"]["access"], "full")
        self.assertEqual(by["4#"]["access"], "none")
        self.assertEqual(by["4#"]["hidden_zone_count"], 1)

    def test_machine_count_not_scoped(self):
        """**关键守卫**：``machine_count`` 不能按权限过滤。

        若有人给它套上 ``scoped()``，fabric-only 用户看 4# 会得到 0 台 →
        被判成「机台未录入」—— 而那栋楼真的有一台机。
        """
        c = Client()
        c.force_login(make_user("qa_site_chief3", role="车间主任",
                                workshops=["fabric"]))
        d = c.get(TREE).json()
        by = {b["code"]: b for b in d["buildings"]}
        # 没有任何 fabric 机台在 4#，但 machine_count 仍是全量 1
        self.assertEqual(by["4#"]["machine_count"], 1)
        self.assertEqual(by["4#"]["display_mode"], MODE_PRODUCTION)

    def test_shared_zone_visible_to_everyone(self):
        """``workshop=''`` 的库区按 R0 对所有人可见（否则 L2 一片空白）。"""
        c = Client()
        c.force_login(make_user("qa_site_chief4", role="车间主任",
                                workshops=["fabric"]))
        d = c.get(TREE).json()
        by = {b["code"]: b for b in d["buildings"]}
        store = by["2#"]["floors"][0]["zones"][0]
        self.assertEqual(store["code"], "fg")
        self.assertEqual(store["access"], "full")

    def test_no_grant_sees_no_business_zone(self):
        """未授权任何车间：连全厂共用库区也不该看到（scoped 的"空集合"语义）。"""
        c = Client()
        c.force_login(make_user("qa_site_none", role="车间主任",
                                workshops=[]))
        d = c.get(TREE).json()
        by = {b["code"]: b for b in d["buildings"]}
        self.assertEqual(by["1#"]["access"], "none")
        # 空集合 → 连 workshop='' 也不可见，所以 2# 的库区也不给
        self.assertEqual(by["2#"]["floors"][0]["zones"][0]["access"], "none")

    def test_tree_logs_structure_revision(self):
        """每次 tree 请求留一行 ``site_tree revision=... scope=... user=...``。

        服务端无状态，记不了 old→new；所以靠**相邻两行 diff** 发现"结构什么时候变的"。
        这条日志是为"不会被记录的事件"（直接改库把机台换栋）准备的唯一线索。
        """
        c = Client()
        c.force_login(make_user("qa_site_log", role="系统管理员"))
        with self.assertLogs("mdm.site_api", level="INFO") as cm:
            r = c.get(TREE)
        self.assertEqual(r.status_code, 200)
        joined = "\n".join(cm.output)
        self.assertIn("site_tree revision=", joined)
        self.assertIn("user=", joined)

    def test_etag_differs_by_scope(self):
        """ETag 必须含权限域哈希：否则换班登录后 B 会拿到 A 的 access。"""
        c_admin = Client()
        c_admin.force_login(make_user("qa_site_sa", role="系统管理员"))
        c_chief = Client()
        c_chief.force_login(make_user("qa_site_chief5", role="车间主任",
                                      workshops=["fabric"]))
        e1 = c_admin.get(TREE).headers["ETag"]
        e2 = c_chief.get(TREE).headers["ETag"]
        self.assertNotEqual(e1, e2)
        # revision 部分相同（同一份结构），只有 scope 标签不同
        self.assertEqual(e1.split(".")[0], e2.split(".")[0])


# ============================================================
# 4. 缓存：ETag / 304 / revision 覆盖面
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteTreeCacheTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_site_cache", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)

    def test_headers(self):
        r = self.client.get(TREE)
        # 必须 private（响应按人不同）+ no-cache（no-store 会让 304 永不发生）
        self.assertEqual(r.headers["Cache-Control"], "private, no-cache")
        self.assertIn("Cookie", r.headers["Vary"])

    def test_304_on_repeat(self):
        r1 = self.client.get(TREE)
        r2 = self.client.get(TREE, HTTP_IF_NONE_MATCH=r1.headers["ETag"])
        self.assertEqual(r2.status_code, 304)
        self.assertEqual(r2.content, b"")
        # 304 也必须带 ETag，否则下一次请求就拿不到可比较的值
        self.assertEqual(r2.headers["ETag"], r1.headers["ETag"])

    def test_304_strips_weak_prefix_and_quotes(self):
        """浏览器/代理会发 ``W/"..."`` 或带引号 —— 直接字符串比较永远打不中。"""
        etag = self.client.get(TREE).headers["ETag"]
        bare = etag.strip('"')
        for variant in (f'W/{etag}', bare, f'W/"{bare}"'):
            r = self.client.get(TREE, HTTP_IF_NONE_MATCH=variant)
            self.assertEqual(r.status_code, 304, variant)

    def test_revision_changes_on_spacezone_edit(self):
        """**SpaceZone 没有 updated_at** —— 这是唯一能证明哈希覆盖了它的方式。"""
        before = self.client.get(TREE).json()["revision"]
        z = SpaceZone.objects.get(code="print")
        z.oy = z.oy + 1
        z.save()
        after = self.client.get(TREE).json()["revision"]
        self.assertNotEqual(before, after)

    def test_revision_changes_on_floor_edit(self):
        before = self.client.get(TREE).json()["revision"]
        f = FloorLevel.objects.get(code=None) if False else \
            FloorLevel.objects.get(building__code="1#", level=0)
        f.height = 9000
        f.save()
        self.assertNotEqual(before, self.client.get(TREE).json()["revision"])

    def test_revision_changes_on_machine_move(self):
        """机台换区不改 B/F/Z 三张表，但会改 machine_count 与归属。"""
        before = self.client.get(TREE).json()["revision"]
        m = Machine.objects.get(code="QA-S-ORPHAN")
        m.space_zone = SpaceZone.objects.get(code="print")
        m.save()
        d = self.client.get(TREE).json()
        self.assertNotEqual(before, d["revision"])
        b4 = [x for x in d["buildings"] if x["code"] == "4#"][0]
        self.assertEqual(b4["machine_count"], 2)

    def test_revision_stable_across_calls(self):
        """什么都没改时 revision 不能变 —— 否则 304 永远打不中。"""
        a = self.client.get(TREE).json()["revision"]
        b = self.client.get(TREE).json()["revision"]
        self.assertEqual(a, b)

    def test_metrics_has_no_store_and_no_etag(self):
        r = self.client.get(METRICS)
        self.assertEqual(r.headers["Cache-Control"], "no-store")
        self.assertNotIn("ETag", r.headers)


# ============================================================
# 5. metrics：口径、归属、未归属桶、守恒
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteMetricsTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_site_met", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)
        r = self.client.get(METRICS)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.m = r.json()
        self.by_b = {b["code"]: b for b in self.m["buildings"]}
        self.zones = {(z["building"], z["level"], z["code"]): z
                      for z in self.m["zones"]}

    def test_unassigned_and_unmapped_orders_share_the_same_report(self):
        WorkOrder.objects.create(wo_no="QA-S-NO-DISPATCH", sales_order=self.so_piece,
                                 product=self.so_piece.product, plan_qty=Decimal("5"),
                                 status=self.wo_un.status)
        data = self.client.get(METRICS).json()["unattributed"]
        self.assertEqual([row["workshop"] for row in data["works"]], ["composite", None])
        self.assertEqual(data["open_wo"], sum(row["open_wo"] for row in data["works"]))

    def test_building_fields_are_counts_only(self):
        """L1 不出产量类：只有 open_wo / overdue_wo / attribution。"""
        for b in self.m["buildings"]:
            self.assertEqual(set(b),
                             {"code", "open_wo", "overdue_wo", "attribution"})

    def test_open_and_overdue(self):
        # fabric 2 张（1 张超期）+ bag 1 张 → 都在 1#
        self.assertEqual(self.by_b["1#"]["open_wo"], 3)
        self.assertEqual(self.by_b["1#"]["overdue_wo"], 1)

    def test_overdue_is_timestamp_compare(self):
        """超期 = 未完工 且 plan_end < now()，不是"日期比今天早"。"""
        wo = WorkOrder.objects.get(wo_no="QA-S-WO-2")
        wo.plan_end = timezone.now() + timezone.timedelta(hours=1)
        wo.save()
        m = self.client.get(METRICS).json()
        self.assertEqual({b["code"]: b for b in m["buildings"]}
                         ["1#"]["overdue_wo"], 0)

    def test_done_wo_not_counted(self):
        wo = WorkOrder.objects.get(wo_no="QA-S-WO-1")
        wo.status = WoStatus.DONE
        wo.save()
        m = self.client.get(METRICS).json()
        self.assertEqual({b["code"]: b for b in m["buildings"]}
                         ["1#"]["open_wo"], 2)

    def test_attribution_machine_vs_declaration(self):
        """1# 里 fabric 走 R1（有机台）、bag 走 R3（唯一声明）→ 楼栋级 mixed。"""
        self.assertEqual(self.by_b["1#"]["attribution"], "mixed")
        self.assertEqual(
            self.zones[("1#", 0, "fabric")]["attribution"], ATTRIB_MACHINE)
        self.assertEqual(
            self.zones[("1#", 0, "bag")]["attribution"], ATTRIB_DECLARATION)
        self.assertEqual(self.zones[("1#", 0, "bag")]["open_wo"], 1)

    def test_unattributed_bucket(self):
        """没有任何区声明 composite → 不猜，进未归属桶并带车间名。"""
        un = self.m["unattributed"]
        self.assertEqual(un["open_wo"], 1)
        self.assertEqual([w["workshop"] for w in un["works"]], ["composite"])

    def test_conservation(self):
        """唯一能证明"聚合没丢数"的检查：Σ楼栋 + 未归属 == 全厂。"""
        total = WorkOrder.objects.exclude(status=WoStatus.DONE).count()
        s = sum(b["open_wo"] for b in self.m["buildings"]
                if b["open_wo"] is not None)
        self.assertEqual(s + self.m["unattributed"]["open_wo"], total)
        # 区级之和 == 楼栋级之和（今天所有归属都唯一）
        zs = sum(z["open_wo"] for z in self.m["zones"]
                 if z["open_wo"] is not None)
        self.assertEqual(zs, s)

    def test_zone_membership_invariant(self):
        """zones 的键集 == tree 里 {display_mode != non_production} 的可见区。

        这条不变式让"某行缺失"只有一种解释：指标没到。绝不会是"没权限"
        （那是 tree 的 access）或"无业务"（那是 tree 的 display_mode）。
        """
        tree = self.client.get(TREE).json()
        want = set()
        for b in tree["buildings"]:
            for f in b["floors"]:
                for z in f["zones"]:
                    if z["display_mode"] != MODE_NON_PRODUCTION \
                            and z["access"] != "none":
                        want.add((b["code"], f["level"], z["code"]))
        self.assertEqual(set(self.zones), want)

    def test_non_production_zone_absent(self):
        """库区/收货区不进 zones —— 它们本来就没有工单口径。"""
        self.assertNotIn(("2#", 0, "fg"), self.zones)

    def test_as_of_is_iso_with_offset(self):
        self.assertRegex(self.m["as_of"],
                         r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00$")

    def test_reported_today_grouped_by_unit(self):
        """区级今日报工按单位分组、**永不合并**（跨单位求和无物理意义）。"""
        wo = WorkOrder.objects.get(wo_no="QA-S-WO-1")
        d1 = DispatchList.objects.create(
            dispatch_no="QA-S-D-1", work_order=wo, workshop="fabric",
            machine=self.m1)
        d2 = DispatchList.objects.create(
            dispatch_no="QA-S-D-2", work_order=wo, workshop="fabric",
            machine=self.m2)
        wo2 = WorkOrder.objects.get(wo_no="QA-S-WO-3")
        d3 = DispatchList.objects.create(
            dispatch_no="QA-S-D-3", work_order=wo2, workshop="bag",
            machine=self.m1)      # 机台在 fabric 区，但报工按机台归 —— 允许
        ReportRecord.objects.create(work_order=wo, dispatch=d1, seq=1,
                                    qty=Decimal("10"), good_qty=Decimal("9"))
        ReportRecord.objects.create(work_order=wo, dispatch=d1, seq=2,
                                    qty=Decimal("5"), good_qty=Decimal("5"))
        ReportRecord.objects.create(work_order=wo2, dispatch=d3, seq=1,
                                    qty=Decimal("7"), good_qty=Decimal("7"))

        m = self.client.get(METRICS).json()
        z = {(x["building"], x["level"], x["code"]): x for x in m["zones"]}
        rows = z[("1#", 0, "fabric")]["reported_today"]
        # 都落在 fabric 区、但单位不同 → 必须是两行
        self.assertEqual([r["unit"] for r in rows],
                         sorted(["wan_piece", "piece"]))
        got = {r["unit"]: (r["qty"], r["good_qty"]) for r in rows}
        self.assertEqual(got["wan_piece"], (15.0, 14.0))
        self.assertEqual(got["piece"], (7.0, 7.0))
        self.assertEqual(got["wan_piece"], (15.0, 14.0))
        # unit_display 要给人话
        self.assertIn("万个", [r["unit_display"] for r in rows])

    def test_report_without_dispatch_not_attributed(self):
        """无派工单的历史报工归不到区 —— 不要回退成"按工单 workshop 猜"。"""
        wo = WorkOrder.objects.get(wo_no="QA-S-WO-1")
        ReportRecord.objects.create(work_order=wo, dispatch=None, seq=1,
                                    qty=Decimal("99"), good_qty=Decimal("99"))
        m = self.client.get(METRICS).json()
        for z in m["zones"]:
            for r in z["reported_today"]:
                self.assertNotEqual(r["qty"], 99.0)


# ============================================================
# 6. metrics 的权限语义：access=none → null（不是 0）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteMetricsPermissionTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()

    def test_restricted_user_gets_null_not_zero(self):
        """fabric-only 用户看 4#（只有 print）：数字必须是 null，不是 0。

        0 是业务值（"真是 0 张在制"），null 是"看不到"。混同会让前端
        判定表失效 —— 用户会把"你没权限"读成"这栋楼没产量"。
        """
        c = Client()
        c.force_login(make_user("qa_site_chief6", role="车间主任",
                                workshops=["fabric"]))
        m = c.get(METRICS).json()
        by = {b["code"]: b for b in m["buildings"]}
        self.assertIsNone(by["4#"]["open_wo"])
        self.assertIsNone(by["4#"]["overdue_wo"])
        # 1# 有 fabric → 正常给数
        self.assertEqual(by["1#"]["open_wo"], 2)

    def test_out_of_scope_zone_absent_from_zones(self):
        c = Client()
        c.force_login(make_user("qa_site_chief7", role="车间主任",
                                workshops=["fabric"]))
        m = c.get(METRICS).json()
        codes = {(z["building"], z["code"]) for z in m["zones"]}
        self.assertNotIn(("4#", "print"), codes)
        self.assertIn(("1#", "fabric"), codes)

    def test_unattributed_hidden_from_restricted_user(self):
        """未归属桶里的车间名只对可见用户出现（否则泄露别车间名称）。"""
        c = Client()
        c.force_login(make_user("qa_site_chief8", role="车间主任",
                                workshops=["fabric"]))
        m = c.get(METRICS).json()
        # composite 工单不在 fabric 的可见范围 → 该用户既不该看到数也不该看到名
        self.assertEqual(m["unattributed"]["works"], [])
        admin = Client()
        admin.force_login(make_user("qa_site_sa2", role="系统管理员"))
        self.assertEqual(
            [w["workshop"] for w in
             admin.get(METRICS).json()["unattributed"]["works"]],
            ["composite"])


# ============================================================
# 7. 归属规则：不摊派
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteAttributionSplitTests(SiteFixture, TestCase):
    """车间机台一旦跨两个区，整批进 unattributed —— **不按台数分摊**。

    分摊会让两栋楼的数都错而且看不出来；漏计有一个显式角标。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        # 把 print 的机台再放一台到 4# 1F 的另一个区 → print 跨两个区
        z2 = SpaceZone.objects.create(
            floor=cls.f4a, code="print-2", name="凹印二区",
            kind=ZoneKind.MACHINE, workshop="print",
            ox=400, oy=400, w=28000, h=19000)
        Machine.objects.create(code="QA-S-P2", name="凹印机2",
                               workshop="print", space_zone=z2)
        # print 的工单
        p = Product.objects.create(code="QA-S-PROD-PR", name="印刷品",
                                   workshop="print", category="composite")
        so = _make_order(p, "QA-S-SO-PR")
        _make_wo(so, "print", "QA-S-WO-P1", status=WoStatus.RUNNING)
        cls.user = make_user("qa_site_sa3", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)

    def test_not_apportioned(self):
        m = self.client.get(METRICS).json()
        by = {b["code"]: b for b in m["buildings"]}
        # print 的 1 张既不在 4# 也不在别处
        self.assertEqual(by["4#"]["open_wo"], 0)
        self.assertEqual(
            [w["workshop"] for w in m["unattributed"]["works"]],
            ["composite", "print"])
        self.assertEqual(m["unattributed"]["open_wo"], 2)

    def test_zone_split_warning(self):
        d = self.client.get(TREE).json()
        split = [w for w in d["warnings"] if w["code"] == "workshop_split"]
        self.assertEqual(len(split), 1)
        self.assertEqual(split[0]["workshop"], "print")
        self.assertEqual(split[0]["zone_count"], 2)


# ============================================================
# 8. 机台序列化的空间字段（含 space_zone=None 的空路径）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class MachineSpaceZoneSerializerTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_site_mach", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)

    def test_fields_present(self):
        r = self.client.get("/api/v1/mdm/machines/all/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = r.json()
        m1 = [x for x in rows if x["code"] == "QA-S-F1"][0]
        self.assertEqual(m1["space_zone_code"], "fabric")
        self.assertIsNotNone(m1["space_zone"])

    def test_null_space_zone_does_not_crash(self):
        """今天 130 台全部已挂区，这条路径**一次都没被执行过** ——
        必须显式造一台未挂区的机台来断言它不 500。"""
        r = self.client.get("/api/v1/mdm/machines/all/")
        self.assertEqual(r.status_code, 200)
        orphan = [x for x in r.json() if x["code"] == "QA-S-ORPHAN"][0]
        self.assertIsNone(orphan["space_zone"])
        self.assertIsNone(orphan["space_zone_code"])


# ============================================================
# 9. 没有 N+1：数据量涨了查询数不能涨
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteReportUnitNormalizeTests(SiteFixture, TestCase):
    """分桶键必须**归一到字典码**，且空单位**单列**。

    两条都是"屏幕上看不出来"的失效：
    · 不归一 → `wan_piece` 与 `万个` 拆成两个桶，某个单位的数偏小；
    · 空单位混进单位分组 → 多出一个"第五种单位"。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_unit_admin", role="系统管理员")

    def _metrics(self):
        c = Client()
        c.force_login(self.user)
        return c.get(METRICS).json()

    def _rows(self):
        m = self._metrics()
        out = []
        for z in m["zones"]:
            out.extend(z["reported_today"])
        return out

    def test_label_and_code_merge_into_one_bucket(self):
        """中文标签与码必须合并成**一个**桶，且数量**相加**（不是覆盖）。"""
        p_code = Product.objects.create(code="QA-U-CODE", name="码计量品",
                                        workshop="fabric", unit="wan_piece",
                                        category="roll")
        p_label = Product.objects.create(code="QA-U-LABEL", name="中文计量品",
                                         workshop="fabric", unit="万个",
                                         category="roll")
        for p, qty in ((p_code, Decimal("10")), (p_label, Decimal("7"))):
            so = _make_order(p, f"QA-U-SO-{p.code}")
            wo = _make_wo(so, "fabric", f"QA-U-WO-{p.code}")
            d = DispatchList.objects.create(
                dispatch_no=f"QA-U-D-{p.code}", work_order=wo, workshop="fabric",
                machine=self.m1)
            ReportRecord.objects.create(work_order=wo, dispatch=d, seq=1,
                                        qty=qty, good_qty=qty)
        rows = self._rows()
        wan = [r for r in rows if r["unit"] == "wan_piece"]
        self.assertEqual(len(wan), 1, f"应合并成一行，实际：{rows}")
        # 7 + 10 = 17：**相加**，不是后一行覆盖前一行
        self.assertEqual(wan[0]["qty"], 17.0)
        self.assertEqual(wan[0]["n"], 2)
        self.assertEqual(wan[0]["unit_display"], "万个")

    def test_empty_unit_goes_to_undetermined_bucket(self):
        """产品单位为空的报工 → 单列一行（`unit=null`），不并进任何码。"""
        p = Product.objects.create(code="QA-U-NONE", name="无单位品",
                                   workshop="fabric", unit="", category="roll")
        so = _make_order(p, "QA-U-SO-NONE")
        wo = _make_wo(so, "fabric", "QA-U-WO-NONE")
        d = DispatchList.objects.create(dispatch_no="QA-U-D-NONE", work_order=wo,
                                        workshop="fabric", machine=self.m1)
        ReportRecord.objects.create(work_order=wo, dispatch=d, seq=1,
                                    qty=Decimal("3"), good_qty=Decimal("3"))
        rows = self._rows()
        und = [r for r in rows if r["unit"] is None]
        self.assertEqual(len(und), 1, f"应有且仅有一行未定：{rows}")
        self.assertFalse(und[0]["unit_determined"])
        self.assertEqual(und[0]["unit_display"], "单位未定")
        # 不能与任何真实码混在一起
        self.assertTrue(all(r["unit"] != "" for r in rows if r["unit"] is not None))


@override_settings(ALLOWED_HOSTS=["*"])
class SiteQueryCountTests(SiteFixture, TestCase):
    """断言的是"查询数不随数据量增长"，不是某个具体数字。

    具体数字会被鉴权（session/user/UserWorkshop）与事务 BEGIN/COMMIT
    污染，钉死数字只会让测试在无关改动时红 —— 而真正要防的是 N+1。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_site_sql", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)

    def _count(self, url):
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        return len(ctx.captured_queries)

    def test_tree_query_count_does_not_grow(self):
        before = self._count(TREE)
        for i in range(5):
            b = Building.objects.create(
                code=f"9{i}#", name=f"9{i}#楼", kind=BuildingKind.PRODUCTION,
                floor_count=2, cx=10000 * i, cy=200000,
                width=40000, depth=20000)
            for lv in range(2):
                f = FloorLevel.objects.create(building=b, level=lv)
                for j in range(4):
                    z = SpaceZone.objects.create(
                        floor=f, code=f"z{j}", name=f"区{j}",
                        kind=ZoneKind.MACHINE, workshop="fabric")
                    Machine.objects.create(
                        code=f"QA-9{i}-{lv}-{j}", name="批量机",
                        workshop="fabric", space_zone=z)
        self.assertEqual(self._count(TREE), before)

    def test_metrics_query_count_does_not_grow(self):
        before = self._count(METRICS)
        for i in range(5):
            b = Building.objects.create(
                code=f"8{i}#", name=f"8{i}#楼", kind=BuildingKind.PRODUCTION,
                floor_count=1, cx=10000 * i, cy=300000,
                width=40000, depth=20000)
            f = FloorLevel.objects.create(building=b, level=0)
            for j in range(3):
                z = SpaceZone.objects.create(
                    floor=f, code=f"z{j}", name=f"区{j}",
                    kind=ZoneKind.MACHINE, workshop="bag")
                Machine.objects.create(
                    code=f"QA-8{i}-{j}", name="批量机",
                    workshop="bag", space_zone=z)
        self.assertEqual(self._count(METRICS), before)


# ============================================================
# 10. 未登录必须拒
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteAuthTests(SiteFixture, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build()

    def test_requires_login(self):
        c = Client()
        for url in (TREE, METRICS):
            r = c.get(url)
            self.assertIn(r.status_code, (401, 403), url)

    def test_readonly_role_can_read(self):
        """只读角色的 GET 必须放行（DenyReadonlyRoleWrites 只拦写）。"""
        c = Client()
        c.force_login(make_user("qa_site_guest", role="只读访客"))
        self.assertEqual(c.get(TREE).status_code, 200)
        self.assertEqual(c.get(METRICS).status_code, 200)


# ============================================================
# 11. 分母口径：machine_count（全量） vs visible_machine_count（scoped）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteVisibleMachineCountTests(SiteFixture, TestCase):
    """``/mdm/machines/all/`` 自己是 scoped 的 —— 所以前端的分母天然是"可见台数"。

    只给全量 ``machine_count`` 时，fabric-only 用户看 4#（只装了 print 机台）
    会得到 ``total = 0`` 而 ``display_mode = "production"`` → 卡片渲染出
    「运行 0/0」，除零 + 自相矛盾。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.admin = make_user("qa_site_vm_admin", role="系统管理员")
        cls.chief = make_user("qa_site_vm_fabric", role="车间主任",
                              workshops=["fabric"])

    def _tree(self, user):
        c = Client()
        c.force_login(user)
        r = c.get(TREE)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def _machines_all(self, user):
        c = Client()
        c.force_login(user)
        r = c.get("/api/v1/mdm/machines/all/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def test_full_scope_visible_equals_all(self):
        d = self._tree(self.admin)
        self.assertEqual(d["machines"]["visible"], d["machines"]["all"])
        for b in d["buildings"]:
            self.assertEqual(b["visible_machine_count"], b["machine_count"],
                             b["code"])

    def test_visible_count_matches_machines_all(self):
        """**核心不变式**：Σ visible_machine_count == len(machines/all) - 未挂区。

        对得上，前端才敢把"分母"和"机台图"当成同一份数据；对不上就是
        两个事实源，卡片上会出现"运行 5/33"而 L3 只有 3 个机位。
        """
        for user in (self.admin, self.chief):
            d = self._tree(user)
            listed = len(self._machines_all(user))
            self.assertEqual(d["machines"]["visible"], listed, user.username)
            per_building = sum(b["visible_machine_count"] for b in d["buildings"])
            self.assertEqual(
                per_building,
                d["machines"]["visible"] - d["machines"]["unplaced"]["visible"])
            # 未挂区的机台：全量里算得出来，任何楼栋都不该包含它
            self.assertEqual(d["machines"]["unplaced"]["all"],
                             Machine.objects.filter(space_zone=None).count())

    def test_restricted_user_denominator_differs_from_full_count(self):
        """fabric 用户看 4#：全量 1 台（print）、可见 0 台 —— 这正是要防的除零场景。"""
        d = self._tree(self.chief)
        by = {b["code"]: b for b in d["buildings"]}
        self.assertEqual(by["4#"]["machine_count"], 1)
        self.assertEqual(by["4#"]["visible_machine_count"], 0)
        self.assertEqual(by["4#"]["display_mode"], MODE_PRODUCTION)

    def test_zone_level_counts_are_null_for_hidden_zone(self):
        """无权看的区：台数是 ``null`` 而不是 0 —— 0 是业务值，会读成"这区是空的"。"""
        d = self._tree(self.chief)
        by = {b["code"]: b for b in d["buildings"]}
        print_zone = by["4#"]["floors"][1]["zones"][0]
        self.assertEqual(print_zone["access"], "none")
        self.assertIsNone(print_zone["machine_count"])
        self.assertIsNone(print_zone["visible_machine_count"])
        # 可见的区仍然给两个数
        fabric_zone = by["1#"]["floors"][0]["zones"][0]
        self.assertEqual(fabric_zone["access"], "full")
        self.assertEqual(fabric_zone["visible_machine_count"], 2)


# ============================================================
# 12. 无权看的区：几何给全，组织信息一概不给
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteHiddenZoneTests(SiteFixture, TestCase):
    """L2 的等分网格靠 ``zones[]`` 的几何画 —— 藏掉区就会出现"洞"，
    而残缺的图会被立刻读成 bug（前端方案 §6.2）。所以：几何完整、
    ``name``/``workshop``/台数一概抹掉。"""

    @classmethod
    def setUpTestData(cls):
        cls.build()

    def _tree(self, **u):
        c = Client()
        c.force_login(make_user(**u))
        return c.get(TREE).json()

    def test_zone_count_and_geometry_are_complete(self):
        """每个楼层的区数与数据库一致 —— 不能有洞。"""
        d = self._tree(username="qa_site_hz_chief", role="车间主任",
                       workshops=["fabric"])
        n_api = sum(len(f["zones"]) for b in d["buildings"]
                    for f in b["floors"])
        self.assertEqual(n_api, SpaceZone.objects.count())

    def test_hidden_zone_hides_org_info_only(self):
        d = self._tree(username="qa_site_hz_chief2", role="车间主任",
                       workshops=["fabric"])
        by = {b["code"]: b for b in d["buildings"]}
        z = by["4#"]["floors"][1]["zones"][0]
        self.assertEqual(z["access"], "none")
        self.assertEqual(z["name"], "")
        self.assertEqual(z["workshop"], "")
        # 结构事实保留：没有它，前端连"这块地能不能进 L3"都判不出来
        self.assertEqual(z["kind"], ZoneKind.MACHINE)
        self.assertEqual(z["display_mode"], MODE_PRODUCTION)
        for k in ("ox", "oy", "w", "h"):
            self.assertIn(k, z)
            self.assertIsInstance(z[k], int)

    def test_warnings_do_not_leak_hidden_zones(self):
        """告警里带区码/车间名 —— 不受限全量下发等于绕开 access 讲组织结构。"""
        d = self._tree(username="qa_site_hz_chief3", role="车间主任",
                       workshops=["fabric"])
        self.assertNotIn("flexo", [w.get("zone") for w in d["warnings"]])
        # 超管仍然要看到它（这是数据治理的唯一线索）
        admin = self._tree(username="qa_site_hz_admin", role="系统管理员")
        self.assertIn("flexo", [w.get("zone") for w in admin["warnings"]])


# ============================================================
# 12b. floor / zone 下发主键 id —— 写接口的唯一入口
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteZoneIdTests(SiteFixture, TestCase):
    """``tree`` 必须下发 ``floor.id`` 与 ``zone.id``。

    **这不是"多给个字段"**：``SpaceZone.Meta.unique_together`` 是
    ``[("floor", "code")]`` —— ``code`` 只在同层唯一，**约束层面就不是主键**。
    而所有写接口只认 pk：

    · ``PATCH/DELETE /api/v1/mdm/zones/<pk>/`` —— 没有"按 code 定位"的入口；
    · ``POST /api/v1/mdm/zones/`` 的必填字段 ``floor`` 是**楼层 pk**。

    所以缺 id 时前端写不动，只能反查兜底（扫 ``/twin/nodes/`` 找
    ``space_zone:{id,code}``；楼层那条靠"取同层任一已知区的 pk 再 GET 一次"，
    空楼层直接无解）。下面四条分别钉住：id 是真的、id 才是真的键、
    不可见区的 id 也改不动、floor.id 真能拿去建区。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.admin = make_user("qa_zoneid_admin", role="系统管理员")
        cls.chief = make_user("qa_zoneid_chief", role="车间主任",
                              workshops=["fabric"])

    def _tree(self, user=None):
        c = Client()
        c.force_login(user or self.admin)
        r = c.get(TREE)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def _all_zones(self, d):
        return [(b["code"], f["level"], z)
                for b in d["buildings"] for f in b["floors"] for z in f["zones"]]

    # ---------- 1. id 存在且等于真实 pk ----------
    def test_floor_and_zone_ids_equal_real_pk(self):
        """每个 floor / zone 的 ``id`` 必须**等于数据库里的真实 pk**。

        为什么不能只断言 ``is not None``：那样"id 是数组下标"也能绿。
        而前端会拿这个数去 PATCH/DELETE，下标随排序一换就打中**另一个区**
        —— 静默改错数据，比 500 糟得多。
        """
        d = self._tree()
        n_floor = n_zone = 0
        for b in d["buildings"]:
            building = Building.objects.get(code=b["code"])
            for f in b["floors"]:
                self.assertIn("id", f, f"{b['code']} 的楼层缺 id")
                real_floor = FloorLevel.objects.get(building=building,
                                                   level=f["level"])
                self.assertEqual(f["id"], real_floor.pk,
                                 f"{b['code']}{f['level'] + 1}F 的 id 不是真实 pk")
                n_floor += 1
                for z in f["zones"]:
                    self.assertIn("id", z, f"{b['code']} {z['code']} 缺 id")
                    real_zone = SpaceZone.objects.get(floor=real_floor,
                                                      code=z["code"])
                    self.assertEqual(z["id"], real_zone.pk,
                                     f"{b['code']} {z['code']} 的 id 不是真实 pk")
                    n_zone += 1
        # 覆盖率守卫：空循环也会"全绿"，所以必须数一遍
        self.assertEqual(n_floor, FloorLevel.objects.count())
        self.assertEqual(n_zone, SpaceZone.objects.count())
        self.assertGreater(n_zone, 0)

    # ---------- 2. id 才是键：同码跨层 → code 相同、id 不同 ----------
    def test_same_code_on_two_floors_has_different_id(self):
        """同一个 ``code`` 落在两个楼层 → ``code`` 相同、``id`` 不同。

        **这条就是本次改动的存在理由**：``unique_together = [("floor","code")]``
        允许跨层重码。``zone_create`` 在接口层额外拦了"code 全局不许重名"
        （比数据库严），所以重码只可能来自 seed / admin / 导入 / 直接 ORM ——
        恰好就是不经过那个校验的几条路。这里用 ORM 造，复刻真实来源。

        实测口径（不是"应该有"）：今天 40 个区**跨层重码 0 组** ——
        即风险是**约束允许但数据尚未发生**，所以它只能靠"给 id"根治，
        不能靠"现在没重码"糊过去。
        """
        z1 = SpaceZone.objects.create(
            floor=self.f1, code="storage", name="存放区",
            kind=ZoneKind.STORAGE, workshop="", ox=1000, oy=21000,
            w=5000, h=5000)
        z2 = SpaceZone.objects.create(
            floor=self.f4a, code="storage", name="存放区",
            kind=ZoneKind.STORAGE, workshop="", ox=1000, oy=1000,
            w=5000, h=5000)
        # 数据库真的允许这一对（否则这条测试的前提就不成立）
        self.assertEqual(SpaceZone.objects.filter(code="storage").count(), 2)

        d = self._tree()
        found = [(b, lv, z["code"], z["id"])
                 for b, lv, z in self._all_zones(d) if z["code"] == "storage"]
        self.assertEqual(len(found), 2, f"应有 2 个同码区：{found}")
        by_floor = {(b, lv): zid for b, lv, _, zid in found}
        self.assertEqual(by_floor[("1#", 0)], z1.pk)
        self.assertEqual(by_floor[("4#", 0)], z2.pk)

        # 证据：code 只有 1 种取值，id 有 2 种 —— 拿 code 当键会把两个区
        # 折叠成一个（前端 map 后一个覆盖前一个，不报错）
        self.assertEqual(len({c for _, _, c, _ in found}), 1)
        self.assertEqual(len({i for *_, i in found}), 2)
        self.assertNotEqual(by_floor[("1#", 0)], by_floor[("4#", 0)])

    # ---------- 3. 不可见区也给 id，但照样改不动（404） ----------
    def test_hidden_zone_id_cannot_be_patched(self):
        """``access == "none"`` 的区**有 id，但 PATCH 仍是 404**。

        断言 404 而**不是 403**：403 等于回答"这个 pk 存在，只是你不能动"，
        那才是泄露存在性。``_get_zone()`` 先 ``scoped()`` 再判编辑权，
        看不见的区在第一步就没了 —— 所以 id 到手也只能换一个和瞎猜 pk
        完全一样的 404。

        这条是"给不可见区发 id 会不会泄露"的**唯一证据**，不靠注释自称。
        末尾带一个正对照（同一账号改自己车间的区 = 200），
        否则 404 可能只是"这个账号根本改不了任何区"。
        """
        d = self._tree(self.chief)          # fabric 用户：4#2F 的 print 区不可见
        hidden = [(b, lv, z) for b, lv, z in self._all_zones(d)
                  if z["access"] == "none"]
        self.assertTrue(hidden, "夹具里应当至少有一个 fabric 用户看不见的区")
        bcode, level, target = hidden[0]

        # 先证明这个 id 是**真实存在的行** —— 否则 404 可能只是 pk 编错了
        real = SpaceZone.objects.get(pk=target["id"])
        self.assertEqual(real.code, target["code"])
        before = (real.name, real.workshop, real.ox, real.oy, real.w, real.h)

        c = Client()
        c.force_login(self.chief)
        r = c.patch(f"/api/v1/mdm/zones/{target['id']}/",
                    data=json.dumps({"name": "篡改", "w": 999}),
                    content_type="application/json")
        self.assertEqual(r.status_code, 404, r.content[:300])
        real.refresh_from_db()
        self.assertEqual(
            (real.name, real.workshop, real.ox, real.oy, real.w, real.h), before,
            "无权区被改动了 —— 这比 404 变成 403 更严重")

        # 正对照：同一个用户改自己车间的区 → 200（证明 404 是权限挡的，
        # 不是这个账号压根不能写）
        mine = [(b, lv, z) for b, lv, z in self._all_zones(d)
                if z["access"] == "full" and z["workshop"] == "fabric"]
        self.assertTrue(mine, "正对照缺样本：fabric 用户应当能看见自己的区")
        ok = c.patch(f"/api/v1/mdm/zones/{mine[0][2]['id']}/",
                     data=json.dumps({"name": "制布车间"}),
                     content_type="application/json")
        self.assertEqual(ok.status_code, 200, ok.content[:300])

    # ---------- 3b. 键集合一致：可见区与不可见区同形 ----------
    def test_visible_and_hidden_zone_share_same_keys(self):
        """同一个 ``zones[]`` 里，可见区与不可见区的**键集合必须完全相同**。

        差别只在"值被抹掉"（name="" / 台数 null），不在"键有没有"。
        否则前端要写 ``if ("id" in z)`` 分支 —— 而同一个区的可见性会随授权
        变化，同一块地会时而带 id 时而不带；键集合一致才是简单契约。
        """
        d = self._tree(self.chief)
        shapes = {}
        for b, lv, z in self._all_zones(d):
            shapes.setdefault(tuple(sorted(z)), []).append(z["access"])
        self.assertEqual(len(shapes), 1,
                         f"出现 {len(shapes)} 种键集合：{list(shapes)}")
        accs = {a for v in shapes.values() for a in v}
        # 防空断言：如果样本里只有一种 access，上面那条等于没测
        self.assertEqual(accs, {"full", "none"})
        self.assertIn("id", next(iter(shapes)))

    # ---------- 4. floor.id 真能拿去建区（空楼层，旧兜底无解的场景） ----------
    def test_floor_id_lets_you_create_first_zone_on_empty_floor(self):
        """``floor.id`` 必须真能填进 ``POST /mdm/zones/`` 的 ``floor``。

        挑**一个区都没有的楼层**（夹具里 4#1F）：旧兜底是"取该层任一已知区
        的 pk，GET 一次拿 floor 字段"，空层没有区可借 —— 也就是
        "我要在这层建第一个区"这个**最该能用**的操作反而不可用。
        """
        d = self._tree()
        empty = [(b["code"], f) for b in d["buildings"] for f in b["floors"]
                 if not f["zones"]]
        self.assertTrue(empty, "夹具里应当有至少一个空楼层，否则这条测不到根因")
        bcode, f = empty[0]
        self.assertEqual(
            f["id"], FloorLevel.objects.get(building__code=bcode,
                                            level=f["level"]).pk)

        c = Client()
        c.force_login(self.admin)
        # ``workshop`` 按真实情况填 "fabric"（生产层上的区就是有车间归属的）。
        # 这条路径曾经 500 —— ``zone_create`` 早期写成
        # ``workshop not in set(visible_workshops())``，而 scope=all 时
        # ``visible_workshops()`` 返回 ``None`` → ``TypeError``。
        # 已在 ``93a4858`` 修掉（抽成 ``_check_workshop``，并把三种返回值分清）。
        # 这里**不为了绕开它而留空 workshop**：绕开会把缺陷藏起来，
        # 而真实建区就是带车间的。顺带成了那个修复的反向守卫。
        r = c.post("/api/v1/mdm/zones/", data=json.dumps({
            "code": "QA-ID-FIRST", "name": "首个区",
            "kind": ZoneKind.MACHINE, "workshop": "fabric",
            "floor": f["id"], "ox": 0, "oy": 0, "w": 10000, "h": 10000,
        }), content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:400])
        created = SpaceZone.objects.get(code="QA-ID-FIRST")
        self.assertEqual(created.floor_id, f["id"])
        # 回读树：新区的 id 稳定，且确实挂在刚才那一层下
        d2 = self._tree()
        got = [(b, lv, z["id"]) for b, lv, z in self._all_zones(d2)
               if z["code"] == "QA-ID-FIRST"]
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0], bcode)
        self.assertEqual(got[0][1], f["level"])
        self.assertEqual(got[0][2], created.pk)


# ============================================================
# 13. 报工的三个去处：区 / 未归属 / 无权（一个都不能少）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteReportBucketTests(SiteFixture, TestCase):
    """74 张派工单里只有 6 张填了机台 —— 剩下的报工落不进任何区域。

    没有 ``unattributed_by_unit`` 这个桶，就是**静默少报**：各区之和小于
    全厂，而界面上没有任何地方显示少了多少（今日 0 条报工，所以现在不加，
    将来永远查不出来）。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.admin = make_user("qa_site_rb_admin", role="系统管理员")
        cls.chief = make_user("qa_site_rb_fabric", role="车间主任",
                              workshops=["fabric"])
        # 报工时间与端点筛的"今天"必须来自**同一个常量**。
        # 吃 `reported_at` 的默认值（timezone.now()）会留下一个跨午夜的窗口：
        # 23:59:59.9 建的报工落在昨天，而 `today()` 已经翻到新的一天 →
        # `report_today` 三桶全空 → 防空转断言**为错误的理由变红**。
        # 一个会误报的守卫，比没有守卫更容易被删掉 —— 所以两边都钉死。
        cls.RUN_DATE = timezone.localdate()
        cls.RUN_AT = timezone.make_aware(
            datetime.combine(cls.RUN_DATE, time(hour=10)))
        wo = WorkOrder.objects.get(wo_no="QA-S-WO-1")       # fabric，单位=万个
        # ① 派工单没填机台 → 归不到任何区
        d_no_machine = DispatchList.objects.create(
            dispatch_no="QA-S-RB-1", work_order=wo, workshop="fabric",
            machine=None)
        ReportRecord.objects.create(work_order=wo, dispatch=d_no_machine,
                                    seq=1, qty=Decimal("11"),
                                    good_qty=Decimal("10"),
                                    reported_at=cls.RUN_AT)
        # ② 落在 fabric 区（可见、可归属）
        d_ok = DispatchList.objects.create(
            dispatch_no="QA-S-RB-2", work_order=wo, workshop="fabric",
            machine=cls.m1)
        ReportRecord.objects.create(work_order=wo, dispatch=d_ok, seq=1,
                                    qty=Decimal("5"), good_qty=Decimal("5"),
                                    reported_at=cls.RUN_AT)
        # ③ 工单是 fabric 的，机台却在 print 区 → 只有超管看得见这条
        d_hidden = DispatchList.objects.create(
            dispatch_no="QA-S-RB-3", work_order=wo, workshop="fabric",
            machine=cls.m3)
        ReportRecord.objects.create(work_order=wo, dispatch=d_hidden, seq=1,
                                    qty=Decimal("3"), good_qty=Decimal("3"),
                                    reported_at=cls.RUN_AT)

    def _metrics(self, user):
        """冻结端点的 ``today()`` 到夹具同一个日期，结论只取决于代码。"""
        c = Client()
        c.force_login(user)
        with mock.patch("mdm.site_api.today", return_value=self.RUN_DATE):
            r = c.get(METRICS)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    @staticmethod
    def _by_unit(rows):
        return {r["unit"]: (r["qty"], r["good_qty"]) for r in rows}

    @staticmethod
    def _zone_sum(m):
        total = {}
        for z in m["zones"]:
            for r in z["reported_today"]:
                q, g = total.get(r["unit"], (0.0, 0.0))
                total[r["unit"]] = (q + r["qty"], g + r["good_qty"])
        return total

    def test_unattributed_bucket_catches_report_without_machine(self):
        m = self._metrics(self.admin)
        un = self._by_unit(m["report_today"]["unattributed_by_unit"])
        self.assertEqual(un["wan_piece"], (11.0, 10.0))

    def test_hidden_bucket_for_out_of_scope_zone(self):
        m = self._metrics(self.chief)
        hid = self._by_unit(m["report_today"]["hidden_by_unit"])
        self.assertEqual(hid["wan_piece"], (3.0, 3.0))
        # 超管没有任何"看不见的区"，这个桶必须为空（否则定期会有人去查一个不存在的问题）
        self.assertEqual(
            self._metrics(self.admin)["report_today"]["hidden_by_unit"], [])

    def test_conservation_across_three_buckets(self):
        """**唯一能证明聚合没丢数的断言**：区 + 未归属 + 无权 == 全厂。

        末尾那条 `assertTrue(total)` 不是装饰：没有它，三个桶全空时下面的
        `for` 循环一次都不执行 → **测试绿，但一次也没比较过**。真实库今天
        就是 0 条报工（三个桶全 `[]`），所以这种空转在"换个账号/换套数据"
        时是默认状态，而不是边缘情况。
        """
        for user in (self.admin, self.chief):
            m = self._metrics(user)
            rt = m["report_today"]
            zone = self._zone_sum(m)
            lost = self._by_unit(rt["unattributed_by_unit"])
            hidden = self._by_unit(rt["hidden_by_unit"])
            total = self._by_unit(rt["total_by_unit"])
            # 防空转：先证明"有东西可查"，再证明"查了是对的"
            self.assertTrue(
                total,
                f"{user.username}: 三个桶全空，守恒断言空转（不是通过）")
            for unit, (q, g) in total.items():
                self.assertAlmostEqual(
                    zone.get(unit, (0.0, 0.0))[0] + lost.get(unit, (0.0, 0.0))[0]
                    + hidden.get(unit, (0.0, 0.0))[0], q, 3,
                    f"{user.username} {unit} qty")
                self.assertAlmostEqual(
                    zone.get(unit, (0.0, 0.0))[1] + lost.get(unit, (0.0, 0.0))[1]
                    + hidden.get(unit, (0.0, 0.0))[1], g, 3,
                    f"{user.username} {unit} good_qty")

    def test_reported_today_carries_count(self):
        """每个区带``reported_today_n``；每行带``n``（笔数）。

        笔数必须在的理由：分组键用的是**产品单位**（``work_order__product__unit``），
        并不读报工自己的 ``unit``。所以"按工序习惯单位报工"时，数量会被并进
        产品单位的桶里 —— 数字没错，是口径对不上。**而笔数不依赖任何单位假设**，
        所以它是数量的兜底证据。这条钉住"笔数必须在，且与行数一致"。

        ⚠ 原注释写的是"``ReportRecord`` 没有 unit 字段"，**那是错的**：
        字段由 ``mes/migrations/0006`` 加入，留空 = 沿用产品单位。
        结论没变，**依据换了** —— 依据错了就必须改，否则下一个人会据它推出别的错结论。
        """
        m = self._metrics(self.admin)
        z = {(x["building"], x["level"], x["code"]): x for x in m["zones"]}
        fabric = z[("1#", 0, "fabric")]
        self.assertEqual(fabric["reported_today_n"], 1)
        self.assertEqual(sum(r["n"] for r in fabric["reported_today"]), 1)
        for row in fabric["reported_today"]:
            self.assertIn("n", row)
            self.assertIsInstance(row["n"], int)
            # 聚合后不该出现"0 笔但有一行" —— 那是"数进了桶但计数没加"的漏加
            self.assertGreaterEqual(row["n"], 1)

    def test_count_conservation_is_independent_of_quantity(self):
        """笔数守恒：Σ zones.reported_today_n + unattributed_n + hidden_n == total_n。

        与数量守恒**互相独立** —— 本轮的教训是"数量对得上不代表笔数对得上"
        （例如某条报工被数进两个桶但数量恰好抵消，或数量为 0 的报工）。
        """
        for user in (self.admin, self.chief):
            m = self._metrics(user)
            rt = m["report_today"]
            zone_n = sum(z["reported_today_n"] for z in m["zones"])
            self.assertEqual(
                zone_n + rt["unattributed_n"] + rt["hidden_n"], rt["total_n"],
                f"{user.username} 笔数不守恒")
            # 三道数量桶与三个笔数标量都要在
            for k in ("total_n", "unattributed_n", "hidden_n"):
                self.assertIsInstance(rt[k], int, k)

    def test_zero_qty_report_still_counted(self):
        """``qty=0`` 的报工（试机、返工记零）**必须计入笔数**。

        本测试保护的是 **``n`` 的独立性**，不是 ``qty`` 的行为 —— 换言之它守的是
        "数量与笔数是两个量，任何一方都不该被另一方当过滤条件"。
        若有人把 ``n`` 的累加挪进 ``qty > 0`` 分支导致它红，**请改代码，不要改测试**：
        笔数偏小在页面上看不出来（少了 3 笔和少了 5 笔都只是"今天报工不多"）。

        若实现为了"过滤无效行"写成 ``qty > 0``，笔数会偏小 —— 而**"少了 3 笔"
        在页面上看不出来**（少了 3 笔和少了 5 笔，都只是"今天报工不多"）。
        数量与笔数是两个独立的量，任何一方都不该被另一方当过滤条件。
        """
        wo = WorkOrder.objects.get(wo_no="QA-S-WO-1")
        d = DispatchList.objects.create(
            dispatch_no="QA-S-RB-4", work_order=wo, workshop="fabric",
            machine=self.m1)
        ReportRecord.objects.create(work_order=wo, dispatch=d, seq=1,
                                    qty=Decimal("0"), good_qty=Decimal("0"),
                                    reported_at=self.RUN_AT)
        m = self._metrics(self.admin)
        z = {(x["building"], x["level"], x["code"]): x for x in m["zones"]}
        fabric = z[("1#", 0, "fabric")]
        # 原本 1 笔（测试夹具里 d_ok 那条），现在 2 笔
        self.assertEqual(fabric["reported_today_n"], 2)
        self.assertEqual(sum(r["n"] for r in fabric["reported_today"]), 2)

    def test_guard_can_fire_when_reports_fall_outside_today(self):
        """证明那条防空转断言**有变红的能力**。

        把端点的 ``today()`` 挪到昨天，三条报工就都在"昨天" → 三桶必然全空 →
        守恒断言立刻红。**没有这条测试，没人知道 `assertTrue(total)` 到底能不能红**
        —— 也就是"守卫自己会不会翻红"（§13 R0 第 5 行）。

        它同时钉住了一个环境边界：**"因为跨了午夜而没数据"不是业务结论**。
        真实跑批时若看到守恒断言红，先看这条测试是不是也红了 —— 那说明是时钟问题，
        不是聚合丢了数。
        """
        c = Client()
        c.force_login(self.admin)
        yesterday = self.RUN_DATE - timezone.timedelta(days=1)
        with mock.patch("mdm.site_api.today", return_value=yesterday):
            r = c.get(METRICS)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["report_today"]["total_by_unit"], [])

    def test_total_is_scoped_by_work_order_not_by_machine(self):
        """合计按**工单的**车间收口（``scoped(ReportRecord, "work_order__workshop")``），
        不按机台的车间。

        所以 fabric 主任的合计是 19（三条都是 fabric 的工单），而他能看到
        的区只有 5，另 11 落在 ``unattributed_by_unit``（派工单没填机台）、
        3 落在 ``hidden_by_unit``（机台在 print 区）。**这个差值是设计要的**：
        自己的工单产出他有权知道，但"哪个区在生产"不在他权限内。
        反过来说，若合计改成按机台车间收口，同一个数会在两处出现不同口径 ——
        那才是真正查不出来的错。
        """
        m = self._metrics(self.chief)
        rt = m["report_today"]
        total = self._by_unit(rt["total_by_unit"])
        hidden = self._by_unit(rt["hidden_by_unit"])
        zone = self._zone_sum(m)
        self.assertEqual(total["wan_piece"], (19.0, 18.0))
        self.assertEqual(hidden["wan_piece"], (3.0, 3.0))
        self.assertEqual(zone["wan_piece"], (5.0, 5.0))


# ============================================================
# 14. `access` 的取值域（防止有人把 `full` 写成 `all` 这种"看起来没事"的改动）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteAccessEnumTests(SiteFixture, TestCase):
    """楼栋 `full|partial|none`，区只有 `full|none`。

    这条看着像废话，但它是 §8.5bis 的前提：`partial` 是角标不是状态，
    而"区级没有 partial"这条一旦破了，前端会去画一个不存在的角标。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()

    def test_access_values(self):
        for user in (make_user("qa_site_acc_admin", role="系统管理员"),
                     make_user("qa_site_acc_chief", role="车间主任",
                               workshops=["fabric"])):
            c = Client()
            c.force_login(user)
            d = c.get(TREE).json()
            for b in d["buildings"]:
                self.assertIn(b["access"], ("full", "partial", "none"),
                              b["code"])
                for f in b["floors"]:
                    for z in f["zones"]:
                        self.assertIn(z["access"], ("full", "none"),
                                      f'{b["code"]}/{z["code"]}')

    def test_partial_means_some_zone_hidden(self):
        """`partial` 与 `hidden_zone_count` 必须同进同出 —— 否则角标是假的。"""
        c = Client()
        c.force_login(make_user("qa_site_acc_chief2", role="车间主任",
                                workshops=["fabric"]))
        d = c.get(TREE).json()
        for b in d["buildings"]:
            if b["access"] == "partial":
                self.assertGreater(b["hidden_zone_count"], 0, b["code"])
            if b["access"] == "none":
                self.assertGreater(b["hidden_zone_count"], 0, b["code"])
                self.assertEqual(b["visible_machine_count"], 0, b["code"])

    def test_full_access_implies_visible_equals_all(self):
        """`access=="full"` ⇒ `visible_machine_count == machine_count`。

        这条比"用户看到 0/0"早得多地暴露问题。它守两件事：
          ① 权限算错（把可见的机台算成不可见）；
          ② **数据约定被破坏** —— 机台放错了区（把 print 机台塞进 fabric 区，
             于是"区可见、机台不可见"）。所以它红了要人去确认是哪种，
             而不是直接认定是权限 bug。
        """
        for user in (make_user("qa_site_acc_sa", role="系统管理员"),
                     make_user("qa_site_acc_f", role="车间主任",
                               workshops=["fabric"]),
                     make_user("qa_site_acc_none", role="车间主任",
                               workshops=[])):
            c = Client()
            c.force_login(user)
            d = c.get(TREE).json()
            for b in d["buildings"]:
                if b["access"] == "full":
                    self.assertEqual(b["visible_machine_count"],
                                     b["machine_count"], b["code"])

    def test_none_access_never_non_production(self):
        """`access=="none"` 与 `display_mode=="non_production"` 构造上互斥。

        `in_scope`/`out_scope` 只统计有业务形态的区，而非生产楼没有这样的区
        → `out_scope` 恒 0 → `access` 恒 `full`。这条保证了判定表第 1 行与
        第 2 行**在任何数据下都不可能分叉**（不只是当前数据碰巧一致）。
        """
        for user in (make_user("qa_site_acc_sa2", role="系统管理员"),
                     make_user("qa_site_acc_f2", role="车间主任",
                               workshops=["fabric"])):
            c = Client()
            c.force_login(user)
            d = c.get(TREE).json()
            for b in d["buildings"]:
                bad = (b["access"] == "none"
                       and b["display_mode"] == MODE_NON_PRODUCTION)
                self.assertFalse(bad, b["code"])


# ============================================================
# 15. 3b 只替机台槽：声明归属的真工单必须活下来
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteSlotLevelDegradeTests(SiteFixture, TestCase):
    """`visible_machine_count == 0 && machine_count > 0`（3b）时，
    **工单槽仍然是真值** —— 3b 管内容、不是卡片态。

    夹具天然复刻了真实数据里 9# `composite` 的那个结构：
    `1#` 有 fabric 区（装着 2 台机）+ `bag` 区（0 台机，但 bag 的工单
    按"唯一声明"归到这里）。bag-only 用户看 1# 就是"机台都看不见、
    但有 1 张真在制"，与 `composite`-only 看 9# 完全同构。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.bag_user = make_user("qa_slot_bag", role="车间主任",
                                 workshops=["bag"])
        cls.admin = make_user("qa_slot_admin", role="系统管理员")

    def _both(self, user):
        c = Client()
        c.force_login(user)
        tree = c.get(TREE).json()
        met = c.get(METRICS).json()
        return ({b["code"]: b for b in tree["buildings"]},
                {b["code"]: b for b in met["buildings"]})

    def test_machine_slots_are_empty_but_workorder_slot_is_real(self):
        """命中 3b（机台两槽无值），而工单槽必须是 1 而不是 `—`。"""
        tree, met = self._both(self.bag_user)
        b = tree["1#"]
        # 3b 的前置条件：有 2 台机，但一台都不在他的授权内
        self.assertEqual(b["machine_count"], 2)
        self.assertEqual(b["visible_machine_count"], 0)
        self.assertEqual(b["access"], "partial")
        # 工单侧：按区域声明归属（bag 唯一声明在 1#），1 张真在制
        row = met["1#"]
        self.assertEqual(row["attribution"], "declaration")
        self.assertEqual(row["open_wo"], 1)
        self.assertEqual(row["overdue_wo"], 0)

    def test_null_means_no_permission_zero_means_no_attribution(self):
        """`null` 与 `0` 必须区分：`null` 是"看不到"，`0` 是"看得见但没有可归属的"。

        两种都不显示数字，但**原因不同、责任方不同**（权限管理员 vs 数据），
        所以前端按 `attribution` / `access` 判定，不能只看值：

        * `3#`：唯一的生产区在授权外 → `in_scope==0` → `open_wo = null`
        * `2#`：非生产楼（库区），`access=="full"` 但 `attribution=="none"`
          → `open_wo = 0`（**不是 null**）。10# 对 flexo-only 用户也是这一种。
        * 超管看 `1#`：fabric 2 张 + bag 1 张 = 3
        """
        _, met = self._both(self.bag_user)
        self.assertIsNone(met["3#"]["open_wo"])
        self.assertEqual(met["2#"]["open_wo"], 0)
        self.assertEqual(met["2#"]["attribution"], "none")
        _, met_a = self._both(self.admin)
        self.assertEqual(met_a["1#"]["open_wo"], 3)


# ============================================================
# 立库参数按区下发（zone.props.asrs）+ revision 含 props
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteZonePropsTests(SiteFixture, TestCase):
    """三条断言，对应三种"改了不生效 / 不报错"的失败：

    1. 可见区的 ``props.asrs`` 必须下发（否则前端永远走全局默认值）；
    2. 无权看的区**键在、值为 null**（缺键会被当成"这个区没有参数"）；
    3. 改 ``SpaceZone.props`` 必须让 ``revision`` 变（否则 ETag 恒命中，
       前端一直用旧参数，而接口全绿）。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.admin = make_user("qa_props_admin", role="系统管理员")
        cls.chief = make_user("qa_props_chief", role="车间主任",
                              workshops=["fabric"])

    def _zones(self, user):
        c = Client()
        c.force_login(user)
        r = c.get(TREE)
        self.assertEqual(r.status_code, 200, r.content[:400])
        d = r.json()
        zones = {z["code"]: z
                 for b in d["buildings"] for f in b["floors"] for z in f["zones"]}
        return zones, d

    def test_visible_zone_passes_asrs_props(self):
        SpaceZone.objects.filter(pk=self.z_fabric.pk).update(
            props={"asrs": {"aisles": 6, "levels": 4}})
        zones, _ = self._zones(self.admin)
        self.assertEqual(zones["fabric"]["props"]["asrs"],
                         {"aisles": 6, "levels": 4})

    def test_zone_without_asrs_yields_none_not_missing_key(self):
        zones, _ = self._zones(self.admin)
        # z_store 没有 props：键必须在，值必须是 None
        self.assertIn("props", zones["fg"])
        self.assertIsNone(zones["fg"]["props"]["asrs"])

    def test_invisible_zone_does_not_leak_asrs(self):
        SpaceZone.objects.filter(pk=self.z_print.pk).update(
            props={"asrs": {"aisles": 9}})
        zones, _ = self._zones(self.chief)          # 只可见 fabric
        z = zones["print"]
        self.assertEqual(z["access"], "none")
        self.assertIsNone(z["props"]["asrs"])

    def test_revision_changes_when_zone_props_change(self):
        _, before = self._zones(self.admin)
        SpaceZone.objects.filter(pk=self.z_fabric.pk).update(
            props={"asrs": {"aisles": 3}})
        _, after = self._zones(self.admin)
        self.assertNotEqual(before["revision"], after["revision"])


# ============================================================
# 防漂移：接口的区级 warnings 必须与共享函数逐区一致
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class ZoneIssuesDriftTests(SiteFixture, TestCase):
    """接口与 A12 体检命令共用 ``zone_issues()``，这条测试守"共用"本身。

    没有它，半年后有人只改一边：页面说没问题、命令说有问题，**两边都不报错**。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_issues_admin", role="系统管理员")

    def test_api_warnings_equal_shared_function_per_zone(self):
        from mdm.site_api import zone_issues
        from mdm.models import SpaceZone

        c = Client()
        c.force_login(self.user)
        d = c.get(TREE).json()

        api = {}
        for w in d["warnings"]:
            if "zone" in w:                     # 区级告警才比；楼栋级不在此列
                api.setdefault((w["building"], w["level"], w["zone"]),
                               set()).add(w["code"])

        compared = 0
        for b in d["buildings"]:
            bounds = (b["width"], b["depth"])
            for f in b["floors"]:
                for zj in f["zones"]:
                    if zj["access"] != "full":
                        continue                    # 不可见区不下发告警
                    # payload 不带 pk，按 (楼栋, 楼层, 区码) 回查
                    z = SpaceZone.objects.get(code=zj["code"],
                                              floor__building__code=b["code"],
                                              floor__level=f["level"])
                    expect = {i["code"] for i in zone_issues(
                        z, zj["machine_count"], bounds)}
                    got = api.get((b["code"], f["level"], zj["code"]), set())
                    self.assertEqual(got, expect,
                                     f"{zj['code']} 的告警与共享函数不一致")
                    compared += 1
        self.assertGreater(compared, 0, "没有比到任何区，测试白跑")

    def test_zero_machine_zone_is_still_reported(self):
        """钉死判据本身（不只比"两边一致"）。

        只比"接口 == 共享函数"是**同步性**测试：函数把判据删掉，两边也会一致。
        所以还要有一条固定期望 —— ``z_bag``（kind=machine、声明 bag、0 台机台）
        必须出 ``declared_without_equipment``。
        """
        c = Client()
        c.force_login(self.user)
        d = c.get(TREE).json()
        codes = {(w["level"], w["zone"], w["code"])
                 for w in d["warnings"] if "zone" in w}
        self.assertIn((0, "bag", "declared_without_equipment"), codes)


# ============================================================
# 两条新判据：真实数据今天 0 命中，必须靠构造数据证明"能红"
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class ZoneIssuesNewChecksTests(SiteFixture, TestCase):
    """`machine_zone_without_machine` / `storage_zone_with_machine`。

    **今天真实库里两条都命中 0**（实测：kind=asrs 的 3 个区都没装机器；
    kind=machine 且 0 台的 10 个区**全部** workshop 非空 → 归
    `declared_without_equipment`）。所以这里全部用**构造数据**证明判据能红，
    否则"加完更绿了"，没人知道判据在不在。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_newchecks_admin", role="系统管理员")

    def _zones(self):
        c = Client()
        c.force_login(self.user)
        d = c.get(TREE).json()
        return {z["code"]: z
                for b in d["buildings"] for f in b["floors"] for z in f["zones"]}, d

    def _codes_of(self, warnings, zone_code):
        return {w["code"] for w in warnings if w.get("zone") == zone_code}

    def test_storage_zone_with_machine_fires(self):
        """库区里装了机台 → storage_zone_with_machine（构造：往成品仓塞一台）。"""
        Machine.objects.create(code="QA-NC-M1", name="误入库区的机台",
                               workshop="fabric", status="standby",
                               space_zone=self.z_store)
        _, d = self._zones()
        self.assertIn("storage_zone_with_machine",
                      self._codes_of(d["warnings"], "fg"))

    def test_machine_zone_without_machine_fires_only_when_workshop_empty(self):
        """kind=machine + 0 台 + **workshop 空** → 新码；有 workshop 时**不重复报**。"""
        z_empty_ws = SpaceZone.objects.create(
            floor=self.f1, code="nc-nows", name="未声明车间的机台区",
            kind=ZoneKind.MACHINE, workshop="",
            ox=20000, oy=20000, w=2000, h=2000)
        SpaceZone.objects.filter(pk=self.z_bag.pk).update(workshop="bag")  # 有值 + 0 台
        _, d = self._zones()
        self.assertIn("machine_zone_without_machine",
                      self._codes_of(d["warnings"], "nc-nows"))
        # 边界互斥：z_bag（有 workshop、0 台）只报旧码，不报新码
        bag_codes = self._codes_of(d["warnings"], "bag")
        self.assertIn("declared_without_equipment", bag_codes)
        self.assertNotIn("machine_zone_without_machine", bag_codes)


# ============================================================
# warnings 的 severity：封闭集 + 每个 code 都登记 + 级别符合裁定
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteWarningSeverityTests(SiteFixture, TestCase):
    """级别由**产出方**一处决定；调用方（命令/页面）不许各自猜。

    这几条守的是"命令不会从第一天就永远红"：今天 10 条
    ``declared_without_equipment`` 是**待投产**，必须是 info；
    若误标 error，``twin_audit`` 每天 SystemExit(1)，红的命令没人看。
    """

    ALLOWED = {"error", "warn", "info"}

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_sev_admin", role="系统管理员")

    def _warnings(self):
        c = Client()
        c.force_login(self.user)
        d = c.get(TREE).json()
        return d["warnings"]

    def test_every_warning_has_severity_in_closed_set(self):
        from mdm.site_api import SITE_WARNING_SEVERITY
        ws = self._warnings()
        self.assertGreater(len(ws), 0, "今天应有告警（10 条待投产），否则本测试白跑")
        for w in ws:
            self.assertIn("severity", w, f"{w['code']} 缺 severity")
            self.assertIn(w["severity"], self.ALLOWED)
            self.assertEqual(w["severity"], SITE_WARNING_SEVERITY[w["code"]])

    def test_severity_mapping_is_closed_and_allowed(self):
        """**遍历映射表自身**，不依赖库里今天有什么。

        （依赖真实数据的断言会被"数据变了"弄红，而不是被"代码坏了"弄红。）
        """
        from mdm.site_api import SITE_WARNING_META
        self.assertTrue(set(SITE_WARNING_META), "映射表不能为空")
        for code, meta in SITE_WARNING_META.items():
            self.assertIn(meta["severity"], self.ALLOWED, code)
            label = meta.get("label")
            self.assertTrue(label, f"{code} 缺 label —— 屏上会出现裸英文 code")
            self.assertLessEqual(len(label), 8, f"{code} 的 label 超过 8 字")

    def test_unregistered_code_raises(self):
        """新增 code 忘登记 → ``_warn`` 必须直接 KeyError（不默认 info）。"""
        from mdm.site_api import _warn
        with self.assertRaises(KeyError):
            _warn("brand_new_code_not_registered")

    def test_info_level_issues_are_not_errors(self):
        """钉死裁定：待投产类必须是 info，几何类必须是 error。"""
        from mdm.site_api import SITE_WARNING_SEVERITY as SEV
        self.assertEqual(SEV["declared_without_equipment"], "info")
        self.assertEqual(SEV["machine_zone_without_machine"], "info")
        self.assertEqual(SEV["zone_overflow"], "error")
        self.assertEqual(SEV["storage_zone_with_machine"], "error")
        self.assertEqual(SEV["workshop_split"], "error")
        self.assertEqual(SEV["floor_count_mismatch"], "error")

    def test_progress_issues_are_info_whatever_the_data(self):
        """按 **code 断级别**，不断"今天整体零 error"。

        为什么改写法（产品指出的，我采纳）：
        原来的 ``assertEqual(errors, [])`` 会在"真的有人把区画到楼栋外"时红 ——
        那时**代码是对的、数据是错的**，而一条会被外部原因弄红的测试，
        最终都会被改成 ``assertTrue(True)`` 或直接删掉。

        现在只断言：**待投产/未配车间这两类永远是 info**（不管库里今天有几条）。
        """
        info_codes = {"declared_without_equipment", "machine_zone_without_machine"}
        for w in self._warnings():
            if w["code"] in info_codes:
                self.assertEqual(w["severity"], "info", w["code"])
                self.assertTrue(w.get("label"), w["code"])


# ============================================================
# 守卫：zone_issues 的每个 code 都必须有一条"构造数据能触发"的测试
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class ZoneIssueCoverageTests(SiteFixture, TestCase):
    """守"每个 code 都被行为断言过"，不是"被字符串提到过"。

    判据（team-lead 定）：
      ① 只认行为断言 —— 每个 code 必须有一条"造出触发数据 → 该 code 出现"的用例；
      ② 守卫自己要有**常驻**变异自证（每次跑都注入，不靠人记得）；
      ③ code 集合单一真源 = ``site_api.ZONE_ISSUE_CODES``；
      ④ 失败时**点名缺哪个 code**。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()

    # ---- 每行 = 一个 code + 一个"造数据"函数（返回 zone_issues 的输出）----
    def _case_overflow(self):
        from mdm.site_api import zone_issues
        z = SpaceZone.objects.create(
            floor=self.f1, code="cov-overflow", name="越界区",
            kind=ZoneKind.MACHINE, workshop="fabric",
            ox=27000, oy=400, w=8000, h=1000)      # 27000+8000 > 28000
        return zone_issues(z, 3, (28000, 19000))

    def _case_declared_without_equipment(self):
        from mdm.site_api import zone_issues
        z = SpaceZone.objects.create(
            floor=self.f1, code="cov-decl", name="声明未投产",
            kind=ZoneKind.MACHINE, workshop="bag",
            ox=0, oy=0, w=1000, h=1000)
        return zone_issues(z, 0, (28000, 19000))

    def _case_machine_zone_without_machine(self):
        from mdm.site_api import zone_issues
        z = SpaceZone.objects.create(
            floor=self.f1, code="cov-nows", name="无机台无车间",
            kind=ZoneKind.MACHINE, workshop="",
            ox=0, oy=0, w=1000, h=1000)
        return zone_issues(z, 0, (28000, 19000))

    def _case_storage_zone_with_machine(self):
        from mdm.site_api import zone_issues
        z = SpaceZone.objects.create(
            floor=self.f2, code="cov-store", name="库区有机器",
            kind=ZoneKind.STORAGE, workshop="",
            ox=0, oy=0, w=1000, h=1000)
        return zone_issues(z, 2, (48000, 28000))

    def _registry(self):
        return {
            "zone_overflow": self._case_overflow,
            "declared_without_equipment": self._case_declared_without_equipment,
            "machine_zone_without_machine": self._case_machine_zone_without_machine,
            "storage_zone_with_machine": self._case_storage_zone_with_machine,
        }

    @staticmethod
    def _assert_covered(codes, registry):
        """缺哪个 code 就点名哪个（④）。"""
        missing = sorted(set(codes) - set(registry))
        assert not missing, f"以下 code 没有行为测试：{missing}"
        extra = sorted(set(registry) - set(codes))
        assert not extra, f"测试里有函数没产出这些 code：{extra}"

    def test_every_code_has_a_behaviour_test(self):
        from mdm.site_api import ZONE_ISSUE_CODES
        reg = self._registry()
        self._assert_covered(ZONE_ISSUE_CODES, reg)
        # ① 真跑：每个用例必须真的产出它声称的那个 code
        for code, case in reg.items():
            got = {i["code"] for i in case()}
            self.assertIn(code, got, f"{code} 的用例没触发它，实际={got}")

    def test_guard_goes_red_when_a_code_is_missing(self):
        """② 变异自证：**每次跑都注入**（不是要人记得的手工开关）。"""
        from mdm.site_api import ZONE_ISSUE_CODES
        reg = self._registry()
        victim = "machine_zone_without_machine"
        mutated = {k: v for k, v in reg.items() if k != victim}
        with self.assertRaises(AssertionError) as ctx:
            self._assert_covered(ZONE_ISSUE_CODES, mutated)
        self.assertIn(victim, str(ctx.exception))      # ④ 点名


# ============================================================
# props 白名单：从"约定"变"机制"（高频键会让 ETag 全站失效）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SpaceZonePropsWhitelistTests(SiteFixture, TestCase):
    """``SpaceZone.props`` 只允许静态挂点键（``asrs`` / ``wcs_library``）。

    为什么要机制化：``props`` 进了 ``revision`` 哈希，塞入高频变动的键
    （占用率/状态/时间戳）会让 **ETag 每次请求都变** —— 症状是"接口变慢、
    304 不再命中"，**不报错、极难归因**。所以写在 ``save()`` 里，让它在
    seed/后台阶段就炸。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()

    def test_allowed_keys_pass(self):
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"asrs": {"aisles": 4, "cols": 13, "levels": 17,
                              "rackDepth": 2400, "aisleWidth": 1500},
                  "wcs_library": "multi"}
        z.save()                                    # 不抛

    def test_unknown_key_is_rejected_loudly(self):
        from mdm.models import SpaceZonePropsError
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"occupancy": 0.82}               # 高频变动键的典型形态
        with self.assertRaises(SpaceZonePropsError) as ctx:
            z.save()
        self.assertIn("occupancy", str(ctx.exception))

    def test_clean_also_rejects_with_validation_error(self):
        """表单路径（admin）走 ``clean()`` —— 抛 ``ValidationError`` 才渲染成字段错。

        两条路径共用同一份判据（``illegal_prop_keys``），但**异常类型不同是有意的**：
        save() 是配置错误（要炸），clean() 是表单输入（要回给用户看）。
        """
        from django.core.exceptions import ValidationError
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"occupancy": 0.5}
        with self.assertRaises(ValidationError):
            z.full_clean()

    def test_illegal_prop_keys_is_pure_and_shared(self):
        """纯函数本身：三个调用点共用它，A12 也 import 它。"""
        from mdm.models import illegal_prop_keys, ALLOWED_ZONE_PROP_KEYS
        self.assertEqual(illegal_prop_keys({}), set())
        self.assertEqual(illegal_prop_keys(None), set())
        full = {"aisles": 2, "cols": 13, "levels": 17,
                "rackDepth": 2400, "aisleWidth": 1500}
        self.assertEqual(illegal_prop_keys({"asrs": full, "wcs_library": "multi"}), set())
        self.assertEqual(illegal_prop_keys({"occupancy": 1, "asrs": {}}), {"occupancy"})
        self.assertEqual(set(ALLOWED_ZONE_PROP_KEYS), {"asrs", "wcs_library"})


    def test_asrs_value_shape_is_validated(self):
        """**键对、值错**也要拒 —— 否则前端会静默回落默认值。

        前端规则：每项必须 ``number && isFinite && > 0``，否则用它自己的默认值
        并标「（示意）」，**不告诉你哪个键错了** —— "配了但没生效"和"没配"看起来一样。
        """
        from mdm.models import validate_zone_props
        full = {"aisles": 2, "cols": 13, "levels": 17,
                "rackDepth": 2400, "aisleWidth": 1500}

        # ① 字符串数字
        bad = dict(full, cols="13")
        self.assertIn(("asrs.cols", "必须是正整数"),
                      validate_zone_props({"asrs": bad}))
        # ② 多键（比少键更危险：看起来配了）
        bad2 = dict(full, columns=13)
        keys = {k for k, _ in validate_zone_props({"asrs": bad2})}
        self.assertIn("asrs.columns", keys)
        # ③ 0 / 负数 / bool
        for v in (0, -1, True):
            self.assertIn(("asrs.levels", "必须是正整数"),
                          validate_zone_props({"asrs": dict(full, levels=v)}))

    def test_wcs_library_value_is_validated(self):
        """`wcs_library` 必须是三个枚举值之一（大小写敏感）。"""
        from mdm.models import validate_zone_props
        for good in ("stacker", "multi", "workshop"):
            self.assertEqual(validate_zone_props({"wcs_library": good}), [])
        for bad in ("Multi", "四向库", "MULTI"):
            keys = {k for k, _ in validate_zone_props({"wcs_library": bad})}
            self.assertIn("wcs_library", keys, bad)

    def test_value_error_message_names_key_and_reason(self):
        """失败必须点名"哪个键、什么原因"，否则拿到 39/40 不知道去哪改。"""
        from mdm.models import SpaceZonePropsError
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"asrs": {"aisles": "13"}}
        with self.assertRaises(SpaceZonePropsError) as ctx:
            z.save()
        msg = str(ctx.exception)
        self.assertIn("asrs.aisles", msg)   # 点名到具体键
        self.assertIn("正整数", msg)         # 原因也在


    def test_note_key_accepted_and_type_checked(self):
        """`note` 是第 7 个键：**字符串 ≤200**，不校验数值、不参与计算。"""
        from mdm.models import validate_zone_props
        ok = {"asrs": {"cols": 13, "slots_nameplate": 1892,
                       "note": "清单为 13.5 列（端头半列），故标称比几何推算多 56"}}
        self.assertEqual(validate_zone_props(ok), [])
        # 类型：非字符串拒
        for bad in (1892, True, ["x"], {"a": 1}):
            keys = {k for k, _ in validate_zone_props({"asrs": {"note": bad}})}
            self.assertIn("asrs.note", keys, repr(bad))
        # 长度：>200 拒
        keys = {k for k, _ in validate_zone_props({"asrs": {"note": "长" * 201}})}
        self.assertIn("asrs.note", keys)

    def test_note_only_can_save(self):
        """只有 note + 一个数也合法（部分配置），能走 save()/full_clean()。"""
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"asrs": {"cols": 13, "note": "13.5 列为端头半列"}}
        z.save()
        z.full_clean()

    def test_slots_nameplate_only_can_save(self):
        """只给标称货位数也能存 —— 缺键合法，且它是**可选的**第 6 个键。"""
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"asrs": {"slots_nameplate": 1892}}
        z.save()
        z.full_clean()

    def test_slots_nameplate_value_shape(self):
        """值必须是正整数 —— 字符串 / bool 都拒（bool 会被当 1）。"""
        from mdm.models import validate_zone_props
        self.assertEqual(validate_zone_props({"asrs": {"slots_nameplate": 1892}}), [])
        for bad in ("1892", True, 0, -1):
            keys = {k for k, _ in validate_zone_props({"asrs": {"slots_nameplate": bad}})}
            self.assertIn("asrs.slots_nameplate", keys, repr(bad))

    def test_partial_asrs_params_are_allowed(self):
        """**缺键合法**：部分配置必须能走 `save()`。
        这条比"校验很严"重要得多 —— 它证明**合法路径可用**。
        若要求"恰好 5 键"，前端支持的"逐键回落 + 标示意"就无路可走，
        所有人只能 `.update(props=…)` 绕过，而那正是我们要消灭的口。
        """
        z = SpaceZone.objects.get(pk=self.z_store.pk)
        z.props = {"asrs": {"aisles": 6, "levels": 4}}    # 只配了两个键
        z.save()                                          # 不抛
        z.full_clean()                                    # 表单路径也不抛
    def test_extra_key_still_rejected_after_relaxing(self):
        """放宽"缺键"之后，**多键仍然拒** —— 它看起来配了，而前端一个都不用。"""
        from mdm.models import validate_zone_props
        probs = validate_zone_props({"asrs": {"columns": 13}})
        self.assertEqual({k for k, _ in probs}, {"asrs.columns"})


# ============================================================
# 键集守卫：META 的 code 集合必须与"显式期望表"一致（新增 code 强制过一次 review）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])

class SiteWarningKeySetTests(SiteFixture, TestCase):
    """分工（与 A12 约定）：

    * **键集守卫（这里）** —— 硬编码一份纯 code 字符串的期望集合。新增 code 必须
      显式改这张表，等于强制过一次 review。``set(META) == set(META)`` 恒真，
      那种写法等于没有守卫。
    * **级别/文案断言** —— 遍历 META 自身（不硬编码），加 code 不用改测试。
    * **命令侧** —— import ``SITE_WARNING_META``，绝不枚举 code。
    """

    #: 纯字符串期望集 —— 改这里 = 一次显式决策（含 in_api 的变化）
    EXPECTED_CODES = frozenset({
        # 接口下发（6）
        "zone_overflow", "floor_count_mismatch", "storage_zone_with_machine",
        "workshop_split", "declared_without_equipment", "machine_zone_without_machine",
        # 仅命令（2）
        "zone_workshop_mismatch", "asrs_zone_without_params",
    })

    EXPECTED_API_CODES = frozenset({
        "zone_overflow", "floor_count_mismatch", "storage_zone_with_machine",
        "workshop_split", "declared_without_equipment", "machine_zone_without_machine",
    })

    #: 命令专属（**硬编码**，不许从 META 推导 —— 推导会跟着错值一起变宽，
    #: 于是"有人把 in_api 改成 True"时闸门与反向断言同时失效、全绿）。
    EXPECTED_COMMAND_ONLY = frozenset({
        "zone_workshop_mismatch", "asrs_zone_without_params",
    })

    def test_meta_codes_match_expected_set(self):
        from mdm.site_api import SITE_WARNING_META
        self.assertEqual(set(SITE_WARNING_META), self.EXPECTED_CODES,
                         "META 的 code 集合变了 —— 若是新增，请同步本期望表与契约")

    def test_command_only_codes_match_expected_set(self):
        from mdm.site_api import COMMAND_ONLY_CODES
        self.assertEqual(set(COMMAND_ONLY_CODES), self.EXPECTED_COMMAND_ONLY)

    def test_expected_sets_partition_the_whole(self):
        """三层绑定：ALL / API / CMD_ONLY 三张硬编码表必须自成一致。

        这层守的是"期望表自己有没有写错"，与实现无关。
        """
        self.assertEqual(self.EXPECTED_CODES,
                         self.EXPECTED_API_CODES | self.EXPECTED_COMMAND_ONLY)
        self.assertFalse(self.EXPECTED_API_CODES & self.EXPECTED_COMMAND_ONLY)

    def test_api_codes_match_expected_set(self):
        from mdm.site_api import API_WARNING_CODES
        self.assertEqual(set(API_WARNING_CODES), self.EXPECTED_API_CODES)

    def test_command_only_codes_never_leak_into_api(self):
        """反向断言：命令专属的两条不许出现在接口 payload 里。

        这条守的是 ``_warn()`` 的 ``in_api`` 闸门 —— 谁把命令专属 code 塞进
        接口判据，``_warn`` 直接 AssertionError；而这里再兜一层"payload 里没有"。
        """
        c = Client()
        c.force_login(make_user("qa_keyset_admin", role="系统管理员"))
        d = c.get(TREE).json()
        codes = {w["code"] for w in d["warnings"]}
        # 用**硬编码期望集**，不用 META 推导（推导会跟着错值变宽 → 恒真）
        self.assertFalse(codes & self.EXPECTED_COMMAND_ONLY,
                         f"命令专属 code 漏进了接口：{codes}")

    def test_warn_rejects_command_only_code(self):
        """闸门必须是 raise，不是 assert（`-O` 下 assert 会被剥掉）。"""
        from mdm.site_api import _warn, SiteWarningCodeError
        with self.assertRaises(SiteWarningCodeError):
            _warn("zone_workshop_mismatch", building="1#", level=0, zone="fabric")

    def test_zone_issues_gate_rejects_unregistered_code(self):
        """AST 只能证明"没有 assert"，抓不到"闸门被整段删掉"。

        这条补那个洞：**临时把 CONTRACT_CODES 掏空**，``zone_issues`` 必须
        抛出**具体类型** ``SiteWarningCodeError``（不是 ``Exception``）——
        写成 ``assertRaises(Exception)`` 的话，闸门被换成别的错也照样通过。
        """
        from unittest import mock
        from mdm import site_api
        # ``zone_issues`` 只读属性、不查库 —— 用**未保存的实例**即可，
        # 不必为这条测试造楼层层级（省事也更快）。
        z = SpaceZone(code="gate-probe", name="闸门探针",
                      kind=ZoneKind.MACHINE, workshop="fabric",
                      ox=0, oy=0, w=1000, h=1000)
        with mock.patch.object(site_api, "CONTRACT_CODES", frozenset()):
            with self.assertRaises(site_api.SiteWarningCodeError):
                # bounds 给 (100,100) → 必然越界 → 产出 zone_overflow →
                # 闸门必须拒绝它（因为 CONTRACT_CODES 被掏空了）
                site_api.zone_issues(z, 3, (100, 100))

    def test_zone_issues_gate_does_not_fire_on_registered_code(self):
        """**反方向**：真 `CONTRACT_CODES` 下，同一个区必须**正常产出**、不抛。

        没有这条，"闸门写成无条件 raise"也能过上面那条 —— 而那只靠别的测试
        间接兜底，正是我们一直在说的"不能靠别的测试兜底"。
        """
        from mdm import site_api
        z = SpaceZone(code="gate-probe-2", name="闸门反例",
                      kind=ZoneKind.MACHINE, workshop="fabric",
                      ox=0, oy=0, w=1000, h=1000)
        issues = site_api.zone_issues(z, 3, (100, 100))     # 不抛
        self.assertIn("zone_overflow", {i["code"] for i in issues})

    def test_whole_module_has_no_assert_statement(self):
        """整个 ``site_api`` 模块**不得有 assert 语句**（它在请求路径上）。

        用 AST 判，不用正则：正则会被注释（``# 以前这里是 assert``）、
        字符串（日志文案里的 ``"assert"``）、标识符（``assertive = True``）骗过 ——
        那正是"判据建在字符串看起来像什么上"的反例。
        """
        import io
        from mdm import site_api
        src = io.open(site_api.__file__, encoding="utf-8").read()
        self.assertFalse(has_assert_gate(src),
                         "site_api 里有 assert 语句 —— -O 下会被剥掉，闸门静默失效")


# ============================================================
# 分区不变式：耗尽 + 不重叠（第 9 个 code 落在三组之外时必须红）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class SiteWarningPartitionTests(SiteFixture, TestCase):
    """三组分区必须**耗尽且两两不相交**。

    只做"并集 == 全集"：两组放同一个 code 也能过。
    只做"交集为空"：漏一个 code 也能过。
    ⇒ 两条都要。

    这套断言要拦的真实情形：**第 9 个 code 进了 ``SITE_WARNING_META``，
    但忘了放进任何一组** —— 那时各组自检全绿、文档也可能同步了，
    而它没有任何行为测试。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()

    #: 三个集合的**条数**也要硬编码：只断言"集合相等"时，
    #: 把表改空、或两组同时删掉同一个 code，仍然成立（空集与空集差集恒空）。
    EXPECTED_SIZES = {"ZONE": 4, "BUILDING": 2, "COMMAND_ONLY": 2, "ALL": 8, "API": 6}

    def test_group_sizes_are_pinned(self):
        from mdm.site_api import (ALL_WARNING_CODES, ZONE_ISSUE_CODES,
                                  BUILDING_ISSUE_CODES, COMMAND_ONLY_CODES,
                                  API_WARNING_CODES)
        self.assertEqual(len(ZONE_ISSUE_CODES), self.EXPECTED_SIZES["ZONE"])
        self.assertEqual(len(BUILDING_ISSUE_CODES), self.EXPECTED_SIZES["BUILDING"])
        self.assertEqual(len(COMMAND_ONLY_CODES), self.EXPECTED_SIZES["COMMAND_ONLY"])
        self.assertEqual(len(ALL_WARNING_CODES), self.EXPECTED_SIZES["ALL"])
        self.assertEqual(len(API_WARNING_CODES), self.EXPECTED_SIZES["API"])

    def test_groups_are_literal_not_subtracted(self):
        """三组必须**硬编码列举**，不能靠"全集减其他组"。

        判法：源码里不许出现 `ALL_WARNING_CODES - ` 这类减法定义。
        （减法会自动吸收新 code，耗尽断言恒绿。）
        """
        import inspect
        from mdm import site_api
        src = inspect.getsource(site_api)
        for name in ("ZONE_ISSUE_CODES", "BUILDING_ISSUE_CODES", "COMMAND_ONLY_CODES"):
            seg = src[src.index(name + " = frozenset"):]
            head = seg[:seg.index("})") + 2]
            self.assertNotIn("-", head.replace("#", ""))

    def test_partition_is_exhaustive(self):
        from mdm.site_api import (ALL_WARNING_CODES, ZONE_ISSUE_CODES,
                                  BUILDING_ISSUE_CODES, COMMAND_ONLY_CODES)
        grouped = ZONE_ISSUE_CODES | BUILDING_ISSUE_CODES | COMMAND_ONLY_CODES
        self.assertEqual(set(ALL_WARNING_CODES), set(grouped),
                         f"有 code 落在三组之外：{set(ALL_WARNING_CODES) - set(grouped)}")

    def test_partition_is_disjoint(self):
        from mdm.site_api import (ZONE_ISSUE_CODES, BUILDING_ISSUE_CODES,
                                  COMMAND_ONLY_CODES)
        pairs = [
            ("ZONE", ZONE_ISSUE_CODES, "BUILDING", BUILDING_ISSUE_CODES),
            ("ZONE", ZONE_ISSUE_CODES, "COMMAND_ONLY", COMMAND_ONLY_CODES),
            ("BUILDING", BUILDING_ISSUE_CODES, "COMMAND_ONLY", COMMAND_ONLY_CODES),
        ]
        for n1, a, n2, b in pairs:
            self.assertFalse(set(a) & set(b),
                             f"{n1} 与 {n2} 重叠：{set(a) & set(b)}")

    def test_api_set_equals_zone_plus_building(self):
        """下发集合 == 区级 ∪ 楼栋级（命令专属的那两条不许在里面）。

        `in_api` 与分组是两条轴：谁改了下发口径却没改分组，这里立刻叫。
        """
        from mdm.site_api import (API_WARNING_CODES, ZONE_ISSUE_CODES,
                                  BUILDING_ISSUE_CODES, SITE_WARNING_META)
        self.assertEqual(set(API_WARNING_CODES),
                         set(ZONE_ISSUE_CODES | BUILDING_ISSUE_CODES))
        # in_api 标记必须与 API 集合一致（反向也验：防止标了 False 却仍在 API 里）
        marked = {c for c, m in SITE_WARNING_META.items() if m["in_api"]}
        self.assertEqual(set(API_WARNING_CODES), marked)

    def test_command_only_codes_are_flagged_out(self):
        from mdm.site_api import COMMAND_ONLY_CODES, SITE_WARNING_META
        for c in COMMAND_ONLY_CODES:
            self.assertFalse(SITE_WARNING_META[c]["in_api"], c)


@override_settings(ALLOWED_HOSTS=["*"])
class SiteWarningBuildingBehaviourTests(SiteFixture, TestCase):
    """楼栋级两条也要**行为断言**（构造数据 → 断言产出）。

    键集守卫只证明"这个 code 存在"，不证明"它会被产出" ——
    两者差一次改名或一次提前 return。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.user = make_user("qa_bld_admin", role="系统管理员")

    def _warnings(self):
        c = Client()
        c.force_login(self.user)
        return c.get(TREE).json()["warnings"]

    def test_floor_count_mismatch_fires(self):
        # 表字段说 3 层，实际只有 1 层 → 渲染会"在 1 层体块上写 3F"
        Building.objects.filter(pk=self.b_missing.pk).update(floor_count=3)
        codes = {w["code"] for w in self._warnings()}
        self.assertIn("floor_count_mismatch", codes)

    def test_workshop_split_fires(self):
        # ``holding`` 按**机台的** workshop 分组（不是 SpaceZone.workshop），
        # 所以要让同一车间的机台落在两个区里，才叫"车间跨多区"。
        z2 = SpaceZone.objects.create(
            floor=self.f3, code="fabric-2", name="制布二区", kind=ZoneKind.MACHINE,
            workshop="fabric", ox=30000, oy=400, w=2000, h=2000)
        Machine.objects.create(code="QA-BLD-M1", name="制布机三号",
                               workshop="fabric", status="standby",
                               space_zone=z2)
        codes = {w["code"] for w in self._warnings()}
        self.assertIn("workshop_split", codes)


# ============================================================
# zone.display：只用于显示（三条约束）
# ============================================================
@override_settings(ALLOWED_HOSTS=["*"])
class BuildingPropsWhitelistTests(SiteFixture, TestCase):
    """``Building.props`` 白名单：**同一套机制的第二份使用**。

    与区那套共用 ``unknown_key_problems()`` / ``props_error_message()`` /
    ``[(key, 原因)]`` 返回形状；只有"允许哪些键"不同。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()

    def test_legal_keys_pass_and_cover_seed(self):
        """① 合法键能存 —— 同时回归 ``seed_site.py:200-204`` 写的就是这两个键。"""
        b = Building.objects.get(pk=self.b_asrs.pk)
        b.props = {"linked_to": ["1#"], "link_kind": "连廊"}   # seed 的原样写法
        b.save()
        b.full_clean()                                          # 表单路径也过

    def test_unknown_key_rejected_and_named(self):
        """② 未知键拒 + **点名**（否则不知道去哪改）。"""
        from mdm.models import BuildingPropsError
        b = Building.objects.get(pk=self.b_asrs.pk)
        b.props = {"linked_to": ["1#"], "occupancy": 0.8}       # 高频键的典型形态
        with self.assertRaises(BuildingPropsError) as ctx:
            b.save()
        msg = str(ctx.exception)
        self.assertIn("occupancy", msg)
        self.assertIn("Building.props", msg)

    def test_clean_also_rejects(self):
        """③ 表单路径抛 ``ValidationError``（与区同款分工）。"""
        from django.core.exceptions import ValidationError
        b = Building.objects.get(pk=self.b_asrs.pk)
        b.props = {"bad_key": 1}
        with self.assertRaises(ValidationError):
            b.full_clean()

    def test_shares_mechanism_with_zone(self):
        """④ 机制共用：两份校验的返回形状与文案格式一致（不是各写一遍）。"""
        from mdm.models import (validate_building_props, validate_zone_props,
                                props_error_message, ALLOWED_BUILDING_PROP_KEYS,
                                ALLOWED_ZONE_PROP_KEYS)
        bp = validate_building_props({"zzz": 1})
        zp = validate_zone_props({"zzz": 1})
        self.assertEqual([k for k, _ in bp], ["zzz"])
        self.assertEqual([k for k, _ in zp], ["zzz"])
        # 文案来自同一个构造器：两边的"允许的键只有"句法必须一致
        mb = props_error_message("Building", bp, ALLOWED_BUILDING_PROP_KEYS)
        mz = props_error_message("SpaceZone", zp, ALLOWED_ZONE_PROP_KEYS)
        self.assertIn("不允许的键", mb)
        # 同一构造器出来的文案，把对象名与允许集替换掉后必须**逐字相同**
        self.assertEqual(mb.replace("Building", "X"),
                         mz.replace("SpaceZone", "X").replace(
                             str(sorted(ALLOWED_ZONE_PROP_KEYS)),
                             str(sorted(ALLOWED_BUILDING_PROP_KEYS))))

    def test_unknown_keys_are_sorted_deterministically(self):
        """多个未知键必须**按 key 排序**返回 —— 否则"两份文案逐字相同"是概率性的。

        若一份实现用 dict 插入顺序、另一份用 set 顺序，文案在**某些输入下相同、
        另一些不同**，测试就成了抽奖。所以顺序本身要断言。
        """
        from mdm.models import (validate_zone_props, validate_building_props,
                                unknown_key_problems,
                                ALLOWED_ZONE_PROP_KEYS, ALLOWED_BUILDING_PROP_KEYS)
        props = {"zzz": 1, "aaa": 1, "mmm": 1}      # 故意非字母序插入
        for fn, allowed in ((validate_zone_props, ALLOWED_ZONE_PROP_KEYS),
                            (validate_building_props, ALLOWED_BUILDING_PROP_KEYS)):
            keys = [k for k, _ in fn(props)]
            self.assertEqual(keys, sorted(keys), f"{fn.__name__} 未排序：{keys}")
            # 与共用实现逐项一致（不是"看起来一样"）
            self.assertEqual(fn(props),
                             unknown_key_problems(props, allowed))

    def test_message_preserves_input_order(self):
        """文案构造**不重排**输入（排序的责任在收集处，只有一处）。"""
        from mdm.models import props_error_message, ALLOWED_BUILDING_PROP_KEYS
        probs = [("bbb", "不允许的键"), ("aaa", "不允许的键")]
        msg = props_error_message("Building", probs, ALLOWED_BUILDING_PROP_KEYS)
        self.assertLess(msg.index("bbb"), msg.index("aaa"))

@override_settings(ALLOWED_HOSTS=["*"])
class SiteZoneDisplayTests(SiteFixture, TestCase):
    """`display` 的三条约束（产品定，怕新字段带坑）：

    ① 不可见区只给"楼栋+层"，**不给区名、不留尾随分隔符**；
    ② 只用于显示，**键仍是 `code`**（模型只有 `(floor, code)` 唯一约束）；
    ③ **不进 revision**（输入已在哈希里，加进去是重复哈希 + 改拼法会全量失效）。
    """

    @classmethod
    def setUpTestData(cls):
        cls.build()
        cls.admin = make_user("qa_disp_admin", role="系统管理员")
        cls.chief = make_user("qa_disp_chief", role="车间主任",
                              workshops=["fabric"])

    def _zones(self, user):
        c = Client()
        c.force_login(user)
        d = c.get(TREE).json()
        return {z["code"]: z
                for b in d["buildings"] for f in b["floors"] for z in f["zones"]}, d

    def test_visible_zone_display_has_building_level_and_name(self):
        zones, _ = self._zones(self.admin)
        z = zones["fabric"]
        self.assertEqual(z["display"], "1#1F · 制布车间")

    def test_invisible_zone_display_has_no_name_and_no_trailing_separator(self):
        zones, _ = self._zones(self.chief)          # 只看得到 fabric
        z = zones["print"]
        self.assertEqual(z["access"], "none")
        self.assertNotIn("凹印", z["display"])       # 不给区名
        self.assertFalse(z["display"].endswith("·")) # 不留半截分隔符
        self.assertEqual(z["display"], "4#2F")

    def test_display_is_not_a_key(self):
        """键必须是 `code`：两条区若 `display` 撞了，按 code 仍能分开。

        做法：把 z_bag 改名成与 z_fabric 同名，`display` 在同一层会撞，
        但 code 不同 —— 按 code 取的 map 必须仍是 2 条。
        """
        SpaceZone.objects.filter(pk=self.z_bag.pk).update(name="制布车间")
        zones, _ = self._zones(self.admin)
        self.assertIn("fabric", zones)
        self.assertIn("bag", zones)
        self.assertNotEqual(zones["fabric"]["code"], zones["bag"]["code"])

    def test_display_not_hashed_into_revision(self):
        """改 `name` 会改 revision（它在哈希里），但**不会因为 display 多算子一项**。

        这条守的是"别把派生字段塞进哈希"：断言 revision 与
        `display` 无关 —— 把 display 的拼法改掉（这里用等价的 name 变化之外，
        无法直接改拼法），退一步验：**revision 只由 name/code/level/building 决定**，
        同一份数据算两次一致。
        """
        _, d1 = self._zones(self.admin)
        _, d2 = self._zones(self.admin)
        self.assertEqual(d1["revision"], d2["revision"])

# ============================================================
# assert 闸门检查器（纯函数 + 合成源码自证）
# ============================================================
import ast as _ast  # noqa: E402  （放在末尾：只给下面这个检查器用）


def has_assert_gate(src: str) -> bool:
    """源码里是否存在 **assert 语句**（AST 级，不是字符串匹配）。

    为什么必须 AST：

    | 用正则找 ``assert`` | 会被骗过 |
    |---|---|
    | ``# 以前这里是 assert`` | 注释 |
    | ``msg = "assert"`` | 字符串字面量 |
    | ``assertive = True`` | 标识符 |

    而 ``python -O`` 只剥 ``ast.Assert`` 节点，不剥注释与字符串 ——
    **判据必须与失效机制同一个层面**。
    """
    tree = _ast.parse(src)
    return any(isinstance(node, _ast.Assert) for node in _ast.walk(tree))


class AssertGateDetectorTests(TestCase):
    """检查器自己也要有正反例 —— 否则"报警了"和"报对了"看起来一样。"""

    def test_detects_real_assert(self):
        src = "def f(x):\n    assert x > 0, 'boom'\n"
        self.assertTrue(has_assert_gate(src))

    def test_ignores_comment_string_and_identifier(self):
        src = (
            "def f():\n"
            "    # 以前这里是 assert meta['in_api']\n"
            "    msg = \"assert\"\n"
            "    assertive = True\n"
            "    return msg, assertive\n"
        )
        self.assertFalse(has_assert_gate(src))

    def test_ignores_assert_like_text_in_docstring(self):
        src = 'def f():\n    """这里说明为什么不用 assert。"""\n    return 1\n'
        self.assertFalse(has_assert_gate(src))
