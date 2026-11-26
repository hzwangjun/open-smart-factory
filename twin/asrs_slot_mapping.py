"""Read-only matching between rack coordinates and WMS locations."""
from collections import defaultdict
from itertools import product

from wms.asrs_spec import location_code, rack_from_config
from wms.models import Location

MAX_SLOTS = 20000


def _locations(rack):
    config = rack_from_config(rack)
    return config, Location.objects.filter(library=rack.library, warehouse__code=config['_warehouse']).values('id', 'code', 'row', 'col', 'layer', 'depth')


def summarize_rack_slots(rack, *, snapshot=None, limit=20):
    """Summarize coordinate mapping; never infer ownership from a code prefix."""
    config, rows = _locations(rack)
    source = snapshot if snapshot is not None else config
    keys = ('rows', 'cols', 'levels', 'depths')
    if any(type(source.get(k)) is not int or source[k] < 1 for k in keys):
        raise ValueError('立库结构参数无效')
    total = source['rows'] * source['cols'] * source['levels'] * source['depths']
    if total > MAX_SLOTS:
        raise ValueError('立库超过 20000 格，请分区检查')
    from wms.asrs_slot_exclusions import validate_exclusions
    excluded = {tuple(coord) for coord in validate_exclusions(
        source.get('excluded_slots', []), *(source[k] for k in keys))}
    limit = max(0, min(int(limit), 100))
    by_coord = defaultdict(list)
    for row in rows:
        by_coord[(row['row'], row['col'], row['layer'], row['depth'])].append(row)
    counts = {'expected': total - len(excluded), 'matched': 0, 'missing': 0, 'duplicates': 0, 'outside': 0, 'code_mismatch': 0}
    examples = {key: [] for key in ('missing', 'duplicates', 'outside', 'code_mismatch')}
    for coord in product(*(range(1, source[k] + 1) for k in keys)):
        if coord in excluded:
            continue
        hits = by_coord.pop(coord, [])
        expected_code = location_code(source['zone'], *coord)
        detail = {'row': coord[0], 'col': coord[1], 'layer': coord[2], 'depth': coord[3], 'expected_code': expected_code}
        if not hits:
            key = 'missing'
        elif len(hits) != 1:
            key = 'duplicates'
            detail['location_ids'] = [hit['id'] for hit in hits]
        else:
            counts['matched'] += 1
            if hits[0]['code'] == expected_code:
                continue
            key = 'code_mismatch'
            detail.update(location_id=hits[0]['id'], actual_code=hits[0]['code'])
        counts[key] += 1
        if len(examples[key]) < limit:
            examples[key].append(detail)
    for hits in by_coord.values():
        for row in hits:
            counts['outside'] += 1
            if len(examples['outside']) < limit:
                examples['outside'].append({'location_id': row['id'], 'code': row['code'], 'row': row['row'], 'col': row['col'], 'layer': row['layer'], 'depth': row['depth']})
    return {'library': rack.library, 'revision': rack.revision, **counts, 'examples': examples, 'example_limit': limit}


def resolve_rack_slot(rack, row, col, layer, depth):
    """Resolve one coordinate within the current rack, without reading inventory."""
    config, rows = _locations(rack)
    coords = (row, col, layer, depth)
    if any(type(v) is not int or not 1 <= v <= config[k] for v, k in zip(coords, ('rows','cols','levels','depths'))):
        raise ValueError('库位坐标超出立库范围')
    hits = list(rows.filter(row=row, col=col, layer=layer, depth=depth)[:2])
    if list(coords) in config.get('excluded_slots', []):
        if hits:
            return {'status': 'conflict', 'location_id': None}
        return {'status': 'absent', 'location_id': None}
    if not hits:
        return {'status': 'missing', 'location_id': None}
    if len(hits) != 1:
        return {'status': 'duplicate', 'location_id': None}
    expected = location_code(config['zone'], *coords)
    return {'status': 'matched', 'location_id': hits[0]['id'], 'code': hits[0]['code'], 'code_mismatch': hits[0]['code'] != expected}

