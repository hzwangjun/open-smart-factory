"""交期版本 / 改期留痕（TOC 规划 §9.7：重承诺交期要留版本）。

锁五件事：
1. 改单把交付日期真的改了 → 落一条 DeliveryChange（旧/新/时刻/操作人），
   `delivery_change_reason` 随同一次 PATCH 带进来就记原因；
2. 只改备注、或交付日期填同一个值 → 不记（不是改期）；
3. 连续改期保留完整历史（旧→新逐版本串起来），`SalesOrder.delivery_date` 恒为最新；
4. 现有改单表单没有原因输入 → 原因允许为空（不拦正常改单）；
5. 老数据不需要回填：没有变更记录就表示"从未改期"。
"""
from datetime import date
from decimal import Decimal

from django.test import TestCase

from common.tests import WorldMixin, make_user
from om.models import DeliveryChange, SalesOrder


class DeliveryChangeTests(WorldMixin, TestCase):
    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_due_changer", role="计划员")
        self.client.force_login(self.user)

    def _order(self, no, due="2030-01-10"):
        return SalesOrder.objects.create(
            order_no=no, customer=self.order_flexo.customer,
            product=self.p_flexo, total_qty=Decimal("100"),
            delivery_date=due)

    def _patch(self, order, payload):
        return self.client.patch(f"/api/v1/om/orders/{order.pk}/", payload,
                                 content_type="application/json")

    def test_patch_changing_delivery_date_records_version_with_reason(self):
        order = self._order("QA-DC-1")
        r = self._patch(order, {"delivery_date": "2030-01-20",
                                "delivery_change_reason": "客户要求延期"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        order.refresh_from_db()
        self.assertEqual(order.delivery_date, date(2030, 1, 20))
        change = DeliveryChange.objects.get(order=order)
        self.assertEqual(change.old_date, date(2030, 1, 10))
        self.assertEqual(change.new_date, date(2030, 1, 20))
        self.assertEqual(change.reason, "客户要求延期")
        self.assertEqual(change.created_by_id, self.user.pk)

    def test_patch_without_delivery_change_records_nothing(self):
        order = self._order("QA-DC-2")
        r = self._patch(order, {"remark": "仅改备注"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertFalse(DeliveryChange.objects.filter(order=order).exists())

    def test_same_delivery_date_is_not_a_change(self):
        order = self._order("QA-DC-3")
        r = self._patch(order, {"delivery_date": "2030-01-10",
                                "delivery_change_reason": "重复提交"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertFalse(DeliveryChange.objects.filter(order=order).exists())

    def test_multiple_reschedules_keep_full_history(self):
        order = self._order("QA-DC-4")
        for new_date, reason in (("2030-01-15", "缺料"),
                                 ("2030-01-25", "产能调整")):
            r = self._patch(order, {"delivery_date": new_date,
                                    "delivery_change_reason": reason})
            self.assertEqual(r.status_code, 200, r.content[:400])
        changes = list(DeliveryChange.objects.filter(order=order)
                       .order_by("created_at", "id"))
        self.assertEqual(
            [(c.old_date, c.new_date, c.reason) for c in changes],
            [(date(2030, 1, 10), date(2030, 1, 15), "缺料"),
             (date(2030, 1, 15), date(2030, 1, 25), "产能调整")])
        order.refresh_from_db()
        self.assertEqual(order.delivery_date, date(2030, 1, 25),
                         "订单上的交期恒为最新承诺")

    def test_missing_reason_allowed_for_current_edit_form(self):
        order = self._order("QA-DC-5")
        r = self._patch(order, {"delivery_date": "2030-02-01"})
        self.assertEqual(r.status_code, 200, r.content[:400])
        change = DeliveryChange.objects.get(order=order)
        self.assertEqual(change.reason, "")
        self.assertEqual(change.old_date, date(2030, 1, 10))
        self.assertEqual(change.new_date, date(2030, 2, 1))
