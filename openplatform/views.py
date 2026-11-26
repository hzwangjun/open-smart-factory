"""开放平台 API + 独立页面视图。

接口清单
--------
GET/POST/PATCH/DELETE  /api/v1/open/gateways/              网关 CRUD
GET/POST/PATCH/DELETE  /api/v1/open/thing-models/          物模型 CRUD（含属性嵌套）
GET/POST/PATCH/DELETE  /api/v1/open/devices/               南向设备 CRUD
GET/POST/PATCH/DELETE  /api/v1/open/northbound/systems/    北向系统 CRUD
GET/POST/PATCH/DELETE  /api/v1/open/northbound/apis/       北向接口 CRUD（含映射嵌套）
GET  /api/v1/open/datapoints/?device=|device_code=         数据点最新值
GET  /api/v1/open/mappings/                                字段映射（扁平，按 api 过滤）
POST /api/v1/open/devices/{id}/test-connection/            **模拟**探活
POST /api/v1/open/northbound/apis/{id}/dry-run/            **只跑映射，不发 HTTP**
GET  /api/v1/open/northbound/apis/{id}/sample-payload/     生成 dry-run 示例入参
GET  /api/v1/open/summary/                                 顶栏统计 + 数据时间戳
GET  /api/v1/open/enums/                                   下拉框枚举（前端不硬编码）

鉴权与数据范围
--------------
- 全部 `IsAuthenticated + DenyReadonlyRoleWrites`（只读角色不能写，服务端兜底）。
- 车间范围：设备按 `machine__workshop` 过滤，**没挂机台的设备视为全厂共用**
  （电表/温控器不该因为"不属任何车间"而对所有人消失）。网关与物模型是
  平台级配置，不做车间切分 —— 但它们引用的设备范围仍然被限制。

为什么页面视图也放在这个 app
---------------------------
`/app/open/` 是独立页面（不 extends base.html），视图只需要一个鉴权判断，
放在这里就不用碰 dashboard/views.py —— 并行开发时少一个冲突点。
"""

import csv
import io

from django.db.models import Count, Max, Q
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone

from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import visible_workshops
from common.search import apply_search

from . import services
from .models import (AccessMode, ApiDirection, AuthType, ConnStatus, DataPoint,
                     DataType, Device, FieldMapping, Gateway, GatewayType,
                     NorthboundApi, NorthboundSystem, Protocol, ThingModel)
from .serializers import (DataPointSerializer, DeviceSerializer,
                          FieldMappingSerializer, GatewaySerializer,
                          NorthboundApiSerializer, NorthboundSystemSerializer,
                          ThingModelSerializer, ThingPropertyBrief,
                          mask_secrets)

# 所有 ViewSet 的权限口径在此收口：改一处全局生效，避免"某个新 ViewSet 忘了挂"。
PERMS = [IsAuthenticated, DenyReadonlyRoleWrites]


# ==================== 车间范围（设备） ====================
def scoped_devices():
    """设备可见性：按关联机台的车间过滤；无机台 = 全厂共用（规则 R0）。

    为什么不直接用 `scoped(Device, "machine__workshop")`
    -------------------------------------------------
    `scoped()` 的 SQL 是 `machine__workshop IN (...) OR machine__workshop = ''`，
    这在 `machine_id IS NULL` 时**两个条件都不成立**（NULL 不参与比较），
    于是电表、温控器这类没有机台的设备会对所有车间主任消失 ——
    显式补一个 `machine__isnull=True` 分支才对。
    """
    qs = Device.objects.select_related("thing_model", "gateway", "machine", "equipment__warehouse")
    shops = visible_workshops()
    if shops is None:
        return qs
    shops = list(shops)
    if not shops:
        # 未授权任何车间 -> 空集，绝不退化成全量
        return qs.none()
    return qs.filter(Q(machine__workshop__in=shops+['']) |
        Q(machine__isnull=True,equipment__warehouse__workshop__in=shops+['']) |
        Q(machine__isnull=True,equipment__isnull=True,scope_workshop__in=shops+['']) |
        Q(machine__isnull=True,equipment__warehouse__isnull=True,scope_workshop__in=shops+['']))


def _device_in_scope(device):
    """写操作前校验（列表过滤管不住按 id 直改 —— 那就是行级越权）。"""
    shops = visible_workshops()
    if shops is None:
        return
    if scoped_devices().filter(pk=device.pk).exists():
        return
    # 用 Django 的 PermissionDenied（与 common/scope.assert_in_scope 一致），
    # common.api.exception_handler 会统一翻成 403 + 业务码 40300。
    from django.core.exceptions import PermissionDenied

    raise PermissionDenied(
        f"无权操作设备 {device.code}")


# ==================== 网关 ====================
class GatewayViewSet(viewsets.ModelViewSet):
    """网关 CRUD。

    不做车间切分：网关是**平台级基础设施**（一台硬件网关常常跨车间挂设备），
    按车间切会让"制袋车间主任看不到那台也挂着淋膜设备的网关"，
    而他想看的只是自己车间的设备而已。设备级过滤已经够了。
    """

    serializer_class = GatewaySerializer
    permission_classes = PERMS

    def get_queryset(self):
        # `min_interval` 给级联离线判定用（2026-10-26）：网关心跳的宽限跟着
        # 它下面最快的采集周期走，所以先把最快周期 annotate 出来，
        # 不然每台网关都要多查一次 IotSource。
        # `device_total` 同理：原来 get_device_count 是逐台 count()。
        from openplatform import quality as iot_quality

        qs = Gateway.objects.annotate(
            min_interval=iot_quality.fastest_source_subquery(by_gateway=True),
            device_total=Count("devices", distinct=True))
        p = self.request.query_params
        kw = p.get("kw", "")
        if kw:
            qs = qs.filter(Q(code__icontains=kw) | Q(name__icontains=kw)
                           | Q(host__icontains=kw))
        for key in ("protocol", "gateway_type", "status"):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{key: val})
        return qs.order_by("code")


# ==================== 物模型 ====================
class ThingModelViewSet(viewsets.ModelViewSet):
    """物模型 CRUD（属性随模型一起读写）。"""

    serializer_class = ThingModelSerializer
    permission_classes = PERMS

    def get_queryset(self):
        qs = ThingModel.objects.prefetch_related("properties")
        p = self.request.query_params
        kw = p.get("kw", "")
        if kw:
            qs = qs.filter(Q(code__icontains=kw) | Q(name__icontains=kw)
                           | Q(category__icontains=kw))
        cat = p.get("category", "")
        if cat:
            qs = qs.filter(category=cat)
        return qs.order_by("code")


# ==================== 南向设备 ====================
class DeviceViewSet(viewsets.ModelViewSet):
    """南向设备 CRUD + 模拟探活。"""

    serializer_class = DeviceSerializer
    permission_classes = PERMS

    def get_queryset(self):
        # 质量位要的三样东西一次算齐（2026-10-26）：
        #   last_collected  每台设备最新数据点时间 → 判 GOOD/STALE
        #   datapoint_total 点位数 → 原来 get_datapoint_count 是逐行 count()
        #   min_interval    最快采集周期 → 判 TTL（原来是逐行查 IotSource）
        # 三次逐行查询在 12 行时是 37 条 SQL，130 行就是 390 条。实测修后 4 条。
        from openplatform import quality as iot_quality

        qs = scoped_devices().annotate(
            last_collected=Max("datapoints__collected_at"),
            datapoint_total=Count("datapoints", distinct=True),
            min_interval=iot_quality.fastest_source_subquery(),
        )
        p = self.request.query_params
        kw = p.get("kw", "")
        if kw:
            qs = qs.filter(Q(code__icontains=kw) | Q(name__icontains=kw)
                           | Q(address__icontains=kw))
        for key in ("status",):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{key: val})
        for key in ("gateway", "thing_model", "machine"):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{f"{key}_id": val})
        linked = p.get("linked", "")
        if linked == "1":
            qs = qs.filter(machine__isnull=False)
        elif linked == "0":
            qs = qs.filter(machine__isnull=True)
        return qs.order_by("code")

    def perform_update(self, serializer):
        _device_in_scope(serializer.instance)
        serializer.save()

    def perform_destroy(self, instance):
        _device_in_scope(instance)
        instance.delete()

    @action(detail=True, methods=["post"], url_path="test-connection")
    def test_connection(self, request, pk=None):
        """Queue a bounded real read in the collector, never fabricate a connection."""
        device=self.get_object();_device_in_scope(device)
        from .models import IotSource
        from .iot_service import enqueue,job_row
        source=IotSource.objects.filter(device=device).order_by('-enabled','id').first()
        if not source:
            return Response({'ok':False,'demo_mode':False,'latency_ms':None,'message':'请先在IoT接入的采集连接中配置数据源；尚未发起网络连接'})
        if not IsAdminUser().has_permission(request,None):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied('真实采集测试仅限管理员')
        job=enqueue(source,request.user,'probe')
        return Response({**job_row(job),'job_url':f'/api/v1/open/iot/jobs/{job.pk}/','message':'已提交真实读取任务；需启动iot_worker，结果以任务完成状态为准'},status=202)

    @action(detail=True, methods=["get"])
    def properties(self, request, pk=None):
        """该设备的物模型属性 + 当前值（页面"设备详情"用，一次请求给全）。"""
        device = self.get_object()
        _device_in_scope(device)
        latest = {d.identifier: d for d in device.datapoints.all()}
        rows = []
        for prop in device.thing_model.leaf_properties():
            dp = latest.get(prop.identifier)
            rows.append({
                **ThingPropertyBrief(prop).data,
                "value": dp.value if dp else None,
                "num_value": dp.num_value if dp else None,
                "collected_at": (dp.collected_at.strftime("%Y-%m-%d %H:%M:%S")
                                 if dp else None),
            })
        return Response({
            "device": DeviceSerializer(device).data,
            "properties": rows,
        })


# ==================== 北向：系统 / 接口 ====================
# 北向系统列表的可搜字段（搜索框下拉的选项来源）。
# 形状：key（前端回传的 kw_field）→ (ORM 路径, 中文名)。
# ⚠ 这一页是自定义页（open.js），**没有**登记进 common/search.py 的字段清单表 ——
#   它不走通用列表的搜索框，登记了也没人问。这里只把过滤规则换成本项目的统一实现
#   （空 kw 不过滤 / 未知字段 400），免得这一页与其它页的搜索语义慢慢分叉。
# ⚠ 集合 = 原来全字段搜索的三个字段（编码 / 名称 / 地址），不多不少。
NORTHBOUND_SYSTEM_SEARCH_FIELDS = {
    "code": ("code", "系统编码"),
    "name": ("name", "系统名称"),
    "base_url": ("base_url", "地址"),
}


class NorthboundSystemViewSet(viewsets.ModelViewSet):
    serializer_class = NorthboundSystemSerializer
    permission_classes = PERMS

    def get_queryset(self):
        qs = NorthboundSystem.objects.all()
        direction = self.request.query_params.get('business_direction')
        if direction:
            if direction not in ('north', 'south', 'unclassified'):
                from rest_framework.exceptions import ValidationError
                raise ValidationError({'business_direction': '业务方向无效。'})
            qs = qs.filter(business_direction=direction)
        qs, _ = apply_search(qs, self.request, NORTHBOUND_SYSTEM_SEARCH_FIELDS)
        return qs.order_by("code")


class NorthboundApiViewSet(viewsets.ModelViewSet):
    serializer_class = NorthboundApiSerializer
    permission_classes = PERMS

    def get_queryset(self):
        qs = NorthboundApi.objects.select_related("system").prefetch_related(
            "mappings")
        p = self.request.query_params
        business_direction = p.get('business_direction', '')
        if business_direction:
            if business_direction not in ('north', 'south', 'unclassified'):
                from rest_framework.exceptions import ValidationError
                raise ValidationError({'business_direction': '业务方向无效。'})
            qs = qs.filter(system__business_direction=business_direction)
        sys_id = p.get("system", "")
        if sys_id:
            qs = qs.filter(system_id=sys_id)
        kw = p.get("kw", "")
        if kw:
            qs = qs.filter(Q(code__icontains=kw) | Q(name__icontains=kw)
                           | Q(path__icontains=kw))
        direction = p.get("direction", "")
        if direction:
            qs = qs.filter(direction=direction)
        return qs.order_by("system", "code")

    @action(detail=True, methods=["post"], url_path="dry-run")
    def dry_run(self, request, pk=None):
        """用给定入参走一遍字段映射，**不发送任何 HTTP 请求**。

        入参：`{"payload": {...}}`；不传 payload 就用 sample_payload() 生成的示例。
        出参见 `services.dry_run_mapping()` 的 docstring。
        """
        api = self.get_object()
        payload = request.data.get("payload") if isinstance(
            request.data, dict) else None
        generated = False
        if not isinstance(payload, dict):
            payload = services.sample_payload(api)
            generated = True
        result = services.dry_run_mapping(api, payload)
        result["payload"] = payload
        result["payload_generated"] = generated
        return Response(result)

    @action(detail=True, methods=["get"], url_path="sample-payload")
    def sample_payload(self, request, pk=None):
        api = self.get_object()
        return Response({"payload": services.sample_payload(api)})


# ==================== 字段映射（扁平视图，给"两列对照"编辑器用） ====================
class FieldMappingViewSet(viewsets.ModelViewSet):
    """单个映射行的增删改。

    主要写入路径是 `PATCH /northbound/apis/{id}/` 带 `mappings` 数组（整体保存）。
    这里保留逐行接口，是为了"只改一行"时不用回传整张表 ——
    回传整表在多人编辑时会把别人刚加的行冲掉。
    """

    serializer_class = FieldMappingSerializer
    permission_classes = PERMS

    def get_queryset(self):
        qs = FieldMapping.objects.select_related("api")
        api_id = self.request.query_params.get("api", "")
        if api_id:
            qs = qs.filter(api_id=api_id)
        return qs.order_by("api", "id")


# ==================== 数据点 ====================
class DataPointViewSet(viewsets.ReadOnlyModelViewSet):
    """数据点最新值（只读）。

    没有写接口是刻意的：数据点只能由采集/上报写入
    （`services.record_datapoint`）。开一个 POST 就等于允许人手工伪造
    "设备当前 25℃"，而它会被当成真值展示。
    """

    serializer_class = DataPointSerializer
    permission_classes = PERMS

    def get_queryset(self):
        qs = DataPoint.objects.select_related("device")
        p = self.request.query_params
        device_id = p.get("device", "")
        if device_id:
            qs = qs.filter(device_id=device_id)
        code = p.get("device_code", "")
        if code:
            qs = qs.filter(device__code=code)
        # 车间范围：只给可见设备的点（无机台设备对所有人可见，同 scoped_devices）
        shops = visible_workshops()
        if shops is not None:
            shops = list(shops)
            if not shops:
                return qs.none()
            qs = qs.filter(Q(device__machine__workshop__in=shops)
                           | Q(device__machine__workshop="")
                           | Q(device__machine__isnull=True))
        return qs.order_by("device", "identifier")

    @action(detail=False, methods=["get"], url_path="export-tag-list")
    def export_tag_list(self, request):
        """点位清单（tag list）导出 —— 供 PLC 点表核对。

        为什么服务端出 CSV，不让前端拼 Blob
        ----------------------------------
        报表 CSV 已定口径（static/js/report.js 文件头）：不前端拼 Blob、
        不 window.location.href；这里沿用，前端用 `<a download>` 指到本端点。
        更关键的是 AI/DI/STRING 映射必须服务端做 —— 它取决于物模型属性的
        data_type（int/float→AI，bool→DI，string/enum→STRING），
        前端只拿得到 DataPoint.value 字符串，猜出来的类型不可信。

        `?ids=1,2&kind=machine` 只导台账引用的设备，不传则导全部可见点。
        设备范围沿用 get_queryset 的车间过滤，不另开权限口径。
        本端点只读：不写点位，不下发控制。
        """
        ids_raw = (request.query_params.get("ids") or "").strip()
        kind = request.query_params.get("kind") or "device"
        qs = self.get_queryset().select_related("device__thing_model")
        if ids_raw:
            parts = []
            for token in ids_raw.split(","):
                token = token.strip()
                if not token:
                    continue
                if not token.isdigit():
                    raise ValidationError("ids 只能是逗号分隔的正整数")
                parts.append(int(token))
            if not parts:
                raise ValidationError("ids 不能为空")
            if kind == "machine":
                qs = qs.filter(device__machine_id__in=parts)
            elif kind == "device":
                qs = qs.filter(device_id__in=parts)
            else:
                raise ValidationError("kind 只能是 machine 或 device")

        buf = io.StringIO(newline="")
        writer = csv.writer(buf)
        writer.writerow(["位号", "设备编码", "设备名称", "点位标识", "类型", "当前值", "采集时间"])
        prop_types = {}
        for dp in qs:
            device = dp.device
            if device.thing_model_id not in prop_types:
                prop_types[device.thing_model_id] = {
                    p.identifier: p.data_type
                    for p in device.thing_model.properties.all()
                }
            dtype = prop_types[device.thing_model_id].get(dp.identifier, DataType.STRING)
            tag = {"int": "AI", "float": "AI", "bool": "DI"}.get(dtype, "STRING")
            writer.writerow([device.code, device.code, device.name,
                             dp.identifier, tag, dp.value,
                             dp.collected_at.isoformat() if dp.collected_at else ""])
        # BOM：Windows Excel 打开无 BOM 的 UTF-8 CSV 会按 GBK 解码，中文必乱码。
        resp = HttpResponse("\ufeff" + buf.getvalue(),
                            content_type="text/csv; charset=utf-8")
        stamp = timezone.localtime().strftime("%Y%m%d_%H%M")
        resp["Content-Disposition"] = 'attachment; filename="tag_list_%s.csv"' % stamp
        return resp


# ==================== 顶栏统计 ====================
@api_view(["GET"])
@permission_classes(PERMS)
def summary(request):
    """开放平台总览：给页头顶栏与"总览卡片"用。

    `data_time` 是**后端时间**，不是浏览器时间：页面要求"顶部放数据时间戳"，
    如果取客户端时间，两台机器时钟不一致时同一张报表会显示两个时间。
    """
    dev_qs = scoped_devices()
    gw_qs = Gateway.objects.all()
    dp_qs = DataPoint.objects.all()

    status_rows = {r["status"]: r["n"]
                   for r in dev_qs.values("status").annotate(n=Count("id"))}
    latest_seen = (dev_qs.exclude(last_seen_at__isnull=True)
                   .order_by("-last_seen_at")
                   .values_list("last_seen_at", flat=True).first())
    latest_dp = (dp_qs.order_by("-collected_at")
                 .values_list("collected_at", flat=True).first())

    # ---- 级联口径的两个数（2026-10-26）----
    # `gateways_online` 读的是 `Gateway.status` 字段，而心跳停了**没人去改那个字段**，
    # 于是它能长期停在 online。这两个新数是按判据现算的，才是页面该用的口径：
    #   gateways_offline   ：按级联判据判定的离线网关数
    #   devices_untrusted  ：质量位不是 GOOD 的设备数（STALE + BAD + UNCERTAIN）
    from openplatform import quality as iot_quality

    states = iot_quality.gateway_states()          # 1 条 SQL 拿全部网关宽限
    gateways_offline = sum(1 for v in states.values() if v["offline"])
    grace_by_gw = {pk: v["grace"] for pk, v in states.items()}

    # 也要 annotate `min_interval`：不然 `ttl_sec()` 会为每台设备查一次 IotSource
    # （即使 grace 已经传了，TTL 本体还是自己去查）。
    qs_annotated = dev_qs.annotate(
        last_collected=Max("datapoints__collected_at"),
        min_interval=iot_quality.fastest_source_subquery())
    devices_untrusted = sum(
        1 for d in qs_annotated
        if iot_quality.quality_of(d, last_at=d.last_collected,
                                  grace=grace_by_gw.get(d.gateway_id))["quality"]
        != iot_quality.GOOD)

    return Response({
        "demo_mode": True,
        "demo_note": "探活与映射试运行为模拟；下方联调支持真实上报和接口调用",
        "data_time": timezone.localtime().strftime("%Y-%m-%d %H:%M:%S"),
        "counts": {
            "gateways": gw_qs.count(),
            "gateways_online": gw_qs.filter(status=ConnStatus.ONLINE).count(),
            "gateways_offline": gateways_offline,
            "thing_models": ThingModel.objects.count(),
            "devices": dev_qs.count(),
            "devices_online": status_rows.get(ConnStatus.ONLINE, 0),
            "devices_offline": status_rows.get(ConnStatus.OFFLINE, 0),
            "devices_unknown": status_rows.get(ConnStatus.UNKNOWN, 0),
            "devices_untrusted": devices_untrusted,
            "devices_linked_machine": dev_qs.filter(
                machine__isnull=False).count(),
            "datapoints": dp_qs.count(),
            "northbound_systems": NorthboundSystem.objects.count(),
            "northbound_apis": NorthboundApi.objects.count(),
            "field_mappings": FieldMapping.objects.count(),
        },
        "last_device_seen_at": (timezone.localtime(latest_seen).strftime(
            "%Y-%m-%d %H:%M:%S") if latest_seen else None),
        "last_collected_at": (timezone.localtime(latest_dp).strftime(
            "%Y-%m-%d %H:%M:%S") if latest_dp else None),
    })


# ==================== 枚举 ====================
def _pack(enum_cls):
    return [{"value": c.value, "label": c.label} for c in enum_cls]


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def enums(request):
    """下拉框枚举 + 地址填写提示（前端不硬编码任何枚举）。

    `address_hint` 按协议给"地址该填什么"的说明 —— 这条信息属于后端
    （协议与地址格式是一体的），放前端会在新增协议时给出错提示。
    """
    return Response({
        "gateway_type": _pack(GatewayType),
        "protocol": _pack(Protocol),
        "status": _pack(ConnStatus),
        "data_type": _pack(DataType),
        "access": _pack(AccessMode),
        "auth_type": _pack(AuthType),
        "direction": _pack(ApiDirection),
        "transform": [{"value": v, "label": l}
                      for v, l in services.TRANSFORM_CHOICES],
        "address_hint": services.PROTOCOL_ADDRESS_HINT,
    })


# ==================== AI 接入（2026-10-22 新增） ====================
# 两个资源：AI 服务（含密钥）与 MCP 服务器。
# 刻意**不用** ViewSet/Serializer：字段少、规则集中，函数视图更好读；
# 而且这里最要紧的一条（密钥只写不读）用函数写一目了然，藏在 Serializer 里容易被改坏。

import json as _json

from django.db import transaction

from .models import AiProvider, AiProviderKind, McpServer, McpTransport


# 掩码常量与 serializers 里的口径保持一致（同一件事只该有一个符号）
_KEY_MASK_TAIL = 4


def _local(dt):
    """把库里存的 UTC 时间转成本地时间再格式化。

    为什么必须转：项目 TIME_ZONE=Asia/Shanghai，但 Django 存的是 UTC。
    直接 strftime 出来的时间会比现场钟表**早 8 小时**，而它看起来完全正常 ——
    这种"看起来对、差 8 小时"的时间戳，比不显示时间更难发现。
    """
    if not dt:
        return ""
    try:
        return timezone.localtime(dt).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return dt.strftime("%Y-%m-%d %H:%M")


def _mask_key(raw):
    """把密钥变成 `sk-…cd12` 形状。

    为什么不是全替换成 ***：现场需要辨认"现在用的是哪把钥匙"，
    留末 4 位足够辨认、又不构成泄露。
    """
    if not raw:
        return ""
    raw = str(raw)
    if len(raw) <= _KEY_MASK_TAIL:
        return "*" * len(raw)
    return "***" + raw[-_KEY_MASK_TAIL:]


def _ai_provider_row(p):
    """一条 AI 服务的**出参**。注意这里没有 `api_key` 字段 —— 故意的。"""
    return {
        "id": p.id,
        "name": p.name,
        "kind": p.kind,
        "kind_display": p.get_kind_display(),
        "base_url": p.base_url,
        "model_name": p.model_name,
        "model_generation": p.model_generation,
        "model_generation_display": p.get_model_generation_display(),
        "generation_config": p.generation_config,
        "has_key": bool(p.api_key),
        "api_key_masked": _mask_key(p.api_key),
        "is_default": p.is_default,
        "enabled": p.enabled,
        "remark": p.remark,
        "updated_at": _local(p.updated_at),
    }


def _mcp_server_row(s):
    return {
        "id": s.id,
        "name": s.name,
        "transport": s.transport,
        "transport_display": s.get_transport_display(),
        "command": s.command,
        "args_json": s.args_json,
        "url": s.url,
        "env_json": "",
        "has_env": bool(s.env_json and s.env_json.strip() != '{}'),
        "enabled": s.enabled,
        "remark": s.remark,
        "updated_at": _local(s.updated_at),
    }


def _bad(msg):
    return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)


def _pick(data, key, default=None):
    """从请求体取一个字段，兼容 PATCH（没传 = 不改，传空串 = 清空）。"""
    return data[key] if key in data else default


@api_view(["GET", "POST"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def ai_providers(request):
    """GET 列表 / POST 新建。**任何响应都不含明文密钥。**"""
    if request.method == "GET":
        rows = [_ai_provider_row(p) for p in AiProvider.objects.all()]
        return Response({"items": rows, "total": len(rows)})

    data = request.data or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _bad("名称不能为空")
    if AiProvider.objects.filter(name=name).exists():
        return _bad(f"名称已存在：{name}")

    kind = data.get("kind") or AiProviderKind.OPENAI
    if kind not in AiProviderKind.values:
        return _bad(f"无效的调用协议：{kind}")

    from .model_generation import validate_config
    generation = data.get('model_generation', '')
    config = validate_config(generation, data.get('generation_config', {}))

    with transaction.atomic():
        obj = AiProvider.objects.create(
            name=name,
            kind=kind,
            model_generation=generation,
            generation_config=config,
            base_url=(data.get("base_url") or "").strip(),
            model_name=(data.get("model_name") or "").strip(),
            api_key=(data.get("api_key") or "").strip(),
            is_default=bool(data.get("is_default")),
            enabled=bool(data.get("enabled", True)),
            remark=(data.get("remark") or "").strip(),
            created_by=request.user,
        )
        # 「只有一个默认」是**业务不变式**，放在事务里做：先清别人再设自己，
        # 不靠前端"记得把旧的取消"。否则两次点击就能造出两个默认。
        if obj.is_default:
            AiProvider.objects.exclude(pk=obj.pk).filter(is_default=True).update(is_default=False)

    return Response(_ai_provider_row(obj), status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def ai_provider_detail(request, pk):
    """改 / 删。`api_key` 不传 = 保持原值；传空串 = 清空；`clear_key=true` 也等于清空。"""
    try:
        obj = AiProvider.objects.get(pk=pk)
    except AiProvider.DoesNotExist:
        return Response({"detail": "不存在"}, status=status.HTTP_404_NOT_FOUND)

    if request.method == "DELETE":
        obj.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    data = request.data or {}
    from .model_generation import validate_config
    generation = data.get('model_generation', obj.model_generation)
    config = validate_config(generation, data.get('generation_config', obj.generation_config))
    with transaction.atomic():
        obj.model_generation, obj.generation_config = generation, config
        if "name" in data:
            name = (data.get("name") or "").strip()
            if not name:
                return _bad("名称不能为空")
            if AiProvider.objects.exclude(pk=obj.pk).filter(name=name).exists():
                return _bad(f"名称已存在：{name}")
            obj.name = name
        if "kind" in data:
            if data["kind"] not in AiProviderKind.values:
                return _bad(f"无效的调用协议：{data['kind']}")
            obj.kind = data["kind"]
        for field in ("base_url", "model_name", "remark"):
            if field in data:
                setattr(obj, field, (data.get(field) or "").strip())
        if "enabled" in data:
            obj.enabled = bool(data["enabled"])

        # 密钥三态：不传=不动 / 传值=替换 / clear_key 或空串=清空
        if data.get("clear_key"):
            obj.api_key = ""
        elif "api_key" in data:
            new_key = (data.get("api_key") or "").strip()
            if new_key:
                obj.api_key = new_key
            # 传空串且没 clear_key：按"不动"处理 —— 前端表单回填的是掩码，
            # 用户只改备注时会把掩码原样提交上来，那不该把真钥匙抹掉。
        if "is_default" in data:
            obj.is_default = bool(data["is_default"])
        obj.updated_by = request.user
        obj.save()
        if obj.is_default:
            AiProvider.objects.exclude(pk=obj.pk).filter(is_default=True).update(is_default=False)

    return Response(_ai_provider_row(obj))


@api_view(["GET", "POST"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def mcp_servers(request):
    if request.method == "GET":
        rows = [_mcp_server_row(s) for s in McpServer.objects.all()]
        return Response({"items": rows, "total": len(rows)})

    data = request.data or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _bad("名称不能为空")
    if McpServer.objects.filter(name=name).exists():
        return _bad(f"名称已存在：{name}")

    transport = data.get("transport") or McpTransport.STDIO
    if transport not in McpTransport.values:
        return _bad(f"无效的传输方式：{transport}")
    err, args_json, env_json = _check_mcp_payload(transport, data)
    if err:
        return _bad(err)

    obj = McpServer.objects.create(
        name=name,
        transport=transport,
        command=(data.get("command") or "").strip(),
        args_json=args_json,
        url=(data.get("url") or "").strip(),
        env_json=env_json,
        enabled=bool(data.get("enabled", True)),
        remark=(data.get("remark") or "").strip(),
        created_by=request.user,
    )
    return Response(_mcp_server_row(obj), status=status.HTTP_201_CREATED)


@api_view(["PATCH", "DELETE"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def mcp_server_detail(request, pk):
    try:
        obj = McpServer.objects.get(pk=pk)
    except McpServer.DoesNotExist:
        return Response({"detail": "不存在"}, status=status.HTTP_404_NOT_FOUND)

    if request.method == "DELETE":
        obj.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    data = request.data or {}
    merged = {
        "transport": data.get("transport", obj.transport),
        "command": data.get("command", obj.command),
        "url": data.get("url", obj.url),
        "args_json": data.get("args_json", obj.args_json),
        "env_json": ('{}' if data.get('clear_env') else (data.get('env_json') or obj.env_json)),
    }
    err, args_json, env_json = _check_mcp_payload(merged["transport"], merged)
    if err:
        return _bad(err)

    if "name" in data:
        name = (data.get("name") or "").strip()
        if not name:
            return _bad("名称不能为空")
        if McpServer.objects.exclude(pk=obj.pk).filter(name=name).exists():
            return _bad(f"名称已存在：{name}")
        obj.name = name
    obj.transport = merged["transport"]
    obj.command = (merged["command"] or "").strip()
    obj.url = (merged["url"] or "").strip()
    obj.args_json = args_json
    obj.env_json = env_json
    if "enabled" in data:
        obj.enabled = bool(data["enabled"])
    if "remark" in data:
        obj.remark = (data.get("remark") or "").strip()
    obj.updated_by = request.user
    obj.save()
    return Response(_mcp_server_row(obj))


def _check_mcp_payload(transport, data):
    """校验"这个传输方式该填的字段填了没"，并校验两段 JSON 的形状。

    为什么在这里卡：stdio 没有 command、sse 没有 url，这两种行**看起来配好了、
    实际起不来**，而失败发生在未来的某个调用时刻 —— 那时候没人会想到是配置问题。
    宁可保存时就拒绝，并说清缺什么。
    """
    if transport not in McpTransport.values:
        return '传输方式无效', '', ''
    if transport == McpTransport.STDIO and not (data.get("command") or "").strip():
        return "stdio 方式必须填启动命令（例如 npx / python）", "", ""
    if transport in (McpTransport.SSE, McpTransport.HTTP) and not (data.get("url") or "").strip():
        return f"{transport} 方式必须填服务地址", "", ""

    args_raw = (data.get("args_json") or "[]").strip() or "[]"
    try:
        args = _json.loads(args_raw)
    except Exception:
        return "启动参数必须是合法 JSON（数组），例如 [\"-y\",\"some-server\"]", "", ""
    if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
        return "启动参数必须是 JSON 数组", "", ""

    env_raw = (data.get("env_json") or "{}").strip() or "{}"
    try:
        env = _json.loads(env_raw)
    except Exception:
        return "环境变量必须是合法 JSON（对象），例如 {\"TOKEN\":\"abc\"}", "", ""
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        return "环境变量必须是 JSON 对象", "", ""

    # 存回**规范化后的文本**（缩进两格、中文不转义），这样界面上看到的就是人能读的
    return "", _json.dumps(args, ensure_ascii=False, indent=2), _json.dumps(env, ensure_ascii=False, indent=2)


# ==================== 对外 MCP 服务（2026-10-22）====================
# 方向与上面的 ai-providers / mcp-servers 相反：
#   上面是"我们去连别人"，这里是"别人来连我们"。
from .mcp_server import TOOLS as _MCP_TOOLS
from .mcp_server import visible_tools as _visible_tools
from .models import McpExposure

import secrets as _secrets


def _exposure_row(cfg, request=None):
    """对外 MCP 配置的出参。

    `endpoint_url` 由 request 拼绝对地址，**不落库** ——
    落库的地址一换域名/换端口就全错，而界面上看起来完全正常。
    """
    endpoint = ""
    if request is not None:
        endpoint = request.build_absolute_uri("/mcp/")
    vis = _visible_tools(cfg)
    return {
        "enabled": cfg.enabled,
        "readonly": cfg.readonly,
        "has_token": bool(cfg.auth_token),
        "token_masked": _mask_key(cfg.auth_token),
        "allowed_tools": cfg.allowed_tools or "[]",
        "rate_limit_per_min": cfg.rate_limit_per_min,
        "remark": cfg.remark,
        "endpoint_url": endpoint,
        # 两个清单一起给，前端才能画"可给/已给"的对照：
        #   all_tools 是系统里存在的全部工具（含写工具）
        #   active_tools 是**当前配置下真正会暴露**的（已按只读与允许清单过滤）
        "all_tools": [{"name": t["name"], "title": t.get("title", ""),
                       "readonly": t["readonly"]} for t in _MCP_TOOLS],
        "active_tools": [t["name"] for t in vis],
        "updated_at": _local(cfg.updated_at),
    }


@api_view(["GET", "PATCH"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def mcp_exposure(request):
    """读 / 改对外 MCP 配置。**令牌只能通过 rotate 生成，不能在这里设置或读回。**"""
    cfg = McpExposure.load()

    if request.method == "GET":
        return Response(_exposure_row(cfg, request))

    data = request.data or {}
    if "enabled" in data:
        cfg.enabled = bool(data["enabled"])
    if "readonly" in data:
        cfg.readonly = bool(data["readonly"])
    if "rate_limit_per_min" in data:
        try:
            val = int(data["rate_limit_per_min"])
        except Exception:
            return _bad("每分钟调用上限必须是整数")
        if val < 0 or val > 100000:
            return _bad("每分钟调用上限需在 0~100000 之间（0 表示不限）")
        cfg.rate_limit_per_min = val
    if "remark" in data:
        cfg.remark = (data.get("remark") or "").strip()

    if "allowed_tools" in data:
        raw = data.get("allowed_tools")
        if isinstance(raw, list):
            raw = _json.dumps(raw, ensure_ascii=False)
        raw = (raw or "[]").strip() or "[]"
        try:
            parsed = _json.loads(raw)
        except Exception:
            return _bad("允许的工具必须是合法 JSON 数组，例如 [\"work_order_list\"]")
        if not isinstance(parsed, list):
            return _bad("允许的工具必须是 JSON 数组")
        known = {t["name"] for t in _MCP_TOOLS}
        unknown = [x for x in parsed if x not in known]
        if unknown:
            # 明确点出"哪个名字不对" —— 否则界面上只是"保存失败"
            return _bad("以下工具不存在：" + "、".join(map(str, unknown)))
        cfg.allowed_tools = _json.dumps(parsed, ensure_ascii=False)

    cfg.updated_by = request.user
    cfg.save()
    return Response(_exposure_row(cfg, request))


@api_view(["POST"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def mcp_exposure_rotate(request):
    """生成新令牌，**明文只在这一次响应里出现**。

    为什么允许一次性显示：令牌要贴进客户端配置，人得能看到一次。
    但之后任何接口都只回掩码 —— 想再要就重新生成（旧令牌立刻失效）。
    """
    cfg = McpExposure.load()
    token = _secrets.token_urlsafe(32)
    cfg.auth_token = token
    cfg.updated_by = request.user
    cfg.save(update_fields=["auth_token", "updated_by", "updated_at"])
    row = _exposure_row(cfg, request)
    row["token_plain_once"] = token
    row["notice"] = "令牌只显示这一次，请立刻复制到客户端配置；关闭后只能重新生成。"
    return Response(row)


@api_view(["POST"])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def mcp_exposure_clear_token(request):
    """清空令牌（等于让所有客户端立刻断开）。比"删掉整条配置"更常用。"""
    cfg = McpExposure.load()
    cfg.auth_token = ""
    cfg.updated_by = request.user
    cfg.save(update_fields=["auth_token", "updated_by", "updated_at"])
    return Response(_exposure_row(cfg, request))
