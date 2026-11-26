"""Validate physical gaps in an otherwise regular rack grid."""


def validate_exclusions(value, rows, cols, levels, depths):
    """Return sorted unique coordinates, rejecting malformed or out-of-range gaps."""
    if not isinstance(value, list) or len(value) > 20000:
        raise ValueError('不存在的格口须为列表，最多 20000 个')
    bounds = (rows, cols, levels, depths)
    if any(type(n) is not int or n < 1 for n in bounds):
        raise ValueError('立库参数无效')
    result = set()
    for item in value:
        if (not isinstance(item, list) or len(item) != 4 or
                any(type(n) is not int or n < 1 or n > limit
                    for n, limit in zip(item, bounds))):
            raise ValueError('格口坐标无效或超出立库范围')
        coord = tuple(item)
        if coord in result:
            raise ValueError('格口坐标重复')
        result.add(coord)
    return [list(coord) for coord in sorted(result)]


def preview_or_apply(rack_id, revision, exclusions, *, apply=False):
    """Apply one complete layout atomically with its WMS location changes."""
    from django.db import transaction
    from django.db.models import F
    from .asrs_spec import rack_from_config
    from .models import AsrsRackConfig, AsrsRackSlotLayout
    from .services import sync_asrs_locations

    with transaction.atomic():
        rack = AsrsRackConfig.objects.select_for_update().get(pk=rack_id, is_active=True)
        if type(revision) is not int or revision != rack.revision:
            raise ValueError('立库参数已更新，请刷新后重试')
        excluded = validate_exclusions(exclusions, rack.rows, rack.cols, rack.levels, rack.depths)
        spec = rack_from_config(rack)
        spec['excluded_slots'] = excluded
        report = sync_asrs_locations([spec], apply=apply, delete_removed=True, guard_inventory=True)
        if apply:
            AsrsRackSlotLayout.objects.update_or_create(rack=rack, defaults={'excluded_slots': excluded})
            AsrsRackConfig.objects.filter(pk=rack.pk).update(revision=F('revision') + 1)
        return report
