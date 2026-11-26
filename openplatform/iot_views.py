from copy import copy
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework import serializers
from rest_framework.decorators import api_view,permission_classes
from rest_framework.permissions import IsAuthenticated,IsAdminUser
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from common.serializers import WhitelistModelSerializer
from common.enums import Workshop
from .models import IotSource,IotCollectJob,Device,ThingModel,NorthboundSystem
from .views import scoped_devices
from .iot_service import validate_source,enqueue,job_row,capabilities

ADMIN=[IsAdminUser,DenyReadonlyRoleWrites]


class SourceSerializer(WhitelistModelSerializer):
    device_code=serializers.CharField(source='device.code',read_only=True)
    class Meta:
        model=IotSource
        fields=['id','code','name','kind','device','device_code','system','thing_model','workshop','config','mappings','enabled','interval_seconds','last_success_at','last_error','next_poll_at']
    WRITABLE_FIELDS={'code','name','kind','device','system','thing_model','workshop','config','mappings','enabled','interval_seconds'}
    def validate(self,attrs):
        instance=copy(self.instance) if self.instance else IotSource()
        for k,v in attrs.items():setattr(instance,k,v)
        if instance.device_id and not scoped_devices().filter(pk=instance.device_id).exists():raise serializers.ValidationError('设备不在可见范围内')
        if instance.system_id and instance.system.business_direction != 'south':
            raise serializers.ValidationError('设备采集只能关联南向系统，请先调整系统分类。')
        validate_source(instance)
        attrs['thing_model']=instance.thing_model
        if self.instance and self.instance.imported_devices.exists() and any(getattr(self.instance,k)!=getattr(instance,k) for k in ('device_id','thing_model_id','workshop')):
            raise serializers.ValidationError('已有同步设备，变更设备归属或物模型请建立新源')
        return attrs


@never_cache
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def metadata(request):
    can_manage=request.user.is_staff and DenyReadonlyRoleWrites().has_permission(type('R',(),{'user':request.user,'method':'POST'})(),None)
    return Response({'can_manage':can_manage,'drivers':capabilities(),
        'devices':list(scoped_devices().order_by('code').values('id','code','name','thing_model_id')[:500]),
        'thing_models':list(ThingModel.objects.filter(is_active=True).values('id','code','name')) if can_manage else [],
        'systems':list(NorthboundSystem.objects.filter(is_active=True, business_direction='south').values('id','code','name')) if can_manage else [],
        'workshops':[{'code':c,'name':n} for c,n in Workshop.choices] if can_manage else []})


@never_cache
@api_view(['GET','POST'])
@permission_classes(ADMIN)
def sources(request):
    if request.method=='GET':return Response({'items':SourceSerializer(IotSource.objects.select_related('device'),many=True).data})
    with transaction.atomic():
        serializer=SourceSerializer(data=request.data);serializer.is_valid(raise_exception=True)
        device=serializer.validated_data.get('device')
        if device:Device.objects.select_for_update().get(pk=device.pk)
        serializer.save(created_by=request.user,updated_by=request.user)
    return Response(serializer.data,status=201)


@never_cache
@api_view(['GET','PATCH'])
@permission_classes(ADMIN)
def source_detail(request,pk):
    with transaction.atomic():
        source=get_object_or_404(IotSource.objects.select_for_update(),pk=pk)
        if request.method=='GET':return Response(SourceSerializer(source).data)
        if source.device_id:Device.objects.select_for_update().get(pk=source.device_id)
        serializer=SourceSerializer(source,data=request.data,partial=True);serializer.is_valid(raise_exception=True)
        serializer.save(updated_by=request.user,next_poll_at=timezone.now())
    return Response(serializer.data)


@never_cache
@api_view(['POST'])
@permission_classes(ADMIN)
def run_source(request,pk):
    source=get_object_or_404(IotSource.objects.select_related('device__thing_model','device__gateway','system','thing_model'),pk=pk)
    job=enqueue(source,request.user,request.data.get('operation','preview'))
    return Response({**job_row(job),'job_url':f'/api/v1/open/iot/jobs/{job.pk}/'},status=202)


@never_cache
@api_view(['GET'])
@permission_classes(ADMIN)
def get_job(request,pk):return Response(job_row(get_object_or_404(IotCollectJob,pk=pk)))


@api_view(['POST'])
@permission_classes(ADMIN)
def simulator_preset(request):
    from .simulation_integration import prepare
    return Response(prepare(request.user,request.data.get('kind','modbus_tcp'),request.data.get('simulator_device_code','')))


@api_view(['GET'])
@permission_classes(ADMIN)
def simulator_catalog(request):
    from .simulation_integration import catalog
    return Response(catalog())


@api_view(['POST'])
@permission_classes(ADMIN)
def device_template(request):
    from .simulation_devices import bag_definition
    from .models import ThingProperty
    kind=request.data.get('template')
    defaults={
        'bag':('制袋机',bag_definition()['properties']),
        'cnc':('CNC加工中心',[{'identifier':'running','name':'运行','data_type':'bool'},{'identifier':'spindle_speed','name':'主轴转速','data_type':'float','unit':'rpm'},{'identifier':'load','name':'负载','data_type':'float','unit':'%'},{'identifier':'alarm','name':'报警码','data_type':'int'}]),
        'laminator':('淋膜机',[{'identifier':'running','name':'运行','data_type':'bool'},{'identifier':'temperature','name':'挤出温度','data_type':'float','unit':'℃'},{'identifier':'line_speed','name':'线速度','data_type':'float','unit':'米/分钟'},{'identifier':'alarm','name':'报警码','data_type':'int'}]),
        'sensor':('传感器',[{'identifier':'temperature','name':'温度','data_type':'float','unit':'℃'},{'identifier':'humidity','name':'湿度','data_type':'float','unit':'%'}])}
    if kind not in defaults:raise ValidationError('默认设备类型无效')
    name,props=defaults[kind]
    with transaction.atomic():
        model,created=ThingModel.objects.get_or_create(code='DEFAULT-'+kind.upper()+'-V1',defaults={'name':name+'默认物模型','category':name,'created_by':request.user,'updated_by':request.user})
        if created:
            for p in props:ThingProperty.objects.create(thing_model=model,identifier=p['identifier'],name=p['name'],data_type=p['data_type'],unit=p.get('unit',''),byte_order='ABCD')
    return Response({'id':model.pk,'name':model.name,'code':model.code})


@never_cache
@api_view(['GET','POST'])
@permission_classes(ADMIN)
def simulator_console(request,resource=''):
    from pathlib import Path
    from django.http import HttpResponse
    from .simulation_integration import simulator_base
    from .http_client import request_json,IntegrationError
    prefix='/api/v1/open/iot/simulator/console/'
    if resource in ('','simulator_ui.js'):
        if request.method!='GET':raise ValidationError('此资源只读')
        filename='simulator_console.html' if not resource else 'simulator_ui.js'
        content=(Path(__file__).parent/filename).read_text(encoding='utf-8')
        content=content.replace('/api/',prefix+'api/').replace('src="/simulator_ui.js"','src="'+prefix+'simulator_ui.js"')
        if resource:
            # Django CSRF protects writes from the embedded console.
            content=content.replace("headers:{'Content-Type':'application/json'}", "headers:{'Content-Type':'application/json','X-CSRFToken':decodeURIComponent(document.cookie.split('; ').find(v=>v.startsWith('csrftoken='))?.slice(10)||'')}")
        response=HttpResponse(content,content_type='text/javascript; charset=utf-8' if resource else 'text/html; charset=utf-8')
        response['X-Frame-Options']='SAMEORIGIN';return response
    if resource not in ('api/definitions','api/devices','api/config','api/control'):raise ValidationError('模拟资源无效')
    if request.method=='POST' and resource not in ('api/definitions','api/control'):raise ValidationError('此资源只读')
    try:
        status,data=request_json(simulator_base()+'/'+resource,method=request.method,payload=request.data if request.method=='POST' else None,timeout=5)
    except IntegrationError:raise ValidationError('模拟器未响应或配置无效，请确认服务已启动、刷新配置后重试') from None
    return Response(data,status=status)
