import * as THREE from 'three';
const SLOT_COLORS={free:'#66b8a3',used:'#3b82f6',locked:'#e5a530',damaged:'#dc2626',unregistered:'#87909c',absent:'#374151'};
export function updateRackSlots(mesh,grid){
 const cells=(grid.layers||[]).flatMap(layer=>(layer.cells||[]).map(cell=>({...cell,layer:layer.layer})));const previous=mesh?.userData?.asrsSlots;
 if(!previous||cells.length!==previous.length||cells.some((c,i)=>['row','col','layer','depth'].some(k=>c[k]!==previous[i][k])))return false;
 const position=new THREE.Vector3(),matrix=new THREE.Matrix4();
 let changed=false;
 cells.forEach((c,i)=>{
  if(c.state===previous[i].state)return;
  mesh.getMatrixAt(i,matrix);
  position.setFromMatrixPosition(matrix);
  position.y-=slotShape(previous[i].state,mesh.userData.slotHeight).lift;
  setSlot(mesh,i,c.state,position,matrix);
  changed=true;
 });
 if(changed){mesh.instanceMatrix.needsUpdate=true;mesh.instanceColor.needsUpdate=true;mesh.computeBoundingSphere();}
 mesh.userData.asrsSlots=cells;return true;
}
// The origin is the deck. Free slots remain pickable without appearing full.
function slotShape(state,height){
 if(state==='absent')return {lift:height*.01,scale:.018};
 const flat=['free','absent','unregistered'].includes(state);
 return {lift:height*(flat?.035:.33),scale:flat?.065:1};
}
function setSlot(mesh,i,state,position,matrix){
 const shape=slotShape(state,mesh.userData.slotHeight);
 matrix.makeScale(1,shape.scale,1);
 matrix.setPosition(position.x,position.y+shape.lift,position.z);
 mesh.setMatrixAt(i,matrix);
 mesh.setColorAt(i,new THREE.Color(SLOT_COLORS[state]||SLOT_COLORS.unregistered));
}
// Position follows the procedural rack component, and is an uncalibrated illustration.
export function makeRackSlots(node,snapshot,grid){
 const p=node?.params;if(!p||!snapshot||!grid||['cols','rows','levels','depths'].some(k=>Number(grid.library?.[k])!==Number(snapshot[k]))||['cols','rows','levels'].some(k=>Number(p[k])!==Number(snapshot[k])))return null;
 const cells=(grid.layers||[]).flatMap(layer=>(layer.cells||[]).map(cell=>({...cell,layer:layer.layer})));
 if(!cells.length||cells.length>20000||cells.length!==Number(snapshot.cols)*Number(snapshot.rows)*Number(snapshot.levels)*Number(snapshot.depths))return null;
 const w=Number(p.bay_width),d=Number(p.row_depth),h=Number(p.layer_height),a=Number(p.aisle_width),cols=Number(p.cols),rows=Number(p.rows),depths=Number(snapshot.depths);
 if(![w,d,h,a].every(Number.isFinite)||w<=0||d<=0||h<=0||depths<1)return null;
 const geometry=new THREE.BoxGeometry(w*.82,h*.65,d/depths*.82),material=new THREE.MeshStandardMaterial({transparent:true,opacity:.65,roughness:.8,depthWrite:false});
 const mesh=new THREE.InstancedMesh(geometry,material,cells.length),object=new THREE.Object3D();mesh.userData.slotHeight=h;mesh.name='库位（位置示意）';mesh.userData.asrsSlots=cells;
 const layout=node.asrs_layout||{},offsets=layout.offsets||{};
 cells.forEach((c,i)=>{const col=layout.column_reverse?cols+1-c.col:c.col,row=layout.row_reverse?rows+1-c.row:c.row,depth=layout.depth_reverse?depths+1-c.depth:c.depth,offset=offsets[[c.row,c.col,c.layer,c.depth].join(',')]||[0,0,0];object.position.set((col-.5-cols/2)*w+offset[0],.15+(c.layer-1)*h+offset[1],(row-1-(rows-1)/2)*(d+a)+((depth-.5)/depths-.5)*d+offset[2]);setSlot(mesh,i,c.state,object.position,object.matrix);});mesh.instanceMatrix.needsUpdate=true;if(mesh.instanceColor)mesh.instanceColor.needsUpdate=true;mesh.computeBoundingSphere();return mesh;
}
