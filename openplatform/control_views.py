from django.shortcuts import get_object_or_404
from django.utils import timezone
from datetime import timedelta
from rest_framework.decorators import api_view,permission_classes
from rest_framework.permissions import IsAuthenticated,IsAdminUser
from rest_framework.exceptions import PermissionDenied,ValidationError
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from .views import scoped_devices
from .models import DeviceControlPolicy,DeviceCommand,IotSource,NorthboundApi
from .device_control import writable,validate_policy,execute,command_row


def can_manage(request):return request.user.is_staff and DenyReadonlyRoleWrites().has_permission(type('R',(),{'user':request.user,'method':'POST'})(),None)


@api_view(['GET','PUT','POST'])
@permission_classes([IsAuthenticated,DenyReadonlyRoleWrites])
def control(request,code):
    device=get_object_or_404(scoped_devices().select_related('thing_model'),code=code)
    manager=can_manage(request)
    if request.method!='GET' and not manager:raise PermissionDenied('设备控制配置及下发仅限管理员')
    # A process crash must never leave an apparently successful instruction.
    if request.method!='GET':DeviceCommand.objects.filter(device=device,status='running',created_at__lt=timezone.now()-timedelta(seconds=60)).update(status='uncertain',result={'message':'执行进程未确认结果，请核对现场；不会自动重试'},finished_at=timezone.now())
    if request.method=='POST':return Response(command_row(execute(device,request.user,request.data)))
    policy=DeviceControlPolicy.objects.filter(device=device).first()
    if request.method=='PUT':
        from django.db import transaction
        with transaction.atomic():
            policy=DeviceControlPolicy.objects.select_for_update().filter(device=device).first() or DeviceControlPolicy(device=device,created_by=request.user)
            if set(request.data)-{'enabled','mode','source_id','api_id','identifiers','api_ack_path','api_ack_value'}:raise ValidationError('控制配置包含未知字段')
            if any(request.data.get(k) is not None and type(request.data[k]) is not int for k in ('source_id','api_id')):raise ValidationError('控制通道ID须为整数')
            policy.enabled=request.data.get('enabled',False);policy.mode=request.data.get('mode','modbus_tcp');policy.identifiers=request.data.get('identifiers',[])
            policy.api_ack_path=request.data.get('api_ack_path','');policy.api_ack_value=request.data.get('api_ack_value',True)
            if not isinstance(policy.api_ack_path,str):raise ValidationError('回执字段须为文本')
            policy.source=get_object_or_404(IotSource,pk=request.data['source_id'],device=device) if request.data.get('source_id') else None
            policy.api=get_object_or_404(NorthboundApi.objects.select_related('system'),pk=request.data['api_id']) if request.data.get('api_id') else None
            validate_policy(policy);policy.updated_by=request.user;policy.save()
    props=list(writable(device).values('identifier','name','data_type','unit','min_value','max_value','enum_values'))
    return Response({'device_code':device.code,'device_name':device.name,'can_manage':manager,'enabled':bool(policy and policy.enabled),
        'policy':{'enabled':policy.enabled,'mode':policy.mode,'source_id':policy.source_id,'api_id':policy.api_id,'identifiers':policy.identifiers,'api_ack_path':policy.api_ack_path,'api_ack_value':policy.api_ack_value} if policy and manager else None,
        'properties':props if manager else [p for p in props if policy and p['identifier'] in policy.identifiers],
        'sources':list(IotSource.objects.filter(device=device,enabled=True,kind='modbus_tcp').values('id','name')) if manager else [],
        'apis':list(NorthboundApi.objects.filter(enabled=True,system__is_active=True,direction='out',method__in=['POST','PUT','PATCH']).values('id','name')) if manager else [],
        'commands':[command_row(c) for c in DeviceCommand.objects.filter(device=device)[:5]] if manager else []})
