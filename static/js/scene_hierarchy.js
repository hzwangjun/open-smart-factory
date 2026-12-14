import * as THREE from 'three';

export const levelRoles={site:'工厂',building:'楼栋',floor:'楼层',workshop:'车间',line:'产线',storage_zone:'库区',rack:'货架',device:'设备',location:'库位',module:'模块',part:'部件',custom:'自定义'};
export function descendants(nodes,ids){const result=new Set(ids);let previous=-1;while(previous!==result.size){previous=result.size;for(const n of nodes)if(result.has(n.parent_id))result.add(n.id);}return result;}
export function ordered(nodes,parent=null,depth=0){return nodes.filter(n=>(n.parent_id||null)===parent).flatMap(n=>[{node:n,depth},...ordered(nodes,n.id,depth+1)]);}
export function duplicateNodes(nodes,uuid,offset=[0,0,0],parent=null){const ids=new Map(nodes.map(n=>[n.id,uuid()]));return nodes.map(n=>{const copy=JSON.parse(JSON.stringify(n));delete copy.asrs_revision;delete copy.asrs_rack_id;if(copy.asrs_layout)copy.asrs_layout.offsets={};delete copy.position_mapping;delete copy.detached_machine_id;delete copy.zone_ref;delete copy.floor_ref;delete copy.building_ref;return {...copy,id:ids.get(n.id),parent_id:ids.get(n.parent_id)||parent||n.parent_id||null,position:n.position.map((v,i)=>v+offset[i]),binding:null};});}
function matrix(n){return new THREE.Matrix4().compose(new THREE.Vector3(...n.position),new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0,1,0),THREE.MathUtils.degToRad(n.rotation)),new THREE.Vector3(...(n.scale||[1,1,1])));}
export function moveDescendants(nodes,before,selected){const old=new Map(before.map(n=>[n.id,n])),current=new Map(nodes.map(n=>[n.id,n]));for(const n of nodes){if(selected.has(n.id)||!old.has(n.id))continue;let p=n.parent_id;while(p){const parent=current.get(p),previous=old.get(p);if(!parent||!previous)break;if(selected.has(p)){const delta=matrix(parent).multiply(matrix(previous).invert()),m=delta.multiply(matrix(old.get(n.id))),position=new THREE.Vector3(),rotation=new THREE.Quaternion(),scale=new THREE.Vector3();m.decompose(position,rotation,scale);n.position=position.toArray().map(v=>Number(v.toFixed(4)));n.rotation=Number(THREE.MathUtils.radToDeg(new THREE.Euler().setFromQuaternion(rotation,'YXZ').y).toFixed(3));n.scale=scale.toArray().map(v=>Number(v.toFixed(4)));break;}p=parent.parent_id;}}}

export function factoryScene({name,industry,buildings,workshops,devices,floors=1,floorHeight=4},templates,uuid){
 if(!name.trim()||name.trim().length>128)throw Error('请填写1～128字的工厂名称');
 if(![buildings,workshops,devices].every(Number.isInteger)||buildings<1||buildings>12||workshops<1||workshops>48||workshops>buildings*6||devices<0||devices>144||devices>workshops*12)throw Error('楼栋1～12座，每栋最多6个车间，每车间最多12台设备（总计最多144台）');
 if(!Number.isInteger(floors)||floors<1||floors>6||!Number.isFinite(floorHeight)||floorHeight<2||floorHeight>10)throw Error('每栋1～6层，层高2～10米');
 const nodes=[],cols=Math.min(3,buildings),rows=Math.ceil(buildings/cols),kind={bag:'bag_machine',coating:'laminator',machining:'cnc',warehouse:'rack',general:'device'}[industry]||'device';
 const add=(kind,name,role,parent_id,position,params={})=>{const spec=templates[kind],node={id:uuid(),kind,name,navigation:{role},parent_id,position,rotation:0,color:spec.color,params:{...Object.fromEntries(Object.entries(spec.params).map(([k,v])=>[k,v[0]])),...params},binding:null};nodes.push(node);return node;};
 const siteWidth=cols*64+8,siteDepth=rows*56+8,siteScale=Math.max(1,siteWidth/200,siteDepth/200),site=add('floor',name.trim(),'site',null,[0,-.1,0],{width:siteWidth/siteScale,depth:siteDepth/siteScale,height:.1}),rooms=[];if(siteScale>1)site.scale=[siteScale,siteScale,siteScale];
 const roomCounts=Array.from({length:buildings},(_,i)=>Math.floor(workshops/buildings)+(i<workshops%buildings?1:0));
 for(let b=0;b<buildings;b++){
  const x=(b%cols-(cols-1)/2)*64,z=(Math.floor(b/cols)-(rows-1)/2)*56,building=add('building',`${b+1}号楼`,'building',site.id,[x,0,z],{width:56,depth:48,height:floors*floorHeight});
  for(let f=0;f<floors;f++){
   const y=f*floorHeight,floor=add('floor',`${f+1}层`,'floor',building.id,[x,y,z],{width:54,depth:46}),count=Math.floor(roomCounts[b]/floors)+(f<roomCounts[b]%floors?1:0),roomRows=Math.max(1,Math.ceil(count/2)),depth=42/roomRows;
   for(let w=0;w<count;w++){const room=add('floor',`车间${rooms.length+1}`,'workshop',floor.id,[x+(w%2?13:-13),y+.12,z+(Math.floor(w/2)-(roomRows-1)/2)*depth],{width:24,depth:depth-1,height:.08});rooms.push(room);}
  }
 }
 for(let d=0;d<devices;d++){const room=rooms[d%rooms.length],index=Math.floor(d/rooms.length),count=Math.ceil((devices-d%rooms.length)/rooms.length),columns=Math.min(3,count),depth=room.params.depth,rows=Math.ceil(count/columns);const device=add(kind,`${templates[kind].name}${d+1}`,kind==='rack'?'rack':'device',room.id,[room.position[0]+(index%columns-(columns-1)/2)*7,room.position[1]+.08,room.position[2]+(Math.floor(index/columns)-(rows-1)/2)*Math.min(5,depth/(rows+1))]);if(kind==='rack')Object.assign(device.params,{bays:2,layers:4});}
 return {schema:1,name:name.trim(),nodes};
}

// Append a separate warehouse bay to a freshly generated site. All dimensions
// are in metres. The material-handling equipment is illustrative and unbound.
export function addWarehouseWing(doc,rack,params,templates,uuid){
 const site=doc.nodes.find(n=>n.navigation?.role==='site');
 const width=site.params.width*(site.scale?.[0]||1);
 const depth=site.params.depth*(site.scale?.[2]||1);
 const rackWidth=params.cols*params.bay_width;
 const rackDepth=params.rows*params.row_depth+(params.rows-1)*params.aisle_width;
 const extra=rackWidth+10, fullWidth=width+extra, fullDepth=Math.max(depth,rackDepth+24);
 const scale=Math.max(1,fullWidth/200,fullDepth/200);
 site.params.width=fullWidth/scale;site.params.depth=fullDepth/scale;
 site.scale=[scale,scale,scale];site.position[1]=-site.params.height*scale;
 for(const node of doc.nodes)if(node!==site)node.position[0]-=extra/2;
 const x=width/2,z=0;
 function place(kind,name,role,position,overrides){
  const spec=templates[kind];
  const defaults=Object.fromEntries(Object.entries(spec.params).map(([k,v])=>[k,v[0]]));
  const node={id:uuid(),kind,name,parent_id:site.id,navigation:{role},position,rotation:0,
   color:spec.color,params:{...defaults,...overrides},binding:null};
  doc.nodes.push(node);
  return node;
 }
 const store=place('asrs',rack.name,'storage_zone',[x,0,z],params);
 store.asrs_rack_id=rack.id;store.asrs_revision=rack.revision;
 const front=rackDepth/2;
 place('conveyor','示例入库输送线','device',[x,0,front+2],{length:Math.min(18,Math.max(4,rackWidth))});
 place('forklift','示例叉车','device',[x+1,0,front+6],{});
 if(rack.kind==='stacker'&&params.rows>1&&params.aisle_width>=.9&&rackWidth>=2){
  const lane=(1-params.rows/2)*(params.row_depth+params.aisle_width);
  place('stacker','示例堆垛机','device',[x-rackWidth/4,0,lane],{
   width:Math.min(2,rackWidth/2),depth:Math.min(1,params.aisle_width*.54),
   height:Math.min(20,Math.max(3,rack.h*.92))});
 }
 if(doc.nodes.length>256)throw Error('场景超过 256 个组件，请减少设备或分楼层生成。');
}
