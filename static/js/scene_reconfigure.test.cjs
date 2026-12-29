const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const source=file=>fs.readFileSync(require('node:path').join(__dirname,file+'.js'),'utf8');
const moduleURL=code=>'data:text/javascript;base64,'+Buffer.from(code).toString('base64');
const helpers=import(moduleURL(source('scene_reconfigure').replace('./scene_connections.js',moduleURL(source('scene_connections')))));
function scene(prefix,amount){
 const nodes=[];
 function add(id,role,kind,parent,x){
  const n={id:prefix+id,kind,name:id,navigation:{role},parent_id:parent?prefix+parent:null,position:[x,0,1],params:{},rotation:0};
  nodes.push(n);return n;
 }
 add('site','site','floor',null,0);
 add('b','building','building','site',0).params.height=5;
 add('f','floor','floor','b',0);
 add('room','workshop','floor','f',0);
 for(let i=1;i<=amount;i++)add('m'+i,'device','cnc','room',i-amount);
 return {name:'示例',nodes};
}
function wire(doc){
 const [a,b]=doc.nodes.slice(-2);
 doc.process={layers:[],elements:{nodes:[],edges:[
  {id:'canvas:line',type:'material',src:'manual',source:'canvas:'+a.id,target:'canvas:'+b.id}
 ]}};
}
test('增加机台后保留手动偏移、名称、数据绑定、规则及原工序',async()=>{
 const {reconcileLayout}=await helpers;
 const original=scene('a',2);wire(original);
 const device=original.nodes.at(-1);
 Object.assign(device,{binding:{kind:'machine',id:23},name:'精加工机台',behaviors:[{property:'running'}]});
 device.position[0]+=1.25;
 const {result,added,removed,lost}=reconcileLayout(original,scene('b',2),scene('c',3));
 assert.deepEqual([added.length,removed.length,lost],[1,0,0]);
 assert.deepEqual(result.nodes[5],{...device,position:[.25,0,1]});
 assert.equal(result.nodes[6].parent_id,'aroom');
 assert.equal(original.nodes[5].position[0],1.25);
 assert.equal(result.process.elements.edges[0].target,'canvas:am2');
 const again=reconcileLayout(result,scene('d',3),scene('e',3));
 assert.deepEqual(again.result,result);
});
test('缩减设备只清理受影响的线，保留独立组态元素',async()=>{
 const {reconcileLayout}=await helpers;
 const current=scene('a',2);wire(current);
 current.process.elements.nodes.push({id:'step1',src:'route'});
 const {result,lost,removed}=reconcileLayout(current,scene('b',2),scene('c',1));
 assert.equal(removed[0].id,'am2');assert.equal(lost,1);
 assert.deepEqual(result.process.elements.nodes,[{id:'step1',src:'route'}]);
 assert.equal(current.process.elements.edges.length,1);
});
test('移除后仍有关联子组件或底图则拒绝调整',async()=>{
 const {reconcileLayout}=await helpers;
 const original=scene('a',2);
 original.nodes.push({id:'part',parent_id:'am2',kind:'model',position:[1,0,2]});
 assert.throws(()=>reconcileLayout(original,scene('b',2),scene('c',1)),/手动添加/);
 original.nodes.pop();original.gis={basemaps:[{parent_id:'am2'}]};
 assert.throws(()=>reconcileLayout(original,scene('b',2),scene('c',1)),/底图/);
});
test('重复套用模板只连接各副本内部组件，不带入真实台账',async()=>{
 const {appendConnections}=await helpers;
 const template=scene('a',2);wire(template);template.logic={ledger:[{ref:{id:123}}]};
 const target={nodes:[]};
 for(const prefix of ['b','c']){
  const copy=scene(prefix,2).nodes;target.nodes.push(...copy);
  appendConnections(target,template,copy,()=>prefix);
 }
 assert.deepEqual(target.process.elements.edges.map(e=>[e.source,e.target]),[
  ['canvas:bm1','canvas:bm2'],['canvas:cm1','canvas:cm2']]);
 assert.equal(target.logic,undefined);
});
