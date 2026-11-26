from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient
from common.tests import WorldMixin, make_user, as_workshops
from mdm.models import Bom, BomHeader, Product
from mes.models import WorkOrder
from om.material_models import MaterialPlan
from om.material_planning import generate_for_work_order, recalculate, confirm_plan, plan_row
from om.purchase_models import PurchaseDemand, PurchaseOrder, PurchaseLine
from om.models import Supplier
from om.services import SalesOrderService
from wms.models import Inventory, Warehouse, Location, WarehouseTask


class MaterialPlanningTests(WorldMixin, TestCase):
    def setUp(self):
        self.user = make_user('mrp_admin', superuser=True)
        self.client = APIClient(); self.client.force_login(self.user)
        self.wh = Warehouse.objects.create(code='MRP-RAW', name='原料仓', wtype='raw')
        self.loc = Location.objects.create(warehouse=self.wh, code='RAW-01')
        self.raw = Product.objects.create(code='MRP-PE', name='PE粒子', product_type='raw', unit='kg')
        self.header, self.root = self.bom(self.p_flexo, '100', 'piece')
        self.leaf = Bom.objects.create(header=self.header, product=self.p_flexo, parent=self.root,
                    material_code=self.raw.code, material_name=self.raw.name, quantity=10, unit='kg', loss_rate=0)
        self.audit(self.header)

    def bom(self, product, qty, unit, version='V1'):
        h = BomHeader.objects.create(product=product, code=f'{product.code}-{version}', version=version)
        r = Bom.objects.create(product=product, header=h, quantity=qty, unit=unit)
        return h, r

    def audit(self,h):
        BomHeader.objects.filter(pk=h.pk).update(status='audited',is_default=True)

    def wo(self, qty=60):
        return SalesOrderService.convert_to_work_orders(self.order_flexo.pk,[{'plan_qty':qty}],actor=self.user.username)[0]

    def stock(self, qty, unit='kg', location=None, batch=''):
        return Inventory.objects.create(material_code=self.raw.code, material_name=self.raw.name,
            location=location or self.loc, quantity=qty, unit=unit, batch_no=batch)

    def plan(self, wo):
        return MaterialPlan.objects.get(work_order=wo)

    def line(self,wo):
        return self.plan(wo).lines.get(material_code=self.raw.code)

    def data(self,r):
        self.assertLess(r.status_code,300,r.content)
        data=r.json();return data.get('data',data)

    def test_auto_explosion_stock_loss_and_human_gate(self):
        Bom.objects.filter(pk=self.leaf.pk).update(loss_rate=10)
        self.stock('2');wo=self.wo();l=self.line(wo)
        self.assertEqual((l.gross,l.stock,l.shortage),(Decimal('6.600'),Decimal(2),Decimal('4.600')))
        self.assertEqual(PurchaseDemand.objects.count(),0)
        p=self.plan(wo)
        result=self.data(self.client.post(f'/api/v1/om/purchase/material-plans/{p.pk}/confirm/',{'revision':p.revision},format='json'))
        d=PurchaseDemand.objects.get();self.assertEqual(d.quantity,Decimal('4.600'))
        self.assertEqual(d.sales_order,self.order_flexo);self.assertEqual(d.status,'draft')
        self.assertEqual(result['status'],'confirmed');self.assertEqual(d.material_plan,p)
        # A browser retry must return the same demand even with the original revision.
        self.data(self.client.post(f'/api/v1/om/purchase/material-plans/{p.pk}/confirm/',{'revision':p.revision},format='json'))
        self.assertEqual(PurchaseDemand.objects.count(),1)

    def test_locked_location_task_does_not_consume_unlocked_stock(self):
        self.stock(6)
        locked = Location.objects.create(warehouse=self.loc.warehouse, code='QA-MRP-LOCKED', status='locked')
        self.stock(5, location=locked)
        WarehouseTask.objects.create(task_no='MRP-LOCKED-PICK', task_type='pick',
            material_code=self.raw.code, unit='kg', quantity=5, from_location=locked)
        wo = self.wo()
        self.assertEqual(self.line(wo).stock, 6)
        self.assertEqual(self.line(wo).shortage, 0)

    def test_split_orders_do_not_reuse_stock_or_existing_requests(self):
        self.stock(4);a=self.wo(60);b=self.wo(40)
        self.assertEqual(self.line(a).shortage,2);self.assertEqual(self.line(b).shortage,4)
        p=self.plan(a);confirm_plan(p.pk,p.revision,self.user)
        recalculate();self.assertEqual(self.line(a).shortage,0);self.assertEqual(self.line(a).requested,2)
        self.assertEqual(self.line(b).shortage,4)
        p=self.plan(b);confirm_plan(p.pk,p.revision,self.user)
        self.assertEqual(sum(PurchaseDemand.objects.values_list('quantity',flat=True)),6)

    def test_changed_inventory_requires_review_not_silent_purchase(self):
        inv=self.stock(2);wo=self.wo();p=self.plan(wo)
        inv.quantity=5;inv.save()
        result=self.client.post(f'/api/v1/om/purchase/material-plans/{p.pk}/confirm/',{'revision':p.revision},format='json')
        self.assertEqual(result.status_code,409);self.assertEqual(PurchaseDemand.objects.count(),0)
        p=self.plan(wo);self.assertEqual(p.lines.get().shortage,1)
        p,stale=confirm_plan(p.pk,p.revision,self.user);self.assertFalse(stale)
        self.assertEqual(PurchaseDemand.objects.get().quantity,1)

    def test_unit_conversion_and_rounding(self):
        self.stock('500','g');wo=self.wo(1)
        self.assertEqual(self.line(wo).shortage,0);self.assertEqual(self.line(wo).stock,Decimal('.100'))
        self.assertEqual(self.plan(wo).status,'pending')

    def test_nested_semifinished_uses_its_stock_before_raw_explosion(self):
        BomHeader.objects.filter(pk=self.header.pk).update(status='draft')
        self.leaf.delete()
        semi=Product.objects.create(code='MRP-SEMI',name='半成品',product_type='semi',unit='kg',workshop='bag')
        h,r=self.bom(semi,'1','ton')
        Bom.objects.create(product=semi,header=h,parent=r,material_code=self.raw.code,quantity=500,unit='kg')
        self.audit(h)
        Bom.objects.create(product=self.p_flexo,header=self.header,parent=self.root,material=semi,quantity=20,loss_rate=10,unit='kg')
        self.audit(self.header)
        Inventory.objects.create(material_code=semi.code,location=self.loc,quantity=2,unit='kg')
        wo=self.wo(100)
        self.assertEqual(self.line(wo).gross,10)
        self.assertIn('库存或已领料抵扣', ' '.join(self.plan(wo).messages))
        p=self.plan(wo);confirm_plan(p.pk,p.revision,self.user);recalculate()
        self.assertEqual(self.line(wo).shortage,0)
        self.assertEqual(self.line(wo).requested,10)

    def test_only_one_audited_version_used_and_frozen(self):
        h,r=self.bom(self.p_flexo,'100','piece','V2')
        Bom.objects.create(product=self.p_flexo,header=h,parent=r,material_code=self.raw.code,quantity=200,unit='kg')
        wo=self.wo()
        self.assertEqual(self.line(wo).gross,6)
        BomHeader.objects.filter(pk=self.header.pk).update(is_default=False)
        self.audit(h);recalculate()
        self.assertEqual(self.line(wo).gross,6)
        self.assertEqual(self.plan(wo).bom['headers'][0]['id'],self.header.pk)

    def test_fully_covered_need_ignores_unneeded_incompatible_supply(self):
        self.stock(6)
        PurchaseDemand.objects.create(demand_no='MRP-UNNEEDED', material_code=self.raw.code,
            material_name=self.raw.name, unit='roll', quantity=10,
            needed_on=timezone.localdate(), status='approved')
        wo = self.wo()
        plan = self.plan(wo)
        self.assertTrue(plan_row(plan)['calculation_ready'])
        self.assertEqual(self.line(wo).stock, 6)
        self.assertEqual(self.line(wo).shortage, 0)

    def test_uncovered_need_still_rejects_incompatible_supply(self):
        self.stock(5)
        PurchaseDemand.objects.create(demand_no='MRP-NEEDED', material_code=self.raw.code,
            material_name=self.raw.name, unit='roll', quantity=10,
            needed_on=timezone.localdate(), status='approved')
        wo = self.wo()
        self.assertFalse(plan_row(self.plan(wo))['calculation_ready'])
        self.assertIn('无法换算', ' '.join(self.plan(wo).messages))

    def test_bad_units_and_locked_stock_not_used(self):
        self.stock(100,'roll');wo=self.wo()
        self.assertEqual(self.plan(wo).status,'blocked')
        self.assertFalse(plan_row(self.plan(wo))['can_confirm'])
        Inventory.objects.all().delete();self.loc.status='locked';self.loc.save();self.stock(100)
        recalculate();self.assertEqual(self.line(wo).stock,0);self.assertEqual(self.line(wo).shortage,6)

    def test_incoming_due_date_and_received_not_double_counted(self):
        supplier=Supplier.objects.create(code='MRP-S',name='供应商')
        d=PurchaseDemand.objects.create(demand_no='MRP-D',material_code=self.raw.code,material_name=self.raw.name,unit='kg',quantity=5,needed_on=timezone.localdate(),status='ordered')
        o=PurchaseOrder.objects.create(order_no='MRP-PO',supplier=supplier,warehouse=self.wh,delivery_date=timezone.localdate()+timedelta(days=1),status='issued')
        l=PurchaseLine.objects.create(order=o,demand=d,price=1)
        wo=self.wo();self.assertEqual(self.line(wo).shortage,6)
        o.delivery_date=timezone.localdate();o.save();recalculate()
        self.assertEqual(self.line(wo).incoming,5);self.assertEqual(self.line(wo).shortage,1)
        from wms.services import create_inbound_order
        i=create_inbound_order(self.wh,[{'material_code':self.raw.code,'material_name':self.raw.name,'unit':'kg','plan_qty':5}])
        il=i.lines.get();il.received_qty=3;il.putaway_qty=2;il.save();l.inbound_line=il;l.save()
        self.stock(2);recalculate()
        self.assertEqual(self.line(wo).stock,2);self.assertEqual(self.line(wo).incoming,3);self.assertEqual(self.line(wo).shortage,1)

    def test_missing_material_master_blocks_purchase_until_repaired(self):
        Bom.objects.filter(pk=self.leaf.pk).update(material_code='MRP-MISSING')
        wo = self.wo()
        plan = self.plan(wo)
        row = plan_row(plan)
        self.assertFalse(row['calculation_ready'])
        self.assertIsNone(row['shortage_count'])
        self.assertIn('MRP-MISSING 缺少物料档案', ' '.join(row['messages']))
        with self.assertRaises(ValueError):
            confirm_plan(plan.pk, plan.revision, self.user)
        self.assertFalse(PurchaseDemand.objects.filter(material_plan=plan).exists())
        Product.objects.create(code='MRP-MISSING', name='补建原料', product_type='raw', unit='kg')
        recalculate()
        plan.refresh_from_db()
        self.assertTrue(plan_row(plan)['calculation_ready'])
        self.assertEqual(plan.lines.get(material_code='MRP-MISSING').shortage, Decimal('6'))

    def test_frozen_plan_rechecks_material_master_before_confirm(self):
        wo = self.wo()
        plan = self.plan(wo)
        old_revision = plan.revision
        Product.objects.filter(pk=self.raw.pk).update(code='MRP-RENAMED')
        plan, stale = confirm_plan(plan.pk, old_revision, self.user)
        self.assertTrue(stale)
        self.assertFalse(plan_row(plan)['calculation_ready'])
        self.assertFalse(PurchaseDemand.objects.filter(material_plan=plan).exists())
        self.assertIn('MRP-PE 缺少物料档案', ' '.join(plan.messages))
        Product.objects.filter(pk=self.raw.pk).update(code='MRP-PE')
        recalculate()
        plan.refresh_from_db()
        self.assertTrue(plan_row(plan)['calculation_ready'])
        confirm_plan(plan.pk, plan.revision, self.user)
        self.assertEqual(PurchaseDemand.objects.filter(material_plan=plan).count(), 1)

    def test_confirmed_plan_missing_material_keeps_sent_state(self):
        wo = self.wo()
        plan = self.plan(wo)
        confirm_plan(plan.pk, plan.revision, self.user)
        Product.objects.filter(pk=self.raw.pk).update(code='MRP-RENAMED')
        recalculate()
        plan.refresh_from_db()
        self.assertEqual(plan_row(plan)['status_label'], '已推送 · 待核对')
        self.assertEqual(PurchaseDemand.objects.filter(material_plan=plan).count(), 1)
        confirm_plan(plan.pk, plan.revision, self.user)
        self.assertEqual(PurchaseDemand.objects.filter(material_plan=plan).count(), 1)

    def test_missing_bom_blocks_procurement_but_not_work_order(self):
        BomHeader.objects.filter(pk=self.header.pk).update(status='draft',is_default=False)
        wo=self.wo();p=self.plan(wo)
        self.assertEqual(p.status,'blocked');self.assertEqual(PurchaseDemand.objects.count(),0)
        with self.assertRaises(ValueError):confirm_plan(p.pk,p.revision,self.user)
        self.audit(self.header);recalculate();self.assertEqual(self.line(wo).shortage,6)

    def test_finished_orders_release_allocations(self):
        self.stock(6);a=self.wo(60);b=self.wo(40)
        self.assertEqual(self.line(b).shortage,4)
        WorkOrder.objects.filter(pk=a.pk).update(status='done');recalculate()
        self.assertEqual(self.line(b).shortage,0);self.assertEqual(self.plan(a).status,'closed')

    def test_actual_issued_material_not_reserved_again(self):
        from mds.models import MaterialIssue,MaterialIssueLine
        self.stock(2);wo=self.wo()
        issue=MaterialIssue.objects.create(issue_no='MRP-I',dispatch_no='MRP-DIS',work_order_no=wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue,material_code=self.raw.code,unit='kg',need_qty=6,issued_qty=3)
        recalculate();self.assertEqual(self.line(wo).issued,3);self.assertEqual(self.line(wo).shortage,1)

    def test_dispatch_actual_issue_counts_toward_material_plan(self):
        from mds.models import MaterialDispatch
        from mes.models import DispatchList

        self.stock(2)
        wo = self.wo()
        dispatch = DispatchList.objects.create(dispatch_no='MRP-DISPATCH-ISSUE',
            work_order=wo, workshop='flexo', plan_qty=60)
        MaterialDispatch.objects.create(dispatch_no='MRP-ACTUAL-ISSUE',
            source_type='dispatch', source_no=dispatch.dispatch_no, biz_type='issue',
            direction='out', warehouse=self.loc.warehouse, material_code=self.raw.code,
            unit='kg', qty=4, executed_qty=3, status='done')
        recalculate()
        self.assertEqual(self.line(wo).issued, 3)
        self.assertEqual(self.line(wo).shortage, 1)

    def test_mixed_issue_sources_are_deduplicated_per_material(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        from mes.models import DispatchList
        from om.material_planning import issued_supply

        wo = self.wo()
        dispatch = DispatchList.objects.create(dispatch_no='MRP-MIXED',
            work_order=wo, workshop='flexo', plan_qty=60)
        issue = MaterialIssue.objects.create(issue_no='MRP-MIXED-ISSUE',
            dispatch_no=dispatch.dispatch_no, work_order_no=wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code='MAT-A', unit='kg',
                                         need_qty=2, issued_qty=2)
        for code, qty in [('MAT-A', 2), ('MAT-B', 3)]:
            MaterialDispatch.objects.create(dispatch_no='MRP-MIXED-'+code,
                source_type='dispatch', source_no=dispatch.dispatch_no, biz_type='issue',
                direction='out', warehouse=self.loc.warehouse, material_code=code,
                unit='kg', qty=qty, executed_qty=qty, status='done')
        supply = issued_supply(wo)
        self.assertEqual(sum(x['qty'] for x in supply.items['MAT-A']), 2)
        self.assertEqual(sum(x['qty'] for x in supply.items['MAT-B']), 3)

    def test_mixed_issue_sources_block_unreconciled_plan(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        from mes.models import DispatchList
        wo = self.wo()
        dispatch = DispatchList.objects.create(dispatch_no="MRP-AMBIGUOUS", work_order=wo, workshop="flexo", plan_qty=60)
        issue = MaterialIssue.objects.create(issue_no="MRP-AMBIGUOUS-I", dispatch_no=dispatch.dispatch_no, work_order_no=wo.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code=self.raw.code, unit="kg", need_qty=3, issued_qty=2)
        MaterialDispatch.objects.create(dispatch_no="MRP-AMBIGUOUS-D", source_type="dispatch", source_no=dispatch.dispatch_no, biz_type="issue", direction="out", warehouse=self.loc.warehouse, material_code=self.raw.code, unit="kg", qty=3, executed_qty=3, status="done")
        recalculate()
        plan = self.plan(wo)
        self.assertEqual(plan.status, "blocked")
        self.assertTrue(any("多种领料记录" in message for message in plan.messages))
        with self.assertRaises(ValueError):
            confirm_plan(plan.pk, plan.revision, self.user)

    def test_later_order_blocked_when_earlier_issue_is_ambiguous(self):
        from mds.models import MaterialDispatch, MaterialIssue, MaterialIssueLine
        from mes.models import DispatchList
        first = self.wo(60)
        second = self.wo(40)
        dispatch = DispatchList.objects.create(dispatch_no="MRP-EARLIER-AMB", work_order=first, workshop="flexo", plan_qty=60)
        issue = MaterialIssue.objects.create(issue_no="MRP-EARLIER-I", dispatch_no=dispatch.dispatch_no, work_order_no=first.wo_no)
        MaterialIssueLine.objects.create(issue=issue, material_code=self.raw.code, unit="kg", need_qty=3, issued_qty=2)
        MaterialDispatch.objects.create(dispatch_no="MRP-EARLIER-D", source_type="dispatch", source_no=dispatch.dispatch_no, biz_type="issue", direction="out", warehouse=self.loc.warehouse, material_code=self.raw.code, unit="kg", qty=3, executed_qty=3, status="done")
        recalculate()
        plan = self.plan(second)
        self.assertEqual(plan.status, "blocked")
        from om.material_planning import plan_row
        self.assertEqual(plan_row(plan)["status_label"], "待核对")
        self.assertTrue(any("前序有 1 张" in message for message in plan.messages))
        with self.assertRaises(ValueError):
            confirm_plan(plan.pk, plan.revision, self.user)

    def test_return_reduces_same_dispatch_issued_quantity(self):
        from mds.models import MaterialDispatch
        from mes.models import DispatchList
        wo = self.wo()
        dispatch = DispatchList.objects.create(dispatch_no="MRP-RETURN-D", work_order=wo, workshop="flexo", plan_qty=60)
        for suffix, kind, direction, quantity in [("ISSUE", "issue", "out", 4), ("RETURN", "return", "in", 1)]:
            MaterialDispatch.objects.create(dispatch_no="MRP-RETURN-"+suffix, source_type="dispatch", source_no=dispatch.dispatch_no, biz_type=kind, direction=direction, warehouse=self.loc.warehouse, material_code=self.raw.code, unit="kg", qty=quantity, executed_qty=quantity, status="done")
        recalculate()
        self.assertEqual(self.line(wo).issued, 3)
        self.assertEqual(self.line(wo).shortage, 3)

    def test_unmatched_return_blocks_plan(self):
        from mds.models import MaterialDispatch
        from mes.models import DispatchList
        wo = self.wo()
        dispatch = DispatchList.objects.create(dispatch_no="MRP-RETURN-UNMATCHED", work_order=wo, workshop="flexo", plan_qty=60)
        MaterialDispatch.objects.create(dispatch_no="MRP-RETURN-ONLY", source_type="dispatch", source_no=dispatch.dispatch_no, biz_type="return", direction="in", warehouse=self.loc.warehouse, material_code=self.raw.code, unit="kg", qty=1, executed_qty=1, status="done")
        recalculate()
        plan = self.plan(wo)
        self.assertEqual(plan.status, "blocked")
        self.assertTrue(any("退料无法与已领量核对" in message for message in plan.messages))

    def test_pending_return_blocks_material_plan(self):
        from mds.models import MaterialDispatch
        from mes.models import DispatchList
        wo = self.wo()
        dispatch = DispatchList.objects.create(dispatch_no="MRP-PENDING-RETURN-D", work_order=wo, workshop="flexo", plan_qty=60)
        MaterialDispatch.objects.create(dispatch_no="MRP-PENDING-RETURN", source_type="dispatch", source_no=dispatch.dispatch_no, biz_type="return", direction="in", warehouse=self.loc.warehouse, material_code=self.raw.code, unit="kg", qty=1, executed_qty=0, status="submitted")
        recalculate()
        plan = self.plan(wo)
        self.assertEqual(plan.status, "blocked")
        self.assertTrue(any("退料正在执行" in message for message in plan.messages))

    def test_work_order_level_dispatch_issue_and_return_count(self):
        from mds.models import MaterialDispatch
        wo = self.wo()
        for suffix, kind, direction, qty in [("ISSUE", "issue", "out", 4), ("RETURN", "return", "in", 1)]:
            MaterialDispatch.objects.create(dispatch_no="MRP-WO-"+suffix, source_type="work_order", source_no=wo.wo_no, biz_type=kind, direction=direction, warehouse=self.loc.warehouse, material_code=self.raw.code, unit="kg", qty=qty, executed_qty=qty, status="done")
        recalculate()
        self.assertEqual(self.line(wo).issued, 3)
        self.assertEqual(self.line(wo).shortage, 3)

    def test_manual_work_order_and_convert_response_include_plan(self):
        r=self.client.post('/api/v1/om/orders/'+str(self.order_flexo.pk)+'/convert/',{'plan_qty':40},format='json')
        data=self.data(r);self.assertEqual(data['material_plan']['shortage_count'],1)
        r=self.client.post('/api/v1/mes/work-orders/',{'sales_order':self.order_flexo.pk,'product':self.p_flexo.pk,'plan_qty':10},format='json')
        self.data(r);self.assertEqual(MaterialPlan.objects.count(),2)

    def test_scope_and_confirmation_permissions(self):
        wo=self.wo();p=self.plan(wo)
        sales=make_user('mrp_sales',role='销售员');self.client.force_login(sales)
        self.assertEqual(self.client.post(f'/api/v1/om/purchase/material-plans/{p.pk}/confirm/',{'revision':p.revision}).status_code,403)
        with as_workshops({'bag'}):
            from om.material_api import plans
            self.assertFalse(plans().filter(pk=p.pk).exists())
        planner=make_user('mrp_planner',role='计划员');self.client.force_login(planner)
        self.data(self.client.post(f'/api/v1/om/purchase/material-plans/{p.pk}/confirm/',{'revision':p.revision},format='json'))

    def test_cycle_is_blocked_without_partial_procurement(self):
        BomHeader.objects.filter(pk=self.header.pk).update(status='draft')
        semi=Product.objects.create(code='MRP-CYCLE',name='循环子件',product_type='semi',unit='piece')
        h,r=self.bom(semi,1,'piece')
        Bom.objects.create(product=semi,header=h,parent=r,material=self.p_flexo,quantity=1,unit='piece')
        self.audit(h)
        Bom.objects.create(product=self.p_flexo,header=self.header,parent=self.root,material=semi,quantity=1,unit='piece')
        self.audit(self.header);wo=self.wo();p=self.plan(wo)
        self.assertEqual(p.status,'blocked');self.assertIn('循环',str(p.messages));self.assertEqual(p.lines.count(),0)

    def test_blocked_plan_does_not_claim_zero_shortages(self):
        from om.material_planning import plan_row
        BomHeader.objects.filter(pk=self.header.pk).update(status='draft')
        wo = self.wo()
        plan = self.plan(wo)
        self.assertEqual(plan.status, 'blocked')
        self.assertIsNone(plan_row(plan)['shortage_count'])

    def test_pushed_plan_with_unverified_supply_remains_pushed_and_can_recalculate(self):
        wo = self.wo()
        plan = self.plan(wo)
        confirm_plan(plan.pk, plan.revision, self.user)
        external = Warehouse.objects.create(code='MRP-EXTERNAL-REVIEW', name='外部原料仓',
                                            wtype='raw', stock_owner='external')
        recalculate()
        plan.refresh_from_db()
        row = plan_row(plan)
        self.assertEqual(plan.status, 'confirmed')
        self.assertEqual(row['status_label'], '已推送 · 待核对')
        self.assertFalse(row['calculation_ready'])
        self.assertIsNone(row['shortage_count'])
        self.assertFalse(row['can_confirm'])
        self.assertTrue(row['can_recalculate'])
        self.assertEqual(PurchaseDemand.objects.filter(material_plan=plan).count(), 1)
        external.delete()
        response = self.client.post(f'/api/v1/om/purchase/material-plans/{plan.pk}/recalculate/', {}, format='json')
        data = self.data(response)
        self.assertTrue(data['calculation_ready'])
        self.assertEqual(data['status_label'], '已推送')
        self.assertEqual(data['shortage_count'], 0)
        self.assertEqual(PurchaseDemand.objects.filter(material_plan=plan).count(), 1)

    def test_changed_product_does_not_erase_pushed_status(self):
        wo = self.wo()
        plan = self.plan(wo)
        confirm_plan(plan.pk, plan.revision, self.user)
        replacement = Product.objects.create(code='MRP-OTHER-PRODUCT', name='其他产品', product_type='raw', unit='piece')
        WorkOrder.objects.filter(pk=wo.pk).update(product=replacement)
        recalculate()
        plan.refresh_from_db()
        row = plan_row(plan)
        self.assertEqual(plan.status, 'confirmed')
        self.assertEqual(row['status_label'], '已推送 · 待核对')
        self.assertFalse(row['calculation_ready'])
        self.assertIsNone(row['shortage_count'])
        self.assertFalse(row['can_confirm'])
        self.assertTrue(row['can_recalculate'])
        self.assertEqual(PurchaseDemand.objects.filter(material_plan=plan).count(), 1)

    def test_legacy_plan_requires_recalculation_before_reporting_shortage(self):
        wo = self.wo()
        plan = self.plan(wo)
        MaterialPlan.objects.filter(pk=plan.pk).update(calculation_errors=None)
        plan.refresh_from_db()
        row = plan_row(plan)
        self.assertFalse(row['calculation_ready'])
        self.assertIsNone(row['shortage_count'])
        self.assertFalse(row['can_confirm'])
        self.assertTrue(row['can_recalculate'])

    def test_pending_outbound_and_cancelled_demand(self):
        self.stock(10)
        WarehouseTask.objects.create(task_no='MRP-PICK',task_type='pick',material_code=self.raw.code,unit='kg',quantity=7,from_location=self.loc)
        PurchaseDemand.objects.create(demand_no='MRP-CANCEL',material_code=self.raw.code,material_name=self.raw.name,unit='kg',quantity=10,needed_on=timezone.localdate(),status='cancelled')
        wo=self.wo();l=self.line(wo)
        self.assertEqual(l.stock,3);self.assertEqual(l.requested,0);self.assertEqual(l.shortage,3)

    def test_task_only_reserves_its_location_and_batch(self):
        self.stock(2, batch='B1')
        self.stock(1, batch='B2')
        other = Location.objects.create(warehouse=self.loc.warehouse, code='MRP-OTHER')
        self.stock(5, location=other, batch='B1')
        WarehouseTask.objects.create(task_no='MRP-EXACT-PICK', task_type='pick',
            material_code=self.raw.code, unit='kg', quantity=5,
            from_location=self.loc, batch_no='B1')
        wo = self.wo()
        self.assertEqual(self.line(wo).stock, 6)
        self.assertEqual(self.line(wo).shortage, 0)

    def test_specific_batch_task_is_allocated_before_unspecified(self):
        self.stock(3, batch='B1')
        self.stock(3, batch='B2')
        other = Location.objects.create(warehouse=self.loc.warehouse, code='MRP-REMAIN')
        self.stock(6, location=other, batch='B3')
        WarehouseTask.objects.create(task_no='MRP-ANY', task_type='pick',
            material_code=self.raw.code, unit='kg', quantity=3, from_location=self.loc)
        WarehouseTask.objects.create(task_no='MRP-SPECIFIC', task_type='pick',
            material_code=self.raw.code, unit='kg', quantity=3, from_location=self.loc, batch_no='B1')
        wo = self.wo()
        self.assertEqual(self.line(wo).stock, 6)
        self.assertEqual(self.line(wo).shortage, 0)

    def test_external_stock_cannot_be_treated_as_local(self):
        self.wh.stock_owner='external';self.wh.save();self.stock(100)
        wo=self.wo();self.assertEqual(self.plan(wo).status,'blocked');self.assertEqual(self.line(wo).stock,0)

    def test_confirmed_shortage_continues_through_procurement_and_putaway(self):
        self.stock(2);wo=self.wo();p=self.plan(wo);confirm_plan(p.pk,p.revision,self.user)
        d=PurchaseDemand.objects.get();prefix='/api/v1/om/purchase/'
        self.data(self.client.post(prefix+f'demands/{d.pk}/approve/',{'revision':d.revision},format='json'))
        supplier=Supplier.objects.create(code='MRP-FULL',name='闭环测试供应商')
        o=self.data(self.client.post(prefix+'orders/',{'supplier':supplier.pk,'warehouse':self.wh.pk,'delivery_date':str(timezone.localdate()),'lines':[{'demand':d.pk,'price':'2'}]},format='json'))
        o=self.data(self.client.post(prefix+f"orders/{o['id']}/issue/",{'revision':o['revision']},format='json'))
        import uuid
        o=self.data(self.client.post(prefix+f"orders/{o['id']}/receive/",{'line':o['lines'][0]['id'],'request_key':str(uuid.uuid4()),'accepted':'4','rejected':'0','batch_no':'MRP-FULL','target_location':self.loc.pk},format='json'))
        from wms.services import complete_warehouse_task
        complete_warehouse_task(WarehouseTask.objects.get(task_no=o['lines'][0]['receipts'][0]['task_no']),actor=self.user.username)
        recalculate();l=self.line(wo)
        self.assertEqual((l.stock,l.incoming,l.shortage),(6,0,0))
