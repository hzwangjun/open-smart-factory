from decimal import Decimal
from django.test import TestCase
from django.db.models.deletion import ProtectedError
from common.tests import WorldMixin,make_user,make_work_order
from mdm.models import Bom,BomHeader,BomStatus,Product,ProductType
from mdm.bom_lifecycle import production_header
from mds.services import build_issue_lines


class BomEvolutionTests(WorldMixin,TestCase):
    def setUp(self):
        self.user=make_user('bom_evolution',superuser=True)
        self.client.force_login(self.user)
        self.product=self.p_flexo
        self.material=Product.objects.create(code='RAW-EVO',name='原料',product_type=ProductType.RAW,unit='kg',unit_price=Decimal('3.00'))
        self.a,self.aroot=self.header('EVO-A','A',1,2)
        self.b,self.broot=self.header('EVO-B','B',10,30)
        self.a.set_default()

    def header(self,code,version,base,need):
        h=BomHeader.objects.create(product=self.product,code=code,version=version)
        root=Bom.objects.create(header=h,product=self.product,quantity=base,unit=self.product.unit)
        Bom.objects.create(header=h,product=self.product,parent=root,material_code=self.material.code,material_name=self.material.name,quantity=need,unit='kg',is_illustrative=False)
        h.audit('qa');return h,root

    def get(self,h,action,query=''):
        return self.client.get(f'/api/v1/mdm/bom-headers/{h.pk}/tools/{action}/{query}')
    def data(self,r):
        self.assertLess(r.status_code,300,r.content);raw=r.json();return raw.get('data',raw)

    def test_issue_uses_same_version_for_root_and_lines(self):
        self.b.set_default()
        rows=build_issue_lines(self.product,100)
        self.assertEqual(rows[0]['need_qty'],Decimal('300.000'))
        self.assertEqual(rows[0]['bom_line'].header_id,self.b.pk)

    def test_frozen_order_retains_version_when_default_changes(self):
        wo=make_work_order(self.order_flexo,self.product.workshop)
        self.assertEqual(production_header(self.product,wo).pk,self.a.pk)
        self.b.set_default()
        self.assertEqual(production_header(self.product,wo).pk,self.a.pk)
        self.assertEqual(build_issue_lines(self.product,100,header=wo.bom_header)[0]['need_qty'],Decimal('200.000'))

    def test_frozen_header_cannot_revoke_or_delete(self):
        wo=make_work_order(self.order_flexo,self.product.workshop)
        production_header(self.product,wo)
        with self.assertRaises(ValueError):self.a.revoke_audit()
        with self.assertRaises(ProtectedError):self.a.delete()
        self.a.refresh_from_db();self.assertEqual(self.a.status,BomStatus.AUDITED)
        self.assertEqual(self.client.delete(f'/api/v1/mdm/boms/{self.aroot.pk}/').status_code,400)
        with self.assertRaises(ValueError):
            Bom.objects.create(header=self.a,product=self.product,parent=self.aroot,material_code='EXTRA',quantity=1)

    def test_ambiguous_or_draft_bom_is_never_silently_selected(self):
        BomHeader.objects.filter(product=self.product).update(is_default=False)
        with self.assertRaises(ValueError):production_header(self.product)
        self.b.revoke_audit()
        self.assertEqual(production_header(self.product).pk,self.a.pk)
        self.a.revoke_audit()
        with self.assertRaises(ValueError):production_header(self.product)

    def test_copy_preserves_structure_and_does_not_change_original(self):
        token=self.data(self.get(self.a,'check'))['fingerprint']
        r=self.client.post(f'/api/v1/mdm/bom-headers/{self.a.pk}/tools/copy/',{'code':'EVO-C','version':'C','fingerprint':token},content_type='application/json')
        copied=self.data(r);h=BomHeader.objects.get(pk=copied['id'])
        self.assertEqual(h.status,BomStatus.DRAFT);self.assertFalse(h.is_default)
        self.assertEqual(h.lines.count(),2)
        child=h.lines.exclude(parent=None).get();self.assertEqual(child.parent.header_id,h.pk)
        self.assertEqual(child.quantity,Decimal('2'));self.assertNotEqual(child.parent_id,self.aroot.pk)
        self.assertEqual(self.data(self.get(self.a,'compare',f'?other={h.pk}'))['changes'],[])

    def test_copy_rejects_stale_source(self):
        token=self.data(self.get(self.a,'check'))['fingerprint'];self.a.revoke_audit()
        r=self.client.post(f'/api/v1/mdm/bom-headers/{self.a.pk}/tools/copy/',{'code':'EVO-C','version':'C','fingerprint':token},content_type='application/json')
        self.assertEqual(r.status_code,409);self.assertFalse(BomHeader.objects.filter(code='EVO-C').exists())

    def test_comparison_ignores_database_ids(self):
        diff=self.data(self.get(self.a,'compare',f'?other={self.b.pk}'))
        self.assertEqual(len(diff['changes']),2)
        self.assertTrue(all(r['kind']=='修改' for r in diff['changes']))

    def test_check_flags_missing_operation_and_unknown_unit(self):
        self.a.revoke_audit();line=self.a.lines.exclude(parent=None).get();line.unit='未知单位';line.save()
        check=self.data(self.get(self.a,'check'))
        self.assertTrue(any('单位' in e for e in check['errors']))
        self.assertTrue(any('工序' in e for e in check['warnings']))

    def test_check_reports_structure_that_blocks_material_planning(self):
        self.a.revoke_audit()
        line = self.a.lines.exclude(parent=None).get()
        line.material_code = self.p_bag.code
        line.save()
        result = self.data(self.get(self.a, 'check'))
        self.assertTrue(any('可生产子件' in message for message in result['errors']))
        line.material_code = self.material.code
        line.save()
        Bom.objects.create(header=self.a, product=self.product, parent=line,
                           material_code=self.material.code, quantity=1, unit='kg')
        result = self.data(self.get(self.a, 'check'))
        self.assertTrue(any('采购物料，不能再挂子项' in message for message in result['errors']))

    def test_check_identifies_material_for_invalid_unit(self):
        self.a.revoke_audit()
        line = self.a.lines.exclude(parent=None).get()
        line.unit = '未知单位'
        line.save()
        result = self.data(self.get(self.a, 'check'))
        self.assertTrue(any('RAW-EVO' in message and '原料' in message and '单位' in message for message in result['errors']))

    def test_check_reports_empty_material_details(self):
        self.a.revoke_audit()
        self.a.lines.exclude(parent=None).delete()
        result = self.data(self.get(self.a, 'check'))
        self.assertTrue(any('缺少物料明细' in message for message in result['errors']))

    def test_readonly_can_check_but_not_copy(self):
        user=make_user('bom_reader',role='只读访客');self.client.force_login(user)
        self.assertEqual(self.get(self.a,'check').status_code,200)
        self.assertEqual(self.client.post(f'/api/v1/mdm/bom-headers/{self.a.pk}/tools/copy/',{},content_type='application/json').status_code,403)

    def test_check_warns_direct_material_operation_not_in_active_route(self):
        from mdm.models import Operation
        operation=Operation.objects.create(code='QA-MISMATCH',name='测试工序')
        self.a.revoke_audit()
        line=self.a.lines.exclude(parent=None).get()
        line.operation=operation;line.save()
        result=self.data(self.get(self.a,'check'))
        self.assertTrue(any('启用工艺路线' in message for message in result['warnings']))
        self.assertEqual(line.operation_id, operation.pk)
