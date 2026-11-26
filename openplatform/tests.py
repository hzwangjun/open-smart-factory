"""开放平台回归测试。

四个断言组，对应四条"错了会真出事"的线：

1. **物模型属性嵌套**：一张表存模型 + 属性，写入必须按 identifier 对账
   （否则每次保存都把属性 id 换一遍，以后挂在上面的告警规则会全部失联）。
2. **口令只写不回显**：网关口令在任何响应里都不能出现。这是**类型级**保证，
   不是"前端不显示" —— 前端隐藏挡不住 curl。
3. **字段映射 dry-run**：转换/必填/未映射字段的口径必须对得上，
   否则"试运行通过、真发出去报 400"。
4. **车间范围隔离**：设备按 `machine.workshop` 过滤；没挂机台的设备（电表）
   对**所有**车间可见 —— 这条最容易写成"没有机台就等于看不见"，
   那会让车间主任打开设备页永远少一半数据。

另加一条全局不变式：只读角色不能写（服务端兜底，与 common/api.py 一致）。
"""

import json
from decimal import Decimal

from django.test import TestCase

from common.tests import BAG, FLEXO, make_user
from mdm.models import Machine
from openplatform.models import (ApiDirection, DataPoint, Device, FieldMapping,
                                 Gateway, NorthboundApi, NorthboundSystem,
                                 ThingModel, ThingProperty)
from openplatform.services import dry_run_mapping, record_datapoint

# 车间口径：bag 是"我们的车间"，flexo 是"别人的车间"。
COATING = "coating"


def login(client, username, role=None, workshops=(), superuser=False):
    user = make_user(username, role=role, superuser=superuser)
    from common.models import UserWorkshop

    for ws in workshops:
        UserWorkshop.objects.create(user=user, workshop=ws)
    client.force_login(user)
    return user


class OpenFixture(TestCase):
    """一套最小可用的开放平台数据：3 个设备（bag / flexo / 无机台）+ 1 套北向映射。"""

    @classmethod
    def setUpTestData(cls):
        cls.machine_bag = Machine.objects.create(
            code="QA-M-BAG", name="QA 制袋机", workshop=BAG)
        cls.machine_flexo = Machine.objects.create(
            code="QA-M-FLEXO", name="QA 柔印机", workshop=FLEXO)

        # 网关：口令通过 set_secret 落成密文
        cls.gw = Gateway.objects.create(
            code="QA-GW-01", name="QA 网关", gateway_type="hardware",
            protocol="modbus_tcp", host="192.0.2.1", port=502,
            username="plc", status="online")
        cls.gw.set_secret("qa-secret")
        cls.gw.save()

        # 物模型 + 2 个属性
        cls.tm = ThingModel.objects.create(
            code="QA-TM-01", name="QA 温控器", category="温控器")
        cls.p_temp = ThingProperty.objects.create(
            thing_model=cls.tm, identifier="temperature", name="实测温度",
            data_type="float", unit="℃", access="r", sort=1)
        cls.p_set = ThingProperty.objects.create(
            thing_model=cls.tm, identifier="set_point", name="设定温度",
            data_type="float", unit="℃", access="rw", sort=2)

        cls.dev_bag = Device.objects.create(
            code="QA-DEV-BAG", name="QA 制袋设备", thing_model=cls.tm,
            gateway=cls.gw, machine=cls.machine_bag, address="1",
            status="online")
        cls.dev_flexo = Device.objects.create(
            code="QA-DEV-FLEXO", name="QA 柔印设备", thing_model=cls.tm,
            gateway=cls.gw, machine=cls.machine_flexo, address="2",
            status="online")
        # 不挂机台：电表/传感器这类平台设备
        cls.dev_free = Device.objects.create(
            code="QA-DEV-PM", name="QA 车间电表", thing_model=cls.tm,
            gateway=cls.gw, machine=None, address="3", status="online")

        record_datapoint(cls.dev_bag, "temperature", "23.5", prop=cls.p_temp)

        cls.system = NorthboundSystem.objects.create(
            code="QA-NB-01", name="QA WMS", base_url="https://wms.qa/api",
            auth_type="token",
            auth_config={"token": "super-secret-token", "header": "X-Token"})
        cls.api = NorthboundApi.objects.create(
            system=cls.system, code="qa.inbound", name="入库推送",
            direction=ApiDirection.OUT, method="POST", path="/inbound")
        FieldMapping.objects.create(api=cls.api, source_field="wo_no",
                                    target_field="orderNo", transform="trim",
                                    is_required=True)
        FieldMapping.objects.create(api=cls.api, source_field="qty",
                                    target_field="quantity", transform="int",
                                    is_required=True)
        FieldMapping.objects.create(api=cls.api, source_field="unit",
                                    target_field="uom", transform="lower")
        FieldMapping.objects.create(api=cls.api, source_field="plan_date",
                                    target_field="shipDate",
                                    transform="date_fmt")


# ============================================================
# 1. 物模型与属性嵌套
# ============================================================
class ThingModelNestedTests(OpenFixture, TestCase):
    def setUp(self):
        login(self.client, "qa_open_tm", role="系统管理员")

    def test_create_with_nested_properties(self):
        """建物模型时一次带上属性，出参按 sort 排序、带 display 字段。"""
        payload = {
            "code": "QA-TM-NEW", "name": "QA 新模型", "category": "电表",
            "version": "v1.0",
            "properties": [
                {"identifier": "voltage", "name": "电压", "data_type": "float",
                 "unit": "V", "sort": 2},
                {"identifier": "current", "name": "电流", "data_type": "float",
                 "unit": "A", "sort": 1},
            ],
        }
        r = self.client.post("/api/v1/open/thing-models/",
                             data=json.dumps(payload),
                             content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual(body["property_count"], 2)
        self.assertEqual([p["identifier"] for p in body["properties"]],
                         ["current", "voltage"],
                         "属性必须按 sort 升序返回")
        self.assertEqual(body["properties"][0]["unit"], "A")

    def test_update_reconciles_properties_by_identifier(self):
        """按 identifier 对账：改的改、增的增、缺的删，已有 id 保持不变。"""
        old_id = self.p_temp.id
        r = self.client.patch(
            f"/api/v1/open/thing-models/{self.tm.id}/",
            data=json.dumps({"properties": [
                {"identifier": "temperature", "name": "料筒温度",
                 "data_type": "float", "unit": "℃", "access": "r", "sort": 1},
                {"identifier": "alarm", "name": "报警", "data_type": "string",
                 "unit": "", "access": "r", "sort": 3},
            ]}),
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        rows = r.json()["properties"]
        self.assertEqual(sorted(p["identifier"] for p in rows),
                         ["alarm", "temperature"])
        kept = [p for p in rows if p["identifier"] == "temperature"][0]
        self.assertEqual(kept["id"], old_id, "已有属性必须保留原 id（否则外部引用会失联）")
        self.assertEqual(kept["name"], "料筒温度")
        self.assertFalse(ThingProperty.objects.filter(
            thing_model=self.tm, identifier="set_point").exists())

    def test_duplicate_identifier_rejected(self):
        """同模型下 identifier 重复必须 400（它是数据点的 key）。"""
        r = self.client.patch(
            f"/api/v1/open/thing-models/{self.tm.id}/",
            data=json.dumps({"properties": [
                {"identifier": "temperature", "name": "A", "data_type": "float"},
                {"identifier": "temperature", "name": "B", "data_type": "float"},
            ]}),
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("重复", r.json()["message"])


# ============================================================
# 2. 口令只写不回显
# ============================================================
class GatewaySecretTests(OpenFixture, TestCase):
    def setUp(self):
        login(self.client, "qa_open_gw", role="系统管理员")

    def test_password_never_in_any_response(self):
        r = self.client.get("/api/v1/open/gateways/")
        self.assertEqual(r.status_code, 200)
        text = r.content.decode()
        self.assertNotIn("password", text, "响应里出现了 password 字段")
        self.assertNotIn("qa-secret", text, "响应里出现了口令明文")
        rows = r.json()["results"]
        self.assertTrue(rows[0]["has_secret"], "应通过 has_secret 告知已配置口令")

    def test_create_hashes_password(self):
        r = self.client.post(
            "/api/v1/open/gateways/",
            data=json.dumps({"code": "QA-GW-02", "name": "QA 新网关",
                             "protocol": "mqtt", "host": "192.0.2.2",
                             "port": 1883, "password": "plain-qa-pw"}),
            content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertNotIn("plain-qa-pw", r.content.decode())
        gw = Gateway.objects.get(code="QA-GW-02")
        self.assertNotEqual(gw.password, "plain-qa-pw", "库里绝不能存明文")
        self.assertTrue(gw.check_secret("plain-qa-pw"))

    def test_patch_without_password_keeps_secret(self):
        """改名称时不能把口令冲掉（前端不回显，天然就不会带 password）。"""
        r = self.client.patch(
            f"/api/v1/open/gateways/{self.gw.id}/",
            data=json.dumps({"name": "QA 网关(改名)"}),
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.gw.refresh_from_db()
        self.assertTrue(self.gw.check_secret("qa-secret"))
        self.assertEqual(self.gw.name, "QA 网关(改名)")

    def test_online_without_host_rejected(self):
        r = self.client.patch(
            f"/api/v1/open/gateways/{self.gw.id}/",
            data=json.dumps({"host": "", "status": "online"}),
            content_type="application/json")
        self.assertEqual(r.status_code, 400, "在线但没有主机是自相矛盾的状态")

    def test_system_auth_config_masked(self):
        login(self.client, "qa_open_gw2", role="系统管理员")
        r = self.client.get("/api/v1/open/northbound/systems/")
        text = r.content.decode()
        self.assertNotIn("super-secret-token", text, "北向密钥被回显了")
        row = r.json()["results"][0]
        self.assertEqual(row["auth_config_masked"]["token"], "***")
        self.assertEqual(sorted(row["auth_keys"]), ["header", "token"])


# ============================================================
# 3. 字段映射 dry-run
# ============================================================
class DryRunTests(OpenFixture, TestCase):
    def test_service_maps_and_transforms(self):
        res = dry_run_mapping(self.api, {
            "wo_no": "  WO-1  ", "qty": "120", "unit": "PCS",
            "plan_date": "2026-10-18T09:30:00", "extra": "ignored",
        })
        self.assertTrue(res["ok"], res["message"])
        self.assertTrue(res["demo_mode"])
        self.assertEqual(res["mapped"], {
            "orderNo": "WO-1",            # trim
            "quantity": 120,              # int
            "uom": "pcs",                 # lower
            "shipDate": "2026-10-18",     # date_fmt
        })
        self.assertEqual(res["unmapped_source_fields"], ["extra"])
        self.assertEqual(res["missing_required"], [])

    def test_missing_required_is_reported(self):
        res = dry_run_mapping(self.api, {"wo_no": "WO-2"})
        self.assertFalse(res["ok"])
        self.assertIn("quantity", res["missing_required"])
        self.assertIn("演示模式", res["message"])

    def test_inbound_direction_flips_column_labels(self):
        api = NorthboundApi.objects.create(
            system=self.system, code="qa.receipt", name="回执",
            direction=ApiDirection.IN, method="POST", path="/receipt")
        FieldMapping.objects.create(api=api, source_field="docNo",
                                    target_field="dispatch_no",
                                    is_required=True)
        res = dry_run_mapping(api, {"docNo": "R-1"})
        self.assertEqual(res["source_side"], "对方字段")
        self.assertEqual(res["target_side"], "我方字段")
        self.assertEqual(res["mapped"], {"dispatch_no": "R-1"})

    def test_api_endpoint_dry_run(self):
        login(self.client, "qa_open_dry", role="系统管理员")
        r = self.client.post(
            f"/api/v1/open/northbound/apis/{self.api.id}/dry-run/",
            data=json.dumps({"payload": {"wo_no": "WO-9", "qty": "5"}}),
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertTrue(body["demo_mode"])
        self.assertEqual(body["mapped"]["orderNo"], "WO-9")
        self.assertEqual(body["mapped"]["quantity"], 5)
        self.assertFalse(body["payload_generated"])

    def test_unknown_transform_rejected_on_write(self):
        """转换只走白名单：写接口时就拒，不留到运行时才发现。"""
        login(self.client, "qa_open_dry2", role="系统管理员")
        r = self.client.patch(
            f"/api/v1/open/northbound/apis/{self.api.id}/",
            data=json.dumps({"mappings": [
                {"source_field": "wo_no", "target_field": "orderNo",
                 "transform": "__import__('os').system('x')"},
            ]}),
            content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("不支持", r.json()["message"])


# ============================================================
# 4. 车间范围隔离
# ============================================================
class DeviceScopeTests(OpenFixture, TestCase):
    def codes(self):
        r = self.client.get("/api/v1/open/devices/")
        self.assertEqual(r.status_code, 200, r.content)
        return {row["code"] for row in r.json()["results"]}

    def test_workshop_user_sees_own_plus_unlinked(self):
        login(self.client, "qa_open_ws", role="车间主任", workshops=[BAG])
        codes = self.codes()
        self.assertIn(self.dev_bag.code, codes)
        self.assertIn(self.dev_free.code, codes,
                      "没有机台的设备（电表/传感器）应对所有车间可见")
        self.assertNotIn(self.dev_flexo.code, codes,
                         "车间用户看到了别车间的设备")

    def test_no_workshop_grant_returns_empty(self):
        login(self.client, "qa_open_none", role="车间主任", workshops=[])
        self.assertEqual(self.codes(), set(), "未授权车间必须返回空，不能退化成全量")

    def test_superuser_sees_all(self):
        login(self.client, "qa_open_root", superuser=True)
        self.assertEqual(self.codes(), {self.dev_bag.code, self.dev_flexo.code,
                                        self.dev_free.code})

    def test_cross_workshop_write_denied(self):
        """按 id 直改/直删别车间设备必须被拒（列表过滤管不住 IDOR）。

        两处拦截，返回码不同但都正确：
          · `get_queryset()` 已经过车间过滤 -> `get_object()` 404
            （**首选**：连"这台设备存在"都不告诉对方）；
          · `_device_in_scope()` 在写前再判一次 -> 403
            （第二层兜底，见下面的单元断言）。
        所以这里断言"不是 2xx 且数据没被改动"，而不是死磕某一个码。
        """
        login(self.client, "qa_open_ws2", role="车间主任", workshops=[BAG])
        r = self.client.patch(
            f"/api/v1/open/devices/{self.dev_flexo.id}/",
            data=json.dumps({"name": "改名"}),
            content_type="application/json")
        self.assertEqual(r.status_code, 404, r.content)
        r = self.client.delete(f"/api/v1/open/devices/{self.dev_flexo.id}/")
        self.assertEqual(r.status_code, 404)
        self.dev_flexo.refresh_from_db()
        self.assertEqual(self.dev_flexo.name, "QA 柔印设备", "别车间设备被改动了")
        self.assertTrue(Device.objects.filter(pk=self.dev_flexo.pk).exists())

    def test_device_in_scope_guard_raises_403(self):
        """第二层兜底：即便对象被拿到手上，写前校验也必须拒（403）。"""
        from django.core.exceptions import PermissionDenied

        from common.tests import as_workshops
        from openplatform.views import _device_in_scope

        with as_workshops({BAG}):
            _device_in_scope(self.dev_bag)        # 本车间：放行
            _device_in_scope(self.dev_free)       # 无机台：全厂共用，放行
            with self.assertRaises(PermissionDenied):
                _device_in_scope(self.dev_flexo)  # 别车间：拒


# ============================================================
# 5. 其它硬约束
# ============================================================
class MiscTests(OpenFixture, TestCase):
    def test_readonly_role_cannot_write(self):
        login(self.client, "qa_open_ro", role="只读访客")
        r = self.client.post("/api/v1/open/gateways/",
                             data=json.dumps({"code": "QA-GW-RO",
                                              "name": "x", "protocol": "http"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 403, "只读角色必须在服务端被拒绝")

    def test_unconfigured_probe_does_not_fake_connection_or_touch_status(self):
        login(self.client, "qa_open_probe", role="系统管理员")
        self.dev_bag.status = "offline"      # 模拟一台离线设备
        self.dev_bag.save(update_fields=["status"])
        r = self.client.post(
            f"/api/v1/open/devices/{self.dev_bag.id}/test-connection/")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertFalse(body["demo_mode"])
        self.assertIsNone(body["latency_ms"])
        self.dev_bag.refresh_from_db()
        self.assertEqual(self.dev_bag.status, "offline",
                         "未配置采集源时不得将探活当作在线状态")

    def test_datapoint_keeps_only_latest(self):
        """同一 (device, identifier) 只能有一行 —— 这是"不做时序库"的结构保证。"""
        record_datapoint(self.dev_bag, "temperature", "30.1", prop=self.p_temp)
        rows = DataPoint.objects.filter(device=self.dev_bag,
                                        identifier="temperature")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.first().value, "30.1")
        self.assertAlmostEqual(rows.first().num_value, 30.1, places=3)

    def test_datapoint_endpoint_filters_by_device(self):
        login(self.client, "qa_open_dp", role="系统管理员")
        r = self.client.get("/api/v1/open/datapoints/?device_code=QA-DEV-BAG")
        self.assertEqual(r.status_code, 200, r.content)
        rows = r.json()["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["identifier"], "temperature")
        self.assertEqual(rows[0]["device_code"], "QA-DEV-BAG")

    def test_tag_list_export_csv(self):
        """点位清单：BOM + text/csv + 附件名 + AI/DI 映射来自物模型类型。"""
        login(self.client, "qa_open_tag", role="系统管理员")
        r = self.client.get(
            f"/api/v1/open/datapoints/export-tag-list/?kind=device&ids={self.dev_bag.id}")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIn("text/csv", r["Content-Type"])
        self.assertTrue(r["Content-Disposition"].startswith('attachment; filename="tag_list_'))
        body = r.content.decode("utf-8-sig")   # BOM 必须存在，解码后去掉
        self.assertIn("点位标识", body)
        self.assertIn("AI", body)              # float 属性 → AI
        self.assertIn("QA-DEV-BAG", body)
        self.assertNotIn("QA-DEV-FLEXO", body)  # ids 过滤生效

    def test_tag_list_export_rejects_bad_ids(self):
        """非数字 ids 必须 400，不能静默导空表让人以为没数据。"""
        login(self.client, "qa_open_tag2", role="系统管理员")
        r = self.client.get("/api/v1/open/datapoints/export-tag-list/?ids=1;drop")
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_page_requires_login(self):
        # D1（2026-10-30）：独立页 /app/open/ 已废弃，路由已从 urls.py 移除。
        # 前半断言：旧地址现在返回 404；后半断言：open 功能已并入 SPA 入口 /app/，
        # SPA base.html 含 view==='open' 分支。
        r = self.client.get("/app/open/")
        self.assertEqual(r.status_code, 404)
        login(self.client, "qa_open_page", role="系统管理员")
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("view==='open'", r.content.decode())

    def test_summary_counts(self):
        login(self.client, "qa_open_sum", role="系统管理员")
        r = self.client.get("/api/v1/open/summary/")
        self.assertEqual(r.status_code, 200)
        c = r.json()["counts"]
        self.assertEqual(c["gateways"], 1)
        self.assertEqual(c["devices"], 3)
        self.assertEqual(c["devices_linked_machine"], 2)
        self.assertEqual(c["northbound_apis"], 1)
        self.assertTrue(r.json()["demo_mode"])


# ============================================================
# 5. 属性级点位（地址 / 字节序 / 缩放）
# ============================================================
class PropertyPointConfigTests(OpenFixture, TestCase):
    """一个属性 → 一个点位。

    为什么这三件事各自都要一条：它们的坏法**全都不报错**——
      · 两个属性配同一个寄存器 → 采上来永远同一个值；
      · 字节序选错 → 数值变成乱码（25.3 → 1.1e-38），没人会觉得是配置错；
      · 缩放系数 0 → 所有采集值变 0。
    """

    def setUp(self):
        login(self.client, "qa_point_admin", role="系统管理员")

    def _patch_props(self, props):
        return self.client.patch(
            f"/api/v1/open/thing-models/{self.tm.id}/",
            data=json.dumps({"properties": props}),
            content_type="application/json")

    def test_point_fields_round_trip(self):
        """配了能存、能读回来（配了看不到 = 等于没配）。"""
        r = self._patch_props([
            {"identifier": "temperature", "name": "料筒温度", "data_type": "float",
             "address": "40001", "byte_order": "CDAB", "scale": 0.1},
        ])
        self.assertEqual(r.status_code, 200, r.content)

        row = self.client.get(
            f"/api/v1/open/thing-models/{self.tm.id}/").json()["properties"][0]
        self.assertEqual(row["address"], "40001")
        self.assertEqual(row["byte_order"], "CDAB")
        self.assertAlmostEqual(row["scale"], 0.1, places=4)

    def test_duplicate_address_rejected_in_one_payload(self):
        """同一个寄存器配给两个属性 → 400，并说清是哪个地址。"""
        r = self._patch_props([
            {"identifier": "t1", "name": "温度1", "data_type": "float",
             "address": "40001"},
            {"identifier": "t2", "name": "温度2", "data_type": "float",
             "address": "40001"},
        ])
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("40001", r.json()["message"])

    def test_duplicate_address_against_existing_rejected(self):
        """和**库里已有**的属性撞地址也要 400（不是只看本次提交）。"""
        ThingProperty.objects.filter(thing_model=self.tm,
                                     identifier="temperature").update(
            address="40001")
        r = self._patch_props([
            {"identifier": "temperature", "name": "料筒温度",
             "data_type": "float", "address": "40001"},
            {"identifier": "new_one", "name": "新属性", "data_type": "float",
             "address": "40001"},
        ])
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("40001", r.json()["message"])

    def test_empty_address_can_repeat(self):
        """**没配点位**的属性可以有很多个（空地址不参与查重）。"""
        r = self._patch_props([
            {"identifier": "a1", "name": "A1", "data_type": "float", "address": ""},
            {"identifier": "a2", "name": "A2", "data_type": "float", "address": ""},
        ])
        self.assertEqual(r.status_code, 200, r.content)

    def test_scale_zero_rejected(self):
        """缩放系数 0 必须拒（否则所有采集值恒为 0，且不报错）。"""
        r = self._patch_props([
            {"identifier": "temperature", "name": "料筒温度",
             "data_type": "float", "scale": 0},
        ])
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("缩放系数", r.json()["message"])

    def test_db_also_blocks_zero_scale(self):
        """绕过接口也存不进 scale=0（数据库约束是最后一道防线）。"""
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ThingProperty.objects.create(
                    thing_model=self.tm, identifier="bad_scale",
                    name="坏缩放", scale=0)
