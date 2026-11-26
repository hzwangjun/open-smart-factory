"""搬运路由（物料 → 默认仓库 → WMS）的契约。

三条对应"不报错但会搬错地方"的情形：
  1. 物料没配默认仓库 → 必须报错，不能回落（搬错仓是现场事故）
  2. 仓库编码指向不存在的仓 → 必须报错，不能静默当成"内置"
  3. 仓库填了 wms_system_code → 必须原样带出（多套 WMS 的分流依据）
"""

from django.test import TestCase

from mdm.models import Product, ProductType
from mds.services import MoveRouteError, resolve_move_target
from wms.models import Warehouse


class MoveRouteTests(TestCase):
    def setUp(self):
        self.wh_local = Warehouse.objects.create(code="WH-RAW", name="原料仓", wtype="raw")
        self.wh_ext = Warehouse.objects.create(
            code="WH-FIN", name="成品仓", wtype="finished",
            wms_system_code="OPSA-NB-WMS")

    def _product(self, code, wh=""):
        return Product.objects.create(
            code=code, name=code, product_type=ProductType.RAW,
            unit="kg", default_warehouse_code=wh)

    def test_resolves_local_wms_when_system_empty(self):
        self._product("M-A", "WH-RAW")
        wh, sys_code = resolve_move_target("M-A")
        self.assertEqual(wh.code, "WH-RAW")
        self.assertEqual(sys_code, "", "空 = 内置 WMS，不能凭空填值")

    def test_resolves_external_wms(self):
        self._product("M-B", "WH-FIN")
        wh, sys_code = resolve_move_target("M-B")
        self.assertEqual(sys_code, "OPSA-NB-WMS")

    def test_missing_default_warehouse_raises(self):
        self._product("M-C", "")
        with self.assertRaises(MoveRouteError) as ctx:
            resolve_move_target("M-C")
        self.assertIn("未配置默认存储仓库", str(ctx.exception))

    def test_unknown_warehouse_raises(self):
        self._product("M-D", "NO-SUCH-WH")
        with self.assertRaises(MoveRouteError) as ctx:
            resolve_move_target("M-D")
        self.assertIn("不存在", str(ctx.exception))

    def test_unknown_material_raises(self):
        with self.assertRaises(MoveRouteError):
            resolve_move_target("NOT-EXIST")
