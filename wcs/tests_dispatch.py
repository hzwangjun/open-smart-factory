"""任务下发到设备：契约、幂等键、以及"谁不许直连设备"（2026-11-12）。

这一组守的是**分层边界**，不是功能：
- 业务层（wcs）只决定"派给谁、派什么"，不碰协议；
- IoT 平台只负责"把指令送到设备并带回执"，不写业务表。
两边任何一侧越界，都不是报错，而是"以后换协议要改业务代码"、
"以后出事分不清是决策错还是执行错"。
"""

from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase

from openplatform.models import (Device, DeviceControlPolicy, ThingModel,
                                 ThingProperty)
from wcs.models import EquipmentType, WcsEquipment
from wcs.services import DISPATCH_IDENTIFIER, push_task_to_device


def _equipment(code="DEMO-STACKER-01"):
    return WcsEquipment.objects.create(
        code=code, name="堆垛机 1 号", equipment_type=EquipmentType.STACKER)


def _task(task_no="WT-1", pk=7):
    """只用到 task_no 与 pk，所以不造整张 WarehouseTask。

    造真任务要连带仓、库位、单据行，而这里被测的是"下发时拼了什么报文"。
    用轻量替身能让失败原因唯一 —— 真任务夹具一崩，就分不清是下发逻辑坏了
    还是夹具撞了某个业务约束。
    """
    return SimpleNamespace(task_no=task_no, pk=pk)


class DispatchSkippedTests(TestCase):
    """三种"没接"的情形要能区分，不能都报"失败"。

    现场最常见的其实是 skipped：台账里有设备、南向还没建，这不是错误，
    是工地的真实进度。全报失败会让人以为系统坏了。
    """

    def test_skipped_when_no_southbound_device(self):
        eq = _equipment()
        out = push_task_to_device(_task(), eq)
        self.assertEqual(out["status"], "skipped")
        self.assertIn("未接入采集", out["message"])

    def test_skipped_when_control_not_enabled(self):
        eq = _equipment()
        model = ThingModel.objects.create(code="TM-X", name="测试物模型")
        Device.objects.create(code=eq.code, name=eq.name,
                              thing_model=model, equipment=eq)
        out = push_task_to_device(_task(), eq)
        self.assertEqual(out["status"], "skipped")
        self.assertIn("控制通道", out["message"])

    def test_skipped_when_identifier_not_authorized(self):
        eq = _equipment()
        model = ThingModel.objects.create(code="TM-Y", name="测试物模型")
        device = Device.objects.create(code=eq.code, name=eq.name,
                                       thing_model=model, equipment=eq)
        DeviceControlPolicy.objects.create(device=device, enabled=True,
                                           mode="modbus_tcp", identifiers=["status"])
        out = push_task_to_device(_task(), eq)
        self.assertEqual(out["status"], "skipped")
        self.assertIn(DISPATCH_IDENTIFIER, out["message"])


class DispatchContractTests(TestCase):
    """下发契约：报文必须能反查到单，幂等键必须由任务号派生。"""

    def setUp(self):
        self.eq = _equipment()
        model = ThingModel.objects.create(code="TM-Z", name="测试物模型")
        ThingProperty.objects.create(
            thing_model=model, identifier=DISPATCH_IDENTIFIER,
            name="下发任务序号", data_type="int", access="rw")
        self.device = Device.objects.create(code=self.eq.code, name=self.eq.name,
                                            thing_model=model, equipment=self.eq)
        DeviceControlPolicy.objects.create(
            device=self.device, enabled=True, mode="modbus_tcp",
            identifiers=[DISPATCH_IDENTIFIER])

    def test_payload_carries_purpose_and_ref(self):
        with patch("openplatform.device_control.execute") as execute:
            execute.return_value = SimpleNamespace(
                status="confirmed", result={"message": "ok"},
                request_id="wcs-WT-1", pk=1)
            out = push_task_to_device(_task(), self.eq)

        payload = execute.call_args.args[2]
        self.assertEqual(payload["identifier"], DISPATCH_IDENTIFIER)
        self.assertEqual(payload["value"], 7,
                         "下发的是任务序号 —— Modbus 寄存器写不进字符串单号")
        self.assertEqual(payload["purpose"], "wcs_dispatch")
        self.assertEqual(payload["ref"], "WT-1", "缺 ref 就无法对账到单据")
        self.assertEqual(payload["request_id"], "wcs-WT-1",
                         "幂等键必须由任务号派生，重派才不会重复下发")
        self.assertEqual(out["status"], "confirmed")

    def test_downlink_failure_does_not_raise(self):
        """下发报错不能把派工一起搞崩：记账与下发是两件事。"""
        with patch("openplatform.device_control.execute") as execute:
            execute.side_effect = RuntimeError("网络断了")
            out = push_task_to_device(_task(), self.eq)
        self.assertEqual(out["status"], "failed")
        self.assertIn("网络断了", out["message"])


class DependencyRedlineTests(TestCase):
    """分层红线：改成静态扫描，因为越界不会报错、只会让架构慢慢烂掉。"""

    @staticmethod
    def _hits(app, needles, skip=()):
        """扫一个 app 的源码里是否出现禁用词。

        `skip` 用来排除**本文件自身**：词表就写在这里，不排除就永远红（自指）。
        这不是放宽断言 —— 除本文件外，wcs 下所有 .py（含其它测试）都会扫。
        """
        hits = []
        for path in (settings.BASE_DIR / app).rglob("*.py"):
            if "migrations" in path.parts or path.name in skip:
                continue
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                if needle in text:
                    hits.append(f"{app}/{path.name}: {needle}")
        return hits

    def test_wcs_never_talks_to_devices_directly(self):
        """wcs 不许自己开 socket / 引 modbus / 引 mqtt。

        越界的后果不是报错，而是"以后换一种设备协议要改业务代码"，
        以及"WCS 和 IoT 两套协议栈各修一遍、各错一遍"。
        下发必须经 `openplatform.device_control`（有 request_id、回执、未知态）。
        """
        hits = self._hits("wcs", ["import socket", "import pymodbus",
                                  "from pymodbus", "import paho"],
                          skip=("tests_dispatch.py",))
        self.assertFalse(hits, f"wcs 出现直连设备的代码：{hits}")

    def test_openplatform_never_calls_business_write_logic(self):
        """IoT 平台不许调业务层的写库服务（services），只能读模型做展示。

        为什么只禁 services 不禁 models：MCP 只读工具要查工单/库存给 AI 看，
        那是设计的一部分（且是只读）。而 `wms.services` / `mes.services` 里
        是"扣库存、改状态"的写库逻辑 —— IoT 平台调它，就等于采集层开始改业务事实。
        """
        hits = self._hits("openplatform", ["from wms.services", "from mes.services",
                                           "from om.services", "from wcs.services",
                                           "import wms.services", "import mes.services"],
                          skip=("tests_dispatch.py",))
        self.assertFalse(hits, f"openplatform 调用了业务写库逻辑：{hits}")
