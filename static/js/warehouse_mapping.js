// WMS reports physical positions in mapping.expected and the full lattice in stats.total.
// Compare the published holes by coordinate, since equal counts can hide a moved gap.
const dimensions = ['cols', 'rows', 'levels', 'depths'];
const changed = '立库参数已变化，请重新载入参数并发布。';
const invalid = '库位映射数据不完整，请刷新重试。';
const count = value => Number.isSafeInteger(value) && value >= 0;
export const slotStates = {
 free: '空闲', used: '占用', locked: '锁定', damaged: '损坏停用',
 unregistered: '未建档', absent: '物理预留'
};

export async function readWarehouseGrid(snapshot, node, get) {
 const sizes = dimensions.map(k => snapshot[k]);
 if (!snapshot.library || !sizes.every(v => count(v) && v > 0) || !count(snapshot.revision))
  throw Error('已发布的立库结构参数无效，请重新发布。');
 const total = sizes.reduce((a,b) => a*b, 1);
 if (total > 20000) throw Error('立库超过 20000 格，请分区查看。');
 if (!node?.params || ['cols', 'rows', 'levels'].some(k => Number(node.params[k]) !== snapshot[k]))
  throw Error(changed);

 // The grid carries its own revision. Check it against the mapping read *after* the grid.
 const library = encodeURIComponent(snapshot.library);
 const grid = await get('/api/v1/wms/asrs/grid/?library=' + library + '&all=1');
 const {library: rack, stats, layers} = grid;
 if (rack?.code !== snapshot.library || rack.rack_revision !== snapshot.revision ||
     dimensions.some(k => rack[k] !== snapshot[k])) throw Error(changed);
 if (stats?.total !== total || !Array.isArray(layers) || layers.length !== snapshot.levels)
  throw Error(invalid);
 const mapping = await get('/api/v1/wms/asrs/canvas-mapping/?library=' + library);
 if (mapping.library !== snapshot.library || mapping.revision !== snapshot.revision) throw Error(changed);
 if (!['expected','matched','missing','duplicates','outside','code_mismatch'].every(k => count(mapping[k])))
  throw Error(invalid);
 if (mapping.duplicates) throw Error('存在重复库位坐标，请处理后重试。');
 if (mapping.outside) throw Error('有 ' + mapping.outside + ' 个库位位于预留位置或货架范围外，请核对库位。');
 if (mapping.expected + (stats.absent ?? 0) !== total ||
     mapping.matched + mapping.missing !== mapping.expected || mapping.missing !== stats.unregistered)
  throw Error('库位配置在读取期间发生变化，请刷新后重试。');

 const gaps = new Set((snapshot.excluded_slots ?? []).map(coord => coord.join(',')));
 if (gaps.size !== (stats.absent ?? 0)) throw Error(changed);
 const slots = new Map(), seen = new Set();
 for (const {layer, cells} of layers) {
  if (!Array.isArray(cells)) throw Error(invalid);
  for (const cell of cells) {
   const {row, col, depth, code, state} = cell;
   const coord = [row, col, layer, depth].join(',');
   if (![col,row,layer,depth].every((v,i) => count(v) && v > 0 && v <= sizes[i]) ||
       seen.has(coord) || !code || slots.has(code) || !Object.hasOwn(slotStates, state)) throw Error(invalid);
   if (cell.layout_conflict) throw Error('预留位置仍有真实库位，请核对库存与库位。');
   if (gaps.has(coord) !== (state === 'absent')) throw Error(changed);
   seen.add(coord);
   slots.set(code, {cell, layer, index: slots.size});
  }
 }
 if (slots.size !== total) throw Error(invalid);
 return {grid, slots, mapping};
}

export function rackSummary({grid, mapping}) {
 const stats = grid.stats;
 const warnings = mapping.code_mismatch ? '\n编码差异 ' + mapping.code_mismatch + ' · 按实际库位编码查询' : '';
 return '已匹配 ' + mapping.matched + ' / ' + mapping.expected + ' · 未建档 ' + mapping.missing +
  '\n空闲 ' + stats.free + ' · 占用 ' + stats.used + ' · 锁定 ' + stats.locked +
  (stats.damaged == null ? '' : ' · 损坏停用 ' + stats.damaged) +
  '\n规划格数 ' + stats.total + ' · 物理预留 ' + (stats.absent ?? 0) + warnings +
  '\n货格位置为示意，未按现场校准';
}
