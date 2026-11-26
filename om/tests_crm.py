from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone
from django.contrib.auth.models import Permission
from rest_framework.test import APIClient
from common.tests import WorldMixin, make_user
from dashboard.roles import MENUS, user_profile
from om.models import SalesOrder
from om.crm_models import CRMProfile, CRMOpportunity, CRMQuotation, CRMStageEvent, CRMReceipt


class CRMTests(WorldMixin,TestCase):
    def setUp(self):
        self.admin=make_user('crm_admin',superuser=True)
        self.sales=make_user('crm_sales',role='销售员')
        self.other=make_user('crm_other',role='销售员')
        self.client=APIClient();self.client.force_authenticate(self.admin);self.client.force_login(self.admin)
        self.customer=self.order_flexo.customer
        CRMProfile.objects.create(customer=self.customer,owner=self.sales)
        self.today=timezone.localdate()

    def post(self,path,data):return self.client.post('/api/v1/om/crm/'+path,data,format='json')
    def data(self,response):
        self.assertLess(response.status_code,300,response.content)
        body=response.json();return body.get('data',body)
    def opportunity(self):
        return self.data(self.post('opportunities/',{'title':'客户定制包装','customer':self.customer.pk,'owner':self.sales.pk,'expected_amount':'1200.00'}))
    def quote(self,opp,price='12.36',discount='5'):
        return self.data(self.post('quotes/',{'opportunity':opp['id'],'valid_until':str(self.today+timedelta(days=30)),'delivery_date':str(self.today+timedelta(days=15)),'lines':[{'product':self.p_flexo.pk,'quantity':'10','price':price,'discount_pct':discount},{'product':self.p_bag.pk,'quantity':'20','price':'3.25','discount_pct':0}]}))
    def action(self,q,verb):return self.post(f"quotes/{q['id']}/{verb}/",{'revision':q['revision']})

    def test_menu_supplier_moves_without_losing_sales_access(self):
        self.assertEqual(MENUS['suppliers'][1],'采购与供应')
        menus={r['id'] for r in user_profile(self.sales)['menus']}
        self.assertTrue({'crm_overview','crm_opportunities','orders','customers','suppliers'}<=menus)

    def test_stage_history_revision_and_lost_reason(self):
        o=self.opportunity()
        r=self.post(f"opportunities/{o['id']}/transition/",{'stage':'qualified','revision':1})
        self.assertEqual(self.data(r)['revision'],2)
        self.assertEqual(self.post(f"opportunities/{o['id']}/transition/",{'stage':'sample','revision':1}).status_code,409)
        self.assertEqual(self.post(f"opportunities/{o['id']}/transition/",{'stage':'lost','revision':2}).status_code,400)
        self.data(self.post(f"opportunities/{o['id']}/transition/",{'stage':'lost','revision':2,'reason':'价格不匹配'}))
        self.assertEqual(list(CRMStageEvent.objects.values_list('stage',flat=True)),['lead','qualified','lost'])

    def test_patch_optimistic_revision_cannot_be_reset(self):
        o=self.opportunity();url=f"/api/v1/om/crm/opportunities/{o['id']}/"
        r=self.client.patch(url,{'revision':1,'title':'修改需求'},format='json')
        self.assertEqual(self.data(r)['revision'],2)
        self.assertEqual(self.client.patch(url,{'revision':1,'title':'旧版覆盖'},format='json').status_code,409)

    def test_quote_review_convert_idempotent_multi_product_and_decimal(self):
        o=self.opportunity();q=self.quote(o)
        self.assertEqual(q['total'],'182.40')
        self.assertEqual(self.action(q,'convert').status_code,400)
        q=self.data(self.action(q,'submit'))
        self.client.force_authenticate(self.sales);self.client.force_login(self.sales)
        self.assertEqual(self.action(q,'approve').status_code,403)
        self.client.force_authenticate(self.admin);self.client.force_login(self.admin)
        q=self.data(self.action(q,'approve'));q=self.data(self.action(q,'convert'))
        ids=[r['order'] for r in q['lines']]
        self.assertEqual(len(set(ids)),2)
        self.assertEqual(sum((v.amount for v in SalesOrder.objects.filter(pk__in=ids)),Decimal(0)),Decimal(q['total']))
        self.data(self.action(q,'convert'))
        self.assertEqual(CRMOpportunity.objects.get(pk=o['id']).stage,'won')
        self.assertEqual(SalesOrder.objects.filter(pk__in=ids).count(),2)
        self.assertTrue(all(s.sales_owner_id==self.sales.pk for s in SalesOrder.objects.filter(pk__in=ids)))

    def test_old_quote_cannot_convert_after_revision(self):
        o=self.opportunity();q=self.quote(o);self.quote(o)
        self.assertEqual(self.action(q,'submit').status_code,400)
        self.assertEqual(list(CRMQuotation.objects.order_by('version').values_list('version',flat=True)),[1,2])

    def test_unauthorized_cross_customer_and_owner(self):
        o=self.opportunity();self.client.force_authenticate(self.other);self.client.force_login(self.other)
        self.assertEqual(self.client.get(f"/api/v1/om/crm/opportunities/{o['id']}/").status_code,404)
        self.assertEqual(self.post('contacts/',{'customer':self.customer.pk,'name':'采购联系人'}).status_code,403)
        self.assertEqual(self.post('opportunities/',{'title':'越权','owner':self.sales.pk,'prospect_name':'潜客'}).status_code,403)

    def test_shared_customer_contact_access_and_readonly(self):
        p=self.customer.crm;p.shared_with.add(self.other)
        self.client.force_authenticate(self.other);self.client.force_login(self.other)
        self.data(self.post('contacts/',{'customer':self.customer.pk,'name':'采购联系人','email':'buyer@example.com'}))
        visitor=make_user('crm_readonly',role='只读访客');visitor.user_permissions.add(Permission.objects.get(codename='view_salesorder',content_type__app_label='om'))
        self.client.force_authenticate(visitor);self.client.force_login(visitor)
        self.assertEqual(self.post('opportunities/',{'title':'不应创建'}).status_code,403)

    def test_activity_complete_and_customer_mismatch(self):
        o=self.opportunity()
        self.assertEqual(self.post('activities/',{'opportunity':o['id'],'customer':self.order_bag.customer_id,'owner':self.sales.pk,'content':'错误客户'}).status_code,400)
        a=self.data(self.post('activities/',{'customer':self.customer.pk,'owner':self.sales.pk,'content':'下周打样','kind':'sample'}))
        self.assertEqual(self.post(f"activities/{a['id']}/complete/",{}).status_code,400)
        done=self.data(self.post(f"activities/{a['id']}/complete/",{'outcome':'样品通过'}))
        again=self.data(self.post(f"activities/{a['id']}/complete/",{'outcome':'重复覆盖'}))
        self.assertEqual(done['outcome'],again['outcome'])

    def test_receipt_duplicates_overpayment_and_immutable(self):
        s=self.order_flexo;s.price=Decimal('1.25');s.sales_owner=self.sales;s.save()
        payload={'order':s.pk,'reference':'BANK-01','amount':'100','received_on':str(self.today)}
        r=self.data(self.post('receipts/',payload))
        self.assertEqual(self.post('receipts/',payload).status_code,400)
        self.assertEqual(self.post('receipts/',{**payload,'reference':'BANK-02','amount':'26'}).status_code,400)
        self.assertEqual(self.client.patch(f"/api/v1/om/crm/receipts/{r['id']}/",{'amount':'1'},format='json').status_code,400)
        self.assertEqual(CRMReceipt.objects.count(),1)

    def test_overview_does_not_invent_price_mix_units_or_conversion(self):
        s=self.order_flexo;s.price=Decimal('1.25');s.business_date=self.today;s.sales_owner=self.sales;s.save()
        s=self.order_bag;s.price=Decimal('99');s.status='cancelled';s.save()
        self.opportunity()
        response=self.data(self.client.get('/api/v1/om/crm/overview/'))
        self.assertEqual(response['kpis']['order_amount'],'125.00')
        self.assertEqual(response['warnings']['unpriced_orders'],1)
        self.assertIsNone(response['kpis']['win_rate'])
        self.assertEqual(sum(r['count'] for r in response['funnel']),1)
        self.client.force_authenticate(self.other);self.client.force_login(self.other)
        empty=self.data(self.client.get('/api/v1/om/crm/overview/'))
        self.assertEqual(empty['kpis']['order_count'],0)

    def test_customer_360_and_unique_month_target(self):
        self.opportunity()
        details=self.data(self.client.get(f'/api/v1/om/crm/customers/{self.customer.pk}/'))
        self.assertEqual(len(details['opportunities']),1)
        target={'owner':self.sales.pk,'month':str(self.today.replace(day=1)),'amount':'1000'}
        self.data(self.post('targets/',target))
        self.assertEqual(self.post('targets/',target).status_code,400)
        self.assertEqual(self.post('targets/',{**target,'month':str(self.today.replace(day=2))}).status_code,400)

    def test_negative_invalid_and_direct_win_rejected(self):
        self.assertEqual(self.post('opportunities/',{'owner':self.sales.pk,'title':'错误','prospect_name':'潜客','expected_amount':'-1'}).status_code,400)
        o=self.opportunity()
        self.assertEqual(self.post(f"opportunities/{o['id']}/transition/",{'stage':'won','revision':1}).status_code,400)
        self.assertEqual(self.client.get('/api/v1/om/crm/overview/?start=2026-10-02&end=2026-10-01').status_code,400)

