"""Snapshot rack geometry for a future versioned canvas component."""
from wms.asrs_spec import rack_from_config
import copy


def rack_snapshot(config):
    """Copy immutable geometry and source revision; never copy mutable stock."""
    rack = rack_from_config(config)
    keys = ('library', 'zone', 'short', 'kind', 'cols', 'rows', 'depths',
            'levels', 'aisles', 'w', 'd', 'h', 'x', 'y')
    result = {'schema': 1, 'rack_id': config.pk, 'revision': config.revision,
              'name': config.name, **{key: rack[key] for key in keys}}
    if 'excluded_slots' in rack:
        result['excluded_slots'] = rack['excluded_slots']
    return result


def snapshot_for_node(config, node):
    snapshot = rack_snapshot(config)
    if 'excluded_slots' in snapshot:
        if 'excluded_slots' in node and node['excluded_slots'] != snapshot['excluded_slots']:
            raise ValueError('格口草稿与已应用的立库结构不一致，请先预览并应用到库位')
        node['excluded_slots'] = copy.deepcopy(snapshot['excluded_slots'])
    return snapshot
