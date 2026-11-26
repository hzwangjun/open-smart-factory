"""立库规格与库位生成的守卫（P0 地基）。

这一组盯的是"**两处各写一份**"这类最贵的错误：
规格在前端 `asrs_params.js`、在后端 `wms/asrs_spec.py` 各一份，
漂移之后不会报错 —— 前端按 13 列画、后端按 14 列建，图上多一列点不出的格子，
只有到现场才穿帮。所以这里直接**读前端文件比对数值**。
"""

import re
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase

from wms.asrs_spec import ASRS_SPEC, iter_racks, location_code, slots_of
from wms.models import Location, Warehouse


class SpecTotalsTests(TestCase):
    """规格本身的数字：改了就要能说出为什么。"""

    def test_geometric_slot_counts(self):
        """A=1768 / B=704 / 四向=24480（与 asrs_params.js 的注释一致）。"""
        by_zone = {r["zone"]: slots_of(r) for r in iter_racks(include_fourway=True)}
        # B 于 2026-10-31 按用户口述改成双深 → 704 → 1408
        self.assertEqual(by_zone, {"A": 520, "B": 320, "F": 6528})

    def test_a_plus_b_is_840(self):
        """只对 A/B 落主数据 → 1768 + 1408 = 3176 行（P0 验收基数）。

        ⚠ 是 3176 而不是 2472，因为 B 库按用户口述从单深改成双深。
        这条数一改，P0 的验收基数、前端 3D 的格子数都跟着变 —— 所以写在测试里，
        谁改都要看见它。
        """
        total = sum(slots_of(r) for r in iter_racks())
        self.assertEqual(total, 840)

    def test_fourway_skipped_by_default(self):
        """四向库默认不落（24480 行没人维护，一屏也点不中）。"""
        zones = [r["zone"] for r in iter_racks()]
        self.assertNotIn("F", zones)
        zones_all = [r["zone"] for r in iter_racks(include_fourway=True)]
        self.assertIn("F", zones_all)

    def test_location_code_format(self):
        self.assertEqual(location_code("A", 1, 1, 2, 1), "A-01-01-02-01")
        self.assertEqual(location_code("F", 68, 45, 4, 2), "F-68-45-04-02")


class SpecMatchesFrontendTests(TestCase):
    """后端规格 ⇄ 前端 `asrs_params.js` 必须逐库一致。

    解析方式：按 `short: "X"` 定位每组货架，往后取到 `slots:` 为止的一小段，
    在其中读 cols / rows / depths / levels。**解析不到就红**，不静默跳过 ——
    跳过会让这条守卫变成永远绿（本项目最忌讳的那种"假守卫"）。
    """

    JS = Path(settings.BASE_DIR) / "static" / "js" / "asrs_params.js"
    # 前端的 short 值：A/B 是字母，四向库是中文
    SHORT = {"A": "A", "B": "B", "F": "四向"}

    def _front(self, short):
        src = self.JS.read_text(encoding="utf-8")
        # ⚠ 必须先去掉注释再解析：`asrs_params.js` 在 `short: "A"` 后面紧跟着
        # 一大段说明（讲 db 字段与契约对齐），把解析窗口撑爆；而注释里又恰好
        # 写着 "cols: 13" 这类示例 —— 不剥注释就会抓到注释里的数字当数据。
        # 这两件事合起来会让"规格比对"这条守卫变成假绿或假红，所以两步都做。
        clean = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
        clean = re.sub(r"//[^\n]*", "", clean)
        m = re.search(r'short:\s*"%s"(.{0,800}?)slots:' % re.escape(short),
                      clean, re.S)
        self.assertIsNotNone(m, f"在 asrs_params.js 里找不到 short={short!r} 的货架")
        block = m.group(1)
        out = {}
        for key in ("cols", "rows", "depths", "levels"):
            k = re.search(rf"{key}:\s*(\d+)", block)
            self.assertIsNotNone(k, f"short={short!r} 的块里没有 {key}")
            out[key] = int(k.group(1))
        return out

    def test_each_rack_matches_frontend(self):
        for rack in iter_racks(include_fourway=True):
            front = self._front(self.SHORT[rack["zone"]])
            mine = {k: rack[k] for k in ("cols", "rows", "depths", "levels")}
            self.assertEqual(
                mine, front,
                f"{rack['zone']} 货架规格与 asrs_params.js 不一致："
                f"后端 {mine}，前端 {front}。改规格必须两处同改。")


class SeedAsrsLocationsTests(TestCase):
    """批量生成命令：数量对、幂等、不覆盖既有行。"""

    def test_dry_run_writes_nothing(self):
        call_command("seed_asrs_locations", verbosity=0)
        self.assertEqual(Location.objects.count(), 0)
        self.assertEqual(Warehouse.objects.count(), 0)

    def test_apply_creates_3176_in_one_warehouse(self):
        """2472 行、**一个**仓库、三座库靠 library 区分。

        ⚠ 这条是本方案被代码纠正过的地方：初版想给四向库新建 WH-ASRS-02，
        但 `Location.library` 已经是"哪座立库"的区分器，唯一约束也建在它上面
        （模型注释："三座立库同属 WH-ASRS-01、坐标空间完全重叠"）。
        再建一个 Warehouse 等于造两套"哪座库"的表达，必然分叉且不报错。
        """
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        self.assertEqual(Location.objects.count(), 840)
        self.assertEqual(Warehouse.objects.filter(wtype="asrs").count(), 1,
                         "三座立库同属一个仓库记录，不许新建第二个")
        self.assertEqual(Location.objects.filter(library="stacker_a").count(), 520)
        self.assertEqual(Location.objects.filter(library="stacker_b").count(), 320)
        # 四向库默认不落库位（24480 行没人维护，一屏也点不中）
        self.assertEqual(
            Location.objects.filter(library="multishuttle").count(), 0)

    def test_idempotent_second_run_creates_zero(self):
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        before = Location.objects.count()
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        self.assertEqual(Location.objects.count(), before)

    def test_existing_rows_are_not_overwritten(self):
        """已有库位一律不覆盖：可能被人调过（锁定/备用），机器无权替人决定。"""
        wh = Warehouse.objects.create(code="WH-ASRS-01", name="立库", wtype="asrs")
        loc = Location.objects.create(
            warehouse=wh, code=location_code("A", 1, 1, 1, 1), zone="A",
            library="stacker_a",
            row=1, col=1, layer=1, depth=1, status="locked")
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        loc.refresh_from_db()
        self.assertEqual(loc.status, "locked", "人工设的锁定不能被种子覆盖")
        self.assertEqual(Location.objects.count(), 840)


class AsrsGridApiTests(TestCase):
    """`GET /api/v1/wms/asrs/grid/` —— 2D 视图的唯一数据源。

    盯三件事：① 几何按规格生成（不依赖主数据齐不齐）；
    ② 状态口径（locked 人为、used 只看库存、unregistered 表示没建档）；
    ③ 参数校验（库名/层号）报得出来，不静默回空。
    """

    URL = "/api/v1/wms/asrs/grid/"

    def setUp(self):
        from common.tests import make_user
        self.client.force_login(make_user("qa_grid_su", superuser=True))
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        self.wh = Warehouse.objects.get(code="WH-ASRS-01")

    def test_layer_cells_follow_spec(self):
        r = self.client.get(self.URL, {"library": "stacker_a", "layer": 1})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["library"]["zone"], "A")
        # A：13 列 × 4 排 × 2 深 = 104（每层），层数 5
        self.assertEqual(body["stats"]["total"], 104)
        self.assertEqual(len(body["cells"]), 104)
        self.assertEqual(body["layers"], list(range(1, 6)))

    def test_state_used_comes_from_inventory_not_status(self):
        """有库存 → used；而且**不看 Location.status 的 used**（那是流水痕迹）。"""
        from decimal import Decimal

        from wms.models import Inventory

        loc = Location.objects.get(code="A-01-01-01-01", library="stacker_a")
        loc.status = "used"                     # 流水痕迹：故意不置库存
        loc.save(update_fields=["status"])
        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "layer": 1}).json()
        cell = [c for c in body["cells"] if c["code"] == "A-01-01-01-01"][0]
        self.assertEqual(cell["state"], "free",
                         "status=used 但没有库存，不能被当成占用")

        Inventory.objects.create(location=loc, material_code="QA-GRID",
                                 material_name="网格测试料", quantity=Decimal("5"),
                                 unit="个")
        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "layer": 1}).json()
        cell = [c for c in body["cells"] if c["code"] == "A-01-01-01-01"][0]
        self.assertEqual(cell["state"], "used")
        self.assertEqual(Decimal(cell["qty"]), Decimal("5"))

    def test_locked_wins_over_inventory(self):
        # 注意编码第 4 段是**层**：要取第 1 层的格口，必须用 A-…-01-…，
        # 写成 A-01-01-02-01 是第 2 层，查 layer=1 自然找不到（本轮踩过）。
        loc = Location.objects.get(code="A-01-01-01-02", library="stacker_a")
        loc.status = "locked"
        loc.save(update_fields=["status"])
        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "layer": 1}).json()
        cell = [c for c in body["cells"] if c["code"] == "A-01-01-01-02"][0]
        self.assertEqual(cell["state"], "locked")

    def test_unregistered_when_no_location_rows(self):
        """四向库没落主数据 → 格子全 unregistered（缺口可见，不是空白）。"""
        body = self.client.get(self.URL, {"library": "multishuttle",
                                          "layer": 1}).json()
        self.assertEqual(body["stats"]["total"], 544)     # 68 × 4 × 2（每层）
        self.assertEqual(body["stats"]["unregistered"], 544)
        self.assertEqual(body["stats"]["used"], 0)

    def test_cell_carries_material_and_source_order(self):
        """格口要带「放了什么 + 哪张单送来的」（2026-10-31 用户要求）。

        为什么必须由这个接口下发、而不是前端点一次再查一次：
        一屏 520~6528 格，逐格再发请求等于把一次加载放大成几百次往返；
        而物料/订单本来就是随格口状态一起查出来的。
        """
        from decimal import Decimal

        from wms.models import Inventory

        loc = Location.objects.get(code="A-01-01-02-01", library="stacker_a")
        Inventory.objects.create(
            location=loc, material_code="P-BX-002", material_name="背心袋",
            batch_no="B7", quantity=Decimal("120"), unit="个",
            ref_type="work_order", ref_no="WO-9", ref_name="背心袋生产工单")

        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "layer": 2}).json()
        cell = [c for c in body["cells"] if c["code"] == "A-01-01-02-01"][0]
        self.assertEqual(cell["state"], "used")
        st = cell["stock"]
        self.assertEqual(st["material_code"], "P-BX-002")
        self.assertEqual(st["material_name"], "背心袋")
        self.assertEqual(st["ref_no"], "WO-9")
        self.assertEqual(st["ref_name"], "背心袋生产工单")
        self.assertEqual(st["unit"], "个")

        # 空格子**不许**背这个字典：四向库 6528 个空格会白白多背 8 个键
        empty = [c for c in body["cells"] if c["state"] == "free"][0]
        self.assertNotIn("stock", empty)

    def test_rejects_bad_params(self):
        self.assertEqual(
            self.client.get(self.URL, {"library": "nope"}).status_code, 400)
        self.assertEqual(
            self.client.get(self.URL, {"library": "stacker_a",
                                       "layer": 99}).status_code, 400)
        self.assertEqual(
            self.client.get(self.URL, {"library": "stacker_a",
                                       "layer": "x"}).status_code, 400)

    def test_requires_login(self):
        self.client.logout()
        r = self.client.get(self.URL, {"library": "stacker_a"})
        self.assertIn(r.status_code, (302, 403))


class AsrsGridAllLayersTests(TestCase):
    """`?all=1` —— 一屏多层块的数据来源（2026-10-31 用户改的口径）。

    盯三件事：
      ① 每个都在、层号连续（少一层 = 界面上凭空少一块，不报错）；
      ② ``all=1`` 里某一层的数据与单独查那一层**逐格相同**（否则两处出口
         各算一遍，早晚漂移）；
      ③ 合计 = 各层之和（统计条的数字错了没人会发现，因为没人去加）。
    """

    URL = "/api/v1/wms/asrs/grid/"

    def setUp(self):
        from common.tests import make_user
        self.client.force_login(make_user("qa_grid_all", superuser=True))
        call_command("seed_asrs_locations", "--apply", verbosity=0)

    def test_all_returns_every_layer(self):
        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "all": 1}).json()
        self.assertEqual([x["layer"] for x in body["layers"]], [1, 2, 3, 4, 5])
        self.assertEqual(len(body["layers"]), 5)
        # A：13 列 × 4 排 × 2 深 = 104 / 层，5 层 = 520
        self.assertEqual([x["stats"]["total"] for x in body["layers"]],
                         [104] * 5)
        self.assertEqual(body["stats"]["total"], 520)

    def test_all_layers_match_single_layer_query(self):
        """同一层，`all=1` 与 `layer=N` 必须**逐格一致**。"""
        all_body = self.client.get(self.URL, {"library": "stacker_a",
                                              "all": 1}).json()
        one_layer = {x["layer"]: x for x in all_body["layers"]}
        for layer_no in (1, 3, 5):
            single = self.client.get(self.URL, {"library": "stacker_a",
                                                "layer": layer_no}).json()
            self.assertEqual(single["cells"], one_layer[layer_no]["cells"],
                             f"第 {layer_no} 层两条出口对不上")
            self.assertEqual(single["stats"], one_layer[layer_no]["stats"])

    def test_all_stats_are_sum_of_layers(self):
        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "all": 1}).json()
        for key in ("total", "free", "used", "locked", "unregistered"):
            self.assertEqual(
                body["stats"][key],
                sum(x["stats"][key] for x in body["layers"]),
                f"合计 {key} 不等于各层之和")

    def test_all_covers_fourway_rows(self):
        """四向库 68×4×2×12 = 6528 全在其中（未建档也要在，缺口必须可见）。"""
        body = self.client.get(self.URL, {"library": "multishuttle",
                                          "all": 1}).json()
        self.assertEqual(len(body["layers"]), 12)
        self.assertEqual(body["stats"]["total"], 6528)
        self.assertEqual(body["stats"]["unregistered"], 6528)

    def test_single_layer_shape_unchanged(self):
        """`all` 是新增参数，单层响应的形状不许变（旧调用方还在用）。"""
        body = self.client.get(self.URL, {"library": "stacker_a",
                                          "layer": 2}).json()
        self.assertEqual(body["layer"], 2)
        self.assertNotIn("all", body)
        self.assertIn("cells", body)
        self.assertEqual(body["layers"], [1, 2, 3, 4, 5])


class AsrsVehiclesTests(TestCase):
    """在途车辆接口：真实优先、没有则模拟且 `sim=true`。

    这组**只测 wms 自己的逻辑**（读 WarehouseTask、按库/层过滤、模拟兜底）。
    设备位置上报属于 wcs，测试在 `wcs/tests_positions.py` ——
    `wms` 不许 import `wcs`（依赖方向守卫 `wcs/tests.py::test_wms_does_not_import_wcs`）。
    """

    def setUp(self):
        from common.tests import make_user
        self.client.force_login(make_user("qa_veh_su", superuser=True))
        call_command("seed_asrs_locations", "--apply", verbosity=0)

    def test_vehicles_fall_back_to_sim_with_flag(self):
        """没有在途任务 → 返回模拟车辆，且 `sim=true`（必须可辨识）。"""
        body = self.client.get("/api/v1/wms/asrs/vehicles/",
                               {"library": "stacker_a", "layer": 1}).json()
        self.assertTrue(body["sim"], "没有真实任务时必须标明是模拟")
        self.assertGreaterEqual(len(body["vehicles"]), 1)
        self.assertEqual(body["vehicles"][0]["source"], "sim")

    def test_vehicles_reject_bad_params(self):
        self.assertEqual(
            self.client.get("/api/v1/wms/asrs/vehicles/",
                            {"library": "nope"}).status_code, 400)
        self.assertEqual(
            self.client.get("/api/v1/wms/asrs/vehicles/",
                            {"library": "stacker_a", "layer": 999}).status_code,
            400)

    def test_all_returns_every_layer(self):
        """`all=1`：每层都在列表里（界面按层取车，缺一层就少一块的车）。"""
        body = self.client.get("/api/v1/wms/asrs/vehicles/",
                               {"library": "stacker_a", "all": 1}).json()
        self.assertEqual([x["layer"] for x in body["layers"]],
                         [1, 2, 3, 4, 5])
        self.assertTrue(body["sim"])

    def test_stacker_crane_only_on_one_layer(self):
        """堆垛机同一时刻只在一层 —— 全库视图里**不能 5 层各画一台车**。

        这是业务事实，不是省事：一台堆垛机沿巷道走、货叉升降到某一层。
        写错的表现是 5 个层块上同时有小车在动，看着像有 5 台设备。
        """
        body = self.client.get("/api/v1/wms/asrs/vehicles/",
                               {"library": "stacker_a", "all": 1}).json()
        moving = [x["layer"] for x in body["layers"] if x["vehicles"]]
        self.assertEqual(moving, [body["active_layer"]],
                         "堆垛机库应当只有当前作业层有车")
        self.assertIn(body["active_layer"], range(1, 6))

    def test_fourway_shuttles_on_every_layer(self):
        """四向穿梭车按层作业 —— 每层都可以有车。"""
        body = self.client.get("/api/v1/wms/asrs/vehicles/",
                               {"library": "multishuttle", "all": 1}).json()
        moving = [x["layer"] for x in body["layers"] if x["vehicles"]]
        self.assertEqual(len(moving), 12)
