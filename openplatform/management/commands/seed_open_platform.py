"""`python manage.py seed_open_platform` —— 开放平台演示数据（幂等）。

设计原则
--------
1. **按 code get_or_create**：反复跑不会重复造数据，也不会覆盖运营在页面上
   改过的内容（除了 `last_seen_at` 这类"最近一次"字段）。
2. **数据必须自洽**：设备挂的物模型属性、物模型属性与数据点的 identifier
   必须对得上；北向接口的字段映射必须能通过 dry-run —— 否则演示现场
   点一下"试运行"就报红，比没有这个功能更伤。
3. **机台关联用真实编码**：MC-BA-01 这类编码来自 `mdm.Machine`（已由
   `seed_demo` 灌好）。找不到就跳过关联并**打印警告**，不静默建假机台。
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from mdm.models import Machine
from openplatform import services
from openplatform.models import (ApiDirection, AuthType, ConnStatus, DataPoint,
                                 DataType, Device, FieldMapping, Gateway,
                                 GatewayType, NorthboundApi, NorthboundSystem,
                                 Protocol, ThingModel, ThingProperty)


# ==================== 演示数据定义 ====================
GATEWAYS = [
    dict(code="GW-MB-01", name="制袋车间 Modbus 网关",
         gateway_type=GatewayType.HARDWARE, protocol=Protocol.MODBUS_TCP,
         host="192.0.2.11", port=502, username="plc",
         secret="demo-plc-2026", status=ConnStatus.ONLINE,
         remark="下挂制袋/复合/制布三个车间的温控与机台采集"),
    dict(code="GW-EDGE-01", name="淋膜边缘采集服务",
         gateway_type=GatewayType.EDGE, protocol=Protocol.OPC_UA,
         host="192.0.2.21", port=4840, username="opcua",
         secret="demo-opcua-2026", status=ConnStatus.ONLINE,
         remark="部署在淋膜车间工控机上的 OPC UA 服务"),
    dict(code="GW-HTTP-01", name="能源计量直连采集",
         gateway_type=GatewayType.DIRECT, protocol=Protocol.HTTP,
         host="192.0.2.31", port=8080, username="",
         secret="", status=ConnStatus.ONLINE,
         remark="电表通过 HTTP 拉取，无独立硬件网关"),
]

THING_MODELS = [
    dict(code="TM-BAG-MACHINE", name="制袋机",
         category="制袋机", version="v1.2",
         description="制袋车间主设备：状态/转速/温度/产量/报警",
         properties=[
             dict(identifier="status", name="运行状态", data_type=DataType.ENUM,
                  unit="", access="r", sort=1,
                  enum_values={"0": "停机", "1": "运行", "2": "故障"}),
             dict(identifier="speed", name="转速", data_type=DataType.FLOAT,
                  unit="件/h", access="r", min_value=0, max_value=300, sort=2),
             dict(identifier="temperature", name="料筒温度",
                  data_type=DataType.FLOAT, unit="℃", access="r",
                  min_value=0, max_value=400, sort=3),
             dict(identifier="output_count", name="累计产量",
                  data_type=DataType.INT, unit="件", access="r",
                  min_value=0, sort=4),
             dict(identifier="run_hours", name="运行时长",
                  data_type=DataType.FLOAT, unit="h", access="r",
                  min_value=0, sort=5),
             dict(identifier="alarm_code", name="报警码",
                  data_type=DataType.STRING, unit="", access="r", sort=6),
         ]),
    dict(code="TM-COATING-MACHINE", name="淋膜机",
         category="淋膜机", version="v1.0",
         description="淋膜车间主设备：线速/熔体温度/膜厚/压辊压力",
         properties=[
             dict(identifier="status", name="运行状态", data_type=DataType.ENUM,
                  unit="", access="r", sort=1,
                  enum_values={"0": "停机", "1": "运行", "2": "故障"}),
             dict(identifier="line_speed", name="线速",
                  data_type=DataType.FLOAT, unit="m/min", access="r",
                  min_value=0, max_value=250, sort=2),
             dict(identifier="melt_temp", name="熔体温度",
                  data_type=DataType.FLOAT, unit="℃", access="r",
                  min_value=120, max_value=350, sort=3),
             dict(identifier="film_thickness", name="膜厚",
                  data_type=DataType.FLOAT, unit="μm", access="r",
                  min_value=10, max_value=120, sort=4),
             dict(identifier="pressure", name="压辊压力",
                  data_type=DataType.FLOAT, unit="MPa", access="r",
                  min_value=0, max_value=2, sort=5),
         ]),
    dict(code="TM-POWER-METER", name="电表",
         category="电表", version="v2.0",
         description="车间/全厂用电计量（三相四线）",
         properties=[
             dict(identifier="voltage", name="电压", data_type=DataType.FLOAT,
                  unit="V", access="r", min_value=0, max_value=450, sort=1),
             dict(identifier="current", name="电流", data_type=DataType.FLOAT,
                  unit="A", access="r", min_value=0, max_value=600, sort=2),
             dict(identifier="power", name="有功功率",
                  data_type=DataType.FLOAT, unit="kW", access="r",
                  min_value=0, sort=3),
             dict(identifier="energy", name="累计电量",
                  data_type=DataType.FLOAT, unit="kWh", access="r",
                  min_value=0, sort=4),
             dict(identifier="power_factor", name="功率因数",
                  data_type=DataType.FLOAT, unit="", access="r",
                  min_value=0, max_value=1, sort=5),
         ]),
    dict(code="TM-TEMP-CTRL", name="温控器",
         category="温控器", version="v1.0",
         description="模头/料筒温度闭环控制（设定值可下发）",
         properties=[
             dict(identifier="temperature", name="实测温度",
                  data_type=DataType.FLOAT, unit="℃", access="r",
                  min_value=0, max_value=400, sort=1),
             dict(identifier="set_point", name="设定温度",
                  data_type=DataType.FLOAT, unit="℃", access="rw",
                  min_value=0, max_value=400, sort=2),
             dict(identifier="mode", name="控制模式", data_type=DataType.ENUM,
                  unit="", access="rw", sort=3,
                  enum_values={"0": "手动", "1": "自动", "2": "待机"}),
             dict(identifier="heating", name="加热输出",
                  data_type=DataType.BOOL, unit="", access="r", sort=4),
         ]),
]

# (code, name, 物模型, 网关, 机台编码 or "", 地址, 状态, 说明)
DEVICES = [
    ("DEV-BA-01", "制袋 01 号机采集", "TM-BAG-MACHINE", "GW-MB-01",
     "MC-BA-01", "1", ConnStatus.ONLINE, "1 号制袋机 Modbus 从站"),
    ("DEV-BA-03", "制袋 03 号机采集", "TM-BAG-MACHINE", "GW-MB-01",
     "MC-BA-03", "3", ConnStatus.ONLINE, ""),
    ("DEV-BA-05", "制袋 05 号机采集", "TM-BAG-MACHINE", "GW-MB-01",
     "MC-BA-05", "5", ConnStatus.ONLINE, ""),
    ("DEV-CO-03", "淋膜 03 号机采集", "TM-COATING-MACHINE", "GW-EDGE-01",
     "MC-CO-03", "ns=2;s=Coating03", ConnStatus.ONLINE, "OPC UA NodeId"),
    ("DEV-PM-01", "制袋车间总电表", "TM-POWER-METER", "GW-HTTP-01",
     "", "/meter/bag-main", ConnStatus.ONLINE, "不挂机台：车间级计量"),
    ("DEV-PM-02", "淋膜车间总电表", "TM-POWER-METER", "GW-HTTP-01",
     "", "/meter/coating-main", ConnStatus.ONLINE, ""),
    # 车间对外统一叫「凹印车间」（用户 2026-10-19 决定；出处：提交 11b5d72；
    # 截至 2026-10-21 未见覆盖），设备名跟着改；
    # 库里已有的旧名由 RENAMED_DEVICES 定向纠正（见 _seed_devices）
    ("DEV-PM-03", "凹印车间总电表", "TM-POWER-METER", "GW-HTTP-01",
     "", "/meter/print-main", ConnStatus.ONLINE, ""),
    ("DEV-PM-04", "全厂总电表", "TM-POWER-METER", "GW-HTTP-01",
     "", "/meter/factory-main", ConnStatus.UNKNOWN, "未接入采集，状态未知"),
    ("DEV-TC-01", "制袋车间温控 1", "TM-TEMP-CTRL", "GW-MB-01",
     "", "11", ConnStatus.ONLINE, ""),
    ("DEV-TC-02", "淋膜模头温控", "TM-TEMP-CTRL", "GW-EDGE-01",
     "", "ns=2;s=TempCtrl1", ConnStatus.ONLINE, ""),
    ("DEV-TC-03", "复合车间温控", "TM-TEMP-CTRL", "GW-MB-01",
     "", "12", ConnStatus.ONLINE, ""),
    ("DEV-TC-04", "制布车间温控", "TM-TEMP-CTRL", "GW-MB-01",
     "", "13", ConnStatus.OFFLINE, "网关侧断线，待现场排查"),
]

# 历史设备名的**定向**纠正表：{设备编码: 旧名}
#
# 为什么不是"每次跑都把 name 覆盖成种子里的值"：那会把运营在页面上
# 手工改过的设备名冲掉（这个命令的原则是"不覆盖手工数据"）。
# 只在"名字仍是我们当初写下的旧名"时才改 —— 既纠正了历史遗留，
# 又不碰任何人改过的内容。
RENAMED_DEVICES = {
    "DEV-PM-03": "印刷车间总电表",     # → 凹印车间总电表
}

NORTHBOUND = [
    {
        "code": "NB-WMS", "name": "集团 WMS",
        "base_url": "https://wms.example.com/api",
        "auth_type": AuthType.TOKEN,
        "auth_config": {"token": "demo-token-wms-abc123",
                        "header": "X-Api-Token"},
        "timeout_seconds": 5, "retry_times": 3,
        "apis": [
            dict(code="wms.inbound", name="完工入库推送",
                 direction=ApiDirection.OUT, method="POST",
                 path="/stock/inbound",
                 request_schema={"fields": [
                     {"name": "orderNo", "type": "string", "required": True},
                     {"name": "skuCode", "type": "string", "required": True},
                     {"name": "quantity", "type": "int", "required": True},
                     {"name": "uom", "type": "string", "required": False},
                     {"name": "warehouseCode", "type": "string",
                      "required": False},
                 ]},
                 response_schema={"fields": [
                     {"name": "docNo", "type": "string"},
                     {"name": "accepted", "type": "bool"},
                 ]},
                 mappings=[
                     ("wo_no", "orderNo", "trim", True),
                     ("material_code", "skuCode", "", True),
                     ("qty", "quantity", "int", True),
                     ("unit", "uom", "lower", False),
                     ("workshop", "warehouseCode", "upper", False),
                 ]),
            dict(code="wms.stock-query", name="库存查询",
                 direction=ApiDirection.OUT, method="GET",
                 path="/stock/query",
                 request_schema={"fields": [
                     {"name": "skuCode", "type": "string", "required": True},
                     {"name": "warehouseCode", "type": "string",
                      "required": False},
                 ]},
                 response_schema={"fields": [
                     {"name": "availableQty", "type": "float"},
                     {"name": "snapshotAt", "type": "string"},
                 ]},
                 mappings=[
                     ("material_code", "skuCode", "", True),
                     ("warehouse_code", "warehouseCode", "", False),
                 ]),
            dict(code="wms.dispatch-receipt", name="调度回执（对方调用我方）",
                 direction=ApiDirection.IN, method="POST",
                 path="/mes/dispatch/receipt",
                 request_schema={"fields": [
                     {"name": "docNo", "type": "string", "required": True},
                     {"name": "skuCode", "type": "string", "required": True},
                     {"name": "executedQty", "type": "float",
                      "required": True},
                 ]},
                 response_schema={"fields": [{"name": "ok", "type": "bool"}]},
                 mappings=[
                     ("docNo", "dispatch_no", "trim", True),
                     ("skuCode", "material_code", "", True),
                     ("executedQty", "executed_qty", "float", True),
                 ]),
        ],
    },
    {
        "code": "NB-TMS", "name": "承运商 TMS",
        "base_url": "https://tms.example.com/openapi",
        "auth_type": AuthType.OAUTH2,
        "auth_config": {"client_id": "mes-demo",
                        "client_secret": "demo-secret-tms-xyz789",
                        "token_url": "https://tms.example.com/oauth/token"},
        "timeout_seconds": 8, "retry_times": 2,
        "apis": [
            dict(code="tms.shipment-create", name="创建运输单",
                 direction=ApiDirection.OUT, method="POST",
                 path="/shipment",
                 request_schema={"fields": [
                     {"name": "orderNo", "type": "string", "required": True},
                     {"name": "shipDate", "type": "string", "required": True},
                     {"name": "quantity", "type": "float", "required": True},
                     {"name": "consignee", "type": "string",
                      "required": False},
                 ]},
                 response_schema={"fields": [
                     {"name": "shipmentNo", "type": "string"},
                     {"name": "eta", "type": "string"},
                 ]},
                 mappings=[
                     ("order_no", "orderNo", "trim", True),
                     ("delivery_date", "shipDate", "date_fmt", True),
                     ("total_qty", "quantity", "float", True),
                     ("customer_name", "consignee", "", False),
                 ]),
            dict(code="tms.shipment-track", name="运输轨迹查询",
                 direction=ApiDirection.OUT, method="GET",
                 path="/shipment/track",
                 request_schema={"fields": [
                     {"name": "orderNo", "type": "string", "required": True},
                 ]},
                 response_schema={"fields": [
                     {"name": "status", "type": "string"},
                     {"name": "events", "type": "array"},
                 ]},
                 mappings=[("order_no", "orderNo", "trim", True)],
            ),
        ],
    },
]

# 数据点取值（按 identifier 生成合理的演示值）
# 用确定性函数而不是随机数：每次 seed 出的数一样，验收截图可比对。
VALUE_GENERATORS = {
    "status": lambda i: str(1 + i % 2),
    "speed": lambda i: round(120 + (i * 7) % 60, 1),
    "temperature": lambda i: round(185 + (i * 3) % 25, 1),
    "melt_temp": lambda i: round(265 + (i * 2) % 15, 1),
    "line_speed": lambda i: round(95 + (i * 5) % 40, 1),
    "film_thickness": lambda i: round(28 + (i * 3) % 12, 1),
    "pressure": lambda i: round(0.35 + (i % 5) * 0.05, 2),
    "output_count": lambda i: 12000 + i * 137,
    "run_hours": lambda i: round(120.5 + i * 1.7, 1),
    "alarm_code": lambda i: "" if i % 4 else "E-102",
    "voltage": lambda i: round(378 + (i * 2) % 12, 1),
    "current": lambda i: round(45 + (i * 9) % 40, 1),
    "power": lambda i: round(28.5 + (i * 3) % 20, 1),
    "energy": lambda i: round(15230.4 + i * 12.6, 1),
    "power_factor": lambda i: round(0.88 + (i % 8) * 0.01, 2),
    "set_point": lambda i: 210.0,
    "mode": lambda i: str(1 + i % 2),
    "heating": lambda i: "1" if i % 3 else "0",
}


class Command(BaseCommand):
    help = "灌入开放平台/IoT 接入的演示数据（幂等，可反复执行）"

    def add_arguments(self, parser):
        parser.add_argument("--quiet", action="store_true",
                            help="只输出最终统计，不打印逐条明细")

    def handle(self, *args, **opts):
        quiet = opts["quiet"]
        stats = {"gateways": 0, "thing_models": 0, "properties": 0,
                 "devices": 0, "systems": 0, "apis": 0, "mappings": 0,
                 "datapoints": 0, "warnings": [],
                 # 历史设备名被纠正的条数（见 RENAMED_DEVICES）
                 "renamed": 0}

        with transaction.atomic():
            gw_map = self._seed_gateways(stats, quiet)
            tm_map = self._seed_thing_models(stats, quiet)
            self._seed_devices(gw_map, tm_map, stats, quiet)
            self._seed_northbound(stats, quiet)
            self._seed_datapoints(stats, quiet)

        self._report(stats)

    # ---------- 网关 ----------
    def _seed_gateways(self, stats, quiet):
        out = {}
        now = timezone.now()
        for idx, row in enumerate(GATEWAYS):
            data = dict(row)
            secret = data.pop("secret", "")
            code = data.pop("code")
            gw, created = Gateway.objects.get_or_create(code=code,
                                                        defaults=data)
            # 心跳时间：在线网关给"最近几分钟"，离线/未知留空（不要伪造心跳）
            seen = (now - timedelta(minutes=idx + 1)
                    if data.get("status") == ConnStatus.ONLINE else None)
            if created:
                stats["gateways"] += 1
                if seen:
                    gw.last_seen_at = seen
                    gw.save(update_fields=["last_seen_at"])
            else:
                # 已存在则只刷新"状态/心跳/名称"这类展示字段，
                # **不覆盖** host/port —— 运营可能在页面上改过真实地址。
                gw.name = data.get("name", gw.name)
                gw.status = data.get("status", gw.status)
                gw.last_seen_at = seen or gw.last_seen_at
                gw.save(update_fields=["name", "status", "last_seen_at",
                                       "updated_at"])
            # 口令只在"还没有口令"时灌，避免每次 seed 把用户改的口令冲掉
            if secret and not gw.has_secret:
                gw.set_secret(secret)
                gw.save(update_fields=["password", "updated_at"])
            out[code] = gw
            if not quiet:
                self.stdout.write(
                    f"  网关 {code:<12} {'新建' if created else '已存在'} "
                    f"{gw.protocol:<12} {gw.endpoint or '-'}")
        return out

    # ---------- 物模型 ----------
    def _seed_thing_models(self, stats, quiet):
        out = {}
        for row in THING_MODELS:
            data = dict(row)
            props = data.pop("properties")
            code = data.pop("code")
            tm, created = ThingModel.objects.get_or_create(code=code,
                                                           defaults=data)
            if created:
                stats["thing_models"] += 1
            else:
                tm.name = data["name"]
                tm.category = data.get("category", tm.category)
                tm.version = data.get("version", tm.version)
                tm.save(update_fields=["name", "category", "version",
                                       "updated_at"])
            for p in props:
                _, p_created = ThingProperty.objects.get_or_create(
                    thing_model=tm, identifier=p["identifier"], defaults=p)
                if p_created:
                    stats["properties"] += 1
            out[code] = tm
            if not quiet:
                self.stdout.write(
                    f"  物模型 {code:<20} {'新建' if created else '已存在'} "
                    f"{tm.properties.count()} 个属性")
        return out

    # ---------- 设备 ----------
    def _seed_devices(self, gw_map, tm_map, stats, quiet):
        now = timezone.now()
        for idx, (code, name, tm_code, gw_code, machine_code, address,
                  status, remark) in enumerate(DEVICES):
            gateway = gw_map.get(gw_code)
            tm = tm_map.get(tm_code)
            if tm is None:
                stats["warnings"].append(f"设备 {code} 跳过：物模型 {tm_code} 不存在")
                continue

            machine = None
            if machine_code:
                machine = Machine.objects.filter(code=machine_code).first()
                if machine is None:
                    # 不静默建假机台：那会让机台台账出现演示幽灵数据
                    stats["warnings"].append(
                        f"设备 {code} 未关联机台：mdm 里找不到 {machine_code}"
                        f"（请先跑 seed_demo）")

            # 最后上报时间：离线设备停在更久之前，在线设备在最近几分钟内
            if status == ConnStatus.ONLINE:
                seen = now - timedelta(minutes=(idx % 5) + 1)
            elif status == ConnStatus.OFFLINE:
                seen = now - timedelta(hours=6 + idx)
            else:
                seen = None

            device, created = Device.objects.get_or_create(
                code=code,
                defaults=dict(name=name, thing_model=tm, gateway=gateway,
                              machine=machine, address=address,
                              status=status, last_seen_at=seen,
                              is_active=True))
            if created:
                stats["devices"] += 1
            else:
                # 只同步"演示上要看到"的字段，不覆盖运营手工改的地址/关联
                fields = ["status", "last_seen_at", "updated_at"]
                device.status = status
                device.last_seen_at = seen
                # 历史设备名纠正：**仅在名字还是旧名时**才改（见 RENAMED_DEVICES）
                old_name = RENAMED_DEVICES.get(code)
                if old_name is not None and device.name == old_name:
                    device.name = name
                    fields.append("name")
                    stats["renamed"] += 1
                device.save(update_fields=fields)
            if not quiet:
                self.stdout.write(
                    f"  设备 {code:<12} {'新建' if created else '已存在'} "
                    f"{tm_code:<20} 机台={machine_code or '-':<10} "
                    f"{status:<8} {address}")

    # ---------- 北向 ----------
    def _seed_northbound(self, stats, quiet):
        for row in NORTHBOUND:
            data = dict(row)
            apis = data.pop("apis")
            code = data.pop("code")
            system, created = NorthboundSystem.objects.get_or_create(
                code=code, defaults=data)
            if created:
                stats["systems"] += 1
            else:
                system.name = data["name"]
                system.base_url = data.get("base_url", system.base_url)
                system.save(update_fields=["name", "base_url", "updated_at"])
            if not quiet:
                self.stdout.write(
                    f"  北向系统 {code:<10} {'新建' if created else '已存在'} "
                    f"{system.auth_type} {system.base_url}")

            for api_row in apis:
                adata = dict(api_row)
                mappings = adata.pop("mappings")
                api_code = adata.pop("code")
                api, api_created = NorthboundApi.objects.get_or_create(
                    system=system, code=api_code, defaults=adata)
                if api_created:
                    stats["apis"] += 1
                for src, tgt, transform, required in mappings:
                    _, m_created = FieldMapping.objects.update_or_create(
                        api=api, target_field=tgt,
                        defaults={"source_field": src, "transform": transform,
                                  "is_required": required})
                    if m_created:
                        stats["mappings"] += 1
                if not quiet:
                    self.stdout.write(
                        f"    接口 {api_code:<22} "
                        f"{'新建' if api_created else '已存在'} "
                        f"{api.get_direction_display():<20} "
                        f"{api.mappings.count()} 条映射")

    # ---------- 数据点 ----------
    def _seed_datapoints(self, stats, quiet):
        now = timezone.now()
        for idx, device in enumerate(
                Device.objects.select_related("thing_model").order_by("code")):
            props = list(device.thing_model.leaf_properties())
            for p_idx, prop in enumerate(props):
                gen = VALUE_GENERATORS.get(prop.identifier)
                if gen is None:
                    continue
                value = gen(idx + p_idx)
                services.record_datapoint(
                    device, prop.identifier, value, prop=prop,
                    when=now - timedelta(minutes=(p_idx % 7) + idx % 3))
                stats["datapoints"] += 1
            if not quiet:
                self.stdout.write(
                    f"  数据点 {device.code:<12} {len(props)} 个")
        # 数据点写入后，把设备的"最后上报"对齐到最新一条（否则页面会出现
        # "最近上报 6 小时前"但数据点显示 3 分钟前 的自相矛盾）
        for device in Device.objects.all():
            latest = device.datapoints.order_by("-collected_at").first()
            if latest:
                Device.objects.filter(pk=device.pk).update(
                    last_seen_at=latest.collected_at)

    # ---------- 报告 ----------
    def _report(self, stats):
        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("开放平台演示数据就绪"))
        rows = [
            ("网关", Gateway.objects.count()),
            ("物模型", ThingModel.objects.count()),
            ("物模型属性", ThingProperty.objects.count()),
            ("南向设备", Device.objects.count()),
            ("  其中关联机台", Device.objects.filter(
                machine__isnull=False).count()),
            ("设备数据点", DataPoint.objects.count()),
            ("北向系统", NorthboundSystem.objects.count()),
            ("北向接口", NorthboundApi.objects.count()),
            ("字段映射", FieldMapping.objects.count()),
        ]
        for label, n in rows:
            self.stdout.write(f"  {label:<14} {n}")
        self.stdout.write("")
        if stats.get("renamed"):
            self.stdout.write(
                f"  更正设备名 {stats['renamed']} 条"
                f"（历史名「印刷车间总电表」→「凹印车间总电表」）")
        self.stdout.write(
            f"  本次新建：网关 {stats['gateways']}、物模型 {stats['thing_models']}"
            f"、属性 {stats['properties']}、设备 {stats['devices']}"
            f"、北向系统 {stats['systems']}、接口 {stats['apis']}"
            f"、映射 {stats['mappings']}；数据点 upsert {stats['datapoints']}"
            f"（按 device+identifier 只留最新一条，重复跑不会增加行数）")
        if stats["warnings"]:
            self.stdout.write("")
            for w in stats["warnings"]:
                self.stdout.write(self.style.WARNING(f"  ! {w}"))
        self.stdout.write("")
        self.stdout.write("  页面：/app/open/    接口前缀：/api/v1/open/")
