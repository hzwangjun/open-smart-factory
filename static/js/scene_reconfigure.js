// Derive the editable slots from the existing hierarchy, without maintaining a
// second set of counts alongside the canvas. Room order survives redistribution
// over buildings/floors. Device ordinals are local to a room, never global.
import {syncConnections} from './scene_connections.js';

const kinds={device:'general',cnc:'machining',bag_machine:'bag',laminator:'coating'};
const role=n=>n.navigation?.role;
export function readLayout(doc){
 const nodes=doc?.nodes||[];
 const sites=nodes.filter(n=>role(n)==='site'&&!n.parent_id&&n.kind==='floor');
 if(sites.length!==1)return null;
 const site=sites[0],slots=new Map([['site',site]]);
 const children=(parent,type)=>nodes.filter(n=>n.parent_id===parent.id&&role(n)===type);
 const buildings=children(site,'building');
 const floors=buildings.map(b=>children(b,'floor'));
 if(floors.some(list=>!list.length||list.length!==floors[0].length))return null;
 const floorIds=new Set();
 buildings.forEach((b,i)=>{
  slots.set('building/'+i,b);
  floors[i].forEach((f,j)=>{floorIds.add(f.id);slots.set('floor/'+i+'/'+j,f);});
 });
 const rooms=nodes.filter(n=>role(n)==='workshop'&&floorIds.has(n.parent_id));
 if(buildings.length&&!rooms.length)return null;
 let industry;
 const counts=rooms.map((room,i)=>{
  slots.set('room/'+i,room);
  const devices=children(room,'device').filter(n=>Object.hasOwn(kinds,n.kind));
  devices.forEach((device,j)=>{
   industry??=kinds[device.kind];
   slots.set('device/'+i+'/'+j,device);
  });
  return devices.length;
 });
 const racks=nodes.filter(n=>n.parent_id===site.id&&n.kind==='asrs'&&n.asrs_rack_id);
 const rack=racks.find(n=>nodes.some(c=>c.parent_id===n.id&&c.kind==='asrs_gate'))||racks[0];
 if(!buildings.length&&!rack)return null;
 if(rooms.some(n=>n.kind!=='floor')||buildings.some(n=>n.kind!=='building'))return null;
 let dock;
 if(rack){
  const peripherals=nodes.filter(n=>n.parent_id===rack.id);
  slots.set('rack/'+rack.asrs_rack_id,rack);
  const ports={inlets:0,outlets:0};
  const first=peripherals.find(n=>n.kind==='asrs_gate');
  const line=peripherals.find(n=>n.kind==='conveyor');
  for(const n of peripherals){
   const match=/^(入库|出库)(\d+)号(口|输送线)$/.exec(n.name);
   if(match&&['conveyor','asrs_gate'].includes(n.kind)){
    if(n.kind==='asrs_gate')ports[match[1]==='入库'?'inlets':'outlets']++;
    slots.set('rack/'+rack.asrs_rack_id+'/'+n.name,n);
   }else if(['forklift','stacker'].includes(n.kind)&&n.name.startsWith('示例')){
    slots.set('rack/'+rack.asrs_rack_id+'/'+n.kind,n);
   }
  }
  if(peripherals.some(n=>['asrs_gate','conveyor'].includes(n.kind)&&![...slots.values()].includes(n)))return null;
  dock={...ports,length:line?.params.length||0,side:first&&first.position[2]<rack.position[2]?-1:1,
   forklift:peripherals.some(n=>n.kind==='forklift'&&n.name.startsWith('示例'))};
 }
 const plant=buildings.length?{name:doc.name,industry:industry||'general',buildings:buildings.length,
  floors:floors[0].length,floorHeight:buildings[0].params.height/floors[0].length,
  workshops:rooms.length,counts,devices:counts.reduce((a,b)=>a+b,0)}:null;
 return {plant,rack,dock,rooms,slots};
}

// Compare old and new generated positions. A manual offset is a difference
// from the old automatic layout, so applying the same plan twice never drifts.
export function reconcileLayout(doc,base,generated){
 const current=readLayout(doc),defaults=readLayout(base),next=readLayout(generated);
 if(!current||!defaults||!next)throw Error('无法识别模型层级，请检查楼栋、车间和出入口。');
 const result=structuredClone(doc),remap=new Map(),kept=new Set(),shifts=new Map();
 const original=new Map(result.nodes.map(n=>[n.id,n]));
 const added=[];
 const names=new Set(result.nodes.map(n=>n.name));
 for(const [key,fresh] of next.slots){
  const old=current.slots.get(key),prior=defaults.slots.get(key);
  if(!old){
   if(key.startsWith('device/')){
    const prefix=fresh.name.replace(/\d+$/,'');let serial=1;
    while(names.has(fresh.name))fresh.name=prefix+(serial++);
    names.add(fresh.name);
   }
   added.push(fresh);continue;
  }
  const node=original.get(old.id);
  kept.add(node.id);remap.set(fresh.id,node.id);
  const delta=fresh.position.map((v,i)=>v-(prior||old).position[i]);
  node.position=old.position.map((v,i)=>Number((v+delta[i]).toFixed(5)));
  shifts.set(node.id,delta);
  if(key.startsWith('room/'))node.name=fresh.name;
  if(key==='site'){
   node.name=generated.name;node.scale=fresh.scale||[1,1,1];
  }
  if(!key.startsWith('device/')){
   for(const [k,v] of Object.entries(fresh.params)){
    if(!prior||v!==prior.params[k]||key==='site')node.params[k]=v;
   }
   if(fresh.kind==='conveyor'&&prior)node.rotation+=fresh.rotation-prior.rotation;
  }
  if(fresh.kind==='asrs'&&fresh.asrs_revision!==old.asrs_revision){
   throw Error('立库参数已更新，请先选中立库并重新载入参数。');
  }
 }
 const managed=new Set([...current.slots.values()].map(n=>n.id));
 const removed=result.nodes.filter(n=>managed.has(n.id)&&!kept.has(n.id));
 const drop=new Set(removed.map(n=>n.id));
 result.nodes=generated.nodes.map(fresh=>{
  const node=original.get(remap.get(fresh.id))||fresh;
  const parent=remap.get(fresh.parent_id)||fresh.parent_id;
  if((node.zone_ref||node.floor_ref)&&node.parent_id!==parent)
   throw Error('实际空间已关联，请保留原楼层和车间归属，或先解除对应的空间关联。');
  node.parent_id=parent;
  return node;
 });
 for(const node of original.values()){
  if(managed.has(node.id))continue;
  let parent=node.parent_id;
  while(parent&&!managed.has(parent))parent=original.get(parent)?.parent_id;
  if(drop.has(parent))throw Error('要移除的区域还有手动添加的组件，请先调整它们的所属层级。');
  if(shifts.has(parent))node.position=node.position.map((v,i)=>v+shifts.get(parent)[i]);
  result.nodes.push(node);
 }
 if(result.nodes.length>256)throw Error('调整后超过 256 个组件，请减少设备数量。');
 if(result.gis?.basemaps.some(b=>drop.has(b.parent_id)))throw Error('要移除的区域还有底图，请先调整底图归属。');
 result.name=generated.name;
 syncConnections(result);
 const lost=(doc.process?.elements?.edges.length||0)-(result.process?.elements?.edges.length||0);
 return {result,removed,added,lost};
}

export function appendConnections(target,source,incoming,uuid){
 const ids=new Map(source.nodes.map((n,i)=>['canvas:'+n.id,'canvas:'+incoming[i].id]));
 const lines=(source.process?.elements?.edges||[]).filter(e=>e.src==='manual'&&e.id.startsWith('canvas:')
   &&ids.has(e.source)&&ids.has(e.target));
 if(!lines.length)return;
 target.process??={layers:[],elements:{nodes:[],edges:[]}};
 for(const e of lines)target.process.elements.edges.push({id:'canvas:'+uuid(),src:'manual',
  source:ids.get(e.source),target:ids.get(e.target),type:e.type,diagram_id:e.diagram_id});
 syncConnections(target);
}
