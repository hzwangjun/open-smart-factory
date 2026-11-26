"""Prepare/preview first, then confirm the asset import. Component lists share this source."""
import uuid
from pathlib import Path
from django.db import transaction
from django.db.models import OuterRef, Subquery, Q
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from .runtime_views import PERMS, assets_in_scope, version_row, job_row
from .import_service import upload_model
from .models import TwinModelAsset, TwinAssetVersion, TwinAssetComponent


def staging_asset(user, name):
    return TwinModelAsset.objects.create(code='MODEL-'+uuid.uuid4().hex[:20], name=name[:128] or '新模型',
        is_staging=True, created_by=user)


@api_view(['POST'])
@permission_classes(PERMS)
def prepare_import(request):
    file = request.FILES.get('file')
    if not file:
        raise ValidationError('请选择模型文件')
    name = Path(file.name.replace('\\','/')).stem[:128]
    with transaction.atomic():
        asset = staging_asset(request.user, name)
        params = dict(request.data.items())
        params['defer_import'] = True
        version, job = upload_model(asset, file, request.data.get('version_no') or 'v1', request.user, params)
    # 只**新增**一个键（不动 version / job 里已有的任何键）：
    # 同内容二次上传时 `upload_model` 会复用已有产物、立刻返回 succeeded，
    # 前端要能把这件事说出来 —— 否则用户会以为"还没开始转"，干等 8 分钟。
    return Response({'version':version_row(version), 'job':job_row(job),
                     'reuse': getattr(job, 'reuse_info', {'reused': False, 'saved_seconds': 0})},
                    status=201)


@api_view(['POST'])
@permission_classes(PERMS)
def confirm_import(request, pk):
    with transaction.atomic():
        version = get_object_or_404(TwinAssetVersion.objects.select_for_update(), pk=pk, asset__in=assets_in_scope())
        if version.import_confirmed:
            return Response(version_row(version))
        job = version.jobs.filter(status='succeeded').first()
        if version.status != 'pending_review' or not job:
            raise ValidationError('请等待转换成功并预览模型后再导入')
        from . import storage
        if not storage.exists(job.output_object_key):
            raise ValidationError('预览文件已缺失，请重新转换')
        asset = TwinModelAsset.objects.select_for_update().get(pk=version.asset_id)
        name = request.data.get('name', asset.name)
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 128:
            raise ValidationError('请填写1～128字的模型名称')
        if asset.is_staging:
            asset.name = name.strip()
            asset.is_staging = False
            asset.updated_by = request.user
            asset.save()
        version.import_confirmed = True
        version.updated_by = request.user
        version.save(update_fields=['import_confirmed','updated_by','updated_at'])
        version.asset = asset
        from .scene_editor_views import apply_bindings
        apply_bindings(version,job,request.user)
    return Response(version_row(version))


def latest_imported_components():
    latest = TwinAssetVersion.objects.filter(asset_id=OuterRef('asset_version__asset_id'), import_confirmed=True,
        jobs__status='succeeded').order_by('-id').values('id')[:1]
    return TwinAssetComponent.objects.filter(asset_version__asset__in=assets_in_scope().filter(is_staging=False),
        asset_version__import_confirmed=True, asset_version_id=Subquery(latest)).select_related('asset_version__asset','parent','data_binding__device').order_by('asset_version__asset__code','node_index')


@api_view(['GET'])
@permission_classes(PERMS)
def model_nodes(request):
    from .views import _paging, _paginate
    page,size = _paging(request)
    qs = latest_imported_components()
    keyword = (request.query_params.get('q') or request.query_params.get('kw') or '').strip()
    if keyword:
        qs = qs.filter(Q(name__icontains=keyword)|Q(path__icontains=keyword)|Q(asset_version__asset__name__icontains=keyword)|Q(asset_version__asset__code__icontains=keyword))
    total,components = _paginate(qs,page,size)
    items=[]
    for component in components:
        binding = getattr(component,'data_binding',None)
        items.append({'id':component.id, 'code':component.comp_id, 'name':component.name,
            'asset_id':component.asset_version.asset_id, 'asset_name':component.asset_version.asset.name,
            'version_no':component.asset_version.version_no, 'parent_name':component.parent.name if component.parent else '根节点',
            'path':component.path, 'node_index':component.node_index, 'iot_device_code':binding.device.code if binding and binding.device else '',
            'mapping_count':len(binding.mappings) if binding else 0})
    return Response({'items':items,'total':total})


@api_view(['GET'])
@permission_classes(PERMS)
def model_releases(request):
    from .views import _paging, _paginate, _dt
    page,size = _paging(request)
    qs = TwinAssetVersion.objects.filter(asset__in=assets_in_scope().filter(is_staging=False),import_confirmed=True,published_at__isnull=False).select_related('asset','published_by').order_by('-published_at','-id')
    keyword=(request.query_params.get('q') or request.query_params.get('kw') or '').strip()
    if keyword:
        qs=qs.filter(Q(asset__name__icontains=keyword)|Q(asset__code__icontains=keyword)|Q(version_no__icontains=keyword))
    total,versions=_paginate(qs,page,size)
    return Response({'items':[{'id':v.id,'release_no':v.asset.code+' / '+v.version_no,
        'asset_id':v.asset_id,'asset_name':v.asset.name,'asset_code':v.asset.code,'version_no':v.version_no,
        'status_display':v.get_status_display(),'node_count':v.components.count(),'triangle_total':v.triangle_count,
        'published_at':_dt(v.published_at),'published_by':v.published_by.username if v.published_by else ''} for v in versions], 'total':total})
