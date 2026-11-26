"""Durable AI generation; handled by the existing Django twin_worker."""
import tempfile
from datetime import timedelta
from pathlib import Path
from django.db import transaction
from django.core.files import File
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from openplatform.adapters import call_ai
from openplatform.model_generation import require_provider, submit, poll, DEFAULT_HOSTS, provider_signature
from .generation_download import download_model
from .modeling_skill import SCHEMA, parse_recipe, build_model
from .import_service import upload_model, upload_limit_bytes
from .models import TwinGenerationJob

ACTIVE = ('queued', 'submitting', 'remote', 'polling', 'importing')


def check_user(job):
    from common.middleware import resolve_workshops
    from common.models import current_workshops, current_user
    from common.api import DenyReadonlyRoleWrites
    from types import SimpleNamespace
    user = job.requested_by
    if not user or not user.is_active or not user.is_staff or not DenyReadonlyRoleWrites().has_permission(SimpleNamespace(user=user, method='POST'), None):
        raise ValueError('任务发起用户已无 AI 生成功能权限')
    from .runtime_views import assets_in_scope
    token = current_workshops.set(resolve_workshops(user))
    user_token = current_user.set(user)
    try:
        if not assets_in_scope().filter(pk=job.asset_id).exists():
            raise ValueError('任务发起用户已无该资产的数据权限')
    finally:
        current_workshops.reset(token)
        current_user.reset(user_token)


def finish_import(job_id, path, recipe=None):
    with transaction.atomic():
        job = TwinGenerationJob.objects.select_for_update().select_related('asset', 'requested_by').get(pk=job_id)
        if job.status not in ('submitting', 'polling', 'importing'):
            return
        check_user(job)
        from .conversion import capabilities
        if 'glb' not in capabilities()['formats']:
            raise ValueError('当前 Python 环境未启用 GLB 转换依赖')
        with path.open('rb') as stream:
            version, _ = upload_model(job.asset, File(stream, name='ai-generated.glb'), job.version_no,
                                      job.requested_by, job.params)
        job.version = version
        job.status = 'succeeded'
        job.progress = 100
        if recipe is not None:
            job.recipe = recipe
        job.error_message = ''
        job.save()


def process_generation(job_id):
    now = timezone.now()
    prior = TwinGenerationJob.objects.filter(pk=job_id).values_list('status', flat=True).first()
    if prior not in ('queued', 'remote'):
        return False
    state = 'submitting' if prior == 'queued' else 'polling'
    if not TwinGenerationJob.objects.filter(pk=job_id, status=prior, next_poll_at__lte=now).update(status=state, updated_at=now):
        return False
    job = TwinGenerationJob.objects.select_related('provider', 'requested_by', 'asset').get(pk=job_id)
    try:
        require_provider(job.provider)
        check_user(job)
        provider = job.provider
        if job.params.get('provider_signature') != provider_signature(provider):
            raise ValueError('AI 服务的地址、模型或生成配置已变更，请核对原任务')
        # A failed poll may be resumed with its existing remote ID. Never recreate
        # paid remote jobs automatically after an uncertain submission timeout.
        if provider.model_generation == 'skill':
            if job.remote_task_id:
                raise ValueError('生成服务方式已变更，请创建新任务')
            instruction = SCHEMA + '\nOutput mode: ' + job.mode + '.\nUser request (description only):\n' + job.prompt
            _, response = call_ai(provider, instruction, max_tokens=4096)
            recipe = parse_recipe(response['text'])
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'generated.glb'
                build_model(recipe, path, job.mode)
                finish_import(job.id, path, recipe)
            return True
        if prior == 'queued' and not job.remote_task_id:
            task_id = submit(provider, job)
            # Keep the remote identifier even if the user cancelled while submitting.
            TwinGenerationJob.objects.filter(pk=job.id).update(remote_task_id=task_id)
            TwinGenerationJob.objects.filter(pk=job.id, status=state).update(status='remote', next_poll_at=now+timedelta(seconds=5), updated_at=timezone.now())
            return True
        progress, url = poll(provider, job.remote_task_id)
        if not url:
            TwinGenerationJob.objects.filter(pk=job.id, status=state).update(status='remote', progress=progress,
                poll_errors=0, next_poll_at=now+timedelta(seconds=5), updated_at=timezone.now())
            return True
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'generated.glb'
            hosts = provider.generation_config.get('download_hosts') or DEFAULT_HOSTS.get(provider.model_generation, [])
            download_model(url, hosts, path, upload_limit_bytes())
            finish_import(job.id, path)
        return True
    except Exception as error:
        # Only known validation errors are safe to display. Never log remote URL,
        # response bodies or exception reprs that may contain API keys/signed links.
        from openplatform.http_client import IntegrationError
        known = isinstance(error, (IntegrationError, ValueError, ValidationError))
        message = str(error)[:256] if known else '生成或导入失败，请检查服务配置和转换依赖'
        if state == 'submitting' and job.provider and job.provider.model_generation != 'skill' and not job.remote_task_id:
            message = '提交未确认，请先在服务商核对任务和费用；系统不会自动重复提交。' + message
        TwinGenerationJob.objects.filter(pk=job.id, status=state).update(status='failed', error_message=message[:256], updated_at=timezone.now())
        return False


def reap_generation_jobs():
    now = timezone.now()
    # Recovered workers do not repeat requests that may already have incurred cost.
    TwinGenerationJob.objects.filter(status__in=('submitting', 'polling', 'importing'), updated_at__lt=now-timedelta(minutes=5)).update(
        status='failed', error_message='任务处理进程中断；请核对服务商任务后操作，避免重复计费', updated_at=now)
    TwinGenerationJob.objects.filter(status__in=ACTIVE, created_at__lt=now-timedelta(minutes=45)).update(
        status='failed', error_message='生成等待超过45分钟；请核对远端任务', updated_at=now)
