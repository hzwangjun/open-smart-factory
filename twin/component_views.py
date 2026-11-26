from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from openplatform.views import scoped_devices
from .models import TwinAssetComponent, TwinComponentBinding, TwinScreenScene
from .runtime_views import PERMS, assets_in_scope, validate_profile, version_row
from .component_sources import BusinessContext, resolve_business, source_fields, validate_navigation, visible_detail_ids


def component_in_scope(pk):
    return get_object_or_404(TwinAssetComponent.objects.select_related('asset_version__asset'),
                            pk=pk,asset_version__asset__in=assets_in_scope())


def state(component,binding=None,points=None,visible_ids=None,business_context=None):
    if binding is None:
        binding=TwinComponentBinding.objects.filter(component=component).select_related('device').first()
    values={}
    permitted = binding and binding.device_id and (binding.device_id in visible_ids if visible_ids is not None else scoped_devices().filter(pk=binding.device_id).exists())
    device=binding.device if permitted else None
    if device:
        points=points if points is not None else {p.identifier:p for p in device.datapoints.all()}
        definitions={p.identifier:p for p in device.thing_model.leaf_properties()}
        for target,source in binding.mappings.items():
            point=points.get(source)
            if point:
                value=point.num_value if point.num_value is not None else point.value
                if source in definitions and definitions[source].data_type=='bool':value=point.value=='true'
                values[target]={'value':value,
                    'source_id':point.source_id,
                    'collected_at':point.collected_at.isoformat(),'stale':(timezone.now()-point.collected_at).total_seconds()>120}
            else:
                values[target]={'value':None,'collected_at':None,'stale':True}
            if source in definitions:
                values[target].update({'unit':definitions[source].unit,'data_type':definitions[source].data_type})
    context=(business_context or BusinessContext([binding])) if binding else None
    business, business_values = context.read(binding) if binding else (None, {})
    if binding and business:
        for key, value in context.point_values(binding).items():
            values.setdefault(key, value)
    if binding:
        for target, source in binding.mappings.items():
            if source.startswith('business.'):
                key=source.removeprefix('business.')
                values[target]={'value':business_values.get(key),'collected_at':(business_context.as_of if business_context else timezone.now().isoformat()) if business else None,'stale':not bool(business)}
    return {'id':component.id,'comp_id':component.comp_id,'name':component.name,'parent_id':component.parent_id,
        'node_index':component.node_index,'path':component.path,
        'device_code':device.code if device else '', 'business':business,
        'navigation':binding.navigation if binding else {},
        'detail_version_id':binding.detail_version_id if binding and binding.detail_version_id in context.detail_ids else None,
        'mappings':{k:v for k,v in binding.mappings.items() if (v.startswith('business.') and business) or (not v.startswith('business.') and device)} if binding else {},
        'properties':binding.properties if binding else {},'behaviors':binding.behaviors if binding else [],
        'values':values,'api_url':f'/api/v1/twin/components/{component.id}/state/'}


@never_cache
@api_view(['GET','PUT','DELETE'])
@permission_classes(PERMS)
def binding_detail(request,pk):
    component=component_in_scope(pk)
    if request.method != 'GET' and not component.asset_version.import_confirmed:
        raise ValidationError('请先确认导入模型，再配置组件数据')
    if request.method=='DELETE':
        TwinComponentBinding.objects.filter(component=component).delete()
        return Response(state(component))
    if request.method=='PUT':
        if not isinstance(request.data,dict):raise ValidationError('配置必须为JSON对象')
        config=validate_binding(request.data,component)
        binding,created=TwinComponentBinding.objects.update_or_create(component=component,defaults={**config,'updated_by':request.user})
        if created:
            binding.created_by=request.user;binding.save(update_fields=['created_by'])
        return Response(state(component,binding))
    return Response(state(component))


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def component_state(request,pk):
    component=component_in_scope(pk)
    if component.asset_version.status!='published':raise ValidationError('组件所属模型版本尚未发布')
    return Response(state(component))


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def warehouse_runtime(request,target='warehouse'):
    scene=TwinScreenScene.objects.filter(target=target,version__asset__in=assets_in_scope(),
        version__status='published',version__asset__is_active=True).select_related('version__asset').first()
    if not scene:return Response({'version':None,'components':[]})
    return Response(runtime_payload(scene.version,scene.root_component_id))


def runtime_payload(version,root_component_id=None):
    # The manifest is stable; only configured components require data reads.
    rows=list(version.components.all())
    bindings={b.component_id:b for b in TwinComponentBinding.objects.filter(component__asset_version=version).select_related('device__thing_model').prefetch_related('device__datapoints','device__thing_model__properties')}
    visible_ids=set(scoped_devices().values_list('id',flat=True))
    business_context=BusinessContext(list(bindings.values()))
    from .placement_views import published_layout,placement_states
    layout=published_layout(version)
    return {'layout_revision':layout['layout_revision'],'root_component_id':root_component_id,'version':{'id':version.pk,'version_no':version.version_no,
        'render_url':f'/api/v1/twin/versions/{version.pk}/render/'},'components':[state(c,bindings[c.id],
        {p.identifier:p for p in bindings[c.id].device.datapoints.all()} if bindings[c.id].device_id else {},visible_ids,business_context)
        for c in rows if c.id in bindings]+placement_states(version,layout)}


def validate_binding(data,component=None):
    code=data.get('device_code','')
    if not isinstance(code,str):raise ValidationError('device_code 应为字符串')
    device=get_object_or_404(scoped_devices(),code=code) if code else None
    machine, location, equipment=resolve_business(data)
    mappings=data.get('mappings',{})
    if not isinstance(mappings,dict) or len(mappings)>100:raise ValidationError('数据映射应为最多100项的对象')
    if any(not isinstance(k,str) or not k.strip() or len(k)>64 or not isinstance(v,str) or not v.strip() for k,v in mappings.items()):
        raise ValidationError('每项映射必须填写组件属性与源字段')
    available=set(device.thing_model.leaf_properties().values_list('identifier',flat=True)) if device else set()
    available.update(p['identifier'] for p in source_fields('machine' if machine else 'location' if location else 'equipment' if equipment else ''))
    unknown=set(mappings.values())-available
    if unknown:raise ValidationError('源字段未定义或对象未关联：'+ '、'.join(sorted(unknown)))
    properties,behaviors=validate_profile(data)
    navigation,detail=validate_navigation(data,component)
    return {'device':device,'machine':machine,'location':location,'equipment':equipment,'mappings':mappings,'properties':properties,'behaviors':behaviors,
        'navigation':navigation,'detail_version':detail}


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def version_editor_snapshot(request,pk):
    """Authenticated conversion preview, including versions not yet published."""
    from .models import TwinAssetVersion
    from .gis import public_document,image_row
    version=get_object_or_404(TwinAssetVersion,pk=pk,asset__is_active=True,asset__in=assets_in_scope())
    job=version.jobs.filter(status='succeeded').order_by('-id').first()
    document=job.params.get('editor_document') if job else None
    return Response({'version':{'scene_document':public_document(document) if document else None,
                     'map_images':[image_row(i) for i in version.map_images.all()] if document else []}})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def version_scene(request,pk):
    from .models import TwinAssetVersion
    version=get_object_or_404(TwinAssetVersion,pk=pk,status='published',import_confirmed=True,asset__is_active=True,asset__in=assets_in_scope())
    return Response({'version':version_row(version,include_scene=True),'root_component_id':None})


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def version_runtime(request,pk):
    from .models import TwinAssetVersion
    version=get_object_or_404(TwinAssetVersion,pk=pk,status='published',import_confirmed=True,asset__is_active=True,asset__in=assets_in_scope())
    return Response(runtime_payload(version))
