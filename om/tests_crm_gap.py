"""销售管理补齐功能的判据测试（开票/退款/预收/账龄/ERP 同步）。

变异自证提示（C-403）：每条断言都对应一个可写回的违规。例如把 paid_amount 的
kind 过滤删掉，test_advance_does_not_reduce_balance 必须变红。
"""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from common.tests import WorldMixin, make_user
from om.crm_models import CRMProfile, CRMReceipt, CRMInvoice, CRMRefund
from om.models import SalesOrder
from openplatform.erp_sync import reset_idempotent_cache, RETRY_MINUTES


class CRMGapTests(WorldMixin, TestCase):
    def setUp(self):
        self.admin = make_user('gap_admin', superuser=True)
        self.sales = make_user('gap_sales', role='销售员')
        self.client = APIClient()
        self.client.force_authenticate(self.admin)
        self.client.force_login(self.admin)
        self.customer = self.order_flexo.customer
        CRMProfile.objects.create(customer=self.customer, owner=self.sales)
        self.today = timezone.localdate()
        reset_idempotent_cache()

    def post(self, path, data):
        return self.client.post('/api/v1/om/crm/' + path, data, format='json')

    def data(self, resp):
        self.assertLess(resp.status_code, 300, resp.content)
        body = resp.json()
        return body.get('data', body)

    def priced_order(self, price='100.00', qty='1', days_ago=40):
        s = self.order_flexo
        s.price = Decimal(price); s.total_qty = Decimal(qty)
        s.sales_owner = self.sales
        s.business_date = self.today - timedelta(days=days_ago)
        s.delivery_date = self.today - timedelta(days=days_ago - 10)
        s.save()
        return s

    # ---------- 应收账龄 ----------
    def test_aging_bands_and_unpriced_excluded(self):
        s = self.priced_order('100.00', '1', days_ago=100)  # 逾期约 90 天 → 90+ 档
        detail = self.data(self.client.get(f'/api/v1/om/crm/customers/{self.customer.pk}/'))
        aging = detail['aging']
        # 账龄合计 = 未结清订单额；本单已计价 100、无收款 → 余额 100。
        self.assertEqual(aging['total'], '100.00')
        self.assertEqual(sum(b['count'] for b in aging['bands']), 1)
        self.assertIn('不等同财务应收', aging['definition'])
        # 未计价订单不进账龄：把价格清空后账龄合计归零。
        s.price = None; s.save()
        detail2 = self.data(self.client.get(f'/api/v1/om/crm/customers/{self.customer.pk}/'))
        self.assertEqual(detail2['aging']['total'], '0.00')
        self.assertEqual(sum(b['count'] for b in detail2['aging']['bands']), 0)

    # ---------- 预收 / 收款 ----------
    def test_advance_does_not_reduce_balance(self):
        s = self.priced_order('100.00', '1')
        self.data(self.post('receipts/', {'order': s.pk, 'reference': 'ADV-01', 'kind': 'advance',
                                          'amount': '100', 'received_on': str(self.today)}))
        detail = self.data(self.client.get(f'/api/v1/om/crm/customers/{self.customer.pk}/'))
        # 预收不算登记收款 → 账龄余额仍是 100。把 kind 过滤删掉这里会变 0，测试红。
        self.assertEqual(detail['aging']['total'], '100.00')

    def test_receipt_over_limit_mentions_amount(self):
        s = self.priced_order('100.00', '1')
        resp = self.post('receipts/', {'order': s.pk, 'reference': 'R-01', 'amount': '101',
                                       'received_on': str(self.today)})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('100.00', resp.json()['detail'])

    # ---------- 开票 ----------
    def test_invoice_limit_void_and_unique(self):
        s = self.priced_order('100.00', '1')
        inv = self.data(self.post('invoices/', {'order': s.pk, 'invoice_no': 'FP-001',
                                                'amount': '60', 'issued_on': str(self.today)}))
        self.assertEqual(inv['customer'], self.customer.pk)  # 客户从订单带出
        # 累计开票 60 + 50 > 100 → 拒
        self.assertEqual(self.post('invoices/', {'order': s.pk, 'invoice_no': 'FP-002',
                                                 'amount': '50', 'issued_on': str(self.today)}).status_code, 400)
        # 发票号唯一
        self.assertEqual(self.post('invoices/', {'order': s.pk, 'invoice_no': 'FP-001',
                                                 'amount': '10', 'issued_on': str(self.today)}).status_code, 400)
        # 作废后有效票归零，可重开全额
        self.data(self.client.patch(f"/api/v1/om/crm/invoices/{inv['id']}/", {'status': 'void'}, format='json'))
        self.data(self.post('invoices/', {'order': s.pk, 'invoice_no': 'FP-003',
                                          'amount': '100', 'issued_on': str(self.today)}))
        # 发票金额/号码不许改
        self.assertEqual(self.client.patch(f"/api/v1/om/crm/invoices/{inv['id']}/",
                                           {'amount': '1'}, format='json').status_code, 400)

    # ---------- 退款 ----------
    def test_refund_limit_and_receipt_immutable(self):
        s = self.priced_order('100.00', '1')
        r = self.data(self.post('receipts/', {'order': s.pk, 'reference': 'R-01', 'amount': '100',
                                              'received_on': str(self.today)}))
        # 可退余额带出
        opts = self.data(self.client.get('/api/v1/om/crm/options/'))
        rec = next(x for x in opts['receipts'] if x['id'] == r['id'])
        self.assertEqual(rec['refundable'], '100.00')
        self.data(self.post('refunds/', {'receipt': r['id'], 'reference': 'RF-01',
                                         'amount': '40', 'refunded_on': str(self.today)}))
        # 累计 40 + 70 > 100 → 拒
        self.assertEqual(self.post('refunds/', {'receipt': r['id'], 'reference': 'RF-02',
                                                'amount': '70', 'refunded_on': str(self.today)}).status_code, 400)
        # 原收款流水仍不可改
        self.assertEqual(self.client.patch(f"/api/v1/om/crm/receipts/{r['id']}/",
                                           {'amount': '1'}, format='json').status_code, 400)

    # ---------- ERP 同步 ----------
    def test_sync_without_vendor_config_returns_503(self):
        s = self.priced_order('100.00', '1')
        r = self.data(self.post('receipts/', {'order': s.pk, 'reference': 'R-01', 'amount': '50',
                                              'received_on': str(self.today)}))
        resp = self.post(f'receipts/{r["id"]}/sync/', {'vendor': 'erp_a'})
        self.assertEqual(resp.status_code, 503, resp.content)
        self.assertIn('settings.ERP_SYNC', resp.json()['detail'])

    @override_settings(ERP_SYNC={'erp_a': {'org_id': 'TEST', 'dry_run': True}})
    def test_sync_dry_run_idempotent_and_status_visible(self):
        s = self.priced_order('100.00', '1')
        r = self.data(self.post('receipts/', {'order': s.pk, 'reference': 'R-01', 'amount': '50',
                                              'received_on': str(self.today)}))
        first = self.data(self.post(f'receipts/{r["id"]}/sync/', {'vendor': 'erp_a'}))
        self.assertEqual(first['status'], 'synced')
        self.assertEqual(first['attempts'], 1)
        # 幂等：第二次同步不发第二次、attempts 不变。
        second = self.data(self.post(f'receipts/{r["id"]}/sync/', {'vendor': 'erp_a'}))
        self.assertEqual(second['attempts'], first['attempts'])
        # 状态在列表可见
        listing = self.data(self.client.get('/api/v1/om/crm/receipts/'))
        self.assertEqual(listing['items'][0]['sync_status'], 'synced')
        self.assertEqual(len(RETRY_MINUTES), 3)
