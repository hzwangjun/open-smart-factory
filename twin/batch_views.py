"""Preview-first bulk binding; no fuzzy guesses and no cross-version copies."""
import hashlib
import json
from django.core import signing
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from .models import TwinAssetVersion, TwinComponentBinding
from .runtime_views import PERMS, assets_in_scope
from .component_views import validate_binding
from .component_sources import objects, reference, source_fields


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def detail_options(request):
    q=request.query_params.get('q','').strip()[:128]
    rows=TwinAssetVersion.objects.filter(asset__in=assets_in_scope(),asset__is_active=True,status='published',
        import_confirmed=True,jobs__status='succeeded').filter(Q(asset__name__icontains=q)|Q(asset__code__icontains=q)).select_related('asset').distinct().order_by('-id')
    items=list(rows[:100])
    selected=request.query_params.get('selected','')
    if selected.isdigit() and not any(v.pk==int(selected) for v in items):
        extra=TwinAssetVersion.objects.filter(pk=int(selected),asset__in=assets_in_scope(),asset__is_active=True,status='published',import_confirmed=True,jobs__status='succeeded').select_related('asset').first()
        if extra:items.insert(0,extra)
    return Response({'items':[{'id':v.pk,'name':v.asset.name+' · '+v.version_no} for v in items],'total':rows.count()})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def options(request):
    kind=request.query_params.get('kind','machine')
    query=objects(kind)
    q=request.query_params.get('q','').strip()[:128]
    if q:
        query=query.filter(Q(code__icontains=q) | Q(**{('warehouse__name__icontains' if kind=='location' else 'name__icontains'):q}))
    total=query.count()
    return Response({'items':[reference(o,kind) for o in query.order_by('code','id')[:100]],'total':total,'fields':source_fields(kind)})


def identity(binding):
    return {'device_code':binding.device.code if binding and binding.device_id else '',
            'navigation':binding.navigation if binding else {},'detail_version_id':binding.detail_version_id if binding else None,
            'business':reference(binding.machine,'machine') if binding and binding.machine_id else reference(binding.location,'location') if binding and binding.location_id else reference(binding.equipment,'equipment') if binding and binding.equipment_id else None}


def profile(binding):
    return {key:getattr(binding,key) if binding else default for key,default in [('properties',{}),('behaviors',[]),('mappings',{})]}


@never_cache
@api_view(['POST'])
@permission_classes(PERMS)
def batch_bind(request,pk):
    data=request.data
    if not isinstance(data,dict):raise ValidationError('参数必须为对象')
    ids=data.get('component_ids')
    if not isinstance(ids,list) or not 1<=len(ids)<=500 or any(type(v) is not int for v in ids) or len(set(ids))!=len(ids):
        raise ValidationError('每次请选择1至500个不同组件')
    if type(data.get('overwrite',False)) is not bool or type(data.get('preview',True)) is not bool:
        raise ValidationError('preview/overwrite应为布尔值')
    operation=data.get('operation')
    if operation not in ('copy','match'):raise ValidationError('请选择复制配置或按编码匹配')
    with transaction.atomic():
        version=get_object_or_404(TwinAssetVersion.objects.select_for_update(),pk=pk,asset__in=assets_in_scope(),import_confirmed=True)
        components=list(version.components.filter(pk__in=ids).order_by('id'))
        if len(components)!=len(ids):raise ValidationError('选择中包含其他版本或不存在的组件')
        source=None
        if data.get('source_component_id') is not None:
            if type(data['source_component_id']) is not int:raise ValidationError('模板组件ID应为整数')
            source=get_object_or_404(version.components,pk=data['source_component_id'])
        if operation=='copy' and not source:raise ValidationError('请先配置并选择一个模板组件')
        bindings={b.component_id:b for b in TwinComponentBinding.objects.filter(component__asset_version=version).select_related('device','machine','equipment','location__warehouse')}
        template=bindings.get(source.id) if source else None
        if source and (template is None or not any((template.mappings,template.properties,template.behaviors))):raise ValidationError('模板组件尚未保存数据或展示配置')
        kind=data.get('kind','machine')
        field=data.get('match_field','name')
        prefix=data.get('prefix','')
        if field not in ('name','comp_id') or not isinstance(prefix,str) or len(prefix)>128:raise ValidationError('匹配字段或前缀无效')
        codes={}
        if operation=='match':
            candidates=objects(kind).filter(code__in=[getattr(c,field).removeprefix(prefix) for c in components])
            for obj in candidates:
                codes.setdefault(obj.code,[]).append(obj)
        rows=[];updates=[];fingerprints=[]
        for c in components:
            old=bindings.get(c.pk)
            row={'id':c.pk,'name':c.name,'path':c.path,'status':'skip','reason':'已有配置，保留'}
            if source and c.pk==source.pk:
                row['reason']='模板组件，保留'
            elif old and any((old.device_id,old.machine_id,old.location_id,old.equipment_id,old.properties,old.behaviors,old.mappings)) and not data.get('overwrite',False):
                pass
            else:
                config={**identity(old),**profile(template if source else old)}
                if operation=='match':
                    matches=codes.get(getattr(c,field).removeprefix(prefix),[])
                    if len(matches)!=1:
                        row['reason']='编码重复，请单独选择对象' if matches else '未找到完全相同的编码'
                        rows.append(row);continue
                    obj=matches[0]
                    if kind=='device':config['device_code']=obj.code
                    else:config['business']=reference(obj,kind)
                    if not source and not config['mappings']:
                        config['mappings']=({p.identifier:p.identifier for p in obj.thing_model.leaf_properties()[:100]} if kind=='device' else
                            {p['identifier'].removeprefix('business.'):p['identifier'] for p in source_fields(kind)})
                    row['target']=reference(obj,kind)
                try:
                    validated=validate_binding(config,c)
                except Exception as error:
                    # Validation errors become actionable per-component rows; unexpected errors still fail.
                    from rest_framework.exceptions import APIException
                    from django.http import Http404
                    if not isinstance(error,(APIException,Http404)):raise
                    row.update(status='error',reason=str(getattr(error,'detail',error)))
                else:
                    row.update(status='ready',reason='将复制属性、映射与行为；保留目标关联对象' if operation=='copy' else '编码完全匹配')
                    updates.append((c,validated))
                    fingerprints.append({'id':c.pk,'config':config,'previous':{**identity(old),**profile(old)} if old else None})
            rows.append(row)
        digest=hashlib.sha256(json.dumps({'user':request.user.pk,'version':pk,'rows':rows,'updates':fingerprints},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        if not data.get('preview',True):
            try: expected=signing.loads(data.get('plan_token',''),salt='twin-batch',max_age=600)
            except signing.BadSignature:raise ValidationError('请先预览匹配结果，预览有效期10分钟')
            if expected!=digest:raise ValidationError('配置或业务数据已变化，请重新预览后确认')
            if any(r['status']=='error' for r in rows):raise ValidationError('请先解决预览中的错误')
            for c,config in updates:
                binding,created=TwinComponentBinding.objects.update_or_create(component=c,defaults={**config,'updated_by':request.user})
                if created:
                    binding.created_by=request.user;binding.save(update_fields=['created_by'])
        return Response({'items':rows,'ready':len(updates),'applied':len(updates) if not data.get('preview',True) else 0,
                         'plan_token':signing.dumps(digest,salt='twin-batch')})
