"""数据质量位（openplatform/quality.py）—— 四件事的第 1、2 条。

钉四件事：
  ① TTL = 3 × 采集周期（用户口径）；
  ② 超 TTL 但来源没报错 → STALE；
  ③ **网关离线 → 整网关子设备 BAD**（用户确认："网关离线，所有设备都离线了"）；
  ④ 没有网关 / 从没采到过 → 不能武断判坏（UNCERTAIN）。
"""

from datetime import timedelta

from django.test import TestCase

from django.utils import timezone
from common.tests import make_user
from openplatform import quality
from openplatform.connection_models import IotSource
from openplatform.models import ConnStatus, DataPoint, Device, Gateway, ThingModel


class QualityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.model = ThingModel.objects.create(code="QA-Q-M", name="QA 质量模型")
        cls.gw = Gateway.objects.create(code="QA-Q-GW", name="QA 网关",
                                        host="127.0.0.1", port=1,
                                        status=ConnStatus.ONLINE)
        cls.dev = Device.objects.create(code="QA-Q-D1", name="QA 设备",
                                        thing_model=cls.model, gateway=cls.gw)
        # 采集周期 10 秒 → TTL 应为 30 秒
        IotSource.objects.create(code="QA-Q-S1", name="QA 采集源", kind="api",
                                 device=cls.dev, enabled=True, interval_seconds=10)

    def _point(self, age_sec):
        return DataPoint.objects.create(
            device=self.dev, identifier="speed", value="100", num_value=100.0,
            collected_at=timezone.now() - timedelta(seconds=age_sec))

    def test_ttl_is_three_times_interval(self):
        self.assertEqual(quality.ttl_sec(self.dev), 30,
                         "TTL 必须是 3 × 采集周期（10 秒 → 30 秒）")

    def test_fresh_point_is_good(self):
        self._point(5)
        q = quality.device_quality(self.dev)
        self.assertEqual(q["quality"], quality.GOOD, q)

    def test_old_point_is_stale_with_reason(self):
        self._point(120)
        q = quality.device_quality(self.dev)
        self.assertEqual(q["quality"], quality.STALE, q)
        self.assertIn("未更新", q["reason"])

    def test_gateway_offline_makes_device_bad(self):
        """网关标记离线 → 设备 BAD（哪怕数据点还很新）。"""
        self._point(1)
        self.gw.status = ConnStatus.OFFLINE
        self.gw.save(update_fields=["status"])
        q = quality.device_quality(self.dev)
        self.assertEqual(q["quality"], quality.BAD, q)
        self.assertIn("网关", q["reason"])

        # 而且单点出参也要跟着变 BAD（不能"设备 BAD、属性还很新"）
        payload = quality.point_payload(self.dev, self.dev.datapoints.first())
        self.assertEqual(payload["quality"], quality.BAD)
        self.assertTrue(payload["stale"], "旧前端只认 stale，必须一起为 True")

    def test_gateway_heartbeat_stale_makes_device_bad(self):
        self._point(1)
        self.gw.last_seen_at = timezone.now() - timedelta(hours=2)
        self.gw.save(update_fields=["last_seen_at"])
        q = quality.device_quality(self.dev)
        self.assertEqual(q["quality"], quality.BAD, q)

    def test_no_point_is_uncertain_not_bad(self):
        q = quality.device_quality(self.dev)
        self.assertEqual(q["quality"], quality.UNCERTAIN,
                         "从没采到过数据 ≠ 坏；判 BAD 会让新装的设备一上来就红")


class ExternalCodeMapTests(TestCase):
    """外部编码映射（四件事第 4 条）。

    钉两件事：
      ① 同一系统内编码唯一 —— 否则翻译结果取决于查询顺序，那种不确定性最难查；
      ② 查不到返回 None 而不是抛错 —— 采集循环里一条对不上不该中断整批。
    """

    @classmethod
    def setUpTestData(cls):
        from openplatform.connection_models import ExternalCodeMap

        cls.model = ThingModel.objects.create(code="QA-EC-M", name="QA 映射模型")
        cls.dev = Device.objects.create(code="QA-EC-D1", name="QA 映射设备",
                                        thing_model=cls.model)
        ExternalCodeMap.objects.create(system_code="WCS-01", external_code="SRM-01",
                                       device=cls.dev)
        ExternalCodeMap.objects.create(system_code="WCS-01", external_code="CV-03")

    def test_resolve_hits_mapped_device(self):
        from openplatform.connection_models import resolve_device

        got = resolve_device("WCS-01", "SRM-01")
        self.assertIsNotNone(got)
        self.assertEqual(got.code, "QA-EC-D1")

    def test_resolve_returns_none_for_unknown_and_unmapped(self):
        from openplatform.connection_models import resolve_device

        self.assertIsNone(resolve_device("WCS-01", "NOT-EXIST"),
                          "没见过编码 → None（不抛错，采集循环不能因此中断）")
        self.assertIsNone(resolve_device("WCS-01", "CV-03"),
                          "见过但没挂设备 → 也是 None（比丢掉这条记录好排障）")
        self.assertIsNone(resolve_device("", "SRM-01"))

    def test_same_external_code_unique_per_system(self):
        from django.db import IntegrityError, transaction
        from openplatform.connection_models import ExternalCodeMap

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ExternalCodeMap.objects.create(system_code="WCS-01",
                                               external_code="SRM-01")
        # 不同系统可以同名（两个系统各自的编号体系互不相干）
        ExternalCodeMap.objects.create(system_code="SCADA-A", external_code="SRM-01")


class ThingModelIoTests(TestCase):
    """物模型导入导出格式（四件事第 3 条：只出格式，不写库）。"""

    @classmethod
    def setUpTestData(cls):
        cls.model = ThingModel.objects.create(
            code="QA-IO-M", name="QA IO 模型", category="testing", version="v1.0")
        from openplatform.models import ThingProperty

        ThingProperty.objects.create(thing_model=cls.model, identifier="speed",
                                     name="转速", data_type="float", unit="r/min")
        ThingProperty.objects.create(thing_model=cls.model, identifier="runStatus",
                                     name="运行状态", data_type="enum")

    def test_export_is_target_format(self):
        from openplatform import thing_model_io

        data = thing_model_io.export_payload(model=self.model)
        m = data["models"][0]
        self.assertEqual(m["modelId"], "QA-IO-M")
        self.assertEqual(m["version"], "v1.0")
        # 表里还没有组件，属性就留在顶层（不再硬塞进 _ungrouped）
        self.assertEqual(len(m["properties"]), 2)
        self.assertTrue(all("dataType" in x for x in m["properties"]))
        # 导出的文件必须能通过自己的校验（否则格式自相矛盾）
        errors, _ = thing_model_io.validate_payload(data)
        self.assertEqual(errors, [], errors)

    def test_import_builds_component_tree(self):
        """导入：组件先建、叶子挂 parent；重复导入幂等。"""
        from openplatform import thing_model_io
        from openplatform.models import ThingProperty

        data = {"models": [{"modelId": "QA-IO-M", "properties": [
            {"identifier": "spindle", "type": "struct", "name": "主轴",
             "specs": [{"identifier": "speed", "dataType": "float",
                        "unit": "r/min", "level": "L1"}]},
            {"identifier": "runStatus", "dataType": "enum", "level": "L2",
             "enum": {"0": "STOP", "1": "RUN"}},
        ]}]}
        errors, warns = thing_model_io.validate_payload(data)
        self.assertEqual(errors, [], errors)

        summary, failed = thing_model_io.import_payload(data)
        self.assertEqual(failed, [], failed)
        comp = ThingProperty.objects.get(thing_model=self.model, identifier="spindle")
        self.assertEqual(comp.data_type, "struct")
        leaf = ThingProperty.objects.get(thing_model=self.model, identifier="speed")
        self.assertEqual(leaf.parent_id, comp.pk, "叶子必须挂在组件下")
        self.assertEqual(leaf.level, "L1")

        # 幂等：再导一次不产生重复行
        before = ThingProperty.objects.filter(thing_model=self.model).count()
        thing_model_io.import_payload(data)
        after = ThingProperty.objects.filter(thing_model=self.model).count()
        self.assertEqual(after, before, "重复导入产生了重复属性")

        # 导出后应能看到组件结构（导入/导出闭环）
        out = thing_model_io.export_payload(model=self.model)["models"][0]
        struct = [x for x in out["properties"] if x.get("type") == "struct"]
        self.assertEqual(len(struct), 1)
        self.assertEqual(struct[0]["identifier"], "spindle")
        self.assertEqual(struct[0]["specs"][0]["identifier"], "speed")

    def test_import_keeps_properties_absent_from_file(self):
        """文件里没提到的属性**保留**，不能被导入悄悄删掉。"""
        from openplatform import thing_model_io
        from openplatform.models import ThingProperty

        data = {"models": [{"modelId": "QA-IO-M", "properties": [
            {"identifier": "speed", "dataType": "float"}]}]}
        summary, _ = thing_model_io.import_payload(data)
        self.assertTrue(ThingProperty.objects.filter(
            thing_model=self.model, identifier="runStatus").exists(),
            "文件里没提到的属性被删了 —— 会连带丢掉手工配的 min/max/address")
        self.assertGreaterEqual(summary["kept"], 1, summary)

    def test_validate_catches_duplicate_and_nesting(self):
        from openplatform import thing_model_io

        bad = {"models": [{"modelId": "X", "properties": [
            {"identifier": "a", "type": "struct", "specs": [
                {"identifier": "x", "dataType": "float", "level": "L1"}]},
            {"identifier": "x", "dataType": "float"},      # 与 struct 内部的 x 重名
        ]}]}
        errors, _ = thing_model_io.validate_payload(bad)
        self.assertTrue(any("重名" in e for e in errors), errors)

        nested = {"models": [{"modelId": "Y", "properties": [
            {"identifier": "a", "type": "struct", "specs": [
                {"identifier": "b", "type": "struct", "specs": [
                    {"identifier": "c", "dataType": "float"}]}]}]}]}
        errors2, _ = thing_model_io.validate_payload(nested)
        self.assertTrue(any("不能嵌套" in e for e in errors2), errors2)

    def test_l3_is_warning_not_error(self):
        from openplatform import thing_model_io

        data = {"models": [{"modelId": "Z", "properties": [
            {"identifier": "wave", "dataType": "float", "level": "L3"}]}]}
        errors, warnings = thing_model_io.validate_payload(data)
        self.assertEqual(errors, [], "L3 只是提示，不是格式错误")
        self.assertTrue(any("L3" in w for w in warnings), warnings)


class SeedThingModelStructTests(TestCase):
    """struct 分组由**平台**给（`seed_thing_model_struct.PLAN`），不让用户填。

    钉三件事：
      ① 分组按 PLAN 走，L1 只给点名的那几个，其余默认 L2；
      ② **重跑不套娃** —— 叶子已经挂在组件下时再跑一次，不能变成 struct 套 struct
         （struct 只允许一层，套了校验就红，而这条只有"跑第二遍"才暴露）；
      ③ PLAN 里没有的属性**留在顶层**并给出提示，不能悄悄丢掉。
    """

    @classmethod
    def setUpTestData(cls):
        from openplatform.models import ThingProperty

        cls.model = ThingModel.objects.create(
            code="TM-TEMP-CTRL", name="温控器", category="温控器", version="v1.0")
        for ident, dt in [("mode", "enum"), ("heating", "bool"),
                          ("temperature", "float"), ("set_point", "float"),
                          ("wave", "float")]:
            ThingProperty.objects.create(thing_model=cls.model, identifier=ident,
                                         name=ident, data_type=dt)

    def _payload_of_my_model(self, data):
        return [m for m in data["models"] if m["modelId"] == "TM-TEMP-CTRL"][0]

    def test_plan_groups_and_marks_l1(self):
        from openplatform.management.commands.seed_thing_model_struct import build_payload

        data, _ = build_payload()
        props = self._payload_of_my_model(data)["properties"]
        comps = {p["identifier"]: p for p in props if p.get("type") == "struct"}

        self.assertEqual(set(comps), {"controller", "measure", "setpoint"}, comps)
        self.assertEqual([c["identifier"] for c in comps["controller"]["specs"]],
                         ["mode", "heating"], "组件内顺序应跟随 PLAN")
        # heating / temperature 在 PLAN 的 l1 里；mode / set_point 不是
        by_id = {leaf["identifier"]: leaf
                 for c in comps.values() for leaf in c["specs"]}
        self.assertEqual(by_id["heating"]["level"], "L1")
        self.assertEqual(by_id["temperature"]["level"], "L1")
        self.assertEqual(by_id["mode"]["level"], "L2")
        self.assertEqual(by_id["set_point"]["level"], "L2")

    def test_unknown_property_stays_on_top_with_warning(self):
        """PLAN 里没有的 wave 必须留在顶层 —— 丢掉是不可见的事故。"""
        from openplatform.management.commands.seed_thing_model_struct import build_payload

        data, warnings = build_payload()
        props = self._payload_of_my_model(data)["properties"]
        tops = [p["identifier"] for p in props if p.get("type") != "struct"]
        self.assertEqual(tops, ["wave"], props)
        self.assertTrue(any("wave" in w and "顶层" in w for w in warnings), warnings)

    def test_rerun_does_not_nest_struct(self):
        """跑两遍：第二遍时叶子已经在组件下，不能再套一层 struct。"""
        from openplatform import thing_model_io
        from openplatform.management.commands.seed_thing_model_struct import build_payload

        data1, _ = build_payload()
        summary, failed = thing_model_io.import_payload(data1)
        self.assertEqual(failed, [], failed)
        self.assertEqual(summary["components"], 3, summary)

        data2, _ = build_payload()
        errors, _ = thing_model_io.validate_payload(data2)
        self.assertEqual(errors, [], f"第二遍分组不合规（大概率套娃了）：{errors}")

        props = self._payload_of_my_model(data2)["properties"]
        self.assertEqual(len([p for p in props if p.get("type") == "struct"]), 3,
                         "第二遍组件数变了 —— 说明摘平/重挂没生效")
        for c in props:
            if c.get("type") != "struct":
                continue
            for leaf in c["specs"]:
                self.assertNotEqual(leaf.get("type"), "struct",
                                    f"{c['identifier']} 里套了 struct，只允许一层")

        # 行数不变 = 幂等
        before = self.model.properties.count()
        thing_model_io.import_payload(data2)
        self.assertEqual(self.model.properties.count(), before, "重复导入产生了重复属性")

    def test_health_check_commands_find_all_plan_models(self):
        """PLAN 里的模型 code 必须是库里真实存在的（写错一个字母就静默不生效）。"""
        from openplatform.management.commands.seed_thing_model_struct import PLAN

        codes = set(ThingModel.objects.values_list("code", flat=True))
        # 测试库里只有 TM-TEMP-CTRL；只断言"至少这个能对上"，其余缺失应给警告
        self.assertIn("TM-TEMP-CTRL", codes)
        from openplatform.management.commands.seed_thing_model_struct import build_payload

        _, warnings = build_payload()
        missing = [w for w in warnings if "库里没有" in w]
        self.assertEqual(len(missing), len(PLAN) - 1, missing)


class GatewayCascadeTests(TestCase):
    """网关离线级联（2026-10-26 四件事第 2 条的收尾）。

    钉三件事：
      ① 网关宽限**跟随它下面最快的采集周期** —— 写死 240 秒会把慢周期设备误杀；
      ② `status` 会骗人：心跳停了没人去改那个字段，页面必须看 `offline`；
      ③ 设备列表的质量位**不引入 N+1** —— SQL 条数不随设备数增长。
    """

    @classmethod
    def setUpTestData(cls):
        cls.model = ThingModel.objects.create(code="QA-GW-M", name="QA 级联网模型")
        cls.user = make_user("qa_quality_cascade", role="系统管理员")

    def _gw(self, code, *, hb_ago=None, status=ConnStatus.ONLINE):
        return Gateway.objects.create(
            code=code, name=code, host="127.0.0.1", port=1, status=status,
            last_seen_at=(timezone.now() - timedelta(seconds=hb_ago)
                          if hb_ago is not None else None))

    def _dev(self, code, gw, *, interval=None, point_age=None):
        d = Device.objects.create(code=code, name=code,
                                  thing_model=self.model, gateway=gw)
        if interval:
            IotSource.objects.create(code="S-" + code, name="S-" + code,
                                     kind="api", device=d, enabled=True,
                                     interval_seconds=interval)
        if point_age is not None:
            DataPoint.objects.create(
                device=d, identifier="speed", value="1", num_value=1.0,
                collected_at=timezone.now() - timedelta(seconds=point_age))
        return d

    def test_slow_polling_gateway_gets_proportional_grace(self):
        """5 分钟周期的网关，心跳 4 分钟没来**不该**判离线。

        改之前宽限是写死的 `ttl_sec(None) * 2 = 240` 秒：240 秒一到就判离线，
        可 5 分钟周期的设备本来要 15 分钟才该过期 —— 于是整网关设备凭空变红，
        而现场一切正常。这种"假红"比不报警更糟：运维会开始忽略红色。
        """
        gw = self._gw("QA-GW-SLOW")
        self._dev("QA-GW-SLOW-D1", gw, interval=300)

        self.assertEqual(quality.gateway_ttl_sec(gw), 1800,
                         "宽限应为 300 × 3 × 2 = 1800 秒")
        gw.last_seen_at = timezone.now() - timedelta(seconds=240)
        gw.save(update_fields=["last_seen_at"])
        self.assertFalse(quality.gateway_offline(gw)[0],
                         "4 分钟对 15 分钟周期的网关太短，不能判离线")

        gw.last_seen_at = timezone.now() - timedelta(seconds=1801)
        gw.save(update_fields=["last_seen_at"])
        self.assertTrue(quality.gateway_offline(gw)[0],
                        "超过宽限就该判离线，别把阈值调成永远不红")

    def test_offline_flag_exposes_lying_status(self):
        """`status` 还写着 online，但心跳早停 → `offline` 必须为 True。

        这就是页面"状态列一片绿、数据其实 7 天没动"的根因：
        `status` 是网关最后一次上报的状态，心跳停了**没有任何代码去改它**。
        """
        gw = self._gw("QA-GW-LIE", hb_ago=86400 * 7)
        self.assertEqual(gw.status, ConnStatus.ONLINE)
        payload = quality.gateway_payload(gw)
        self.assertTrue(payload["offline"], payload)
        self.assertIn("心跳已停", payload["offline_reason"])
        # 说人话，不要 "604800 秒"
        self.assertIn("天", payload["offline_reason"])

    def test_gateway_cascade_overrides_fresh_point(self):
        """网关断 → 子设备的**新数据也算不可信**（级联优先于单点时间戳）。"""
        gw = self._gw("QA-GW-DEAD", hb_ago=86400)
        d = self._dev("QA-GW-DEAD-D1", gw, point_age=1)   # 数据只有 1 秒新
        q = quality.device_quality(d)
        self.assertEqual(q["quality"], quality.BAD, q)

    def _list_queries_and_rows(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get("/api/v1/open/devices/")
        self.assertEqual(r.status_code, 200, r.content)
        return len(ctx.captured_queries), r.json()

    def test_device_list_query_count_does_not_grow_with_rows(self):
        """SQL 条数不随设备数增长 —— 这是 N+1 的唯一有效断言。

        为什么不用 assertNumQueries(常数)：那个数字会随无关改动（加一个
        select_related）而失效，修的人是去改数字而不是去想"为什么变多了"。
        比"1 台时的条数"和"6 台时的条数"，只在真的退化成 N+1 时才红。
        """
        self.client.force_login(self.user)
        gw = self._gw("QA-GW-N+1", hb_ago=10)
        self._dev("QA-NP-1", gw, point_age=5)

        one, body1 = self._list_queries_and_rows()
        self.assertEqual(len(body1["results"]), 1, body1)

        for i in range(2, 7):
            self._dev(f"QA-NP-{i}", gw, point_age=5)
        six, body2 = self._list_queries_and_rows()
        self.assertEqual(len(body2["results"]), 6, body2)

        self.assertEqual(
            one, six,
            f"设备从 1 台加到 6 台，SQL 从 {one} 条变成 {six} 条 —— 有 N+1")
        # 顺手确认质量位真的出来了（别为了性能把字段弄丢）
        self.assertEqual({r["quality"] for r in body2["results"]},
                         {quality.GOOD})

    def test_summary_counts_untrusted_and_cascade_offline(self):
        """总览的两个新计数按**判据**算，不按 `status` 字段算。"""
        self.client.force_login(self.user)
        dead = self._gw("QA-GW-SUM-DEAD", hb_ago=86400)
        live = self._gw("QA-GW-SUM-LIVE", hb_ago=5)
        self._dev("QA-SUM-1", dead, point_age=5)     # 网关断 → BAD
        self._dev("QA-SUM-2", live, point_age=5)     # 新鲜 → GOOD
        self._dev("QA-SUM-3", live, point_age=100000)  # 过期 → STALE

        r = self.client.get("/api/v1/open/summary/")
        self.assertEqual(r.status_code, 200, r.content)
        c = r.json()["counts"]
        self.assertEqual(c["gateways"], 2)
        self.assertEqual(c["gateways_online"], 2,
                         "两个网关的 status 字段都写着 online（这就是会骗人的地方）")
        self.assertEqual(c["gateways_offline"], 1, c)
        self.assertEqual(c["devices_untrusted"], 2, c)

    def test_serializer_works_for_single_object_without_annotation(self):
        """单条对象（POST 返回 / 后台详情）没有 annotate，也必须算得出质量位。

        用 hasattr 区分"annotation 是 None（从没采到）"与"根本没 annotate"，
        写错就会把前者也当后者去查库（数据照对，只是白查）。
        """
        gw = self._gw("QA-GW-ONE", hb_ago=5)
        d = self._dev("QA-ONE-1", gw, point_age=5)   # 没有任何 annotation
        from openplatform.serializers import DeviceSerializer

        row = DeviceSerializer(d).data
        self.assertEqual(row["quality"], quality.GOOD, row)
        self.assertEqual(row["quality_age_sec"] >= 4, True)
        self.assertIsInstance(row["quality_ttl_sec"], int)
