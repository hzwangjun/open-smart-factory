"""派工单「放行时刻」（TOC 规划 §9.7 静默失真口径）。

锁六件事：
1. 确认派工写入独立时间戳：批量派工时直接指定机台（建单即已派工）与
   `assign()`（待派工→已派工）都要写；
2. 没机台、停在待派工的单**不写**（还没放行）；
3. 撤回派工清空它（撤回到待派工 = 撤销这次放行），重新确认派工刷新为新的时刻；
4. 报工对 pending 的自动补齐（走 assign）也算确认事件，不能漏；
5. 老数据 / 直接 create(status=assigned) 的行保持 NULL —— 不回填代理值；
6. 对外只读，不能通过 PATCH 改放行时刻。
"""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from common.tests import FLEXO, WorldMixin, make_user, make_work_order
from mes.models import DispatchList, DispatchStatus
from mes.serializers import DispatchListSerializer


class DispatchReleasedAtTests(WorldMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.wo = make_work_order(cls.order_flexo, FLEXO, plan_qty="100",
                                 with_dispatch=False)
        cls.machine = cls.m_flexo

    def _pending(self, no):
        return DispatchList.objects.create(
            dispatch_no=no, work_order=self.wo, workshop=FLEXO,
            machine=self.machine, plan_qty=Decimal("10"),
            status=DispatchStatus.PENDING)

    def test_bulk_dispatch_sets_released_at_only_when_assigned(self):
        rows = DispatchList.dispatch_from_work_order(self.wo, [
            {"workshop": FLEXO, "plan_qty": "10", "machine_id": self.machine.pk},
            {"workshop": FLEXO, "plan_qty": "10"},
        ], actor="")
        assigned, pending = rows
        self.assertEqual(assigned.status, DispatchStatus.ASSIGNED)
        self.assertIsNotNone(assigned.released_at,
                             "建单即已派工（给了机台）= 确认派工，必须记放行时刻")
        self.assertEqual(pending.status, DispatchStatus.PENDING)
        self.assertIsNone(pending.released_at, "待派工单还没放行，不许写放行时刻")

    def test_assign_writes_released_at(self):
        d = self._pending("QA-RL-ASSIGN")
        self.assertIsNone(d.released_at)
        d.assign()
        d.save()
        d.refresh_from_db()
        self.assertEqual(d.status, DispatchStatus.ASSIGNED)
        self.assertIsNotNone(d.released_at)

    def test_assign_endpoint_returns_released_at(self):
        from dashboard.roles import sync_roles

        sync_roles()
        user = make_user("qa_release_assigner", role="车间主任",
                         workshops=(FLEXO,))
        self.client.force_login(user)
        d = self._pending("QA-RL-API")
        r = self.client.post(f"/api/v1/mes/dispatches/{d.pk}/assign/")
        self.assertEqual(r.status_code, 200, r.content[:400])
        self.assertIsNotNone(r.json()["released_at"])
        d.refresh_from_db()
        self.assertIsNotNone(d.released_at)

    def test_withdraw_clears_and_reassign_refreshes(self):
        old = timezone.now() - timedelta(hours=2)
        d = DispatchList.objects.create(
            dispatch_no="QA-RL-WD", work_order=self.wo, workshop=FLEXO,
            machine=self.machine, plan_qty=Decimal("10"),
            status=DispatchStatus.ASSIGNED, actual_start=old, released_at=old)
        d.withdraw(reason="QA 撤回")
        d.save()
        d.refresh_from_db()
        self.assertIsNone(d.released_at, "撤回到待派工必须清空放行时刻")
        self.assertIsNone(d.actual_start)
        d.machine = self.machine
        d.assign()
        d.save()
        d.refresh_from_db()
        self.assertIsNotNone(d.released_at)
        self.assertGreater(d.released_at, old, "重新确认派工应刷新为新的放行时刻")

    def test_report_on_pending_backfills_release_event(self):
        d = self._pending("QA-RL-REPORT")
        d.report(2)
        self.assertEqual(d.status, DispatchStatus.RUNNING)
        self.assertIsNotNone(d.released_at, "报工补齐 pending→assigned 也是一次确认派工")

    def test_legacy_assigned_row_keeps_null_until_confirmed(self):
        d = DispatchList.objects.create(
            dispatch_no="QA-RL-LEGACY", work_order=self.wo, workshop=FLEXO,
            machine=self.machine, plan_qty=Decimal("10"),
            status=DispatchStatus.ASSIGNED)
        self.assertIsNone(d.released_at, "老数据不回填代理值（created_at / actual_start）")

    def test_released_at_is_read_only_on_api(self):
        s = DispatchListSerializer(instance=object())
        self.assertIn("released_at", s.fields)
        self.assertTrue(s.fields["released_at"].read_only,
                        "放行时刻只能由确认派工事件写入，不能 PATCH")
