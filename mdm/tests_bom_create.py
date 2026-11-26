"""BOM 建档闭环（2026-11-16）：新建单 → 自动生成根行 → 新增明细 → 审核后锁死。

为什么单独建文件：现有 BOM 测试都从 seed 出来的存量单起步，
"从零建一张单"这条路径此前没有任何测试走过 —— 而它恰恰是
「暂不支持新增 BOM 明细」这个缺口所在。
"""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from common.tests import WorldMixin, make_user
from mdm.models import Bom, BomHeader, Product


class BomCreateFlowTests(WorldMixin, TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_login(make_user('bom-create-admin', superuser=True))
        # check() 要求采购物料编码能在物料档案里查到 —— 造一条真档案，
        # 否则"新增明细"会因"缺少可访问的物料档案"被拒，掩盖真正要测的东西。
        self.raw = Product.objects.create(code='TEST-RAW-CREATE', name='测试原料',
                                          product_type='raw', unit='kg')

    def _new_header(self, version='V1', code='TEST-CREATE-BOM'):
        return self.client.post('/api/v1/mdm/bom-headers/', {
            'product': self.p_flexo.pk, 'code': code, 'version': version,
            'name': '新建测试单',
        }, format='json')

    def test_create_header_keeps_version_and_builds_root(self):
        """POST 的 version 不能再被白名单吞掉；新单必须自带一条根行。"""
        r = self._new_header(version='V2')
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual(body['version'], 'V2', 'version 必须在建单时可写，否则同产品第二张单必撞唯一约束')

        header = BomHeader.objects.get(pk=body['id'])
        roots = header.lines.filter(parent__isnull=True)
        self.assertEqual(roots.count(), 1, '新单必须恰好一条根行，check() 也是这个判据')
        root = roots.get()
        self.assertEqual(root.quantity, Decimal('1'))
        self.assertFalse(root.material_id)
        self.assertFalse(root.material_code)
        self.assertEqual(root.unit, self.p_flexo.unit or '个')

    def test_add_line_appends_under_root(self):
        header_r = self._new_header()
        self.assertEqual(header_r.status_code, 201, header_r.content)
        header = BomHeader.objects.get(pk=header_r.json()['id'])
        root = header.lines.get(parent__isnull=True)

        r = self.client.post(f'/api/v1/mdm/bom-headers/{header.pk}/tools/add-line/', {
            'parent': root.pk, 'material_code': 'TEST-RAW-CREATE',
            'material_name': '测试原料', 'quantity': '2.5',
            'loss_rate': '3', 'unit': 'kg', 'is_illustrative': True,
        }, format='json')
        self.assertEqual(r.status_code, 201, r.content)
        line = Bom.objects.get(pk=r.json()['line']['id'])
        self.assertEqual(line.parent_id, root.pk)
        self.assertEqual(line.level, 2, 'level 必须服务端从 parent 推，不能收客户端传值')
        self.assertTrue(line.path.startswith(root.path))
        self.assertTrue(r.json()['fingerprint'])

    def test_add_two_lines_under_same_root(self):
        """一个产品的用料必然有多条，根行必须能挂多个子件。

        这不是边角场景 —— 新单建好后的第一批录入就是往根行下连续加料。
        若只允许一条，用户加第二条会被拒，而且报错说的是
        「该行已有下级，请选最末一级的行作为父节点」，看起来像选错了行。
        """
        header = BomHeader.objects.get(pk=self._new_header().json()['id'])
        root = header.lines.get(parent__isnull=True)
        url = f'/api/v1/mdm/bom-headers/{header.pk}/tools/add-line/'
        for code, qty in (('TEST-RAW-CREATE', '2.5'), ('TEST-RAW-CREATE-2', '1.5')):
            Product.objects.get_or_create(
                code=code, defaults={'name': code, 'product_type': 'raw', 'unit': 'kg'})
            r = self.client.post(url, {
                'parent': root.pk, 'material_code': code,
                'quantity': qty, 'unit': 'kg',
            }, format='json')
            self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(header.lines.filter(parent=root).count(), 2)

    def test_add_line_rejects_conflicting_identity(self):
        header_r = self._new_header()
        header = BomHeader.objects.get(pk=header_r.json()['id'])
        root = header.lines.get(parent__isnull=True)
        child = Product.objects.create(code='TEST-CHILD-CREATE', name='测试子件',
                                       product_type='semi', unit='piece')
        r = self.client.post(f'/api/v1/mdm/bom-headers/{header.pk}/tools/add-line/', {
            'parent': root.pk, 'material': child.pk,
            'material_code': 'TEST-RAW-CREATE', 'quantity': '1', 'unit': 'piece',
        }, format='json')
        self.assertEqual(r.status_code, 400, r.content)
        self.assertFalse(header.lines.filter(parent=root).exists(), '被拒的请求不能留下半行')

    def test_add_line_rejects_parent_from_other_header(self):
        header = BomHeader.objects.get(pk=self._new_header().json()['id'])
        other = BomHeader.objects.create(product=self.p_flexo, code='TEST-OTHER-HEADER', version='V9')
        foreign_root = Bom.objects.create(product=self.p_flexo, header=other,
                                          quantity=1, unit='piece')
        r = self.client.post(f'/api/v1/mdm/bom-headers/{header.pk}/tools/add-line/', {
            'parent': foreign_root.pk, 'material_code': 'TEST-RAW-X',
            'quantity': '1', 'unit': 'kg',
        }, format='json')
        self.assertEqual(r.status_code, 404, r.content)

    def test_audited_header_refuses_new_line(self):
        header = BomHeader.objects.get(pk=self._new_header().json()['id'])
        root = header.lines.get(parent__isnull=True)
        header.audit('tester')
        r = self.client.post(f'/api/v1/mdm/bom-headers/{header.pk}/tools/add-line/', {
            'parent': root.pk, 'material_code': 'TEST-RAW-AFTER-AUDIT',
            'quantity': '1', 'unit': 'kg',
        }, format='json')
        self.assertEqual(r.status_code, 409, r.content)
        self.assertFalse(header.lines.filter(parent=root).exists())
