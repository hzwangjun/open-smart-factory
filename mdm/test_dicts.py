"""产品分类 / 计量单位改由**数据字典**驱动：可维护、且与产品档案同一数据源。

本轮要消灭的"割裂"有三个具体形态，每个都对应下面一组用例：
  1. 页面上能看到分类清单，却改不了（因为读的是代码枚举）
  2. 枚举与字典各存一份清单，改了一处另一处不动（`uom` 就漏了 `kg`）
  3. 删掉一个正在被产品使用的分类 —— 那批产品变成"字典里查不到的孤儿码"，
     界面上显示裸码，而所有列表和统计照常跑，不报任何错
"""

from decimal import Decimal

from django.apps import apps as django_apps
from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase

from common.models import DictItem, DictType
from mdm.models import Product, ProductCategory, ProductType


def _mk_dicts():
    """建两份业务字典（与 seed_dicts 的口径一致：is_system=False）。"""
    cat = DictType.objects.create(code="product_category", name="产品类别",
                                  is_system=False)
    uom = DictType.objects.create(code="uom", name="计量单位", is_system=False)
    for i, (code, label) in enumerate(
            [(c.value, c.label) for c in ProductCategory], start=1):
        DictItem.objects.create(dict_type=cat, code=code, label=label,
                               sort_no=i, is_active=True)
    from mdm.models import Uom

    for i, (code, label) in enumerate([(u.value, u.label) for u in Uom], start=1):
        DictItem.objects.create(dict_type=uom, code=code, label=label,
                               sort_no=i, is_active=True)
    return cat, uom


def _user(role="系统管理员"):
    from dashboard.roles import sync_roles

    sync_roles()
    u = User.objects.create_user("qa_dict_admin", password="x", is_staff=True)
    u.groups.add(Group.objects.get(name=role))
    return u


class DictDrivenProductTests(TestCase):
    """分类/单位以字典为唯一事实源。"""

    def setUp(self):
        self.cat, self.uom = _mk_dicts()
        self.user = _user()
        # 删除引用校验用例需要先有删除权限，才能到达业务规则。
        self.user.user_permissions.add(Permission.objects.get(content_type__app_label="common", codename="delete_dictitem"))
        self.client.force_login(self.user)
        self.finished = Product.objects.create(
            code="QA-D-P1", name="测试成品", category="vest",
            product_type=ProductType.FINISHED, unit="piece")

    # ---------- ① 字典项可增删改，产品档案立刻跟着变 ----------
    def test_dict_item_crud_and_product_payload_uses_it(self):
        """改字典显示名 → 产品档案接口立刻返回新名（同一数据源）。"""
        item = DictItem.objects.get(dict_type=self.cat, code="vest")
        item.label = "背心袋（新名）"
        item.save(update_fields=["label"])

        r = self.client.get(f"/api/v1/mdm/products/{self.finished.pk}/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["category_display"], "背心袋（新名）",
                         "产品档案没跟着字典走 —— 说明显示名还有第二个来源")

    def test_new_dict_item_is_selectable_immediately(self):
        """字典里新增一个分类，产品立刻可以选它（choices 已被移除）。"""
        DictItem.objects.create(dict_type=self.cat, code="newbag",
                                label="新袋型", sort_no=99)
        r = self.client.patch(f"/api/v1/mdm/products/{self.finished.pk}/",
                              {"category": "newbag"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.finished.refresh_from_db()
        self.assertEqual(self.finished.category, "newbag")

    def test_unknown_category_rejected_with_readable_message(self):
        """字典里没有的分类 → 400 并指路（不是 save 时报 500）。"""
        r = self.client.patch(f"/api/v1/mdm/products/{self.finished.pk}/",
                              {"category": "nope"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        detail = str(r.json())
        self.assertIn("不在数据字典里", detail)
        self.assertIn("产品分类", detail)

    def test_unknown_unit_rejected(self):
        r = self.client.patch(f"/api/v1/mdm/products/{self.finished.pk}/",
                              {"unit": "parsec"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("不在数据字典里", str(r.json()))

    # ---------- ② 被引用时不许删，且点名是哪些产品 ----------
    def test_cannot_delete_category_in_use(self):
        r = self.client.delete(
            f"/api/v1/common/dict-items/{DictItem.objects.get(dict_type=self.cat, code='vest').pk}/")
        self.assertEqual(r.status_code, 400, r.content[:300])
        detail = r.json()["detail"]
        self.assertIn("1 个产品在用", detail)
        self.assertIn("QA-D-P1", detail)          # 点名到具体产品
        self.assertIn("停用", detail)              # 给出可执行的下一步
        self.assertTrue(
            DictItem.objects.filter(dict_type=self.cat, code="vest").exists(),
            "被引用的分类竟然被删掉了")

    def test_can_delete_unused_category(self):
        """没被引用的分类可以删（业务方要能清理，不能一律禁删）。"""
        item = DictItem.objects.create(dict_type=self.cat, code="unused",
                                       label="没人用的袋型", sort_no=100)
        r = self.client.delete(f"/api/v1/common/dict-items/{item.pk}/")
        self.assertEqual(r.status_code, 204, r.content[:300])
        self.assertFalse(DictItem.objects.filter(pk=item.pk).exists())

    def test_inactive_item_still_translates(self):
        """停用项不进下拉，但历史数据仍要能翻出名字（不能显示裸码）。"""
        item = DictItem.objects.get(dict_type=self.cat, code="vest")
        item.is_active = False
        item.save(update_fields=["is_active"])
        r = self.client.get(f"/api/v1/mdm/products/{self.finished.pk}/")
        self.assertEqual(r.json()["category_display"], "背心袋")

    # ---------- ③ 页面接口（/mdm/enums）改读字典 ----------
    def test_enums_endpoint_reads_dict(self):
        DictItem.objects.create(dict_type=self.cat, code="newbag",
                                label="新袋型", sort_no=99)
        r = self.client.get("/api/v1/mdm/enums?kind=categories")
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        codes = [x["code"] for x in body["results"]]
        self.assertIn("newbag", codes, "enums 接口还在读枚举，没读字典")
        self.assertIn("字典", body["note"])

    # ---------- ④ 语义错位修复：立体袋与灭菌袋是两个分类 ----------
    def test_sterilization_means_sterilization_not_threed(self):
        self.assertEqual(ProductCategory.STERILIZATION.label, "灭菌袋")
        self.assertEqual(ProductCategory.THREED.label, "立体袋")
        self.assertNotEqual(ProductCategory.STERILIZATION.value,
                            ProductCategory.THREED.value)


class ThreeDeeBagReclassifyTests(TestCase):
    """迁移只把**立体袋**从 sterilization 迁到 threed，灭菌袋留着。

    为什么单独立一条：把 3 条全迁走、或一条都不迁，界面都不会报错 ——
    只会让"灭菌袋"这个分类与数据对不上（统计按分类分组时看不出来）。
    这条用迁移里的函数本身跑一遍，而不是"读库里现有数据"——
    后者在空库上只能 skip，skip 掉的断言等于没有断言。
    """

    def test_reclassify_moves_only_threed(self):
        import importlib

        mod = importlib.import_module(
            "mdm.migrations.0016_product_category_uom_to_dict")

        lt = Product.objects.create(code="P-LT-001", name="立体阀口袋",
                                    category="sterilization",
                                    product_type=ProductType.FINISHED,
                                    unit="piece")
        mj1 = Product.objects.create(code="P-MJ-116", name="灭菌袋-医用",
                                     category="sterilization",
                                     product_type=ProductType.FINISHED,
                                     unit="piece")
        mj2 = Product.objects.create(code="P-MJ-117", name="灭菌袋-自封",
                                     category="sterilization",
                                     product_type=ProductType.FINISHED,
                                     unit="piece")

        mod.reclassify_threed(django_apps, None)

        lt.refresh_from_db()
        mj1.refresh_from_db()
        mj2.refresh_from_db()
        self.assertEqual(lt.category, "threed", "立体袋没迁走")
        self.assertEqual(mj1.category, "sterilization", "灭菌袋被误迁了")
        self.assertEqual(mj2.category, "sterilization", "灭菌袋被误迁了")
