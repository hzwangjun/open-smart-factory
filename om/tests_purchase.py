import uuid
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from common.tests import WorldMixin,make_user
from om.models import Supplier
from om.purchase_models import PurchaseDemand,PurchaseOrder,PurchaseReceipt
from wms.models import Inventory,WarehouseTask
from wms.services import complete_warehouse_task


class PurchaseTests(WorldMixin,TestCase):
    def setUp(self):
        self.user=make_user('buy_admin',superuser=True);self.client=APIClient();self.client.force_login(self.user)
        self.supplier=Supplier.objects.create(code='BUY-QA',name='采购测试供应商')
    def post(self,path,data):return self.client.post('/api/v1/om/purchase/'+path,data,format='json')
    def data(self,r):
        self.assertLess(r.status_code,300,r.content);b=r.json();return b.get('data',b)
    def demand(self,qty='10'):
        return self.data(self.post('demands/',{'sales_order':self.order_flexo.pk,'material_code':self.p_flexo.code,'quantity':qty,'needed_on':str(timezone.localdate())}))
    def po(self):
        d=self.demand();self.data(self.post(f"demands/{d['id']}/approve/",{'revision':d['revision']}))
        return self.data(self.post('orders/',{'supplier':self.supplier.pk,'warehouse':self.wh_finished.pk,'delivery_date':str(timezone.localdate()),'lines':[{'demand':d['id'],'price':'2.35'}]}))
    def issued(self):
        o=self.po();return self.data(self.post(f"orders/{o['id']}/issue/",{'revision':o['revision']}))
    def receipt(self,o,accepted='10',rejected='0',**extra):
        return {'line':o['lines'][0]['id'],'request_key':str(uuid.uuid4()),'accepted':accepted,'rejected':rejected,'batch_no':'B-TEST','target_location':self.loc_finished.pk,**extra}
    def test_full_chain_stock_only_after_putaway(self):
        o=self.issued();self.assertTrue(o['inbound_no']);payload=self.receipt(o)
        result=self.data(self.post(f"orders/{o['id']}/receive/",payload))
        self.assertFalse(Inventory.objects.filter(material_code=self.p_flexo.code).exists())
        self.assertEqual(result['lines'][0]['received'],'10.000')
        task=WarehouseTask.objects.get(task_no=result['lines'][0]['receipts'][0]['task_no'])
        complete_warehouse_task(task,actor=self.user.username)
        result=self.data(self.client.get('/api/v1/om/purchase/orders/'))['items'][0]
        self.assertEqual(result['status_label'],'已入库')
        self.assertEqual(Inventory.objects.get(material_code=self.p_flexo.code).quantity,Decimal(10))
        self.assertEqual(result['lines'][0]['demand']['source_no'],self.order_flexo.order_no)
    def test_issue_and_receipt_retries_do_not_duplicate(self):
        o=self.issued();self.data(self.post(f"orders/{o['id']}/issue/",{'revision':1}))
        payload=self.receipt(o);self.data(self.post(f"orders/{o['id']}/receive/",payload));self.data(self.post(f"orders/{o['id']}/receive/",payload))
        self.assertEqual(PurchaseReceipt.objects.count(),1);self.assertEqual(WarehouseTask.objects.count(),1)
        self.assertEqual(self.post(f"orders/{o['id']}/receive/",{**payload,'accepted':'9'}).status_code,409)
    def test_reject_and_replacement(self):
        o=self.issued();self.data(self.post(f"orders/{o['id']}/receive/",self.receipt(o,'8','2',reason='破损')))
        self.assertEqual(self.post(f"orders/{o['id']}/receive/",self.receipt(o,'3')).status_code,400)
        complete_warehouse_task(WarehouseTask.objects.first(),actor=self.user.username)
        self.data(self.post(f"orders/{o['id']}/receive/",self.receipt(o,'2',batch_no='B-REPLACE')))
        self.assertEqual(PurchaseReceipt.objects.count(),2)
        self.assertEqual(sum(WarehouseTask.objects.values_list('quantity',flat=True)),Decimal(10))
    def test_failure_rolls_back_receipt_and_revision(self):
        o=self.issued();self.assertEqual(self.post(f"orders/{o['id']}/receive/",self.receipt(o,'11')).status_code,400)
        self.assertEqual(PurchaseReceipt.objects.count(),0);self.assertEqual(PurchaseOrder.objects.get(pk=o['id']).revision,o['revision'])
        self.assertEqual(self.post(f"orders/{o['id']}/receive/",self.receipt(o,'0','1')).status_code,400)
    def test_duplicate_demand_cannot_be_purchased_twice(self):
        o=self.po();d=o['lines'][0]['demand']['id']
        self.assertEqual(self.post('orders/',{'supplier':self.supplier.pk,'warehouse':self.wh_finished.pk,'delivery_date':str(timezone.localdate()),'lines':[{'demand':d,'price':'1'}]}).status_code,409)
        self.assertEqual(PurchaseOrder.objects.count(),1)
    def test_cancel_draft_and_optimistic_approval(self):
        d=self.demand();self.assertEqual(self.post(f"demands/{d['id']}/approve/",{'revision':9}).status_code,409)
        o=self.po();self.data(self.post(f"orders/{o['id']}/cancel/",{'revision':o['revision']}))
        self.assertEqual(self.post(f"orders/{o['id']}/issue/",{'revision':o['revision']}).status_code,400)
    def test_sales_can_request_but_not_approve_and_readonly_cannot_write(self):
        user=make_user('buy_sales',role='销售员');self.client.force_login(user);d=self.demand()
        self.assertEqual(self.post(f"demands/{d['id']}/approve/",{'revision':1}).status_code,403)
        user=make_user('buy_readonly',role='只读访客');self.client.force_login(user)
        self.assertEqual(self.post('demands/',{}).status_code,403)
    def test_wms_direct_receipt_cannot_skip_inspection(self):
        o=self.issued();order=PurchaseOrder.objects.get(pk=o['id']);line=order.inbound.lines.first()
        r=self.client.post(f'/api/v1/wms/inbound-orders/{order.inbound_id}/receive/',{'line':line.pk,'qty':'10','target_location':self.loc_finished.pk},format='json')
        self.assertEqual(r.status_code,400);self.assertEqual(WarehouseTask.objects.count(),0)
