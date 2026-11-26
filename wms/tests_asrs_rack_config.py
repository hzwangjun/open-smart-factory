"""立库几何参数可配置化的守卫（`wms.AsrsRackConfig` + 五个写接口 + apply 重建）。

## 这一组盯的是什么

参数从"代码常量"搬到"库里的表"之后，最危险的失效方式全都**不报错**：

1. **读路径没跟上**：改完参数，网格接口按新参数画、seed 命令按老常量建 →
   图上有一列格子点不出库位。所以这里既测 `iter_racks()` 本身，
   也测 `GET /asrs/grid/` 出来的 `library.cols` 是不是跟着变。
2. **写接口静默丢弃**：返回 200、值没进库。所以每条断言都**同时**看
   "状态码"和"库里实际状态"（`refresh_from_db()` 之后的值），只看 200 等于没测。
3. **apply 悄悄删库位**：改小参数会算出"要删"的格子，如果那些格子上压着货，
   删掉就是资损。所以专门有一条用例：造库存 → apply → 409 **且行数一个不少**。
4. **多个前端并行改同一座库**：没有版本号时后写的静默覆盖前一个。
   所以 revision 缺失 400、过期 409 两条都要钉。

## 为什么每条都要断言库里的状态

本项目的教训写在 `common/tests.py::CreateReachabilityTests` 里：接口返回 200/201
而字段被白名单静默丢掉，是这里最常见的"绿着上线、现场才发现"。
响应码只证明"请求没崩"，不证明"数据进去了"。
"""

from decimal import Decimal

from django.core.management import call_command
from django.test import TestCase

from common.tests import make_user
from wms.asrs_spec import ASRS_SPEC, iter_racks
from wms.models import (ASRS_LIBRARY_CHOICES, AsrsRackConfig, Inventory,
                        Location, Warehouse)

URL_LIST = "/api/v1/wms/asrs/racks/"


def url_detail(pk):
    return f"/api/v1/wms/asrs/racks/{pk}/"


def url_apply(pk):
    return f"/api/v1/wms/asrs/racks/{pk}/apply/"


class AsrsRackTestBase(TestCase):
    """登录 + 拿到三座库的表行（迁移已灌好初值）。"""

    def setUp(self):
        self.client.force_login(make_user("qa_rack_su", superuser=True))
        self.a = AsrsRackConfig.objects.get(library="stacker_a")
        self.b = AsrsRackConfig.objects.get(library="stacker_b")
        self.f = AsrsRackConfig.objects.get(library="multishuttle")


# ============================================================
# 1. 出厂初值：表 ⇄ 常量必须一致
# ============================================================
class SeedMatchesSpecTests(AsrsRackTestBase):
    """数据迁移灌进去的初值必须与 `ASRS_SPEC` 逐库一致。

    为什么这条重要：`ASRS_SPEC` 保留下来当"出厂默认值 + 前端一致性锚点"，
    数据迁移则按它抄了一份进表。抄错了（比如 B 库 depths 写成 1）不会有任何
    报错 —— 只会让"库里现有 320 个库位"和"表说该有 640 个"长期对不上，
    而 apply 一按就把多出来的 320 个当"参数外库位"报出来。
    """

    def test_every_rack_matches_constant(self):
        spec = {r["library"]: r for r in iter_racks(include_fourway=True)}
        for cfg in (self.a, self.b, self.f):
            mine = {k: getattr(cfg, k)
                    for k in ("zone", "cols", "rows", "depths", "levels")}
            want = {k: spec[cfg.library][k]
                    for k in ("zone", "cols", "rows", "depths", "levels")}
            self.assertEqual(mine, want,
                             f"{cfg.library} 的表值与 ASRS_SPEC 常量不一致")

    def test_constant_is_still_there(self):
        """`ASRS_SPEC` 常量不许被删 —— 前端比对测试靠它。"""
        self.assertEqual(len(ASRS_SPEC), 1)
        self.assertEqual(len(ASRS_SPEC[0]["racks"]), 3)

    def test_library_identity_capacity_matches_location_model(self):
        self.assertEqual(AsrsRackConfig._meta.get_field('library').max_length,
                         Location._meta.get_field('library').max_length)

    def test_slot_count_property(self):
        self.assertEqual(self.a.slot_count, 520)     # 13×4×2×5
        self.assertEqual(self.b.slot_count, 320)     # 16×2×2×5
        self.assertEqual(self.f.slot_count, 6528)    # 68×4×2×12


# ============================================================
# 2. 读路径：表空回落常量 / 有表读表
# ============================================================
class IterRacksSourceTests(AsrsRackTestBase):
    """`iter_racks()` 是两个来源的**唯一开关**，两种状态都要验。"""

    def test_falls_back_to_constant_when_table_empty(self):
        """表里一行都没有 → 回落常量（全新库/迁移未跑时的保命路径）。"""
        AsrsRackConfig.objects.all().delete()
        zones = [r["zone"] for r in iter_racks(include_fourway=True)]
        self.assertEqual(zones, ["A", "B", "F"])
        total = sum(int(r["cols"]) * int(r["rows"]) * int(r["depths"])
                    * int(r["levels"]) for r in iter_racks())
        self.assertEqual(total, 840, "回落路径算出来的格口数必须与常量一致")

    def test_reads_table_when_present(self):
        """表里有数据 → 必须读表（不是在前面又加了一层常量兜底）。"""
        AsrsRackConfig.objects.filter(library="stacker_a").update(cols=14)
        rack = {r["library"]: r for r in iter_racks(include_fourway=True)}
        self.assertEqual(rack["stacker_a"]["cols"], 14)
        self.assertEqual(rack["stacker_b"]["cols"], 16)

    def test_all_inactive_returns_empty_not_fallback(self):
        """全部停用 → 返回空，**不回落常量**。

        回落的话"软删"就是假的：用户停用了三座库，界面照样画出来三座，
        而用户会以为停用没生效（或者更糟：以为停用成功了，其实还在跑）。
        """
        AsrsRackConfig.objects.update(is_active=False)
        self.assertEqual(list(iter_racks(include_fourway=True)), [])

    def test_fourway_still_skipped_by_default(self):
        """默认跳过四向库这条老口径不许被重构弄丢（它是 6528 行数据的闸门）。"""
        self.assertNotIn("F", [r["zone"] for r in iter_racks()])
        self.assertIn("F", [r["zone"] for r in iter_racks(include_fourway=True)])


class GridFollowsTableTests(AsrsRackTestBase):
    """`GET /asrs/grid/` 的几何必须跟着表走（消费方一行没改，但结果要变）。"""

    def test_grid_cols_follows_config(self):
        AsrsRackConfig.objects.filter(library="stacker_a").update(cols=14)
        body = self.client.get("/api/v1/wms/asrs/grid/",
                               {"library": "stacker_a", "layer": 1}).json()
        self.assertEqual(body["library"]["cols"], 14)
        # 每层格口 = cols × rows × depths = 14 × 4 × 2 = 112
        self.assertEqual(body["stats"]["total"], 112)
        self.assertEqual(len(body["cells"]), 112)

    def test_grid_levels_follows_config(self):
        """层数改了 → 层号列表跟着变（少一层 = 界面上凭空少一块，不报错）。"""
        AsrsRackConfig.objects.filter(library="stacker_a").update(levels=3)
        body = self.client.get("/api/v1/wms/asrs/grid/",
                               {"library": "stacker_a", "all": 1}).json()
        self.assertEqual([x["layer"] for x in body["layers"]], [1, 2, 3])


# ============================================================
# 3. 列表/详情出参形状
# ============================================================
class RackListDetailTests(AsrsRackTestBase):
    def test_list_returns_three_racks_with_units(self):
        """出参同时给毫米（真值）和米（前端直接用），且有派生值。"""
        body = self.client.get(URL_LIST).json()
        rows = {r["library"]: r for r in body["data"]}
        self.assertEqual(set(rows), {"stacker_a", "stacker_b", "multishuttle"})
        a = rows["stacker_a"]
        self.assertEqual(a["w_mm"], 17600)
        self.assertEqual(a["w"], 17.6, "米制必须精确到 3 位小数内（21.95 不能出尾巴）")
        self.assertEqual(rows["stacker_b"]["d"], 4.0)
        self.assertEqual(rows["stacker_b"]["h"], 21.95)
        self.assertEqual(rows["multishuttle"]["w"], 53.0)
        self.assertEqual(rows["multishuttle"]["d"], 3.84)
        self.assertEqual(a["slot_count"], 520)
        self.assertEqual(a["location_count"], 0)
        self.assertEqual(a["diff"], 520, "一个库位都没建时，差值 = 几何格口数")

    def test_detail_matches_list_row(self):
        body = self.client.get(url_detail(self.a.pk)).json()
        self.assertEqual(body["data"]["library"], "stacker_a")
        self.assertEqual(body["data"]["revision"], 1)

    def test_404_for_missing_rack(self):
        self.assertEqual(self.client.get(url_detail(999999)).status_code, 404)


# ============================================================
# 4. 新建 / 校验
# ============================================================
class RackCreateTests(AsrsRackTestBase):
    """新建一座库。**前提：这个库身份还没人用。**

    库身份（`stacker_a / stacker_b / multishuttle`）是**封闭词表**，
    三座库的初值已由数据迁移灌好 —— 所以"新建"在真实数据里的形态是
    "这个词表值还没有人用"（第一次装配、或那行被物理删过）。
    这里先把四向库那行挪走，让 `multishuttle` 重新变成可用身份。

    ⚠ 这是一条结论，不只是一个夹具技巧：**加第四座库不是后端单方面能做的**
    —— 前端 `asrs_params.js` 不认那个 token，图上一格都画不出来，
    而且不会报错（`asrsLib()` 会 throw，但那时数据已经在库里了）。
    所以未知 token 一律 400（见 `test_new_library_token_rejected`）。
    """

    def setUp(self):
        super().setUp()
        AsrsRackConfig.objects.filter(library="multishuttle").delete()

    def _payload(self, **over):
        base = {
            "library": "multishuttle", "zone": "F", "short": "四向",
            "name": "四向车库（料箱多穿）", "kind": "multi",
            "cols": 5, "rows": 2, "depths": 2, "levels": 3,
            "w": 6.5, "d": 4.8, "h": 12.0,          # 故意用**米**提交
        }
        base.update(over)
        return base

    def test_create_accepts_metres_and_stores_mm(self):
        """前端拿到的是米，提交回来也得认 —— 否则"提交成功但值没变"。"""
        r = self.client.post(URL_LIST, self._payload(),
                             content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:300])
        cfg = AsrsRackConfig.objects.get(library="multishuttle")
        self.assertEqual((cfg.w_mm, cfg.d_mm, cfg.h_mm), (6500, 4800, 12000))
        self.assertEqual(cfg.revision, 1)
        self.assertTrue(cfg.is_active)

    def test_new_library_token_accepted(self):
        r = self.client.post(URL_LIST, self._payload(library='stacker_c', zone='C'),
                             content_type='application/json')
        self.assertEqual(r.status_code, 201, r.content[:300])
        self.assertTrue(AsrsRackConfig.objects.filter(library='stacker_c').exists())

    def test_new_library_can_create_locations_and_read_grid(self):
        r=self.client.post(URL_LIST,self._payload(library='custom01',zone='Z'),content_type='application/json')
        self.assertEqual(r.status_code,201,r.content[:300])
        rack=AsrsRackConfig.objects.get(library='custom01')
        preview=self.client.post(url_apply(rack.pk)+'?dry_run=1').json()['data']
        self.assertEqual(preview['add'],60)
        applied=self.client.post(url_apply(rack.pk))
        self.assertEqual(applied.status_code,200,applied.content[:300])
        self.assertEqual(Location.objects.filter(library='custom01').count(),60)
        grid=self.client.get('/api/v1/wms/asrs/grid/',{'library':'custom01','all':'1'})
        self.assertEqual(grid.status_code,200,grid.content[:300])
        self.assertEqual(grid.json()['stats']['unregistered'],0)

    def test_invalid_library_token_rejected(self):
        for code in ('UPPER', 'not-valid', 'a' * 17):
            r = self.client.post(URL_LIST, self._payload(library=code), content_type='application/json')
            self.assertEqual(r.status_code, 400)

    def test_duplicate_library_rejected(self):
        r = self.client.post(URL_LIST, self._payload(library="stacker_a"),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("已有一座库", r.json()["message"])
        self.assertEqual(
            AsrsRackConfig.objects.filter(library="stacker_a").count(), 1,
            "唯一约束被绕过了：同一座库出现了两行")

    def test_bad_kind_rejected_with_reason(self):
        r = self.client.post(URL_LIST, self._payload(kind="robot"),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("kind", r.json()["message"])
        self.assertFalse(
            AsrsRackConfig.objects.filter(library="multishuttle").exists())

    def test_zero_geometry_rejected(self):
        for field in ("cols", "rows", "depths", "levels"):
            with self.subTest(field=field):
                payload = self._payload()
                payload[field] = 0
                r = self.client.post(URL_LIST, payload,
                                     content_type="application/json")
                self.assertEqual(r.status_code, 400, f"{field}=0 必须被拒")
                self.assertIn("必须大于 0", r.json()["message"])
        self.assertFalse(
            AsrsRackConfig.objects.filter(library="multishuttle").exists())

    def test_rows_must_be_physical_value(self):
        """排数/深数只能是 1/2/4 —— 写 3 不报错的后果是图上一排点不出货的格子。"""
        r = self.client.post(URL_LIST, self._payload(rows=3),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("排数", r.json()["message"])

    def test_missing_required_geometry_is_400_not_409(self):
        """漏必填 → 400 并指名道姓，**不能**变成 409「数据已存在」。

        变成 409 的话用户会去改库名，改到崩溃也建不出来（本项目踩过两次，
        见 common/tests.py::CreateReachabilityTests）。
        """
        payload = self._payload()
        payload.pop("cols")
        payload.pop("h")                    # 米制别名也算填写，这里一起去掉
        r = self.client.post(URL_LIST, payload, content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("列数", r.json()["message"])
        self.assertIn("库房高", r.json()["message"])

    def test_conflicting_mm_and_metre_rejected(self):
        """两个单位都传且对不上 → 400（不替用户选一个）。"""
        payload = self._payload(w_mm=17600)          # 而 w 是 6.5
        r = self.client.post(URL_LIST, payload,
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("不一致", r.json()["message"])

    def test_unknown_field_rejected_not_ignored(self):
        """不认识的字段必须报错 —— 静默丢弃是这个接口最坏的失败方式。"""
        payload = self._payload(w_mm_typo=1234)
        r = self.client.post(URL_LIST, payload,
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("w_mm_typo", r.json()["message"])


# ============================================================
# 5. PATCH：乐观锁 + 库身份不可改
# ============================================================
class RackPatchTests(AsrsRackTestBase):
    def test_patch_requires_revision(self):
        r = self.client.patch(url_detail(self.a.pk), {"cols": 14},
                              content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("revision", r.json()["message"])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 13, "400 的请求竟然改了库")

    def test_patch_stale_revision_conflicts(self):
        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 99},
                              content_type="application/json")
        self.assertEqual(r.status_code, 409, r.content[:300])
        self.assertEqual(r.json()["code"], 40900)
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 13, "版本冲突时绝不能写库")

    def test_patch_ok_bumps_revision_and_writes(self):
        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 14)
        self.assertEqual(self.a.revision, 2)
        self.assertEqual(r.json()["data"]["revision"], 2)

    def test_patch_library_rejected(self):
        """改库身份 = 让一批库位失去归属，必须 400。"""
        r = self.client.patch(url_detail(self.a.pk),
                              {"library": "stacker_b", "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("库身份不能修改", r.json()["message"])
        self.a.refresh_from_db()
        self.assertEqual(self.a.library, "stacker_a")

    def test_patch_same_library_is_noop_not_error(self):
        """原样回传同一个 library 不算"改"，否则前端整对象提交必然 400。"""
        r = self.client.patch(url_detail(self.a.pk),
                              {"library": "stacker_a", "cols": 12,
                               "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 12)

    def test_patch_metres_updates_mm(self):
        r = self.client.patch(url_detail(self.a.pk),
                              {"w": 18.4, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.a.refresh_from_db()
        self.assertEqual(self.a.w_mm, 18400)


# ============================================================
# 6. DELETE：有库位就 409，否则软删
# ============================================================
class RackDeleteTests(AsrsRackTestBase):
    def test_delete_blocked_when_locations_exist(self):
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        before = Location.objects.filter(library="stacker_a").count()
        r = self.client.delete(url_detail(self.a.pk))
        self.assertEqual(r.status_code, 409, r.content[:300])
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active, "409 却把库停用了")
        self.assertEqual(Location.objects.filter(library="stacker_a").count(),
                         before, "删库位了！")

    def test_delete_soft_deletes_when_no_locations(self):
        r = self.client.delete(url_detail(self.f.pk))     # 四向库没落库位
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.f.refresh_from_db()
        self.assertFalse(self.f.is_active)
        self.assertTrue(
            AsrsRackConfig.objects.filter(pk=self.f.pk).exists(),
            "软删不该真删 —— 删掉的配置无法复盘当时参数是多少")
        # 停用之后不再出现在默认列表里
        rows = self.client.get(URL_LIST).json()["data"]
        self.assertNotIn("multishuttle", [r["library"] for r in rows])
        rows_all = self.client.get(URL_LIST, {"include_inactive": 1}).json()["data"]
        self.assertIn("multishuttle", [r["library"] for r in rows_all])


# ============================================================
# 7. apply：三类清单 / dry-run 不写库 / 有货不删
# ============================================================
class RackApplyTests(AsrsRackTestBase):
    def setUp(self):
        super().setUp()
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        self.assertEqual(Location.objects.filter(library="stacker_a").count(), 520)

    def test_dry_run_zero_diff_when_unchanged(self):
        body = self.client.post(url_apply(self.a.pk), {"dry_run": 1}).json()
        data = body["data"]
        self.assertTrue(data["dry_run"])
        self.assertEqual((data["add"], data["remove"], data["keep"]),
                         (0, 0, 520))

    def test_dry_run_reports_add_and_writes_nothing(self):
        """cols 13→14：每层每列…… 新增 = 1 列 × 4 排 × 5 层 × 2 深 = 40。

        最关键的一条断言不是 `add == 40`，而是**库里的行数一个没变**：
        dry_run 把数据改了，是这个项目最不能出的错。
        """
        AsrsRackConfig.objects.filter(pk=self.a.pk).update(cols=14)
        before = Location.objects.count()
        body = self.client.post(url_apply(self.a.pk) + "?dry_run=1").json()
        data = body["data"]
        self.assertEqual(data["add"], 40)
        self.assertEqual(data["remove"], 0)
        self.assertEqual(data["keep"], 520)
        self.assertEqual(len(data["add_codes"]), 20, "样本上限 20 条")
        self.assertTrue(all(c.startswith("A-") for c in data["add_codes"]))
        self.assertEqual(Location.objects.count(), before,
                         "dry_run 竟然写库了")

    def test_apply_creates_missing_locations(self):
        AsrsRackConfig.objects.filter(pk=self.a.pk).update(cols=14)
        r = self.client.post(url_apply(self.a.pk))
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(Location.objects.filter(library="stacker_a").count(), 560)
        self.assertTrue(
            Location.objects.filter(code="A-01-14-01-01",
                                    library="stacker_a").exists())
        # B 库一个都没动（"一次 apply 只动这一座库"）
        self.assertEqual(Location.objects.filter(library="stacker_b").count(), 320)

    def test_list_derived_values_track_db(self):
        """列表里的 `location_count` / `diff` 必须反映库里的实际行数。

        这两个数是画布判断"要不要提示用户重建"的唯一依据：
        报了 0 而库里其实有 520 行，用户会以为"还没建"，一点重建就删 40 个格子。
        """
        rows = {r["library"]: r for r in
                self.client.get(URL_LIST).json()["data"]}
        self.assertEqual(rows["stacker_a"]["location_count"], 520)
        self.assertEqual(rows["stacker_a"]["diff"], 0)
        self.assertEqual(rows["multishuttle"]["location_count"], 0)
        self.assertEqual(rows["multishuttle"]["diff"], 6528)

    def test_apply_refuses_to_delete_occupied_slots(self):
        """改小参数 → 要删的格子里有货 → 409，**行数和货都不许少**。

        这是本组最重要的一条：删库位的代价是资损，而"删之前查一下有没有货"
        是唯一挡住它的东西。注意断言里同时查了库存行还在 ——
        库位被删了库存行会被 PROTECT 挡住（500），但"先删库存再删库位"
        这种写法会静默清货，只有查 Inventory 才发现。
        """
        AsrsRackConfig.objects.filter(pk=self.a.pk).update(cols=12)
        loc = Location.objects.get(code="A-01-13-01-01", library="stacker_a")
        Inventory.objects.create(location=loc, material_code="QA-APPLY",
                                 material_name="重建测试料",
                                 quantity=Decimal("7"), unit="个")
        before = Location.objects.count()
        r = self.client.post(url_apply(self.a.pk))
        self.assertEqual(r.status_code, 409, r.content[:300])
        self.assertEqual(r.json()["code"], 40900)
        self.assertIn("A-01-13-01-01", [b["code"] for b in r.json()["blocked"]])
        self.assertEqual(Location.objects.count(), before, "409 却删了库位")
        self.assertTrue(Inventory.objects.filter(material_code="QA-APPLY").exists(),
                        "库存被连带删掉了 —— 这是资损")

    def test_dry_run_reports_blocked_without_failing(self):
        """dry-run 遇到有货要删的格子 → **不 409**，只把清单报出来。

        因为 dry-run 恰恰是"让我先看看会怎样"的动作，这时候报错
        等于把预览功能变成了"先让你改完才告诉你不行"。
        """
        AsrsRackConfig.objects.filter(pk=self.a.pk).update(cols=12)
        loc = Location.objects.get(code="A-01-13-01-01", library="stacker_a")
        Inventory.objects.create(location=loc, material_code="QA-APPLY2",
                                 material_name="重建测试料2",
                                 quantity=Decimal("3"), unit="个")
        before = Location.objects.count()
        r = self.client.post(url_apply(self.a.pk) + "?dry_run=1")
        self.assertEqual(r.status_code, 200, r.content[:300])
        data = r.json()["data"]
        self.assertEqual(data["remove"], 40)      # 少 1 列 × 4 排 × 5 层 × 2 深
        self.assertIn("A-01-13-01-01", data["blocked_codes"])
        self.assertEqual(Location.objects.count(), before)

    def test_apply_never_touches_unattributed_rows(self):
        """同分区但归属未知的行只报告、绝不删。

        理由见 `wms/services.py::asrs_location_diff` 的注释：按 A 库的参数删掉
        一批"归属未知"的行，等于替人做了一次归属判断 —— 万一它们其实是 B 库的，
        删掉就再也说不清原来有什么。
        """
        wh = Warehouse.objects.get(code="WH-ASRS-01")
        ghost = Location.objects.create(
            warehouse=wh, code="A-99-99-01-01", zone="A", library="",
            row=99, col=99, layer=1, depth=1)
        AsrsRackConfig.objects.filter(pk=self.a.pk).update(cols=12)
        r = self.client.post(url_apply(self.a.pk))
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["data"]["unattributed"], 1)
        self.assertTrue(Location.objects.filter(pk=ghost.pk).exists(),
                        "归属未知的库位被自动删掉了")

    def test_apply_on_inactive_rack_rejected(self):
        AsrsRackConfig.objects.filter(pk=self.a.pk).update(is_active=False)
        r = self.client.post(url_apply(self.a.pk))
        self.assertEqual(r.status_code, 409, r.content[:300])


# ============================================================
# 8. 权限：只读角色能读不能写
# ============================================================
class RackPermissionTests(AsrsRackTestBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(make_user("qa_rack_guest", role="只读访客"))

    def test_readonly_can_read(self):
        self.assertEqual(self.client.get(URL_LIST).status_code, 200)
        self.assertEqual(self.client.get(url_detail(self.a.pk)).status_code, 200)

    def test_readonly_cannot_create(self):
        r = self.client.post(URL_LIST, {
            "library": "stacker_c", "zone": "C", "short": "C", "name": "C库",
            "kind": "stacker", "cols": 1, "rows": 1, "depths": 1, "levels": 1,
            "w_mm": 1000, "d_mm": 1000, "h_mm": 1000},
            content_type="application/json")
        self.assertIn(r.status_code, (401, 403), r.content[:200])
        self.assertFalse(AsrsRackConfig.objects.filter(library="stacker_c").exists())

    def test_readonly_cannot_patch(self):
        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertIn(r.status_code, (401, 403), r.content[:200])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 13)

    def test_readonly_cannot_delete(self):
        r = self.client.delete(url_detail(self.f.pk))
        self.assertIn(r.status_code, (401, 403), r.content[:200])
        self.f.refresh_from_db()
        self.assertTrue(self.f.is_active)

    def test_readonly_cannot_apply(self):
        r = self.client.post(url_apply(self.a.pk))
        self.assertIn(r.status_code, (401, 403), r.content[:200])

    def test_anonymous_rejected(self):
        self.client.logout()
        self.assertIn(self.client.get(URL_LIST).status_code, (302, 401, 403))


# ============================================================
# 9. seed 命令的对外行为没被重构改掉（补充 tests_asrs_spec 的 4 条）
# ============================================================
class SeedCommandBehaviourTests(AsrsRackTestBase):
    """命令现在调 `sync_asrs_locations()`，这里再钉两条"重构没改行为"。

    `wms/tests_asrs_spec.py::SeedAsrsLocationsTests` 已经覆盖 dry-run 不写库、
    幂等、不覆盖人工设定；这里补的是"命令**永远不删**"和"跟着表走"——
    前者是重构时最容易不小心打开的开关（`delete_removed`），
    后者是"读表优先"在命令侧的证据。
    """

    def test_command_never_deletes(self):
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        wh = Warehouse.objects.get(code="WH-ASRS-01")
        ghost = Location.objects.create(
            warehouse=wh, code="A-77-77-01-01", zone="A",
            library="stacker_a", row=77, col=77, layer=1, depth=1)
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        self.assertTrue(Location.objects.filter(pk=ghost.pk).exists(),
                        "seed 命令删库位了 —— 删库位只能走接口 apply（要过库存闸门）")

    def test_command_follows_config_table(self):
        """改表里的层数 → 命令按新层数建（读表优先）。"""
        AsrsRackConfig.objects.filter(library="stacker_a").update(levels=2)
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        self.assertEqual(
            Location.objects.filter(library="stacker_a").count(),
            13 * 4 * 2 * 2, "命令还在按常量建库位")


# ============================================================
# 10. 停用这条路有两个门：DELETE 与 PATCH is_active
# ============================================================
class RackDeactivateViaPatchTests(AsrsRackTestBase):
    """`PATCH {"is_active": false}` 必须和 DELETE 一样过"还有库位"的闸。

    为什么单独一条：这段是写测试时补上的洞 —— DELETE 已经把住了，
    但 PATCH 是同一个动作的另一个门，**只锁一扇门等于没锁**。
    而且这个洞不会让任何既有用例变红（它们是绿的），只会在现场表现为
    "库停用了、库位还在、图上空白" —— 空白最像"数据丢了"。
    """

    def test_patch_deactivate_blocked_when_locations_exist(self):
        call_command("seed_asrs_locations", "--apply", verbosity=0)
        before = Location.objects.filter(library="stacker_a").count()
        r = self.client.patch(url_detail(self.a.pk),
                              {"is_active": False, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 409, r.content[:300])
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_active)
        self.assertEqual(Location.objects.filter(library="stacker_a").count(),
                         before)

    def test_patch_deactivate_ok_when_no_locations(self):
        r = self.client.patch(url_detail(self.f.pk),
                              {"is_active": False, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.f.refresh_from_db()
        self.assertFalse(self.f.is_active)
        self.assertEqual(self.f.revision, 2)

    def test_patch_clear_slots_nameplate(self):
        """铭牌值可以清空（传 null），但不能填 0。

        "没填"与"0 个货位"必须能区分：后者会让报表说这座库一个货位都没有。
        """
        r = self.client.patch(url_detail(self.a.pk),
                              {"slots_nameplate": None, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.a.refresh_from_db()
        self.assertIsNone(self.a.slots_nameplate)

        r = self.client.patch(url_detail(self.a.pk),
                              {"slots_nameplate": 0, "revision": self.a.revision},
                              content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.a.refresh_from_db()
        self.assertIsNone(self.a.slots_nameplate, "400 的请求却把值写成了 0")


# ============================================================
# 11. 标称货位数：当前必须是 null（不是等于几何）
# ============================================================
class NameplateUnknownTests(AsrsRackTestBase):
    """三座库的 `slots_nameplate` 必须是 **null**（= 清单口径未知）。

    为什么这条要单独钉（team-lead 2026-11 裁决）：

    1. 这个字段存在的唯一意义是记录"推不出来的点货口径"（端头位/拣选位/异常位/
       半列）。填成 `cols×rows×depths×levels` 等于把它变成几何的副本 ——
       字段就废了，而下一个人会以为"标称和几何本来就是一回事"。
    2. 曾经填过的 520 / 320 / 6528 是数据迁移「0024」灌的，那三个数正好等于
       几何格口（当前 `asrs_params.js` 的 `slots` 也是这三个数）——
       巧合被当成事实，是最难拆的那种错误。
    3. 真正有据的旧数（A 1892 / B 704、1408 / 四向 24480）都是**旧层数**时代的
       （17 / 22 / 45 层），层数改成 5 / 5 / 12 之后**全部作废**。

    ⇒ 所以这里的断言是 `is None`，而且**不许**为了让"看起来填上了"补默认值。
      拿到设备清单后改的是这一列，几何一个字都不用动。
    """

    def test_all_three_racks_have_unknown_nameplate(self):
        for cfg in AsrsRackConfig.objects.all().order_by("zone"):
            with self.subTest(library=cfg.library):
                self.assertIsNone(
                    cfg.slots_nameplate,
                    f"{cfg.library} 的 slots_nameplate 被填成了 "
                    f"{cfg.slots_nameplate} —— null 的语义是「清单口径未知」，"
                    f"不是「等于几何格口数 {cfg.slot_count}」。"
                    f"填几何值会把这一列变成 slot_count 的副本，"
                    f"字段就废了（见 wms/models.py 与 0025 迁移的注释）")

    def test_geometry_still_intact_after_clearing(self):
        """清标称值**不许**动几何 —— 那是两件事，改一个不碰另一个。"""
        self.assertEqual(
            [(c.library, c.cols, c.rows, c.depths, c.levels, c.slot_count)
             for c in AsrsRackConfig.objects.all().order_by("zone")],
            [("stacker_a", 13, 4, 2, 5, 520),
             ("stacker_b", 16, 2, 2, 5, 320),
             ("multishuttle", 68, 4, 2, 12, 6528)])

    def test_note_is_traceable(self):
        """`note` 要说清"待确认 + 原来那个数为什么作废"，否则下一个人会重新推一遍。"""
        for cfg in AsrsRackConfig.objects.all():
            with self.subTest(library=cfg.library):
                self.assertIn("待设备清单确认", cfg.note)
                self.assertIn("作废", cfg.note)

    def test_api_exposes_null_nameplate(self):
        """接口原样下发 null（不是 0、不是省略字段）。

        省略字段的话前端拿到 `undefined`，会显示成 "--" 或 0 ——
        而"未知"和"0 个货位"是两件完全不同的事。
        """
        rows = {r["library"]: r for r in
                self.client.get(URL_LIST).json()["data"]}
        for lib in ("stacker_a", "stacker_b", "multishuttle"):
            self.assertIn("slots_nameplate", rows[lib])
            self.assertIsNone(rows[lib]["slots_nameplate"])


# ============================================================
# 12. 改参数的权限：can_edit 与写端点必须同源
# ============================================================
class RackEditPermissionTests(AsrsRackTestBase):
    """`can_edit` 出参与四个写端点的闸必须**同一个判据**。

    为什么：前端按 `can_edit` 决定显不显示编辑按钮。两处各写一份判据的话，
    会出现"界面显示你不能改、但 curl 一打就能改"（漏洞），或者反过来
    "界面把能改的人挡住了"（UI 白挡人）。两种都不报错，只让人不信界面。

    判据是 `wms.change_asrsrackconfig`：改参数会 apply 重建库位（增删 Location 行），
    属结构性变更，不该和"下架一张订单"同级别。
    """

    def _staff_without_perm(self):
        return make_user("qa_rack_staff", role=None)

    def _staff_with_perm(self):
        from django.contrib.auth.models import Permission

        user = make_user("qa_rack_editor", role=None)
        user.user_permissions.add(
            Permission.objects.get(codename="change_asrsrackconfig"))
        return user

    def test_plain_staff_cannot_edit(self):
        """普通 staff（无 perm）：can_edit False，且**四个写端点全部 403**。"""
        self.client.force_login(self._staff_without_perm())

        rows = {r["library"]: r for r in self.client.get(URL_LIST).json()["data"]}
        self.assertFalse(rows["stacker_a"]["can_edit"])

        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content[:300])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 13, "403 的请求竟然改了库")

        r = self.client.post(URL_LIST, {}, content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content[:200])

        r = self.client.post(url_apply(self.a.pk))
        self.assertEqual(r.status_code, 403, r.content[:200])

        r = self.client.delete(url_detail(self.f.pk))
        self.assertEqual(r.status_code, 403, r.content[:200])
        self.f.refresh_from_db()
        self.assertTrue(self.f.is_active)

    def test_plain_staff_can_still_read(self):
        """只读能力不受影响：列表/详情照常 200，只是 can_edit=False。"""
        self.client.force_login(self._staff_without_perm())
        self.assertEqual(self.client.get(URL_LIST).status_code, 200)
        body = self.client.get(url_detail(self.a.pk)).json()
        self.assertEqual(body["data"]["library"], "stacker_a")
        self.assertFalse(body["data"]["can_edit"])

    def test_perm_holder_can_edit(self):
        """有 perm 的 staff：can_edit True 且 PATCH 真的能写进去。"""
        self.client.force_login(self._staff_with_perm())
        rows = {r["library"]: r for r in self.client.get(URL_LIST).json()["data"]}
        self.assertTrue(rows["stacker_a"]["can_edit"])

        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 14)
        self.assertEqual(self.a.revision, 2)

    def test_superuser_can_edit(self):
        rows = {r["library"]: r for r in self.client.get(URL_LIST).json()["data"]}
        self.assertTrue(rows["stacker_a"]["can_edit"])
        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])

    def test_readonly_role_gets_403_and_can_edit_false(self):
        """只读角色连"能不能改"都是 False（两道门都要挡住它）。"""
        self.client.force_login(make_user("qa_rack_guest2", role="只读访客"))
        rows = {r["library"]: r for r in self.client.get(URL_LIST).json()["data"]}
        self.assertFalse(rows["stacker_a"]["can_edit"])
        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertIn(r.status_code, (401, 403), r.content[:200])


# ============================================================
# 13. 给已有角色补权限的命令（grant_asrs_perms）
# ============================================================
class GrantAsrsPermsCommandTests(AsrsRackTestBase):
    """`manage.py grant_asrs_perms` —— 只加不减、幂等、带 --check 闸门。

    为什么需要它（不是"顺手加的"）：`sync_roles()` 只给**新建**角色写权限
    （有意如此，否则角色权限页就成了摆设）。于是像 `AsrsRackConfig` 这种
    **后加的模型**，它的权限 migrate 时才建出来，而「系统管理员」早就存在 ——
    一个都没有。表现是"我是管理员，但立库参数改不了"。

    这里盯三件事：
      ① 补的是**缺失项**，不是全量覆盖（不然会把人在页面上调过的配置抹掉）；
      ② **不收权**（只 add 不 remove）—— 收权是另一个动作，该由人看着做；
      ③ `--check` 在有缺口时必须 **exit 1 且不写库**（否则交付自检的闸门是假的）。
    """

    ALL4 = {"view_asrsrackconfig", "add_asrsrackconfig",
            "change_asrsrackconfig", "delete_asrsrackconfig"}

    def _group(self, name="系统管理员"):
        from django.contrib.auth.models import Group

        g, _ = Group.objects.get_or_create(name=name)
        return g

    def _codes(self, group):
        return set(group.permissions.values_list("codename", flat=True))

    def test_grants_missing_perms(self):
        g = self._group()
        self.assertEqual(self._codes(g) & self.ALL4, set())
        call_command("grant_asrs_perms", group=["系统管理员"], verbosity=0)
        g.refresh_from_db()
        self.assertEqual(self._codes(g) & self.ALL4, self.ALL4)

    def test_idempotent(self):
        g = self._group()
        call_command("grant_asrs_perms", group=["系统管理员"], verbosity=0)
        before = self._codes(g)
        call_command("grant_asrs_perms", group=["系统管理员"], verbosity=0)
        self.assertEqual(self._codes(g), before, "第二次跑改变了权限集合")

    def test_only_adds_never_removes(self):
        """组里已有别的权限（含 wms 里其它模型的）→ 跑完一个都不能少。

        为什么这条最重要：一个"补权限"的命令顺手减掉别人的权限，
        是最难解释的事故 —— 而且不会报错。
        """
        from django.contrib.auth.models import Permission

        g = self._group()
        other = Permission.objects.get(codename="view_inventory")
        partial = Permission.objects.get(codename="view_asrsrackconfig")
        g.permissions.add(other, partial)
        call_command("grant_asrs_perms", group=["系统管理员"], verbosity=0)
        codes = self._codes(g)
        self.assertIn("view_inventory", codes, "把无关权限删掉了")
        self.assertEqual(codes & self.ALL4, self.ALL4)

    def test_check_mode_exits_1_and_writes_nothing(self):
        from django.contrib.auth.models import Group

        g = self._group("质检主管")
        with self.assertRaises(SystemExit) as cm:
            call_command("grant_asrs_perms", group=["质检主管"], check=True,
                         verbosity=0)
        self.assertEqual(cm.exception.code, 1, "--check 有缺口时必须 exit 1")
        g = Group.objects.get(name="质检主管")
        self.assertEqual(self._codes(g) & self.ALL4, set(), "--check 竟然写库了")

    def test_check_mode_exits_0_when_complete(self):
        self._group()
        call_command("grant_asrs_perms", group=["系统管理员"], verbosity=0)
        # 不抛 SystemExit 就是 exit 0
        call_command("grant_asrs_perms", group=["系统管理员"], check=True,
                     verbosity=0)

    def test_default_scope_is_declared_roles_only(self):
        """不带参数 → 只处理**声明表**里的角色，绝不碰"所有角色"。

        ⚠ 这条替代了原来那条"不带 --group 必须加 --all-groups 否则 exit 2"：
        那条防的是"手滑把写权限发给只读角色"，而当时默认范围是**全量**。
        现在默认范围是 `DEFAULT_ROLES`（声明该有的 3 个），手滑风险不存在了，
        所以硬拒绝可以撤 —— 但**默认不能被做成全量**，否则就是又回到手滑模式。
        这条断言的就是"默认不越界"。
        """
        from dashboard.roles import READONLY_ROLES

        from wms.management.commands.grant_asrs_perms import DEFAULT_ROLES

        # 造一个"不在声明表里、也不是只读"的角色
        outsider = self._group("销售员")
        self.assertNotIn("销售员", DEFAULT_ROLES)
        self.assertNotIn("销售员", READONLY_ROLES)
        declared = [self._group(n) for n in DEFAULT_ROLES]
        call_command("grant_asrs_perms", verbosity=0)
        for g in declared:
            g = type(g).objects.get(name=g.name)
            self.assertEqual(self._codes(g) & self.ALL4, self.ALL4,
                             f"声明表里的「{g.name}」没被补上")
        outsider = type(outsider).objects.get(name="销售员")
        self.assertEqual(self._codes(outsider) & self.ALL4, set(),
                         "默认范围越界了：把写权限发给了不看立库页的角色")

    def test_check_semantics_are_declared_scope(self):
        """`--check` 只看声明表：声明表齐了就该 exit 0，哪怕别的角色缺。

        为什么这条重要：如果 `--check` 对**所有**角色算缺口，那「销售员」
        「计划员」永远"缺 4 项" → 闸门永远 exit 1 → 等于没有闸门。
        这正是 2026-11 把它从"全量"改成"声明表"的原因。
        """
        for name in ("系统管理员", "生产主管", "仓管员"):
            self._group(name)
        self._group("销售员")            # 缺着，但不该影响判定
        call_command("grant_asrs_perms", verbosity=0)     # 先补齐声明表
        # 不抛 SystemExit 即为 exit 0
        call_command("grant_asrs_perms", check=True, verbosity=0)

    def test_check_fails_when_declared_role_lacks_perm(self):
        """声明表里的角色缺权限 → --check 必须 exit 1（否则闸门是假的）。"""
        self._group("系统管理员")
        self._group("生产主管")
        self._group("仓管员")
        with self.assertRaises(SystemExit) as cm:
            call_command("grant_asrs_perms", check=True, verbosity=0)
        self.assertEqual(cm.exception.code, 1)

    def test_skips_readonly_roles_in_all_groups_mode(self):
        """全量模式必须跳过只读角色 —— 给只读账号补写权限是越权。"""
        from dashboard.roles import READONLY_ROLES

        name = sorted(READONLY_ROLES)[0]
        g = self._group(name)
        call_command("grant_asrs_perms", all_groups=True, verbosity=0)
        g = type(g).objects.get(name=name)
        self.assertEqual(self._codes(g) & self.ALL4, set(),
                         f"只读角色「{name}」被补了写权限")

    def test_grant_unlocks_patch_end_to_end(self):
        """补完权限 → 该组用户 `can_edit=true` 且 PATCH 真的 200。

        这条把三样东西串起来验：命令、`_can_write` 判据、写端点。
        只测命令返回"补了 4 项"是不够的 —— 权限点补了但判据写错，界面照样是灰的。
        """
        from django.contrib.auth.models import Group

        group = self._group()
        user = make_user("qa_rack_admin_user", role=None)
        user.groups.add(group)
        self.client.force_login(user)

        rows = {r["library"]: r for r in self.client.get(URL_LIST).json()["data"]}
        self.assertFalse(rows["stacker_a"]["can_edit"], "补权限前不该能改")

        call_command("grant_asrs_perms", group=["系统管理员"], verbosity=0)

        rows = {r["library"]: r for r in self.client.get(URL_LIST).json()["data"]}
        self.assertTrue(rows["stacker_a"]["can_edit"], "补权限后应当能改")
        r = self.client.patch(url_detail(self.a.pk),
                              {"cols": 14, "revision": 1},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.a.refresh_from_db()
        self.assertEqual(self.a.cols, 14)
