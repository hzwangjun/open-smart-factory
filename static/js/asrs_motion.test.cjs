const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const path=require('node:path');
const source=name=>readFileSync(path.join(__dirname,name),'utf8');
const url=src=>'data:text/javascript;base64,'+Buffer.from(src).toString('base64');
// Exercise the actual vendored Three.js in Node, without a DOM, renderer or build step.
const three=url(source('../vendor/three/three.module.min.js'));
const load=async file=>import(url(source(file).replace("from 'three'","from '"+three+"'")));
const modules=Promise.all([import(three),load('asrs_motion.js'),load('asrs_slots_overlay.js')]);

function rack(THREE,multi=false){
 const anchor=new THREE.Group();
 anchor.position.set(13,-4,26);anchor.rotation.y=1.21;
 const snapshot=multi?{kind:'multi',cols:68,rows:4,levels:12,depths:2}:
  {kind:'stacker',cols:13,rows:4,levels:5,depths:2};
 const {cols,rows,levels,depths}=snapshot;
 const spec={params:{cols,rows,levels,bay_width:(multi?53:17.6)/cols,layer_height:(multi?21:21.7)/levels,
  row_depth:multi?.96:2.4,aisle_width:1.5}};
 const layers=Array.from({length:levels},(_,i)=>{
  const cells=[];
  for(let row=1;row<=rows;row++)for(let col=1;col<=cols;col++)for(let depth=1;depth<=depths;depth++)
   cells.push({row,col,depth,state:'free'});
  return {layer:i+1,cells};
 });
 return {anchor,snapshot,spec,grid:{layers,library:snapshot}};
}
for(const multi of [false,true]){
 test((multi?'四向车':'堆垛机')+' · 接货、换层、落位和出库连续，倒放和循环一致',async()=>{
  const [THREE,{createRackMotion}]=await modules;
  const f=rack(THREE,multi),{anchor}=f;
  const line=new THREE.Group();line.userData={canvas_kind:'conveyor',cad_name:'入库1号输送线'};
  line.position.set(-3,.8,-11);line.rotation.y=-Math.PI/2;
  line.add(new THREE.Mesh(new THREE.BoxGeometry(5,.09,.9)));
  anchor.add(line);
  const m=createRackMotion(f),pallet=anchor.getObjectByName('演示托盘'),fork=anchor.getObjectByName('承载机构');
  const at=t=>{m.seek(t);return pallet.position.clone();};
  const start=at(0),phases=new Set();
  assert.ok(Math.abs(start.y-.845)<1e-5);
  assert.equal(start.x,-3);
  assert.ok(start.z<-12);
  let previous=start;
  for(let i=0;i<=1000;i++){
   const t=m.duration*i/1000;phases.add(m.seek(t));
   const p=pallet.position.clone();
   assert.ok(p.distanceTo(previous)<4*m.duration/1000,'相邻帧不能瞬移');
   assert.ok(p.distanceTo(at(m.duration-t))<1e-6,'出入库轨迹应可逆');
   previous=p;
  }
  assert.ok(phases.has('横移输送')&&phases.has('出库输送'));
  assert.ok(phases.has(multi?'提升机换层':'堆垛机水平行走'));
  assert.ok(phases.has(multi?'四向车切换纵向轮组':'货叉伸入货位'));
  assert.match(m.seek(m.duration/2),/模拟存放/);
  assert.ok(pallet.position.y>5);
  assert.ok(Math.abs(pallet.position.z-fork.position.z)>.6);
  assert.ok(start.distanceTo(at(m.duration))<1e-6);
  m.dispose();m.dispose();
  assert.deepEqual(anchor.children,[line]);
 });
}
test('方向、特殊偏移、物理预留和实占状态决定演示落位',async()=>{
 const [THREE,{createRackMotion},{makeRackSlots}]=await modules;
 const {anchor,snapshot,spec,grid}=rack(THREE);
 spec.asrs_layout={column_reverse:true,row_reverse:true,depth_reverse:true,offsets:{'1,2,3,1':[.1,.2,.05]}};
 for(const layer of grid.layers)for(const cell of layer.cells)cell.state='used';
 grid.layers[2].cells[2].state='free';grid.layers[2].cells[4].state='free';
 snapshot.excluded_slots=[[1,3,3,1]];
 const mesh=makeRackSlots(spec,snapshot,grid);anchor.add(mesh);
 const motion=createRackMotion({anchor,snapshot,spec});
 assert.match(motion.seek(motion.duration/2),/1排 2列 3层 1深/);
 const marker=anchor.getObjectByName('演示托盘'),matrix=new THREE.Matrix4();
 mesh.getMatrixAt(2*104+2,matrix);
 const pos=new THREE.Vector3().setFromMatrixPosition(matrix);
 assert.ok(Math.abs(marker.position.x-pos.x)<1e-6&&Math.abs(marker.position.z-pos.z)<1e-6);
 motion.dispose();
 snapshot.excluded_slots.push([1,2,3,1]);
 assert.throws(()=>createRackMotion({anchor,snapshot,spec}),/没有可演示/);
 assert.deepEqual(anchor.children,[mesh]);
});
test('四向车库 6528 格单层查看，刷新后还原原始矩阵、颜色和层级遮罩',async()=>{
 const [THREE,{createRackMotion},{makeRackSlots,updateRackSlots}]=await modules;
 const f=rack(THREE,true),{anchor,grid,spec,snapshot}=f;
 const mesh=makeRackSlots(spec,snapshot,grid);anchor.add(mesh);mesh.layers.enable(4);
 const deck=new THREE.Mesh();deck.userData.cad_name='deck_0_5';anchor.add(deck);
 const sample=new THREE.Group();sample.userData={canvas_kind:'stacker',cad_name:'示例堆垛机'};
 sample.add(new THREE.Mesh());anchor.add(sample);
 const motion=createRackMotion(f);
 assert.equal(sample.children[0].layers.mask,0);
 assert.throws(()=>motion.setLevel(13),/楼层/);
 motion.setLevel(5);
 assert.equal(deck.layers.mask,0);
 assert.equal(mesh.layers.mask,0);
 assert.equal(anchor.getObjectByName('演示分层').count,544);
 grid.layers[4].cells[2].state='locked';
 assert.ok(updateRackSlots(mesh,grid));
 const matrices=mesh.instanceMatrix.array.slice(),colors=mesh.instanceColor.array.slice();
 motion.seek(10);
 const c=new THREE.Color();anchor.getObjectByName('演示分层').getColorAt(2,c);
 const expected=new THREE.Color();mesh.getColorAt(544*4+2,expected);
 assert.ok(c.equals(expected));
 motion.setLevel(6);assert.equal(deck.layers.mask,1);
 motion.setLevel(0);assert.equal(mesh.layers.mask,17);
 assert.equal(anchor.getObjectByName('演示分层'),undefined);
 motion.setLevel(2);motion.dispose();
 assert.equal(mesh.layers.mask,17);
 assert.equal(deck.layers.mask,1);
 assert.equal(sample.children[0].layers.mask,1);
 assert.deepEqual(mesh.instanceMatrix.array,matrices);
 assert.deepEqual(mesh.instanceColor.array,colors);
});
test('拒绝模型版本与立库参数不一致的演示',async()=>{
 const [THREE,{createRackMotion}]=await modules;
 const f=rack(THREE);
 f.spec.params.cols++;
 assert.throws(()=>createRackMotion(f),/几何/);
 assert.equal(f.anchor.children.length,0);
});
