"""立库外观配置：库级的 2D/3D 画法配置（v1.12）。

## 这个模块为什么存在

外观（格口边框色、横梁色/粗细、方向与特殊位）原本只能从"已发布到仓库大屏的
场景版本"里读（`twin/asrs_published.py`）。那条链路要求生成 GLB、转换、确认、
审核、发布 —— 而 2D 库位网格与立库 3D 视图**根本不读 GLB**，它们读的是
`/api/v1/wms/asrs/grid/` 的几何与状态。改一个颜色绕一圈生成模型，是纯粹的成本。

所以外观下沉到 `wms.AsrsRackAppearance`，取值顺序由 `canvas_style_for()` 编排：
库级配置 → 已发布场景版本（兼容）→ None。

## 一条纪律：外观不参与"库位身份"

颜色、朝向、特殊位偏移都只影响**画哪儿**，不影响**是哪一格**。
`wms.Location` 的 row/col/layer/depth 与 code 一个字节都不动。
这与 `docs/asrs_component.md` 里 `asrs_layout` 的既有口径一致，别在新路径上改主意。
"""
import math
import re

from django.conf import settings

from twin.asrs_published import validate_layout, published_rack_style

DEFAULT_BEAM_COLOR = '#df9f46'
DEFAULT_BEAM_THICKNESS = 0.08
THICKNESS_MIN = 0.03
THICKNESS_MAX = 0.4
_HEX = re.compile(r'#[0-9a-fA-F]{6}')
GEOMETRY_KEYS = ('cols', 'rows', 'depths', 'levels')
#: 库区划分上限。12 段够表达"每区 3–5 列"的常规货架；再多就不是分区，是逐列上色。
MAX_ZONES = 12
ZONE_NAME_MAX = 24


def clean_zones(value, cols):
    """校验库区划分。返回 `(errors, zones)`；errors 非空即 400。

    ## 为什么要校验"不重叠"
    重叠的段在 2D 上是两条色带压在一起（后画的盖住前画的），在 3D 上更难看出来。
    结果就是"我设了 5 个区，屏上只有 4 个颜色" —— 一个不会报错、只能靠肉眼发现的缺陷。
    所以重叠直接拒，并要求调用方给出列区间。

    ## 为什么允许留空隙
    现场常有"1–6 列 A 区、7–9 列暂未划分"的情况。强行要求铺满会逼人给未划分区域
    编一个名字，那等于伪造数据。空隙保持底色，是诚实的画法。
    """
    if value in (None, ''):
        return [], []
    if not isinstance(value, list):
        return ['库区划分必须是数组'], []
    if len(value) > MAX_ZONES:
        return [f'库区最多 {MAX_ZONES} 段（当前 {len(value)} 段）'], []
    zones, errors = [], []
    for index, raw in enumerate(value, start=1):
        if not isinstance(raw, dict):
            errors.append(f'第 {index} 段库区格式不正确')
            continue
        if set(raw) - {'name', 'color', 'from_col', 'to_col'}:
            errors.append(f'第 {index} 段库区有无法识别的字段')
            continue
        name = str(raw.get('name') or '').strip()
        if not name or len(name) > ZONE_NAME_MAX:
            errors.append(f'第 {index} 段库区名称须为 1～{ZONE_NAME_MAX} 个字符')
            continue
        color = raw.get('color')
        if not isinstance(color, str) or not _HEX.fullmatch(color):
            errors.append(f'第 {index} 段库区颜色须为 #RRGGBB')
            continue
        bounds = []
        for key in ('from_col', 'to_col'):
            val = raw.get(key)
            if type(val) is not int:
                errors.append(f'第 {index} 段库区的起止列须为整数')
                bounds = None
                break
            bounds.append(val)
        if bounds is None:
            continue
        start, end = bounds
        if not (1 <= start <= end <= cols):
            errors.append(f'第 {index} 段库区须落在 1～{cols} 列内且起列不大于止列')
            continue
        zones.append({'name': name, 'color': color.lower(),
                      'from_col': start, 'to_col': end})
    if errors:
        return errors, []
    ordered = sorted(zones, key=lambda z: z['from_col'])
    for prev, cur in zip(ordered, ordered[1:]):
        if cur['from_col'] <= prev['to_col']:
            errors.append(
                f'库区「{prev["name"]}」（{prev["from_col"]}–{prev["to_col"]} 列）与'
                f'「{cur["name"]}」（{cur["from_col"]}–{cur["to_col"]} 列）重叠 —— '
                f'重叠段在屏上会互相盖住，只能看到一个颜色')
    return errors, ([] if errors else ordered)


def _empty_layout():
    return {'column_reverse': False, 'row_reverse': False,
            'depth_reverse': False, 'offsets': {}}


def appearance_row(rack):
    """`appearance` 出参（GET 用）；没配过返回 None。"""
    row = getattr(rack, 'appearance', None)
    if row is None:
        return None
    try:
        layout = validate_layout(row.asrs_layout, rack)
    except Exception:
        layout = None
    return {
        'color': row.color or '',
        'beam_color': row.beam_color or DEFAULT_BEAM_COLOR,
        'beam_thickness': row.beam_thickness,
        # 历史值万一不合法，出参给空布局而不是抛错：外观坏了不该让整页读不到库。
        'asrs_layout': layout if layout is not None else _empty_layout(),
        'geometry': row.geometry or {},
        'excluded_slots': row.excluded_slots or [],
        'zones': row.zones or [],
        'updated_at': row.updated_at.isoformat() if row.updated_at else None,
    }


def _current_exclusions(rack):
    if not getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False):
        return []
    from wms.models import AsrsRackSlotLayout
    value = (AsrsRackSlotLayout.objects.filter(rack=rack)
             .values_list('excluded_slots', flat=True).first())
    return list(value or [])


def _structure_mismatch(rack, row):
    geometry = row.geometry or {}
    if any(geometry.get(k) != getattr(rack, k) for k in GEOMETRY_KEYS):
        return True
    if getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False):
        return list(row.excluded_slots or []) != _current_exclusions(rack)
    return False


def canvas_style_for(rack):
    """`canvas_style` 的唯一组装点（网格响应与 canvas-style 端点共用）。

    ## 为什么 `source` 要出现在出参里

    两条路径给的字面值可能一模一样（库级配了 #df9f46，旧场景也是 #df9f46），
    但"这颜色在哪改"完全不同：一个在画布的外观面板，一个在整场景发布。
    前端与排障的人都要能分清，否则会出现"改了发布版本为什么不生效"这种
    各说一套的对话。`source` 就是那句话。
    """
    from wms.models import AsrsRackAppearance
    row = AsrsRackAppearance.objects.filter(rack=rack).first()
    if row is not None:
        layout = validate_layout(row.asrs_layout, rack)
        if layout is not None and _HEX.fullmatch(row.beam_color or DEFAULT_BEAM_COLOR):
            return {
                'version_id': None, 'version_no': None, 'node_id': None,
                'color': row.color or '',
                'beam_color': row.beam_color or DEFAULT_BEAM_COLOR,
                'beam_thickness': row.beam_thickness,
                'asrs_layout': layout,
                'zones': row.zones or [],
                'structure_mismatch': _structure_mismatch(rack, row),
                'ambiguous': False,
                'source': 'rack',
            }
        # 库级值不合法（历史数据被手改过）→ 落到兼容路径，不抛错、不白屏。
    from twin.runtime_views import assets_in_scope
    legacy = published_rack_style(rack, assets_in_scope()) if rack else None
    if legacy:
        legacy['source'] = 'scene'
        return legacy
    return None


def clean_appearance(rack, data):
    """校验并组装要落库的字段。返回 `(errors, values)`；errors 非空即 400。

    `geometry` / `excluded_slots` **不接受客户端传入**：它们是"这配色对哪版几何"
    的基准，让客户端说就等于让前端定义真相。服务端在保存时取当前值。
    """
    errors, values = [], {}
    if 'color' in data:
        color = data.get('color')
        if color in (None, ''):
            values['color'] = ''
        elif not isinstance(color, str) or not _HEX.fullmatch(color):
            errors.append('格口边框色须为 #RRGGBB，或留空表示用默认色')
        else:
            values['color'] = color.lower()
    if 'beam_color' in data:
        beam = data.get('beam_color')
        if not isinstance(beam, str) or not _HEX.fullmatch(beam):
            errors.append('横梁色须为 #RRGGBB')
        else:
            values['beam_color'] = beam.lower()
    if 'beam_thickness' in data:
        raw = data.get('beam_thickness')
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            errors.append('横梁粗细须为数字（米）')
        elif not math.isfinite(raw) or not (THICKNESS_MIN <= raw <= THICKNESS_MAX):
            errors.append(f'横梁粗细须在 {THICKNESS_MIN}～{THICKNESS_MAX} 米之间')
        else:
            values['beam_thickness'] = float(raw)
    if 'asrs_layout' in data:
        layout = validate_layout(data.get('asrs_layout'), rack)
        if layout is None:
            errors.append('方向或特殊位偏移不合法：偏移须在库范围内、单轴 −10～10 米、最多 200 项')
        else:
            values['asrs_layout'] = layout
    if 'zones' in data:
        zone_errors, zones = clean_zones(data.get('zones'), rack.cols)
        if zone_errors:
            errors.extend(zone_errors)
        else:
            values['zones'] = zones
    if errors:
        return errors, {}

    values['geometry'] = {k: getattr(rack, k) for k in GEOMETRY_KEYS}
    values['excluded_slots'] = _current_exclusions(rack)
    return [], values


def save_appearance(rack, values):
    from wms.models import AsrsRackAppearance
    defaults = {
        'color': values.get('color', ''),
        'beam_color': values.get('beam_color', DEFAULT_BEAM_COLOR),
        'beam_thickness': values.get('beam_thickness', DEFAULT_BEAM_THICKNESS),
        'asrs_layout': values.get('asrs_layout', _empty_layout()),
        'zones': values.get('zones', []),
    }
    # 只在传了几何基准时才覆盖（clean_appearance 总会给，但别依赖调用顺序）
    if 'geometry' in values:
        defaults['geometry'] = values['geometry']
    if 'excluded_slots' in values:
        defaults['excluded_slots'] = values['excluded_slots']
    row, _ = AsrsRackAppearance.objects.update_or_create(rack=rack, defaults=defaults)
    return row
