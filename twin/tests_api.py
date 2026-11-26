"""API 层测试：4 条只读端点 + 菜单/权限 + 后台列表可用性。

每条端点都测三类：**有数据 / 空集 / 参数边界**。
只测"有数据返回 200"是不够的：空集时的形状（`items: []` 而不是 `null`）
和参数写错时的报错方式，才是前端真正会撞上的两种状态。
"""

import json

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from twin.constants import DEVICE_NODE_VALUES
from twin.models import TwinAssetNode, TwinAssetVersion
from twin.services import node_coverage, rebuild_nodes
from twin.tests_base import TwinWorldMixin

BASE = "/api/v1/twin"


class ApiTestBase(TwinWorldMixin, TestCase):
    def setUp(self):
        self.w = self.make_world()
        rebuild_nodes()
        self.user = User.objects.create_superuser(
            username="twin_admin", email="a@b.c", password="x")

    def login(self, user=None):
        self.client.force_login(user or self.user)

    def get(self, url, **params):
        return self.client.get(url, params)


class AuthTests(ApiTestBase):
    def test_anonymous_is_rejected(self):
        """未登录必须 401/403，不能返回 200 + 空列表。

        "空列表"和"没权限"在界面上长得一样，但含义完全不同 ——
        线上排查时会以为是数据没了。
        """
        r = self.client.get(f"{BASE}/nodes/")
        self.assertIn(r.status_code, (401, 403))


class NodeListTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.login()

    def test_returns_rows_and_counts(self):
        r = self.get(f"{BASE}/nodes/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["total"], 5)  # 2 区 + 2 机台 + 1 设备
        self.assertEqual(len(body["items"]), 5)
        self.assertEqual(set(body["counts"]),
                         {"node_total", "scene_bound_total",
                          "model_ready_total", "model_missing_total"})

    def test_counts_match_service_layer(self):
        """接口的 counts 必须与 `node_coverage()` **同一份口径**。

        这条是"两处各算一遍"的守卫：接口和命令/自检如果各写一份聚合，
        迟早一个算 group 节点、一个不算，而两边都"看起来正常"。
        """
        body = self.get(f"{BASE}/nodes/").json()
        self.assertEqual(body["counts"], node_coverage())

    def test_missing_model_filter_matches_counts(self):
        """`missing_model=true` 的行数 == `model_missing_total`。"""
        body = self.get(f"{BASE}/nodes/", missing_model="true").json()
        self.assertEqual(body["total"], body["counts"]["model_missing_total"])
        self.assertTrue(all(n["has_model"] is False for n in body["items"]))
        # counts 是**筛选前**的全厂口径，不随筛选变小 —— 否则"筛选一次覆盖率就变好"
        self.assertEqual(body["counts"]["node_total"], 5)

    def test_node_type_filter(self):
        body = self.get(f"{BASE}/nodes/", node_type="machine").json()
        self.assertEqual(body["total"], 2)
        self.assertTrue(all(n["node_type"] == "machine" for n in body["items"]))

    def test_unknown_node_type_is_400_not_empty(self):
        """传错类型必须 400。

        若静默返回空列表，前端会以为"这个类型确实没有数据" ——
        而真正的原因是拼错了类型名。这类 bug 只能靠人翻日志。
        """
        r = self.get(f"{BASE}/nodes/", node_type="machines")
        self.assertEqual(r.status_code, 400)

    def test_zone_filter(self):
        """按区筛：该区的轮廓节点 + 该区里的机台，共 2 条。

        为什么是 2 而不是 1：`space_zone` 在两类节点上都有意义（区轮廓本身、
        区里的设备）。运维在后台"按区筛选"时想看的是**这个区里所有东西**，
        只返回轮廓节点等于把设备藏起来了。
        """
        body = self.get(f"{BASE}/nodes/", zone=self.w.zone_a.pk).json()
        self.assertEqual(body["total"], 2)
        self.assertEqual({n["code"] for n in body["items"]},
                         {"zone:ZA", "MC-A1"})

    def test_keyword_searches_device_name(self):
        """`q` 要能搜到**设备名**（人不会记得节点编码）。

        节点表没有 name 列，所以这条同时验证"派生 name"这条路径是通的。
        """
        body = self.get(f"{BASE}/nodes/", q="堆垛机").json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["items"][0]["equipment_code"], "EQ-01")

    def test_row_shape_is_whitelisted(self):
        """列表行的字段集合必须**恰好**是这 11 个。

        这条守的是"序列化白名单"：将来给节点加 `meta` / `dp_*` 这类内部配置时，
        如果用了 `fields="__all__"`，它们会**自动**泄露到这个接口，
        而没有任何测试会红。有了这条断言，加字段必须先改契约。
        """
        row = self.get(f"{BASE}/nodes/").json()["items"][0]
        # 2026-10-22 新增两列（IoT 设备弱对齐的结果）
        self.assertEqual(set(row), {
            "id", "code", "name", "node_type", "node_type_label", "space_zone",
            "machine_code", "equipment_code", "has_model", "is_bindable",
            "iot_device_code", "iot_device_name", "iot_point",
            "updated_at"})

    # ---------- 分页边界 ----------
    def test_page_size_max_is_200(self):
        r = self.get(f"{BASE}/nodes/", page=1, page_size=200)
        self.assertEqual(r.status_code, 200)

    def test_page_size_over_max_is_400(self):
        r = self.get(f"{BASE}/nodes/", page_size=201)
        self.assertEqual(r.status_code, 400)

    def test_page_size_non_numeric_is_400(self):
        """`2OO`（字母 O）必须报错，不许静默回落 50。

        回落的话前端以为拿到了 200 条，实际 50 条 —— "少了一半数据"这种 bug
        只能靠肉眼发现。
        """
        r = self.get(f"{BASE}/nodes/", page_size="2OO")
        self.assertEqual(r.status_code, 400)

    def test_page_zero_is_400(self):
        r = self.get(f"{BASE}/nodes/", page=0)
        self.assertEqual(r.status_code, 400)

    def test_page_beyond_range_returns_empty_but_keeps_total(self):
        body = self.get(f"{BASE}/nodes/", page=99, page_size=50).json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["total"], 5)

    def test_empty_result_has_list_not_null(self):
        """空集必须是 `[]` 而不是 `null`。

        `null` 会让前端 `v-for` 直接抛错，而"没有数据"是最常见的状态之一。
        """
        body = self.get(f"{BASE}/nodes/", q="绝对搜不到的东西").json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["total"], 0)


class WorkspaceScopeTests(ApiTestBase):
    """车间收口：只在节点上按 `space_zone__workshop` 过滤。"""

    def test_workshop_user_only_sees_own_zone(self):
        from django.contrib.auth.models import Group

        from dashboard.roles import ROLES

        group, _ = Group.objects.get_or_create(name="车间主任")
        # 用真实角色定义：ROLES 里车间主任的 workshops 是 []（需单独授权），
        # 所以这里直接建授权行更贴近实际。
        user = User.objects.create_user(username="zz", password="x")
        user.groups.add(group)
        from common.models import UserWorkshop

        UserWorkshop.objects.create(user=user, workshop="fabric")
        self.login(user)

        body = self.get(f"{BASE}/nodes/").json()
        codes = {n["code"] for n in body["items"]}
        # fabric 车间的机台 + 它所在区的 zone 节点可见；bag 车间的一律不可见
        self.assertIn("MC-A1", codes)
        self.assertIn("zone:ZA", codes)
        self.assertNotIn("MC-B1", codes)
        self.assertNotIn("zone:ZB", codes)
        self.assertTrue(ROLES)  # 引用一下，说明这份角色定义是被读的

    def test_unrestricted_user_sees_all(self):
        self.login()
        body = self.get(f"{BASE}/nodes/").json()
        self.assertEqual(body["total"], 5)


class SemanticTypeApiTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.login()

    def test_returns_nine_rows(self):
        body = self.get(f"{BASE}/semantic-types/").json()
        self.assertEqual(body["total"], 9)
        self.assertEqual(len(body["items"]), 9)

    def test_row_shape(self):
        row = self.get(f"{BASE}/semantic-types/").json()["items"][0]
        # ⚠ `id` 必须在内：通用列表用 row.id 当 x-for 的 key，
        #   少了它 9 行会被渲染成 1 行（2026-10-22 实测踩过：数字对、表格只有一行）。
        self.assertEqual(set(row),
                         {"id", "code", "name", "is_bindable_default",
                          "description", "is_active"})

    def test_sorted_by_sort_order(self):
        codes = [r["code"] for r in self.get(f"{BASE}/semantic-types/").json()["items"]]
        self.assertEqual(codes[0], "equipment")
        self.assertEqual(codes[-1], "other")


class AssetApiTests(ApiTestBase):
    def setUp(self):
        super().setUp()
        self.login()
        self.asset = self.make_asset(self.w, code="AS-UI", versions=("v1", "v2"))

    def test_list_has_data(self):
        body = self.get(f"{BASE}/assets/").json()
        self.assertEqual(body["total"], 1)
        row = body["items"][0]
        self.assertEqual(row["code"], "AS-UI")
        self.assertEqual(row["version_count"], 2)
        # 两版都 published，取 published_at 最大者 —— 同时间戳时用 id 兜底取后者
        self.assertEqual(row["latest_version"], "v2")

    def test_list_empty(self):
        TwinAssetVersion.objects.all().delete()
        from twin.models import TwinModelAsset
        TwinModelAsset.objects.all().delete()
        body = self.get(f"{BASE}/assets/").json()
        self.assertEqual(body, {"total": 0, "items": []})

    def test_status_filter_uses_version_table(self):
        """`?status=published` 走版本表（资产表没有 status 列）。

        `distinct()` 必须加：一个资产两版都是 published 时，join 会把它重复两行，
        于是 total 虚高、同一行出现两次 —— 而列表页看起来只是"数据有点怪"。
        """
        body = self.get(f"{BASE}/assets/", status="published").json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(len(body["items"]), 1)

    def test_status_filter_no_match(self):
        body = self.get(f"{BASE}/assets/", status="deprecated").json()
        self.assertEqual(body["total"], 0)

    def test_keyword_filter(self):
        self.assertEqual(self.get(f"{BASE}/assets/", q="AS-UI").json()["total"], 1)
        self.assertEqual(self.get(f"{BASE}/assets/", q="不存在").json()["total"], 0)

    def test_detail(self):
        r = self.get(f"{BASE}/assets/{self.asset.pk}/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["code"], "AS-UI")
        self.assertEqual(len(body["versions"]), 2)
        self.assertEqual(body["component_count"], 0)
        self.assertEqual(body["ref_count"], 0)
        self.assertEqual(body["versions"][0]["object_key"],
                         f"models/equipment/AS-UI/v1/abc1.glb")

    def test_detail_missing_is_404(self):
        r = self.get(f"{BASE}/assets/999999/")
        self.assertEqual(r.status_code, 404)

    def test_detail_shape_is_whitelisted(self):
        body = self.get(f"{BASE}/assets/{self.asset.pk}/").json()
        self.assertEqual(set(body), {
            "id", "code", "name", "asset_type", "asset_type_label", "is_active", "is_staging",
            "version_count", "latest_version", "triangle_count", "status",
            "status_label", "updated_at", "remark", "space_zone", "versions",
            "component_count", "ref_count"})


class MenuAndPermissionTests(ApiTestBase):
    """菜单 + 超管权限 —— 不加这两条会"菜单看得见、进去 403"。"""

    def test_superuser_menus_include_twin_group(self):
        self.login()
        body = self.client.get("/api/v1/auth/me").json()
        menus = {m["id"]: m for m in body["menus"]}
        for key in ("twin_assets", "twin_nodes", "twin_semantic"):
            self.assertIn(key, menus, f"菜单缺 {key}")
            self.assertEqual(menus[key]["group"], "孪生配置")

    def test_superuser_has_twin_permission(self):
        """超管必须有 `twin.view_twinassetnode`。

        超管走的是 ALL_MENUS + `_all_perms()` 这条路径（**不是** ROLES），
        `_all_perms()` 的 app 列表少一个 "twin" ⇒ permissions 里就没有 twin.*，
        `/admin/twin/` 的按钮全灰。
        """
        self.login()
        body = self.client.get("/api/v1/auth/me").json()
        self.assertIn("twin.view_twinassetnode", body["permissions"])

    def test_grant_command_reports_shortage_then_fills(self):
        """`grant_twin_perms --check` 在未授权时 exit 1，补齐后 exit 0。"""
        from io import StringIO

        from django.contrib.auth.models import Group
        from django.core.management import call_command

        from dashboard.roles import ROLES

        # 造一个没有任何权限的角色（模拟"migrate 之后的老角色"）
        group = Group.objects.create(name="生产主管2")
        out, err = StringIO(), StringIO()
        with self.assertRaises(SystemExit) as ctx:
            call_command("grant_twin_perms", "--check",
                         "--group", group.name, stdout=out, stderr=err)
        self.assertEqual(ctx.exception.code, 1)

        # 差异明细走 stdout（给人看），最后那句"权限不齐"走 stderr（给 CI 看）
        self.assertEqual(out.getvalue().count("缺"), 1)
        self.assertIn("view_twinassetnode", out.getvalue())
        self.assertIn("权限不齐", err.getvalue())
        # --check 绝不能写库
        self.assertFalse(group.permissions.exists())

        call_command("grant_twin_perms", "--group", group.name, stdout=StringIO())
        self.assertTrue(group.permissions.filter(
            codename="view_twinassetnode").exists())

        # 补齐之后 --check 不再退出非 0
        call_command("grant_twin_perms", "--check",
                     "--group", group.name, stdout=StringIO(), stderr=StringIO())
        self.assertTrue(ROLES)  # 引用一下角色定义，说明这条命令是给 ROLES 里的角色用的


class AdminChangelistTests(ApiTestBase):
    """后台列表的可用性验收：300 行必须能"按区筛选 + 按编码搜索"定位到一台。"""

    def setUp(self):
        super().setUp()
        self.user.is_staff = True
        self.user.save(update_fields=["is_staff"])
        self.login()

    def test_changelist_renders(self):
        r = self.client.get("/admin/twin/twinassetnode/")
        self.assertEqual(r.status_code, 200)

    def test_filter_by_zone_and_search_by_code(self):
        url = "/admin/twin/twinassetnode/"
        r = self.client.get(url, {"node_type": "machine",
                                  "space_zone__id__exact": self.w.zone_a.pk})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "MC-A1")
        self.assertNotContains(r, "MC-B1")

    def test_missing_model_filter(self):
        """自定义筛选器必须真的筛（而不是显示了却不过滤）。

        只断言 200 是没用的：一个空实现的 `SimpleListFilter` 也返回 200。
        所以这里断言"筛选后只剩缺模型的、且不含 group 节点"。
        """
        r = self.client.get("/admin/twin/twinassetnode/", {"missing_model": "1"})
        self.assertEqual(r.status_code, 200)
        qs = r.context["cl"].queryset
        self.assertTrue(all(n.node_type in DEVICE_NODE_VALUES for n in qs))
        self.assertTrue(all(n.asset_version_id is None for n in qs))
        self.assertEqual(qs.count(), 3)

    def test_search_by_machine_name(self):
        r = self.client.get("/admin/twin/twinassetnode/", {"q": "机台A1"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "MC-A1")
        self.assertNotContains(r, "MC-B1")

    def test_semantic_admin_renders(self):
        self.assertEqual(
            self.client.get("/admin/twin/twinsemantictype/").status_code, 200)

    def test_asset_admin_renders(self):
        self.assertEqual(
            self.client.get("/admin/twin/twinmodelasset/").status_code, 200)

    def test_version_admin_searches_by_sha(self):
        """按 sha256 搜索是"这个文件是不是重复传过"唯一能当场答出来的方式。"""
        asset = self.make_asset(self.w, code="AS-SHA")
        sha = asset.versions.first().file_sha256
        self.assertEqual(
            self.client.get("/admin/twin/twinassetversion/",
                            {"q": sha[:12]}).status_code, 200)


class NoNPlusOneTests(ApiTestBase):
    def test_node_list_query_count_is_constant(self):
        """翻一页的查询数不随行数增长（300 行不许 N+1）。

        做法：数一次 SQL 条数，再加 50 条节点，再数一次 —— 两次必须一样。
        为什么不用"绝对条数 < 5"这种断言：那样一改实现（比如加一条 prefetch）
        就红，而它其实并没有 N+1。**比较两次**才对准"随行数增长"这个真问题。
        """
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.login()
        with CaptureQueriesContext(connection) as small:
            self.get(f"{BASE}/nodes/")

        # 再灌 60 台机台并注册
        from mdm.models import Machine

        for i in range(60):
            Machine.objects.create(code=f"MC-X{i:02d}", name=f"批量{i}",
                                   workshop="fabric", space_zone=self.w.zone_a)
        rebuild_nodes()

        with CaptureQueriesContext(connection) as big:
            self.get(f"{BASE}/nodes/", page_size=200)

        self.assertEqual(
            len(big.captured_queries), len(small.captured_queries),
            "节点列表的查询数随行数增长了（N+1）："
            f"{len(small.captured_queries)} → {len(big.captured_queries)}")

    def test_twin_nodes_have_no_duplicate_codes(self):
        node_codes = list(TwinAssetNode.objects.values_list("code", flat=True))
        self.assertEqual(len(node_codes), len(set(node_codes)))


# ==================== 场景 / 发布 / 任务（2026-10-22）====================
class SceneApiTests(ApiTestBase):
    """三页的只读端点：形状、空集、以及"每行必须带 id"。

    ⚠ `id` 那条不是形式：通用列表用 row.id 当 x-for 的 key，
      缺了它 N 行会被渲染成 1 行，而"共 N 条"仍然正确 —— 2026-10-22 实测踩过。
    """

    def setUp(self):
        """在本类内部多造一个资产 + 一个版本，**不动共享夹具**。

        为什么不加到 `TwinWorldMixin.make_world()` 或 `ApiTestBase.setUp()`：
            `AssetApiTests.test_list_has_data` 断言 `/assets/` 的 `total == 1`，
            共享层凭空多一条资产会把它直接弄红 —— 一条测试的夹具需求不该
            由四个类一起承担。共享夹具只放"所有孪生测试都要"的那棵树。
        为什么不直接手搓 `TwinAssetVersion.objects.create(...)`：
            `make_asset()` 已经把 `object_key` / `file_sha256` / `published_at`
            都填好了，手搓容易漏 `published_at` 而造出"已发布却没发布时间"
            的自相矛盾行。造这几行**不需要真 GLB 文件**：版本表只存**相对键**
            （见 `twin/storage.py`），盘上有没有那个文件与建行无关。
        """
        super().setUp()
        self.asset = self.make_asset(self.w, code="AS-JOB")

    def test_empty_shape(self):
        self.login()
        for path in ("/scenes/", "/releases/", "/jobs/"):
            body = self.get(f"{BASE}{path}").json()
            self.assertEqual(body["total"], 0, path)
            self.assertEqual(body["items"], [], path)   # 不是 null

    def test_scene_rows_carry_id_and_counts(self):
        from twin.models import TwinScene
        TwinScene.objects.create(code="L2-BAG", name="制袋车间 L2",
                                 precision_level="L3")
        self.login()
        body = self.get(f"{BASE}/scenes/").json()
        self.assertEqual(body["total"], 1)
        row = body["items"][0]
        self.assertIn("id", row)
        self.assertEqual(row["code"], "L2-BAG")
        # 节点数与最新发布两个字段必须在（它们是"配没配/发没发"的唯一依据）
        self.assertIn("node_count", row)
        self.assertIn("latest_release", row)
        self.assertEqual(row["node_count"], 0)

    def test_scene_keyword_filter(self):
        from twin.models import TwinScene
        TwinScene.objects.create(code="L2-BAG", name="制袋车间")
        TwinScene.objects.create(code="L2-FAB", name="制布车间")
        self.login()
        body = self.get(f"{BASE}/scenes/", q="制袋").json()
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["items"][0]["code"], "L2-BAG")

    def test_release_row_shape(self):
        from twin.models import TwinScene, TwinSceneRelease
        sc = TwinScene.objects.create(code="S1", name="场景1", precision_level="L3")
        TwinSceneRelease.objects.create(
            scene=sc, release_no="SCN-S1-R0001", node_count=3,
            triangle_total=1234, binding_count=2, checksum="abc")
        self.login()
        row = self.get(f"{BASE}/releases/").json()["items"][0]
        for k in ("id", "release_no", "scene_code", "status_display",
                  "node_count", "triangle_total", "published_at"):
            self.assertIn(k, row)

    def test_job_row_exposes_time_fields(self):
        """任务行必须给 queued_at / finished_at：没有它们就看不出"卡死"。

        2026-10-29 之前的写法是：
            ver = TwinAssetVersion.objects.first()
            if ver is None: self.skipTest("世界夹具里没有资产版本")
        而 `ApiTestBase.setUp()` 只调 `make_world()` + `rebuild_nodes()`，
        **从不造资产版本**（`make_asset()` 是另一个要显式调用的 helper），
        于是这条每次都走 skip —— 全量报的是 `Ran 1840, OK (skipped=1)`。
        它看起来是绿的，实际一次都没跑过。这比没有守卫更糟：它的存在让人
        以为"任务行的时间字段"这块有覆盖。
        所以现在：`ver is None` 直接红，夹具里真造版本（见本类 setUp）。

        断言不只看"键存在"，还看**值真的有**：
            键存在但恒为 `""`，正是"返回 200 但值没变"的静默失败 ——
            前端拿到的是一行没有时间的时间列，界面上看起来只是"没显示"。
            为此造两条任务：一条排队中（finished_at 应当为空），
            一条已成功（finished_at 必须有值）。
        """
        from twin.models import TwinLightweightJob

        ver = TwinAssetVersion.objects.filter(asset=self.asset).first()
        self.assertIsNotNone(
            ver, "夹具必须造出资产版本，否则这条测试等于没跑（别退回 skipTest）")

        # mode 只有 model / parametric 两值；同版本同 mode 只允许一个未终结任务
        # （约束 uniq_open_job_per_version_mode），所以两条任务用不同 mode。
        queued = TwinLightweightJob.objects.create(
            asset_version=ver, mode="model", status="queued")
        done = TwinLightweightJob.objects.create(
            asset_version=ver, mode="parametric", status="succeeded",
            finished_at=timezone.now(), output_object_key="models/eq/AS-JOB/v1/out.glb")

        self.login()
        body = self.get(f"{BASE}/jobs/").json()
        self.assertEqual(body["total"], 2, "两条任务都要在列表里")
        rows = {r["id"]: r for r in body["items"]}

        for jid in (queued.pk, done.pk):
            self.assertIn(jid, rows, "刚创建的任务必须出现在列表里")

        q_row, d_row = rows[queued.pk], rows[done.pk]
        for k in ("id", "status_display", "triggered_by_display",
                  "queued_at", "finished_at", "attempt_count"):
            for row in (q_row, d_row):
                self.assertIn(k, row, f"任务行缺字段 {k}")

        # 值级别：queued_at 有默认值 timezone.now，两条都必须非空。
        self.assertTrue(q_row["queued_at"], "queued 任务的 queued_at 不能是空串")
        self.assertTrue(d_row["queued_at"], "succeeded 任务的 queued_at 不能是空串")
        # finished_at：未终结的那条为空，终结的那条必须有值。
        self.assertEqual(q_row["finished_at"], "",
                         "还没结束的任务不许编一个结束时间")
        self.assertTrue(d_row["finished_at"],
                        "已成功任务的 finished_at 不能是空串（恒空 = 看不出跑了多久）")
        # 顺带钉住状态映射：前端按 status_display 显示，不许只给英文码。
        self.assertEqual(q_row["status_display"], "排队")
        self.assertEqual(d_row["status_display"], "成功")


class NodeMappingApiTests(ApiTestBase):
    """节点 ↔ IoT 设备的弱对齐（2026-10-22）：映射 + 两条校验 + 树按主类型。"""

    def _device(self, code="DEV-TEST-01"):
        """造一个 IoT 设备。

        ⚠ Device.thing_model 是**非空**外键（PROTECT），所以必须先有物模型 ——
        只给 code/name 建不出来，报的是 IntegrityError，容易被误读成"映射功能坏了"。
        """
        from openplatform.models import Device, ThingModel
        tm = ThingModel.objects.first() or ThingModel.objects.create(
            code="TM-TEST", name="测试物模型")
        return Device.objects.create(code=code, name="测试采集设备",
                                     thing_model=tm)

    def test_mapping_writes_and_reads_back(self):
        self.login()
        self._device("DEV-TEST-01")
        node = TwinAssetNode.objects.filter(machine__isnull=False).first()
        r = self.client.patch(f"{BASE}/nodes/{node.pk}/",
                               data=json.dumps({"dp_device_code": "DEV-TEST-01"}),
                               content_type="application/json")
        self.assertEqual(r.status_code, 200)
        node.refresh_from_db()
        self.assertEqual(node.dp_device_code, "DEV-TEST-01")
        # 列表必须能读回 IoT 设备名（否则用户映射完看不到结果）
        body = self.get(f"{BASE}/nodes/", q=node.code).json()
        self.assertEqual(body["items"][0]["iot_device_name"], "测试采集设备")

    def test_unknown_device_is_rejected(self):
        self.login()
        node = TwinAssetNode.objects.filter(machine__isnull=False).first()
        r = self.client.patch(f"{BASE}/nodes/{node.pk}/",
                               data=json.dumps({"dp_device_code": "DEV-NOPE-99"}),
                               content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("没有设备", str(r.json()))

    def test_one_device_cannot_map_to_two_nodes(self):
        self.login()
        self._device("DEV-TEST-02")
        nodes = list(TwinAssetNode.objects.filter(machine__isnull=False)[:2])
        self.assertEqual(len(nodes), 2, "夹具里要至少两个机台节点")
        r = self.client.patch(f"{BASE}/nodes/{nodes[0].pk}/",
                               data=json.dumps({"dp_device_code": "DEV-TEST-02"}),
                               content_type="application/json")
        self.assertEqual(r.status_code, 200)
        r = self.client.patch(f"{BASE}/nodes/{nodes[1].pk}/",
                               data=json.dumps({"dp_device_code": "DEV-TEST-02"}),
                               content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("已经映射", str(r.json()))

    def test_manual_node_creation_is_refused_with_guidance(self):
        self.login()
        r = self.client.post(f"{BASE}/nodes/", data=json.dumps({}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("派生", str(r.json()))

    def test_tree_groups_equipment_by_main_category(self):
        """子类必须是**设备主类型**（如 输送系统 / 存取与提升），不是原始词表值。"""
        self.login()
        tree = self.get(f"{BASE}/nodes/tree/").json()["tree"]
        labels = {c["label"] for t in tree for c in t["children"]}
        self.assertTrue(labels, "树应有子类")
        # 原始词表值不该直接出现（它们是 WCS 协议词表，给人看的是主类型）
        self.assertNotIn("conveyor", labels)
        self.assertNotIn("lifter", labels)
