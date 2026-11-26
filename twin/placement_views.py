import math
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view,permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from django.views.decorators.cache import never_cache
from openplatform.views import scoped_devices
from .models import TwinAssetVersion,TwinSceneComposition,TwinDevicePlacement
from .runtime_views import PERMS,assets_in_scope,validate_profile


def version_in_scope(pk):
    return get_object_or_404(TwinAssetVersion,pk=pk,asset__in=assets_in_scope(),asset__is_active=True,import_confirmed=True)


def row(p):
    return {'id':str(p.pk),'instance_key':str(p.pk),'parent_component_id':p.parent_component_id,'device_id':p.device_id,
        'model_version_id':p.model_version_id,'name':p.name,'appearance':p.appearance,'transform':p.transform,'properties':p.properties,
        'mappings':p.mappings,'behaviors':p.behaviors}


def hydrate(items):
    # Both the base model and every added device/model remain subject to scope.
    device_ids={i['device_id'] for i in items};model_ids={i['model_version_id'] for i in items if i.get('model_version_id')}
    devices={d.pk:d for d in scoped_devices().filter(pk__in=device_ids,is_active=True)}
    versions={v.pk:v for v in TwinAssetVersion.objects.filter(pk__in=model_ids,asset__in=assets_in_scope(),asset__is_active=True,status='published',import_confirmed=True).prefetch_related('jobs')}
    result=[]
    for item in items:
        d=devices.get(item['device_id']);v=versions.get(item.get('model_version_id'))
        if not d or (item.get('model_version_id') and not v):continue
        job=max((j for j in v.jobs.all() if j.status=='succeeded'),key=lambda j:j.pk,default=None) if v else None
        if v and not job:continue
        result.append({**item,'device_code':d.code,'device_name':d.name,'render_url':f'/api/v1/twin/versions/{v.pk}/render/' if v else '',
            'source_format':job.params.get('report',{}).get('source_format','') if job else ''})
    return result


def published_layout(version):
    composition=TwinSceneComposition.objects.filter(version=version).first()
    return {'placements':hydrate(composition.published_items) if composition else [],'layout_revision':composition.published_revision if composition else 0}


def draft(composition):
    items=list(composition.placements.filter(is_deleted=False).select_related('device','model_version'))
    return {'revision':composition.revision,'published_revision':composition.published_revision,
        'items':hydrate([row(p) for p in items])}


def locked_composition(version,data,user):
    composition,_=TwinSceneComposition.objects.get_or_create(version=version,defaults={'created_by':user})
    composition=TwinSceneComposition.objects.select_for_update().get(pk=composition.pk)
    if type(data.get('revision')) is not int or data['revision']!=composition.revision:raise ValidationError('布局已被其他操作修改，请刷新后重试')
    return composition


def validate_placement(version,data,instance=None):
    allowed={'revision','device_id','model_version_id','parent_component_id','name','appearance','transform','properties','mappings','behaviors'}
    if set(data)-allowed:raise ValidationError('包含不支持的设备布局参数')
    def value(k,default=None):return data.get(k,getattr(instance,k,default))
    if type(value('device_id')) is not int:raise ValidationError('设备ID应为整数')
    device=get_object_or_404(scoped_devices(),pk=value('device_id'),is_active=True)
    name=value('name',device.name)
    appearance=value('appearance','box')
    if appearance not in ('box','bag_machine','cnc','laminator','conveyor','sensor','rack'):raise ValidationError('默认设备外观无效')
    if not isinstance(name,str) or not name.strip() or len(name)>128:raise ValidationError('设备显示名称为1至128字')
    parent_id=value('parent_component_id');parent=None
    if parent_id is not None:
        if type(parent_id) is not int:raise ValidationError('父组件ID应为整数')
        parent=get_object_or_404(version.components,pk=parent_id)
    model_id=value('model_version_id');model=None
    if model_id is not None:
        if type(model_id) is not int:raise ValidationError('模型版本ID应为整数')
        if model_id==version.pk:raise ValidationError('设备外观不能引用当前整体场景自身')
        model=get_object_or_404(TwinAssetVersion,pk=model_id,status='published',import_confirmed=True,asset__is_active=True,asset__in=assets_in_scope())
        if not model.jobs.filter(status='succeeded').exists():raise ValidationError('设备模型尚未完成转换')
    transform=value('transform',{'position':[0,0,0],'rotation':[0,0,0],'scale':[1,1,1]})
    if not isinstance(transform,dict) or set(transform)!= {'position','rotation','scale'}:raise ValidationError('请配置位置、旋转及缩放三组XYZ值')
    for key,values in transform.items():
        if not isinstance(values,list) or len(values)!=3 or any(type(v) not in (int,float) or not math.isfinite(v) for v in values):raise ValidationError('位置、旋转及缩放须为3个有限数字')
        low,high=(.001,1000) if key=='scale' else (-36000,36000) if key=='rotation' else (-100000,100000)
        if any(not low<=v<=high for v in values):raise ValidationError('布局参数超出允许范围')
    properties,behaviors=validate_profile({'properties':value('properties',{}),'behaviors':value('behaviors',[])})
    available=set(device.thing_model.leaf_properties().values_list('identifier',flat=True))
    mappings=value('mappings',{key:key for key in sorted(available)[:100]})
    if not isinstance(mappings,dict) or len(mappings)>100 or any(not isinstance(k,str) or not k.strip() or len(k)>64 or not isinstance(v,str) or v not in available for k,v in mappings.items()):raise ValidationError('设备映射必须引用该设备物模型内的属性')
    return dict(device=device,parent_component=parent,model_version=model,name=name.strip(),appearance=appearance,transform=transform,properties=properties,behaviors=behaviors,mappings=mappings)


@never_cache
@api_view(['GET','POST'])
@permission_classes(PERMS)
def placements(request,pk):
    version=version_in_scope(pk)
    if request.method=='GET':
        composition=TwinSceneComposition.objects.filter(version=version).first()
        return Response(draft(composition) if composition else {'revision':0,'published_revision':0,'items':[]})
    with transaction.atomic():
        composition=locked_composition(version,request.data,request.user)
        if composition.placements.filter(is_deleted=False).count()>=500:raise ValidationError('单个布局最多添加500个设备实例')
        config=validate_placement(version,request.data)
        TwinDevicePlacement.objects.create(composition=composition,**config,created_by=request.user,updated_by=request.user)
        composition.revision+=1;composition.updated_by=request.user;composition.save()
    return Response(draft(composition),status=201)


@never_cache
@api_view(['PATCH','DELETE'])
@permission_classes(PERMS)
def placement_detail(request,pk,placement_id):
    version=version_in_scope(pk)
    with transaction.atomic():
        composition=locked_composition(version,request.data,request.user)
        item=get_object_or_404(TwinDevicePlacement,pk=placement_id,composition=composition,is_deleted=False,device__in=scoped_devices())
        if request.method=='DELETE':item.is_deleted=True
        else:
            config=validate_placement(version,request.data,item)
            for k,v in config.items():setattr(item,k,v)
        item.updated_by=request.user;item.save()
        composition.revision+=1;composition.updated_by=request.user;composition.save()
    return Response(draft(composition))


@never_cache
@api_view(['POST'])
@permission_classes(PERMS)
def publish_layout(request,pk):
    if not IsAdminUser().has_permission(request,None):
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('布局发布仅限管理员')
    version=version_in_scope(pk)
    if version.status!='published':raise ValidationError('请先审核发布基础模型版本')
    with transaction.atomic():
        composition=locked_composition(version,request.data,request.user)
        items=list(composition.placements.filter(is_deleted=False).select_related('model_version'))
        payload=[];faces=version.triangle_count
        for p in items:
            config=validate_placement(version,{'device_id':p.device_id,'model_version_id':p.model_version_id,'parent_component_id':p.parent_component_id,
                'name':p.name,'appearance':p.appearance,'transform':p.transform,'properties':p.properties,'mappings':p.mappings,'behaviors':p.behaviors})
            faces+=p.model_version.triangle_count if p.model_version_id else 256
            payload.append(row(p))
        if faces>500000:raise ValidationError('整体布局超过50万三角形展示预算，请简化底图或设备外观')
        composition.published_items=payload;composition.published_revision=composition.revision
        composition.published_at=timezone.now();composition.published_by=request.user;composition.save()
    return Response(draft(composition))


def placement_states(version,layout):
    from openplatform.models import DataPoint
    devices={d.pk:d for d in scoped_devices().filter(pk__in=[p['device_id'] for p in layout['placements']]).select_related('thing_model').prefetch_related('thing_model__properties')}
    points={}
    for p in DataPoint.objects.filter(device_id__in=devices):points.setdefault(p.device_id,{})[p.identifier]=p
    states=[]
    for item in layout['placements']:
        device=devices.get(item['device_id'])
        if not device:continue
        values={}
        props={p.identifier:p for p in device.thing_model.leaf_properties()}
        for target,source in item['mappings'].items():
            point=points.get(device.pk,{}).get(source);prop=props.get(source)
            if not prop:continue
            val=(point.num_value if point.num_value is not None else point.value) if point else None
            if point and prop.data_type=='bool':val=point.value=='true'
            values[target]={'value':val,'collected_at':point.collected_at.isoformat() if point else None,
                'stale':not point or (timezone.now()-point.collected_at).total_seconds()>120,'unit':prop.unit,'data_type':prop.data_type,'source_id':point.source_id if point else None}
        states.append({'id':'placement:'+item['id'],'instance_key':item['id'],'name':item['name'],'node_index':None,'parent_id':item['parent_component_id'],
            'navigation':{'role':'device','label':item['name']},'detail_version_id':item['model_version_id'],'device_code':device.code,
            'properties':item['properties'],'behaviors':item['behaviors'],'mappings':item['mappings'],'values':values,'business':None})
    return states
