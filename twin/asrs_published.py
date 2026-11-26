"""Read only the warehouse screen's published rack appearance snapshot."""
import math
import re

from .models import TwinScreenScene


def validate_layout(value, rack):
    """校验方向/偏移配置。``None`` = 非法；缺省值 = 合法但没配。

    公开名从 `_published_layout` 改来（2026-11，v1.12）：库级外观
    （`wms/asrs_appearance.py`）要校验同一份结构，而"校验规则抄一份"就是
    第二套真相 —— 迟早出现"库级能存、发布态拒绝"这种不报错的分叉。
    """
    empty = {'column_reverse': False, 'row_reverse': False,
             'depth_reverse': False, 'offsets': {}}
    if value is None:
        return empty
    if not isinstance(value, dict) or set(value) != set(empty):
        return None
    if any(type(value[k]) is not bool for k in ('column_reverse', 'row_reverse', 'depth_reverse')):
        return None
    offsets = value['offsets']
    if not isinstance(offsets, dict) or len(offsets) > 200:
        return None
    for key, xyz in offsets.items():
        if not isinstance(key, str) or not re.fullmatch(r'[1-9]\d{0,5},[1-9]\d{0,5},[1-9]\d{0,5},[1-9]\d{0,5}', key):
            return None
        if any(n > bound for n, bound in zip(map(int, key.split(',')), (rack.rows, rack.cols, rack.levels, rack.depths))):
            return None
        if not isinstance(xyz, list) or len(xyz) != 3 or any(type(n) not in (int, float) or not math.isfinite(n) or abs(n) > 10 for n in xyz):
            return None
    return value


def published_rack_style(rack, visible_assets):
    """Return a rack's published appearance, or None if it cannot be resolved.

    The caller must provide its scoped asset queryset. WMS geometry and inventory
    remain authoritative; this function never writes either of them.
    """
    screen = (TwinScreenScene.objects.filter(
        target='warehouse', version__status='published',
        version__import_confirmed=True, version__asset__in=visible_assets,
        version__asset__is_active=True,
    ).select_related('version').first())
    if not screen:
        return None
    version = screen.version
    job = version.jobs.filter(status='succeeded').order_by('-id').first()
    params = job.params if job and isinstance(job.params, dict) else {}
    snapshots = params.get('asrs_snapshots')
    document = params.get('editor_document')
    if not isinstance(snapshots, dict) or not isinstance(document, dict):
        return None
    nodes = document.get('nodes')
    if not isinstance(nodes, list):
        return None
    matches = []
    for node in nodes:
        if not isinstance(node, dict) or node.get('kind') != 'asrs':
            continue
        snapshot = snapshots.get(node.get('id'))
        if not isinstance(snapshot, dict) or snapshot.get('rack_id') != rack.pk or snapshot.get('library') != rack.library:
            continue
        matches.append((node, snapshot))
    # A rack placed twice has no unambiguous screen-wide appearance.
    if len(matches) > 1:
        return {'version_id': version.pk, 'version_no': version.version_no,
                'ambiguous': True, 'structure_mismatch': True}
    if not matches:
        return None
    node, snapshot = matches[0]
    color = node.get('color')
    style = node.get('asrs_style') or {}
    if not isinstance(style, dict):
        return None
    beam_color = style.get('beam_color', '#df9f46')
    thickness = style.get('beam_thickness', .08)
    if not all(isinstance(c, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', c) for c in (color, beam_color)):
        return None
    if type(thickness) not in (int, float) or not math.isfinite(thickness) or not .03 <= thickness <= .4:
        return None
    geometry = node.get('params')
    mismatch = (any(snapshot.get(k) != getattr(rack, k) for k in ('cols', 'rows', 'depths', 'levels'))
                or not isinstance(geometry, dict)
                or any(geometry.get(k) != snapshot.get(k) for k in ('cols', 'rows', 'levels')))
    layout = validate_layout(node.get('asrs_layout'), rack)
    mismatch = mismatch or layout is None
    from django.conf import settings
    if getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False):
        from wms.models import AsrsRackSlotLayout
        current = AsrsRackSlotLayout.objects.filter(rack=rack).values_list('excluded_slots', flat=True).first()
        mismatch = mismatch or snapshot.get('excluded_slots', []) != (current if current is not None else [])
    return {'version_id': version.pk, 'version_no': version.version_no,
            'node_id': node['id'], 'color': color, 'beam_color': beam_color,
            'beam_thickness': thickness, 'asrs_layout': layout, 'structure_mismatch': mismatch,
            'ambiguous': False}
