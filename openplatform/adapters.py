"""Small Python adapters; credentials are read only on the server."""
import base64
from urllib.parse import urlencode, urlsplit
from .http_client import IntegrationError, request_json
from .services import dry_run_mapping


def execute_northbound(api, payload, request_id):
    system = api.system
    if not api.enabled or not system.is_active or api.direction != 'out':
        raise IntegrationError('仅支持启用的出向接口')
    if api.method not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE'):
        raise IntegrationError('HTTP方法无效')
    p = urlsplit(api.path)
    if p.scheme or p.netloc or '..' in p.path.split('/'):
        raise IntegrationError('接口路径必须为相对路径，不能覆盖目标主机')
    mapping = dry_run_mapping(api, payload)
    if not mapping['ok'] or mapping['unknown_transforms']:
        raise IntegrationError('映射校验失败：' + '、'.join(mapping['missing_required'] + mapping['unknown_transforms']))
    headers = {'Idempotency-Key': request_id}
    config = system.auth_config or {}
    if system.auth_type == 'token':
        token = config.get('token') or config.get('api_key')
        if not token:
            raise IntegrationError('缺少 Token/API Key')
        name = config.get('header', 'Authorization')
        headers[name] = config.get('prefix', 'Bearer ') + token
    elif system.auth_type == 'basic':
        raw = (str(config.get('username', '')) + ':' + str(config.get('password', ''))).encode()
        headers['Authorization'] = 'Basic ' + base64.b64encode(raw).decode()
    elif system.auth_type == 'oauth2':
        raise IntegrationError('OAuth2 自动换取令牌尚未启用，请使用 token 配置由网关刷新令牌')
    url = system.base_url.rstrip('/') + '/' + api.path.lstrip('/')
    body = mapping['mapped']
    if api.method == 'GET':
        url += ('&' if '?' in url else '?') + urlencode(body)
        body = None
    # Never automatically retry mutations: remote delivery may have succeeded before a timeout.
    return request_json(url, method=api.method, payload=body, headers=headers, timeout=system.timeout_seconds)


def call_ai(provider, prompt, max_tokens=512):
    if not provider.enabled or not provider.base_url or not provider.model_name:
        raise IntegrationError('服务需启用并填写接口地址、模型名')
    base = provider.base_url.rstrip('/')
    headers = {}
    kind = provider.kind
    if kind in ('openai', 'custom', 'azure'):
        if not provider.api_key:
            raise IntegrationError('缺少 API Key')
        url = base + '/chat/completions'
        headers['Authorization'] = 'Bearer ' + provider.api_key
        body = {'model': provider.model_name, 'messages': [{'role': 'user', 'content': prompt}],
                ('max_tokens' if kind == 'custom' else 'max_completion_tokens'): max_tokens}
    elif kind == 'ollama':
        url = base + '/api/chat'
        body = {'model': provider.model_name, 'messages': [{'role': 'user', 'content': prompt}],
                'stream': False, 'options': {'num_predict': max_tokens}}
        if provider.api_key:
            headers['Authorization'] = 'Bearer ' + provider.api_key
    elif kind == 'anthropic':
        if not provider.api_key:
            raise IntegrationError('缺少 API Key')
        url = base + ('/messages' if base.endswith('/v1') else '/v1/messages')
        headers = {'x-api-key': provider.api_key, 'anthropic-version': '2023-06-01'}
        body = {'model': provider.model_name, 'messages': [{'role': 'user', 'content': prompt}], 'max_tokens': max_tokens}
    else:
        raise IntegrationError('此协议暂无运行适配器；Azure 请配置 OpenAI 兼容 /openai/v1 地址')
    status, result = request_json(url, payload=body, headers=headers, timeout=30)
    try:
        if kind == 'ollama':
            text = result['message']['content']
        elif kind == 'anthropic':
            text = '\n'.join(x['text'] for x in result['content'] if x.get('type') == 'text')
        else:
            text = result['choices'][0]['message']['content']
        if not isinstance(text, str):
            raise TypeError()
    except (KeyError, TypeError, IndexError):
        raise IntegrationError('远端返回结构与所选 AI 协议不匹配') from None
    return status, {'text': text[:32000], 'model': provider.model_name}
