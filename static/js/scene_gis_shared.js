export const defaultLayer='00000000000000000000000000000001';
export function ensureGis(doc){doc.gis||={crs:'LOCAL_METERS',layers:[{id:defaultLayer,name:'模型',visible:true,locked:false,opacity:1}],basemaps:[]};return doc.gis;}
export function layerFor(doc,id){return doc.gis?.layers.find(l=>l.id===(id||defaultLayer));}
export function locked(doc,node){return !!layerFor(doc,node?.layer_id)?.locked;}
export function affine(m,p){return [m[0]*p[0]+m[1]*p[1]+m[4],m[2]*p[0]+m[3]*p[1]+m[5]];}
export function inverseAffine(m,p){const x=p[0]-m[4],z=p[1]-m[5],d=m[0]*m[3]-m[1]*m[2];return [(m[3]*x-m[1]*z)/d,(-m[2]*x+m[0]*z)/d];}
export function worldPoint(n,p){const a=n.rotation*Math.PI/180,c=Math.cos(a),s=Math.sin(a),scale=n.scale||[1,1,1],x=p[0]*scale[0],z=p[1]*scale[2];return [n.position[0]+c*x+s*z,n.position[2]-s*x+c*z];}
export function localPoint(n,p){const a=n.rotation*Math.PI/180,c=Math.cos(a),s=Math.sin(a),x=p[0]-n.position[0],z=p[1]-n.position[2],scale=n.scale||[1,1,1];return [(c*x-s*z)/scale[0],(s*x+c*z)/scale[2]];}
// 每种组件的平面占地：x/z 是 X／Z 方向的总尺寸（米），cx/cz 是这个矩形中心相对节点原点的偏移。
// 逐条从权威几何构造器推导（twin/scene_editor_geometry.py + twin/industrial_geometry.py），
// 每行注释写清「这个组件的长/宽分别存在哪个参数里」——以前靠一串 width / length 的 `||` 兜底去猜，
// 撞上 conveyor（width 是料宽、长度在 length）就画成 1×1 正方形，把整个视口都撑满了。
export const FOOTPRINTS={
 // 地面 / 库位 / 托盘 / 隔墙 / 立柱：只有一个长方体 body，就是 width × depth
 floor:p=>({x:p.width,z:p.depth}),
 location:p=>({x:p.width,z:p.depth}),
 pallet:p=>({x:p.width,z:p.depth}),
 wall:p=>({x:p.width,z:p.depth}),
 column:p=>({x:p.width,z:p.depth}),
 // 厂房：屋顶比墙体四周各外扩 0.1
 building:p=>({x:p.width+.2,z:p.depth+.2}),
 // 货架：X 是 列数×每列跨度（没有 width 参数），立柱/底脚再各外扩 0.09；Z 是 depth 同样外扩 0.09
 asrs_aisle:p=>({x:p.width,z:p.depth}),
 asrs_gate:p=>({x:p.width,z:p.depth}),
 asrs:p=>({x:p.cols*p.bay_width+.07,z:p.rows*p.row_depth+(p.rows-1)*p.aisle_width+.07}),
 rack:p=>({x:p.bays*p.bay_width+.18,z:p.depth+.18}),
 // 输送线：长度在 length（width 只是料宽），两侧导轨各外扩 0.03
 conveyor:p=>({x:p.length,z:p.width+.06}),
 // 设备占位体：正面小控制箱比箱体再凸出 0.15
 device:p=>({x:p.width,z:p.depth+.15,cz:.075}),
 // CNC 加工中心 / PLC控制柜：正面操作面板外凸 0.12
 cnc:p=>({x:p.width,z:p.depth+.12,cz:.06}),
 cabinet:p=>({x:p.width,z:p.depth+.12,cz:.06}),
 // 制袋机：出料口在 X 正向伸到 0.61w（车体只到 0.5w），控制箱在 Z 正向伸到 0.65d
 bag_machine:p=>({x:p.width*1.11,z:p.depth*1.15,cx:p.width*.055,cz:p.depth*.075}),
 // 淋膜复合机：控制箱在 Z 正向伸到 0.63d
 laminator:p=>({x:p.width,z:p.depth*1.13,cz:p.depth*.065}),
 // 堆垛机：货叉在 Z 正向伸到 0.9d
 stacker:p=>({x:p.width,z:p.depth*1.4,cz:p.depth*.2}),
 // 叉车：货叉在 X 负向伸到 0.795w，车头最远只到 0.425w
 forklift:p=>({x:p.width*1.22,z:p.depth,cx:-p.width*.185}),
 // 设备围栏：两端立柱各外扩 0.03；立柱厚 0.06 是 Z 方向的尺寸下限
 fence:p=>({x:p.width+.06,z:Math.max(p.depth,.06)}),
};

// 显式表查不到就返回 null，交给调用方用真实三维包围盒兜底，绝不猜一个固定值
export function planFootprint(n){
 const build=FOOTPRINTS[n.kind];
 if(!build)return null;
 const r=build(n.params||{});
 if(!r||!Number.isFinite(r.x)||!Number.isFinite(r.z)||r.x<=0||r.z<=0)return null;
 return {x:r.x,z:r.z,cx:Number.isFinite(r.cx)?r.cx:0,cz:Number.isFinite(r.cz)?r.cz:0};
}

// 世界坐标包围盒 → 地图多边形（已经是世界坐标，不能再乘一次节点旋转）
function worldBoxPolygon(bounds){return {type:'Polygon',coordinates:[[[bounds.min.x,-bounds.min.z],[bounds.max.x,-bounds.min.z],[bounds.max.x,-bounds.max.z],[bounds.min.x,-bounds.max.z],[bounds.min.x,-bounds.min.z]]]};}

export function mapGeometry(n,bounds){
 const map=p=>{const q=worldPoint(n,p);return [q[0],-q[1]];};
 if(n.kind==='map_feature'){const g=n.geometry||{type:'Point',coordinates:[0,0]};return {type:g.type,coordinates:g.type==='Point'?map(g.coordinates):g.type==='LineString'?g.coordinates.map(map):g.coordinates.map(ring=>ring.map(map))};}
 // 已导入模型、以及显式表未登记的组件类型：用真实三维包围盒的 XZ 投影
 if((n.kind==='model'||!FOOTPRINTS[n.kind])&&bounds)return worldBoxPolygon(bounds);
 const f=planFootprint(n);
 if(!f)return null;
 const {x,z,cx,cz}=f;
 return {type:'Polygon',coordinates:[[[cx-x/2,cz-z/2],[cx+x/2,cz-z/2],[cx+x/2,cz+z/2],[cx-x/2,cz+z/2],[cx-x/2,cz-z/2]].map(map)]};
}
export function localGeometry(n,geometry){const local=p=>localPoint(n,[p[0],-p[1]]);return {type:geometry.type,coordinates:geometry.type==='Point'?local(geometry.coordinates):geometry.type==='LineString'?geometry.coordinates.map(local):geometry.coordinates.map(r=>r.map(local))};}
export function nodeFromGeometry(geometry,{id,name,parent_id,layer_id,elevation=0}){const points=geometry.type==='Point'?[geometry.coordinates]:geometry.type==='LineString'?geometry.coordinates:geometry.coordinates.flat(),x=(Math.min(...points.map(p=>p[0]))+Math.max(...points.map(p=>p[0])))/2,z=-(Math.min(...points.map(p=>p[1]))+Math.max(...points.map(p=>p[1])))/2,node={id,kind:'map_feature',name,parent_id,layer_id,position:[x,elevation,z],rotation:0,scale:[1,1,1],color:'#6387d8',params:{height:.05,width:.2},binding:null};node.geometry=localGeometry(node,geometry);return node;}
export function mergeTemplateGis(target,source,incoming,uuid,focusId){if(!source.gis)return new Set();const g=ensureGis(target),nodeIds=new Map(source.nodes.map((n,i)=>[n.id,incoming[i].id])),layerIds=new Map(source.gis.layers.map(l=>[l.id,uuid()]));if(g.layers.length+source.gis.layers.length>32||g.basemaps.length+source.gis.basemaps.length>8)throw Error('追加后超过32个图层或8张底图，请拆分场景');g.layers.push(...source.gis.layers.map(l=>({...structuredClone(l),id:layerIds.get(l.id)})));incoming.forEach((n,i)=>{n.layer_id=layerIds.get(source.nodes[i].layer_id)||null;});const images=source.gis.basemaps.map(b=>({...structuredClone(b),id:uuid(),layer_id:layerIds.get(b.layer_id),parent_id:nodeIds.get(b.parent_id)||focusId||null}));g.basemaps.push(...images);return new Set(images.map(b=>b.id));}
export function ruleVisual(node,state){let color=node.color,visible=true;for(const rule of node.behaviors||[]){const p=state?.values?.[rule.property];if(!p||p.value==null||p.stale||p.quality&&p.quality!=='GOOD')continue;const v=typeof p.value==='boolean'?Number(p.value):p.value,t=rule.threshold||0,active=({gte:()=>v>=t,gt:()=>v>t,lte:()=>v<=t,lt:()=>v<t,eq:()=>String(v)===String(t)})[rule.operator||'gte']?.();if(rule.kind==='visibility')visible=!!active;if(rule.kind==='highlight'&&active)color=rule.color;}return {color,visible};}
export function applyLayers3D(model,doc){
 if(!doc?.gis)return;const nodes=new Map(doc.nodes.map(n=>[n.id,n])),images=new Map(doc.gis.basemaps.map(b=>[b.id,b]));
 model.traverse(o=>{const n=nodes.get(o.userData.canvas_id),image=images.get(o.userData.map_image_id),item=n||image;if(!item)return;const l=layerFor(doc,item.layer_id),visible=l?.visible!==false;
  if(image){if(!image.parent_id)o.userData.navigationHidden=false;o.visible=visible&&!o.userData.navigationHidden&&!o.userData.userHidden;}
  else if(o.userData.editorId)o.visible=visible&&o.visible;
  const opacity=l?.opacity??1,order=doc.gis.layers.findIndex(l=>l.id===item.layer_id);
  function own(child){if(child!==o&&(child.userData.canvas_id||child.userData.map_image_id))return;if(child!==o&&!o.userData.editorId)child.visible=visible&&!child.userData.userHidden&&!child.userData.navigationHidden;if(child.material){if(!child.userData.gisMaterials){child.material=Array.isArray(child.material)?child.material.map(m=>m.clone()):child.material.clone();child.userData.gisMaterials=true;}for(const m of(Array.isArray(child.material)?child.material:[child.material])){m.userData.gisOpacity??=m.opacity;m.opacity=m.userData.gisOpacity*opacity;m.transparent=m.opacity<1||!!image;m.depthWrite=!image&&m.opacity>=1;}child.renderOrder=order;}for(const nested of child.children)own(nested);}
  own(o);
 });
}
