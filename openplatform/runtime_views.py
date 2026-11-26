import secrets
import time
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.db import transaction
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib.auth.decorators import login_required
from rest_framework.decorators import api_view, permission_classes, authentication_classes
from rest_framework.exceptions import ValidationError, PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from .models import AiProvider, Device, IntegrationCall, NorthboundApi, NorthboundSystem, TelemetrySample
from .telemetry import digest_payload, ingest
from .adapters import call_ai, execute_northbound
from .http_client import IntegrationError
from .views import scoped_devices

PERMS = [IsAuthenticated, DenyReadonlyRoleWrites]
ADMIN = [IsAdminUser, DenyReadonlyRoleWrites]


@login_required
def workspace(request):
    return redirect('/app/#open')


def limited(key, maximum=60):
    window = int(time.time() // 60)
    key = f'open-runtime:{key}:{window}'
    if cache.add(key, 1, timeout=65):
        return False
    try:
        return cache.incr(key) > maximum
    except ValueError:
        return False


@api_view(['POST', 'DELETE'])
@permission_classes(PERMS)
def device_token(request, pk):
    dev = get_object_or_404(scoped_devices(), pk=pk)
    token = secrets.token_urlsafe(32) if request.method == 'POST' else ''
    dev.ingest_token_hash = make_password(token) if token else ''
    dev.save(update_fields=['ingest_token_hash', 'updated_at'])
    return Response({'device_code': dev.code, 'token_plain_once': token,
                     'endpoint': f'/api/v1/open/ingest/{dev.code}/',
                     'notice': '新令牌生成后旧令牌立即失效；请仅在采集网关保存'})


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def telemetry_ingest(request, code):
    # Token-only ingress: session cookies cannot authenticate a gateway report.
    if limited('ingest:' + code, 120):
        return Response({'detail': '上报过于频繁'}, status=429)
    dev = Device.objects.select_related('thing_model').filter(code=code, is_active=True).first()
    header = request.headers.get('Authorization', '')
    token = header[7:] if header.startswith('Bearer ') else ''
    if not dev or not token or not dev.ingest_token_hash or not check_password(token, dev.ingest_token_hash):
        return Response({'detail': '设备令牌无效或设备已停用'}, status=401)
    return Response(ingest(dev, request.data))


@api_view(['GET'])
@permission_classes(PERMS)
def telemetry_history(request, pk):
    dev = get_object_or_404(scoped_devices(), pk=pk)
    rows = TelemetrySample.objects.filter(message__device=dev).select_related('message')
    identifier = request.query_params.get('identifier')
    if identifier:
        rows = rows.filter(identifier=identifier)
    return Response({'items': [{'identifier': s.identifier, 'value': s.value, 'num_value': s.num_value,
        'collected_at': s.message.collected_at.isoformat(), 'message_id': s.message.message_id}
        for s in rows.order_by('-message__collected_at', '-id')[:500]], 'limit': 500})


def run_call(request, kind, target, payload, callback):
    request_id = request.headers.get('Idempotency-Key') or request.data.get('request_id')
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValidationError('Idempotency-Key/request_id 必填，最长128字')
    sha = digest_payload(payload)
    with transaction.atomic():
        call, created = IntegrationCall.objects.get_or_create(kind=kind, target_id=target, request_id=request_id,
            defaults={'payload_hash': sha, 'created_by': request.user})
        if not created:
            if call.created_by_id != request.user.id or call.payload_hash != sha:
                return Response({'detail': '幂等键已使用且内容或调用人不同'}, status=409)
            return Response({'duplicate': True, 'call_id': call.id, 'status': call.status,
                'detail': '该请求已处理，不会重复发送；超时请求请先在对端核实结果'}, status=409)
    started = time.monotonic()
    try:
        http_status, result = callback()
        call.status, call.http_status = 'succeeded', http_status
        if kind == 'inbound':
            call.result = result
    except (IntegrationError, ValueError) as error:
        call.status, call.error_message = 'failed', str(error)[:256]
        result = {'detail': call.error_message}
    finally:
        call.duration_ms = int((time.monotonic() - started) * 1000)
        call.save()
    return Response({'call_id': call.id, 'status': call.status, 'duration_ms': call.duration_ms,
                     'result': result}, status=200 if call.status == 'succeeded' else 502)


@api_view(['POST'])
@permission_classes(ADMIN)
def northbound_execute(request, pk):
    api = get_object_or_404(NorthboundApi.objects.select_related('system').prefetch_related('mappings'), pk=pk)
    payload = request.data.get('payload')
    if not isinstance(payload, dict):
        raise ValidationError('payload 必须为对象')
    if limited('execute:' + str(request.user.id), 30):
        return Response({'detail': '调用过于频繁'}, status=429)
    key = request.headers.get('Idempotency-Key') or request.data.get('request_id')
    return run_call(request, 'northbound', pk, payload, lambda: execute_northbound(api, payload, key))


@api_view(['POST'])
@permission_classes(ADMIN)
def ai_invoke(request, pk):
    provider = get_object_or_404(AiProvider, pk=pk)
    if provider.model_generation not in ('', 'skill'):
        raise ValidationError('此服务用于模型生成，请在「孪生配置 → 模型资产」发起生成')
    prompt = request.data.get('prompt')
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8000:
        raise ValidationError('prompt 必填，最多8000字')
    if limited('ai:' + str(request.user.id), 10):
        return Response({'detail': 'AI调用过于频繁'}, status=429)
    return run_call(request, 'ai', pk, {'prompt': prompt}, lambda: call_ai(provider, prompt))


# ==================== P0 AI 业务场景（2026-11-21）====================
# 与上面的 ai_invoke 区别：那是**管理员调模型**的裸接口（发什么完全由人决定）；
# 这里是**普通用户用的业务功能** —— 问题先转成带车间范围的查询，答案必须可核对。
# 两者共用同一个 AiProvider 和 IntegrationCall 审计，不重复建表。


@api_view(['POST'])
@permission_classes(PERMS)
def ai_query(request):
    """A1 自然语言查数：问题 → 带车间范围的真实数据 → 模型只组织语言。

    返回永远是『数据 + 解读』两段：即使模型失败，数据段也在 —— 这就是失败降级。
    """
    from . import ai_assist

    question = request.data.get('question')
    if not isinstance(question, str) or not question.strip() or len(question) > 500:
        raise ValidationError('问题必填，最多500字')
    question = question.strip()
    if limited('ai-query:' + str(request.user.id), 20):
        return Response({'detail': '查询过于频繁，请稍后再试'}, status=429)

    intent, hit = ai_assist.detect_intent(question)
    if not intent:
        # 没识别出意图时不调用模型：省一次付费调用，也避免模型自由发挥。
        return Response({
            'question': question, 'intent': None, 'matched': '', 'count': 0,
            'rows': [], 'answer': '', 'degraded': True,
            'hint': '没听懂要查什么。可以说：查工单 / 查派工 / 查库存 / 查机台状态。',
        })

    label, key, rows, columns = ai_assist.query_rows(intent)
    # Decimal 不能直接进 JSON，统一转字符串（数量给前端展示用，不参与计算）
    safe_rows = [{k: (str(v) if v is not None else "") for k, v in r.items()} for r in rows]
    safe_columns = [{"key": k, "label": t} for k, t in columns]
    payload = {'question': question, 'intent': intent, 'matched': hit}

    provider = ai_assist.default_provider()
    no_provider = provider is None

    def run():
        if no_provider:
            # 没有模型也要把数据给出去：查数本身不依赖模型。
            return 200, {'text': '', 'model': ''}
        prompt = ai_assist.build_query_prompt(question, label, rows, key)
        return ai_assist.ask(provider, prompt, max_tokens=200)

    # run_call 会在失败时返回 502；这里要的是"降级但不失败"，
    # 所以自己记审计、自己吞异常，保证 200 + 数据段永远在。
    request_id = request.headers.get('Idempotency-Key') or request.data.get('request_id') or ''
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValidationError('Idempotency-Key/request_id 必填，最长128字')
    import time as _time
    start = _time.monotonic()
    answer, degraded, hint = '', False, ''
    try:
        status, result = run()
        answer = (result.get('text') or '').strip()
        if no_provider:
            # 没配模型是"还没启用 AI 解读"，不是"模型答错了" ——
            # 原先把空回答送进主键校验，会误报"模型回答没有可核对的标识"，
            # 用户会去排查模型，而真正缺的是一个服务配置。
            degraded = True
            hint = '尚未配置 AI 服务，当前只显示查询结果。要到「开放平台 → AI 接入」添加后再看解读。'
        elif not ai_assist.assert_key_present(answer, rows, key):
            answer, degraded = '', True
            hint = '模型回答没有可核对的标识，已改为只显示查询结果。'
    except (IntegrationError, ValueError) as error:
        degraded, hint = True, 'AI 解读暂不可用，已改为只显示查询结果。（%s）' % str(error)[:80]
        IntegrationCall.objects.create(
            kind='ai', target_id=0, request_id=request_id[:128],
            payload_hash=digest_payload(payload), created_by=request.user,
            status='failed', error_message=str(error)[:256],
            duration_ms=int((_time.monotonic() - start) * 1000))
    else:
        IntegrationCall.objects.create(
            kind='ai', target_id=0, request_id=request_id[:128],
            payload_hash=digest_payload(payload), created_by=request.user,
            status='succeeded', http_status=status,
            duration_ms=int((_time.monotonic() - start) * 1000))
    return Response({
        'question': question, 'intent': intent, 'matched': hit,
        'label': label, 'key': key, 'count': len(rows), 'rows': safe_rows,
        'columns': safe_columns,
        'answer': answer, 'degraded': degraded, 'hint': hint,
    })


@api_view(['POST'])
@permission_classes(PERMS)
def ai_qc_defect(request):
    """A2 质检不良归类：描述 → 从本厂历史代码里建议一个，不写库。

    前端必须点"采纳"才写入 defect_code —— 这里只给建议。
    """
    from . import ai_assist

    desc = request.data.get('description')
    if not isinstance(desc, str) or not desc.strip() or len(desc) > 256:
        raise ValidationError('不良描述必填，最多256字')
    desc = desc.strip()
    if limited('ai-qc:' + str(request.user.id), 20):
        return Response({'detail': '建议请求过于频繁'}, status=429)

    codes = ai_assist.known_defect_codes()
    if not codes:
        # 没有历史代码就没有白名单，模型输出无处校验 —— 直接不调用。
        return Response({'code': '', 'reason': '本厂还没有历史不良代码，请先手动填写一两条。',
                         'degraded': True, 'candidates': []})

    provider = ai_assist.default_provider()
    if provider is None:
        return Response({'code': '', 'reason': '尚未配置默认 AI 服务。',
                         'degraded': True, 'candidates': codes})

    request_id = request.headers.get('Idempotency-Key') or request.data.get('request_id') or ''
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        raise ValidationError('Idempotency-Key/request_id 必填，最长128字')
    payload = {'description': desc}
    import time as _time
    start = _time.monotonic()
    try:
        status, result = ai_assist.ask(
            provider, ai_assist.build_defect_prompt(desc, codes), max_tokens=32)
        code, reason = ai_assist.parse_defect_answer(result.get('text'), codes)
        degraded = False
        IntegrationCall.objects.create(
            kind='ai', target_id=0, request_id=request_id[:128],
            payload_hash=digest_payload(payload), created_by=request.user,
            status='succeeded', http_status=status,
            duration_ms=int((_time.monotonic() - start) * 1000))
    except (IntegrationError, ValueError) as error:
        code, reason, degraded = '', 'AI 建议暂不可用，请手动填写。', True
        IntegrationCall.objects.create(
            kind='ai', target_id=0, request_id=request_id[:128],
            payload_hash=digest_payload(payload), created_by=request.user,
            status='failed', error_message=str(error)[:256],
            duration_ms=int((_time.monotonic() - start) * 1000))
    return Response({'code': code, 'reason': reason, 'degraded': degraded,
                     'candidates': codes})


@api_view(['GET'])
@permission_classes(ADMIN)
def call_logs(request):
    rows = IntegrationCall.objects.all()
    if request.query_params.get('kind'):
        rows = rows.filter(kind=request.query_params['kind'])
    return Response({'items': list(rows.values('id', 'kind', 'target_id', 'request_id', 'status',
        'http_status', 'duration_ms', 'error_message', 'created_at')[:100])})


@api_view(['POST', 'DELETE'])
@permission_classes(ADMIN)
def system_token(request, pk):
    system = get_object_or_404(NorthboundSystem, pk=pk)
    token = secrets.token_urlsafe(32) if request.method == 'POST' else ''
    system.inbound_token_hash = make_password(token) if token else ''
    system.save(update_fields=['inbound_token_hash', 'updated_at'])
    return Response({'token_plain_once': token, 'system_code': system.code,
                     'endpoint_pattern': f'/api/v1/open/receive/{system.code}/<api_code>/'})


@api_view(['POST'])
@authentication_classes([])
@permission_classes([AllowAny])
def inbound_receive(request, system_code, api_code):
    from .services import dry_run_mapping
    if limited('receive:' + system_code, 60):
        return Response({'detail': '调用过于频繁'}, status=429)
    api = NorthboundApi.objects.select_related('system').filter(system__code=system_code,
        system__is_active=True, code=api_code, direction='in', enabled=True).first()
    header = request.headers.get('Authorization', '')
    token = header[7:] if header.startswith('Bearer ') else ''
    if not api or not token or not api.system.inbound_token_hash or not check_password(token, api.system.inbound_token_hash):
        return Response({'detail': '接口或令牌无效'}, status=401)
    payload, key = request.data, request.headers.get('Idempotency-Key')
    if not isinstance(payload, dict) or not isinstance(key, str) or not key.strip() or len(key) > 128:
        raise ValidationError('请求体必须为对象，且必须提供最长128字的 Idempotency-Key')
    sha = digest_payload(payload)
    mapped = dry_run_mapping(api, payload)
    if not mapped['ok'] or mapped['unknown_transforms']:
        raise ValidationError({'detail': '字段映射校验失败', 'missing_required': mapped['missing_required']})
    with transaction.atomic():
        receipt, created = IntegrationCall.objects.get_or_create(kind='inbound', target_id=api.id, request_id=key,
            defaults={'payload_hash': sha, 'status': 'received', 'result': mapped['mapped']})
        if receipt.payload_hash != sha:
            return Response({'detail': '同一幂等键的内容不能变化'}, status=409)
    return Response({'receipt_id': receipt.id, 'duplicate': not created, 'status': receipt.status,
                     'detail': '已接收并持久保存映射结果，等待业务消费；未自动创建或修改业务单据'}, status=202)


@api_view(['GET'])
@permission_classes(ADMIN)
def inbound_receipt(request, pk):
    receipt = get_object_or_404(IntegrationCall, pk=pk, kind='inbound')
    return Response({'id': receipt.id, 'status': receipt.status, 'request_id': receipt.request_id,
                     'mapped': receipt.result, 'created_at': receipt.created_at})
