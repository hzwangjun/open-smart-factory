"""仓储设备的「接入口径」（2026-11-12）。

这一组守的不是功能，是**口径**：这一页到底该出现哪些设备。

三条判据，每条都对应一种"不报错"的坏法：

① 默认列表混进货架 / 显示屏 / 称重模块 —— 它们没有通讯口，
   WCS 不会下任务、IoT 采不到数，用户看到的"设备"有一半不联网，
   而页面不会有任何提示；
② 新建时 `control_access` 留空、`save()` 不兜底 —— 字段是空串，
   而列表按 `control_access__in=['wcs','iot']` 在数据库层过滤，
   结果是"这台设备明明在台账里，列表里没有"，同样不报错；
③ 台账标了"要接"，南向却建不出对应设备 —— 两边数据对不上，
   而两个页面各自看着都正常，只有把两边数出来比才发现。
"""

from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase

from common.models import UserWorkshop
from dashboard.roles import sync_roles
from openplatform.models import Device
from wcs.models import (ControlAccess, EquipmentStage, EquipmentType,
                       WcsEquipment)

EQUIPMENT_URL = "/api/v1/wcs/equipments/"


def _mk(code, etype, name=None, **extra):
    return WcsEquipment.objects.create(
        code=code, name=name or f"{code} 名称", equipment_type=etype, **extra)


class EquipmentAccessDefaultsTests(TestCase):
    """`control_access` 留空时按设备类型兜底 —— 而且 save 的每条路径都要兜住。"""

    def test_default_access_follows_equipment_type(self):
        """输送线/提升机/四向车接 WCS；货架/行吊/升降平台不接入。"""
        cases = {
            "CV-1": (EquipmentType.CONVEYOR, ControlAccess.WCS),
            "ST-1": (EquipmentType.STACKER, ControlAccess.WCS),
            "SC-1": (EquipmentType.SHUTTLE, ControlAccess.WCS),
            "RK-1": (EquipmentType.RACK, ControlAccess.NONE),
            "HO-1": (EquipmentType.HOIST, ControlAccess.NONE),
            "LF-1": (EquipmentType.LIFTER, ControlAccess.NONE),
        }
        for code, (etype, expected) in cases.items():
            eq = _mk(code, etype)
            self.assertEqual(eq.control_access, expected,
                             f"{code}（{etype}）的接入方式应为 {expected}")

    def test_explicit_value_wins_over_type_default(self):
        """一段纯机械输送线（无 PLC）可以单台标成不接入。

        这条是"按类型兜底"的必要出口：类型给的是**默认值**，
        不是"这台设备事实上的接入方式"。没有它，用户会被迫改类型。
        """
        eq = _mk("CV-NO-PLC", EquipmentType.CONVEYOR,
                 control_access=ControlAccess.NONE)
        self.assertEqual(eq.control_access, ControlAccess.NONE)

    def test_partial_update_still_backfills(self):
        """用 update_fields 只改一列时，也要把兜底值写进去。

        坏法：调用方 `save(update_fields=["name"])`，兜底逻辑写在 save 里
        但没把它塞进 update_fields → 数据库里那一行仍是空串，
        而内存里的对象已经有了值。页面按数据库过滤，这台设备就此消失。
        """
        eq = _mk("CV-2", EquipmentType.CONVEYOR)
        # 模拟"迁移没跑、字段还是空串"的历史行
        WcsEquipment.objects.filter(pk=eq.pk).update(control_access="")
        eq.refresh_from_db()
        self.assertEqual(eq.control_access, "")

        eq.name = "改个名字"
        eq.save(update_fields=["name"])
        eq.refresh_from_db()
        self.assertEqual(eq.control_access, ControlAccess.WCS)


class EquipmentListScopeTests(TestCase):
    """列表默认只给接入设备；查全部要显式 `?access=all`。"""

    def setUp(self):
        sync_roles()
        user = User.objects.create_user("qa_scope", password="x", is_staff=True)
        user.groups.add(Group.objects.get(name="仓管员"))
        UserWorkshop.objects.create(user=user, workshop="")
        self.client.force_login(user)

        _mk("STACKER-01", EquipmentType.STACKER)
        _mk("CONV-01", EquipmentType.CONVEYOR)
        _mk("RACK-01", EquipmentType.RACK)
        _mk("ATT-01", EquipmentType.OTHER)

    def _codes(self, query=""):
        body = self.client.get(EQUIPMENT_URL + query).json()
        return sorted(r["code"] for r in body["results"])

    def test_default_list_only_connected(self):
        self.assertEqual(self._codes(), ["CONV-01", "STACKER-01"])

    def test_access_all_returns_everything(self):
        self.assertEqual(self._codes("?access=all"),
                         ["ATT-01", "CONV-01", "RACK-01", "STACKER-01"])

    def test_access_none_returns_asset_only(self):
        self.assertEqual(self._codes("?access=none"), ["ATT-01", "RACK-01"])

    def test_detail_is_not_filtered(self):
        """详情页按 id 取单条：货架被默认口径排除，但点开它必须仍能看规格。

        坏法：把过滤放进 `get_queryset` 而不限制在 list ——
        点「货架」详情直接 404，而 404 看起来像"这条数据没了"。
        """
        rack = WcsEquipment.objects.get(code="RACK-01")
        resp = self.client.get(f"{EQUIPMENT_URL}{rack.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["control_access"], ControlAccess.NONE)

    def test_list_exposes_access_and_iot_count(self):
        """列表要能看出"台账有、南向没建"，否则两边对不上没人发现。"""
        body = self.client.get(EQUIPMENT_URL).json()
        row = next(r for r in body["results"] if r["code"] == "CONV-01")
        self.assertEqual(row["control_access"], ControlAccess.WCS)
        self.assertEqual(row["control_access_display"], "WCS 调度")
        self.assertEqual(row["iot_device_count"], 0)

    def test_stage_filter(self):
        """按环节过滤：现场是按"我这一段"找设备的，不是先按种类找。"""
        _mk("CV-IN", EquipmentType.CONVEYOR, name="入库输送机")
        _mk("CV-OUT", EquipmentType.CONVEYOR, name="出库输送机")
        self.assertEqual(self._codes("?stage=inbound"), ["CV-IN"])
        self.assertEqual(self._codes("?stage=outbound"), ["CV-OUT"])
        # 堆垛机固定属库内
        self.assertEqual(self._codes("?stage=storage"), ["STACKER-01"])
        # 多选（入库口的人常常同时看入库段与通用段）
        self.assertEqual(self._codes("?stage=inbound,shared"),
                         ["CONV-01", "CV-IN"])


class EquipmentStageTests(TestCase):
    """作业环节与「检测与识别设备」的归类口径。

    这一组守的是**不猜**：流向判不出来就记「通用/未标注」。
    猜错的代价比留空大 —— 留空还能被看见，猜错不会。
    """

    def test_type_decides_storage_stage(self):
        """堆垛机 / 四向车 / 货架一定在库内。"""
        for code, etype in (("ST-9", EquipmentType.STACKER),
                            ("SC-9", EquipmentType.SHUTTLE),
                            ("RK-9", EquipmentType.RACK)):
            self.assertEqual(_mk(code, etype).stage, EquipmentStage.STORAGE)

    def test_name_flow_wins_over_type(self):
        """名称写了入库/出库就以名称为准 —— 一台入库输送机确实在入库段。"""
        self.assertEqual(
            _mk("CV-IN", EquipmentType.CONVEYOR, name="入库输送机").stage,
            EquipmentStage.INBOUND)
        self.assertEqual(
            _mk("CV-OUT", EquipmentType.CONVEYOR, name="出库输送机").stage,
            EquipmentStage.OUTBOUND)

    def test_unknown_flow_is_shared_not_guessed(self):
        """名称里没有流向词 → 通用/未标注。不按库区或猜测填成入库。"""
        self.assertEqual(
            _mk("CV-X", EquipmentType.CONVEYOR, name="双链输送机").stage,
            EquipmentStage.SHARED)

    def test_inspection_is_iot_not_wcs(self):
        """检测与识别设备只报结果、不执行动作 —— 接 IoT，不能接 WCS。

        归到 WCS 会让派工逻辑以为它可以被派单，而它连"动"都不会。
        """
        eq = _mk("INS-1", EquipmentType.INSPECTION, name="入库外形检测")
        self.assertEqual(eq.control_access, ControlAccess.IOT)
        self.assertEqual(eq.stage, EquipmentStage.INBOUND)

    def test_importer_splits_inspection_from_other(self):
        """下次从清单导入时也要归对 —— 否则迁移改完，重新导入又变回去。"""
        from wcs.management.commands.import_storage_equipment import Command as ImportCmd

        for name in ("入库外形检测", "称重模块", "扫码仪",
                     "固定条码扫描设备BCR", "高度检测装置"):
            self.assertEqual(ImportCmd._classify(name, "台", 4)[0],
                             EquipmentType.INSPECTION, name)
        # 反向：控制件不能被"检测"之外的词误归
        self.assertEqual(ImportCmd._classify("RGV控制系统", "套", 1)[0],
                         EquipmentType.OTHER)
        self.assertEqual(ImportCmd._classify("堆垛机控制系统", "套", 1)[0],
                         EquipmentType.OTHER)


class IotDeviceBackfillTests(TestCase):
    """台账标了"要接"→ 必须能在南向建出设备并挂上外键。"""

    def setUp(self):
        _mk("CONV-01", EquipmentType.CONVEYOR)
        _mk("STACKER-01", EquipmentType.STACKER)
        _mk("RACK-01", EquipmentType.RACK)

    def test_backfill_creates_one_device_per_connected_equipment(self):
        call_command("seed_wcs_iot_devices", stdout=StringIO())

        self.assertEqual(Device.objects.exclude(equipment=None).count(), 2)
        conv = WcsEquipment.objects.get(code="CONV-01")
        self.assertEqual(conv.iot_devices.count(), 1)
        # 货架不接入 —— 不该被补出设备
        rack = WcsEquipment.objects.get(code="RACK-01")
        self.assertEqual(rack.iot_devices.count(), 0)

    def test_backfill_is_idempotent(self):
        """重复跑不产生重复设备；设备数不变才是幂等判据。"""
        call_command("seed_wcs_iot_devices", stdout=StringIO())
        call_command("seed_wcs_iot_devices", stdout=StringIO())
        self.assertEqual(Device.objects.exclude(equipment=None).count(), 2)

    def test_backfilled_device_does_not_take_machine(self):
        """`Device` 有互斥约束：不能同时挂机台和仓储设备。

        坏法：补建时顺手把 `machine` 也填上（"反正能挂就挂"），
        直接撞 `iot_device_business_exclusive` 约束 —— 而且是在生产库上才炸。
        """
        call_command("seed_wcs_iot_devices", stdout=StringIO())
        for device in Device.objects.exclude(equipment=None):
            self.assertIsNone(device.machine_id,
                              f"{device.code} 同时挂了机台与仓储设备")
