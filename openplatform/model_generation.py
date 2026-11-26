"""Generation adapters. Native services and a documented generic async contract."""
import re
import json
import hashlib
from urllib.parse import urlsplit, quote
from rest_framework.exceptions import ValidationError
from .http_client import IntegrationError, request_json

KINDS = {'', 'skill', 'meshy', 'tripo', 'custom'}
DEFAULT_HOSTS = {'meshy': ['assets.meshy.ai', 'assets.meshy.cn'], 'tripo': ['cdn.tripo3d.ai']}


def provider_signature(provider):
    return hashlib.sha256(json.dumps([provider.kind, provider.base_url, provider.model_name,
        provider.model_generation, provider.generation_config], sort_keys=True).encode()).hexdigest()


def validate_config(mode, config):
    if not isinstance(mode, str) or mode not in KINDS:
        raise ValidationError('模型生成方式无效')
    if not isinstance(config, dict) or set(config) - {'download_hosts', 'submit_path', 'status_path'}:
        raise ValidationError('生成参数仅支持 download_hosts、submit_path、status_path')
    hosts = config.get('download_hosts', [])
    if not isinstance(hosts, list) or len(hosts) > 20 or any(
        not isinstance(h, str) or len(h) > 253 or not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?', h) for h in hosts):
        raise ValidationError('模型下载域名须为不含协议、端口和通配符的域名列表')
    for key in ('submit_path', 'status_path'):
        path = config.get(key, '')
        if not isinstance(path, str) or len(path) > 200:
            raise ValidationError('生成接口路径过长或类型无效')
        if path:
            p = urlsplit(path)
            if p.scheme or p.netloc or not path.startswith('/') or p.query or p.fragment or '..' in p.path.split('/') or '\\' in path:
                raise ValidationError('生成接口必须为相对路径，不能覆盖服务主机')
            plain = path.replace('{task_id}', '') if key == 'status_path' else path
            if '{' in plain or '}' in plain:
                raise ValidationError('仅状态路径可使用 {task_id} 占位符')
    if mode == 'custom' and (not config.get('submit_path') or config.get('status_path', '').count('{task_id}') != 1 or not hosts):
        raise ValidationError('自建生成服务需配置提交路径、包含 {task_id} 的状态路径和下载域名')
    return config


def require_provider(provider):
    if not provider or not provider.enabled or not provider.model_generation:
        raise IntegrationError('生成服务不存在、已停用或未启用模型生成')
    validate_config(provider.model_generation, provider.generation_config)
    if not provider.base_url:
        raise IntegrationError('请在 AI 接入配置接口地址')
    p = urlsplit(provider.base_url)
    if p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password or p.query or p.fragment:
        raise IntegrationError('生成服务接口地址无效')
    if provider.model_generation == 'skill' and not provider.model_name:
        raise IntegrationError('大模型建模需配置模型名称')
    if not provider.api_key and not (provider.model_generation == 'skill' and provider.kind == 'ollama'):
        raise IntegrationError('请在 AI 接入配置 API 密钥')


def headers(provider):
    return {'Authorization': 'Bearer ' + provider.api_key}


def submit(provider, job):
    require_provider(provider)
    mode = provider.model_generation
    prompt = job.prompt
    if mode == 'meshy':
        if len(prompt) > 800:
            raise IntegrationError('Meshy 提示词最多800字')
        path = '/openapi/v2/text-to-3d'
        payload = {'mode': 'preview', 'prompt': prompt, 'target_formats': ['glb']}
        if provider.model_name:
            payload['ai_model'] = provider.model_name
    elif mode == 'tripo':
        if len(prompt) > 1024:
            raise IntegrationError('Tripo 提示词最多1024字')
        path = '/generation/text-to-model'
        payload = {'prompt': prompt, 'texture': False, 'pbr': False, 'generate_parts': True}
        if provider.model_name:
            payload['model'] = provider.model_name
    elif mode == 'custom':
        path = provider.generation_config['submit_path']
        payload = {'prompt': prompt, 'mode': job.mode, 'format': 'glb', 'request_id': str(job.request_id)}
    else:
        raise IntegrationError('此生成方式不使用远端任务接口')
    _, result = request_json(provider.base_url.rstrip('/') + path, payload=payload, headers=headers(provider), timeout=30)
    try:
        if mode == 'meshy':
            task_id = result['result']
        elif mode == 'tripo':
            if result.get('code') != 0:
                raise IntegrationError('Tripo 拒绝生成请求，请检查远端配置与额度')
            task_id = result['data']['task_id']
        else:
            task_id = result['task_id']
        if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', task_id):
            raise ValueError()
        return task_id
    except (KeyError, TypeError, ValueError):
        raise IntegrationError('生成服务没有返回有效任务编号；请核对服务端记录后再提交，避免重复计费') from None


def poll(provider, task_id):
    require_provider(provider)
    mode = provider.model_generation
    path = ('/openapi/v2/text-to-3d/{task_id}' if mode == 'meshy' else '/tasks/{task_id}' if mode == 'tripo'
            else provider.generation_config['status_path']).replace('{task_id}', quote(task_id, safe=''))
    _, result = request_json(provider.base_url.rstrip('/') + path, method='GET', headers=headers(provider), timeout=30)
    try:
        if mode == 'tripo':
            if result.get('code') != 0:
                raise IntegrationError('Tripo 状态查询失败')
            result = result['data']
        status = result['status'].lower()
        progress = max(0, min(100, int(result.get('progress', 0))))
        if status in ('failed', 'cancelled', 'canceled', 'expired'):
            raise IntegrationError('远端生成失败或取消，请根据任务编号核对服务端记录')
        if status in ('succeeded', 'success'):
            url = result.get('model_urls', {}).get('glb') if mode == 'meshy' else result.get('output', {}).get('model_url') if mode == 'tripo' else result.get('model_url')
            if not isinstance(url, str) or not url:
                raise IntegrationError('生成任务完成但没有返回 GLB 下载地址')
            return progress, url
        if status not in ('queued', 'pending', 'running', 'in_progress', 'processing'):
            raise IntegrationError('生成服务返回未知任务状态')
        return progress, None
    except (KeyError, TypeError, ValueError) as error:
        if isinstance(error, IntegrationError):
            raise
        raise IntegrationError('生成服务状态响应无效') from None
