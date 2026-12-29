"""Scoped, read-only business data shared by both model screens."""
from django.db.models import Prefetch, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from common.scope import scoped, visible_workshops
from mdm.models import Machine
from wms.models import Location, Inventory
from openplatform.views import scoped_devices
from openplatform.models import DataPoint, DataType, Gateway, ThingProperty
from openplatform.quality import fastest_source_subquery, point_payload
from wcs.models import WcsEquipment, heartbeat_state

BUSINESS_FIELDS = {
    'machine': {'status': '运行状态', 'running':'运行中', 'fault':'故障', 'utilization_rate': '利用率 (%)'},
    'location': {'occupied': '有库存', 'locked': '已锁定', 'available': '可入库'},
    'equipment': {'status':'运行状态','fault':'故障','online':'心跳正常','estop':'急停'},
}
NAVIGATION_ROLES = {'site':'厂区','building':'楼栋','floor':'楼层','workshop':'车间','line':'产线 / 工作中心',
    'storage_zone':'库区 / 立库','rack':'货架 / 仓储单元','device':'生产 / 仓储设备','location':'库位',
    'module':'设备模块','part':'部件','custom':'自定义层级'}


def visible_detail_ids(bindings):
    from .runtime_views import assets_in_scope
    from .models import TwinAssetVersion
    ids={b.detail_version_id for b in bindings if b.detail_version_id}
    return set(TwinAssetVersion.objects.filter(pk__in=ids,status='published',import_confirmed=True,
        asset__in=assets_in_scope(),asset__is_active=True).values_list('pk',flat=True)) if ids else set()


def validate_navigation(data,component=None):
    from .models import TwinAssetVersion, TwinComponentBinding
    from .runtime_views import assets_in_scope
    nav=data.get('navigation',{})
    if not isinstance(nav,dict) or set(nav)-{'role','label'}:raise ValidationError('层级配置仅支持类型与显示名称')
    if nav.get('role','') not in ('',*NAVIGATION_ROLES):raise ValidationError('层级类型无效')
    if not isinstance(nav.get('label',''),str) or len(nav.get('label',''))>128:raise ValidationError('层级名称最长128字')
    detail_id=data.get('detail_version_id')
    detail=None
    if detail_id is not None:
        if type(detail_id) is not int:raise ValidationError('精细模型版本ID应为整数')
        detail=TwinAssetVersion.objects.filter(pk=detail_id,status='published',import_confirmed=True,
            asset__in=assets_in_scope(),asset__is_active=True,jobs__status='succeeded').first()
        if not detail:raise ValidationError('精细模型须已转换、导入并发布，且在可见范围内')
        if component:
            pending={detail.pk};seen=set()
            for _ in range(16):
                if component.asset_version_id in pending:raise ValidationError('精细模型关联形成循环，请选择其他模型')
                fresh=pending-seen
                if not fresh:break
                seen.update(fresh)
                if len(seen)>1000:raise ValidationError('精细模型关联范围过大')
                pending=set(TwinComponentBinding.objects.filter(component__asset_version_id__in=fresh,
                    detail_version__isnull=False).values_list('detail_version_id',flat=True))
            else:raise ValidationError('精细模型连续引用最多16层；同一文件内仍可保留完整组件层级')
    return nav,detail


def objects(kind):
    if kind == 'machine':
        return scoped(Machine, 'workshop')
    if kind == 'location':
        return scoped(Location, 'warehouse__workshop').select_related('warehouse')
    if kind == 'device':
        return scoped_devices()
    if kind == 'equipment':
        qs=WcsEquipment.objects.select_related('warehouse')
        shops=visible_workshops()
        if shops is not None:
            shops=list(shops)
            qs=qs.filter(warehouse__workshop__in=shops+['']) if shops else qs.none()
        return qs
    raise ValidationError('请选择 IoT设备、生产设备、WCS设备或WMS库位')


def reference(obj, kind):
    if not obj:
        return None
    return {'kind': kind, 'id': obj.pk, 'code': obj.code,
            'name': str(obj) if kind == 'location' else obj.name,
            'warehouse_id': obj.warehouse_id if kind == 'location' else None}


def source_fields(kind):
    return [{'identifier': 'business.' + key, 'name': label} for key, label in BUSINESS_FIELDS.get(kind, {}).items()]


def resolve_business(data):
    ref = data.get('business')
    if ref is None:
        return None, None, None
    if not isinstance(ref, dict) or ref.get('kind') not in BUSINESS_FIELDS:
        raise ValidationError('业务对象应为生产设备、WCS设备或WMS库位')
    pk = ref.get('id')
    if type(pk) is not int:
        raise ValidationError('业务对象ID应为整数')
    obj = objects(ref['kind']).filter(pk=pk).first()
    if not obj:
        raise ValidationError('业务对象不存在或不在可见范围内')
    return (obj,None,None) if ref['kind']=='machine' else (None,obj,None) if ref['kind']=='location' else (None,None,obj)


class PointContext:
    """One scoped snapshot for model nodes, machine links and placed devices."""

    def __init__(self, device_ids):
        self.now = timezone.now()
        gateways = Gateway.objects.annotate(min_interval=fastest_source_subquery(by_gateway=True))
        devices = (scoped_devices().filter(pk__in=device_ids).select_related(None)
                   .annotate(min_interval=fastest_source_subquery())
                   .prefetch_related(Prefetch('gateway', queryset=gateways)))
        self.devices = {d.pk: d for d in devices}
        model_ids = {d.thing_model_id for d in self.devices.values()}
        props = ThingProperty.objects.filter(thing_model_id__in=model_ids).exclude(data_type=DataType.STRUCT)
        self.props = {(p.thing_model_id, p.identifier): p for p in props}
        points = DataPoint.objects.filter(device_id__in=self.devices).select_related('source')
        self.points = {(p.device_id, p.identifier): p for p in points}

    def read(self, device, source):
        point = self.points.get((device.pk, source))
        result = point_payload(device, point, now=self.now)
        result['source_id'] = point.source_id if point else None
        prop = self.props.get((device.thing_model_id, source))
        if prop:
            result.update(label=prop.name, unit=prop.unit, data_type=prop.data_type)
            if point and prop.data_type == DataType.BOOL:
                result['value'] = point.value == 'true'
        return result


class BusinessContext:
    """Bulk lookup avoids a database query per component on wall screens."""
    def __init__(self, bindings, *, runtime=False):
        machine_ids = {b.machine_id for b in bindings if b.machine_id}
        location_ids = {b.location_id for b in bindings if b.location_id}
        equipment_ids={b.equipment_id for b in bindings if b.equipment_id}
        self.machines = {o.pk: o for o in objects('machine').filter(pk__in=machine_ids)}
        from .models import TwinPointBinding
        point_bindings = list(TwinPointBinding.objects.filter(machine_id__in=self.machines))
        device_ids = {b.device_id for b in bindings if b.device_id}
        device_ids.update(b.device_id for b in point_bindings)
        self.telemetry = PointContext(device_ids)
        self.linked_machines = {}
        self.operations = {}
        if runtime:
            # Only infer device → machine for a read-only screen. Configuration
            # responses must never turn the inferred machine into a saved binding.
            from .factory_operations import machine_operations
            self.linked_machines = {d.pk: d.machine_id for d in self.telemetry.devices.values()
                                    if d.machine_id}
            linked = set(self.linked_machines.values()) - set(self.machines)
            self.machines.update({m.pk: m for m in objects("machine").filter(pk__in=linked)})
            self.operations = machine_operations(self.machines, self.telemetry.now)
        self.iot_values = {}
        for binding in point_bindings:
            device = self.telemetry.devices.get(binding.device_id)
            if device and (device.pk, binding.point) in self.telemetry.points:
                self.iot_values[binding.machine_id] = {
                    'iot.' + binding.point: self.telemetry.read(device, binding.point)}
        self.locations = {o.pk: o for o in objects('location').filter(pk__in=location_ids)}
        self.equipment={o.pk:o for o in objects('equipment').filter(pk__in=equipment_ids)}
        # Occupancy uses the same physical stock rule as WMS, never used/free flags.
        self.occupied = set(scoped(Inventory, 'location__warehouse__workshop').filter(
            location_id__in=self.locations).values('location_id').annotate(total=Sum('quantity')).filter(
                total__gt=0).values_list('location_id', flat=True))
        self.as_of = timezone.now().isoformat()
        self.detail_ids=visible_detail_ids(bindings)

    def point_values(self, binding):
        return self.iot_values.get(binding.machine_id, {}) if binding else {}

    def read(self, binding):
        if binding.equipment_id in self.equipment:
            obj=self.equipment[binding.equipment_id]
            return reference(obj,'equipment'),{'status':obj.status,'fault':obj.status=='fault','online':heartbeat_state(obj)=='ok','estop':obj.status=='estop'}
        machine_id = binding.machine_id
        if not (machine_id or binding.equipment_id or binding.location_id):
            machine_id = self.linked_machines.get(binding.device_id)
        if machine_id in self.machines:
            obj = self.machines[machine_id]
            ref = reference(obj, 'machine')
            if machine_id in self.operations:
                ref['operations'] = self.operations[machine_id]
            return ref, {'status': obj.status, 'running':obj.status=='running', 'fault':obj.status=='fault', 'utilization_rate': obj.utilization_rate}
        if binding.location_id in self.locations:
            obj = self.locations[binding.location_id]
            occupied, locked = obj.pk in self.occupied, obj.status == 'locked'
            return reference(obj, 'location'), {'occupied': occupied, 'locked': locked, 'available': not occupied and not locked}
        return None, {}
