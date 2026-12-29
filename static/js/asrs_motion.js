import * as THREE from 'three';

// One reversible transfer. The player owns time, the camera and scheduling.
// Distances are local metres. Speeds are illustrative, never sent to WCS.
function targetSlot(spec,snapshot,slots){
 const {cols,rows,levels,depths}=snapshot,p=spec.params;
 const layout=spec.asrs_layout||{},blocked=new Set();
 for(const q of [...(snapshot.excluded_slots||[]),...(spec.excluded_slots||[])])blocked.add(q.join(','));
 for(const c of slots||[])if(c.state!=='free')blocked.add([c.row,c.col,c.layer,c.depth].join(','));
 let best=Infinity,slot;
 for(let row=1;row<=rows;row++)for(let col=1;col<=cols;col++)
  for(let level=1;level<=levels;level++)for(let depth=1;depth<=depths;depth++){
   const id=[row,col,level,depth].join(',');
   if(blocked.has(id))continue;
   const r=layout.row_reverse?rows+1-row:row;
   const c=layout.column_reverse?cols+1-col:col;
   const d=layout.depth_reverse?depths+1-depth:depth;
   // Approach the bay from an adjacent aisle. A single row has an exterior lane.
   const side=r===rows&&rows>1?-1:1;
   const nearest=side===1?depths:1;
   const [dx,dy,dz]=layout.offsets?.[id]||[0,0,0];
   const centre=(r-(rows+1)/2)*(p.row_depth+p.aisle_width);
   const score=Math.abs(c-cols*.35)+Math.abs(level-levels*.72)
    +(Math.abs(r-Math.max(1,rows-1))+Math.abs(d-nearest))*(cols+levels);
   if(score>=best)continue;
   best=score;
   slot={row,col,level,depth,
    x:(c-(cols+1)/2)*p.bay_width+dx,
    z:centre+((d-.5)/depths-.5)*p.row_depth+dz,
    deck:.15+(level-1)*p.layer_height+dy,
    lane:centre+side*(p.row_depth+p.aisle_width)/2};
  }
 if(!slot)throw Error('没有可演示的空闲格口，请检查库位状态。');
 return slot;
}

// Reverse the same path to retrieve the pallet. Each leg starts and stops at
// rest. The time bound accounts for the peak speed and acceleration of smoothstep.
function transfer(initial){
 const legs=[];
 let pose=initial,duration=0;
 function leg(inbound,outbound,changes,speed,minimum=.38){
  const next={...pose,...changes};
  const distance=Math.max(...Object.keys(changes).map(key=>Math.abs(pose[key]-next[key])));
  const seconds=Math.max(minimum,1.5*distance/speed,Math.sqrt(6*distance/2.4));
  legs.push({inbound,outbound,from:pose,to:next,start:duration,seconds});
  pose=next;duration+=seconds;
 }
 function finish(label){
  const dwell=1.8,total=duration*2+dwell;
  const state={};
  return {duration:total,sample(seconds){
   const t=Math.max(0,Math.min(total,Number.isFinite(seconds)?seconds:0));
   const time=Math.min(t,total-t,duration);
   const segment=legs.find(l=>l.start+l.seconds>=time)||legs.at(-1);
   const f=(time-segment.start)/segment.seconds;
   const u=f*f*(3-2*f);
   for(const key of Object.keys(initial))state[key]=segment.from[key]+u*(segment.to[key]-segment.from[key]);
   state.label=t<duration?segment.inbound:t>duration+dwell?segment.outbound:label;
   return state;
  }};
 }
 return {leg,finish};
}

// A private layer cut. GLSL clipping would require changing the host renderer.
// Keep WMS matrices intact and project only the chosen level into a temporary mesh.
function layerCut(anchor,root,levels){
 const saved=new Map();
 const mute=o=>{if(!saved.has(o))saved.set(o,o.layers.mask);o.layers.disableAll();};
 let layer=0,subset=null,lastSource,lastCells;
 function restore(){
  for(const [o,mask] of saved)o.layers.mask=mask;
  saved.clear();
  if(subset){subset.removeFromParent();subset.dispose();subset.geometry.dispose();subset.material.dispose();}
  subset=null;lastCells=lastSource=null;
 }
 function refresh(){
  if(!layer)return;
  const source=anchor.children.find(o=>o.isInstancedMesh&&o.userData.asrsSlots);
  const cells=source?.userData.asrsSlots;
  if(lastSource===source&&lastCells===cells)return;
  if(lastSource){lastSource.layers.mask=saved.get(lastSource);saved.delete(lastSource);}
  if(subset){subset.removeFromParent();subset.dispose();subset.geometry.dispose();subset.material.dispose();subset=null;}
  lastSource=source;lastCells=cells;
  if(!source)return;
  mute(source);
  const indices=[];
  cells.forEach((cell,i)=>{if(cell.layer===layer)indices.push(i);});
  if(!indices.length)return;
  subset=new THREE.InstancedMesh(source.geometry.clone(),source.material.clone(),indices.length);
  subset.name='演示分层';subset.raycast=()=>{};
  const matrix=new THREE.Matrix4(),color=new THREE.Color();
  indices.forEach((i,j)=>{
   source.getMatrixAt(i,matrix);subset.setMatrixAt(j,matrix);
   if(source.instanceColor){source.getColorAt(i,color);subset.setColorAt(j,color);}
  });
  root.add(subset);
 }
 function select(n){
  if(!Number.isInteger(n)||n<0||n>levels)throw Error('请在当前立库范围内选择楼层。');
  restore();layer=n;
  for(const part of anchor.children){
   if(part===root)continue;
   const kind=part.userData.canvas_kind;
   if(kind==='stacker'&&part.userData.cad_name==='示例堆垛机')part.traverse(mute);
   if(!layer||kind||part.isInstancedMesh)continue;
   const id=part.userData.cad_name||'';
   const match=/^(?:deck|beam|brace|tie)_\d+_(\d+)/.exec(id);
   if(match?Number(match[1])+1!==layer:/^(?:post|rail|cap)_/.test(id))mute(part);
  }
  refresh();
 }
 select(0);
 return {select,refresh,restore};
}

export function createRackMotion({anchor,spec,snapshot}){
 const p=spec?.params;
 if(!anchor?.isObject3D||!p||!snapshot||
  !['stacker','multi'].includes(snapshot.kind)||
  ['cols','rows','levels','depths'].some(k=>!Number.isInteger(snapshot[k])||snapshot[k]<1)||
  ['cols','rows','levels'].some(k=>p[k]!==snapshot[k])||
  snapshot.cols*snapshot.rows*snapshot.levels*snapshot.depths>20000||
  [p.bay_width,p.row_depth,p.layer_height,p.aisle_width].some(n=>!Number.isFinite(n)||n<=0))
  throw Error('立库几何参数不完整，请重新生成并发布。');
 const multi=snapshot.kind==='multi';
 const slot=targetSlot(spec,snapshot,anchor.children.find(o=>o.userData.asrsSlots)?.userData.asrsSlots);
 const {cols,rows,levels,depths}=snapshot;
 const width=cols*p.bay_width,reach=rows*p.row_depth+(rows-1)*p.aisle_width;
 const height=levels*p.layer_height+.18;
 const name=slot.row+'排 '+slot.col+'列 '+slot.level+'层 '+slot.depth+'深';
 const root=new THREE.Group();root.name='立库作业演示';
 const materials=new Map(),cube=new THREE.BoxGeometry(1,1,1);
 const steel=0x2f4f67,accent=0xffa82e,light=0xbad9e7,teal=0x00c9bc;
 function group(name,parent=root){
  const g=new THREE.Group();g.name=name;parent.add(g);return g;
 }
 function box(parent,color,w,h,d,x,y,z){
  if(!materials.has(color))materials.set(color,new THREE.MeshStandardMaterial({
   color,metalness:.16,roughness:.55,emissive:color,emissiveIntensity:color===teal ? .65 : .11}));
  const mesh=new THREE.Mesh(cube,materials.get(color));
  mesh.position.set(x,y,z);mesh.scale.set(w,h,d);mesh.raycast=()=>{};parent.add(mesh);return mesh;
 }
 const W=Math.min(.85,p.bay_width*.72),D=Math.min(.95,p.row_depth/depths*.72,p.aisle_width*.68);
 const H=Math.min(1,p.layer_height*.48);
 const cargo=group('演示托盘'),base=group(multi?'四向车':'堆垛机'),platform=group('提升台'),fork=group('承载机构');
 box(cargo,0xad754a,W,.07,D,0,.035,0);
 box(cargo,accent,W*.95,H,D*.93,0,.07+H/2,0);
 for(const x of [-.27,.27])box(cargo,steel,W*.055,H+.012,D*.95,W*x,.07+H/2,0);
 box(cargo,0xfef6e3,W*.31,H*.3,.014,0,.07+H*.56,D*.47);

 // Use the existing infeed if available. The transfer table goes around the
 // rack end, never straight through a row of occupied cells.
 const conveyor=anchor.children.find(o=>o.userData.canvas_kind==='conveyor'&&o.userData.cad_name?.startsWith('入库'));
 const line=conveyor&&new THREE.Box3();
 if(conveyor){
  anchor.updateWorldMatrix(true,true);
  const inverse=anchor.matrixWorld.clone().invert();
  conveyor.traverse(o=>{
   if(!o.isMesh)return;
   if(!o.geometry.boundingBox)o.geometry.computeBoundingBox();
   line.union(o.geometry.boundingBox.clone().applyMatrix4(new THREE.Matrix4().multiplyMatrices(inverse,o.matrixWorld)));
  });
 }
 const existing=line&&!line.isEmpty()&&Math.max(Math.abs(line.max.z),Math.abs(line.min.z))>reach/2+1;
 const side=existing&&conveyor.position.z<0?-1:1;
 const x0=width/2+1.5, lane=slot.lane, z0=lane+side*1.22;
 const belt=existing?line.max.y:.84;
 const front=side*Math.max(reach/2+.67,Math.abs(z0)+.7);
 const intake=existing?conveyor.position.x:x0;
 const start=existing?(side>0?line.max.z:line.min.z)-side*D/2:front+3;
 const rail=group('交接输送线');
 function span(x,z,x1,z1){
  const dx=x1-x,dz=z1-z,length=Math.hypot(dx,dz);
  if(length<.02)return;
  const section=group('辊道',rail);
  section.position.set((x+x1)/2,belt,(z+z1)/2);section.rotation.y=-Math.atan2(dz,dx);
  const breadth=Math.max(W,D)+.12;
  box(section,steel,length,.12,breadth,0,-.106,0);
  for(const edge of [-1,1])box(section,accent,length,.05,.04,0,-.035,edge*breadth/2);
  const count=Math.min(52,Math.ceil(length/.29));
  for(let i=0;i<count;i++)box(section,light,length/count*.65,.055,breadth*.88,length*((i+.5)/count-.5),-.028,0);
  for(let i=0;i<length;i+=2)box(section,steel,.07,belt-.1,.38,i-length/2,.05-belt/2,0);
 }
 if(!existing)span(intake,start,intake,front);
 span(intake,front,x0,front);span(x0,front,x0,z0);

 const mast=multi?root:base;
 for(const sign of [-1,1]){
  const mastX=multi?x0+W*.75:sign*W*.71;
  const mastZ=multi?lane+sign*D*.7:lane;
  box(mast,accent,.09,height,.13,mastX,height/2,mastZ);
  box(mast,steel,.06,height,.07,mastX-sign*.065,height/2,mastZ);
 }
 box(mast,steel,multi ? .24 : W*1.65,.14,multi?D*1.6:.24,multi?x0+W*.75:0,height,lane);
 box(platform,teal,W*1.3,.11,D*1.1,0,-.18,0);
 for(const sign of [-1,1]){
  box(fork,light,W*.13,.048,D*.96,W*sign*.28,-.031,0);
  box(base,steel,W*.95,.058,.05,0,multi?-.096:.18,(multi?0:lane)+sign*.35*D);
 }
 const extensions=[],wheels=[];
 if(multi){
  box(base,accent,W*1.12,.12,D,0,-.085,0);
  box(base,teal,W*.95,.045,D*1.04,0,-.075,0);
  for(const i of [-1,1])for(const j of [-1,1])
   wheels.push(box(base,steel,.11,.09,.045,W*.38*i,-.098,D*.51*j));
  for(const sign of [-1,1])box(root,light,x0-slot.x,.045,.055,(x0+slot.x)/2,slot.deck+.035,lane+sign*D*.35);
 }else{
  for(const sign of [-1,1])extensions.push(box(fork,steel,W*.10,.035,D,W*sign*.28,-.075,0));
  box(base,steel,W*1.72,.18,D*1.12,0,.19,lane);
  box(base,teal,W*1.58,.045,D*1.16,0,.235,lane);
  box(root,light,width+2,.05,.14,1,.12,lane);
 }
 const landing=slot.deck+.22, clearance=Math.min(.085,p.layer_height*.11);
 for(const sign of [-1,1]){
  box(root,teal,W*.07,.17,D*1.06,slot.x+sign*W*.46,landing-.085,slot.z);
 }
 const sourceZ=z0-lane,destZ=slot.z-lane;
 const travel=transfer({x:intake,y:belt,z:start,cx:x0,cy:belt-clearance,offset:0,lift:belt-clearance,turn:0});
 const {leg}=travel;
 leg('入库输送','出库输送',{z:front},1.3);
 if(existing)leg('横移输送','返回输送线',{x:x0},2.4);
 leg('到达交接台','离开交接台',{z:z0},1.5);
 leg(multi?'四向车换向接货':'货叉伸出取货',multi?'四向车退出交接台':'货叉退出交接台',{offset:sourceZ,turn:1},1.1);
 leg('顶升接货','放回交接台',{cy:belt+clearance,y:belt+clearance,lift:belt+clearance},.55);
 leg(multi?'四向车驶入提升机':'货叉收回',multi?'四向车驶向交接台':'伸叉交接',{z:lane,offset:0},1.1);
 leg(multi?'提升机换层':'堆垛机升降',multi?'提升机返回交接层':'堆垛机返回交接层',
  {cy:landing+clearance,y:landing+clearance,lift:landing+clearance,turn:0},2.2);
 leg(multi?'四向车沿主轨行驶':'堆垛机水平行走',multi?'四向车返回提升机':'堆垛机返回交接位',
  {cx:slot.x,x:slot.x},multi?3.6:3.1);
 if(multi)leg('四向车切换纵向轮组','四向车切换横向轮组',{turn:1},1,.6);
 leg(multi?'四向车驶入货位':'货叉伸入货位',multi?'四向车退出货位':'取货后收叉',{offset:destZ,z:slot.z},.9);
 leg('落位 · '+name,'顶升取货 · '+name,{cy:landing-clearance,y:landing},.5);
 leg(multi?'四向车退出货位':'货叉退出货位',multi?'四向车到位取货':'货叉伸出取货',{offset:0},1);
 const cycle=travel.finish('模拟存放 · '+name);
 anchor.add(root);
 const cut=layerCut(anchor,root,levels);
 let disposed=false;
 function seek(seconds){
  if(disposed)return '';
  cut.refresh();
  const frame=cycle.sample(seconds);
  cargo.position.set(frame.x,frame.y,frame.z);
  platform.position.set(multi?x0:frame.cx,frame.lift,lane);
  fork.position.set(frame.cx,frame.cy,lane+frame.offset);
  if(multi){
   base.position.copy(fork.position);
   for(const wheel of wheels)wheel.rotation.y=frame.turn*Math.PI/2;
  }else{
   base.position.x=frame.cx;platform.position.y=frame.cy;
   for(const bar of extensions){bar.scale.z=D*.85+Math.abs(frame.offset);bar.position.z=-frame.offset/2;}
  }
  return frame.label;
 }
 function dispose(){
  if(disposed)return;
  disposed=true;cut.restore();root.removeFromParent();
  root.traverse(o=>{if(o.material)materials.set(o.material.uuid,o.material);});
  for(const material of new Set(materials.values()))material.dispose();
  cube.dispose();
 }
 seek(0);
 return {duration:cycle.duration,seek,setLevel:n=>{if(!disposed)cut.select(n);},dispose};
}
