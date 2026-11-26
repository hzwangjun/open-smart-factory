"""排产预览使用的路线内容指纹。执行路线快照另行处理。"""
import hashlib
import json
from decimal import Decimal
from copy import copy


def _snapshot_value(step, field):
    """取快照字段值。

    工作中心 2026-11-20 从字符串改成 FK（WorkCenter 主数据）。快照**刻意仍存
    名字字符串**，不存 pk —— 理由：
      1. 历史工单的 route_snapshot 里 work_center 本来就是字符串，存名字才能
         让新旧快照同构、指纹口径不变（改 FK 不该让老工单指纹全变）；
      2. 读追溯面板时直接显示名字，不用再查一次主数据。
    """
    if field == 'work_center':
        return step.work_center.name if step.work_center_id else ''
    return getattr(step, field)


def snapshot_steps(steps):
    fields = (
        'id', 'seq', 'name', 'workshop', 'work_center', 'operation_id',
        'default_machine_id', 'std_hours', 'std_rate', 'qc_required',
        'output_product_id', 'output_warehouse_id', 'output_mode',
    )
    return [
        {field: format(Decimal(value).normalize(), 'f') if field in ('std_hours', 'std_rate') else value
         for field in fields for value in (_snapshot_value(step, field),)}
        for step in sorted(steps, key=lambda step: (step.seq, step.pk))
    ]


def route_signature(steps):
    payload = json.dumps(snapshot_steps(steps), sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def execution_step(dispatch):
    """以工单快照重建当前工序的执行字段；无快照的旧工单仍用原工序。"""
    step = dispatch.step
    snapshot = dispatch.work_order.route_snapshot
    if step is None or not snapshot:
        return step
    row = next((entry for entry in snapshot.get('steps', [])
                if entry.get('id') == step.pk), None)
    if row is None:
        raise ValueError('派工单的工序不在工单已固定的工艺路线中，请核对派工配置。')
    frozen = copy(step)
    frozen._state = copy(step._state)
    frozen._state.fields_cache = dict(step._state.fields_cache)
    # work_center 在快照里是名字字符串（见 _snapshot_value），而模型字段 2026-11-20
    # 起是 FK；直接 setattr 字符串会把 "包装台" 当成 pk 写进 work_center_id。
    # 它不参与任何执行判定（倒扣看 operation、产出看 output_*），跳过即可 ——
    # frozen 从 step 拷贝，已带当前主数据的 work_center 对象。
    for field, value in row.items():
        if field in ('id', 'work_center'):
            continue
        setattr(frozen, field, Decimal(value) if field in ('std_hours', 'std_rate') else value)
    return frozen
