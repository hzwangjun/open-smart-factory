# -*- coding: utf-8 -*-
"""采集值反写业务设备状态（方案 A）的测试。

这份测试的重点不是"能不能写进去"，而是**"不许写的时候有没有忍住"**：
  · 人工置的 fault / manual / estop 不能被采集改回 online
  · 权限/校验失败不能被当成"设备离线"
  · 没关联 IoT 的业务设备，横扫不能去动它

这几条如果只写正向用例，全绿也说明不了问题 —— 它们都是"不该发生的事
发生了"才叫 bug，而且发生时**不报错**，只是大屏上多了个假的绿点/红点。
"""

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from wcs.models import EquipmentStatus, StatusSource, WcsEquipment

from .http_client import IntegrationError
from .iot_service import enqueue, process_job
from .models import Device, IotSource, ThingModel, ThingProperty
from .status_bridge import bridge_reachability, sweep_stale_equipment


class StatusBridgeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser("bridge-admin", password="test")
        self.model = ThingModel.objects.create(code="MODEL-B", name="设备")
        ThingProperty.objects.create(thing_model=self.model, identifier="temperature",
                                     name="温度", data_type="float", max_value=300)

        # 业务设备台账（仓库大屏/孪生/WCS 任务池读的就是它）
        self.equipment = WcsEquipment.objects.create(
            code="EQ-STACKER-01", name="堆垛机 01", equipment_type="stacker")

        # IoT 南向设备，关联到上面那台台账
        self.device = Device.objects.create(code="DEV-01", name="堆垛机 01",
                                            thing_model=self.model, equipment=self.equipment)
        self.source = IotSource.objects.create(
            code="PLC-B", name="PLC", kind="modbus_tcp", device=self.device,
            thing_model=self.model, enabled=True,
            config={"host": "127.0.0.1", "port": 15020},
            mappings={"temperature": "holding:0:float32"}, created_by=self.user)

    # ---------- 辅助 ----------
    def _readings(self, value=150):
        return [{"external_id": "A1", "name": "堆垛机 01",
                 "values": {"temperature": value},
                 "collected_at": timezone.now().isoformat()}]

    def _run(self, value=150):
        job = enqueue(self.source, self.user, "collect")
        with patch("openplatform.iot_service.read_source", return_value=self._readings(value)):
            process_job(job.pk)
        job.refresh_from_db()
        return job

    def _set_status(self, status, source=StatusSource.MANUAL):
        """模拟人工/上位把状态改成某个值。"""
        self.equipment.status = status
        self.equipment.status_source = source
        self.equipment.save(update_fields=["status", "status_source", "updated_at"])

    # ---------- 正向：可达就记 online ----------
    def test_collect_success_marks_equipment_online(self):
        self.assertEqual(self.equipment.status, EquipmentStatus.OFFLINE)  # 默认离线
        job = self._run()
        self.assertEqual(job.status, "succeeded")
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, EquipmentStatus.ONLINE)
        self.assertEqual(self.equipment.status_source, StatusSource.IOT,
                         "采集写的状态必须标记来源为 iot，否则和人工改动分不开")
        self.assertIsNotNone(self.equipment.last_seen_at)

    def test_status_changed_at_is_refreshed(self):
        """证明反写走了 save()，而不是绕过它的 queryset.update()。"""
        before = self.equipment.status_changed_at
        self._run()
        self.equipment.refresh_from_db()
        self.assertGreater(self.equipment.status_changed_at, before,
                           "status_changed_at 没刷新 ⇒ 绕过了 save()，"
                           "「故障持续多久」会永远是错的")

    # ---------- 反向：通信失败才算离线 ----------
    def test_comm_failure_marks_equipment_offline(self):
        self._set_status(EquipmentStatus.ONLINE, StatusSource.IOT)
        job = enqueue(self.source, self.user, "collect")
        with patch("openplatform.iot_service.read_source",
                   side_effect=IntegrationError("连接超时")):
            process_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, EquipmentStatus.OFFLINE)

    def test_validation_failure_does_not_touch_status(self):
        """**关键**：数据越界/权限失效是我们自己的问题，不是设备离线。

        误判一次，现场正常的设备就会在大屏上变红，然后没人再信这块屏。
        """
        self._set_status(EquipmentStatus.ONLINE, StatusSource.IOT)
        job = self._run(value=999)          # 超过物模型量程 → 校验失败
        self.assertEqual(job.status, "failed")
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, EquipmentStatus.ONLINE,
                         "校验失败被误判成设备离线了")

    # ---------- 硬约束：人工语义的三档不许动 ----------
    def test_fault_is_not_overwritten_by_collect(self):
        """**最核心的一条**：设备报数正常，也不代表故障修好了。

        故障是维修判断，采集说"我还能读到数据"推不出"设备没坏"。
        """
        self._set_status(EquipmentStatus.FAULT)
        self._run()
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, EquipmentStatus.FAULT,
                         "采集把人工置的故障改回去了 —— 现场会误以为已修复")
        self.assertEqual(self.equipment.status_source, StatusSource.MANUAL)
        self.assertIsNotNone(self.equipment.last_seen_at,
                             "即使状态不许改，心跳时间也该记 —— 它确实在报数")

    def test_manual_and_estop_untouched(self):
        for status in (EquipmentStatus.MANUAL, EquipmentStatus.ESTOP):
            with self.subTest(status=status):
                self._set_status(status)
                self._run()
                self.equipment.refresh_from_db()
                self.assertEqual(self.equipment.status, status,
                                 f"{status} 被采集覆盖了；急停/手动是人按的")

    # ---------- 边界 ----------
    def test_device_without_equipment_link_is_noop(self):
        lonely = Device.objects.create(code="DEV-LONELY", name="未关联",
                                       thing_model=self.model)
        result = bridge_reachability(lonely, True)
        self.assertEqual(result, {"handled": False, "status_changed": False},
                         "没关联台账应该安静返回，不许报错、不许乱建关联")

    def test_manual_edit_records_manual_source(self):
        """人工改状态自动标 manual —— 防止人工改动伪装成设备上报。"""
        self._set_status(EquipmentStatus.ONLINE, StatusSource.IOT)
        self.equipment.status = EquipmentStatus.MANUAL
        self.equipment.save(update_fields=["status", "updated_at"])
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status_source, StatusSource.MANUAL)

    # ---------- 横扫：超时回落 ----------
    def test_sweep_falls_back_stale_online(self):
        now = timezone.now()
        self.equipment.status = EquipmentStatus.ONLINE
        self.equipment.status_source = StatusSource.IOT
        self.equipment.last_seen_at = now - timedelta(seconds=600)
        self.equipment.save(update_fields=["status", "status_source", "last_seen_at", "updated_at"])

        changed = sweep_stale_equipment(now=now)
        self.assertEqual(changed, 1)
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, EquipmentStatus.OFFLINE)
        self.assertEqual(self.equipment.status_source, StatusSource.TIMEOUT,
                         "超时回落必须标 timeout，否则看起来像人刚刚点成离线")

    def test_sweep_leaves_fresh_online_alone(self):
        now = timezone.now()
        self.equipment.status = EquipmentStatus.ONLINE
        self.equipment.last_seen_at = now - timedelta(seconds=10)
        self.equipment.save(update_fields=["status", "last_seen_at", "updated_at"])
        self.assertEqual(sweep_stale_equipment(now=now), 0)

    def test_sweep_ignores_equipment_without_iot_device(self):
        """**关键**：没接采集的台账，它的 online 是人工填的，横扫不能动。"""
        manual_eq = WcsEquipment.objects.create(
            code="EQ-MANUAL-01", name="人工维护设备", equipment_type="conveyor",
            status=EquipmentStatus.ONLINE)
        # 故意把心跳设成很久以前，证明"不是靠心跳保护的，是靠没有 iot_devices"
        manual_eq.last_seen_at = timezone.now() - timedelta(days=10)
        manual_eq.save(update_fields=["last_seen_at", "updated_at"])

        sweep_stale_equipment()
        manual_eq.refresh_from_db()
        self.assertEqual(manual_eq.status, EquipmentStatus.ONLINE,
                         "横扫误伤了没有采集来源的业务设备")

    # ---------- 与 SSE 的衔接 ----------
    def test_status_change_publishes_event(self):
        with patch("common.sse.publish") as pub:
            bridge_reachability(self.device, True)
        topics = [c.args[0] for c in pub.call_args_list]
        self.assertIn("wcs.equipment", topics,
                      "状态变化没推事件，大屏就还得等 30 秒轮询")

    def test_publish_failure_does_not_break_collection(self):
        """推送是加速手段，采集是主链路 —— 推送炸了不能连累采集。"""
        with patch("common.sse.publish", side_effect=RuntimeError("管道坏了")):
            result = bridge_reachability(self.device, True)
        self.assertTrue(result["handled"])
        self.equipment.refresh_from_db()
        self.assertEqual(self.equipment.status, EquipmentStatus.ONLINE)
