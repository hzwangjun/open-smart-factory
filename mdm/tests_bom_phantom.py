"""虚拟件穿透守卫（P1 / G4，2026-11-24）。

锁四件事：
1. 非虚拟件原样保留（存量 `is_phantom=False` → 行为不变）；
2. 虚拟件被替换成它的子件，**用量按比例相乘**（不乘就是少扣料）；
3. 虚拟件没 BOM / 成环 / 超深 → 报错，不静默跳过；
4. 嵌套虚拟件递归展开。
"""
from decimal import Decimal

from django.test import TestCase

from mdm.bom_selection import PHANTOM_MAX_DEPTH, expand_phantoms
from mdm.models import Bom, BomHeader, BomStatus, Product


class _Row:
    """Bom 行的轻量替身：只需要 material / net_quantity / pk。"""
    _qty_scale = None

    def __init__(self, material=None, qty="1"):
        self.material = material
        self.material_id = getattr(material, "pk", None)
        self._qty = Decimal(str(qty))

    def net_quantity(self):
        return self._qty


class ExpandPhantomsTests(TestCase):
    def setUp(self):
        self.root = Product.objects.create(code="P-PH-ROOT", name="成品袋",
                                           product_type="finished",
                                           category="sterilization")
        self.leaf = Product.objects.create(code="M-PH-LEAF", name="包材纸", product_type="packaging")
        self.leaf2 = Product.objects.create(code="M-PH-LEAF2", name="包材膜", product_type="packaging")
        self.phantom = Product.objects.create(code="S-PH-PACK", name="组件包",
                                              product_type="semi", is_phantom=True)
        # 组件包自己的 BOM：每 1 个组件包含 2 张纸 + 3 张膜
        # ⚠ 包材/原料只能走 material_code（既有守卫：物料身份只能有一个），
        #   所以子件行不挂 material FK —— 虚拟件穿透对这类行要原样保留。
        ph = BomHeader.objects.create(product=self.phantom, code="BOM-PH-1",
                                      version="V1.0", status=BomStatus.AUDITED)
        Bom.objects.create(product=self.phantom, header=ph,
                           material_code=self.leaf.code, material_name=self.leaf.name,
                           quantity=Decimal("2"), unit="个")
        Bom.objects.create(product=self.phantom, header=ph,
                           material_code=self.leaf2.code, material_name=self.leaf2.name,
                           quantity=Decimal("3"), unit="个")

    def test_plain_row_passes_through(self):
        row = _Row(material=self.leaf, qty="5")
        out = expand_phantoms([row])
        self.assertEqual(len(out), 1)
        self.assertIs(out[0], row)

    def test_phantom_expanded_to_children(self):
        row = _Row(material=self.phantom, qty="4")   # 每批用 4 个组件包
        out = expand_phantoms([row])
        self.assertEqual(len(out), 2, "应替换成 2 个子件行")
        codes = sorted(x.material_code for x in out)
        self.assertEqual(codes, ["M-PH-LEAF", "M-PH-LEAF2"])
        # 用量系数 = 上层用量 4（再乘净用量，由调用方做）
        self.assertEqual(Decimal(str(out[0]._qty_scale)), Decimal("4"))

    def test_phantom_without_bom_raises(self):
        """没 BOM 的虚拟件必须报错 —— 静默跳过等于这包料永不扣。"""
        orphan = Product.objects.create(code="S-PH-ORPHAN", name="孤儿组件包",
                                        product_type="semi", is_phantom=True)
        with self.assertRaises(ValueError) as cm:
            expand_phantoms([_Row(material=orphan, qty="1")])
        self.assertIn("没有已审核的 BOM", str(cm.exception))

    def test_cycle_raises(self):
        """深环 A→B→A 必须报错。

        注：**自环**（A 的 BOM 里含 A）由数据库 CHECK 约束 `bom_no_self_reference`
        直接拦住，轮不到这里；本测试构造的是 CHECK 拦不住的深环，靠 `seen` 兜。
        """
        other = Product.objects.create(code="S-PH-CYCLE", name="环形包",
                                       product_type="semi", is_phantom=True)
        h_self = BomHeader.objects.filter(product=self.phantom,
                                          status=BomStatus.AUDITED).first()
        h_other = BomHeader.objects.create(product=other, code="BOM-PH-CYCLE",
                                           version="V1.0", status=BomStatus.AUDITED)
        # phantom → other
        Bom.objects.create(product=self.phantom, header=h_self, material=other,
                           material_code=other.code, quantity=Decimal("1"), unit="个")
        # other → phantom（成环）
        Bom.objects.create(product=other, header=h_other, material=self.phantom,
                           material_code=self.phantom.code,
                           quantity=Decimal("1"), unit="个")
        with self.assertRaises(ValueError) as cm:
            expand_phantoms([_Row(material=self.phantom, qty="1")])
        self.assertIn("成环", str(cm.exception))

    def test_nested_phantom(self):
        """嵌套：外层虚拟件 → 内层虚拟件 → 叶子。必须递归到叶子。"""
        inner = Product.objects.create(code="S-PH-INNER", name="内层包",
                                       product_type="semi", is_phantom=True)
        h = BomHeader.objects.create(product=inner, code="BOM-PH-INNER",
                                     version="V1.0", status=BomStatus.AUDITED)
        Bom.objects.create(product=inner, header=h,
                           material_code=self.leaf.code, material_name=self.leaf.name,
                           quantity=Decimal("2"), unit="个")
        outer_h = BomHeader.objects.filter(product=self.phantom, status=BomStatus.AUDITED).first()
        Bom.objects.create(product=self.phantom, header=outer_h, material=inner,
                           material_code=inner.code, quantity=Decimal("5"), unit="个")
        out = expand_phantoms([_Row(material=self.phantom, qty="1")])
        codes = [x.material_code or (x.material.code if x.material_id else "") for x in out]
        self.assertIn("M-PH-LEAF", codes)
        self.assertNotIn("S-PH-INNER", codes, "内层虚拟件也要被穿透掉")

    def test_depth_limit_constant(self):
        self.assertEqual(PHANTOM_MAX_DEPTH, 5)
