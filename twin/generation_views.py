import uuid
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from common.api import DenyReadonlyRoleWrites
from openplatform.models import AiProvider
from openplatform.model_generation import require_provider, provider_signature
from openplatform.runtime_views import limited
from .models import TwinGenerationJob
from .runtime_views import assets_in_scope
from .generation_service import ACTIVE
from openplatform.http_client import IntegrationError


def checked_provider(provider):
    try:
        require_provider(provider)
    except IntegrationError as error:
        raise ValidationError(str(error)) from None

PERMS = [IsAuthenticated, DenyReadonlyRoleWrites]


def row(job):
    return {'id':job.id, 'asset_id':job.asset_id, 'asset_name':job.asset.name, 'status':job.status, 'progress':job.progress,
            'provider_name':job.provider.name if job.provider else '已删除服务',
            'version_no':job.version_no, 'version_id':job.version_id, 'mode':job.mode,
            'error_message':job.error_message, 'remote_task_id':job.remote_task_id,
            'can_retry':job.status == 'failed' and bool(job.remote_task_id),
            'created_at':job.created_at.isoformat()}


@api_view(['GET'])
@permission_classes(PERMS)
def providers(request):
    if not request.user.is_staff:
        return Response({'items':[], 'can_generate':False})
    return Response({'can_generate':True, 'items':[{'id':p.id, 'name':p.name,
        'backend':p.model_generation, 'modes':['3d', '2.5d'] if p.model_generation in ('skill', 'custom') else ['3d']}
        for p in AiProvider.objects.filter(enabled=True).exclude(model_generation='')]})


@api_view(['GET', 'POST'])
@permission_classes(PERMS)
def asset_generations(request, pk):
    asset = get_object_or_404(assets_in_scope(), pk=pk)
    if request.method == 'GET':
        jobs = asset.generation_jobs.select_related('provider')
        return Response({'items':[row(j) for j in jobs[:10]]})
    return create_generation(request, asset)


def create_generation(request, asset):
    if not IsAdminUser().has_permission(request, None):
        from rest_framework.exceptions import PermissionDenied
        raise PermissionDenied('AI 模型生成仅限管理员')
    data = request.data
    if not isinstance(data, dict):
        raise ValidationError('生成请求必须为 JSON 对象')
    prompt = data.get('prompt')
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 4000:
        raise ValidationError('请描述模型，最多4000字')
    version_no = data.get('version_no')
    if not isinstance(version_no, str) or not 1 <= len(version_no.strip()) <= 16:
        raise ValidationError('请填写不超过16字的版本号')
    try:
        request_id = uuid.UUID(str(data.get('request_id')))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError('request_id 必须是有效 UUID') from None
    try:
        provider_id = int(data.get('provider_id'))
    except (ValueError, TypeError):
        raise ValidationError('请选择有效的生成服务') from None
    provider = get_object_or_404(AiProvider, pk=provider_id)
    checked_provider(provider)
    mode = data.get('mode', '3d')
    if mode not in ('3d', '2.5d') or (mode == '2.5d' and provider.model_generation not in ('skill', 'custom')):
        raise ValidationError('此服务不支持所选模型类型')
    if provider.model_generation in ('meshy', 'tripo') and len(prompt) > (800 if provider.model_generation == 'meshy' else 1024):
        raise ValidationError('提示词超过该服务支持的长度')
    scope = data.get('model_scope', 'device')
    try:
        target, tolerance = int(data.get('target_triangles', 30000)), float(data.get('tolerance_mm', .5))
    except (ValueError, TypeError):
        raise ValidationError('轻量化参数必须为数字') from None
    if scope not in ('device', 'scene') or not 100 <= target <= (500000 if scope == 'scene' else 30000) or not .01 <= tolerance <= 10:
        raise ValidationError('模型用途或轻量化参数超出范围')
    params = {'model_scope':scope, 'target_triangles':target, 'tolerance_mm':tolerance, 'units':'m', 'defer_import':True, 'generation_backend':provider.model_generation, 'provider_signature':provider_signature(provider)}
    with transaction.atomic():
        # Serialize request deduplication and version reservation on the asset.
        type(asset).objects.select_for_update().get(pk=asset.pk)
        old = TwinGenerationJob.objects.filter(requested_by=request.user, request_id=request_id).first()
        if old:
            if old.asset_id == asset.id and old.provider_id == provider.id and old.prompt == prompt.strip() and old.mode == mode and old.version_no == version_no.strip() and old.params == params:
                return Response(row(old))
            return Response({'detail':'请求编号已用于其他生成内容'}, status=409)
        if not asset.is_active:
            raise ValidationError('资产已停用')
        if asset.versions.filter(version_no=version_no.strip()).exists() or asset.generation_jobs.filter(version_no=version_no.strip(), status__in=ACTIVE).exists():
            raise ValidationError('版本号已存在或正在生成，请更换版本号')
        if limited('model-generation:'+str(request.user.id), 5):
            return Response({'detail':'生成请求过于频繁，请稍后重试'}, status=429)
        if TwinGenerationJob.objects.filter(requested_by=request.user, status__in=ACTIVE).count() >= 3:
            raise ValidationError('最多同时进行3个生成任务')
        job = TwinGenerationJob.objects.create(asset=asset, provider=provider, requested_by=request.user, request_id=request_id,
            prompt=prompt.strip(), mode=mode, version_no=version_no.strip(), params=params)
    return Response(row(job), status=202)


@api_view(['POST'])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def prepare_generation(request):
    from .import_views import staging_asset
    if not isinstance(request.data,dict):
        raise ValidationError('生成请求必须为 JSON 对象')
    # Retried creation requests reuse the same draft asset and paid task.
    try:
        key=uuid.UUID(str(request.data.get('request_id')))
    except (ValueError,TypeError,AttributeError):
        raise ValidationError('request_id 必须是有效 UUID') from None
    old=TwinGenerationJob.objects.filter(requested_by=request.user,request_id=key,asset__in=assets_in_scope()).select_related('asset').first()
    with transaction.atomic():
        asset=old.asset if old else staging_asset(request.user,str(request.data.get('prompt') or 'AI生成模型')[:32])
        response=create_generation(request,asset)
        if response.status_code >= 400:
            transaction.set_rollback(True)
        return response


@api_view(['POST'])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def job_action(request, pk, action):
    job = get_object_or_404(TwinGenerationJob, pk=pk, asset__in=assets_in_scope())
    if action == 'cancel':
        changed = TwinGenerationJob.objects.filter(pk=pk, status__in=ACTIVE).update(status='cancelled', updated_at=timezone.now())
        if not changed:
            raise ValidationError('此任务已经结束')
    elif action == 'retry' and job.status == 'failed' and job.remote_task_id:
        checked_provider(job.provider)
        if job.params.get('provider_signature') != provider_signature(job.provider):
            raise ValidationError('服务生成方式已变更，不能恢复旧任务')
        TwinGenerationJob.objects.filter(pk=pk, status='failed').update(status='remote', error_message='', next_poll_at=timezone.now(), updated_at=timezone.now())
    else:
        raise ValidationError('仅可恢复已有远端编号的失败任务；不自动重新提交付费请求')
    job.refresh_from_db()
    return Response(row(job))
