import hashlib
import json
import math
from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError
from .models import DataPoint, Device, TelemetryMessage, TelemetrySample


def digest_payload(data):
    try:
        return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        raise ValidationError('数据必须是合法 JSON，禁止 NaN/Infinity')


def coerce(prop, value):
    if prop.data_type in ('int', 'float'):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValidationError(f'{prop.identifier} 必须为有限数字')
        if prop.data_type == 'int' and value != int(value):
            raise ValidationError(f'{prop.identifier} 必须为整数')
        value = value * prop.scale
        if not math.isfinite(value):
            raise ValidationError('缩放后的数值无效')
        if prop.min_value is not None and value < prop.min_value or prop.max_value is not None and value > prop.max_value:
            raise ValidationError(f'{prop.identifier} 超出物模型范围')
        return str(value), float(value)
    if prop.data_type == 'bool':
        if not isinstance(value, bool):
            raise ValidationError(f'{prop.identifier} 必须为 true/false')
        return 'true' if value else 'false', None
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        raise ValidationError(f'{prop.identifier} 值类型不正确')
    if prop.data_type == 'enum' and prop.enum_values is not None:
        if str(value) not in prop.enum_values and value not in (prop.enum_values if isinstance(prop.enum_values, list) else []):
            raise ValidationError(f'{prop.identifier} 不在枚举值内')
    value = str(value)
    if len(value) > 256:
        raise ValidationError('属性值最长256字')
    return value, None


def _record_position(device, source, props, frame, when):
    """Use one synchronized measurement, never the latest values of separate axes."""
    if not device.equipment_id or 'position_x' not in frame:
        return
    age = timezone.now() - when
    if age < timedelta(0) or age >= timedelta(days=7):
        return
    axes = ['position_x', 'position_y']
    if 'position_z' in props:
        axes.append('position_z')
    xyz = []
    for key in axes:
        if key not in frame:
            return
        value = frame[key][1]
        scale = {'m': 1, '米': 1, 'mm': .001, '毫米': .001}.get(props[key].unit.strip().lower())
        if scale is None or value is None or not math.isfinite(value) or abs(value * scale) > 10000:
            return
        xyz.append(value * scale)
    if not device.equipment.is_active:
        return
    simulated = any(code.upper().startswith(('SIM-', 'DEMO-'))
                    for code in (device.code, getattr(source, 'code', '')))
    from wcs.positions import put
    put(device.equipment.code, *xyz, source='sim' if simulated else 'iot', ts=when.timestamp())


def ingest(device, data, source=None):
    if not isinstance(data, dict):
        raise ValidationError('上报内容必须是对象')
    message_id = data.get('message_id')
    if not isinstance(message_id, str) or not message_id.strip() or len(message_id) > 128:
        raise ValidationError('message_id 必填，最长128字，用于幂等去重')
    values = data.get('values')
    if not isinstance(values, dict) or not 1 <= len(values) <= 100:
        raise ValidationError('values 必须包含1~100个物模型属性')
    when = data.get('collected_at')
    try:
        when = parse_datetime(when) if isinstance(when, str) else None
    except ValueError:
        when = None
    if when is None or timezone.is_naive(when):
        raise ValidationError('collected_at 必须为带时区的 ISO8601 时间')
    if when > timezone.now() + timedelta(minutes=5):
        raise ValidationError('采集时间不能超过当前时间5分钟')
    if when < timezone.now() - timedelta(days=30):
        raise ValidationError('仅接受最近30天的采样')
    props = {p.identifier: p for p in device.thing_model.leaf_properties()}
    unknown = set(values) - set(props)
    if unknown:
        raise ValidationError('未定义的物模型属性：' + '、'.join(sorted(unknown)))
    normalized = {key: coerce(props[key], val) for key, val in values.items()}
    sha = digest_payload(data)
    with transaction.atomic():
        device = Device.objects.select_for_update().get(pk=device.pk)
        from .models import IotSource
        from django.db.models import Q
        if not device.is_active or not device.thing_model.is_active:raise ValidationError('设备或物模型未启用')
        owners=IotSource.objects.filter(enabled=True).filter(Q(device=device)|Q(pk=device.external_source_id))
        conflicts=set()
        for owner in owners:
            if not source or owner.pk!=source.pk:conflicts.update(set(owner.mappings)&set(values))
        if conflicts:raise ValidationError('属性已有指定采集来源，拒绝其他来源覆盖：'+'、'.join(sorted(conflicts)))
        if source and (not source.enabled or not (source.device_id==device.pk or device.external_source_id==source.pk) or set(values)-set(source.mappings)):
            raise ValidationError('采集源与设备或属性映射不一致')
        existing = TelemetryMessage.objects.filter(device=device, message_id=message_id).first()
        if existing:
            if existing.payload_hash != sha:
                raise ValidationError('message_id 已使用且内容不同')
            return {'accepted': True, 'duplicate': True, 'message_id': message_id, 'updated': 0}
        message = TelemetryMessage.objects.create(device=device, source=source, message_id=message_id, collected_at=when, payload_hash=sha)
        updated = 0
        for key, (value, num) in normalized.items():
            TelemetrySample.objects.create(message=message, identifier=key, value=value, num_value=num)
            point = DataPoint.objects.filter(device=device, identifier=key).first()
            if not point or point.collected_at < when:
                DataPoint.objects.update_or_create(device=device, identifier=key,
                    defaults={'value': value, 'num_value': num, 'collected_at': when, 'source':source})
                updated += 1
        _record_position(device, source, props, normalized, when)
        if updated and (timezone.now()-when).total_seconds()<=120:
            device.last_seen_at = timezone.now()
            device.status = 'online'
            device.save(update_fields=['status', 'last_seen_at', 'updated_at'])
    return {'accepted': True, 'duplicate': False, 'message_id': message_id, 'updated': updated}
