"""孪生配置：图元（机台）↔ IoT 数据点的绑定（M3）。

## 为什么用一张表，而不是塞进某个 JSON 字段

一开始按"尽量少建表"的直觉想过存 `TwinSceneDraft.document['bindings']`，
但那条路有个硬伤：**"一台机台只能绑一个点位"这条唯一性，JSON 表达不了**。
只能靠写入时先查再插，而两个并发请求各查各的都看不到对方 ——
本项目在 RACI"恰好一个 A"上踩过完全一样的坑，最后的解法就是
加一条数据库约束，而不是把判据留在服务层。

用户拍板："如果新建表更快就新建，历史表最后统一清理"。
这张表不是"垃圾表"：绑定是**配置实体**，有清晰的读写/校验/删除语义。

## 为什么 point 存字符串，不存 `DataPoint` 外键

`openplatform.DataPoint` 是**时序表**（每次采集插一行）。绑定如果指向具体某一行，
下一次采集后这个绑定就"指向了旧数据"。绑的应该是 **(device, identifier)** 这个
稳定身份，取值时再查该设备该点位的最新一条。

## 为什么 PUT 是"整体覆盖"

一次保存就是当前全部绑定。增量语义会让前端维护中间态，
而"某台机台绑了一半"没有意义 —— 界面不知道该显示什么。
"""

from django.db import transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites


@api_view(['GET', 'PUT', 'DELETE'])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def machine_point(request, machine_id):
    """Read or change one visible machine binding without replacing other bindings."""
    from django.shortcuts import get_object_or_404
    from common.scope import scoped
    from mdm.models import Machine
    from openplatform.models import DataPoint
    from openplatform.views import scoped_devices
    from twin.models import TwinPointBinding
    machine = get_object_or_404(scoped(Machine, 'workshop'), pk=machine_id)
    devices = scoped_devices()
    existing = TwinPointBinding.objects.filter(machine=machine).first()
    if request.method != 'GET' and existing and not devices.filter(pk=existing.device_id).exists():
        return Response({'detail':'当前绑定的数据源不可见，不能修改'}, status=403)
    if request.method == 'DELETE':
        TwinPointBinding.objects.filter(machine=machine, device__in=devices).delete()
    elif request.method == 'PUT':
        raw_device = request.data.get('device')
        if type(raw_device) is not int or raw_device <= 0:
            return Response({'detail':'请选择数据源设备'}, status=400)
        device = get_object_or_404(devices, pk=raw_device)
        point = str(request.data.get('point') or '').strip()
        prop = str(request.data.get('prop') or (existing.prop if existing else 'value'))
        if not point or not DataPoint.objects.filter(device=device, identifier=point).exists():
            return Response({'detail':'请选择该设备已有的点位'}, status=400)
        if prop not in PROPS:
            return Response({'detail':'请选择有效的展示属性'}, status=400)
        TwinPointBinding.objects.update_or_create(machine=machine, defaults={'device':device,'point':point,'prop':prop,'updated_by':request.user}, create_defaults={'device':device,'point':point,'prop':prop,'created_by':request.user,'updated_by':request.user})
    row = TwinPointBinding.objects.filter(machine=machine, device__in=devices).first()
    selected = request.query_params.get('device_id') or (row.device_id if row else None)
    points = []
    if selected:
        device = get_object_or_404(devices, pk=selected)
        points = list(DataPoint.objects.filter(device=device).order_by('identifier').values_list('identifier', flat=True))
    return Response({'binding': {'device':row.device_id,'point':row.point,'prop':row.prop} if row else None,
                     'devices':list(devices.order_by('code').values('id','code','name')[:500]), 'points':points, 'props':PROPS})

# 允许驱动哪些显示属性。白名单而不是自由字符串：
# 前端按属性名取值，拼错不会报错，只会"绑了但没反应"。
PROPS = {
    "value": "文本值",
    "num_value": "数值",
    "status": "状态（在线/离线）",
}


def _payload():
    """当前全部绑定（响应形状，GET 与 PUT 共用一份）。"""
    from twin.models import TwinPointBinding

    rows = TwinPointBinding.objects.all().values(
        "machine_id", "device_id", "point", "prop")
    return {
        str(r["machine_id"]): {"device": r["device_id"],
                               "point": r["point"], "prop": r["prop"]}
        for r in rows
    }


@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def config(request):
    """GET 读全部绑定；PUT 整体覆盖。

    PUT body::

        {"bindings": {"<machine_id>": {"device": 3, "point": "temperature",
                                        "prop": "num_value"}}}

    校验（全部通过才写）：机台存在、设备存在、点位在该设备上真实存在、属性在白名单内。
    **点位拼错必须报错** —— 否则表现是"绑好了但永远不更新"，这类问题最难查。
    """
    if request.method == "PUT":
        payload = request.data or {}
        raw = payload.get("bindings")
        if not isinstance(raw, dict):
            return Response({"detail": "bindings 必须是对象"}, status=400)

        from mdm.models import Machine
        from openplatform.models import DataPoint, Device
        from twin.models import TwinPointBinding

        cleaned = {}
        errors = []
        for key, item in raw.items():
            try:
                mid = int(key)
            except (TypeError, ValueError):
                errors.append(f"机台 id 必须是数字：{key!r}")
                continue
            if not isinstance(item, dict):
                errors.append(f"机台 {mid}：绑定内容必须是对象")
                continue
            if not Machine.objects.filter(pk=mid).exists():
                errors.append(f"机台不存在：{mid}")
                continue
            try:
                did = int(item.get("device"))
            except (TypeError, ValueError):
                errors.append(f"机台 {mid}：device 必须是数字")
                continue
            device = Device.objects.filter(pk=did).first()
            if device is None:
                errors.append(f"机台 {mid}：设备不存在：{did}")
                continue
            point = str(item.get("point") or "").strip()
            if not point:
                errors.append(f"机台 {mid}：必须选一个点位")
                continue
            if not DataPoint.objects.filter(device=device,
                                            identifier=point).exists():
                errors.append(
                    f"机台 {mid}：设备 {device.code} 上没有点位 {point!r}")
                continue
            prop = str(item.get("prop") or "value").strip()
            if prop not in PROPS:
                errors.append(f"机台 {mid}：属性只能是 {'/'.join(PROPS)}")
                continue
            cleaned[mid] = {"device": did, "point": point, "prop": prop}

        if errors:
            return Response({"detail": errors[0], "errors": errors}, status=400)

        # 整体覆盖：删掉不在新集合里的，其余 update_or_create。
        # 不用"全删再全建"——那会把 created_at/created_by 一起重置，
        # 以后想查"这条绑定是什么时候建的"就查不到了。
        with transaction.atomic():
            TwinPointBinding.objects.exclude(
                machine_id__in=list(cleaned.keys())).delete()
            for mid, item in cleaned.items():
                obj, created = TwinPointBinding.objects.update_or_create(
                    machine_id=mid,
                    defaults={"device_id": item["device"],
                              "point": item["point"],
                              "prop": item["prop"]})
                if created and request.user and request.user.pk:
                    obj.created_by = request.user
                    obj.save(update_fields=["created_by"])
                if request.user and request.user.pk:
                    obj.updated_by = request.user
                    obj.save(update_fields=["updated_by"])

    return Response({"bindings": _payload(), "props": PROPS})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def device_points(request):
    """某台设备当前有哪些点位（给绑定下拉用）。

    只读、不分页：一台设备的点位是十几个量级。按 ``identifier`` 排序 ——
    下拉框顺序必须稳定，否则每打开一次选项就换位置。
    """
    from openplatform.models import DataPoint

    raw = request.query_params.get("device")
    try:
        did = int(raw)
    except (TypeError, ValueError):
        return Response({"detail": "device 必须是数字"}, status=400)

    rows = (DataPoint.objects.filter(device_id=did)
            .order_by("identifier")
            .values("identifier", "value", "num_value", "collected_at"))
    out = [{
        "identifier": r["identifier"],
        "value": r["value"],
        "num_value": r["num_value"],
        "collected_at": (r["collected_at"].isoformat()
                         if r["collected_at"] else None),
    } for r in rows]
    return Response({"count": len(out), "data": out})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def device_options(request):
    """可选设备清单（绑定下拉用）。只给 id / code / name，不铺全量字段。"""
    from openplatform.models import Device

    rows = list(Device.objects.order_by("code").values("id", "code", "name")[:500])
    return Response({"count": len(rows), "data": rows})
