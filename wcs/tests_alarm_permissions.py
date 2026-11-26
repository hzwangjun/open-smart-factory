from django.contrib.auth.models import Group, User
from django.test import TestCase

from dashboard.roles import sync_roles
from wcs.models import EquipmentAlarm, WcsEquipment
from wms.models import Warehouse


class AlarmReportReadonlyTests(TestCase):
    def setUp(self):
        sync_roles()
        warehouse = Warehouse.objects.create(code="AL-PERM-WH", name="演示仓", wtype="raw")
        self.equipment = WcsEquipment.objects.create(code="AL-PERM-EQ", name="演示设备", equipment_type="conveyor", warehouse=warehouse)
        self.user = User.objects.create_user("alarm_readonly", password="x")
        self.user.groups.add(Group.objects.get(name="只读访客"))
        self.client.force_login(self.user)

    def test_readonly_cannot_report_alarm(self):
        response = self.client.post('/api/v1/wcs/alarms/report/', {'equipment_code': self.equipment.code, 'alarm_code': 'E01', 'message': '演示报警'}, content_type='application/json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(EquipmentAlarm.objects.count(), 0)

    def test_readonly_cannot_ack_or_clear(self):
        alarm = EquipmentAlarm.objects.create(alarm_no="AL-PERM-1", equipment=self.equipment, alarm_code="E02", message="演示报警")
        for action in ("ack", "clear"):
            response = self.client.post(f"/api/v1/wcs/alarms/{alarm.pk}/{action}/")
            self.assertEqual(response.status_code, 403)
            alarm.refresh_from_db()
            self.assertEqual(alarm.status, "open")
