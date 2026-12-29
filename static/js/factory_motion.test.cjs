const assert = require('node:assert/strict');
const {test} = require('node:test');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');

// Use the same offline Three.js build as the screens, without an npm dependency.
const three = import('data:text/javascript;base64,' +
 readFileSync(join(__dirname, '../vendor/three/three.module.min.js')).toString('base64'));
const source = readFileSync(join(__dirname,'factory_motion.js'),'utf8');
const factory = new Function('THREE',source
 .replace("import * as THREE from 'three';",'')
 .replace('export function createFactoryMotion','return function createFactoryMotion'));

async function example(count=2,links=[[1,2]],depth=41) {
 const THREE = await three;
 const root = new THREE.Group(), anchor = new THREE.Group();
 root.position.set(20,4,-37);root.rotation.y=.4;root.scale.setScalar(1.3);
 root.add(anchor);
 anchor.userData.canvas_id='shop';
 anchor.position.set(13,.12,0);
 const nodes=[{id:'shop',params:{width:24,height:.08,depth},navigation:{role:'workshop'}}];
 for(let i=0;i<count;i++) {
  const item = new THREE.Group(),id='m'+(i+1);
  const body = new THREE.Mesh(new THREE.BoxGeometry(7,2,2.5));
  body.position.y=1;item.add(body);item.userData.canvas_id=id;
  // The control box protrudes past the bed in industrial_geometry.parts.
  const panel=new THREE.Mesh(new THREE.BoxGeometry(.91,1,.15));
  panel.position.set(2.45,1.1,1.5);item.add(panel);
  const cols=Math.min(3,count),rows=Math.ceil(count/cols);
  item.position.set((i%cols-(cols-1)/2)*7.6,.08,(Math.floor(i/cols)-(rows-1)/2)*Math.min(5,depth/rows));
  anchor.add(item);
  nodes.push({id,parent_id:'shop',kind:'laminator',name:'演示机台'+(i+1),navigation:{role:'device'}});
 }
 const edges=links.map(([a,b])=>({type:'material',source:'canvas:m'+a,target:'canvas:m'+b}));
 const documentData={nodes,process:{elements:{edges}}};
 return {anchor,documentData,play:()=>factory(THREE)({anchor,documentData})};
}

test('新工单按工序方向取料、越过机台、上料，回放和反向跳转不改变轨迹',async()=>{
 const {play}=await example(2,[[2,1]]);
 const {duration,group,seek}=play();
 const item=group.getObjectByName('演示工件');
 assert.match(seek(-1),/模拟工单 · 按工序 · 1\/2 演示机台2 加工/);
 assert.equal(item.position.x,3.8);
 const deck=item.position.y;
 const halfway=(duration-1.4)/2;
 assert.match(seek(halfway),/演示机台2 → 演示机台1 转运/);
 const middle=item.position.clone();
 assert.ok(item.position.y>2.08);
 assert.ok(Math.abs(item.position.x)<1e-6);
 assert.match(seek(duration+4),/2\/2 演示机台1 完工/);
 assert.equal(item.position.x,-3.8);
 assert.equal(item.position.y,deck);
 seek(halfway);
 assert.deepEqual(item.position,middle);
 let previous=item.position.clone();
 for(let t=halfway+.02;t<=duration;t+=.02) {
  seek(t);
  assert.ok(previous.distanceTo(item.position)<=.060001,'转运不应出现跳帧或瞬移');
  previous.copy(item.position);
 }
});

test('仅使用同车间机台，分支和返工环选择一条有向路径',async()=>{
 const {play}=await example(4,[[2,3],[2,4],[3,2],[1,2],[3,99]]);
 const {seek,duration}=play();
 assert.match(seek(0),/示例支路 · 1\/3 演示机台1/);
 assert.match(seek(duration),/3\/3 演示机台3 完工/);
});

test('无连线、单机和隐藏机台不虚构正式工序或显示隐藏对象',async()=>{
 const {anchor,play}=await example(2,[]);
 anchor.children[0].visible=false;
 const {seek,duration,dispose}=play();
 assert.match(seek(0),/按设备顺序 · 1\/1 演示机台2/);
 assert.match(seek(duration),/完工/);
 dispose();
 anchor.children[1].visible=false;
 assert.throws(play,/没有可演示/);
});

test('释放临时模型和 GIS 克隆材质，不改变原有机台、绑定或图层',async()=>{
 const {anchor,documentData,play}=await example();
 const children=anchor.children.slice(),before=structuredClone(documentData);
 const original=children.map(n=>n.position.clone());
 const {group,duration,seek,dispose}=play();
 assert.equal(group.parent,anchor);
 let count=0;
 const mesh=group.children[0];
 mesh.geometry.addEventListener('dispose',()=>count++);
 mesh.material.addEventListener('dispose',()=>count++);
 mesh.material=mesh.material.clone();
 mesh.material.addEventListener('dispose',()=>count++);
 seek(duration*.8);dispose();dispose();
 assert.equal(count,3);
 assert.equal(seek(0),'');
 assert.deepEqual(documentData,before);
 assert.equal(group.parent===null,true,'演示分组应从原车间移除');
 assert.equal(anchor.children.length,children.length);
 assert.ok(anchor.children.every((child,index)=>child===children[index]));
 assert.deepEqual(children.map(n=>n.position),original);
});

test('满配十二台淋膜机可使用窄停靠位，超出空间时拒绝启动且无残留',async()=>{
 const {play}=await example(12,[],13);
 const animation=play();
 assert.match(animation.seek(animation.duration),/12\/12 演示机台12 完工/);
 animation.dispose();
 const {anchor,documentData,play:bad}=await example(1,[]);
 documentData.nodes[0].params.width=7;
 documentData.nodes[0].params.depth=2.5;
 assert.throws(bad,/上下料空间/);
 assert.equal(anchor.children.length,1);
});
