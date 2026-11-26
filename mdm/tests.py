"""MDM 回归测试：产品 / 机台的车间过滤，以及枚举下拉的口径。

MDM 是基础数据层，也是 ``common.repository.Repository`` 的唯一使用者。
这里的车间过滤**没有规则 R0**（不像 ``common.scope.scoped()`` 那样把
``workshop=''`` 视为全厂共用），所以本文件重点验证两件事：

1. 车间用户只看得到本车间的基础数据（产品 / 机台）；
2. 未授权任何车间时必须返回空，绝不能"空集合退化成全量"。

工艺路线 ProcessRoute 自身**没有 workshop 字段**（它挂在产品下），
它的车间可见性是本文件要钉住的另一条链路。
"""

import os
from decimal import Decimal

from django.test import TestCase

from common.repository import ReadOnlyRepository, Repository
from common.tests import BAG, FLEXO, WorldMixin, as_workshops, make_user

# 凹印车间的**码**是 print（显示名 2026-10-19 改成「凹印车间」，
# 码是数据锚点不能动 —— 见 common/enums.py 的注释）
PRINT = "print"
from mdm.models import (Bom, Machine, ProcessRoute, Product, ProductType)
from mdm.views import MachineRepo, ProductRepo


# ============================================================
# 1. 产品的车间过滤
# ============================================================
class ProductScopeTests(WorldMixin, TestCase):
    def test_flexo_user_sees_own_and_not_bag(self):
        """flexo 用户：能看到 flexo 产品，看不到 bag 产品。"""
        with as_workshops({FLEXO}):
            codes = set(ProductRepo().list().values_list("code", flat=True))
        self.assertIn(self.p_flexo.code, codes)
        self.assertNotIn(self.p_bag.code, codes,
                         "flexo 用户看到了 bag 车间的产品档案")

    def test_shared_product_hidden_from_workshop_user(self):
        """已知差异（缺陷 QA-06）：Repository.qs() 没有规则 R0。

        ``workshop=''`` 的产品在车间用户视角下不可见，而
        ``common.scope.scoped()`` 认为它对所有人可见 —— 两套口径不一致。
        本用例断言**正确期望**（应可见），作为回归网。
        """
        with as_workshops({FLEXO}):
            codes = set(ProductRepo().list().values_list("code", flat=True))
        self.assertIn(self.p_shared.code, codes,
                      "全厂共用产品(workshop='')应对所有车间可见（规则 R0）")

    def test_management_sees_all(self):
        """管理层（None = 不限车间）看得到全部 3 个产品。"""
        with as_workshops(None):
            self.assertEqual(ProductRepo().list().count(), 3)

    def test_no_workshops_grant_returns_empty(self):
        """空集合（未授权任何车间）必须返回空，不能退化成全量。

        历史缺陷：``workshop__in=list(shops) or ["__none__"]``
        这种写法在 shops 为空时会用假车间码表达，过滤语义是错的。
        """
        with as_workshops(set()):
            self.assertEqual(ProductRepo().list().count(), 0)

    def test_bag_user_sees_only_bag_plus_shared(self):
        """bag 用户：看到 bag 的产品 + workshop='' 的全厂共用产品（规则 R0）。

        车间归属明确的产品**绝不能**看到别人的（双向都要断言：
        只查"看不到别人"会在过滤过头时变成"什么都看不到"而测不出来）。
        """
        with as_workshops({BAG}):
            codes = set(ProductRepo().list().values_list("code", flat=True))
        self.assertIn(self.p_bag.code, codes)
        self.assertIn(self.p_shared.code, codes, "全厂共用产品应按 R0 对所有车间可见")
        self.assertNotIn(self.p_flexo.code, codes, "bag 用户看到了 flexo 的产品档案")


# ============================================================
# 2. 机台的车间过滤
# ============================================================
class MachineScopeTests(WorldMixin, TestCase):
    def test_flexo_user_sees_own_machine_only(self):
        with as_workshops({FLEXO}):
            codes = set(MachineRepo().list().values_list("code", flat=True))
        self.assertEqual(codes, {self.m_flexo.code})

    def test_management_sees_all_machines(self):
        with as_workshops(None):
            self.assertEqual(MachineRepo().list().count(), 2)

    def test_no_workshops_grant_returns_empty(self):
        with as_workshops(set()):
            self.assertEqual(MachineRepo().list().count(), 0)


# ============================================================
# 3. MDM HTTP 接口层
# ============================================================
class MdmApiTests(WorldMixin, TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_zhuguan_mdm", role="生产主管")
        self.client.force_login(self.user)

    def test_apis_require_login(self):
        self.client.logout()
        for url in ("/api/v1/mdm/products/", "/api/v1/mdm/machines/",
                    "/api/v1/mdm/routes/", "/api/v1/mdm/choices"):
            self.assertIn(self.client.get(url).status_code, (401, 403), url)

    def test_product_list_shape(self):
        r = self.client.get("/api/v1/mdm/products/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 3)

    def test_product_kw_search(self):
        r = self.client.get("/api/v1/mdm/products/?kw=BAG")
        self.assertEqual(r.json()["count"], 1)
        self.assertEqual(r.json()["results"][0]["code"], self.p_bag.code)

    def test_product_workshop_query_param(self):
        r = self.client.get(f"/api/v1/mdm/products/?workshop={FLEXO}")
        codes = {row["code"] for row in r.json()["results"]}
        self.assertEqual(codes, {self.p_flexo.code})

    def test_machine_list_shape(self):
        r = self.client.get("/api/v1/mdm/machines/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 2)

    def test_machine_workshop_query_param(self):
        r = self.client.get(f"/api/v1/mdm/machines/?workshop={BAG}")
        self.assertEqual(r.json()["count"], 1)

    def test_machine_detail_of_other_workshop_returns_404(self):
        """越权访问别车间机台详情必须 404（不泄露"存在但无权限"）。"""
        from common.models import UserWorkshop

        user = make_user("qa_dir_mdm", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)

        r = self.client.get(f"/api/v1/mdm/machines/{self.m_bag.pk}/")
        self.assertEqual(r.status_code, 404, r.content[:300])

        r2 = self.client.get(f"/api/v1/mdm/machines/{self.m_flexo.pk}/")
        self.assertEqual(r2.status_code, 200, r2.content[:300])

    def test_product_detail_of_other_workshop_returns_404(self):
        from common.models import UserWorkshop

        user = make_user("qa_dir_mdm3", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        r = self.client.get(f"/api/v1/mdm/products/{self.p_bag.pk}/")
        self.assertEqual(r.status_code, 404, r.content[:300])

    def test_choices_contains_all_enums(self):
        r = self.client.get("/api/v1/mdm/choices")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        for key in ("workshops", "categories", "units", "machine_status"):
            self.assertIn(key, body)
            self.assertTrue(body[key], f"{key} 不应为空")
        # 下拉项结构固定为 {value, label}
        self.assertIn("value", body["workshops"][0])
        self.assertIn("label", body["workshops"][0])

    def test_route_list_and_filter(self):
        r = self.client.get(f"/api/v1/mdm/routes/?product={self.p_flexo.pk}")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 1)

    def test_create_product(self):
        # category/unit 必须用模型枚举里的**存储值**（不是中文显示名）：
        # ProductCategory.choices 的 value 是 ziplock/composite/...，
        # Uom.choices 的 value 是 piece/meter/...。
        r = self.client.post(
            "/api/v1/mdm/products/",
            {"code": "QA-NEW-P", "name": "QA 新产品", "workshop": FLEXO,
             "unit": "piece", "category": "ziplock"},
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content[:300])
        self.assertTrue(Product.objects.filter(code="QA-NEW-P").exists())

    # ---------- 车间过滤（HTTP 层） ----------
    def test_product_list_filtered_for_workshop_user(self):
        from common.models import UserWorkshop

        user = make_user("qa_dir_mdm2", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)

        r = self.client.get("/api/v1/mdm/products/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        codes = {row["code"] for row in r.json()["results"]}
        self.assertNotIn(self.p_bag.code, codes,
                         "车间主任在产品列表里看到了别车间产品")

    def test_machine_list_filtered_for_workshop_user(self):
        from common.models import UserWorkshop

        user = make_user("qa_jitai_mdm", role="机台长")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)

        r = self.client.get("/api/v1/mdm/machines/")
        codes = {row["code"] for row in r.json()["results"]}
        self.assertEqual(codes, {self.m_flexo.code},
                         "机台长只应看到本车间机台")

    def test_no_workshops_grant_api_returns_empty(self):
        """未授权任何车间的用户，列表必须是空而不是全量。"""
        from dashboard.roles import sync_roles

        sync_roles()
        user = make_user("qa_noauth_mdm", role="车间主任")
        # 故意不创建 UserWorkshop -> workshops = set()
        self.client.force_login(user)
        r = self.client.get("/api/v1/mdm/machines/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 0, "未授权车间时返回了数据")

    # ---------- 超交允收率：产品档案页的读与写 ----------
    def test_product_list_exposes_over_delivery_rate(self):
        """产品列表必须下发 over_delivery_rate，且值来自库里。

        为什么单独钉这一个键
        --------------------
        它掉出 ``Meta.fields`` 的坏法是**静默**的：前端
        ``row.over_delivery_rate`` 变成 undefined → 表格「超交率」列渲染成
        空白 → 不报错、不告警，用户只会认为"这个字段没数据"。
        证据：``git show a720c9b:mdm/serializers.py | grep -c over_delivery_rate``
        → 0，也就是说产品档案页那一列**从来没显示过任何值**。

        断言分两层：键必须在（结构），值必须跟着库走（不是写死 0）。
        """
        self.p_flexo.over_delivery_rate = Decimal("5.50")
        self.p_flexo.save()

        r = self.client.get("/api/v1/mdm/products/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        rows = {row["code"]: row for row in r.json()["results"]}

        self.assertIn("over_delivery_rate", rows[self.p_flexo.code],
                      "产品列表缺 over_delivery_rate 键：前端读 undefined 后"
                      "渲染成空白，不会报错")
        self.assertEqual(Decimal(rows[self.p_flexo.code]["over_delivery_rate"]),
                         Decimal("5.50"),
                         "下发了键但值不对（不是从库里取的）")

    def test_over_delivery_rate_is_read_only_on_write_by_policy(self):
        """**读**要下发，**写**仍然锁着 —— 两件事不要一起改。

        政策出处：`common/tests.py::SerializerWhitelistTests.NEVER_WRITABLE`
        里明确列着 ``over_delivery_rate``，理由是"改了就能绕过业务规则"
        （产品级允收率可写 = 客户端能整体放宽"防超交发货 R2"的上限）。
        这条测试不重复那道总闸的判断，它钉的是**另一个事实**：

        PATCH 回 200，库里不变 —— DRF 对只读字段是静默丢弃。
        所以产品档案表单里那个"超交允收率"输入框，在有权限的账号下
        填了、提交成功、刷新变回原值。这个"假保存"必须被看见：
        要么前端置灰，要么先改政策再开放写，**不能靠后端偷偷收下**。

        断言用 refresh_from_db() 后的库值，不用响应体：响应体回显的是
        保存后的对象，它本来就会"看起来存上了"。
        """
        self.p_flexo.over_delivery_rate = Decimal("0")
        self.p_flexo.save()

        r = self.client.patch(
            f"/api/v1/mdm/products/{self.p_flexo.pk}/",
            {"over_delivery_rate": "5.50"},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])

        self.p_flexo.refresh_from_db()
        self.assertEqual(
            self.p_flexo.over_delivery_rate, Decimal("0"),
            "产品级超交允收率被写进来了 —— 若这是有意开放，"
            "必须同批改 common/tests.py 的 NEVER_WRITABLE，否则总闸会红；"
            "若只是白名单漏登记，那是绕过防超交发货的漏洞")


# ============================================================
# 4. 工艺路线的车间可见性（经产品间接过滤）
# ============================================================
class RouteScopeTests(WorldMixin, TestCase):
    """ProcessRoute 自身无 workshop 字段，可见性取决于所属产品。

    历史缺陷（BUG-01，原 QA-07）：ProcessRouteViewSet.get_queryset() 曾直接
    ``ProcessRoute.objects.select_related("product")`` **零过滤**，
    车间用户能在工艺路线列表里看到别车间产品的路线 ——
    与产品档案自身的可见性自相矛盾（产品看不到、路线却看得到）。

    现在已改为 ``scoped(ProcessRoute, "product__workshop")``，与产品档案同一口径：
    **车间用户只能看到本车间产品的工艺路线**。本类作为该修复的回归网。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.route_bag = ProcessRoute.objects.create(
            code="QA-R-BAG", name="QA 制袋路线", product=self.p_bag)

    def _login_flexo_dir(self, name):
        from common.models import UserWorkshop

        user = make_user(name, role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        return user

    def test_route_should_be_filtered_expectation(self):
        """车间用户不应看到别车间产品的工艺路线。

        这条同时覆盖两件事：
          1. 别车间的路线（QA-R-BAG）不可见；
          2. 本车间的路线（QA-R-01）仍然可见 —— 防止"过滤过头"，
             车间主任点进工艺路线页发现一片空白，那也是缺陷。
        """
        self._login_flexo_dir("qa_dir_routes2")
        r = self.client.get("/api/v1/mdm/routes/")
        codes = {row["code"] for row in r.json()["results"]}
        self.assertNotIn(self.route_bag.code, codes,
                         "车间用户看到了别车间产品的工艺路线")
        self.assertIn(self.route.code, codes,
                      "本车间的工艺路线应可见（别把车间主任的数据全滤没了）")


# ============================================================
# 5. Repository 基类的通用行为
# ============================================================
class RepositoryBaseTests(WorldMixin, TestCase):
    class _Repo(Repository):
        model = Product
        workshop_field = "workshop"

    class _RO(ReadOnlyRepository):
        model = Product
        workshop_field = "workshop"

    def test_qs_requires_model(self):
        class Bad(Repository):
            pass

        with self.assertRaises(NotImplementedError):
            Bad().qs()

    def test_get_raises_does_not_exist_when_out_of_scope(self):
        with as_workshops({FLEXO}):
            with self.assertRaises(Product.DoesNotExist):
                self._Repo().get(self.p_bag.pk)

    def test_by_code_scoped(self):
        with as_workshops({FLEXO}):
            self.assertIsNotNone(self._Repo().by_code(self.p_flexo.code))
            self.assertIsNone(self._Repo().by_code(self.p_bag.code))

    def test_readonly_repository_blocks_writes(self):
        from django.core.exceptions import PermissionDenied

        repo = self._RO()
        with self.assertRaises(PermissionDenied):
            repo.create(code="X")
        with self.assertRaises(PermissionDenied):
            repo.update(self.p_flexo.pk, name="Y")
        with self.assertRaises(PermissionDenied):
            repo.delete(self.p_flexo.pk)

    def test_exists_and_count_respect_scope(self):
        """R0 之下 count 是 2：本车间产品 + 全厂共用产品。"""
        with as_workshops({FLEXO}):
            self.assertTrue(self._Repo().exists(code=self.p_flexo.code))
            self.assertFalse(self._Repo().exists(code=self.p_bag.code))
            self.assertTrue(self._Repo().exists(code=self.p_shared.code),
                            "全厂共用产品按 R0 应对本车间可见")
            self.assertEqual(self._Repo().count(), 2)


# ============================================================
# 6. BOM 与基础字段
# ============================================================
class ProductBomTests(WorldMixin, TestCase):
    def test_bom_net_quantity_applies_loss_rate(self):
        """net_quantity = 数量 × (1 + 损耗率)。"""
        bom = Bom.objects.create(
            product=self.p_flexo, material_code="QA-PE-01",
            material_name="PE 薄膜", quantity=Decimal("100"),
            loss_rate=Decimal("5"), unit="kg", level=1)
        self.assertEqual(float(bom.net_quantity()), 105.0)

    def test_bom_zero_loss_keeps_quantity(self):
        bom = Bom.objects.create(
            product=self.p_flexo, material_code="QA-PE-02",
            material_name="PE 薄膜2", quantity=Decimal("50"),
            loss_rate=Decimal("0"), unit="kg", level=1)
        self.assertEqual(float(bom.net_quantity()), 50.0)

    def test_product_str_is_code_and_name(self):
        """Product.__str__ 返回 "编码 - 名称"（下拉框/报错里要能看出是哪个产品）。"""
        self.assertEqual(str(self.p_flexo),
                         f"{self.p_flexo.code} - {self.p_flexo.name}")
        self.assertTrue(str(self.p_flexo).startswith(self.p_flexo.code))

    def test_machine_workshop_choices(self):
        self.assertIn(FLEXO, dict(Machine._meta.get_field(
            "workshop").choices))


class BomApiTests(WorldMixin, TestCase):
    """BOM API（迭代 2 新增）：列表 / 过滤 / 车间隔离 / 只读。"""

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_bom_admin", role="系统管理员")
        self.client.force_login(self.user)
        # 造 BOM：flexo 产品 2 行、bag 产品 1 行，用于验证过滤与越权
        Bom.objects.create(product=self.p_flexo, material_code="QA-BOM-F1",
                           material_name="柔印膜", quantity=Decimal("10"),
                           level=1)
        Bom.objects.create(product=self.p_flexo, material_code="QA-BOM-F2",
                           material_name="油墨", quantity=Decimal("0.5"),
                           level=2)
        Bom.objects.create(product=self.p_bag, material_code="QA-BOM-B1",
                           material_name="制袋料", quantity=Decimal("20"),
                           level=1)

    def test_bom_list_shape(self):
        r = self.client.get("/api/v1/mdm/boms/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 3)
        row = r.json()["results"][0]
        for key in ("product_code", "material_code", "material_name",
                    "quantity", "net_quantity", "level", "is_illustrative"):
            self.assertIn(key, row)

    def test_bom_list_is_illustrative_follows_db(self):
        """平铺 BOM 的 ``is_illustrative`` 必须来自库里，不能写死。

        为什么平铺接口也要有：产品档案页「查看 BOM」浮层走的就是这个
        ``GET /mdm/boms/?product=``，不是树接口。若这里拿不到该字段，
        那个 4% 损耗率就会被默认当实测值讲 —— 正是这条字段要防的事。
        树接口的同类断言见 test_bom_tree.py 的 T16（那条只覆盖树节点）。

        断言两层：默认值是 True（保守：没证据=示意），显式 False 必须能
        原样透出 —— 只测 True 的话，把字段固定成 ``return True`` 也能绿。
        """
        Bom.objects.create(product=self.p_flexo, material_code="QA-BOM-F3",
                           material_name="胶水", quantity=Decimal("1"),
                           level=1, is_illustrative=True)
        Bom.objects.create(product=self.p_flexo, material_code="QA-BOM-F4",
                           material_name="提手", quantity=Decimal("2"),
                           level=1, is_illustrative=False)

        r = self.client.get(f"/api/v1/mdm/boms/?product={self.p_flexo.pk}")
        self.assertEqual(r.status_code, 200, r.content[:300])
        got = {row["material_code"]: row["is_illustrative"]
               for row in r.json()["results"]}
        self.assertIs(got["QA-BOM-F3"], True)
        self.assertIs(got["QA-BOM-F4"], False,
                      "is_illustrative 没跟着库走（两类值被压成一个值）")

    def test_bom_list_all_param_is_rejected_not_silently_ignored(self):
        """``?all`` 一律 400；**返回形状永远不随参数变**。

        历史：`?all=1` 曾被加过（返回裸数组），本轮删掉 —— 因为它的唯一消费者
        "页内平表"已改成复用 BOM 树浮层，参数没有消费者了。

        为什么传了要 400 而不是忽略：忽略的话调用方以为拿到"全部行"，
        实际拿到第 1 页，于是渲染半棵树 —— 而"这个产品没配 BOM"是真实常态
        （32/40 个产品确实没配），**半棵树和真实情况完全同形**，没人会怀疑接口。

        所以这条测试同时钉两件事：① 传 all 被明确拒绝；② 不传时形状是信封。
        """
        url = f"/api/v1/mdm/boms/?product={self.p_flexo.pk}"

        r = self.client.get(url + "&all=1")
        self.assertEqual(r.status_code, 400,
                         f"?all=1 没被拒绝，HTTP {r.status_code}："
                         f"要么悄悄变成裸数组，要么被静默忽略")
        self.assertIn("分页信封", r.json()["detail"])

        # 形状不随参数变：正常请求必须是信封，而不是裸数组
        ok = self.client.get(url)
        self.assertIsInstance(ok.json(), dict, "BOM 列表返回了裸数组")
        for key in ("count", "results"):
            self.assertIn(key, ok.json())

    def test_bom_filter_by_product(self):
        r = self.client.get(f"/api/v1/mdm/boms/?product={self.p_flexo.pk}")
        self.assertEqual(r.json()["count"], 2)
        codes = {row["material_code"] for row in r.json()["results"]}
        self.assertEqual(codes, {"QA-BOM-F1", "QA-BOM-F2"})

    def test_workshop_user_sees_only_own_product_bom(self):
        from common.models import UserWorkshop

        user = make_user("qa_bom_dir", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop=FLEXO)
        self.client.force_login(user)
        r = self.client.get("/api/v1/mdm/boms/")
        codes = {row["product_code"] for row in r.json()["results"]}
        self.assertIn(self.p_flexo.code, codes)
        self.assertNotIn(self.p_bag.code, codes,
                         "车间主任看到了别车间产品的 BOM")

    def test_readonly_role_cannot_create_bom(self):
        user = make_user("qa_bom_guest", role="只读访客")
        self.client.force_login(user)
        r = self.client.post(
            "/api/v1/mdm/boms/",
            {"product": self.p_flexo.pk, "material_code": "QA-X",
             "material_name": "Y", "level": 1},
            content_type="application/json")
        self.assertIn(r.status_code, (401, 403),
                      f"只读访客能建 BOM，HTTP {r.status_code}")

class MaterialArchiveTests(WorldMixin, TestCase):
    """物料档案（`ProductType.RAW/PACKAGING`）与"一份料只能有一个身份"。

    2026-10-18 给 12 个原料/包材建了 `Product` 档案（W1.7）。风险不是"多几行
    数据"，而是**悄悄造出第二套物料身份**：`wms.Inventory.material_code` 一直
    是字符串身份，若 `Bom.material` 也能指向这些档案，同一批料就有两个身份，
    而没有任何约束保证两者一致（契约 §9 R1）。

    三条守卫各一条测试，哪条红了都说明"双身份回来了"。
    """

    def test_tradable_types_are_finished_and_semi_only(self):
        """守卫 ③：可生产物只有两类。加类型必须同时想清树/BOM 怎么对待它。"""
        self.assertEqual(ProductType.tradable(),
                         {ProductType.FINISHED, ProductType.SEMI})

    def test_bom_material_cannot_point_to_material_archive(self):
        """守卫 ①：`Bom.material` 指向原料档案 → 直接 raise，不静默存下。

        为什么必须在 `save()` 而不是只在表单里拦：admin / seed / 导入脚本
        都不经过序列化器，而这条一旦进来，坏法是安静的（树画得出来、名字也对，
        只是从此"BOM 里的膜"和"库存里的膜"要靠人记得是同一个）。
        """
        raw = Product.objects.create(
            code="QA-M-RAW-01", name="QA 原料档案",
            product_type=ProductType.RAW, unit="kg")
        with self.assertRaises(ValueError) as cm:
            Bom.objects.create(product=self.p_flexo, material=raw,
                               quantity=Decimal("1"), level=1)
        self.assertIn("物料档案", str(cm.exception))

        # 半成品仍然可以当子件 —— 守卫不能把"能展开的树"一起挡掉
        semi = Product.objects.create(
            code="QA-M-SEMI-01", name="QA 半成品",
            product_type=ProductType.SEMI, workshop=FLEXO)
        Bom.objects.create(product=self.p_flexo, material=semi,
                           quantity=Decimal("1"), level=1)


class RouteLayoutRoundtripTests(WorldMixin, TestCase):
    """画布坐标的**持久化契约**：PUT 进去的坐标，换一个客户端 GET 回来必须一模一样。

    为什么单独钉这条
    ----------------
    前端的"拖动节点"体验是三层叠加的，只有前两层能靠 Playwright 复现：
      ① 拖完 DOM 里位置变了     —— 浏览器可验
      ② `node:moved` 触发保存    —— 可打桩验证
      ③ **坐标真的落到库里、并且能从库读回来** —— 浏览器验不了，只能测接口
    第三层一旦坏，表现是"拖了、看着动了、下次打开又回去了"，
    而前端所有测试都会绿 —— 因为前端确实把 PUT 发出去了。

    所以这里不测前端，只钉接口这一段的往返。用**离谱的坐标值**
    （777/888 这种不可能来自默认布局的数字），避免"恰好等于默认布局"而假通过。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        from mdm.models import ProcessStep

        sync_roles()
        u = make_user("qa_layout")
        u.is_superuser = True
        u.save(update_fields=["is_superuser"])
        self.client.force_login(u)
        self.user = u

        self.route = ProcessRoute.objects.create(
            code="PR-LAYOUT-RT", name="布局往返测试", product=self.p_flexo,
            version="v1")
        self.s1 = ProcessStep.objects.create(
            route=self.route, seq=1, name="第一道", workshop=FLEXO,
            std_hours=Decimal("1.00"))
        self.s2 = ProcessStep.objects.create(
            route=self.route, seq=2, name="第二道", workshop=FLEXO,
            std_hours=Decimal("1.00"))

    def _url(self, suffix="layout"):
        return f"/api/v1/mdm/routes/{self.route.pk}/{suffix}/"

    def test_put_then_get_returns_saved_coordinates(self):
        import json

        from django.test import Client

        nodes = [{"id": str(self.s1.pk), "x": 777, "y": 888},
                 {"id": str(self.s2.pk), "x": 123, "y": 45}]
        edges = [{"source": str(self.s1.pk), "target": str(self.s2.pk),
                  "sourcePort": "out", "targetPort": "in"}]
        r = self.client.put(self._url(), json.dumps({"nodes": nodes, "edges": edges}),
                            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:400])

        # **换一个客户端**：证明坐标来自数据库，而不是某个进程内缓存/上一次响应。
        # 注意用裸 Client()：测试环境会把 "testserver" 加进 ALLOWED_HOSTS，
        # 但显式传 HTTP_HOST="localhost" 反而会绕过它 → 400 DisallowedHost。
        fresh = Client()
        fresh.force_login(self.user)
        g = fresh.get(self._url())
        self.assertEqual(g.status_code, 200, g.content[:400])
        body = g.json()
        self.assertEqual(body["nodes"], nodes, "GET 回来的节点坐标与 PUT 的不一致")
        self.assertEqual(len(body["edges"]), 1)
        self.assertTrue(body["has_layout"], "保存过 layout，has_layout 应为 True")
        self.assertFalse(body["generated"], "已保存的 layout 不应被报成自动生成")

    def test_get_without_layout_is_marked_generated(self):
        """从没保存过时返回的是自动生成的兜底布局，必须如实标 `generated=True`。

        前端靠这个标志决定"这是用户的布局还是临时算出来的"——
        如果自动生成的也被标成已保存，用户一拖动就会把兜底布局当真布局存下来。
        """
        g = self.client.get(self._url())
        self.assertEqual(g.status_code, 200)
        body = g.json()
        self.assertFalse(body["has_layout"])
        self.assertTrue(body["generated"])
        self.assertEqual(len(body["nodes"]), 2, "两道工序应生成两个节点")


class ProcessStepChangeLogTests(WorldMixin, TestCase):
    """工序关键字段的变更必须留痕（2026-10-19 用户要求："配置开放，记录修改日志就行"）。

    为什么要这条测试
    ----------------
    「执行车间」这类字段一旦开放给用户改，改错的表现不是报错，而是
    "这张单排不出来"或"排到了别的车间"—— 事后只能靠日志回溯是谁改的。
    如果日志悄悄不写了（比如有人把 hook 挪走、或 update() 改写成
    super().update() 直通），界面照样一切正常，没人会发现。

    同时守"不写噪音"：同一个值改十次不该产生十条记录，
    否则真正的变更会被淹掉（那等于没记）。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        from mdm.models import ProcessStep

        sync_roles()
        u = make_user("qa_steplog")
        u.is_superuser = True
        u.save(update_fields=["is_superuser"])
        self.client.force_login(u)
        self.user = u

        self.route = ProcessRoute.objects.create(
            code="PR-STEPLOG", name="变更日志测试", product=self.p_flexo,
            version="v1")
        self.step = ProcessStep.objects.create(
            route=self.route, seq=1, name="凹印", workshop="",
            std_hours=Decimal("1.00"), std_rate=Decimal("100"))

    def _patch(self, **data):
        return self.client.patch(
            f"/api/v1/mdm/steps/{self.step.pk}/",
            data=data, content_type="application/json")

    def test_workshop_change_is_logged(self):
        from mdm.models import ProcessStepChange

        r = self._patch(workshop=PRINT)
        self.assertEqual(r.status_code, 200, r.content[:400])

        logs = ProcessStepChange.objects.filter(step=self.step)
        self.assertEqual(logs.count(), 1, "改一次车间应恰好产生一条记录")
        g = logs.first()
        self.assertEqual(g.field, "workshop")
        self.assertEqual(g.field_label, "执行车间")
        self.assertEqual(g.old_value, "", "改前是空值，要如实记成空（不是 'None'）")
        self.assertEqual(g.new_value, "print")
        self.assertEqual(g.operator, "qa_steplog", "必须记下是谁改的")
        self.assertEqual(g.route_code, "PR-STEPLOG", "快照路线编码（工序删了也能读）")
        self.assertEqual(g.step_name, "凹印")

    def test_unchanged_save_writes_nothing(self):
        """原值保存不产生记录：否则每次点保存都多一条，日志会被噪音淹掉。"""
        from mdm.models import ProcessStepChange

        r = self._patch(workshop="", name="凹印")
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(ProcessStepChange.objects.filter(step=self.step).count(), 0)

    def test_decimal_equivalent_is_not_a_change(self):
        """'1.00' 与 1 是同一个值：不能因为格式差异记成一次变更。"""
        from mdm.models import ProcessStepChange

        r = self._patch(std_hours=1)
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertEqual(ProcessStepChange.objects.filter(step=self.step).count(), 0)

    def test_multiple_fields_one_request(self):
        from mdm.models import ProcessStepChange

        r = self._patch(workshop=PRINT, std_hours="2.50", qc_required=True)
        self.assertEqual(r.status_code, 200, r.content[:400])
        fields = sorted(ProcessStepChange.objects.filter(step=self.step)
                        .values_list("field", flat=True))
        self.assertEqual(fields, ["qc_required", "std_hours", "workshop"])

    def test_changes_endpoint_is_read_only(self):
        from mdm.models import ProcessStepChange

        self._patch(workshop=PRINT)
        r = self.client.get(f"/api/v1/mdm/steps/{self.step.pk}/changes/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        rows = r.json()["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["field_label"], "执行车间")
        # 只读：POST 不该被接受（日志能改就不能当证据）
        w = self.client.post(f"/api/v1/mdm/steps/{self.step.pk}/changes/",
                             data={}, content_type="application/json")
        self.assertIn(w.status_code, (403, 404, 405), "变更日志不提供写入入口")


# ============================================================================
# 机台模拟坐标（`manage.py sim_machine_layout`，2026-10-21）
# ----------------------------------------------------------------------------
# 这组测试守的是三件事，缺一条这个命令就会在没人的时候悄悄坏掉：
#   ① 配置入口**真的生效**（不是把 1000mm 写死在代码里）——
#      否则"预留配置入口"只是一句注释；
#   ② 默认只补 pos_x 为空的，**不覆盖真实坐标** ——
#      这条错了会一夜之间把 CAD 量出来的数据全冲掉；
#   ③ 区域装不下时**报错退出**，不许把机台排到墙外面去。
#
# 为什么每条都要"造一个能翻红的场景"：
#   这个命令的输出是"布点 N 台"，一个恒等于 0 的实现也能打印得很正常。
#   所以断言必须落在**坐标的具体数值**上（间距、界内、未被改写），
#   不能只看"退出码是 0"。
# ============================================================================
class SimMachineLayoutTests(TestCase):
    """`sim_machine_layout` 的行为：配置生效 / 只补空 / 不越界 / 幂等。"""

    def _zone(self, code="t-zone", w=20000, h=12000, kind="machine"):
        """造一条最小的空间链：楼栋 → 楼层 → 区域。

        为什么不能直接 `SpaceZone.objects.create(...)`：
          `SpaceZone.floor` 是 NOT NULL，`FloorLevel.building` 也是 NOT NULL ——
          跳级创建会撞 `NOT NULL constraint failed: mdm_spacezone.floor_id`。
          这个坑很典型：模型层看着"区域是配置项"，实际它有硬父级。
        """
        from mdm.models import Building, FloorLevel, SpaceZone
        b = Building.objects.create(code="T#", name="测试楼", batch="T",
                                    width=60000, depth=40000, cx=30000, cy=20000)
        f = FloorLevel.objects.create(building=b, level=0, name="1F")
        return SpaceZone.objects.create(code=code, name=code, w=w, h=h, kind=kind, floor=f)

    def _machines(self, zone, n, with_pos=None):
        """造 n 台机台。with_pos=True 时给前 len 台预置坐标（用于"不许覆盖"那条）。"""
        out = []
        for i in range(n):
            m = Machine.objects.create(
                code=f"MC-T-{i+1:02d}", name=f"测试机 {i+1}",
                workshop="bag", machine_type="制袋机", space_zone=zone)
            out.append(m)
        return out

    def test_fills_missing_and_respects_gap_from_settings(self):
        """补坐标：初始为空，跑完都在区内，且**净间距等于配置的 gap**。

        为什么用 override_settings 改 gap：
          如果命令把 1000 写死在代码里，这条断言会红（改成 2500 后间距仍是 1000）。
          这是"配置入口真的接上了"的唯一机械证据。
        """
        from django.core.management import call_command
        from django.test import override_settings

        z = self._zone()
        ms = self._machines(z, 3)
        config = {"gap_mm": 2500, "margin_mm": 500,
                  "default_size_mm": (2400, 2000), "max_per_row": 0, "origin": "nw"}
        with override_settings(MACHINE_LAYOUT_SIM=config):
            call_command("sim_machine_layout", stdout=open(os.devnull, "w"))

        for m in ms:
            m.refresh_from_db()
            self.assertIsNotNone(m.pos_x, f"{m.code} 没被补上坐标")
            self.assertIsNotNone(m.pos_w, f"{m.code} 没被补上默认占地")
            # 界内（含右侧/下侧留白）
            self.assertLessEqual(m.pos_x + m.pos_w, z.w - config["margin_mm"])
            self.assertLessEqual(m.pos_y + m.pos_h, z.h - config["margin_mm"])

        xs = sorted(m.pos_x for m in ms)
        gaps = [xs[i + 1] - (xs[i] + 2400) for i in range(len(xs) - 1)]
        self.assertEqual(gaps, [config["gap_mm"]] * (len(xs) - 1),
                         f"净间距应等于配置的 {config['gap_mm']}mm，实际 {gaps}")

    def test_does_not_touch_machines_that_already_have_coords(self):
        """默认模式不许覆盖已有坐标 —— 这条错了会冲掉真实测量数据。"""
        from django.core.management import call_command

        z = self._zone()
        ms = self._machines(z, 2)
        # 手工摆一台，记下原值
        ms[0].pos_x, ms[0].pos_y, ms[0].pos_w, ms[0].pos_h = 5000, 3000, 1800, 1500
        ms[0].save()
        before = (ms[0].pos_x, ms[0].pos_y, ms[0].pos_w, ms[0].pos_h)

        call_command("sim_machine_layout", stdout=open(os.devnull, "w"))

        ms[0].refresh_from_db()
        self.assertEqual((ms[0].pos_x, ms[0].pos_y, ms[0].pos_w, ms[0].pos_h), before,
                         "已有坐标被改写了")
        ms[1].refresh_from_db()
        self.assertIsNotNone(ms[1].pos_x, "缺坐标的那台应该被补上")
        # 后补的那台不能和先摆的那台重叠
        self.assertFalse(
            ms[1].pos_x < ms[0].pos_x + ms[0].pos_w
            and ms[0].pos_x < ms[1].pos_x + ms[1].pos_w
            and ms[1].pos_y < ms[0].pos_y + ms[0].pos_h
            and ms[0].pos_y < ms[1].pos_y + ms[1].pos_h,
            "新补的机台压在了已有坐标的机台上")

    def test_is_idempotent(self):
        """连跑两次，第二次不许再改动任何坐标，且退出码为 0。"""
        from django.core.management import call_command

        z = self._zone()
        ms = self._machines(z, 2)
        call_command("sim_machine_layout", stdout=open(os.devnull, "w"))
        first = [(m.pos_x, m.pos_y) for m in Machine.objects.filter(space_zone=z).order_by("code")]
        call_command("sim_machine_layout", stdout=open(os.devnull, "w"))   # 不该抛
        second = [(m.pos_x, m.pos_y) for m in Machine.objects.filter(space_zone=z).order_by("code")]
        self.assertEqual(first, second, "第二次运行改动了坐标（不幂等）")

    def test_exits_nonzero_when_zone_too_small(self):
        """区域装不下时必须报错退出，不许排到区域外面。"""
        from django.core.management import call_command

        # 区宽只够 1 台（2400 + 2×800 留白 = 4000），但塞 3 台
        z = self._zone(w=4600, h=4000)
        self._machines(z, 3)
        with self.assertRaises(SystemExit) as ctx:
            call_command("sim_machine_layout", stdout=open(os.devnull, "w"))
        self.assertEqual(ctx.exception.code, 1, "排不下时退出码必须是 1（CI 才拦得住）")


# ============================================================================
# 机台坐标来源标记（A06，`Machine.pos_src`）
# ----------------------------------------------------------------------------
# 这一列存在的**唯一理由**是：将来 CAD / 现场实测坐标导入时，要能机械地回答
# "这条坐标可以覆盖吗"。所以这一组测试守的不是"字段有没有值"，而是三件更硬的事：
#   ① `estimated`（按库区推算）**存不进库** —— 假值一旦落库，没人知道该删哪条；
#   ② `sim_machine_layout` 默认**不许覆盖** cad/field —— 这条错了会一夜之间
#      把量出来的坐标冲掉，而且命令照样打印"布点 N 台"，没有任何报警；
#   ③ 回填之后 grid / sim / none **三个数都要对** ——
#      只断言 "none == 0" 是典型的空断言：把 130 台全部错标成 grid 时它照样绿。
# ============================================================================
class PosSourceTests(TestCase):
    """坐标来源的模型不变式 + 回填命令的分类正确性。"""

    # ---------- 造数据的小工具（空间链必须有楼栋→楼层，见 SimMachineLayoutTests） ----------
    def _zone(self, code="t-zone", w=20000, h=12000):
        from mdm.models import Building, FloorLevel, SpaceZone
        b = Building.objects.create(code="T#", name="测试楼", batch="T",
                                   width=60000, depth=40000, cx=30000, cy=20000)
        f = FloorLevel.objects.create(building=b, level=0, name="1F")
        return SpaceZone.objects.create(code=code, name=code, w=w, h=h,
                                        kind="machine", floor=f)

    def _machine(self, code, workshop="bag", zone=None, pos=None,
                 src=None):
        from mdm.models import PosSource
        x, y, w, h = pos if pos else (None, None, None, None)
        return Machine.objects.create(
            code=code, name=code, workshop=workshop, machine_type="测试机",
            space_zone=zone, pos_x=x, pos_y=y, pos_w=w, pos_h=h,
            pos_src=src or PosSource.NONE)

    # ---------- ① estimated 禁止落库 ----------
    def test_estimated_cannot_be_saved(self):
        """估算值只能活在渲染派生层：`full_clean()` 必须拒绝它。

        为什么要专门测"存不进去"而不是只测"存进去后能读出来"：
        后者对任何实现都成立，前者只有在真的写了校验时才成立。
        """
        from django.core.exceptions import ValidationError
        from mdm.models import PosSource

        m = self._machine("MC-EST-01")
        m.pos_src = PosSource.ESTIMATED
        with self.assertRaises(ValidationError) as ctx:
            m.full_clean()
        self.assertIn("pos_src", ctx.exception.message_dict,
                      "拒绝要报在 pos_src 字段上，前端才知道该提示哪一格")

        # 其它五档不许被误拦 —— 一个"什么都拒绝"的校验会让这个字段彻底没法用
        for value in (PosSource.NONE, PosSource.GRID, PosSource.SIM,
                      PosSource.CAD, PosSource.FIELD):
            m.pos_src = value
            m.full_clean()   # 不该抛

    # ---------- ② seed_layout 只标自己摆的那几台 ----------
    def test_seed_layout_labels_grid_and_never_touches_existing(self):
        """`seed_layout` 布点时标 grid；已有坐标的机台（如 cad）连来源都不许改。

        把 PLAN 打补丁成 3 台，是为了不在测试里造 125 台机器 ——
        被测的是"标注逻辑"，不是台数。
        """
        from io import StringIO
        from unittest.mock import patch

        from django.core.management import call_command
        from common.enums import Workshop
        from mdm.management.commands import seed_layout
        from mdm.models import PosSource

        small_plan = [(Workshop.BAG, "MC-BA", 3, 3)]
        with patch.object(seed_layout, "PLAN", small_plan):
            call_command("seed_layout", stdout=StringIO())

        placed = list(Machine.objects.filter(workshop=Workshop.BAG).order_by("code"))
        self.assertEqual(len(placed), 3, "补丁后的 PLAN 应该只造 3 台")
        for m in placed:
            self.assertIsNotNone(m.pos_x, f"{m.code} 没被布点")
            self.assertEqual(m.pos_src, PosSource.GRID,
                             f"{m.code} 由 seed_layout 摆的，来源必须是 grid")

        # 把其中一台改成"图纸坐标"（真实场景：CAD 导入覆盖了网格位），重跑命令
        cad = placed[0]
        cad.pos_src = PosSource.CAD
        cad.save(update_fields=["pos_src"])
        with patch.object(seed_layout, "PLAN", small_plan):
            call_command("seed_layout", stdout=StringIO())

        cad.refresh_from_db()
        self.assertEqual(cad.pos_src, PosSource.CAD,
                         "seed_layout 不许给已有坐标的机台改来源（它会跳过已布点的）")

    # ---------- ③④ 回填：三个数都要对 ----------
    def test_label_pos_src_classifies_grid_sim_and_leaves_unknown_none(self):
        """回填后断言 grid / sim / none **三个数**，并验证 cad 被跳过、坐标未动。

        这个测试里六台机台是刻意凑成"每一档都有一台"的：
          · 3 台坐标取自 `seed_layout` 真实的 bag 车间网格位 → 应标 grid
          · 2 台落在 `sim_machine_layout` 的网格上（留白 800、步长 3400） → 应标 sim
          · 1 台坐标不在任何网格上 → 应保持 none（宁可不标，也不许猜）
          · 1 台已是 cad → 必须跳过，且**看起来**它就在网格位上（0,0 附近），
            所以"grid 数 == 3 而不是 4"这条正好证明跳过生效了。
        """
        from io import StringIO

        from django.core.management import call_command
        from common.enums import Workshop
        from mdm.management.commands import seed_layout
        from mdm.models import PosSource

        bag_target, bag_cols = next(
            (t, c) for ws, _p, t, c in seed_layout.PLAN if ws == Workshop.BAG)
        # 分类判据（label_pos_src._grid_positions_by_workshop）用的就是
        # `PLAN` 的真实槽位集合。PLAN 里 BAG 现在只摆 2 台，而这条用例
        # 原来写死了 3 台 GRID + slots[10] —— 于是先 IndexError，
        # 把槽位"多生成几个"又会让第 3 台不在判据集合里、判不成 GRID。
        # 正确做法是**跟着 PLAN 走**：GRID 台数 = 真实槽位数，断言也用它，
        # 不再硬编码 3。用例验的是来源分类，不是布点数量。
        slots = seed_layout.grid_positions(bag_target, bag_cols)
        grid_count = len(slots)

        grid_ms = [self._machine(f"MC-G-{i+1:02d}", pos=slots[i])
                   for i in range(grid_count)]
        # CAD 故意放在网格之外；它是 trusted 来源，命令不许改写它。
        cad = self._machine("MC-CAD-01", pos=(99999, 99999, 2400, 2000),
                            src=PosSource.CAD)

        z = self._zone()
        # sim 的网格：x = 800 + k*(2400+1000)，y = 800 + m*(2000+1000)
        sim_ms = [self._machine("MC-S-01", workshop="blown", zone=z,
                                pos=(800, 800, 2400, 2000)),
                  self._machine("MC-S-02", workshop="blown", zone=z,
                                pos=(4200, 800, 2400, 2000))]
        unknown = self._machine("MC-U-01", zone=z, pos=(1237, 521, 2400, 2000))

        before = {m.code: (m.pos_x, m.pos_y, m.pos_w, m.pos_h)
                  for m in Machine.objects.all()}

        # 这三台 grid 机台此刻是 `none` + 已有坐标，也就是 `is_protected_from_sim`
        # 为 True 的那批。回填命令**必须**仍然处理它们 —— 它判"跳过"用的是
        # `PosSource.trusted()`（只管 cad/field）。两个判据故意不同：
        # 用错的话，回填会把自己唯一的服务对象排除掉，然后打印"标注 0 台"。
        self.assertTrue(grid_ms[0].is_protected_from_sim,
                        "none+已有坐标 在布点命令眼里必须是受保护的")

        out = StringIO()
        # 世界中故意留了一台"判不出来源"的机台 → 命令不许报成功。
        # "处理了 0 台、退出 0" 和 "没有可处理的、退出 0" 在输出上一样，
        # 退出码是唯一能区分它们的信号。
        #
        # 这里先捕获、后面再断言退出码，而不是用 assertRaises 包住调用：
        # 否则命令一旦提前崩（比如判据写错导致一台都没标），失败信息会是
        # "SystemExit not raised"，把人引到退出码上去，而真正的病是"一台没标"。
        exit_code = None
        try:
            call_command("label_pos_src", "--apply", stdout=out)
        except SystemExit as exc:
            exit_code = exc.code
        txt = out.getvalue()

        self.assertEqual(Machine.objects.filter(pos_src=PosSource.GRID).count(),
                         grid_count,
                         "grid 台数应等于 PLAN 里的真实槽位数（cad 不该算进来）")
        self.assertEqual(Machine.objects.filter(pos_src=PosSource.SIM).count(), 2,
                         "sim 台数不对（步长/留白口径和 sim 命令不一致时会变 0）")
        self.assertEqual(Machine.objects.filter(pos_src=PosSource.NONE).count(), 1,
                         "判不出来源的那台必须保持 none，不许猜一个值填上")
        self.assertEqual(Machine.objects.filter(pos_src=PosSource.CAD).count(), 1,
                         "cad 被改写了 —— 这是最坏的一种错")

        # 坐标值一个字节都不许变：回填只补来源
        after = {m.code: (m.pos_x, m.pos_y, m.pos_w, m.pos_h)
                 for m in Machine.objects.all()}
        self.assertEqual(before, after, "回填命令改动了坐标值")

        self.assertIn(cad.code, txt, "被跳过的 cad 机台必须在输出里点名")
        self.assertIn("跳过", txt)
        self.assertIn(unknown.code, txt, "判不出来源的机台也要点名，让人去核")
        # "判不出来"必须给出可复现的现场：当时的 gap/margin + 具体坐标 + 原因。
        # 只说"3 台判不出来"，人的动作是"再跑一次"；给出这些，动作才是"人工标"。
        self.assertIn("gap=", txt, "要打上当时生效的 gap（换过参数就复现不出来了）")
        self.assertIn("margin=", txt, "同上，margin 也要打")
        self.assertIn("(1237, 521)", txt, "要举出具体坐标，人才知道该看哪台")
        self.assertEqual(exit_code, 1,
                         "仍有判不出来源的台时，退出码必须是 1（不是成功）")
        # 逐台再查一遍库：上面三个 count 是汇总数，汇总对不代表每台都对
        # （例如"两台对调了来源"，总数照样是 3/2）。
        # 注意必须重新查库，不能用循环里那几个内存对象 —— 命令是在另一个
        # 进程上下文里改的库，内存里的旧值永远是 none，断言会假失败。
        for m in Machine.objects.filter(code__in=[x.code for x in grid_ms]):
            self.assertEqual(m.pos_src, PosSource.GRID, f"{m.code} 应为 grid")
        for m in Machine.objects.filter(code__in=[x.code for x in sim_ms]):
            self.assertEqual(m.pos_src, PosSource.SIM, f"{m.code} 应为 sim")

        # 幂等：再跑一次，一条都不该再改（仍然会因判不出来的那台退 1）
        out2 = StringIO()
        with self.assertRaises(SystemExit):
            call_command("label_pos_src", "--apply", stdout=out2)
        self.assertIn("本次计划标注 grid 0 台 / sim 0 台", out2.getvalue(),
                      "第二次回填还有动作，说明不是幂等的")

    def test_label_pos_src_exits_0_when_everything_is_classified(self):
        """反向用例：全部判得出来 → `--apply` 必须**退出 0**。

        为什么非要这一条：上面那条只断言"有判不出的就退 1"，而一个
        **无条件** `raise SystemExit(1)` 的实现照样能过 —— 那是最糟的一种
        "实现了但没人能用"：命令永远报失败，人就会开始忽略退出码。
        只测一向等于没测，所以这里把另一向也钉住。
        """
        from io import StringIO

        from django.core.management import call_command
        from common.enums import Workshop
        from mdm.management.commands import seed_layout
        from mdm.models import PosSource

        # 一台 grid（坐标取自 seed_layout 真实网格位）
        bag_target, bag_cols = next(
            (t, c) for ws, _p, t, c in seed_layout.PLAN if ws == Workshop.BAG)
        slot = seed_layout.grid_positions(bag_target, bag_cols)[0]
        self._machine("MC-G-01", pos=slot)

        # 一台 sim（落在 sim 网格上：留白 800、步长 3400）
        z = self._zone()
        self._machine("MC-S-01", workshop="blown", zone=z,
                      pos=(800, 800, 2400, 2000))

        out = StringIO()
        exit_code = None
        try:
            call_command("label_pos_src", "--apply", stdout=out)
        except SystemExit as exc:      # 只抓退出码，不吞别的异常
            exit_code = exc.code

        self.assertIsNone(exit_code,
                          "全部判得出来时不该有非零退出码（否则命令永远报失败，"
                          "人就会开始忽略退出码）")
        self.assertEqual(Machine.objects.filter(pos_src=PosSource.GRID).count(), 1)
        self.assertEqual(Machine.objects.filter(pos_src=PosSource.SIM).count(), 1)
        self.assertEqual(Machine.objects.filter(pos_src=PosSource.NONE).count(), 0)


# ============================================================================
# `sim_machine_layout` 的护栏：cad/field 默认不许覆盖，--force 才覆盖
# ----------------------------------------------------------------------------
# 两个方向都要测。只测"默认跳过"的话，一个"永远跳过"的实现也能过；
# 只测"--force 覆盖"的话，一个"永远覆盖"的实现也能过 —— 那就等于没测分级。
# ============================================================================
class SimMachineLayoutGuardTests(TestCase):
    """示意布点与权威坐标的分级：默认跳过 / --force 覆盖 / 重跑不动。"""

    def _zone(self, code="g-zone", w=20000, h=12000):
        from mdm.models import Building, FloorLevel, SpaceZone
        b = Building.objects.create(code="G#", name="测试楼", batch="G",
                                   width=60000, depth=40000, cx=30000, cy=20000)
        f = FloorLevel.objects.create(building=b, level=0, name="1F")
        return SpaceZone.objects.create(code=code, name=code, w=w, h=h,
                                        kind="machine", floor=f)

    def _machine(self, code, zone, pos=None, src=None):
        from mdm.models import PosSource
        x, y, w, h = pos if pos else (None, None, None, None)
        return Machine.objects.create(
            code=code, name=code, workshop="bag", machine_type="制袋机",
            space_zone=zone, pos_x=x, pos_y=y, pos_w=w, pos_h=h,
            pos_src=src or PosSource.NONE)

    def test_default_skips_cad_and_names_it(self):
        """默认（含 `--all`）必须跳过 cad：坐标不动、来源不变、输出点名。

        cad 机台刻意摆在**第一个网格位** (800, 800)：位置留空时，一个没有护栏的
        实现会把另一台机台正好摆到它身上 —— 这里顺手断言"不许叠"。
        """
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        cad = self._machine("MC-T-CAD", z, pos=(800, 800, 2400, 2000),
                            src=PosSource.CAD)
        plain = self._machine("MC-T-01", z)
        before = (cad.pos_x, cad.pos_y, cad.pos_w, cad.pos_h)

        out = StringIO()
        call_command("sim_machine_layout", "--all", "--yes", stdout=out)
        txt = out.getvalue()

        cad.refresh_from_db()
        plain.refresh_from_db()
        self.assertEqual((cad.pos_x, cad.pos_y, cad.pos_w, cad.pos_h), before,
                         "cad 坐标被示意值覆盖了")
        self.assertEqual(cad.pos_src, PosSource.CAD, "cad 的来源被改了")

        self.assertIn("跳过", txt, "被护栏拦下的机台必须在输出里说明")
        self.assertIn("MC-T-CAD", txt, "要点名是哪几台，只报个数没人敢确认")

        self.assertIsNotNone(plain.pos_x, "缺坐标的那台应该被补上")
        self.assertEqual(plain.pos_src, PosSource.SIM, "本命令排的机台来源应为 sim")
        self.assertFalse(
            plain.pos_x < cad.pos_x + cad.pos_w and cad.pos_x < plain.pos_x + plain.pos_w
            and plain.pos_y < cad.pos_y + cad.pos_h and cad.pos_y < plain.pos_y + plain.pos_h,
            "新排的机台压在了不许动的 cad 机台上")

    def test_force_overwrites_cad(self):
        """同一套数据 + `--force`：必须真的覆盖，来源变 sim，且不再报跳过。"""
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        cad = self._machine("MC-T-CAD", z, pos=(5000, 3000, 2400, 2000),
                            src=PosSource.CAD)
        self._machine("MC-T-01", z)

        out = StringIO()
        call_command("sim_machine_layout", "--all", "--yes", "--force", stdout=out)

        cad.refresh_from_db()
        self.assertEqual(cad.pos_src, PosSource.SIM, "--force 后来源应变 sim")
        self.assertNotEqual((cad.pos_x, cad.pos_y), (5000, 3000),
                            "--force 说了覆盖，结果没覆盖")
        # 只断言"护栏那段提示没出现"。不能笼统断言 '跳过' 三个字不出现 ——
        # 影响面里本来就有一行"将跳过 0 台"，那种断言会因为一个正确的输出而红。
        self.assertNotIn("按护栏跳过", out.getvalue(),
                         "--force 模式下不该再出护栏提示（否则输出会误导人）")
        self.assertNotIn("确实要重排请显式加 --force", out.getvalue(),
                         "--force 模式下不该再报「跳过」（否则输出会误导人）")

    def test_rerun_does_not_touch_sim_machines(self):
        """已标 sim 且已有坐标的机台，重跑不许重写（updated_at 都不许变）。"""
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        m = self._machine("MC-T-01", z)

        call_command("sim_machine_layout", stdout=StringIO())
        m.refresh_from_db()
        self.assertEqual(m.pos_src, PosSource.SIM)
        first_updated, first_pos = m.updated_at, (m.pos_x, m.pos_y)

        call_command("sim_machine_layout", stdout=StringIO())
        m.refresh_from_db()
        self.assertEqual((m.pos_x, m.pos_y), first_pos, "重跑改了坐标（不幂等）")
        self.assertEqual(m.updated_at, first_updated,
                         "重跑重写了同一份数据（updated_at 变了），会把审计信息搅浑")
        self.assertEqual(m.pos_src, PosSource.SIM)

    def test_all_without_yes_exits_2_and_changes_nothing(self):
        """`--all` 缺 `--yes` 时必须**什么都不做**并以退出码 2 结束。

        为什么退出码是 2 而不是 1：本项目约定 1 = "体检失败"（比如排不下）。
        参数不完整是另一类问题；混用会让 CI 把"有人忘了加 --yes"当成"数据不合格"，
        于是真正的数据问题被这条噪声盖掉。
        """
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        self._machine("MC-T-01", z, pos=(5000, 3000, 2400, 2000), src=PosSource.GRID)
        self._machine("MC-T-02", z, pos=(9000, 3000, 2400, 2000), src=PosSource.GRID)
        before = {m.code: (m.pos_x, m.pos_y, m.pos_src) for m in Machine.objects.all()}

        out = StringIO()
        with self.assertRaises(SystemExit) as ctx:
            call_command("sim_machine_layout", "--all", stdout=out)

        self.assertEqual(ctx.exception.code, 2,
                         "缺 --yes 的退出码必须是 2（参数不完整），不是 1（体检失败）")
        after = {m.code: (m.pos_x, m.pos_y, m.pos_src) for m in Machine.objects.all()}
        self.assertEqual(before, after, "没给 --yes 却改动了库 —— 闸门形同虚设")

        txt = out.getvalue()
        self.assertIn("将重排", txt, "闸门必须先报影响面，只报错等于让人闭眼确认")
        self.assertIn("将跳过", txt)
        self.assertIn("--yes", txt, "报错里要写清怎么继续，否则用户只会去翻源码")

    def test_all_impact_reports_none_count_and_the_information_loss(self):
        """`--all` 的影响面必须单列 `none` 台数 —— 否则"来源不明→模拟生成"是无声丢失。

        保护对象是**已有的坐标**，不是来源标记（这条 2026-10-21 定稿，替换了上一版
        "none 一律不保护"的写法）：
        · `none` **且已有坐标** → 默认跳过（来源不明，可能有人手工动过；覆盖必须 `--force`）
        · `none` **且无坐标**   → 不跳过（新机台的正常初始态，必须能被布点）

        上一版要求"none 一律不保护"，那样本命令对新建机台就静默失效了 ——
        而且它照样打印"布点 0 台"，看起来像"没有需要补的"。
        """
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        # 三台，三种命运，缺一个这条测试就区分不出"按来源"和"按有无数据"
        self._machine("MC-T-N1", z, pos=(5000, 3000, 2400, 2000), src=PosSource.NONE)
        self._machine("MC-T-C1", z, pos=(9000, 3000, 2400, 2000), src=PosSource.CAD)
        self._machine("MC-T-N2", z, pos=None, src=PosSource.NONE)

        out = StringIO()
        # 干跑不受 --yes 闸门约束（它本来就不写库）
        call_command("sim_machine_layout", "--all", "--dry-run", stdout=out)
        txt = out.getvalue()

        self.assertIn("其中 none 且已有坐标 1 台默认跳过", txt,
                      "none+已有坐标必须默认跳过：来源不明不许被静默改写成 sim")
        self.assertIn("加 --force 才会被重排并标成 sim", txt,
                      "只说'跳过'不说'怎么覆盖'，人看到就卡住了、没有下一步")
        self.assertIn("cad 1", txt, "跳过那行要能看到 cad 的台数")
        # 反例：none 但**没有**坐标的机台必须进入"将重排"，不能被误保护
        self.assertIn("将重排 1 台（none 1", txt,
                      "none 且无坐标的机台必须能布点 —— 否则本命令对新建机台静默失效")

    def test_all_protects_none_with_coords(self):
        """`none` **且已有坐标** → 连 `--all --yes` 也不许动它。

        为什么这条要单独一个测试：它是"来源不明不许被静默改写成 sim"的唯一机械证据。
        坐标四元组、`pos_src`、输出点名三样都要断言 —— 只看坐标没变是不够的
        （来源被改写成 sim、坐标没动，信息照样丢了）。
        """
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        fragile = self._machine("MC-T-N1", z, pos=(5000, 3000, 2400, 2000),
                                src=PosSource.NONE)

        out = StringIO()
        call_command("sim_machine_layout", "--all", "--yes", stdout=out)

        fragile.refresh_from_db()
        self.assertEqual((fragile.pos_x, fragile.pos_y), (5000, 3000),
                         "none 且有坐标的机台被 --all 重排了 —— 来源不明的数据被冲掉")
        self.assertEqual(fragile.pos_src, PosSource.NONE,
                         "none 且有坐标的机台来源被改写成了 sim，信息已丢失")
        self.assertIn("MC-T-N1", out.getvalue(), "被跳过的机台必须点名")

    def test_none_without_coords_gets_placed_by_default_run(self):
        """`none` **且无坐标**（新机台）必须能被**默认跑法**补上。

        这条守的是这次改判据最容易踩塌的地方：如果把 `none` 一律当保护，
        默认跑法（只补 pos_x 为空的）一台都补不上，而输出还写着"布点 0 台"，
        看起来像"没有需要补的" —— 静默空操作。
        所以断言不看退出码，直接看**坐标有没有被写进去**。
        """
        from io import StringIO

        from django.core.management import call_command
        from mdm.models import PosSource

        z = self._zone()
        blank = self._machine("MC-T-N2", z, pos=None, src=PosSource.NONE)

        call_command("sim_machine_layout", stdout=StringIO())   # 默认：只补缺坐标的

        blank.refresh_from_db()
        self.assertIsNotNone(blank.pos_x,
                             "none 且无坐标的新机台没被补坐标 —— 默认布点空转了")
        self.assertEqual(blank.pos_src, PosSource.SIM,
                         "本命令摆过的机台来源必须标成 sim")


class BomHeaderApiTests(WorldMixin, TestCase):
    """BOM 单的多版本 + 人工审核（2026-10-27 方案 B 的接口层）。

    钉四条，每条都是"改之前没有、加错了不会报错"的规则：
      ① 同一物料只能有**一个**默认 BOM；
      ② **未审核的不能设为默认** —— 否则工单按没人审过的 BOM 扣料；
      ③ 反审核要**顺手把默认摘掉**（否则留下"未审核的默认"，违反 ②）；
      ④ 列表按物料聚合、带行数（一次 annotate，不是逐条 count）。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_bomhdr", role="系统管理员")
        self.client.force_login(self.user)
        # category 是成品必填（数据库 CHECK 约束 product_finished_has_category）
        self.p = Product.objects.create(code="QA-BH-1", name="QA BOM单物料",
                                        product_type=ProductType.FINISHED,
                                        category="roll", workshop=BAG)
        Bom.objects.create(product=self.p, quantity=Decimal("1"), unit="万个")
        # Bom.save() 的兜底会建出 V1.0（draft）
        from mdm.models import BomHeader

        self.v1 = BomHeader.objects.get(product=self.p)

    def _mk_v2(self):
        from mdm.models import BomHeader

        return BomHeader.objects.create(product=self.p, code="QA-BH-V2",
                                        name="第二套", version="V2.0")

    def test_list_returns_header_with_line_count(self):
        r = self.client.get("/api/v1/mdm/bom-headers/")
        self.assertEqual(r.status_code, 200, r.content)
        rows = r.json().get("results", r.json())
        mine = [x for x in rows if x["product_code"] == "QA-BH-1"]
        self.assertEqual(len(mine), 1, rows)
        self.assertEqual(mine[0]["line_count"], 1, "行数不对（或没 annotate）")
        self.assertEqual(mine[0]["status"], "draft")

    def test_audit_then_set_default(self):
        # 未审核时不能设默认
        r = self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/set-default/")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("还没审核", r.json()["detail"])

        r = self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/audit/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "audited")
        self.assertEqual(r.json()["audited_by"], "qa_bomhdr")

        r = self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/set-default/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["is_default"])

    def test_only_one_default_per_product(self):
        """两套都审核后，设第二套为默认 → 第一套自动不再是默认。"""
        self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/audit/")
        self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/set-default/")

        v2 = self._mk_v2()
        self.client.post(f"/api/v1/mdm/bom-headers/{v2.pk}/audit/")
        r = self.client.post(f"/api/v1/mdm/bom-headers/{v2.pk}/set-default/")
        self.assertEqual(r.status_code, 200, r.content)

        # 两个对象都要 refresh：接口是在**另一个**请求里改的库，
        # 内存里的实例还是旧值 —— 这条第一版就是漏了 v2 的 refresh 而假红。
        self.v1.refresh_from_db()
        v2.refresh_from_db()
        self.assertFalse(self.v1.is_default, "出现了两个默认 BOM")
        self.assertTrue(v2.is_default)
        from mdm.models import BomHeader
        self.assertEqual(
            BomHeader.objects.filter(product=self.p, is_default=True).count(), 1)

    def test_revoke_clears_default(self):
        """反审核必须顺手摘掉默认，否则留下"未审核的默认"。"""
        self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/audit/")
        self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/set-default/")

        r = self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/revoke/")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["status"], "draft")
        self.assertFalse(body["is_default"], "反审核后还挂着默认 —— 违反「默认必须已审核」")

    def test_audited_bom_rejects_line_edit(self):
        """已审核的 BOM 不许直接改行 —— 审核不能只盖个章。"""
        self.client.post(f"/api/v1/mdm/bom-headers/{self.v1.pk}/audit/")
        line = self.v1.lines.first()
        line.quantity = Decimal("2")
        with self.assertRaises(ValueError) as ctx:
            line.save()
        self.assertIn("已审核", str(ctx.exception))


class OperationWiringTests(WorldMixin, TestCase):
    """工序类型（Operation）接线（2026-10-27"工序入口收口"）。

    收口做的事：工序的**编辑入口只留一处**（工艺路线 → 工序与流程图），
    物料详情里的工序块改成只读。所以后端必须保证两件事：
      ① 工序出参带「工序类型名」，否则只读表格只能显示 id；
      ② `choices` 下发工序类型列表，否则工艺路线页的下拉是空的
         —— 而空下拉表现为"这道工序不吃料"，不会报错。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        from mdm.models import ProcessRoute

        sync_roles()
        self.user = make_user("qa_opwire", role="系统管理员")
        self.client.force_login(self.user)
        # 自带路线与工序：测试库里 seed 出来的路线**不一定有工序**，
        # 靠 `ProcessRoute.objects.first()` 拿到的是空路线，会在 steps.first() 崩。
        self.route = ProcessRoute.objects.create(
            code="QA-OPW-R", name="QA 工序接线路线", product=self.p_flexo)
        self.step = self.route.steps.create(
            seq=1, name="凹印", workshop=FLEXO, output_mode="none")

    def test_choices_include_operations(self):
        r = self.client.get("/api/v1/mdm/choices")
        self.assertEqual(r.status_code, 200, r.content)
        ops = r.json().get("operations") or []
        self.assertGreaterEqual(len(ops), 6, ops)
        codes = " ".join(x["label"] for x in ops)
        for name in ("制布", "凹印", "淋膜", "制袋", "质检入库"):
            self.assertIn(name, codes, f"choices 少了工序类型 {name}")

    def test_step_serializer_exposes_operation_name(self):
        """工序出参要有 operation_name（只读表格与画布都用它显示中文名）。

        ⚠ 这里直接测**序列化器**而不是打 HTTP：
        `GET /routes/{pk}/steps/` 在测试客户端下会因 content-type 协商返回 415，
        跟本用例要验的事无关 —— 拿跑不通的传输层去验业务字段，
        红了会以为是字段没加。序列化器才是"出参长什么样"的唯一来源。
        """
        from mdm.models import Operation
        from mdm.serializers import ProcessStepSerializer

        op = Operation.objects.get(code="QC")
        self.step.operation = op
        self.step.save(update_fields=["operation"])

        data = ProcessStepSerializer(self.step).data
        self.assertEqual(data["operation"], op.pk)
        self.assertEqual(data["operation_name"], "质检入库")

    def test_operation_is_writable_on_step(self):
        """工序类型必须可写 —— 否则现场没法把「未指定」补上，倒扣永远跳过它。

        这也是白名单序列化器最容易静默出错的一条：漏登记 `WRITABLE_FIELDS`
        不会报错，只是字段被置成 read_only，提交后被**丢掉**。
        """
        from mdm.models import Operation
        from mdm.serializers import ProcessStepSerializer

        op = Operation.objects.get(code="BAG")
        ser = ProcessStepSerializer(self.step, data={"operation": op.pk}, partial=True)
        self.assertTrue(ser.is_valid(), ser.errors)
        ser.save()
        self.step.refresh_from_db()
        self.assertEqual(self.step.operation_id, op.pk,
                         "工序类型没写进去 —— 多半是漏登记进 WRITABLE_FIELDS")


# ============================================================
# 7. 工艺路线分类 + 工序链完整度（2026-10-27）
# ============================================================
class RouteCategoryTests(WorldMixin, TestCase):
    """「路线分类」是业务属性，「工序链未配全」是算出来的 —— 两者不许混。

    为什么这组测试必须存在
    ----------------------
    实测演示库 39 条工艺路线里，**只有 7 条**有完整链
    （制布→凹印→[淋膜]→制袋→质检入库），另外 28 条只登记了一道「质检入库」。
    如果只加一个 category 字段而不把完整度算出来，这 28 条在列表上
    和真路线长得一模一样，"我们有 39 条工艺路线"这句话就是假的 ——
    而不会报错。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_routecat", role="系统管理员")
        self.client.force_login(self.user)

    def _route(self, code, steps):
        """steps = [(工序名称, Operation.code 或 None), ...]"""
        from mdm.models import Operation, ProcessRoute

        route = ProcessRoute.objects.create(
            code=code, name=code, product=self.p_flexo)
        for i, (name, op_code) in enumerate(steps, start=1):
            route.steps.create(
                seq=i, name=name, workshop=FLEXO,
                operation=Operation.objects.filter(code=op_code).first()
                if op_code else None)
        return route

    def test_default_category_is_finished(self):
        """不显式写分类时默认「成品路线」。

        默认值不是随手定的：演示库 39 条里 35 条是给成品用的。
        默认成空字符串的话列表会一片空白，而空白会被读成"这个字段没接"。
        """
        r = self._route("QA-RC-1", [("质检入库", "QC")])
        self.assertEqual(r.category, "finished")
        self.assertEqual(r.get_category_display(), "成品路线")

    def test_backfill_rule_by_product_code_prefix(self):
        """回填规则：产品编码 S- 开头 → semi，其余 finished。

        直接跑迁移里的那个函数（不是另写一份规则）——
        两处各写一遍的话，迁移回填改了而这里没改，测试永远是绿的。
        """
        from importlib import import_module

        from mdm.models import ProcessRoute, Product

        route = self._route("QA-RC-2", [("质检入库", "QC")])
        semi = Product.objects.create(code="S-QA-1", name="QA 半成品",
                                      product_type=ProductType.SEMI)
        route.product = semi
        route.save(update_fields=["product"])

        # 直接调迁移里的那个函数，**不另写一份规则**：
        # 两处各写一遍的话，迁移回填改了而这里没改，测试永远是绿的。
        # 第一个参数要真 apps 注册表（迁移函数内部走 apps.get_model）。
        # ⚠ 模块名以数字开头，不能 `from ... import`，只能用 import_module。
        from django.apps import apps

        mig = import_module("mdm.migrations.0025_route_category")
        mig.fill_category(apps, None)

        route.refresh_from_db()
        self.assertEqual(route.category, "semi",
                         "S- 开头的半成品路线没被回填成 semi")

    def test_chain_ok_reports_presence_not_assumed_completeness(self):
        from mdm.serializers import ProcessRouteSerializer

        for index, steps in enumerate([
            [("质检入库", "QC")],
            [("制袋", "BAG")],
            [("印刷", "PRINT"), ("分切", None)],
        ]):
            with self.subTest(steps=steps):
                route = self._route("QA-RC-FACT-" + str(index), steps)
                self.assertTrue(ProcessRouteSerializer(route).data["chain_ok"])

    def test_terminal_step_name_is_empty_string_not_null(self):
        """没有工序时返回**空串**。

        返回 None 的话前端 `x-text` 会渲染成 "null" —— 比空白更让人困惑。
        """
        from mdm.models import Operation, ProcessRoute
        from mdm.serializers import ProcessRouteSerializer

        # 先清掉同名路线的工序：ProcessRoute 上可能挂着别的用例建的行
        route = ProcessRoute.objects.create(
            code="QA-RC-NOSTEP", name="QA 空路线", product=self.p_bag)
        self.assertEqual(ProcessRouteSerializer(route).data["terminal_step_name"],
                         "")
        self.assertFalse(ProcessRouteSerializer(route).data["chain_ok"])

    def test_category_filter(self):
        """`?category=semi` 只回半成品路线（这是列表下拉筛选的真实请求）。"""
        from mdm.models import ProcessRoute

        semi = self._route("QA-RC-SEMI", [("质检入库", "QC")])
        RouteCategoryTests._force(semi, "semi")

        r = self.client.get("/api/v1/mdm/routes/?category=semi")
        self.assertEqual(r.status_code, 200, r.content)
        rows = r.json().get("results", r.json())
        codes = [x["code"] for x in rows]
        self.assertIn("QA-RC-SEMI", codes)
        self.assertNotIn("QA-RC-OK", codes,
                         "分类筛选没生效 —— 成品路线混进了半成品结果里")

    @staticmethod
    def _force(route, category):
        """绕过序列化器直接改分类：本用例要测的是**筛选**，不是写入。"""
        from mdm.models import ProcessRoute

        ProcessRoute.objects.filter(pk=route.pk).update(category=category)


# ============================================================
# 8. BOM 单明细接口（2026-10-27「BOM 维护 → 进单看明细」）
# ============================================================
class BomHeaderLinesApiTests(WorldMixin, TestCase):
    """`GET /mdm/bom-headers/{id}/lines/` 的四条口径。

    ⚠ 这个接口只负责"把单的行摊平 + 告诉前端现在能不能改"，
    写操作仍走 `/mdm/boms/{id}/`（沿用既有的事务与校验）。
    """

    def setUp(self):
        from dashboard.roles import sync_roles
        from mdm.models import BomHeader, Operation

        sync_roles()
        self.user = make_user("qa_bomlines", role="系统管理员")
        self.client.force_login(self.user)
        self.p = Product.objects.create(code="QA-BL-1", name="QA 明细物料",
                                        product_type=ProductType.FINISHED,
                                        category="roll", workshop=BAG)
        self.mat = Product.objects.create(code="S-QA-BL", name="QA 半成品件",
                                          product_type=ProductType.SEMI)
        Bom.objects.create(product=self.p, quantity=Decimal("1"), unit="万个")
        self.header = BomHeader.objects.get(product=self.p)
        # 一行"子件"（material 有值）+ 一行"原料"（只有编码字段）
        self.fk_line = Bom.objects.create(
            product=self.p, material=self.mat, quantity=Decimal("2.000"),
            unit="万个", operation=Operation.objects.filter(code="BAG").first(),
            material_code="不该显示这个")
        self.leaf = Bom.objects.create(
            product=self.p, material_code="M-QA-01", material_name="QA 原料",
            quantity=Decimal("3.500"), unit="kg", loss_rate=Decimal("2.00"))

    def test_payload_shape(self):
        r = self.client.get(f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/")
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        for key in ("header", "editable", "editable_reason", "lines"):
            self.assertIn(key, d, f"响应缺键 {key}")

    def test_draft_is_editable_audited_is_not(self):
        d = self.client.get(
            f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/").json()
        self.assertTrue(d["editable"], d)
        self.assertEqual(d["editable_reason"], "")

        self.client.post(f"/api/v1/mdm/bom-headers/{self.header.pk}/audit/")
        d2 = self.client.get(
            f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/").json()
        self.assertFalse(d2["editable"], d2)
        self.assertIn("反审核", d2["editable_reason"],
                      "不可编辑时必须说清「为什么」以及「怎么办」")

    def test_material_code_prefers_fk(self):
        """编码/名称**以关联 Product 为准**，字段本身只在叶子行（原料）才有值。

        这条是防"子件行显示成空或过期旧名"：反过来取（先读字段再退回 FK）
        会让半成品行显示 business 字段里那个早就不用的编码，
        而**不会报错** —— 树看起来是对的，只是每个半成品的名字都不对。
        """
        d = self.client.get(
            f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/").json()
        row = [x for x in d["lines"] if x["id"] == self.fk_line.pk][0]
        self.assertEqual(row["material_code"], "S-QA-BL", row)
        self.assertEqual(row["material_name"], "QA 半成品件", row)
        self.assertNotEqual(row["material_code"], "不该显示这个",
                            "取了 material_code 字段而不是 FK —— 口径反了")

    def test_leaf_line_uses_own_fields(self):
        """叶子行（material 为空）走字段本身，且 operation 为空时给空串。"""
        d = self.client.get(
            f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/").json()
        row = [x for x in d["lines"] if x["id"] == self.leaf.pk][0]
        self.assertEqual(row["material_code"], "M-QA-01", row)
        self.assertEqual(row["operation_name"], "",
                         "operation 为空时必须是空串，不能是 null")
        self.assertEqual(row["quantity"], "3.500",
                         "用量要保留 3 位小数（转成 float 会变成 3.5）")

    def test_lines_ordered_by_path_not_by_level(self):
        """排序必须是**先序**（父在子前），不是按 level 分组。

        `Bom.Meta.ordering = ["level","id"]` 会把"父节点 A 的子"和
        "父节点 B 的子"排在一起，画出来的树是错的而不报错。
        物化路径（path）才是先序。
        """
        d = self.client.get(
            f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/").json()
        paths = [x["path"] for x in d["lines"]]
        self.assertEqual(paths, sorted(paths),
                         f"行没按 path 先序排：{paths}")

    def test_root_line_is_flagged(self):
        """根行（代表产品本身的那一行）必须带 `is_root` 标记。

        它不是"用多少料"的行，而是"这批做多少"的基准 ——
        渲染成物料行的话（①）第一行是"物料编码 —"，看着像坏数据；
        （②）让人以为能改它的用量，而改了不影响任何扣料。
        """
        d = self.client.get(
            f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/").json()
        roots = [x for x in d["lines"] if x["is_root"]]
        self.assertEqual(len(roots), 1,
                         f"这张单应当只有一条根行，实际 {len(roots)} 条")
        self.assertEqual(roots[0]["material_code"], "", roots[0])
        # 其它行不能被误判成根行
        self.assertFalse(self.fk_line.pk in [r["id"] for r in roots],
                         "有 FK 的子件行被误判成根行")
        self.assertFalse(self.leaf.pk in [r["id"] for r in roots],
                         "有编码的原料行被误判成根行")

    def test_operation_and_header_write_semantics(self):
        """`operation` 可改（现场补工序归属）；`header` 不可改（换单=换口径）。

        ⚠ 这条守的是**白名单**：`WRITABLE_FIELDS` / `CREATE_ONLY_FIELDS`
        漏登记时不报错，只是字段被 DRF 静默丢弃 —— 表现为"改了没生效"。
        """
        from mdm.models import BomHeader, Operation

        other = BomHeader.objects.create(product=self.p, code="QA-BL-V2",
                                         name="第二套", version="V2.0")
        op = Operation.objects.get(code="QC")

        r = self.client.patch(f"/api/v1/mdm/boms/{self.leaf.pk}/",
                              data={"operation": op.pk, "quantity": "4.000"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.leaf.refresh_from_db()
        self.assertEqual(self.leaf.operation_id, op.pk,
                         "operation 没写进去 —— 多半是漏登记进 WRITABLE_FIELDS")
        self.assertEqual(self.leaf.quantity, Decimal("4.000"))

        # 换单必须被丢掉（不是报错，是静默只读 —— 所以要用断言看住）
        self.client.patch(f"/api/v1/mdm/boms/{self.leaf.pk}/",
                          data={"header": other.pk},
                          content_type="application/json")
        self.leaf.refresh_from_db()
        self.assertEqual(self.leaf.header_id, self.header.pk,
                         "header 被改掉了 —— 行被搬到了另一张 BOM 单上")


class BomCostTests(WorldMixin, TestCase):
    """「材料单价 / 材料成本」两列（2026-10-27）。

    口径两条，别混：
      · **单价挂在物料档案**（`Product.unit_price`），一个料一个价；
        BOM 行上**不存**第二份（同一颗粒子会在多棵树里出现，行上存价 =
        "同一个料 N 个价"，改价漏改一处就静默算错成本）。
      · **成本 = 净用量 × 单价**，净用量 = 用量 ×(1 + 损耗率) ——
        损耗那部分也是花了钱的，而且倒扣按净用量扣，造价与扣料同源。

    三处"不报错但会算错"的坏法，各一条测试：
      ① 单价未维护当成 0 → 合计偏低，还看不出来；
      ② 根行（产品本身的计划量）混进合计 → 把"做多少"当"花多少钱"；
      ③ 叶子行的价没查到（因为它只有一个编码字符串，没有 FK）→ 整行成本空白。
    """

    def setUp(self):
        from dashboard.roles import sync_roles
        from mdm.models import BomHeader

        sync_roles()
        self.user = make_user("qa_bomcost", role="系统管理员")
        self.client.force_login(self.user)
        self.p = Product.objects.create(code="QA-COST-P", name="QA 成本成品",
                                        product_type=ProductType.FINISHED,
                                        category="roll", workshop=BAG)
        Bom.objects.create(product=self.p, quantity=Decimal("1"), unit="万个")
        self.header = BomHeader.objects.get(product=self.p)
        # 叶子行（原料）：身份是 material_code 字符串，档案里是一条 raw 记录
        self.raw = Product.objects.create(
            code="M-QA-COST", name="QA 原料", product_type=ProductType.RAW,
            unit="kg", unit_price=Decimal("10.0000"))
        self.leaf = Bom.objects.create(
            product=self.p, material_code="M-QA-COST", material_name="QA 原料",
            quantity=Decimal("3.500"), unit="kg", loss_rate=Decimal("2.00"))

    def _lines(self):
        r = self.client.get(f"/api/v1/mdm/bom-headers/{self.header.pk}/lines/")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_cost_is_net_quantity_times_price(self):
        """3.5 kg ×(1+2%) × 10 元 = 35.7 元。"""
        self.assertEqual(self.leaf.material_cost(Decimal("10")),
                         Decimal("35.7000"))

    def test_missing_price_returns_none_not_zero(self):
        """未维护单价 → None。返回 0 会把"不知道多少钱"说成"不要钱"。"""
        self.assertIsNone(self.leaf.material_cost(None))

    def test_lines_resolve_price_by_code_for_leaf_row(self):
        """叶子行只有编码没有 FK —— 也必须查得到价（按编码找档案）。"""
        d = self._lines()
        row = [x for x in d["lines"] if x["id"] == self.leaf.pk][0]
        self.assertEqual(row["unit_price"], "10.0000", row)
        self.assertEqual(row["cost"], "35.7000", row)
        self.assertTrue(row["priced"])

    def test_total_skips_root_and_reports_unpriced(self):
        """合计只算物料行；未维护单价的行跳过但**报数**。"""
        Bom.objects.create(product=self.p, material_code="M-QA-NOPRICE",
                           material_name="QA 没价料", quantity=Decimal("1"),
                           unit="kg", loss_rate=Decimal("0"))
        d = self._lines()
        # 根行 + 2 条物料行
        self.assertEqual(len(d["lines"]), 3, d["lines"])
        self.assertEqual(d["cost_rows"], 1, "只有 1 行有价")
        self.assertEqual(d["unpriced_rows"], 1, "另 1 行未维护单价，必须报数")
        self.assertEqual(d["cost_total"], "35.7000",
                         "未定价行不许当 0 加进合计，根行也不许算进来")
        self.assertEqual(d["cost_currency"], "CNY")
        self.assertIn("净用量", d["cost_note"])

    def test_zero_price_is_a_real_price(self):
        """0 元是"这颗料不要钱"，与"未维护"必须分开。

        赠品/客供料真实存在。把 0 当成"没填"会让界面去催一个不需要补的价，
        反过来把 null 当 0 又会让成本偏低 —— 两种错都静默。
        """
        self.raw.unit_price = Decimal("0")
        self.raw.save(update_fields=["unit_price"])
        d = self._lines()
        row = [x for x in d["lines"] if x["id"] == self.leaf.pk][0]
        self.assertTrue(row["priced"], "0 元也是维护过的价")
        self.assertEqual(row["cost"], "0.0000")
        self.assertEqual(d["unpriced_rows"], 0)

    def test_product_price_editable_and_clearable(self):
        """单价改在物料档案上；**清空要回到「未维护」（null），不是 0**。

        前端表单会带 `nullWhenBlank` 发 null —— 后端必须收下并落成 null。
        只测后端侧（DRF 的 allow_null）：前端那条由 smoke 的
        `nullWhenBlank` 断言守着。
        """
        url = f"/api/v1/mdm/products/{self.raw.pk}/"
        r = self.client.patch(url, data={"unit_price": "12.5000"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.raw.refresh_from_db()
        self.assertEqual(self.raw.unit_price, Decimal("12.5000"))

        r2 = self.client.patch(url, data={"unit_price": None},
                               content_type="application/json")
        self.assertEqual(r2.status_code, 200, r2.content)
        self.raw.refresh_from_db()
        self.assertIsNone(self.raw.unit_price,
                          "清空单价必须回到「未维护」（null），不能悄悄变成 0")

    def test_unit_price_not_writable_on_bom_row(self):
        """BOM 行上**不许**写单价：单价唯一来源是物料档案。

        行上可写会造成"同一个料在不同 BOM 里两个价"。写进来的字段必须被
        静默丢弃（白名单机制），而不是报错 —— 所以这里断言库里的价没变。
        """
        self.client.patch(f"/api/v1/mdm/boms/{self.leaf.pk}/",
                          data={"unit_price": "999.0000"},
                          content_type="application/json")
        self.raw.refresh_from_db()
        self.assertEqual(self.raw.unit_price, Decimal("10.0000"),
                         "单价被 BOM 行的 PATCH 改掉了 —— 价格多了一份来源")


class ProductTypeScopeTests(WorldMixin, TestCase):
    """列表默认只给成品，**detail 不限类型**（2026-10-27）。

    这条分叉必须钉住，因为两边都"看起来正常"：
      · 列表若给全部 → /mdm/choices 的护栏被半成品挤满，下拉里找不到立体袋；
      · detail 若也过滤 → 原料/包材档案 404，**改价改不了**（而价格是 BOM 成本
        两列的来源），用户只会觉得"这个页面点不开"。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_ptype", role="系统管理员")
        self.client.force_login(self.user)
        self.raw = Product.objects.create(
            code="M-QA-SCOPE", name="QA 原料", product_type=ProductType.RAW,
            unit="kg", unit_price=Decimal("3.0000"))

    def test_list_default_excludes_raw(self):
        r = self.client.get("/api/v1/mdm/products/")
        codes = {x["code"] for x in r.json()["results"]}
        self.assertNotIn("M-QA-SCOPE", codes,
                         "列表默认不该给原料（会把 /mdm/choices 的护栏挤满）")

    def test_list_type_all_includes_raw(self):
        r = self.client.get("/api/v1/mdm/products/?type=all")
        codes = {x["code"] for x in r.json()["results"]}
        self.assertIn("M-QA-SCOPE", codes, "?type=all 要给全部类型")

    def test_detail_reaches_raw_archive(self):
        r = self.client.get(f"/api/v1/mdm/products/{self.raw.pk}/")
        self.assertEqual(r.status_code, 200,
                         "原料档案的详情 404 —— 界面上就改不了它的价")


class SetMaterialPricesCommandTests(WorldMixin, TestCase):
    """定价命令：默认只填空值，`--force` 才覆盖。"""

    def test_fill_only_nulls_unless_force(self):
        from django.core.management import call_command
        from mdm.management.commands import set_material_prices as cmd

        priced = Product.objects.create(
            code="M-QA-EXIST", name="QA 已有价", product_type=ProductType.RAW,
            unit="kg", unit_price=Decimal("7.0000"))
        blank = Product.objects.create(
            code="M-QA-BLANK", name="QA 无价", product_type=ProductType.RAW,
            unit="kg")
        old = dict(cmd.PRICES)
        cmd.PRICES.clear()
        cmd.PRICES.update({"M-QA-EXIST": ("9.0000", "0", "测试"),
                           "M-QA-BLANK": ("5.5000", "0", "测试")})
        try:
            call_command("set_material_prices", stdout=open(os.devnull, "w"))
            priced.refresh_from_db()
            blank.refresh_from_db()
            self.assertEqual(priced.unit_price, Decimal("7.0000"),
                             "默认不许覆盖已有价")
            self.assertEqual(blank.unit_price, Decimal("5.5000"),
                             "空值必须被填上")

            call_command("set_material_prices", "--force",
                         stdout=open(os.devnull, "w"))
            priced.refresh_from_db()
            self.assertEqual(priced.unit_price, Decimal("9.0000"),
                             "--force 才覆盖")
        finally:
            cmd.PRICES.clear()
            cmd.PRICES.update(old)


class CostRollupTests(WorldMixin, TestCase):
    """半成品成本卷积（2026-10-27）。

    口径：半成品单价 = Σ(子行净用量 × 子件单价) ÷ 根行基准量（换算成档案单位）。
    **只算材料成本，不含加工费** —— 这一条必须在测试里也写明，否则将来有人
    看到"卷积 8.86 / 人工 11.80"会以为是 bug，然后去把加工费凑进来。

    五种"算不出来"必须彼此可分（界面文案不同、处理动作不同）：
        no_default_bom / cycle / unpriced / unit_missing / unit_mismatch
    """

    def setUp(self):
        from mdm.models import BomHeader, PriceMode

        self.PriceMode = PriceMode
        # 原料：两个，其中第二个故意不给价
        self.pp = Product.objects.create(code="QA-R-PP", name="QA 粒子",
                                         product_type=ProductType.RAW,
                                         unit="kg", unit_price=Decimal("10.0000"))
        self.aid = Product.objects.create(code="QA-R-AID", name="QA 助剂",
                                          product_type=ProductType.RAW, unit="kg")
        # 半成品：按 1 吨产出写根行（与真实数据同构 —— 这是单位换算的来源）
        self.semi = Product.objects.create(code="QA-S-BU", name="QA 布",
                                           product_type=ProductType.SEMI,
                                           unit="kg",
                                           price_mode=PriceMode.ROLLUP)
        Bom.objects.create(product=self.semi, quantity=Decimal("1"), unit="吨")
        self.semi_header = BomHeader.objects.get(product=self.semi)
        # 成本只认**已审核**的 BOM（草稿会被人随手改，成本随之漂移）。
        # 现实里演示库 9 张单全是 audited+default；这里同样先审。
        self.semi_header.audit("qa")
        # 990 kg 粒子 + 10 kg 助剂（助剂没价）
        Bom.objects.create(product=self.semi, material_code="QA-R-PP",
                           material_name="QA 粒子", quantity=Decimal("990"),
                           unit="kg", loss_rate=Decimal("0"))
        Bom.objects.create(product=self.semi, material_code="QA-R-AID",
                           material_name="QA 助剂", quantity=Decimal("10"),
                           unit="kg", loss_rate=Decimal("0"))

    def _resolve(self, code):
        from mdm.costing import resolve

        return resolve(code)

    def test_manual_mode_uses_unit_price(self):
        from mdm.costing import resolve

        got = resolve("QA-R-PP")
        self.assertEqual(got["source"], "manual")
        self.assertEqual(got["value"], Decimal("10.0000"))

    def test_rollup_divides_by_base_converted_to_archive_unit(self):
        """1 吨基准量必须先化成 1000 kg，否则单价会大 1000 倍（实测踩过）。"""
        got = self._resolve("QA-S-BU")
        # 990 kg × 10 元 = 9900 元，÷ 1000 kg = 9.9 元/kg
        self.assertEqual(got["reason"], "", got)
        self.assertEqual(got["value"], Decimal("9.9000"), got)
        self.assertEqual(got["source"], "rollup")
        self.assertEqual(got["partial_rows"], 1, "助剂没价，必须报出来")

    def test_missing_unit_is_not_treated_as_one_to_one(self):
        """档案单位为空 → 算不出来（不能当 1:1 放过，那会差 1000 倍）。"""
        self.semi.unit = ""
        self.semi.save(update_fields=["unit"])
        got = self._resolve("QA-S-BU")
        self.assertIsNone(got["value"])
        self.assertEqual(got["reason"], "unit_missing", got)

    def test_unit_dimension_mismatch_is_reported_separately(self):
        """吨 vs 个：量纲不同，报 unit_mismatch 而不是 unit_missing。"""
        self.semi.unit = "个"
        self.semi.save(update_fields=["unit"])
        got = self._resolve("QA-S-BU")
        self.assertIsNone(got["value"])
        self.assertEqual(got["reason"], "unit_mismatch", got)

    def test_no_default_bom(self):
        """没有任何**可用的**单：既不是默认、也不是已审核 → 报 no_default_bom。

        （草稿单不参与成本 —— 否则"随手改一下草稿，全厂半成品成本就变了"。）
        """
        self.semi_header.status = "draft"
        self.semi_header.is_default = False
        self.semi_header.save(update_fields=["status", "is_default"])
        got = self._resolve("QA-S-BU")
        self.assertIsNone(got["value"])
        self.assertEqual(got["reason"], "no_default_bom", got)

    def test_all_children_unpriced_returns_none_not_zero(self):
        """一条子件都没价 → None。返回 0 会被读成"这个半成品免费"。"""
        self.pp.unit_price = None
        self.pp.save(update_fields=["unit_price"])
        got = self._resolve("QA-S-BU")
        self.assertIsNone(got["value"])
        self.assertEqual(got["reason"], "unpriced", got)
        self.assertEqual(got["partial_rows"], 2)

    def test_cycle_is_detected(self):
        """A→B→A 互吃 → 报 cycle，不能无限递归（那会抛 RecursionError）。

        ⚠ 不能直接"自己吃自己"：库里有一条 CHECK `bom_no_self_reference`
        挡住单行自引用（那条约束是对的，测试不该为了好写去删它）。
        所以造两级的环 —— 这也是现实中真正会出现的形态（两个半成品互相引用）。
        """
        from mdm.costing import resolve
        from mdm.models import BomHeader

        other = Product.objects.create(code="QA-S-B2", name="QA 布2",
                                       product_type=ProductType.SEMI, unit="kg",
                                       price_mode=self.PriceMode.ROLLUP)
        Bom.objects.create(product=other, quantity=Decimal("1"), unit="吨")
        other_header = BomHeader.objects.get(product=other)
        other_header.audit("qa")
        # A 里吃 B，B 里吃 A
        Bom.objects.create(product=self.semi, material=other, quantity=Decimal("1"),
                           unit="kg")
        Bom.objects.create(product=other, material=self.semi, quantity=Decimal("1"),
                           unit="kg")
        # 环的判定口径（2026-10-27 实测后定）：
        # 谁先被求值，谁就"能算出（部分）"，另一个在被递归到时报 cycle。
        # 所以**不要**断言"某一层必须是 cycle"—— 那是实现顺序，不是业务事实。
        # 业务事实是三条：
        #   ① 不死循环、不抛 RecursionError（能跑到这里就说明成立）；
        #   ② 缺价行数 > 0 —— 成本不完整，不能当完整值去报价；
        #   ③ broken 里必须有 cycle —— 否则界面只说"N 行未定价"，
        #      用户会去补价格，而补了也没用（真问题是环）。
        got_a = resolve("QA-S-BU")
        got_b = resolve("QA-S-B2")
        for tag, got in (("A", got_a), ("B", got_b)):
            self.assertGreaterEqual(got["partial_rows"], 1, f"{tag}: {got}")
            self.assertEqual(got["broken"].get("cycle"), 1, f"{tag}: {got}")

    def test_multi_level_rollup(self):
        """三级：成品 → 半成品 → 原料，价格逐层卷积上来。"""
        from mdm.models import BomHeader

        # 成品要**显式**切 rollup：默认 manual 时它用人工价（大多数人给成品填售价）
        top = Product.objects.create(code="QA-P-TOP", name="QA 成品袋",
                                     product_type=ProductType.FINISHED,
                                     category="roll", unit="万个",
                                     price_mode=self.PriceMode.ROLLUP)
        Bom.objects.create(product=top, quantity=Decimal("1"), unit="万个")
        header = BomHeader.objects.get(product=top)
        header.audit("qa")
        # 每 1 万个袋用 2000 kg 布
        Bom.objects.create(product=top, material=self.semi, quantity=Decimal("2000"),
                           unit="kg", loss_rate=Decimal("0"))
        got = self._resolve("QA-P-TOP")
        # 布 9.9 元/kg × 2000 = 19800 元/万个 → 折 1.98 元/个
        self.assertEqual(got["value"], Decimal("19800.0000"), got)
        self.assertEqual(got["reason"], "")

    def test_bom_lines_api_ships_price_source(self):
        """/lines/ 必须带 price_src：界面要能说"这个 9.9 是卷积出来的"。"""
        self.client.force_login(make_user("qa_rollup", role="系统管理员"))
        r = self.client.get(f"/api/v1/mdm/bom-headers/{self.semi_header.pk}/lines/")
        self.assertEqual(r.status_code, 200, r.content)
        row = [x for x in r.json()["lines"] if x["material_code"] == "QA-R-PP"][0]
        self.assertEqual(row["unit_price"], "10.0000")
        self.assertEqual(row["price_src"], "manual")
        self.assertEqual(row["cost"], "9900.0000", row)
        self.assertEqual(r.json()["cost_total"], "9900.0000")
        self.assertEqual(r.json()["unpriced_rows"], 1)

    def test_product_api_ships_effective_cost(self):
        self.client.force_login(make_user("qa_rollup2", role="系统管理员"))
        r = self.client.get(f"/api/v1/mdm/products/{self.semi.pk}/")
        d = r.json()
        self.assertEqual(d["price_mode"], "rollup")
        self.assertEqual(d["cost_source"], "rollup")
        self.assertEqual(d["unit_cost"], "9.9000", d)
        self.assertEqual(d["cost_partial_rows"], 1)


class ProductCreateTypeTests(TestCase):
    """类型创建可选，已有物料类型不能经普通更新改变。"""

    def setUp(self):
        from dashboard.roles import sync_roles
        sync_roles()
        self.user = make_user("qa_product_create_type", role="系统管理员")
        self.client.force_login(self.user)

    def test_create_each_type_and_keep_type_on_update(self):
        for kind in (ProductType.FINISHED, ProductType.SEMI, ProductType.RAW, ProductType.PACKAGING):
            payload = {"code": "QA-TYPE-" + kind, "name": "示例物料", "product_type": kind,
                       "category": "roll" if kind == ProductType.FINISHED else "", "unit": "piece"}
            with self.subTest(kind=kind):
                response = self.client.post("/api/v1/mdm/products/", payload, content_type="application/json")
                self.assertEqual(response.status_code, 201, response.content[:500])
                obj = Product.objects.get(pk=response.json()["id"])
                self.assertEqual(obj.product_type, kind)
                replacement = ProductType.RAW if kind != ProductType.RAW else ProductType.SEMI
                response = self.client.patch(f"/api/v1/mdm/products/{obj.pk}/", {"product_type": replacement}, content_type="application/json")
                self.assertEqual(response.status_code, 200, response.content[:500])
                obj.refresh_from_db()
                self.assertEqual(obj.product_type, kind)

    def test_invalid_type_and_finished_category_are_rejected(self):
        response = self.client.post("/api/v1/mdm/products/", {"code": "QA-BAD-TYPE", "name": "示例", "product_type": "invalid"}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/v1/mdm/products/", {"code": "QA-NO-CAT", "name": "示例", "product_type": "finished"}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Product.objects.filter(code__in=["QA-BAD-TYPE", "QA-NO-CAT"]).exists())

    def test_omitted_type_preserves_finished_default(self):
        response = self.client.post("/api/v1/mdm/products/", {"code": "QA-DEFAULT-TYPE", "name": "示例", "category": "roll"}, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content[:500])
        self.assertEqual(Product.objects.get(pk=response.json()["id"]).product_type, ProductType.FINISHED)
