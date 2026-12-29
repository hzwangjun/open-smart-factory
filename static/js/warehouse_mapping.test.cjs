const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const source = fs.readFileSync(__dirname + '/warehouse_mapping.js');
const api = import('data:text/javascript;base64,' + source.toString('base64'));

function example() {
 const snapshot = {library:'stacker_a', cols:26, rows:2, levels:5, depths:2, revision:2, excluded_slots:[[1,1,1,1]]};
 const mapping = {library:'stacker_a', expected:519, matched:519, missing:0, duplicates:0, outside:0, code_mismatch:0, revision:2};
 const stats = {total:520, free:519, locked:0, used:0, damaged:0, absent:1, unregistered:0};
 const grid = {library:{...snapshot, code:snapshot.library, rack_revision:snapshot.revision}, stats, layers:[]};
 for (let layer=1;layer<=5;layer++) {
  const cells=[];
  for (let row=1;row<=2;row++) for (let col=1;col<=26;col++) for (let depth=1;depth<=2;depth++) {
   const code = [row,col,layer,depth].join('-');
   cells.push({row,col,depth,code,state:code==='1-1-1-1'?'absent':'free'});
  }
  grid.layers.push({layer,cells});
 }
 const node = {params:{cols:26,rows:2,levels:5}};
 const calls = [];
 async function get(url) {
  calls.push(url);
  if (url==='/api/v1/wms/asrs/grid/?library=stacker_a&all=1') return grid;
  assert.equal(url,'/api/v1/wms/asrs/canvas-mapping/?library=stacker_a');
  return mapping;
 }
 return {snapshot, node, grid, mapping, calls, read:async () => (await api).readWarehouseGrid(snapshot,node,get)};
}

test('520 planned cells, 519 matched and one physical gap render together', async () => {
 const f = example(), result = await f.read(), text = (await api).rackSummary(result);
 assert.equal(result.slots.size,520);
 assert.equal(result.slots.get('1-1-1-1').cell.state,'absent');
 assert.equal(result.slots.get('2-26-5-2').index,519);
 assert.match(text,/已匹配 519 \/ 519/);
 assert.match(text,/物理预留 1/);
 assert.equal(f.calls.length,2);
});

test('unregistered, locked and damaged cells are not reported as free', async () => {
 const f = example(), {grid,mapping} = f;
 Object.assign(mapping,{matched:518,missing:1,code_mismatch:1});
 Object.assign(grid.stats,{free:516,unregistered:1,locked:1,damaged:1});
 const cells = grid.layers[0].cells;
 cells[1].state = 'unregistered';
 cells[2].state = 'locked';
 cells[3].state = 'damaged';
 cells[3].code = 'WMS-actual';
 const result = await f.read(), text = (await api).rackSummary(result);
 assert.equal(result.slots.get('WMS-actual').cell.state,'damaged');
 assert.match(text,/已匹配 518 \/ 519 · 未建档 1/);
 assert.match(text,/空闲 516 · 占用 0 · 锁定 1 · 损坏停用 1/);
 assert.match(text,/编码差异 1/);
});

test('regular racks still work with layout and damage flags off', async () => {
 const f = example();
 delete f.snapshot.excluded_slots;
 delete f.grid.stats.absent;
 delete f.grid.stats.damaged;
 f.mapping.matched = f.mapping.expected = f.grid.stats.free = 520;
 f.grid.layers[0].cells[0].state = 'free';
 assert.match((await api).rackSummary(await f.read()),/已匹配 520 \/ 520/);
});

for (const [name,mutate,error] of [
 ['different grid revision', f=>f.grid.library.rack_revision++, /参数已变化/],
 ['changed during read', f=>f.mapping.revision++, /参数已变化/],
 ['wrong rack', f=>f.mapping.library='other', /参数已变化/],
 ['colliding locations', f=>f.mapping.duplicates++, /重复库位/],
 ['outside rack', f=>f.mapping.outside++, /货架范围外/],
 ['gap still occupied', f=>f.grid.layers[0].cells[0].layout_conflict=true, /预留位置仍有/],
 ['same gap count at a different coordinate', f=>f.snapshot.excluded_slots=[[1,1,1,2]], /参数已变化/],
 ['stale slot counts', f=>f.mapping.expected++, /读取期间/],
 ['grid missing a cell', f=>f.grid.layers[0].cells.pop(), /不完整/],
 ['duplicate coordinates in grid', f=>f.grid.layers[0].cells[1].depth=1, /不完整/],
 ['geometry changed on canvas', f=>f.node.params.rows++, /参数已变化/],
 ['too large', f=>f.snapshot.depths=100, /超过 20000/]
]) test('reject ' + name, async () => {
 const f = example();
 mutate(f);
 await assert.rejects(f.read(),error);
 if (name==='too large') assert.equal(f.calls.length,0);
});
