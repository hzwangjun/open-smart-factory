import * as THREE from 'three';

// Follow one workpiece through one directed route. A fork takes the first
// configured branch, and a rework loop is visited at most once per station.
function routeFor(devices, edges) {
 const byKey = new Map(devices.map(d => ['canvas:' + d.id, d]));
 const links = edges.filter(e => e.type === 'material' && e.source !== e.target &&
   byKey.has(e.source) && byKey.has(e.target));
 if (!links.length) return {route:devices, label:'按设备顺序'};
 const targets = new Set(links.map(e => e.target));
 let key = (links.find(e => !targets.has(e.source)) || links[0]).source;
 const seen = new Set(), route = [];
 while (key) {
  route.push(byKey.get(key));
  seen.add(key);
  key = links.find(e => e.source === key && !seen.has(e.target))?.target;
 }
 return {route, label:links.length >= route.length ? '示例支路' : '按工序'};
}

// A GLB exported by the canvas stores device transforms relative to the
// workshop. Measure in that same frame even for rotated or imported machines.
function footprint(object) {
 const bounds = new THREE.Box3();
 // Accumulating local transforms also avoids round-off from large site origins.
 function visit(child, parentTransform) {
  if (!child.visible) return;
  const matrix = new THREE.Matrix4().multiplyMatrices(parentTransform, child.matrix);
  if (child.isMesh) {
   if (!child.geometry.boundingBox) child.geometry.computeBoundingBox();
   bounds.union(child.geometry.boundingBox.clone().applyMatrix4(matrix));
  }
  for (const nested of child.children) visit(nested, matrix);
 }
 visit(object, new THREE.Matrix4());
 return bounds;
}

// Try the front of each machine first. Compact layouts can use a side dock.
// All moving loads clear the highest visible machine before crossing the bay.
function stationsFor(route, obstacles, room) {
 const {width,depth,height} = room.params;
 for (const size of [1.4,1,.72,.48]) {
  const stations = [];
  for (const device of route) {
   const {min,max} = device.bounds, x=(max.x+min.x)/2, z=(max.z+min.z)/2;
   const pad = size/2+.06;
   const free = ([a,b]) => Math.abs(a)+pad < width/2 && Math.abs(b)+pad < depth/2 &&
    !obstacles.some(o => a>o.min.x-pad && a<o.max.x+pad && b>o.min.z-pad && b<o.max.z+pad) &&
    !stations.some(s => Math.abs(s.x-a)<size+.06 && Math.abs(s.z-b)<size+.06);
   // Two facing rows may share one narrow aisle. Stagger their docks.
   const options = [[x,max.z+pad],[x,min.z-pad],[max.x+pad,z],[min.x-pad,z]];
   if (max.x-min.x > 3*size+.4) {
    for (const side of [-1,1]) {
     const offset = x+side*(size+.12);
     options.push([offset,max.z+pad],[offset,min.z-pad]);
    }
   }
   const spot=options.find(free);
   if (!spot) break;
   stations.push({x:spot[0],z:spot[1],name:device.name});
  }
  if (stations.length === route.length) return {stations,size,floor:height};
 }
 throw Error('机台旁没有足够的上下料空间，请调整布局后重试。');
}

const ease = t => t*t*(3-2*t);
const mix = (a,b,t) => a+(b-a)*t;

export function createFactoryMotion({anchor,documentData}) {
 const nodes = documentData?.nodes || [];
 const room = nodes.find(n => n.id === anchor?.userData?.canvas_id && n.navigation?.role === 'workshop');
 if (!room?.params) throw Error('请先进入生产车间。');
 anchor.updateWorldMatrix(true,true);
 const objects = new Map(anchor.children.filter(o => o.visible && o.userData.canvas_id)
  .map(o => [o.userData.canvas_id,o]));
 const devices = [], obstacles = [];
 for (const n of nodes) {
  if (n.parent_id !== room.id || !objects.has(n.id)) continue;
  const bounds = footprint(objects.get(n.id));
  if (bounds.isEmpty()) continue;
  if (bounds.max.y > room.params.height+.1) obstacles.push(bounds);
  if (n.navigation?.role === 'device') devices.push({id:n.id, name:n.name, bounds});
 }
 if (!devices.length) throw Error('当前车间没有可演示的机台，请先添加设备或显示设备图层。');
 const {route,label} = routeFor(devices,documentData.process?.elements?.edges || []);
 const {stations,size,floor} = stationsFor(route,obstacles,room);
 const deck = floor+.65, cargoHeight = size*.48;
 const transit = Math.max(deck+.6,...obstacles.map(b => b.max.y+.22));
 const rail = transit+cargoHeight+.55;
 const group = new THREE.Group();
 group.name = '演示工单';
 const cube = new THREE.BoxGeometry(), drum = new THREE.CylinderGeometry(.5,.5,1,24);
 const colors = new Map();
 function part(parent, color, x,y,z, w,h,d, geometry=cube) {
  if (!colors.has(color)) colors.set(color,new THREE.MeshStandardMaterial({color,metalness:.24,roughness:.43}));
  const mesh = new THREE.Mesh(geometry,colors.get(color));
  mesh.position.set(x,y,z);
  mesh.scale.set(w,h,d);
  mesh.raycast = () => {};
  parent.add(mesh);
  return mesh;
 }
 const steel=0x33495e, edge=0xb5cad4, gold=0xf5a629, aqua=0x2aded1;
 const xs=stations.map(s=>s.x), zs=stations.map(s=>s.z);
 const left=Math.min(...xs)-size*.6, right=Math.max(...xs)+size*.6;
 const back=Math.min(...zs)-size*.59, front=Math.max(...zs)+size*.59;
 // Suspended bridge with a trolley and telescoping twin hoist ropes.
 for (const z of [back,front]) {
  part(group,steel,(left+right)/2,rail,z,right-left,.14,.14);
  part(group,edge,(left+right)/2,rail+.075,z,right-left,.035,.09);
 }
 const bridge = part(group,gold,0,rail+.17,(front+back)/2,.23,.14,front-back+.25);
 const trolley = part(group,steel,0,rail+.35,0,.61,.21,.52);
 const cables = [-1,1].map(sign => part(group,steel,0,0,0,.035,1,.035));
 const magnet = part(group,gold,0,0,0,size*.65,.12,size*.36);
 const work = new THREE.Group();
 work.name = '演示工件';
 group.add(work);
 part(work,steel,0,.055,0,.84,.11,.84,drum);
 part(work,0x49becf,0,.255,0,.7,.29,.7,drum);
 part(work,edge,0,.44,0,.75,.08,.75,drum);
 part(work,gold,0,.25,.35,.15,.26,.055);
 work.scale.setScalar(size);
 for (const station of stations) {
  const {x,z}=station;
  part(group,steel,x,floor+.31,z,size*.78,.62,size*.78);
  part(group,edge,x,deck-.045,z,size,.09,size);
  part(group,steel,x,deck-.115,z+size*.46,size,.125,size*.08);
  station.indicator=part(group,aqua,x,deck-.115,z+size*.51,size,.085,.035);
 }
 // Every segment is evaluated from absolute time. A scrub, restart or
 // reverse seek reproduces the same pose without incremental drift.
 const segments=[];
 let duration=0;
 function step(seconds,action,index,from,to,low,high,attached,processing=false) {
  segments.push({start:duration,seconds,action,index,from,to,low,high,attached,processing});
  duration+=seconds;
 }
 const liftTime=1.5*(transit-deck)/2;
 stations.forEach((s,i)=>{
  step(2.8,'加工',i,s,s,transit,transit,false,true);
  const next=stations[i+1];
  if (!next) return;
  step(liftTime,'取料',i,s,s,transit,deck,false);
  step(liftTime,'起吊',i,s,s,deck,transit,true);
  const metres=Math.hypot(next.x-s.x,next.z-s.z);
  step(Math.max(1,1.5*metres/3),'转运',i,s,next,transit,transit,true);
  step(liftTime,'上料',i+1,next,next,transit,deck,true);
  step(liftTime,'松夹',i+1,next,next,deck,transit,false);
 });
 const last=stations.at(-1);
 step(1.4,'完工',stations.length-1,last,last,transit,transit,false);
 anchor.add(group);
 let disposed=false;
 function seek(seconds) {
  if (disposed) return '';
  const time=THREE.MathUtils.clamp(Number(seconds)||0,0,duration);
  const phase=segments.find(s=>time<s.start+s.seconds)||segments.at(-1);
  const {from,to,index,action,processing}=phase;
  const fraction=THREE.MathUtils.clamp((time-phase.start)/phase.seconds,0,1);
  const t=ease(fraction);
  const x=mix(from.x,to.x,t), z=mix(from.z,to.z,t), y=mix(phase.low,phase.high,t);
  bridge.position.x=x;
  trolley.position.set(x,rail+.35,z);
  magnet.position.set(x,y+cargoHeight+.06,z);
  const bottom=y+cargoHeight+.12;
  cables.forEach((rope,i)=>{
   rope.position.set(x+(i-.5)*size*.48,(rail+.15+bottom)/2,z);
   rope.scale.y=rail+.15-bottom;
  });
  work.position.set(x,phase.attached?y:deck,z);
  work.rotation.y=processing?Math.PI*4*t:0;
  stations.forEach((s,i)=>{
   const progress=i<index?1:i>index?0:processing?fraction:action==='上料'||action==='松夹'?0:1;
   s.indicator.scale.x=Math.max(.001,progress*size);
   s.indicator.position.x=s.x-(size-s.indicator.scale.x)/2;
  });
  const description=from===to?from.name+' '+action:from.name+' → '+to.name+' 转运';
  return '模拟工单 · '+label+' · '+(index+1)+'/'+stations.length+' '+description;
 }
 function dispose() {
  if (disposed) return;
  disposed=true;
  group.removeFromParent();
  // GIS layer rendering can clone materials on the first draw.
  const materials=new Set(colors.values());
  group.traverse(o=>{if(o.material)materials.add(o.material);});
  for(const material of materials)material.dispose();
  cube.dispose();
  drum.dispose();
 }
 seek(0);
 return {duration,group,seek,dispose};
}
