"""``Bom.net_quantity()`` 的类型守卫：**没回读的实例**也必须能算。

## 根因（不是特例）

`DecimalField(default=0)` 里的 `0` 是 Python **int**，不是 Decimal。
于是同一个字段在两种时刻是两种类型：

| 值的来源 | `Bom.loss_rate` 的 Python 类型 |
| --- | --- |
| 从数据库回读 | `Decimal` |
| 刚 `Bom(...)` 构造、还没 save / refresh | `int`（default 或调用方传的字面量） |

而 `net_quantity()` 里是 `quantity * (1 + loss_rate / 100)`：

* `1 + Decimal("0") / 100` → `Decimal("1.00")`，正常；
* `1 + 0 / 100` → **`1.0`（float）** —— `int / int` 在 Python 3 得到 float，
  于是 `Decimal * float` 直接 `TypeError`。

现网不炸，只因为所有调用方都先经过了 DB。任何"先构造再算"的代码
（导入命令、测试夹具、将来的批量导入）都会炸 —— 而炸出来的是一句
`unsupported operand type(s) for *: 'decimal.Decimal' and 'float'`，
从这句报错看不出跟 BOM 有任何关系。

所以修法有两层，缺一不可：
1. 字段 default 改成 `Decimal("0")`（源头不再产生 int）；
2. `net_quantity()` 里算术前一律 `Decimal(str(x))` —— 因为调用方还能亲手
   传进 int / float（`Bom(quantity=1)`），源头管不住的那部分只能在这里兜。
"""

from decimal import Decimal

from django.test import TestCase

from common.tests import WorldMixin
from mdm.models import Bom


class NetQuantityFreshInstanceTests(TestCase):
    """没 save 过的 Bom 实例：调用 net_quantity() 不能抛 TypeError。"""

    def test_zero_loss_fresh_instance_returns_decimal_one(self):
        """`quantity=1, loss_rate=0` → Decimal("1")，不是 TypeError、也不是 float。"""
        row = Bom(quantity=1, loss_rate=0)
        value = row.net_quantity()
        self.assertEqual(value, Decimal("1"))
        self.assertIsInstance(value, Decimal,
                              f"返回了 {type(value).__name__}，调用方会接着炸")

    def test_with_loss_fresh_instance(self):
        """有损耗率时同样是 Decimal：2 × (1 + 4%) = 2.08。"""
        row = Bom(quantity=Decimal("2"), loss_rate=Decimal("4"))
        self.assertEqual(row.net_quantity(), Decimal("2.08"))

    def test_decimal_quantity_with_default_loss_does_not_raise(self):
        """`quantity` 是 Decimal、`loss_rate` 走 default → 原来直接 TypeError。

        这正是导入命令 / 夹具的典型写法（数量从表格读成 Decimal，
        损耗率不填、吃 default），所以它是**现网之外必定会遇到**的那一条。
        改前原文：
            TypeError: unsupported operand type(s) for *:
                       'decimal.Decimal' and 'float'
        """
        row = Bom(quantity=Decimal("2"), loss_rate=0)
        self.assertEqual(row.net_quantity(), Decimal("2"))

    def test_int_quantity_with_decimal_loss(self):
        """调用方把 quantity 传成 int 也必须正确（default 管不到这一路）。"""
        row = Bom(quantity=1, loss_rate=Decimal("50"))
        self.assertEqual(row.net_quantity(), Decimal("1.50"))

    def test_default_field_is_decimal_not_int(self):
        """字段 default 本身必须是 Decimal —— 这是 int/float 混算的源头。"""
        self.assertIsInstance(Bom().loss_rate, Decimal,
                              "loss_rate 的 default 还是 int，"
                              "任何 1 + loss_rate/100 都会先变成 float")


class NetQuantitySavedInstanceTests(WorldMixin, TestCase):
    """同一个公式，DB 回读的实例与新建的实例必须给出**同一个数**。

    这条是"两种现实不许压成一个值"的反面用法：类型可以不同（内存 vs DB），
    但**算出来的数必须相同**，否则同一行 BOM 在导入时和在页面上是两个用量。
    """

    def test_saved_and_fresh_agree(self):
        saved = Bom.objects.create(product=self.p_flexo,
                                   quantity=Decimal("2"),
                                   loss_rate=Decimal("4"))
        fresh = Bom(quantity=2, loss_rate=4)
        self.assertEqual(saved.net_quantity(), fresh.net_quantity())
        self.assertEqual(saved.net_quantity(), Decimal("2.08"))
