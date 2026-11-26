"""管理员可操作的搬运协议模拟器：仅写模拟表，不接真实设备与库存。"""
from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from .models import NorthboundSystem, TransportProfile, TransportSimulationTask
from .transport_protocol import (TransportProtocolError, build_rcs_submit,
                                 parse_generic_feedback, parse_rcs_feedback)


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def profiles(request):
    if request.method == 'GET':
        return Response({'items': [{'id': p.pk, 'system': p.system_id, 'name': p.system.name,
            'protocol': p.protocol, 'task_path': p.task_path, 'mapping': p.mapping,
            'states': p.states, 'enabled': p.enabled, 'mode': p.mode}
            for p in TransportProfile.objects.select_related('system').order_by('id')]})
    system = get_object_or_404(NorthboundSystem, pk=request.data.get('system'), business_direction='south')
    protocol = request.data.get('protocol', 'rcs_ref')
    if protocol not in ('rcs_ref', 'generic'):
        return Response({'detail': '请选择支持的协议。'}, status=400)
    path = str(request.data.get('task_path') or '/rcs/rtas/api/robot/controller/task/submit').strip()
    if not path.startswith('/') or path.startswith('//') or '..' in path.split('/') or '\\' in path or '?' in path or '#' in path:
        return Response({'detail': '接口路径须为站内相对路径。'}, status=400)
    mapping, states = request.data.get('mapping', {}), request.data.get('states', {})
    if not isinstance(mapping, dict) or not isinstance(states, dict):
        return Response({'detail': '字段映射和状态映射必须是对象。'}, status=400)
    if protocol == 'generic' and (set(mapping) != {'task','robot','event','station'} or
        any(not isinstance(v, str) or not v or len(v) > 128 or any(not p.isidentifier() for p in v.split('.')) for v in mapping.values()) or
        not states or any(v not in ('started','in_transit','arrived','failed') for v in states.values())):
        return Response({'detail': '请配置有效的任务、设备、状态和站点字段及状态映射。'}, status=400)
    profile, _ = TransportProfile.objects.update_or_create(system=system, defaults={
        'protocol': protocol, 'task_path': path, 'mapping': mapping, 'states': states,
        'mode':'simulation', 'enabled':bool(request.data.get('enabled', True))})
    return Response({'id': profile.pk, 'mode':'simulation', 'detail':'模拟配置已保存。'})


def _serialize(task):
    return {'id': task.pk, 'task_no':task.task_no, 'robot':task.robot, 'source':task.source,
            'destination':task.destination, 'status':task.status, 'simulation':True}


@api_view(['GET', 'POST'])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def simulated_tasks(request):
    if request.method == 'GET':
        return Response({'items': [_serialize(t) for t in TransportSimulationTask.objects.order_by('-id')[:100]]})
    profile = get_object_or_404(TransportProfile.objects.select_related('system'), pk=request.data.get('profile'),
                                enabled=True, mode='simulation', system__is_active=True,
                                system__business_direction='south')
    try:
        task_no = str(request.data.get('task_no') or '').strip()
        robot = str(request.data.get('robot') or '').strip()
        source = str(request.data.get('source') or '').strip()
        destination = str(request.data.get('destination') or '').strip()
        if not robot or len(robot) > 16:
            raise TransportProtocolError('设备编号不能为空且不得超过 16 个字符。')
        body = build_rcs_submit(task_no=task_no, source=source, destination=destination)
        with transaction.atomic():
            task, created = TransportSimulationTask.objects.get_or_create(profile=profile, task_no=task_no,
                defaults={'robot':robot, 'source':source, 'destination':destination})
            if not created and (task.robot, task.source, task.destination) != (robot, source, destination):
                raise TransportProtocolError('任务号已用于不同的模拟任务。')
    except TransportProtocolError as exc:
        return Response({'detail':str(exc)}, status=400)
    return Response({'task':_serialize(task), 'request':body if profile.protocol == 'rcs_ref' else {
        'task_no':task_no, 'robot':robot, 'source':source, 'destination':destination},
        'detail':'模拟接单；没有向设备发送任务。'})


@api_view(['POST'])
@permission_classes([IsAdminUser, DenyReadonlyRoleWrites])
def simulate_event(request, pk):
    with transaction.atomic():
        task = get_object_or_404(TransportSimulationTask.objects.select_for_update().select_related('profile'), pk=pk)
        event = request.data.get('event')
        next_state = {'start':('accepted','started'), 'outbin':('started','in_transit'),
                      'end':('in_transit','arrived')}.get(event)
        if not next_state:
            return Response({'detail':'不支持的模拟事件。'}, status=400)
        if task.last_event == event:
            return Response({'task':_serialize(task), 'detail':'该模拟事件已处理。'})
        if task.status != next_state[0]:
            return Response({'detail':'模拟事件顺序不正确，请先完成上一阶段。'}, status=400)
        station = task.destination if event == 'end' else task.source
        payload = {'robotTaskCode':task.task_no, 'singleRobotCode':task.robot,
                   'values':{'method':event, 'slotCode':station}}
        if task.profile.protocol == 'generic':
            matching = [k for k, v in task.profile.states.items() if v == next_state[1]]
            if len(matching) != 1:
                return Response({'detail':'通用协议每个模拟阶段必须配置唯一状态。'}, status=400)
            payload = {}
            for key, value in {'task':task.task_no, 'robot':task.robot, 'event':matching[0], 'station':station}.items():
                parts = task.profile.mapping[key].split('.')
                target = payload
                for part in parts[:-1]:
                    target = target.setdefault(part, {})
                    if not isinstance(target, dict):
                        return Response({'detail':'反馈字段路径冲突。'}, status=400)
                if parts[-1] in target:
                    return Response({'detail':'反馈字段路径冲突。'}, status=400)
                target[parts[-1]] = value
            parsed = parse_generic_feedback(payload, mapping=task.profile.mapping, states=task.profile.states,
                expected_task=task.task_no, expected_robot=task.robot, expected_destination=task.destination)
        else:
            parsed = parse_rcs_feedback(payload, expected_task=task.task_no,
                                        expected_robot=task.robot, expected_destination=task.destination)
        task.status = next_state[1]
        task.last_event = event
        task.save(update_fields=['status','last_event','updated_at'])
    return Response({'task':_serialize(task), 'feedback':payload, 'normalized':parsed,
                     'detail':'仅模拟协议反馈，未改动实际仓储任务或库存。'})
