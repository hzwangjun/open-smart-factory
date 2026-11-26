"""搬运协议的纯数据转换；禁止在这里更改任务或库存。"""


class TransportProtocolError(ValueError):
    pass


def _text(value, label, limit=64):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise TransportProtocolError(f'{label}不能为空且不得超过 {limit} 个字符。')
    return value.strip()


def build_rcs_submit(*, task_no, source, destination, task_type='PF-LMR-COMMON',
                     source_type='SITE', destination_type='SITE'):
    """根据用户提供的 RCS 文档生成简化任务报文，不处理鉴权和发送。"""
    number = _text(task_no, '任务号')
    source = _text(source, '取货站点', 256)
    destination = _text(destination, '目标站点', 256)
    task_type = _text(task_type, '任务类型', 16)
    allowed = {'SITE', 'ZONE', 'STORAGE', 'MAT_LABEL', 'CARRIER', 'STACK', 'CHANNEL'}
    if source_type not in allowed or destination_type not in allowed:
        raise TransportProtocolError('站点类型不支持。')
    return {'taskType': task_type, 'robotTaskCode': number, 'targetRoute': [
        {'type': source_type, 'code': source, 'operation': 'COLLECT'},
        {'type': destination_type, 'code': destination, 'operation': 'DELIVERY'}]}


def parse_rcs_feedback(payload, *, expected_task, expected_robot, expected_destination):
    """核对任务、设备和目标后返回阶段；绝不将中途事件解释为完成。"""
    if not isinstance(payload, dict) or not isinstance(payload.get('values'), dict):
        raise TransportProtocolError('任务反馈格式不正确。')
    task = _text(payload.get('robotTaskCode'), '任务号')
    robot = _text(payload.get('singleRobotCode'), '设备编号', 16)
    values = payload['values']
    method = _text(values.get('method'), '事件类型', 16)
    if task != expected_task or robot != expected_robot:
        raise TransportProtocolError('反馈任务或设备与当前任务不一致。')
    if method not in ('start', 'outbin', 'end'):
        raise TransportProtocolError('未知的任务反馈类型。')
    station = values.get('slotCode') or values.get('slotName') or ''
    if method == 'end' and station != expected_destination:
        raise TransportProtocolError('到达位置与任务目标不一致，不能确认完成。')
    return {'task_no': task, 'robot': robot,
            'phase': {'start': 'started', 'outbin': 'in_transit', 'end': 'arrived'}[method],
            'station': station}


def _lookup(payload, path):
    if not isinstance(path, str) or not path or len(path) > 128:
        raise TransportProtocolError('字段路径无效。')
    value = payload
    for segment in path.split('.'):
        if not segment.isidentifier() or not isinstance(value, dict) or segment not in value:
            raise TransportProtocolError('反馈数据缺少配置字段。')
        value = value[segment]
    return value


def parse_generic_feedback(payload, *, mapping, states, expected_task, expected_robot, expected_destination):
    """仅支持对象字段路径和显式状态映射，不执行表达式或用户脚本。"""
    if not isinstance(payload, dict) or not isinstance(mapping, dict) or not isinstance(states, dict):
        raise TransportProtocolError('反馈或映射配置无效。')
    if set(mapping) != {'task', 'robot', 'event', 'station'}:
        raise TransportProtocolError('请配置任务、设备、状态和站点字段。')
    task = _text(_lookup(payload, mapping['task']), '任务号')
    robot = _text(_lookup(payload, mapping['robot']), '设备编号')
    event = _text(_lookup(payload, mapping['event']), '事件类型')
    station = _text(_lookup(payload, mapping['station']), '站点', 256)
    if task != expected_task or robot != expected_robot:
        raise TransportProtocolError('反馈任务或设备与当前任务不一致。')
    phase = states.get(event)
    if phase not in ('started', 'in_transit', 'arrived', 'failed'):
        raise TransportProtocolError('状态未配置或不受支持。')
    if phase == 'arrived' and station != expected_destination:
        raise TransportProtocolError('到达位置与任务目标不一致，不能确认完成。')
    return {'task_no': task, 'robot': robot, 'phase': phase, 'station': station}
