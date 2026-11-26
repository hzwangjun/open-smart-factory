from django.contrib.auth.models import Permission
from django.test import TestCase
from common.tests import WorldMixin, FLEXO, BAG, make_user, make_work_order
from mes.models import ReportRecord


class ReportPermissionTests(WorldMixin, TestCase):
    def test_permission_and_workshop_scope(self):
        wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
        other = make_work_order(self.order_bag, BAG, plan_qty="10")
        dispatch = wo.dispatches.get()
        dispatch.plan_qty = 10
        dispatch.save(update_fields=["plan_qty"])
        user = make_user("report-scope-test", workshops=[FLEXO])
        self.client.force_login(user)
        url = f"/api/v1/mes/work-orders/{wo.pk}/report/"
        before = ReportRecord.objects.count()
        denied = self.client.post(url, {"qty": 1, "dispatch_id": dispatch.pk})
        self.assertEqual(denied.status_code, 403)
        wo.refresh_from_db()
        self.assertEqual(wo.good_qty, 0)
        self.assertEqual(ReportRecord.objects.count(), before)
        user.user_permissions.add(Permission.objects.get(content_type__app_label="mes", codename="change_workorder"))
        self.client.force_login(user)
        blocked = self.client.post(f"/api/v1/mes/work-orders/{other.pk}/report/", {"qty": 1})
        self.assertEqual(blocked.status_code, 404)
        self.assertEqual(ReportRecord.objects.count(), before)
        allowed = self.client.post(url, {"qty": 1, "dispatch_id": dispatch.pk})
        self.assertEqual(allowed.status_code, 200, allowed.content[:500])
        wo.refresh_from_db()
        self.assertEqual(wo.good_qty, 1)
        self.assertEqual(ReportRecord.objects.count(), before + 1)
