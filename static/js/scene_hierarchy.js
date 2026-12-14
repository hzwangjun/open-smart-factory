import * as THREE from 'three';

export const levelRoles={site:'工厂',building:'楼栋',floor:'楼层',workshop:'车间',line:'产线',storage_zone:'库区',rack:'货架',device:'设备',location:'库位',module:'模块',part:'部件',custom:'自定义'};
export function descendants(nodes,ids){const result=new Set(ids);let previous=-1;while(previous!==result.size){previous=result.size;for(const n of nodes)if(result.has(n.parent_id))result.add(n.id);}return result;}
export function ordered(nodes,parent=null,depth=0){return nodes.filter(n=>(n.parent_id||null)===parent).flatMap(n=>[{node:n,depth},...ordered(nodes,n.id,depth+1)]);}
export function duplicateNodes(nodes,uuid,offset=[0,0,0],parent=null){const ids=new Map(nodes.map(n=>[n.id,uuid()]));return nodes.map(n=>{const copy=JSON.parse(JSON.stringify(n));delete copy.asrs_revision;delete copy.asrs_rack_id;if(copy.asrs_layout)copy.asrs_layout.offsets={};delete copy.position_mapping;delete copy.detached_machine_id;delete copy.zone_ref;delete copy.floor_ref;delete copy.building_ref;return {...copy,id:ids.get(n.id),parent_id:ids.get(n.parent_id)||parent||n.parent_id||null,position:n.position.map((v,i)=>v+offset[i]),binding:null};});}
function matrix(n){return new THREE.Matrix4().compose(new THREE.Vector3(...n.position),new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0,1,0),THREE.MathUtils.degToRad(n.rotation)),new THREE.Vector3(...(n.scale||[1,1,1])));}
export function moveDescendants(nodes,before,selected){const old=new Map(before.map(n=>[n.id,n])),current=new Map(nodes.map(n=>[n.id,n]));for(const n of nodes){if(selected.has(n.id)||!old.has(n.id))continue;let p=n.parent_id;while(p){const parent=current.get(p),previous=old.get(p);if(!parent||!previous)break;if(selected.has(p)){const delta=matrix(parent).multiply(matrix(previous).invert()),m=delta.multiply(matrix(old.get(n.id))),position=new THREE.Vector3(),rotation=new THREE.Quaternion(),scale=new THREE.Vector3();m.decompose(position,rotation,scale);n.position=position.toArray().map(v=>Number(v.toFixed(4)));n.rotation=Number(THREE.MathUtils.radToDeg(new THREE.Euler().setFromQuaternion(rotation,'YXZ').y).toFixed(3));n.scale=scale.toArray().map(v=>Number(v.toFixed(4)));break;}p=parent.parent_id;}}}

export function factoryScene({name,industry,buildings,workshops,devices,counts,floors=1,floorHeight=4},templates,uuid){
 if(!name.trim()||name.trim().length>128)throw Error('请填写1～128字的工厂名称');
 if(![buildings,workshops,devices].every(Number.isInteger)||buildings<1||buildings>12||workshops<1||workshops>48||workshops>buildings*6||devices<0||devices>144||devices>workshops*12)throw Error('楼栋1～12座，每栋最多6个车间，每车间最多12台设备（总计最多144台）');
 if(!Number.isInteger(floors)||floors<1||floors>6||!Number.isFinite(floorHeight)||floorHeight<2||floorHeight>10)throw Error('每栋1～6层，层高2～10米');
 if(counts&&(counts.length!==workshops||counts.some(n=>!Number.isInteger(n)||n<0||n>12)||counts.reduce((a,b)=>a+b,0)!==devices))throw Error('每个车间可配置 0～12 台设备。');
 const nodes=[],cols=Math.min(3,buildings),rows=Math.ceil(buildings/cols),kind={bag:'bag_machine',coating:'laminator',machining:'cnc',warehouse:'rack',general:'device'}[industry]||'device';
 const add=(kind,name,role,parent_id,position,params={})=>{const spec=templates[kind],node={id:uuid(),kind,name,navigation:{role},parent_id,position,rotation:0,color:spec.color,params:{...Object.fromEntries(Object.entries(spec.params).map(([k,v])=>[k,v[0]])),...params},binding:null};nodes.push(node);return node;};
 const siteWidth=cols*64+8,siteDepth=rows*56+8,siteScale=Math.max(1,siteWidth/200,siteDepth/200),site=add('floor',name.trim(),'site',null,[0,-.1,0],{width:siteWidth/siteScale,depth:siteDepth/siteScale,height:.1}),rooms=[];if(siteScale>1)site.scale=[siteScale,siteScale,siteScale];
 const roomCounts=Array.from({length:buildings},(_,i)=>Math.floor(workshops/buildings)+(i<workshops%buildings?1:0));
 for(let b=0;b<buildings;b++){
  const x=(b%cols-(cols-1)/2)*64,z=(Math.floor(b/cols)-(rows-1)/2)*56,building=add('building',`${b+1}号楼`,'building',site.id,[x,0,z],{width:56,depth:48,height:floors*floorHeight});
  for(let f=0;f<floors;f++){
   const y=f*floorHeight,floor=add('floor',`${f+1}层`,'floor',building.id,[x,y,z],{width:54,depth:46}),count=Math.floor(roomCounts[b]/floors)+(f<roomCounts[b]%floors?1:0),roomRows=Math.max(1,Math.ceil(count/2)),depth=42/roomRows;
   for(let w=0;w<count;w++){const room=add('floor',`车间${rooms.length+1}`,'workshop',floor.id,[x+(count===1?0:w%2?13:-13),y+.12,z+(Math.floor(w/2)-(roomRows-1)/2)*depth],{width:24,depth:depth-1,height:.08});rooms.push(room);}
  }
 }
 let serial=0;
 rooms.forEach((room,i)=>{
  const count=counts?counts[i]:Math.ceil((devices-i)/rooms.length);
  const columns=Math.min(3,count),rows=Math.ceil(count/columns);
  for(let index=0;index<count;index++){
   const row=Math.floor(index/columns),width=Math.min(columns,count-row*columns);
   const x=room.position[0]+(index%columns-(width-1)/2)*7.6;
   const z=room.position[2]+(row-(rows-1)/2)*Math.min(5,room.params.depth/rows);
   const device=add(kind,(kind==='device'?'设备':templates[kind].name)+' '+(++serial),kind==='rack'?'rack':'device',room.id,[x,room.position[1]+.08,z]);
   if(kind==='rack')Object.assign(device.params,{bays:2,layers:4});
  }
 });
 if(nodes.length>256)throw Error('场景超过 256 个组件，请减少设备或楼层。');
 return {schema:1,name:name.trim(),nodes};
}

// Append a separate warehouse bay to a freshly generated site. All dimensions
// are in metres. The material-handling equipment is illustrative and unbound.
export function addWarehouseWing(doc,rack,params,templates,uuid,options={}){
 const {inlets=1,outlets=1,length=5,forklift=true,side=1}=options;
 if(![inlets,outlets].every(v=>Number.isInteger(v)&&v>=0&&v<=6)||!inlets&&!outlets)throw Error('入库口和出库口各可设置 0～6 个，至少保留一个。');
 if(!Number.isFinite(length)||length<0||length>20||length>0&&length<1)throw Error('输送线长度为 1～20 米，填 0 可取消。');
 const standalone=!doc.nodes.length;
 if(standalone)doc.nodes.push({id:uuid(),kind:'floor',name:doc.name,parent_id:null,navigation:{role:'site'},
  position:[0,-.1,0],rotation:0,color:templates.floor.color,params:{width:0,depth:0,height:.1},binding:null});
 const site=doc.nodes.find(n=>n.navigation?.role==='site');
 const width=site.params.width*(site.scale?.[0]||1);
 const depth=site.params.depth*(site.scale?.[2]||1);
 const rackWidth=params.cols*params.bay_width;
 const rackDepth=params.rows*params.row_depth+(params.rows-1)*params.aisle_width;
 const ports=inlets+outlets, apron=length+(forklift?8:4);
 const extra=Math.max(rackWidth+14,ports*3+14,26),fullWidth=width+extra;
 const fullDepth=Math.max(depth,rackDepth+apron+12,26);
 const scale=Math.max(1,fullWidth/200,fullDepth/200);
 site.params.width=fullWidth/scale;site.params.depth=fullDepth/scale;
 site.scale=[scale,scale,scale];site.position[1]=-site.params.height*scale;
 for(const node of doc.nodes)if(node!==site)node.position[0]-=extra/2;
 const x=width/2,z=-side*apron/2;
 let parent=site.id;
 function place(kind,name,role,position,overrides){
  const spec=templates[kind];
  const defaults=Object.fromEntries(Object.entries(spec.params).map(([k,v])=>[k,v[0]]));
  const node={id:uuid(),kind,name,parent_id:parent,navigation:{role},position,rotation:0,
   color:spec.color,params:{...defaults,...overrides},binding:null};
  doc.nodes.push(node);
  return node;
 }
 const store=place('asrs',rack.name,'storage_zone',[x,0,z],params);
 store.asrs_rack_id=rack.id;store.asrs_revision=rack.revision;
 // Keep the entire loading area with the rack when publishing only that warehouse.
 parent=store.id;
 const front=z+side*rackDepth/2;
 const pitch=Math.max(3,Math.min(6,rackWidth/ports));
 for(let i=0;i<ports;i++){
  const entry=i<inlets, label=(entry?'入库':'出库')+(entry?i+1:i-inlets+1);
  const px=x+(i-(ports-1)/2)*pitch;
  const gate=place('asrs_gate',label+'号口','module',[px,0,front+side*(length+1)],{width:2,height:2.5});
  gate.color=entry?'#159779':'#db8730';
  if(length){
   const line=place('conveyor',label+'号输送线','device',[px,0,front+side*(.6+length/2)],{length});
   line.rotation=side*(entry?90:-90);
  }
 }
 if(forklift)place('forklift','示例叉车','device',[x,0,front+side*(length+4.5)],{});
 if(rack.kind==='stacker'&&params.rows>1&&params.aisle_width>=.9&&rackWidth>=2){
  const lane=(1-params.rows/2)*(params.row_depth+params.aisle_width);
  place('stacker','示例堆垛机','device',[x-rackWidth/4,0,z+lane],{
   width:Math.min(2,rackWidth/2),depth:Math.min(1,params.aisle_width*.54),
   height:Math.min(20,Math.max(3,rack.h*.92))});
 }
 if(doc.nodes.length>256)throw Error('场景超过 256 个组件，请减少设备或分楼层生成。');
}
