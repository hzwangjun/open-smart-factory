import * as THREE from 'three';
import {TransformControls} from '../vendor/three/addons/controls/TransformControls.js';
import {GLTFLoader} from '../vendor/three/addons/loaders/GLTFLoader.js';
import {makeRackSlots} from '/static/js/asrs_slots_overlay.js';
import {mountSlotEditor} from '/static/js/asrs_slot_editor.js';
import {call,esc} from './runtime_client.js';
import {addWarehouseWing,levelRoles,descendants,ordered,duplicateNodes,moveDescendants,factoryScene} from './scene_hierarchy.js';
import {levelNavigator} from './level_navigator.js';
import {gisEditor} from './scene_gis_editor.js';
import {deviceControlPanel} from './device_control_panel.js';
import {mountZoneConfig} from './scene_zone_config.js';
import {pointConfig} from './scene_point_config.js';
import {libraryWorkspace} from './scene_library_ui.js';
import {readLayout,reconcileLayout,appendConnections} from './scene_reconfigure.js';
import {connectPanel,syncConnections} from './scene_connections.js';
import {processCanvas} from './scene_process.js';
import {editorBasemaps,basemapScope,moveBasemaps} from './scene_gis_three.js';
import {locked,ensureGis,applyLayers3D,mergeTemplateGis} from './scene_gis_shared.js';

export function showEmptyVersionHint(documentData,hasCompiledVersion){return !!hasCompiledVersion&&Array.isArray(documentData?.nodes)&&documentData.nodes.length===0&&!(documentData.gis?.basemaps?.length);}

export function sceneEditor(root,{canWrite,getAsset,onCompiled,onSaved,onTool,onProject}){
 const $=id=>root.querySelector('#'+id),dialog=$('sceneEditor'),api='/api/v1/twin';
 let documentData,asset=null,revision=0,hasCompiledVersion=false,templates,labels,selected=new Set(),groups=new Map(),history=[],redo=[],dirty=false,conflict=false,saving=null,saveTimer,searchTimer,previewSequence=0,bindingSequence=0,closed=true,disposed=false;
 let renderer,scene,modelRoot,camera,outline,resize,ray=new THREE.Raycaster(),pointer=null,mode='2d',span=25,angle=.65,pitch=.65,target=new THREE.Vector3();
 let libraryItems=[];
 let asrsRacks=[],asrsLoading=false,asrsMappingKey="",asrsMappingSequence=0;
 let focusId=null;
 const levelRail=levelNavigator(root.querySelector('.se-center'),id=>enterLevel(id));
 const loaded=new Map(),icons={asrs_aisle:'route',asrs_gate:'door_open',asrs:'warehouse',floor:'grid_on',building:'factory',rack:'view_week',conveyor:'linear_scale',location:'inventory_2',device:'precision_manufacturing',cnc:'manufacturing',bag_machine:'precision_manufacturing',laminator:'settings',stacker:'warehouse',forklift:'forklift',pallet:'pallet',cabinet:'electrical_services',wall:'view_week',column:'view_column',fence:'fence'};
 let gizmo,transformBefore=null,toolMode='translate';
 /* 拖放预览（B1）：幽灵图元 + 0.25m 对齐参考线，独立模块不与画布渲染耦合。 */
 let dropPreview=null,dragPoint=null,inlinePanel=null,dragKind='';
 const canvasNotice=document.createElement('span');canvasNotice.className='se-canvas-notice';canvasNotice.setAttribute('role','status');dialog.querySelector('.se-hint').append(canvasNotice);
 const say=(text,error=false)=>{$('seNotice').textContent=text;$('seNotice').classList.toggle('error',error);canvasNotice.textContent=text;canvasNotice.classList.toggle('error',error);};
 const inspector=$('seInspector'),inspectorToggle=$('seInspectorToggle'),body=dialog.querySelector('.se-body');
 function setInspector(open){inspector.hidden=!open;body.dataset.inspectorOpen=String(open);inspectorToggle.setAttribute('aria-expanded',String(open));}
 let inspectorOpenedBySelection=false;
 inspectorToggle.onclick=()=>{inspectorOpenedBySelection=false;setInspector(inspector.hidden);};
 dialog.querySelector('.se-center').append(dialog.querySelector('.se-site-tree'));
 setInspector(false);
 const controlPanel=deviceControlPanel($('seProperties'),{notice:say});
 const zonePanel=mountZoneConfig($('seZoneConfig'),{getNode:()=>current(),canWrite,notice:say,onLink:async(nodeId,zoneId)=>{
  if(current()?.id!==nodeId)throw Error('选择已改变，请重新选择');if(!editableSelection())throw Error('对象或子层级包含锁定图层，请先解锁');if(documentData.nodes.some(n=>n.id!==nodeId&&n.zone_ref===zoneId))throw Error('该区域已关联到画布中的其他对象');
  const node=clone(current()),area=await call('/api/v1/mdm/zones/'+zoneId+'/');if(JSON.stringify(current())!==JSON.stringify(node))throw Error('选择或画布内容已改变，请重试');let ancestor=documentData.nodes.find(n=>n.id===node.parent_id);while(ancestor&&!ancestor.floor_ref)ancestor=documentData.nodes.find(n=>n.id===ancestor.parent_id);if(ancestor&&ancestor.floor_ref!==area.floor)throw Error('实际区域不在当前楼层，请选择同一楼层的区域');
  change(()=>{current().zone_ref=zoneId;});await save();
 },onDetach:async(nodeId,zoneId)=>{
  if(current()?.id!==nodeId||current()?.zone_ref!==zoneId)throw Error('选择已改变，请重新选择');if(!editableSelection())throw Error('对象或子层级包含锁定图层，请先解锁');change(()=>{delete current().zone_ref;});await save();
 },onDeviceChange:async(zoneId,nodeId,machineId,removed)=>{
  const zone=documentData.nodes.find(n=>n.id===nodeId);if(!zone||zone.zone_ref!==zoneId)throw Error('区域已变化，请重新打开场景');
  const matches=documentData.nodes.filter(n=>n.binding?.kind==='machine'&&n.binding.id===machineId),detached=documentData.nodes.filter(n=>!n.binding&&n.detached_machine_id===machineId);if(matches.length>1||(!matches.length&&detached.length>1))throw Error('该设备在画布中有多个关联，请手动处理');const existing=matches[0]||(!removed?detached[0]:null);
  if(removed){if(!existing||existing.parent_id!==nodeId)return '设备已移出，画布没有对应组件';if(locked(documentData,existing))throw Error('设备组件图层已锁定，请手动解除关联');change(()=>{existing.binding=null;existing.detached_machine_id=machineId;},true);await save();return '设备已移出，画布图形保留并解除关联';}
  if(existing&&documentData.nodes.some(n=>n.parent_id===existing.id))throw Error('设备组件包含子层级，请手动调整位置');if(existing&&locked(documentData,existing))throw Error('设备组件图层已锁定，请先解锁');if(!existing&&documentData.nodes.length>=256)throw Error('场景已达256个元素上限');
  if(locked(documentData,zone)||zone.scale?.some(v=>Math.abs(v-1)>1e-6))throw Error('区域已锁定或缩放，请先解锁并还原比例');
  const zoneSnapshot=JSON.stringify(zone),existingSnapshot=JSON.stringify(existing);const [actual,m]=await Promise.all([call('/api/v1/mdm/zones/'+zoneId+'/'),call('/api/v1/mdm/machines/'+machineId+'/')]);if(m.space_zone!==zoneId||JSON.stringify(documentData.nodes.find(n=>n.id===nodeId))!==zoneSnapshot||JSON.stringify(documentData.nodes.find(n=>n.id===existing?.id))!==existingSnapshot)throw Error('设备或区域已变化，请重新操作');
  if(Math.abs(zone.params.width*1000-actual.w)>1||Math.abs(zone.params.depth*1000-actual.h)>1)throw Error('画布区域尺寸与实际区域不一致，请先核对');
  const width=Math.max(.2,Math.min(20,(m.pos_w||2000)/1000)),depth=Math.max(.2,Math.min(20,(m.pos_h||1500)/1000)),dx=0,dz=0,a=THREE.MathUtils.degToRad(zone.rotation),position=[zone.position[0]+Math.cos(a)*dx-Math.sin(a)*dz,zone.position[1]+.1,zone.position[2]+Math.sin(a)*dx+Math.cos(a)*dz];
  change(()=>{if(existing){existing.parent_id=nodeId;existing.position=position;existing.rotation=zone.rotation+(m.pos_rot||0);existing.binding={kind:'machine',id:machineId};delete existing.detached_machine_id;}else{const spec=templates.device,n={id:uuid(),kind:'device',name:m.name,position,rotation:zone.rotation+(m.pos_rot||0),parent_id:nodeId,navigation:{role:'device'},color:spec.color,params:{width,depth,height:2},binding:{kind:'machine',id:machineId}};if(zone.layer_id)n.layer_id=zone.layer_id;documentData.nodes.push(n);}},true);await save();return '设备已加入画布并暂放区域中心；请核对实际位置';
 },onCreated:async(created,source)=>{
  const base=current();if(!base||(source.floorNode?base.floor_ref!==source.id:base.zone_ref!==source.id))throw Error('选择已改变，请重新生成场景');
  if(documentData.nodes.length>=256)throw Error('场景已达256个元素上限');
  const width=Number(created.w)/1000,depth=Number(created.h)/1000;if(!Number.isFinite(width)||!Number.isFinite(depth)||width<.2||width>200||depth<.2||depth>200)throw Error('区域尺寸超出画布范围');
  const dx=source.floorNode?(Number(created.ox)+Number(created.w)/2)/1000-base.params.width/2:(Number(created.ox)+Number(created.w)/2-Number(source.ox)-Number(source.w)/2)/1000,dz=source.floorNode?(Number(created.oy)+Number(created.h)/2)/1000-base.params.depth/2:(Number(created.oy)+Number(created.h)/2-Number(source.oy)-Number(source.h)/2)/1000,a=THREE.MathUtils.degToRad(base.rotation),id=uuid(),spec=templates.floor;
  change(()=>{const node={id,kind:'floor',name:created.name,position:source.floorNode?[base.position[0]+Math.cos(a)*dx-Math.sin(a)*dz,base.position[1]+.1,base.position[2]+Math.sin(a)*dx+Math.cos(a)*dz]:[base.position[0]+Math.cos(a)*dx+Math.sin(a)*dz,base.position[1],base.position[2]-Math.sin(a)*dx+Math.cos(a)*dz],rotation:base.rotation,parent_id:source.floorNode?base.id:base.parent_id,navigation:{role:'workshop'},color:spec.color,params:{width,depth,height:.08},binding:null,zone_ref:created.id};if(base.layer_id)node.layer_id=base.layer_id;documentData.nodes.push(node);focusId=source.floorNode?base.id:(base.parent_id||null);selected=new Set([id]);},true);
  if(!documentData.nodes.some(node=>node.id===id))throw Error('画布未能添加区域');await save();
 }});
 const pointPanel=pointConfig($('seMachinePointConfig'),{canWrite,notice:say,canvasLayout:async machineId=>{
  const node=current(),zone=documentData.nodes.find(n=>n.id===node?.parent_id);if(!node||node.binding?.id!==machineId||node.binding?.kind!=='machine'||!zone?.zone_ref)throw Error('请将设备放在关联实际区域的层级内');
  const snapshot=clone(node),parent=clone(zone),actual=await call('/api/v1/mdm/zones/'+zone.zone_ref+'/');if(current()?.id!==snapshot.id)throw Error('选择已改变，请重新选择设备');
  if(actual.id!==parent.zone_ref||parent.scale?.some(v=>Math.abs(v-1)>1e-6)||Math.abs(parent.params.width*1000-actual.w)>1||Math.abs(parent.params.depth*1000-actual.h)>1)throw Error('画布区域尺寸与实际区域不一致，请先核对');
  const detail=await call('/api/v1/mdm/machines/'+machineId+'/');if(JSON.stringify(current())!==JSON.stringify(snapshot)||JSON.stringify(documentData.nodes.find(n=>n.id===parent.id))!==JSON.stringify(parent))throw Error('画布对象已变化，请重新同步');if(detail.space_zone!==parent.zone_ref)throw Error('设备未归属该实际区域，请先配置设备归属');
  const w=snapshot.params.width*(snapshot.scale?.[0]??1),h=snapshot.params.depth*(snapshot.scale?.[2]??1);if(!Number.isFinite(w)||!Number.isFinite(h))throw Error('此组件不支持同步尺寸');
  const rotation=((snapshot.rotation-parent.rotation)%360+360)%360,angle=Math.round(rotation/90)*90;if(Math.abs(rotation-angle)>1e-5&&Math.abs(rotation-angle+360)>1e-5)throw Error('实际设备朝向仅支持 0°、90°、180°、270°');
  const a=THREE.MathUtils.degToRad(parent.rotation),dx=snapshot.position[0]-parent.position[0],dz=snapshot.position[2]-parent.position[2];
  return {id:machineId,pos_x:Math.round((Math.cos(a)*dx+Math.sin(a)*dz+parent.params.width/2-w/2)*1000),pos_y:Math.round((-Math.sin(a)*dx+Math.cos(a)*dz+parent.params.depth/2-h/2)*1000),pos_w:Math.round(w*1000),pos_h:Math.round(h*1000),pos_rot:angle%360};
 }});
 // 空间和设备主数据仍在兼容配置页维护；入口仅对后端实际下发该菜单的用户可见。
 call('/api/v1/auth/me').then(profile=>{if(!disposed&&Array.isArray(profile.menus))$('seSiteConfigLink').hidden=!profile.menus.some(item=>item.id==='twin_config');}).catch(()=>{});
 const libraryUi=libraryWorkspace(root,{onThumbnail:()=>gisTools.refresh(),onTab:id=>{if(id==='map'&&mode!=='2d')setView('2d').then(()=>say('已切到 2D 平面以编辑地图')).catch(e=>say(e.message,true));}});
 /* 组态图（2026-10-29 接线）：它把图存进同一份 document 的 `process` 键，
    所以两件事必须传对，否则表现为"拖完提示已保存、刷新回原位"：
    ① getDocument 传**取值函数**而不是 documentData ——
       documentData 在 open()/撤销里会被整体重新赋值，传值会拿到过期引用；
    ② save 里必须先置 dirty —— save() 开头就是 `if(!dirty)return`，不改它就静默不存。 */
 const processUi=processCanvas(root,{
   canWrite,
   getDocument:()=>documentData,
   save:async()=>{dirty=true;await save();},
   notice:(text,isError)=>say(text,isError),
 });
 /* 工艺逻辑配置面板（2026-11-25）：与 processUi 同构——getDocument 传取值函数、
    save 先置 dirty。它只写 document.logic，后端 validate_logic 逐字段校验。 */
 const logicUi=window.sceneLogicUI?window.sceneLogicUI(root,{canWrite,getDocument:()=>documentData,save:async()=>{dirty=true;await save();},call,notice:say}):null;
 /* 画布内就地配置（B2）：高频 5 项浮层。所有写入都通过右侧现有字段的 change 事件，
    与 seInspector 同一 setter / 同一事务，不另起第二套写路径。 */
 if(window.sceneInlinePanel)inlinePanel=window.sceneInlinePanel(root,{
   getNode:()=>current(),
   setTag:(id,tag)=>change(()=>{const n=documentData.nodes.find(x=>x.id===id);if(n)n.tag=tag;}),
   notice:say,
   openDetail:()=>setInspector(true),
   /* B3：跳到左栏组态图。已有 processCanvas 是左栏常驻片段（_scene_process.html:44），
      expand 按钮可铺到中栏（scene_process.js:2208）。这里只做"展开 + 可见 + 提示"，
      不改 scene_process.js 的内部 API —— 定位到具体节点需 processUi 暴露接口，
      留作后续增强；当前先让"流程在哪配"一眼可达。 */
   openProcess:()=>{const p=$('seProcessPanel'),exp=$('seProcessExpand');if(!p){say('组态图面板未加载',true);return;}p.hidden=false;p.scrollIntoView({block:'nearest'});if(exp&&exp.getAttribute('aria-pressed')!=='true')exp.click();inlinePanel.hide();say('组态图已展开：在左栏选择工艺路线查看工序关系');},
   openLogic:()=>{if(logicUi)logicUi.open();},
 });
 $('seLogic').onclick=()=>{if(!canWrite){say('当前角色为只读，不能配置工艺逻辑',true);return;}if(logicUi)logicUi.open();else say('工艺逻辑模块未加载，请刷新页面后重试',true);};
 if(logicUi)logicUi.refreshExport();
 let liveMode=false,liveBusy=false,liveSequence=0;
 const clone=x=>JSON.parse(JSON.stringify(x)),uuid=()=>crypto.randomUUID().replaceAll('-','');
 const connections=connectPanel($,{documentData:()=>documentData,canWrite,uuid,change:fn=>change(fn,true)});
 function current(){return documentData?.nodes.find(n=>selected.has(n.id));}
 const gisTools=gisEditor(root,{canWrite,rackDepth:id=>asrsRacks.find(r=>r.id===id)?.depths||1,thumbnail:id=>libraryUi.thumbnail(id),document:()=>documentData,asset:()=>asset,focus:()=>focusId,selected:()=>current()?.id,notice:say,ensureSaved:async()=>{if(!asset)dirty=true;await save();},change:(fn,id)=>change(()=>{fn(documentData);if(id)selected=new Set([id]);},true),select:id=>{selected=new Set(id?[id]:[]);properties();},enter:id=>{if(documentData.nodes.some(n=>n.parent_id===id))enterLevel(id);},edit:id=>editObject(id),view2d:()=>setView('2d'),visible:()=>new Set([...groups].filter(([,g])=>g.visible).map(([id])=>id)),bounds:id=>{const g=groups.get(id);return g?new THREE.Box3().setFromObject(g):null;}});
 function editableSelection(){const affected=descendants(documentData?.nodes||[],selected);return !documentData?.nodes.some(n=>affected.has(n.id)&&locked(documentData,n));}
 async function setView(value){if(value!=='2d')closeSlotCanvas();mode=value;if(renderer)renderer.domElement.style.display=mode==='2d'?'none':'block';cameraView();await gisTools.show(value==='2d');if(mode===value)fit();}

 // 渲染合并到下一个动画帧：pointermove 每个事件都同步 render，2.5 秒会画 241 次（vsync 只有 60）。
 // 只置脏 + 挂一个 rAF，同一帧内多次请求只画一次；空闲时没有挂起帧 → 0 次渲染（常驻屏不允许空转 rAF）。
 let renderPending=0;
 function drawFrame(){renderPending=0;if(!renderer||!camera)return;renderer.render(scene,camera);}
 function requestRender(){if(renderPending)return;renderPending=requestAnimationFrame(drawFrame);}
 function render(){requestRender();}
 // 常驻两个相机：切视图只换引用 + 改投影参数，不再每次 pointermove 都 new 一个相机；
 // setSize 只在画布 CSS 尺寸/像素比变化时调用（原来每个 move 都调一次）。
 let cameraOrtho=null,cameraPersp=null,viewSizeKey='';
 // 相机只在这里构造一次；cameraView 里只改投影参数与位置
 function ensureCameras(aspect){
  if(!cameraOrtho)cameraOrtho=new THREE.OrthographicCamera(-1,1,1,-1,.05,50000);
  if(!cameraPersp)cameraPersp=new THREE.PerspectiveCamera(45,aspect,.05,50000);
 }
 function cameraView(){if(!renderer)return;const w=$('seViewport').clientWidth||800,h=$('seViewport').clientHeight||600,aspect=w/h;
  ensureCameras(aspect);
  if(mode==='3d'&&$('sePerspective').checked){cameraPersp.aspect=aspect;cameraPersp.near=Math.max(.05,span/250);cameraPersp.updateProjectionMatrix();camera=cameraPersp;}
  else{cameraOrtho.left=-span*aspect/2;cameraOrtho.right=span*aspect/2;cameraOrtho.top=span/2;cameraOrtho.bottom=-span/2;cameraOrtho.updateProjectionMatrix();camera=cameraOrtho;}
  camera.up.set(0,1,0);
  if(mode==='2d'){camera.position.copy(target).add(new THREE.Vector3(0,Math.max(span*2,100),.001));camera.up.set(0,0,-1);}
  else{const a=mode==='2.5d'?.65:angle,p=mode==='2.5d'?.65:pitch;camera.position.copy(target).add(new THREE.Vector3(Math.sin(a)*Math.cos(p),Math.sin(p),Math.cos(a)*Math.cos(p)).multiplyScalar(span*1.4));}
  camera.lookAt(target);camera.updateMatrixWorld();
  const sizeKey=w+'x'+h+'@'+renderer.getPixelRatio();
  if(sizeKey!==viewSizeKey){viewSizeKey=sizeKey;renderer.setSize(w,h);}
  if(gizmo){gizmo.camera=camera;configureTool();}root.querySelectorAll('[data-se-view]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.seView===mode)));render();}
 function fit(){if(mode==='2d'){gisTools.fit();return;}const box=new THREE.Box3();for(const g of groups.values())if(g.visible)box.union(new THREE.Box3().setFromObject(g));if(box.isEmpty())modelRoot?.traverse(o=>{if(o.userData.map_image_id&&o.visible)box.union(new THREE.Box3().setFromObject(o));});if(box.isEmpty()){target.set(0,0,0);span=25;}else{box.getCenter(target);const size=box.getSize(new THREE.Vector3());const viewport=$('seViewport'),aspect=viewport.clientWidth/Math.max(viewport.clientHeight,1);
 const sin=Math.sin(THREE.MathUtils.degToRad(22.5));
 const radius=size.length()/2;
 span=Math.max(5,1.08*radius*(mode==='3d'&&$('sePerspective').checked?1/(1.4*sin):2)/Math.min(1,Math.max(.25,aspect)));}cameraView();}
 function disposeGroup(group){group.traverse(o=>{o.geometry?.dispose();for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[])){m.map?.dispose();m.dispose();}});}
 // 选中框挂成被选对象的子节点：平移/旋转/缩放下自动跟随，几何只建一次（单位立方体的 12 条棱）。
 // 原来每次 highlight() 都 dispose + new THREE.BoxHelper，而 pointermove 拖动分支每次都调它 → 拖动时每帧新建约 2 个 BufferGeometry。
 let outlineGeometry=null,outlineGroup=null,outlineKey='';
 function outlineSizeKey(n){return n.kind+'|'+JSON.stringify(n.params||{})+'|'+(n.model_version_id||'');}
 function removeOutline(){if(outline){outline.removeFromParent();outline.material.dispose();outline=null;}outlineGroup=null;outlineKey='';}
 function placeOutline(group,n){
  group.updateWorldMatrix(true,true);
  const inv=new THREE.Matrix4().copy(group.matrixWorld).invert(),m=new THREE.Matrix4(),box=new THREE.Box3();
  group.traverse(o=>{if(!o.isMesh||!o.geometry)return;if(!o.geometry.boundingBox)o.geometry.computeBoundingBox();m.multiplyMatrices(inv,o.matrixWorld);box.union(o.geometry.boundingBox.clone().applyMatrix4(m));});
  if(box.isEmpty()){removeOutline();return;}
  if(!outlineGeometry)outlineGeometry=new THREE.EdgesGeometry(new THREE.BoxGeometry(1,1,1));
  if(!outline){outline=new THREE.LineSegments(outlineGeometry,new THREE.LineBasicMaterial({color:0x9a82ff,depthTest:false}));outline.renderOrder=999;outline.userData.editorOverlay=true;outline.name='editor-outline';}
  if(outline.parent!==group)group.add(outline);
  const size=box.getSize(new THREE.Vector3()),center=box.getCenter(new THREE.Vector3());
  outline.position.copy(center);outline.rotation.set(0,0,0);outline.scale.copy(size);
  outlineGroup=group;outlineKey=outlineSizeKey(n);
 }
 function highlight(){const node=current(),group=node?groups.get(node.id):null;
  if(!group)removeOutline();
  else if(outlineGroup!==group||outlineKey!==outlineSizeKey(node))placeOutline(group,node);
  if(gizmo){if(group&&canWrite&&editableSelection()&&selected.size===1&&toolMode!=='select')gizmo.attach(group);else gizmo.detach();}
  render();}
 function tree(){const old=$('seTree').value;$('seTree').innerHTML=ordered(documentData.nodes).map(({node:n,depth})=>`<option value="${n.id}">${'　'.repeat(depth)}${depth?'↳ ':''}${esc(n.name)}${n.binding?' · 已关联':''}</option>`).join('');$('seTree').value=current()?.id||old;levelView();}
 function levelView(fitPlan=false){if(focusId&&!documentData.nodes.some(n=>n.id===focusId))focusId=null;const site=documentData.nodes.find(n=>!n.parent_id&&n.navigation?.role==='site');if(!focusId&&site)focusId=site.id;const chain=[];for(let n=documentData.nodes.find(n=>n.id===focusId);n;n=documentData.nodes.find(p=>p.id===n.parent_id))chain.unshift(n);$('seLevelPath').innerHTML=`<button type="button" data-se-level="">${esc(documentData.name)}</button>`+chain.filter(n=>n.id!==site?.id).map(n=>`<span>›</span><button type="button" data-se-level="${n.id}">${esc(n.name)}</button>`).join('');$('seLevelBack').disabled=!focusId||focusId===site?.id;const visibleRacks=new Set(documentData.nodes.filter(n=>n.kind==='asrs'&&(n.parent_id||null)===focusId).map(n=>n.id));
 for(const n of documentData.nodes){const g=groups.get(n.id);if(g)g.visible=(n.parent_id||null)===focusId||visibleRacks.has(n.parent_id)||(n.id===focusId&&['floor','asrs'].includes(n.kind));}const byId=new Map(documentData.nodes.map(n=>[n.id,n])),ancestors=[];for(let n=byId.get(focusId);n;n=byId.get(n.parent_id))ancestors.unshift(n);const building=ancestors.find(n=>n.navigation?.role==='building'),floor=ancestors.find(n=>n.navigation?.role==='floor'),base=building?.id||site?.id||focusId;const levels=documentData.nodes.filter(n=>n.parent_id===base&&(building?n.navigation?.role==='floor':n.navigation?.role==='building'));levelRail.update(levels.map(n=>({id:n.id,name:n.name,elevation:building?n.position[1]:null})),floor?.id||(!building?'':focusId));if(modelRoot){basemapScope(modelRoot,documentData,focusId);applyLayers3D(modelRoot,documentData);}gisTools.refresh(fitPlan);render();}
 function enterLevel(id){focusId=id||null;selected.clear();properties();levelView(mode==='2d');if(mode!=='2d')fit();}
 function hierarchyProperties(n){const excluded=descendants(documentData.nodes,[n.id]);$('seParent').innerHTML='<option value="">场景根级</option>'+ordered(documentData.nodes).filter(({node:p})=>!excluded.has(p.id)).map(({node:p,depth})=>`<option value="${p.id}">${'　'.repeat(depth)}${esc(p.name)}</option>`).join('');$('seParent').value=n.parent_id||'';$('seRole').value=n.navigation?.role||'';$('seEnterLevel').disabled=!documentData.nodes.some(p=>p.parent_id===n.id);}
 async function bindings(){const node=current(),kind=$('seBindingKind').value,request=++bindingSequence;if(!node||!kind){$('seBindingObject').innerHTML='<option value="">请选择</option>';return;}try{const data=await call(api+'/binding-options/?kind='+kind+'&q='+encodeURIComponent($('seBindingSearch').value));if(request!==bindingSequence||current()?.id!==node.id)return;$('seBindingObject').innerHTML='<option value="">请选择</option>'+data.items.map(o=>`<option value="${o.id}">${esc(o.name)} · ${esc(o.code)}</option>`).join('');if(node.binding?.kind===kind){const id=String(node.binding.id);if(![...$('seBindingObject').options].some(o=>o.value===id))$('seBindingObject').add(new Option('当前关联 #'+id,id));$('seBindingObject').value=id;}}catch(e){say(e.message,true);}}
 /* ---------- 缺陷 1：把"屏幕上的真实尺寸"和"面板里的参数尺寸"分成两行 ----------
   实测（2026-10-29 走查）：一台 params.width=2 的设备，把「比例 X」改成 2 之后，
   屏幕上宽度 2 → 4（__seDebug 包围盒 w 2→4，正好 ×2），而「宽度（米）」输入框
   仍然写 2。差一倍，而且**看起来完全正常** —— 照面板数字报给现场就是错的。
   修法不是砍掉比例（比例有用），而是另起一行只读的「实际尺寸」：
   数字从场景图里的 Box3 量（= 屏幕上那个盒子的真实外框），所以它天然包含
   params × node.scale，也天然包含模型自带的 params.scale。
   ⚠ 这一行必须**永远**反映屏幕：任何改尺寸/改比例的路径最后都要走
     refreshActualSize()（properties() 末尾 + redraw() 末尾各一次）。 */
const AXIS_OF={width:0,length:0,bay_width:0,spacing:0,depth:2,height:1,layer_height:1};
const fmtLen=v=>String(Number((Math.round(v*100)/100).toFixed(2)));
function worldSize(n){
 const g=groups.get(n.id);
 if(g){g.updateWorldMatrix(true,true);const box=new THREE.Box3().setFromObject(g);
  if(!box.isEmpty()){const s=box.getSize(new THREE.Vector3());return{w:s.x,d:s.z,h:s.y};}}
 /* 兜底：properties() 可能跑在 redraw() 之前（change() 就是这个顺序），
    此时场景图里还是旧几何。按 params×scale 现算，但**只对能确定公式的组件**算
    （宽/深/高三个参数齐备的那些，公式与 twin/scene_editor_geometry.py 一致）；
    货架/输送线/已导入模型不猜，显示 —，等 redraw 用包围盒补齐。宁可空一格，不给假数字。 */
 const p=n.params||{},s=n.scale||[1,1,1];
 if(p.width!==undefined&&p.depth!==undefined&&p.height!==undefined)return{w:p.width*s[0],d:p.depth*s[2],h:p.height*s[1]};
 return null;
}
function scaleLabel(scale){
 if(scale.every(v=>Math.abs(v-1)<1e-6))return '';
 const same=scale.every(v=>Math.abs(v-scale[0])<1e-6);
 return same?`×${fmtLen(scale[0])}`:`×${fmtLen(scale[0])} / ×${fmtLen(scale[1])} / ×${fmtLen(scale[2])}`;
}
function refreshActualSize(){
 const box=$('seActualSize');if(!box)return;
 const n=current();
 if(!n){box.hidden=true;return;}
 const size=worldSize(n),scale=n.scale||[1,1,1],tag=scaleLabel(scale),children=documentData.nodes.filter(x=>x.parent_id===n.id).length;
 box.hidden=false;
 $('seActualValue').innerHTML=size
  ?`宽 <b>${fmtLen(size.w)}</b> × 深 <b>${fmtLen(size.d)}</b> × 高 <b>${fmtLen(size.h)}</b> 米`
  :'宽 — × 深 — × 高 — 米 <em class="se-actual-why">（该组件要先有几何才能量）</em>';
 const warn=$('seScaleWarn'),text=$('seScaleWarnText'),bake=$('seBakeScale');
 warn.hidden=!tag;
 if(!tag)return;
 /* ⚠ 这里**只改文本与按钮显隐，绝不重建 DOM**。实测（2026-10-29）：
    早先这行用 innerHTML 整块重画，而改尺寸/改比例之后的 redraw() 是**异步**的
    （要等 /editor/preview/ 返回），它结束时会再调一次 refreshActualSize ——
    于是"用户按下鼠标那一刻"只要撞上这次重画，按钮节点就被换掉，
    mouseup 落在新节点上，浏览器**不派发 click**（click 要求 mousedown/mouseup
    同一目标）→ 按钮看着好好的却点不动。程序化 el.click() 却是好的，
    属于最难查的一类。DOM 幂等之后这个竞态消失（同一脚本实测：
    document 上的 click 捕获从 0 次变 1 次，比例从 [2,1,1] 复位为 [1,1,1]）。 */
 text.textContent=children
  ?`已叠加缩放 ${tag} · 含子级，只能整体放大（实际尺寸以上述为准）`
  :`已叠加缩放 ${tag}（实际尺寸以上述为准）`;
 bake.hidden=!!children;
 bake.title=children?'':'把 '+tag+' 折算进尺寸参数，比例复位为 1，屏幕上大小不变';
 bake.dataset.nodeId=n.id;
}
/* 「折算进尺寸」= params *= scale 且 scale 复位 [1,1,1]。
   走 change() 而不是直接改：这样进撤销栈（用户点错了 Ctrl+Z 能回来），
   也顺带保存、重排属性面板。
   为什么父级不给折算：子元素的位置是**绝对坐标**（见 scene_hierarchy.moveDescendants），
   把父级的尺寸参数改大并不会等比放大子元素，折算完父子就错位了。 */
function bakeScale(id){
 const n=documentData.nodes.find(x=>x.id===id);if(!n)return;
 const scale=n.scale||[1,1,1],spec=templates[n.kind]?.params||{},next=clone(n.params),bad=[];
 if(n.kind==='model')next.scale=Number(((next.scale||1)*scale[0]).toFixed(4));
 else for(const [key,axis]of Object.entries(AXIS_OF)){
  if(next[key]===undefined||Math.abs(scale[axis]-1)<1e-9)continue;
  next[key]=Number((next[key]*scale[axis]).toFixed(4));
 }
 /* 先把越界拦下来：参数有 min/max（后端会 400 拒绝），等保存失败再报错等于让用户白点一次 */
 for(const [key,v]of Object.entries(next)){const line=spec[key];if(!line)continue;
  if(v<line[1]-1e-9||v>line[2]+1e-9)bad.push(`${labels[key]||key}=${fmtLen(v)} 超出 ${line[1]}~${line[2]}`);}
 if(bad.length){say('折算后尺寸超出组件允许范围：'+bad.join('；'),true);return;}
 change(()=>{const node=documentData.nodes.find(x=>x.id===id);Object.assign(node.params,next);node.scale=[1,1,1];});
 say('已把缩放折算进尺寸参数，比例复位为 1，屏幕尺寸不变；撤销（Ctrl+Z）可恢复。');
}

let rackTypes=[];
async function loadRackTypes(){const all=[];let path='/api/v1/common/dict-items/?dict_type_code=asrs_rack_type';for(let page=0;path&&page<100;page++){const data=await call(path),rows=Array.isArray(data)?data:data.results;if(!Array.isArray(rows))throw Error('立库类型数据格式不正确');all.push(...rows);if(Array.isArray(data)||!data.next){path='';break;}const next=new URL(data.next,location.origin);if(next.origin!==location.origin)throw Error('立库类型分页地址无效');path=next.pathname+next.search;}if(path)throw Error('立库类型数据过多，请联系管理员');rackTypes=all;return all;}
function rackTypeName(r){if(!r)return '';const code=r.type_code||r.kind,item=rackTypes.find(x=>x.code===code);return item?item.label+(item.is_active?'':'（已停用）'):(code||'未设置');}
async function loadRackTypeChoices(){const select=$('seNewRackKind'),previous=select.value;select.replaceChildren(new Option('正在读取类型…',''));try{const items=await loadRackTypes();select.replaceChildren(new Option('请选择立库类型',''));for(const item of items)if(item.is_active&&['stacker','multi'].includes(item.value))select.add(new Option(item.label,item.code));if([...select.options].some(x=>x.value===previous))select.value=previous;if(select.options.length===1)$('seNewRackError').textContent='暂无可用的立库类型，请先在数据字典中维护。';else $('seNewRackError').textContent='';}catch(e){select.replaceChildren(new Option('类型读取失败',''));$('seNewRackError').textContent='立库类型读取失败：'+e.message;}}
async function asrsOptions(node){const host=$('seAsrsConfig');host.hidden=node?.kind!=='asrs';if(host.hidden){asrsMappingKey='';asrsMappingSequence++;syncAsrsLive(null);return;}for(const [id,key] of [['seAsrsReverseCol','column_reverse'],['seAsrsReverseRow','row_reverse'],['seAsrsReverseDepth','depth_reverse']]){$(id).checked=!!node.asrs_layout?.[key];$(id).disabled=!canWrite;}const mappingKey=JSON.stringify([node.id,node.asrs_rack_id,node.asrs_revision,node.params?.cols,node.params?.rows,node.params?.levels]);if(mappingKey!==asrsMappingKey){closeSlotCanvas();$('seSlotEditor').replaceChildren();$('seSlotEditorStatus').textContent='';asrsMappingKey=mappingKey;asrsMappingSequence++;$('seAsrsMappingStatus').textContent='';$('seSlotAdjustStatus').textContent='';for(const id of ['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth'])$(id).value='';for(const id of ['seSlotX','seSlotY','seSlotZ'])$(id).value='0';}$('seAsrsBeamColor').value=node.asrs_style?.beam_color||'#df9f46';$('seAsrsBeamThickness').value=node.asrs_style?.beam_thickness??.08;if(!rackTypes.length){try{await loadRackTypes();}catch(e){/* 保留编码，避免历史立库类型不可见 */}if(current()?.id!==node.id)return;}if(!asrsRacks.length&&!asrsLoading){asrsLoading=true;try{const data=await call('/api/v1/wms/asrs/racks/');asrsRacks=Array.isArray(data)?data:[];if(current()?.id===node.id)redraw();}catch(e){$('seAsrsStatus').textContent='读取立库失败：'+e.message;}finally{asrsLoading=false;}if(current()?.id!==node.id)return;}const select=$('seAsrsRack');select.replaceChildren(new Option('请选择立库',''));for(const r of asrsRacks)select.add(new Option(r.name,r.id));select.value=node.asrs_rack_id||'';const r=asrsRacks.find(x=>x.id===node.asrs_rack_id);$('seAsrsType').textContent=r?'立库类型：'+rackTypeName(r):'未关联立库';$('seAsrsStatus').textContent=r?`已建 ${r.location_count} / ${r.slot_count} 格口；差异 ${r.diff}。画布货格为布局示意，不代表库存状态；横梁样式与库位方向改完即同步到两个仓库视图。`:'当前货格为单深示意，不代表库存状态；选择立库后可载入参数。';const plane=node.params.cols*node.params.rows*(r?.depths||1),total=plane*node.params.levels;if(total>20000)$('seAsrsStatus').textContent+=` 示意货格共 ${total} 格，超过 20000 格，2D、2.5D 和 3D 均不显示示意货格。`;else if(plane>5000)$('seAsrsStatus').textContent+=` 2D 平面共 ${plane} 格，超过 5000 格，2D 不显示示意货格；2.5D 和 3D 仍可显示。`;select.disabled=$('seAsrsLoad').disabled=!canWrite;syncAsrsLive(node,r);for(const id of ['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth','seSlotX','seSlotY','seSlotZ','seSlotAdjust'])$(id).disabled=!canWrite;}
 function slotLayout(n){return n.asrs_layout||{column_reverse:false,row_reverse:false,depth_reverse:false,offsets:{}};}
 function previewSlot(){
  for(const g of groups.values()){const old=g.getObjectByName('__slot_preview');if(old){g.remove(old);old.geometry.dispose();old.material.dispose();}}
  const n=current(),rack=asrsRacks.find(r=>r.id===n?.asrs_rack_id),group=n&&groups.get(n.id);if(!rack||!group||n.kind!=='asrs'){gisTools.previewSlot(null);render();return;}
  const ids=['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth'],v=ids.map(k=>Number($(k).value)),limits=[rack.rows,rack.cols,rack.levels,rack.depths];
  if(ids.some(k=>!$(k).value.trim())||v.some((x,i)=>!Number.isInteger(x)||x<1||x>limits[i])){gisTools.previewSlot(null);render();return;}
  const p=n.params,L=slotLayout(n),[r,c,l,d]=v,rr=L.row_reverse?p.rows+1-r:r,cc=L.column_reverse?p.cols+1-c:c,dd=L.depth_reverse?rack.depths+1-d:d,offset=['seSlotX','seSlotY','seSlotZ'].map(k=>Number($(k).value));
  if(offset.some(x=>!Number.isFinite(x)||Math.abs(x)>10)){gisTools.previewSlot(null);render();return;}
  const mesh=new THREE.Mesh(new THREE.BoxGeometry(p.bay_width*.82,p.layer_height*.65,p.row_depth/rack.depths*.82),new THREE.MeshBasicMaterial({color:0xf59e0b,transparent:true,opacity:.68,depthWrite:false}));mesh.name='__slot_preview';mesh.position.set((cc-.5-p.cols/2)*p.bay_width+offset[0],.15+(l-1)*p.layer_height+p.layer_height*.33+offset[1],(rr-1-(p.rows-1)/2)*(p.row_depth+p.aisle_width)+((dd-.5)/rack.depths-.5)*p.row_depth+offset[2]);group.add(mesh);group.updateWorldMatrix(true,false);const world=group.localToWorld(mesh.position.clone());gisTools.previewSlot([world.x,world.z]);render();
 }
 for(const id of ['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth'])$(id).onchange=()=>{const key=['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth'].map(k=>$(k).value.trim()).join(',');const values=current()?.asrs_layout?.offsets?.[key]||[0,0,0];['seSlotX','seSlotY','seSlotZ'].forEach((k,i)=>$(k).value=values[i]);previewSlot();};
 for(const id of ['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth','seSlotX','seSlotY','seSlotZ'])$(id).addEventListener('input',()=>requestAnimationFrame(previewSlot));
 for(const [id,key] of [['seAsrsReverseCol','column_reverse'],['seAsrsReverseRow','row_reverse'],['seAsrsReverseDepth','depth_reverse']])$(id).onchange=()=>{if(!canWrite||!current())return;const node=current();change(()=>{const n=current();n.asrs_layout=clone(slotLayout(n));n.asrs_layout[key]=$(id).checked;});pushLayout(node,'库位方向');};
 $('seSlotAdjust').onclick=()=>{const n=current(),rack=asrsRacks.find(r=>r.id===n?.asrs_rack_id),out=$('seSlotAdjustStatus');if(!canWrite||!n||!rack){out.textContent='请先选择立库并载入参数。';return;}const inputs=['seSlotRow','seSlotCol','seSlotLayer','seSlotDepth'];const values=inputs.map(id=>$(id).value.trim()?Number($(id).value):NaN),max=[rack.rows,rack.cols,rack.levels,rack.depths];if(values.some((v,i)=>!Number.isInteger(v)||v<1||v>max[i])){out.textContent='请填写有效的排、列、层、深。';return;}const xyz=['seSlotX','seSlotY','seSlotZ'].map(id=>$(id).value.trim()?Number($(id).value):NaN);if(xyz.some(v=>!Number.isFinite(v)||Math.abs(v)>10)){out.textContent='偏移请填写 -10 至 10 米。';return;}const key=values.join(','),layout=clone(slotLayout(n));if(xyz.every(v=>v===0))delete layout.offsets[key];else layout.offsets[key]=xyz;if(Object.keys(layout.offsets).length>200){out.textContent='最多调整 200 个特殊库位。';return;}change(()=>{current().asrs_layout=layout;});pushLayout(current(),'特殊库位位置');out.textContent='位置已调整：先存画布草稿，同时同步到两个仓库视图；WMS 库位身份与坐标不变。';};
 function closeSlotCanvas(){$('seSlotWorkspaceHome').append($('seSlotWorkspace'));$('seSlotCanvasPanel').hidden=true;}
 $('seSlotCanvasClose').onclick=closeSlotCanvas;
 let slotPreviewKey='', pickedSlot=null;
 function selectDamageSlot(coord){const n=current();pickedSlot=coord&&n?{nodeId:n.id,coord}:null;$('seDamagePicked').textContent=coord?`${coord[0]}排 ${coord[1]}列 ${coord[2]}层 ${coord[3]}深`:'请选择一个已建库位。';}
 async function updateDamage(damaged){const n=current(),out=$('seSlotEditorStatus');if(!n?.asrs_rack_id||!pickedSlot||pickedSlot.nodeId!==n.id){out.textContent='请先选择一个已建库位。';return;}const [row,col,layer,depth]=pickedSlot.coord;try{await call('/api/v1/wms/asrs/racks/'+n.asrs_rack_id+'/slot-damage/','POST',{row,col,layer,depth,damaged,reason:$('seDamageReason').value});out.textContent=damaged?'库位已标记损坏并锁定。':'已清除损坏；库位仍保持锁定。';}catch(e){out.textContent='操作失败：'+e.message;}}
 $('seDamageSet').onclick=()=>updateDamage(true);$('seDamageClear').onclick=()=>updateDamage(false);
 async function updateSlotLock(locked){const n=current(),out=$('seSlotEditorStatus');if(!n?.asrs_rack_id||!pickedSlot||pickedSlot.nodeId!==n.id){out.textContent='请先选择一个已建库位。';return;}const [row,col,layer,depth]=pickedSlot.coord;try{await call('/api/v1/wms/asrs/racks/'+n.asrs_rack_id+'/slot-lock/','POST',{row,col,layer,depth,locked});out.textContent=locked?'库位已锁定。':'库位已解除锁定。';}catch(e){out.textContent='操作失败：'+e.message;}}
 $('seSlotLock').onclick=()=>updateSlotLock(true);$('seSlotUnlock').onclick=()=>updateSlotLock(false);
 $('seSlotEditorOpen').onclick=async()=>{const node=current(),rack=asrsRacks.find(r=>r.id===node?.asrs_rack_id),out=$('seSlotEditorStatus');if(!rack){out.textContent='请先关联立库并载入参数。';return;}if(!canWrite){out.textContent='当前账号没有编辑权限。';return;}try{const data=await call('/api/v1/wms/asrs/racks/'+rack.id+'/slot-layout/');if(current()?.id!==node.id)return;if(data.revision!==node.asrs_revision){out.textContent='立库参数已变化，请重新载入。';return;}const initial=node.excluded_slots??data.excluded_slots;if(!Array.isArray(node.excluded_slots))change(()=>{current().excluded_slots=initial;});mountSlotEditor($('seSlotEditor'),rack,initial,values=>{if(current()?.id!==node.id)return;change(()=>{current().excluded_slots=values;});slotPreviewKey='';$('seSlotApply').disabled=true;out.textContent='格口修改已写入画布草稿，尚未应用到库位。';},selectDamageSlot);if(mode==='2d'){$('seSlotCanvasPanel').append($('seSlotWorkspace'));$('seSlotCanvasPanel').hidden=false;}out.textContent='请选择格口进行编辑。';}catch(e){out.textContent='格口编辑暂不可用：'+e.message;}};
 $('seSlotToggle').onclick=()=>{const n=current(),out=$('seSlotEditorStatus');if(!n||!pickedSlot||pickedSlot.nodeId!==n.id||!Array.isArray(n.excluded_slots)){out.textContent='请先打开格口编辑并选择一个格口。';return;}const coord=pickedSlot.coord,key=coord.join(','),old=n.excluded_slots.some(x=>x.join(',')===key);change(()=>{current().excluded_slots=old?current().excluded_slots.filter(x=>x.join(',')!==key):[...current().excluded_slots,coord];});slotPreviewKey='';$('seSlotApply').disabled=true;$('seSlotPicked').textContent=coord.join(' / ')+' · '+(old?'存在':'不存在');out.textContent='格口修改已写入草稿，尚未应用到库位。';$('seSlotEditorOpen').click();};
 $('seSlotPreview').onclick=async()=>{const n=current(),out=$('seSlotEditorStatus');if(!n?.asrs_rack_id||!Array.isArray(n.excluded_slots)){out.textContent='请先打开格口编辑并调整格口。';return;}const key=JSON.stringify([n.id,n.asrs_rack_id,n.asrs_revision,n.excluded_slots]);slotPreviewKey='';$('seSlotApply').disabled=true;try{const data=await call('/api/v1/wms/asrs/racks/'+n.asrs_rack_id+'/slot-layout/','POST',{action:'preview',revision:n.asrs_revision,excluded_slots:n.excluded_slots});if(!current()||JSON.stringify([current().id,current().asrs_rack_id,current().asrs_revision,current().excluded_slots])!==key)return;const r=data.result,blocked=r.blocked_codes||[];out.textContent=`预计新增 ${r.add} 个、删除 ${r.remove} 个、保留 ${r.keep} 个库位。`+(blocked.length?' 以下库位被引用，请先处理：'+blocked.join('、'):'请核对后确认应用。');if(!blocked.length){slotPreviewKey=key;$('seSlotApply').disabled=false;}}catch(e){out.textContent='预览失败：'+e.message;}};
 $('seSlotApply').onclick=async()=>{const n=current(),out=$('seSlotEditorStatus'),key=n&&JSON.stringify([n.id,n.asrs_rack_id,n.asrs_revision,n.excluded_slots]);if(!slotPreviewKey||key!==slotPreviewKey){out.textContent='配置已变化，请重新预览。';$('seSlotApply').disabled=true;return;}const btn=$('seSlotApply');btn.disabled=true;slotPreviewKey='';try{const data=await call('/api/v1/wms/asrs/racks/'+n.asrs_rack_id+'/slot-layout/','POST',{action:'apply',revision:n.asrs_revision,excluded_slots:n.excluded_slots});const rack=asrsRacks.find(r=>r.id===n.asrs_rack_id);if(rack)rack.revision=data.revision;if(current()?.id===n.id){change(()=>{current().asrs_revision=data.revision;});try{await save();out.textContent='库位结构已应用，画布草稿已保存；请重新生成并发布场景。';}catch(e){out.textContent='库位结构已应用，但画布保存失败，请重新载入立库参数：'+e.message;}}}catch(e){out.textContent='应用失败：'+e.message;}};
 $('seAsrsMapping').onclick=async()=>{
  const node=current(),rack=asrsRacks.find(r=>r.id===node?.asrs_rack_id),output=$('seAsrsMappingStatus');
  if(!node||!rack){output.textContent='请先选择立库并载入参数。';return;}
  if(node.asrs_revision!==rack.revision||['cols','rows','levels'].some(k=>Number(node.params[k])!==Number(rack[k]))){output.textContent='画布结构与已载入的立库参数不一致，请重新载入后检查。';return;}
  const key=asrsMappingKey,seq=++asrsMappingSequence;output.textContent='正在检查库位…';
  try{const data=await call('/api/v1/wms/asrs/canvas-mapping/?library='+encodeURIComponent(rack.library));
   if(seq!==asrsMappingSequence||key!==asrsMappingKey)return;
   if(data.revision!==rack.revision){output.textContent='立库参数已变化，请重新载入参数后检查。';return;}
   const count=k=>Number.isInteger(data[k])&&data[k]>=0?data[k]:null;
   if(['expected','matched','missing','duplicates','outside','code_mismatch'].some(k=>count(k)===null))throw Error('库位检查结果不完整');
   output.textContent=`按立库规则检查：预计 ${data.expected} 格，已匹配 ${data.matched}，未建档 ${data.missing}，重复 ${data.duplicates}，额外 ${data.outside}，编码不一致 ${data.code_mismatch}。仅检查，不修改库位。`;
  }catch(e){if(seq===asrsMappingSequence&&key===asrsMappingKey)output.textContent='检查失败：'+e.message;}
 };
 $('seAsrsBeamColor').onchange=$('seAsrsBeamThickness').onchange=()=>{const color=$('seAsrsBeamColor').value,thickness=Number($('seAsrsBeamThickness').value);if(!Number.isFinite(thickness)||thickness<.03||thickness>.4){say('横梁粗细请填写 0.03～0.4 米',true);return;}const node=current();change(()=>{current().asrs_style={beam_color:color,beam_thickness:thickness};});if(node)pushAppearance(node,{beam_color:color,beam_thickness:thickness},'横梁样式');};
 $('seAsrsLoad').onclick=async()=>{const nodeId=current()?.id,id=Number($('seAsrsRack').value);if(!id){say('请选择立库',true);return;}let r;try{const rows=await call('/api/v1/wms/asrs/racks/');asrsRacks=Array.isArray(rows)?rows:[];r=asrsRacks.find(x=>x.id===id);if(current()?.id!==nodeId)throw Error('选择已改变，请重新选择组件');if(!r)throw Error('立库不存在或已停用');}catch(e){say(e.message,true);return;}let values;try{values=rackParams(r);}catch(err){say(err.message,true);return;}change(()=>{if(current().asrs_rack_id!==id){if(current().asrs_layout)current().asrs_layout.offsets={};delete current().excluded_slots;}current().asrs_rack_id=id;current().asrs_revision=r.revision;current().params=values;current().name=r.name;});};
/* ---------------- 画布外观 → 库级外观（2026-11-12，配套契约 v1.12） ----------------
   背景：外观原本只能从"已发布到仓库大屏的场景版本"里读，改一个横梁颜色要走
   生成 GLB → 转换 → 确认 → 审核 → 发布。现在库级外观（`AsrsRackAppearance`）
   是首选来源，所以画布**改完就写过去**，两个仓库视图 10 秒内自己刷新。

   三条纪律：
   ① 画布草稿照旧写（`change()`），外观只是**额外**同步一份。这样即使同步失败，
      画布本身不丢改动；反之不写草稿只写外观，画布上的 GLB 预览就对不上。
   ② 未关联立库（没有 asrs_rack_id）时不发请求，但**必须说清楚**：
      "只存在画布草稿里，不会同步到两个仓库视图"。静默不同步 = 用户以为生效了。
   ③ 同步失败不抛、不打断编辑，只在提示条写原因。一个颜色没同步上，
      不该让正在摆的布局存不下去。

   为什么方向/偏移用「先读再合并」而颜色用「只传变化项」：
   颜色/粗细是平铺字段，服务端按传入的子集更新；而 `asrs_layout` 是一个整体对象，
   直接拿画布那份覆盖会把库里已有、画布没载入的 offsets 抹掉。所以先取回来做并集
   （画布优先）。已知限制：画布把某个偏移**清空**时，并集表达不了"删除" ——
   这种情况要整份清空，走接口 delete 后再存。 */
async function pushAppearance(node, patch, label) {
  const id = node?.asrs_rack_id;
  if (!id) {
    say(label + '已存进画布草稿；这个组件还没关联立库，不会同步到库位网格 / 立库 3D。关联后可再改一次。');
    return;
  }
  try {
    await call('/api/v1/wms/asrs/racks/' + id + '/appearance/', 'PUT', patch);
    say(label + '已保存，并同步到库位网格与立库 3D 视图（10 秒内生效）。');
  } catch (e) {
    say(label + '已存进画布草稿，但同步到两个仓库视图失败：' + e.message + '（画布内容不受影响）', true);
  }
}
async function pushLayout(node, label) {
  const id = node?.asrs_rack_id;
  if (!id) {
    say(label + '已存进画布草稿；这个组件还没关联立库，不会同步到库位网格 / 立库 3D。');
    return;
  }
  const local = slotLayout(node);
  try {
    const cur = await call('/api/v1/wms/asrs/racks/' + id + '/appearance/');
    const base = (cur.appearance && cur.appearance.asrs_layout)
      || { column_reverse: false, row_reverse: false, depth_reverse: false, offsets: {} };
    const next = {
      column_reverse: !!local.column_reverse,
      row_reverse: !!local.row_reverse,
      depth_reverse: !!local.depth_reverse,
      offsets: Object.assign({}, base.offsets || {}, local.offsets || {}),
    };
    await call('/api/v1/wms/asrs/racks/' + id + '/appearance/', 'PUT', { asrs_layout: next });
    say(label + '已保存，并同步到库位网格与立库 3D 视图（10 秒内生效）。');
  } catch (e) {
    say(label + '已存进画布草稿，但同步到两个仓库视图失败：' + e.message + '（画布内容不受影响）', true);
  }
}

/* ---------------- 立库实时摘要（2026-11-12） ----------------
   用户原话：「在场景画布模块中补充当前库位网络、立库 3D 视图下的仓库数据，
   让 2 个菜单的数据和可视化图形关联起来」。
   判据：画布里的立库节点要能回答"这座库现在多满"，并且一跳就到那两个菜单页。

   四条刻意的取舍：
   ① 只读。画布不写库位状态（写操作在「编辑格口」里，那里有预览与确认）。
   ② 走 summary=1，不拉 6528 个格口 —— 侧栏要四个数，不是一屏格子。
   ③ 节流 5 秒。properties() 在每次选中/拖动/改属性时都会调，不节流会把接口
      打成每秒几十次，而数字 5 秒内不会变。
   ④ 差异必须写出来：`已建 0 / 应建 320` 不加一句"差异 +320"，看到的人会以为
      库坏了，而真相是"参数已存、库位还没重建"。 */
let asrsLiveKey = '', asrsLiveAt = 0, asrsLiveTimer = 0;
function syncAsrsLive(node, rack) {
  const host = $('seAsrsLive');
  if (!host) return;
  const key = node && rack && rack.library ? node.id + '|' + rack.library : '';
  if (!key) { host.hidden = true; clearTimeout(asrsLiveTimer); asrsLiveTimer = 0; asrsLiveKey = ''; return; }
  host.hidden = false;
  const code = encodeURIComponent(rack.library);
  /* 两个跳转带 ?preview=1：刚建的库通常库位还没重建，两页会显示
     "已建 0 / 应建 N" 的横幅 —— 那比在这里再画一套格子诚实，
     也不用维护第二套渲染（2D 与 3D 各有一套，已经是两个真相了）。 */
  if ($('seAsrsGridLink')) $('seAsrsGridLink').href = '/app/wms-grid/?library=' + code + '&preview=1';
  if ($('seAsrs3dLink')) $('seAsrs3dLink').href = '/app/asrs-3d/?library=' + code + '&preview=1';
  if (key === asrsLiveKey && Date.now() - asrsLiveAt < 5000) return;
  asrsLiveKey = key; asrsLiveAt = Date.now();
  clearTimeout(asrsLiveTimer);
  const text = $('seAsrsLiveText');
  const tick = async () => {
    if (current()?.id !== node.id) return;
    try {
      const [summary, row] = await Promise.all([
        call('/api/v1/wms/asrs/grid/?library=' + code + '&summary=1'),
        call('/api/v1/wms/asrs/racks/' + rack.id + '/')
      ]);
      if (current()?.id !== node.id) return;
      const s = summary.stats || {};
      const built = Number(row.location_count || 0), need = Number(row.slot_count || 0);
      const diff = Number.isFinite(Number(row.diff)) ? Number(row.diff) : need - built;
      if (text) text.textContent = '实时：已建 ' + built + ' / 应建 ' + need + ' 格口'
        + (diff ? '（差异 ' + (diff > 0 ? '+' : '') + diff + '）' : '')
        + ' · 占用 ' + (s.used || 0) + ' · 锁定 ' + (s.locked || 0)
        + ' · 未建档 ' + (s.unregistered || 0)
        + (row.revision !== node.asrs_revision ? ' ｜ 库参数已更新，请点「载入立库参数」刷新' : '');
    } catch (e) {
      if (text) text.textContent = '实时数据读取失败（' + (e.message || '网络错误') + '）；10 秒后重试。画布中的参数不受影响。';
    }
    if (current()?.id === node.id) asrsLiveTimer = setTimeout(tick, 10000);
  };
  if (text) text.textContent = '正在读取这座库的实时占用…';
  tick();
}
function properties(){const n=current();asrsOptions(n);previewSlot();if(n&&inspector.hidden){
  inspectorOpenedBySelection=true;setInspector(true);
 }else if(!n){
  if(inspectorOpenedBySelection)setInspector(false);
  inspectorOpenedBySelection=false;inlinePanel?.hide();
 }
 $('seProperties').hidden=!n;$('seSelection').textContent=n?`${templates[n.kind].name} · 已选 ${selected.size} 项`:'选择或拖入一个元素';if(!n){controlPanel.select('');zonePanel.select();pointPanel.select(null);highlight();return;}controlPanel.selectId(n.binding?.kind==='device'?n.binding.id:null);zonePanel.select();pointPanel.select(n.binding?.kind==='machine'?n.binding.id:null);$('seProperties').querySelectorAll('input,select,button').forEach(e=>{if(!e.closest('#seMachinePointConfig,#seZoneConfig,#seAsrsConfig'))e.disabled=false;});hierarchyProperties(n);gisTools.properties(n);gisTools.select(n.id);$('seNodeName').value=n.name;['X','Y','Z'].forEach((k,i)=>$('se'+k).value=n.position[i]);$('seRotation').value=n.rotation;$('seColor').value=n.color;['X','Y','Z'].forEach((k,i)=>$('seScale'+k).value=(n.scale||[1,1,1])[i]);
  $('seParameters').classList.toggle('two',n.kind==='asrs');$('seParameters').innerHTML=Object.entries(templates[n.kind].params).filter(([key])=>!(n.kind==='model'&&key==='scale')).map(([key,[,min,max,step]])=>`<label>${esc(labels[key]||key)}${['bays','layers','scale','cols','rows','levels','depths'].includes(key)?'':'（米）'}<input autocomplete="off" data-se-param="${key}" type="number" min="${min}" max="${max}" step="${step}" value="${n.params[key]}"></label>`).join('');const rule=n.behaviors?.[0];$('seRuleKind').value=rule?.kind||'';$('seRuleField').value=rule?.property||'fault';$('seRuleOperator').value=rule?.operator||'gte';$('seRuleThreshold').value=rule?.threshold??1;$('seRuleColor').value=rule?.color||'#ef4444';$('sePositionMapping').hidden=n.binding?.kind!=='equipment';$('sePositionEnabled').checked=!!n.position_mapping?.enabled;$('sePositionSource').value=n.position_mapping?.source||'';['sePositionX','sePositionY','sePositionZ'].forEach((k,i)=>$(k).value=n.position_mapping?.offset?.[i]??0);$('seBindingKind').value=n.binding?.kind||'';$('seBindingSearch').value='';$('seSlots').hidden=n.kind!=='rack';if(fieldsNodeId!==n.id||fieldsBinding!==JSON.stringify(n.binding)){$('seAvailableFields').replaceChildren(new Option('选择数据属性',''));$('seFieldsStatus').textContent='关联对象后可读取数据属性。';}bindings();tree();highlight();refreshActualSize();if(!canWrite||locked(documentData,n))$('seProperties').querySelectorAll('input,select,button').forEach(e=>e.disabled=true);}
 function changed(before){syncConnections(documentData);if(JSON.stringify(before)===JSON.stringify(documentData))return;const parents=new Set(documentData.nodes.map(n=>n.parent_id));for(const n of documentData.nodes){if(!parents.has(n.id)||!n.scale)continue;const old=before.nodes.find(p=>p.id===n.id)?.scale||[1,1,1],axis=n.scale.findIndex((v,i)=>Math.abs(v-old[i])>1e-6);if(Math.max(...n.scale)-Math.min(...n.scale)>1e-6)n.scale=[1,1,1].map(()=>n.scale[Math.max(axis,0)]);}moveDescendants(documentData.nodes,before.nodes,selected);moveBasemaps(documentData,before,selected);if(documentData.gis){const alive=new Set(documentData.nodes.map(n=>n.id));documentData.gis.basemaps=documentData.gis.basemaps.filter(b=>!b.parent_id||alive.has(b.parent_id));}for(const n of documentData.nodes){const g=groups.get(n.id);if(g){g.position.fromArray(n.position);g.rotation.y=THREE.MathUtils.degToRad(n.rotation);g.scale.fromArray(n.scale||[1,1,1]);}}history.push(before);if(history.length>40)history.shift();redo=[];dirty=true;buttons();tree();clearTimeout(saveTimer);saveTimer=setTimeout(()=>save().catch(e=>say(e.message,true)),1400);say('有修改，正在等待自动保存…');}
 function buttons(){
  $('seReconfigure').hidden=!canWrite||!readLayout(documentData);
  connections.draw();
  $('seStartHint').hidden=!canWrite||!documentData||!!documentData.nodes.length||!!documentData.gis?.basemaps?.length||hasCompiledVersion;
  const hint=$('seEmptyVersionHint');if(hint)hint.hidden=!showEmptyVersionHint(documentData,hasCompiledVersion);$('seRename').disabled=!canWrite;$('seNew').disabled=!canWrite;$('seUndo').disabled=!canWrite||!history.length;$('seRedo').disabled=!canWrite||!redo.length;$('seCompile').disabled=!canWrite||!(documentData?.nodes.length||documentData?.gis?.basemaps.length);}
 async function save(){if(!canWrite||!documentData||!dirty)return;if(conflict)throw Error('画布存在版本冲突，请返回后重新打开');if(saving){await saving;if(dirty)return save();return;}
  const snapshot=clone(documentData),initial=!asset;
  saving=(async()=>{try{const data=await call(initial?api+'/editor/drafts/':api+'/assets/'+asset+'/editor/',initial?'POST':'PUT',initial?{document:snapshot}:{revision,document:snapshot});asset=data.asset_id;revision=data.revision;if(initial){onSaved?.(data);projects().catch(e=>say(e.message,true));}dirty=JSON.stringify(snapshot)!==JSON.stringify(documentData);if(logicUi)logicUi.refreshExport();say(dirty?'正在保存后续修改…':'已保存 · 草稿 '+revision);}catch(e){if(e.message.includes('修改'))conflict=true;throw e;}finally{saving=null;}})();await saving;if(dirty&&!closed&&!conflict){clearTimeout(saveTimer);saveTimer=setTimeout(()=>save().catch(e=>say(e.message,true)),700);}}
 async function redraw(shouldFit=false,appendIds=null,appendImages=null){if(!documentData)return;const request=++previewSequence,snapshot=clone(documentData);try{const data=await call(api+'/editor/preview/','POST',{asset_id:asset,document:snapshot});if(request!==previewSequence||closed||disposed)return;const next=new THREE.Group(),nextGroups=new Map(),geometryCache=new Map();
  for(const n of data.nodes){const materialCache=new Map(),group=new THREE.Group();group.name=n.name;group.userData.editorId=n.id;group.userData.canvas_id=n.id;group.position.fromArray(n.position);group.rotation.y=THREE.MathUtils.degToRad(n.rotation);group.scale.fromArray(n.scale||[1,1,1]);
   if(n.kind==='model'){if(!loaded.has(n.model_version_id))loaded.set(n.model_version_id,new GLTFLoader().loadAsync(api+'/versions/'+n.model_version_id+'/render/').catch(e=>{loaded.delete(n.model_version_id);throw e;}));const gltf=await loaded.get(n.model_version_id);if(request!==previewSequence||closed){disposeGroup(next);return;}const visual=gltf.scene.clone(true);visual.traverse(o=>{if(o.geometry)o.geometry=o.geometry.clone();if(o.material)o.material=Array.isArray(o.material)?o.material.map(m=>m.clone()):o.material.clone();});visual.scale.setScalar(n.params.scale);if(n.source_z_up)visual.rotation.x=-Math.PI/2;group.add(visual);}
   for(const p of n.parts){const key=p.shape+JSON.stringify(p.shape==='mesh'?[p.vertices,p.faces]:p.size);if(!geometryCache.has(key)){const g=p.shape==='mesh'?new THREE.BufferGeometry():p.shape==='box'?new THREE.BoxGeometry(...p.size):new THREE.CylinderGeometry(p.size[0],p.size[0],p.size[1],12);if(p.shape==='cylinder')g.rotateX(Math.PI/2);if(p.shape==='mesh'){g.setAttribute('position',new THREE.Float32BufferAttribute(p.vertices.flat(),3));g.setIndex(p.faces.flat());g.computeVertexNormals();}geometryCache.set(key,g);}if(!materialCache.has(p.color))materialCache.set(p.color,new THREE.MeshStandardMaterial({color:p.color,roughness:.65,metalness:.15}));const mesh=new THREE.Mesh(geometryCache.get(key),materialCache.get(p.color));mesh.position.fromArray(p.position);group.add(mesh);}
   if(n.kind==='asrs'){const rack=asrsRacks.find(r=>r.id===n.asrs_rack_id),depths=rack?.depths||1,p=n.params,total=p.cols*p.rows*p.levels*depths;if(Number.isSafeInteger(total)&&total>0&&total<=20000){const spec={cols:p.cols,rows:p.rows,levels:p.levels,depths},layers=[],missing=new Set((n.excluded_slots||[]).map(q=>q.join(',')));for(let layer=1;layer<=p.levels;layer++){const cells=[];for(let row=1;row<=p.rows;row++)for(let col=1;col<=p.cols;col++)for(let depth=1;depth<=depths;depth++)cells.push({row,col,depth,state:missing.has([row,col,layer,depth].join(','))?'absent':'free'});layers.push({layer,cells});}const preview=makeRackSlots(n,spec,{library:spec,layers});if(preview){preview.name='示意货格';group.add(preview);}}}
   next.add(group);nextGroups.set(n.id,group);
  }
  await gisTools.metadata();next.add(await editorBasemaps(documentData,gisTools.resources()));if(request!==previewSequence||closed){disposeGroup(next);return;}if(appendIds){const oldBox=new THREE.Box3(),newBox=new THREE.Box3();for(const [id,g]of nextGroups)(appendIds.has(id)?newBox:oldBox).union(new THREE.Box3().setFromObject(g));if(!oldBox.isEmpty()&&!newBox.isEmpty()){const dx=oldBox.max.x+Math.max(2,(oldBox.max.x-oldBox.min.x)*.05)-newBox.min.x;for(const n of documentData.nodes)if(appendIds.has(n.id)){n.position[0]=Number((n.position[0]+dx).toFixed(4));nextGroups.get(n.id).position.x=n.position[0];}for(const b of documentData.gis?.basemaps||[])if(appendImages?.has(b.id)){b.transform[4]+=dx;next.traverse(o=>{if(o.userData.map_image_id===b.id)o.position.x+=dx;});}}}if(modelRoot){gizmo?.detach();scene.remove(modelRoot);disposeGroup(modelRoot);}modelRoot=next;groups=nextGroups;scene.add(next);previewSlot();tree();buttons();highlight();refreshActualSize();await gisTools.refresh(shouldFit);if(shouldFit)fit();else render();return true;
 }catch(e){if(request===previewSequence&&!closed)say(e.message,true);}}
 /* ---------- 缺陷 4：点组件要落在**当前视野中心**的地面上 ----------
    实测（2026-10-29 走查）：在一个车间里点基础组件，元素数 +1、画面上什么都没变。
    因为旧兜底是 `[nodes.length%4*3, y, floor(nodes.length/4)*3]`：按元素个数排成
    4 列方阵，起点在**世界原点 (0,0,0)**，而原点在这类场景里永远在厂区外壳内部
    （外壳不透明）。用户看到的就是"点了没反应"。
    现在的落点：视口中心那条射线打到地面（y = 当前层级标高）上的点；
    2D 平面模式优先用地图坐标系（gisTools.center），射线落空则退回相机 target ——
    两条退路都保证"落在当前视野里"，永远不会再回到原点。 */
 function viewCenterGround(y){
  const rect=$('seViewport').getBoundingClientRect();
  if(!rect.width||!rect.height)return null;
  return ground({clientX:rect.left+rect.width/2,clientY:rect.top+rect.height/2},y);
 }
 function insertPoint(){
  const y=levelHeight();
  if(mode==='2d'){const p=gisTools.center();if(p)return[p[0],y,p[1]];}
  const hit=viewCenterGround(y);
  if(hit&&Number.isFinite(hit.x)&&Number.isFinite(hit.z))return[Number(hit.x.toFixed(3)),y,Number(hit.z.toFixed(3))];
  return[Number(target.x.toFixed(3)),y,Number(target.z.toFixed(3))];
 }
 function add(kind,position,extra={}){if(!canWrite)return;if(gisTools.activeLayer()?.locked){say('当前图层已锁定，请先解锁或选择其他图层',true);return;}const before=clone(documentData),spec=templates[kind],node={id:uuid(),kind,name:spec.name,position:position||insertPoint(),rotation:0,parent_id:focusId,layer_id:documentData.gis?gisTools.activeLayer()?.id:null,navigation:{role:({asrs:'storage_zone',building:'building',rack:'rack',location:'location',device:'device',cnc:'device',bag_machine:'device',laminator:'device',stacker:'device',forklift:'device'})[kind]||''},color:spec.color,params:Object.fromEntries(Object.entries(spec.params).map(([k,v])=>[k,v[0]])),binding:null,...extra};if(documentData.nodes.length>=256){say('一个画布最多256个元素',true);return;}documentData.nodes.push(node);selected=new Set([node.id]);changed(before);properties();if(canWrite&&inlinePanel)inlinePanel.show();redraw(!position&&before.nodes.length===0);if(kind==='model'&&mode==='2d')say('二维显示模型占地与预览；切换 2.5D 或 3D 查看模型细节。');}
 function levelHeight(){
  const level=documentData.nodes.find(n=>n.id===focusId);
  if(!level)return 0;
  return level.position[1]+(level.kind==='floor'?level.params.height*(level.scale?.[1]||1):0);
 }
 function ground(event,y=levelHeight()){if(mode==='2d'){const p=gisTools.coordinate(event);if(p)return new THREE.Vector3(p[0],y,p[1]);}const rect=$('seViewport').getBoundingClientRect();ray.setFromCamera(new THREE.Vector2((event.clientX-rect.left)/rect.width*2-1,-(event.clientY-rect.top)/rect.height*2+1),camera);return ray.ray.intersectPlane(new THREE.Plane(new THREE.Vector3(0,1,0),-y),new THREE.Vector3());}
 function themeColor(){const c=document.createElement('canvas');c.width=c.height=1;const ctx=c.getContext('2d',{willReadFrequently:true});ctx.fillStyle=getComputedStyle(dialog).backgroundColor;ctx.fillRect(0,0,1,1);const [r,g,b]=ctx.getImageData(0,0,1,1).data;return new THREE.Color(`rgb(${r},${g},${b})`);}
 function updateEditorTheme(){if(!scene)return;scene.background=themeColor();const old=scene.getObjectByName('editor-grid');if(old){scene.remove(old);disposeGroup(old);}const grid=new THREE.GridHelper(200,100,themeColor().lerp(new THREE.Color('#8595ab'),.20),themeColor().lerp(new THREE.Color('#8595ab'),.07));grid.name='editor-grid';grid.position.y=-.3;grid.material.transparent=true;grid.material.opacity=.46;grid.material.depthWrite=false;scene.add(grid);render();}
 const themeObserver=new MutationObserver(()=>requestAnimationFrame(updateEditorTheme));themeObserver.observe(document.documentElement,{attributes:true,attributeFilter:['class','data-theme','style']});
 function configureTool(){if(!gizmo)return;gizmo.enabled=canWrite&&toolMode!=='select';gizmo.setMode(toolMode==='select'?'translate':toolMode);gizmo.showX=toolMode!=='rotate';gizmo.showY=toolMode==='rotate'||toolMode==='scale';gizmo.showZ=toolMode!=='rotate';gizmo.setTranslationSnap($('seSnap').checked?.25:null);gizmo.setRotationSnap($('seSnap').checked?Math.PI/12:null);gizmo.setScaleSnap(null);root.querySelectorAll('[data-se-tool]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.seTool===toolMode)));}
 function initGizmo(){gizmo=new TransformControls(camera,renderer.domElement);gizmo.setSize(.85);scene.add(gizmo);configureTool();gizmo.addEventListener('change',()=>{render();});gizmo.addEventListener('mouseDown',()=>{clearTimeout(saveTimer);transformBefore=clone(documentData);pointer=null;});gizmo.addEventListener('objectChange',()=>{const n=current(),g=gizmo.object;if(!n||!g)return;if(toolMode==='translate')g.position.y=n.position[1];g.position.clampScalar(-10000,10000);g.scale.clampScalar(.01,100);n.position=g.position.toArray().map(v=>Number(v.toFixed(4)));n.rotation=Number(THREE.MathUtils.radToDeg(g.rotation.y).toFixed(3));n.scale=g.scale.toArray().map(v=>Number(v.toFixed(4)));['X','Y','Z'].forEach((k,i)=>{$('se'+k).value=n.position[i];$('seScale'+k).value=n.scale[i];});$('seRotation').value=n.rotation;render();});gizmo.addEventListener('mouseUp',()=>{if(transformBefore){changed(transformBefore);transformBefore=null;properties();redraw();}});}
 /* B2：双击元素改为弹出画布内就地浮层（高频5项），不再只把焦点丢到右侧名称框。
    完整属性仍在右侧面板，浮层「详细配置」按钮可展开（Less is better：高频就地、低频展开）。 */
 function editObject(id){if(!id||!documentData.nodes.some(n=>n.id===id))return;selected=new Set([id]);properties();if(canWrite&&inlinePanel)inlinePanel.show();else if(canWrite){setInspector(true);$('seNodeName').focus();$('seNodeName').select();}}
 function init(){if(renderer){scene.background=themeColor();return;}scene=new THREE.Scene();scene.background=themeColor();renderer=new THREE.WebGLRenderer({antialias:true});renderer.setPixelRatio(Math.min(devicePixelRatio,2));$('seViewport').append(renderer.domElement);scene.add(new THREE.HemisphereLight(0xffffff,0x70849b,2));const light=new THREE.DirectionalLight(0xffffff,2.6);light.position.set(10,30,15);scene.add(light);updateEditorTheme();resize=new ResizeObserver(cameraView);resize.observe($('seViewport'));
  cameraView();initGizmo();if(window.sceneDropPreview)dropPreview=window.sceneDropPreview(THREE,{scene,ground,render,snap:()=>$('seSnap').checked});const view=$('seViewport');let rightDragged=false;view.oncontextmenu=e=>{e.preventDefault();if(rightDragged||!canWrite)return;ground(e);const hit=(modelRoot?ray.intersectObject(modelRoot,true):[]).find(h=>{let owner=null;for(let o=h.object;o;o=o.parent){if(!o.visible)return false;if(o.userData.editorId)owner=o;}return !!owner;});let o=hit?.object;while(o&&!o.userData.editorId)o=o.parent;if(o)editObject(o.userData.editorId);};view.ondragover=e=>{e.preventDefault();if(!canWrite||!dropPreview)return;const kind=dragKind||e.dataTransfer.getData('text/plain')||'',m=kind.startsWith('model:')?libraryItems.find(x=>x.id===Number(kind.slice(6))):null,spec=templates[kind];const size=spec?[spec.params.width?.[0]||1,spec.params.height?.[0]||1,spec.params.depth?.[0]||1]:(m?[1,1,1]:null);if(!size)return;const neighbors=documentData.nodes.filter(n=>groups.get(n.id)?.visible).map(n=>[n.position[0],n.position[2]]);dragPoint=dropPreview.show(e,size,neighbors);};view.ondragleave=e=>{if(!view.contains(e.relatedTarget)){dragPoint=null;dropPreview?.hide();}};
  dialog.ondragend=()=>{dragPoint=null;dragKind='';dropPreview?.hide();delete body.dataset.placing;};
  view.ondrop=e=>{e.preventDefault();if(dropPreview)dropPreview.hide();const landed=dragPoint;dragPoint=null;dragKind='';if(e.dataTransfer.files.length){gisTools.upload(e.dataTransfer.files[0]);return;}const kind=e.dataTransfer.getData('text/plain');if(kind.startsWith('model:')){const m=libraryItems.find(m=>m.id===Number(kind.slice(6))),p=landed||[ground(e)?.x,ground(e)?.y,ground(e)?.z];if(m&&p&&p.every(Number.isFinite))add('model',p,{model_version_id:m.id,name:m.name,params:{scale:m.default_scale||1}});return;}if(templates[kind]&&kind!=='model'){const p=landed||(()=>{const q=ground(e);return q&&[q.x,q.y,q.z];})();if(p&&p.every(Number.isFinite)){
    add(kind,p);
    if(inspectorOpenedBySelection&&e.clientX>=inspector.getBoundingClientRect().left)setInspector(false);
   }}};
  view.onpointerdown=e=>{if(e.target!==renderer.domElement||gizmo?.dragging||gizmo?.axis&&gizmo.enabled)return;view.focus({preventScroll:true});const p=ground(e);if(!p)return;if(e.button===2){rightDragged=false;pointer={orbit:true,x:e.clientX,y:e.clientY,startX:e.clientX,startY:e.clientY};view.setPointerCapture(e.pointerId);return;}const hits=modelRoot?ray.intersectObject(modelRoot,true):[],slot=hits.find(h=>h.object.userData.asrsSlots&&Number.isInteger(h.instanceId));if(slot&&$('seSlotEditor').childElementCount&&current()?.id===slot.object.parent?.userData.editorId){const c=slot.object.userData.asrsSlots[slot.instanceId];selectDamageSlot([c.row,c.col,c.layer,c.depth]);$('seSlotPicked').textContent=`${c.row}排 ${c.col}列 ${c.layer}层 ${c.depth}深 · ${c.state==='absent'?'不存在':'存在'}`;$('seSlotToggle').disabled=!canWrite;return;}const hit=hits.find(h=>{let owner=null;for(let o=h.object;o;o=o.parent){if(!o.visible)return false;if(o.userData.editorId)owner=o;}return !!owner;});let object=hit?.object;while(object&&!object.userData.editorId)object=object.parent;
   if(object){const id=object.userData.editorId;if(e.shiftKey){if(selected.has(id))selected.delete(id);else selected.add(id);}else if(!selected.has(id))selected=new Set([id]);properties();if(canWrite&&editableSelection()&&selected.size&&toolMode==='translate')pointer={p,before:clone(documentData),positions:new Map(documentData.nodes.filter(n=>selected.has(n.id)).map(n=>[n.id,[...n.position]])),x:e.clientX,y:e.clientY};}
   else{selected.clear();properties();if(inlinePanel)inlinePanel.hide();pointer={pan:true,p};}view.setPointerCapture(e.pointerId);
  };
  view.onpointermove=e=>{if(!pointer||gizmo?.dragging)return;if(pointer.orbit){if(Math.hypot(e.clientX-pointer.startX,e.clientY-pointer.startY)>4)rightDragged=true;if(mode==='3d'){angle-=(e.clientX-pointer.x)*.008;pitch=Math.max(.08,Math.min(1.5,pitch+(e.clientY-pointer.y)*.008));pointer.x=e.clientX;pointer.y=e.clientY;cameraView();}return;}const p=ground(e);if(!p)return;if(pointer.pan){target.add(pointer.p.clone().sub(p));cameraView();return;}const delta=p.clone().sub(pointer.p),snap=$('seSnap').checked?.25:0;for(const n of documentData.nodes){const start=pointer.positions.get(n.id);if(!start)continue;n.position=[start[0]+delta.x,start[1],start[2]+delta.z];if(snap){n.position[0]=Math.round(n.position[0]/snap)*snap;n.position[2]=Math.round(n.position[2]/snap)*snap;}groups.get(n.id)?.position.fromArray(n.position);}highlight();};
  view.ondblclick=e=>{
   if(e.target!==renderer.domElement)return;
   const n=current();if(!n)return;
   if(documentData.nodes.some(child=>child.parent_id===n.id))enterLevel(n.id);
   else editObject(n.id);
  };view.onpointerup=()=>{if(gizmo?.dragging)return;if(pointer?.before){changed(pointer.before);properties();}pointer=null;};view.onpointercancel=()=>{if(pointer?.before){documentData=pointer.before;redraw();}pointer=null;};view.onwheel=e=>{e.preventDefault();span=Math.max(2,Math.min(3000,span*Math.exp(e.deltaY*.001)));cameraView();};
 }
 /* 打开画布前先清场（2026-11-12 修「第一次打开闪一下旧画面」）
   ----------------------------------------------------------------------------
   失败形态：点「画布建模」，先看到**上一次打开的那张画布**，然后才变成新画面。
   根因不是渲染慢，是顺序错了 —— `open()` 原来第一件事就是 `dialog.hidden=false`，
   而 `renderer` / `scene` 是模块级单例、上一次关闭时并不销毁：`modelRoot` 还挂在
   scene 里，canvas 的最后一张帧也还在。于是对话框一显示就露出旧内容，等
   `redraw()` 的预览接口回来（它是异步的）才被移除替换。

   为什么不是"打开时等一下再显示"：那会让点击后没有任何反馈。
   正确的顺序是**先清、再显示**：屏幕上从第一帧起就是空的，随后一次性长出新内容。

   为什么必须 `previewSequence++`：上一次打开若还有在途的 redraw，它回来时会把
   上一场的模型 add 回来（它只校验 `request!==previewSequence`）。清场而不作废它，
   等于把旧画面又请回来一次 —— 而且这次没有任何东西会再清它。
   ---------------------------------------------------------------------------- */
function resetViewport(){
  selected.clear();
  previewSequence++;
  gizmo?.detach();
  /* 先摘选中框再销毁模型：outline 是选中对象的子节点，
     反过来会让 removeOutline() 去操作已经被 dispose 的材质。 */
  removeOutline();
  if(modelRoot&&scene){scene.remove(modelRoot);disposeGroup(modelRoot);}
  modelRoot=null;
  groups=new Map();
  if(renderer){renderer.clear();render();}
}
async function open(){if(disposed)return;connections.close();{const g=$('seGenGuide');if(g){clearTimeout(guideTimer);g.hidden=true;g.classList.remove('is-on');}}closed=false;focusId=null;$('seName').hidden=true;$('seProject').hidden=false;resetViewport();dialog.hidden=false;say('正在载入画布…');const workerStart=canWrite?call(api+'/editor/worker/ensure/','POST',{}).then(()=>null,e=>e):null;try{templates||(await(async()=>{const data=await call(api+'/editor/templates/');templates=data.templates;labels=data.labels;})());asset=getAsset()||null;revision=0;hasCompiledVersion=false;{const hint=$('seEmptyVersionHint');if(hint)hint.hidden=true;}history=[];redo=[];dirty=false;conflict=false;selected.clear();documentData={schema:1,name:'新建场景',nodes:[]};if(asset){const data=await call(api+'/assets/'+asset+'/editor/');documentData=data.document;if(logicUi)logicUi.refreshExport();revision=data.revision;hasCompiledVersion=!!data.compiled_version_id;if(data.forked){asset=null;hasCompiledVersion=false;dirty=true;}}
  $('seName').value=documentData.name;palette();restoreGroups();initResizers();await libraries();await projects();init();properties();buttons();await redraw(true);await setView(mode);say(dirty?'已将原模型作为基础，新画布会另存为场景资产。':'点击左侧立库即可加入场景，或新建工厂。');if(workerStart){const error=await workerStart;if(error&&!closed)say(error.message,true);}if(!canWrite)dialog.querySelectorAll('input,select,#sePalette button,#seInsertModel,#seSave,#seCompile,#seSaveTemplate,#seTemplateLibrary button').forEach(e=>e.disabled=true);
 }catch(e){say(e.message,true);}}
 $('openSceneEditor').onclick=open;$('seClose').onclick=()=>tool('publish');$('seAdvanced').onclick=()=>{if(selected.size>1){say('请先单选需要配置的设备或库位；多选可移动和对齐');return;}if(!current()){$('seTree').focus();say('请先在画布或场景元素中选择需要配置的组件');return;}const details=$('seBindingKind').closest('details');details.open=true;details.scrollIntoView({block:'nearest'});$('seBindingKind').focus({preventScroll:true});};$('seVersionComponent').onclick=()=>tool('profile');$('seImport').onclick=()=>tool('import');
 async function tool(kind){try{await save();await onTool(kind);}catch(e){say(e.message,true);}}
 async function projects(){const data=await call(api+'/editor/projects/');$('seProject').innerHTML='<option value="">新建场景</option>'+data.items.map(a=>`<option value="${a.id}">${esc(a.name)}${a.is_staging?' · 草稿':''}</option>`).join('');$('seProject').value=asset||'';$('seDeleteProject').disabled=!asset||!canWrite;}
 $('seProject').onchange=async()=>{const id=$('seProject').value;if(id==='__delete__'){$('seProject').value=asset||'';$('seDeleteProject').click();return;}try{await save();await onProject(id);await open();}catch(e){$('seProject').value=asset||'';say(e.message,true);}};
 let warehouseOnly=false,editingPlan=null;
 function setPlan(plan){
  editingPlan=plan;
  const dlg=$('seFactoryDialog');
  dlg.querySelector('.se-model-kind').hidden=!!plan;
  $('seFactoryBlank').hidden=!!plan;
  $('seLayoutNotice').hidden=!plan;
  $('seIndustry').disabled=!!plan&&plan.plant?.devices>0;
  $('seFactoryRack').disabled=!!plan?.rack;
  $('seFactoryCreate').textContent=plan?'应用调整':'生成场景';
  dlg.setAttribute('aria-label',plan?'调整模型':'新建场景');
 }
 function roomNames(){
  return Array.from($('seRoomNumbers').querySelectorAll('input[type=text]'),el=>el.value.trim());
 }
 function roomCounts(){return Array.from($('seRoomNumbers').querySelectorAll('input[type=number]'),el=>el.valueAsNumber);}
 function plantSummary(){
  const counts=roomCounts();
  $('seFactorySummary').textContent=counts.length+' 个车间 · '+counts.reduce((a,b)=>a+(b||0),0)+' 台设备 · 按车间自动排布';
 }
 function roomFields(reset=false){
  const count=$('seWorkshopCount').valueAsNumber,box=$('seRoomNumbers');
  const previous=reset?[]:roomCounts(),names=roomNames();
  box.replaceChildren();
  if(Number.isInteger(count)&&count>=1&&count<=48){
   $('seBuildingCount').value=Math.max(Math.ceil(count/6),Math.min(count,Number($('seBuildingCount').value)));
   for(let i=0;i<count;i++){
    const input=$('seDeviceCount').cloneNode(false);
    const name=document.createElement('input');
    name.type='text';name.autocomplete='off';name.maxLength=128;name.id='seRoomName'+i;
    name.setAttribute('aria-label','车间 '+(i+1)+' 名称');name.value=names[i]??editingPlan?.rooms[i]?.name??'车间'+(i+1);
    input.id='seRoomCount'+i;input.autocomplete='off';input.setAttribute('aria-label','车间 '+(i+1)+' 设备数');
    input.value=previous[i]??$('seDeviceCount').value;box.append(name,input);
   }
  }
  plantSummary();
 }
 $('seDeviceCount').oninput=()=>roomFields(true);
 $('seWorkshopCount').oninput=()=>roomFields();
 $('seRoomNumbers').oninput=plantSummary;
 function dockSummary(){
  const r=asrsRacks.find(r=>r.id===Number($('seFactoryRack').value));
  $('seDockFields').hidden=!r;
  $('seRackSummary').textContent=r?[r.cols+' 列',r.rows+' 排',r.levels+' 层',r.depths+' 深'].join(' · '):'';
 }
 function modelKind(warehouse){
  warehouseOnly=warehouse;
  const picker=$('seFactoryRack'),previous=picker.value;
  picker.replaceChildren(new Option(warehouse?'请选择已有立库':'不配套立库',''));
  for(const rack of asrsRacks)picker.add(new Option(rack.name,rack.id));
  picker.value=previous||(warehouse&&asrsRacks[0]?.id)||'';
  $('sePlantFields').hidden=$('seExistingSource').hidden=warehouse;
  $('seFactoryError').textContent=warehouse&&!asrsRacks.length?'请先在左侧「智能立库」新建立库。':'';
  $('seExistingSource').hidden=warehouse||!!editingPlan;
  $('seLayoutTitle').textContent=editingPlan?'调整当前模型':'新建场景';
  for(const b of root.querySelectorAll('[data-model]'))b.setAttribute('aria-pressed',String((b.dataset.model==='warehouse')===warehouse));
  dockSummary();
 }
 for(const b of root.querySelectorAll('[data-model]'))b.onclick=()=>modelKind(b.dataset.model==='warehouse');
 $('seFactoryRack').onchange=dockSummary;
 $('seNew').onclick=()=>{if(!canWrite)return;
  $('seFactoryDialog').classList.remove('rack-only');$('seWarehouseSetup').hidden=true;
  if(editingPlan){
   for(const id of ['seFactoryName','seWorkshopCount','seDeviceCount','seBuildingCount','seFloorCount','seFloorHeight','seInlets','seOutlets','seBeltLength'])$(id).value=$(id).defaultValue;
   $('seRoomNumbers').replaceChildren();$('seIndustry').value='general';$('seFactoryRack').value='';
   $('seForklift').checked=true;$('seDockSide').value='1';$('seConfigureSlots').checked=false;
  }
  setPlan(null);roomFields();modelKind(false);loadRackTypeChoices();$('seFactoryDialog').showModal();};
 $('seReconfigure').onclick=()=>{
  const plan=readLayout(documentData);
  if(!canWrite||!plan)return;
  if(plan.rack&&!asrsRacks.some(r=>r.id===plan.rack.asrs_rack_id))return say('请重新载入立库参数。',true);
  setPlan(plan);
  const plant=plan.plant,dock=plan.dock;
  $('seFactoryDialog').classList.remove('rack-only');$('seWarehouseSetup').hidden=true;
  if(plant){
   $('seFactoryName').value=plant.name;$('seIndustry').value=plant.industry;
   $('seWorkshopCount').value=plant.workshops;$('seDeviceCount').value=plant.counts[0];
   $('seFloorCount').value=plant.floors;$('seFloorHeight').value=plant.floorHeight;
   $('seRoomNumbers').replaceChildren();roomFields();$('seBuildingCount').value=plant.buildings;
   plant.counts.forEach((v,i)=>$('seRoomCount'+i).value=v);
   $('seRoomNumbers').closest('details').open=new Set(plant.counts).size>1;
   plantSummary();
  }
  modelKind(!plant);
  $('seFactoryRack').value=plan.rack?.asrs_rack_id||'';
  $('seInlets').value=dock?.inlets??1;$('seOutlets').value=dock?.outlets??1;
  $('seBeltLength').value=dock?.length??5;$('seDockSide').value=dock?.side??1;
  $('seForklift').checked=dock?.forklift??true;$('seConfigureSlots').checked=false;
  dockSummary();$('seFactoryDialog').showModal();
 };
 async function applyPlan(generated,rack){
  const before=clone(documentData),plan=editingPlan;
  if(documentData.nodes.some(n=>locked(documentData,n))||documentData.gis?.basemaps.some(b=>locked(documentData,b)))
   throw Error('画布包含锁定图层，请先解锁再调整。');
  const base=plan.plant?factoryScene(plan.plant,templates,uuid):{schema:1,name:before.name,nodes:[]};
  if(plan.rack&&plan.dock.inlets+plan.dock.outlets)addWarehouseWing(base,rack,plan.rack.params,templates,uuid,plan.dock);
  if(!base.nodes.length)throw Error('当前立库没有出入口，请先配置立库模型。');
  const {result,removed,added,lost}=reconcileLayout(before,base,generated);
  if(removed.length){
   const list=removed.slice(0,5).map(n=>n.name).join('、');
   const bound=removed.filter(n=>n.binding).length;
   if(!window.confirm('将从画布移除 '+list+(removed.length>5?' 等':'')+'，共 '+removed.length+' 个组件，涉及 '+bound+' 个绑定和 '+lost+' 条工序连线。实际设备和库位不变。继续吗？'))return false;
  }
  await save();
  const priorFocus=focusId,priorSelection=selected;
  selected=new Set();documentData=result;
  if(!result.nodes.some(n=>n.id===focusId))focusId=result.nodes.find(n=>n.navigation?.role==='site').id;
  moveBasemaps(result,before,new Set(result.nodes.map(n=>n.id)));
  if(!await redraw(false)){
   documentData=before;selected=priorSelection;focusId=priorFocus;
   throw Error('模型预览失败，未应用本次调整。请检查尺寸、数量及关联数据。');
  }
  changed(before);$('seName').value=result.name;properties();
  $('seFactoryDialog').close();
  try{await save();await projects();showGuide('已调整当前模型 · 新增 '+added.length+' 个组件 · 移除 '+removed.length+' 个组件');}
  catch(e){say('调整尚未确认保存，请检查草稿状态。'+e.message,true);}
  return true;
 }
 /* 「新建立库」快捷入口（2026-11-12）：一条路径直达参数表单。
    为什么不是"再做一个新建对话框"：新建立库的字段与「新建场景 → 仓库」里那一组
    是同一组，再做一份就是第二套字段与第二套校验。这里只负责**把已有面板打开并
    置前**：切到仓库场景类型 → 展开 details → 聚焦第一个输入框。
    判据（可重放）：点一次工具栏「新建立库」后，`#seWarehouseSetup` 可见、
    `#seNewRackDetails.open` 为 true、焦点在 `#seNewRackName`。 */
 $('seNewRackQuick').onclick=()=>{if(!canWrite){say('当前账号没有编辑权限',true);return;}$('seFactoryError').textContent='';$('seNewRackError').textContent='';loadRackTypeChoices();$('seFactoryDialog').classList.add('rack-only');$('seFactoryDialog').querySelector('h3').textContent='新建立库';$('seWarehouseSetup').hidden=false;$('seNewRackDetails').open=true;$('seFactoryDialog').showModal();requestAnimationFrame(()=>$('seNewRackName').focus());};
 $('seFactoryCancel').onclick=()=>$('seFactoryDialog').close();
 $('seRackSetup').onclick=()=>{$('seFactoryDialog').close();$('seRackFrame').src='/app/asrs-3d/';$('seRackDialog').showModal();};$('seRackClose').onclick=()=>$('seRackDialog').close();$('seRackDialog').addEventListener('close',()=>{$('seRackFrame').removeAttribute('src');$('seFactoryDialog').showModal();});
 /* ---------- 缺陷 3：新建场景后必须"看得见东西"，并且说清下一步 ----------
    实测（2026-10-29 走查）：用「新建场景」生成 11 个元素（厂区 / 楼栋 / 楼层 /
    2 车间 / 6 设备）之后，画布上只有一块 56×48 米的楼板；__seDebug 读数：
    **屏上可见元素只有 2 个**（site 厂区板 + building 1号楼），车间与设备 0 个 ——
    全在壳里面。用户看到的是"生成完了一片空白"，而右下角那行灰字没人读。
    三处一起改：
     ① 生成后**直接进入第一个车间内部**（不再停在厂区外壳上），进去后 fit
        只框当前层可见的子元素 —— 一眼就能看见设备轮廓；
     ② 画布中上部压一条可关闭的引导条，写明生成了什么、下一步双击什么；
     ③ 3 秒自动淡出（也能点 × 立刻关），不长期挡画布。
    撤销：生成前的快照进 history，Ctrl+Z 能退回空画布（否则点错了只能删画布重来）。 */
 let guideTimer=0;
 function showGuide(text,ms=3000){
  const el=$('seGenGuide');if(!el)return;
  el.innerHTML=`<span>${esc(text)}</span><button type="button" class="se-guide-close" aria-label="关闭引导条" title="关闭">×</button>`;
  el.hidden=false;el.classList.remove('is-on');
  requestAnimationFrame(()=>el.classList.add('is-on'));
  clearTimeout(guideTimer);
  const hide=()=>{clearTimeout(guideTimer);el.classList.remove('is-on');setTimeout(()=>{el.hidden=true;},260);};
  el.querySelector('.se-guide-close').onclick=hide;
  guideTimer=setTimeout(hide,ms);
 }
 async function newScene(document,overview=false){await save();await onProject('');await open();if(document){const before=clone(documentData);documentData=document;const site=document.nodes.find(n=>n.navigation?.role==='site');focusId=site?.id||null;$('seName').value=document.name;dirty=true;await redraw(true);
  history.push(before);if(history.length>40)history.shift();redo=[];buttons();
  const count=role=>document.nodes.filter(n=>n.navigation?.role===role).length,devices=count('device')+count('rack'),firstRoom=document.nodes.find(n=>n.navigation?.role==='workshop');
  if(overview)fit();else if(firstRoom)enterLevel(firstRoom.id);else fit();properties();await save();await projects();
  showGuide(!count('building')?'已生成立库和出入口。选中立库可查看库位配置。':`已生成 ${count('building')} 栋楼 / ${count('workshop')} 个车间 / ${devices} 台设备。双击楼栋可进入内部编辑${overview?'' : `（已先带你看「${firstRoom?.name||''}」）`}`);
  say('已生成场景草稿。选中设备可关联数据。');}$('seFactoryDialog').close();}
 $('seFactoryBlank').onclick=()=>newScene(null).catch(e=>$('seFactoryError').textContent=e.message);
 $('seNewRackCreate').onclick=async()=>{const btn=$('seNewRackCreate'),error=$('seNewRackError'),name=$('seNewRackName').value.trim(),code=$('seNewRackCode').value.trim(),zone=$('seNewRackZone').value.trim();if(!name||!code||!zone){error.textContent='请填写立库名称、编码和库位编码前缀';return;}if(!$('seNewRackKind').value){error.textContent='请选择立库类型';return;}if(gisTools.activeLayer()?.locked||documentData.nodes.length>=256){error.textContent='请解锁当前图层或检查场景容量。';return;}
  btn.disabled=true;let rack;try{const payload={name,library:code,zone,short:zone,type_code:$('seNewRackKind').value,cols:Number($('seNewRackCols').value),rows:Number($('seNewRackRows').value),levels:Number($('seNewRackLevels').value),depths:Number($('seNewRackDepths').value),aisles:Number($('seNewRackAisles').value),w:Number($('seNewRackW').value),d:Number($('seNewRackD').value),h:Number($('seNewRackH').value),rack_depth_mm:Number($('seNewRackDepthMm').value),aisle_width_mm:Number($('seNewRackAisleWidthMm').value)};
  /* 标称货位数可以不填。**不填就不传**，不要传 0 —— 0 会被下游读成
     "这座库一个货位都没有"，而 null 的语义是"清单口径未知"（见 AsrsRackConfig 注释）。 */
  const nameplate=Number($('seNewRackNameplate').value);if(Number.isFinite(nameplate)&&nameplate>0)payload.slots_nameplate=nameplate;
  rackParams(payload);rack=await call('/api/v1/wms/asrs/racks/','POST',payload);asrsRacks.push(rack);renderRackList();await insertRack(rack);$('seFactoryDialog').close();
  for(const field of ['seNewRackCode','seNewRackName','seNewRackZone'])$(field).value='';}catch(e){const message=rack?'立库参数已创建，但画布未完成：'+e.message+'；可在画布中选择该立库。':e.message;error.textContent=message;say(message,true);}finally{btn.disabled=false;}};

 $('seExistingFactory').onclick=async()=>{const button=$('seExistingFactory');button.disabled=true;$('seFactoryError').textContent='';try{const data=await call(api+'/editor/site-draft/?factory=1');await newScene(data.document,true);say(data.warnings?.join('；')||'已生成厂区草稿，不修改实际区域和设备。');}catch(e){$('seFactoryError').textContent=e.message;}finally{button.disabled=false;}};
 $('seExistingFloor').closest('details').addEventListener('toggle',async e=>{if(!e.currentTarget.open)return;const select=$('seExistingFloor');select.replaceChildren(new Option('正在读取楼层…',''));try{const data=await call('/api/v1/mdm/site/tree/');select.replaceChildren(new Option('请选择楼层',''));for(const b of data.buildings||[])for(const f of b.floors||[])if(f.id)select.add(new Option((b.name||b.code)+' · '+(f.name||String(f.level+1)+'F'),String(f.id)));if(select.options.length===1)$('seFactoryError').textContent='没有可选择的楼层，请检查空间数据与权限。';}catch(err){select.replaceChildren(new Option('读取失败，请重新展开重试',''));$('seFactoryError').textContent=err.message;}});
 $('seExistingCreate').onclick=async()=>{const id=$('seExistingFloor').value;if(!id){$('seFactoryError').textContent='请选择楼层';return;}const button=$('seExistingCreate');button.disabled=true;$('seFactoryError').textContent='';try{const data=await call(api+'/editor/site-draft/?floor_id='+encodeURIComponent(id));await newScene(data.document);if(data.warnings?.length)say(data.warnings.join('；'));else say('已根据现有楼层创建草稿，关联可见设备；调整画布不会修改设备或区域资料。');}catch(e){$('seFactoryError').textContent=e.message;}finally{button.disabled=false;}};
 $('seFactoryCreate').onclick=async()=>{try{
  $('seFactoryCreate').disabled=true;
  const rack=asrsRacks.find(r=>r.id===Number($('seFactoryRack').value));
  if(!rack&&(warehouseOnly||$('seFactoryRack').value))throw Error('请选择已有立库，或在左侧新建立库。');
  const counts=roomCounts();
  if(!warehouseOnly&&$('seDeviceCount').value==='')throw Error('请填写每个车间设备数');
  const document=warehouseOnly?{schema:1,name:rack.name,nodes:[]}:factoryScene({
   name:$('seFactoryName').value,industry:$('seIndustry').value,buildings:$('seBuildingCount').valueAsNumber,
   workshops:$('seWorkshopCount').valueAsNumber,devices:counts.reduce((a,b)=>a+b,0),counts,
   floors:$('seFloorCount').valueAsNumber,floorHeight:$('seFloorHeight').valueAsNumber
  },templates,uuid);
  if(!warehouseOnly){
   const names=roomNames();
   if(names.some(name=>!name))throw Error('请补全车间名称。');
   document.nodes.filter(n=>n.navigation?.role==='workshop').forEach((room,i)=>{
    room.name=names[i];
    const sample=editingPlan?.slots.get('device/'+i+'/0');
    if(!sample)return;
    for(const node of document.nodes.filter(n=>n.parent_id===room.id&&n.kind!==sample.kind)){
     const spec=templates[sample.kind];
     node.kind=sample.kind;node.color=spec.color;node.name=spec.name+' '+node.name.split(' ').pop();
     node.params=Object.fromEntries(Object.entries(spec.params).map(([k,v])=>[k,v[0]]));
    }
   });
  }
  if(rack)addWarehouseWing(document,rack,rackParams(rack),templates,uuid,{
   inlets:$('seInlets').valueAsNumber,outlets:$('seOutlets').valueAsNumber,length:$('seBeltLength').valueAsNumber,
   forklift:$('seForklift').checked,side:Number($('seDockSide').value)
  });
  toolMode='select';
  if(editingPlan){if(!await applyPlan(document,rack))return;}
  else await newScene(document,true);
  if(rack&&$('seConfigureSlots').checked){
   const store=documentData.nodes.find(n=>n.asrs_rack_id===rack.id);
   selected=new Set([store.id]);properties();
   await setView('2d');
   const open=$('seSlotEditorOpen');
   open.closest('details').open=true;
   inspector.scrollTop+=open.getBoundingClientRect().top-inspector.getBoundingClientRect().top-80;
   open.click();
  }else if(!editingPlan)await setView('3d');
 }catch(e){$('seFactoryError').textContent=e.message;}finally{$('seFactoryCreate').disabled=false;}};

 /* ---------- 左栏：组件搜索 + 折叠记忆（2026-10-28 按 draw.io 重排）----------
    一个搜索框同时筛「基础组件」和「工业模型」：原来搜索框只在工业模型分组里，
    用户想找"货架"得先展开那个分组，而 6 个基础组件根本搜不到。 */
 const GROUP_KEY='mesSeLibGroups';let groupsReady=false;

 /* ---------- 三栏宽度可拖动（2026-10-28 用户要求，同 draw.io）----------
    做法：两条 6px 的 `.se-resizer` 夹在三栏之间，宽度写到 `.se-body` 的
    CSS 变量（--se-left / --se-right）。为什么用变量而不是直接改
    grid-template-columns：窄屏媒体查询也能改这两个变量，
    "用户拖过的值"（内联）与"屏幕变窄的默认值"（媒体查询）就不会互相打架。
    中栏永远至少留 200px —— 画布是主工作区，被两侧挤没就等于把这个页面废了。 */
 const PANEL_KEY='mesSePanels';
 const PANEL_MIN={left:244,right:250};
 const PANEL_MAX={left:460,right:460};
 let resizersReady=false;

 function panelBody(){return dialog.querySelector('.se-body');}
 function panelEl(side){return side==='left'?dialog.querySelector('.se-library'):dialog.querySelector('.se-inspector');}
 function panelOther(side){const v=getComputedStyle(panelBody()).getPropertyValue(side==='left'?'--se-right':'--se-left');return parseFloat(v)||(side==='left'?280:210);}
 function panelClamp(side,w){
  const body=panelBody();if(!body)return w;
  const maxByCenter=body.clientWidth-panelOther(side)-18-200;
  return Math.round(Math.min(Math.max(w,PANEL_MIN[side]),Math.min(PANEL_MAX[side],Math.max(PANEL_MIN[side],maxByCenter))));
 }
 function panelSet(side,w){const body=panelBody();if(body)body.style.setProperty('--se-'+side,panelClamp(side,w)+'px');}
 function panelSave(){
  const body=panelBody();if(!body)return;
  const data={left:body.style.getPropertyValue('--se-left'),right:body.style.getPropertyValue('--se-right')};
  try{localStorage.setItem(PANEL_KEY,JSON.stringify(data));}catch(e){/* 隐私模式忽略 */}
 }
 function panelRestore(){
  const body=panelBody();if(!body)return;
  let d={};try{d=JSON.parse(localStorage.getItem(PANEL_KEY)||'{}')||{};}catch(e){d={};}
  /* 恢复时**也要过一遍 clamp**。为什么不能直接 setProperty：
     localStorage 是"上次那台机器那个窗口"的值，可以是 60px（早先版本允许拖这么窄），
     换到小屏或换了版本后直接套用，左栏会窄到内容没法用，而用户会以为"系统坏了"。
     读盘时按当前布局重新钳一次，是唯一不依赖"历史数据一直合法"的做法。 */
  if(d.left)panelSet('left',parseFloat(d.left));
  if(d.right)panelSet('right',parseFloat(d.right));
 }
 function initResizers(){
  panelRestore();
  if(resizersReady)return;resizersReady=true;
  dialog.querySelectorAll('.se-resizer').forEach(handle=>{
   const side=handle.dataset.seResize;
   let startX=0,startW=0,dragging=false;
   const cur=()=>{const el=panelEl(side);return el?el.getBoundingClientRect().width:(side==='left'?210:280);};
   const finish=(ev)=>{if(!dragging)return;dragging=false;dialog.classList.remove('is-resizing');
     try{handle.releasePointerCapture(ev.pointerId);}catch(e){}panelSave();};
   handle.addEventListener('pointerdown',ev=>{
     if(ev.pointerType==='mouse'&&ev.button!==0)return;
     dragging=true;startX=ev.clientX;startW=cur();
     dialog.classList.add('is-resizing');
     try{handle.setPointerCapture(ev.pointerId);}catch(e){}
     ev.preventDefault();                     // 防止拖动时选中文字/触发原生拖拽
   });
   handle.addEventListener('pointermove',ev=>{
     if(!dragging)return;
     const delta=(ev.clientX-startX)*(side==='left'?1:-1);   // 右栏向左拖才是变宽
     panelSet(side,startW+delta);
   });
   handle.addEventListener('pointerup',finish);
   handle.addEventListener('pointercancel',finish);
   /* 双击恢复默认：清掉内联变量，让 CSS 默认值（和窄屏媒体查询）重新接管 */
   handle.addEventListener('dblclick',()=>{const body=panelBody();if(body)body.style.removeProperty('--se-'+side);panelSave();});
   /* 键盘：聚焦分割条后 ←/→ 微调 16px（Shift 4px）——role=separator 的常规做法 */
   handle.addEventListener('keydown',ev=>{
     if(ev.key!=='ArrowLeft'&&ev.key!=='ArrowRight')return;
     ev.preventDefault();
     const step=ev.shiftKey?4:16;
     const grow=(ev.key==='ArrowRight'?1:-1)*(side==='left'?1:-1);
     panelSet(side,cur()+grow*step);
     panelSave();
   });
  });
 }

 function libQuery(){const el=$('seLibrarySearch');return (el&&el.value||'').trim().toLowerCase();}

 function rackParams(r){
  const values={cols:r.cols,rows:r.rows,levels:r.levels,bay_width:r.w/r.cols,row_depth:r.rack_depth_mm/1000,layer_height:r.h/r.levels,aisle_width:r.aisle_width_mm/1000};for(const [k,v] of Object.entries(values)){const bounds=templates.asrs.params[k];if(!Number.isFinite(v)||v<bounds[1]||v>bounds[2]){throw Error('立库参数“'+(labels[k]||k)+'”超出组件范围，请检查实际规格');}}
  return values;
 }
 function renderRackList(){
  const q=libQuery(), rows=asrsRacks.filter(r=>[r.name,r.library,'立库'].some(v=>v.toLowerCase().includes(q)));
  $('seNewRackQuick').hidden=!canWrite||asrsRacks[0]?.can_add===false;
  $('seRackList').innerHTML=rows.map(r=>`<button type="button" data-rack="${r.id}" ${canWrite?'':'disabled'} title="添加到当前场景">
    <span><strong>${esc(r.name)}</strong><small>${r.cols} 列 · ${r.rows} 排 · ${r.levels} 层 · ${r.depths} 深</small></span>
    <span class="material-symbols-outlined" aria-hidden="true">add</span></button>`).join('')||(q?'没有匹配的立库':'暂无已建立库');
 }
 async function loadRackList(){
  try{asrsRacks=await call('/api/v1/wms/asrs/racks/');renderRackList();}
  catch(err){$('seRackList').textContent='立库读取失败，请重新打开场景';}
 }
 async function insertRack(r){
  if(!canWrite||!documentData||closed||disposed)return;
  if(documentData.nodes.some(n=>n.asrs_rack_id===r.id))throw Error('当前场景已包含这座立库，请在场景结构中选择。');
  const size=documentData.nodes.length;
  const point=insertPoint(),parent=documentData.nodes.find(n=>n.id===focusId);
  // Keep full-height racks clear of other site buildings and existing racks.
  if(!parent||parent.navigation?.role==='site'){
   const bounds=new THREE.Box3();
   for(const n of documentData.nodes){
    if((n.parent_id||null)!==(focusId||null)||!groups.has(n.id))continue;
    bounds.expandByObject(groups.get(n.id));
   }
   if(!bounds.isEmpty())point[0]=bounds.max.x+2+r.w/2;
   point[1]=0;
  }
  add('asrs',point,{name:r.name,params:rackParams(r),asrs_rack_id:r.id,asrs_revision:r.revision});
  if(size===documentData.nodes.length)throw Error('请检查图层锁定状态和场景元素数量。');
  await save();
  if(await redraw(true))say(r.name+' 已加入当前场景，选中后可移动或调整方向。');
 }
 $('seRackList').onclick=async e=>{
  const btn=e.target.closest('[data-rack]');if(!btn||btn.disabled)return;
  btn.disabled=true;
  try{await insertRack(asrsRacks.find(r=>r.id===Number(btn.dataset.rack)));}
  catch(err){say(err.message,true);}finally{btn.disabled=false;}
 };
 $('seMoreTools').addEventListener('click',e=>{if(e.target.closest('button,a'))$('seMoreTools').hidePopover();});
 function palette(){
  const q=libQuery();
  const all=Object.entries(templates).filter(([k])=>!['model','map_feature'].includes(k));
  const items=all.filter(([,t])=>!q||t.name.toLowerCase().includes(q));
  const box=$('sePalette');
  if(!box)return;
  /* 图标密排（draw.io 形态）：只留图标，名字进 title/aria-label。
     6 个基础组件一屏看全，比"图标+两行文字"的大磁贴省一半高度。 */
  box.innerHTML=items.map(([kind,t])=>
    `<button type="button" draggable="${canWrite}" data-se-kind="${kind}" title="${esc(t.name)}：拖入画布或点击添加" aria-label="${esc(t.name)}"><span class="material-symbols-outlined" aria-hidden="true">${icons[kind]||'category'}</span><span>${esc(t.name)}</span></button>`
  ).join('')||'<p class="muted se-lib-empty">没有匹配的组件</p>';
  const count=$('seBasicCount');
  if(count)count.textContent=q?items.length+'/'+all.length:String(items.length);
  // 搜索有命中就自动展开该分组 —— 否则"搜到了但看不见"，比没搜到更让人困惑
  if(q&&items.length)box.closest('details').open=true;
 }

 /* 折叠状态记忆：draw.io 会记住你展开过哪些组，这里同款（localStorage）。
    ⚠ 监听器只挂一次（groupsReady），否则每开一次画布就多一份。 */
 function restoreGroups(){
  const nodes=dialog.querySelectorAll('details.se-group');
  let saved={};try{saved=JSON.parse(localStorage.getItem(GROUP_KEY)||'{}')||{}}catch(e){saved={};}
  nodes.forEach(d=>{
    const key=d.dataset.seGroup;
    if(key&&Object.prototype.hasOwnProperty.call(saved,key))d.open=!!saved[key];
    if(groupsReady)return;
    d.addEventListener('toggle',()=>{
      const map={};
      dialog.querySelectorAll('details.se-group').forEach(x=>{if(x.dataset.seGroup)map[x.dataset.seGroup]=x.open;});
      try{localStorage.setItem(GROUP_KEY,JSON.stringify(map));}catch(e){/* 隐私模式下会抛，忽略 */}
    });
  });
  groupsReady=true;
 }

 async function libraries(){await loadRackList();const [models,templateData]=await Promise.all([call(api+'/editor/model-options/'),call(api+'/editor/scene-templates/')]);libraryItems=models.items;$('seModel').innerHTML='<option value="">选择已导入模型</option>'+models.items.filter(m=>!m.library).map(m=>`<option value="${m.id}">${esc(m.name)} · ${esc(m.version_no)}</option>`).join('');const category=$('seLibraryCategory').value;$('seLibraryCategory').innerHTML='<option value="">全部分类</option>'+[...new Set(models.items.filter(m=>m.library).map(m=>m.library.category))].map(c=>`<option>${esc(c)}</option>`).join('');$('seLibraryCategory').value=category;library();const tplCount=$('seTplCount');if(tplCount)tplCount.textContent=String(templateData.items.length);const modelCount=$('seModelCount');if(modelCount)modelCount.textContent=String(models.items.filter(m=>!m.library).length);$('seTemplateLibrary').innerHTML=templateData.items.map(t=>`<div class="se-template-item"><button type="button" data-se-template="${t.id}" title="${esc(t.name)} · 一键新建副本"><span class="material-symbols-outlined" aria-hidden="true">dashboard_customize</span><span>${esc(t.name)}<small>${t.elements} 个组件</small></span></button>${canWrite?`<button type="button" data-se-template-delete="${t.id}" aria-label="删除模板 ${esc(t.name)}">×</button>`:''}</div>`).join('')||'<p class="muted">完成画布后，点击「保存为模板」。</p>';}
 function library(){const q=$('seLibrarySearch').value.trim().toLowerCase(),category=$('seLibraryCategory').value;const items=libraryItems.filter(m=>m.library&&(!category||m.library.category===category)&&m.name.toLowerCase().includes(q));$('seIndustrialLibrary').innerHTML=items.map(m=>`<button type="button" draggable="${canWrite}" data-se-version="${m.id}" title="${esc(m.library.category)} · ${esc(m.name)} · Kenney CC0"><span class="material-symbols-outlined" aria-hidden="true">${m.library.category==='厂房与建筑'?'factory':m.library.category==='仓储设施'?'inventory_2':'precision_manufacturing'}</span><span>${esc(m.name)}</span></button>`).join('')||'<p class="muted se-lib-empty">没有匹配的模型</p>';$('seLibrarySource').textContent=items.length?`${items.length} 个 · Kenney / CC0`:'';const libCount=$('seLibCount');if(libCount)libCount.textContent=String(items.length);if(q&&items.length)$('seIndustrialLibrary').closest('details').open=true;libraryUi.previews();}
 $('seLibrarySearch').oninput=()=>{palette();library();renderRackList();};$('seLibraryCategory').onchange=library;
 $('seIndustrialLibrary').onclick=e=>{const b=e.target.closest('[data-se-version]'),m=libraryItems.find(m=>m.id===Number(b?.dataset.seVersion));if(m)add('model',null,{model_version_id:m.id,name:m.name,params:{scale:m.default_scale||1}});};
 $('seIndustrialLibrary').ondragstart=e=>{const b=e.target.closest('[data-se-version]');if(!canWrite||!b)return;dragKind='model:'+b.dataset.seVersion;body.dataset.placing='true';e.dataTransfer.setData('text/plain',dragKind);};
 let insertingTemplate=false;
 $('seTemplateLibrary').onclick=async e=>{if(insertingTemplate)return;let before;try{const remove=e.target.closest('[data-se-template-delete]');if(remove){if(window.confirm('删除这个模板？已创建的画布副本不受影响。')){await call(api+'/editor/scene-templates/'+remove.dataset.seTemplateDelete+'/','DELETE');await libraries();}return;}const button=e.target.closest('[data-se-template]');if(!button||!canWrite)return;insertingTemplate=true;clearTimeout(saveTimer);await save();const template=await call(api+'/editor/scene-templates/'+button.dataset.seTemplate+'/');if(documentData.nodes.length+template.document.nodes.length>256)throw Error('追加后超过256个元素，请拆分画布');before=clone(documentData);const incoming=duplicateNodes(template.document.nodes,uuid,[0,0,0],focusId),imageIds=mergeTemplateGis(documentData,template.document,incoming,uuid,focusId);const ids=new Set(incoming.map(n=>n.id));documentData.nodes.push(...incoming);appendConnections(documentData,template.document,incoming,uuid);if(!before.nodes.length){documentData.name=template.name;$('seName').value=documentData.name;}selected=ids;if(!await redraw(true,ids,imageIds))throw Error('模板加载失败，画布未修改');changed(before);before=null;properties();await save();await projects();say('模板已追加到现有内容右侧，可逐个编辑；撤销可移除本次追加。');}catch(e){if(before){documentData=before;selected.clear();properties();await redraw(true);}say(e.message,true);}finally{insertingTemplate=false;}};


 $('seDeleteProject').onclick=()=>{if(!asset||!canWrite)return;$('seDeleteName').textContent=documentData.name;$('seDeleteError').textContent='';$('seDeleteDialog').showModal();};$('seDeleteCancel').onclick=()=>$('seDeleteDialog').close();
 $('seDeleteConfirm').onclick=async()=>{try{$('seDeleteConfirm').disabled=true;clearTimeout(saveTimer);await save();const id=asset;await call(api+'/assets/'+id+'/','DELETE');dirty=false;$('seDeleteDialog').close();document.dispatchEvent(new CustomEvent('twinassetdeleted',{detail:{assetId:id}}));}catch(e){$('seDeleteError').textContent=e.message;}finally{$('seDeleteConfirm').disabled=false;}};

 $('seSaveTemplate').onclick=()=>{if(!canWrite||!(documentData.nodes.length||documentData.gis?.basemaps.length)){say('请先添加组件或底图');return;}$('seTemplateName').value=documentData.name;$('seTemplateNotice').textContent='';$('seTemplateDialog').showModal();};$('seTemplateCancel').onclick=()=>$('seTemplateDialog').close();
 $('seTemplateConfirm').onclick=async()=>{try{$('seTemplateConfirm').disabled=true;const template=clone(documentData);template.name=$('seTemplateName').value.trim();await call(api+'/editor/scene-templates/','POST',{document:template});await libraries();$('seTemplateDialog').close();say('模板已保存，可在左侧一键复用。');}catch(e){$('seTemplateNotice').textContent=e.message;}finally{$('seTemplateConfirm').disabled=false;}};

 $('sePalette').ondragstart=e=>{const b=e.target.closest('[data-se-kind]');if(!canWrite||!b)return;dragKind=b.dataset.seKind;body.dataset.placing='true';e.dataTransfer.setData('text/plain',dragKind);};$('sePalette').onclick=e=>{const b=e.target.closest('[data-se-kind]');if(b)add(b.dataset.seKind);};
 root.querySelectorAll('[data-se-tool]').forEach(b=>b.onclick=()=>{toolMode=b.dataset.seTool;configureTool();highlight();});$('seSnap').onchange=configureTool;$('sePerspective').onchange=cameraView;$('seEditObject').onclick=()=>{if(current()){$('seNodeName').focus();$('seNodeName').select();}else say('请先选择一个元素');};
 $('seTree').onchange=()=>{const n=documentData.nodes.find(n=>n.id===$('seTree').value);if(!n)return;focusId=n.parent_id||null;levelView();selected=new Set([n.id]);properties();fit();};$('seTree').ondblclick=()=>{if(current()&&documentData.nodes.some(n=>n.parent_id===current().id))enterLevel(current().id);};$('seFit').onclick=fit;root.querySelectorAll('[data-se-view]').forEach(b=>b.onclick=()=>setView(b.dataset.seView).catch(e=>say(e.message,true)));
 $('seRole').innerHTML='<option value="">普通组件</option>'+Object.entries(levelRoles).map(([id,name])=>`<option value="${id}">${name}</option>`).join('');
 $('seRole').onchange=()=>change(()=>current().navigation={role:$('seRole').value});$('seParent').onchange=()=>{const parent=$('seParent').value||null;change(()=>current().parent_id=parent);focusId=parent;levelView();};
 $('seEnterLevel').onclick=()=>{if(current())enterLevel(current().id);};$('seLevelBack').onclick=()=>enterLevel(documentData.nodes.find(n=>n.id===focusId)?.parent_id);$('seLevelPath').onclick=e=>{const button=e.target.closest('[data-se-level]');if(button)enterLevel(button.dataset.seLevel);};
 function change(fn,global=false){if(!canWrite||!documentData)return;if(!global&&!editableSelection()){say('选中对象或其子层级包含锁定图层，请先解锁',true);return;}const before=clone(documentData);try{fn();changed(before);properties();redraw();}catch(e){documentData=before;properties();say(e.message,true);}}
 for(const id of ['seNodeName','seX','seY','seZ','seRotation','seColor','seScaleX','seScaleY','seScaleZ'])$(id).onchange=()=>change(()=>{const n=current();if(!n)return;n.name=$('seNodeName').value||n.name;n.position=['seX','seY','seZ'].map(k=>Number($(k).value));n.rotation=Number($('seRotation').value);n.color=$('seColor').value;n.scale=['X','Y','Z'].map(k=>Math.max(.01,Math.min(100,Number($('seScale'+k).value)||1)));if(n.kind==='asrs')pushAppearance(n,{color:n.color},'格口边框色');});
 $('seParameters').onchange=e=>{if(!e.target.dataset.seParam||!e.target.checkValidity())return;change(()=>current().params[e.target.dataset.seParam]=Number(e.target.value));};
 function endRename(cancel=false){if($('seName').hidden)return;const name=$('seName').value.trim();if(!cancel&&name){change(()=>{const old=documentData.name;documentData.name=name;const site=documentData.nodes.find(n=>!n.parent_id&&n.navigation?.role==='site'&&n.name===old);if(site)site.name=name;},true);save().then(projects).catch(e=>say(e.message,true));}$('seName').value=documentData.name;$('seName').hidden=true;$('seProject').hidden=false;$('seRename').setAttribute('aria-pressed','false');}
 $('seRename').onclick=()=>{if(!canWrite)return;$('seProject').hidden=true;$('seName').hidden=false;$('seName').value=documentData.name;$('seRename').setAttribute('aria-pressed','true');$('seName').focus();$('seName').select();};
 $('seNodeLayer').onchange=()=>change(()=>{ensureGis(documentData);current().layer_id=$('seNodeLayer').value||null;});$('seName').onblur=()=>endRename();$('seName').onkeydown=e=>{if(e.key==='Enter'||e.key==='Escape'){e.preventDefault();e.stopPropagation();endRename(e.key==='Escape');$('seRename').focus();}};

 let fieldsNodeId='',fieldsBinding='',fieldsRequest=0;
 $('seLoadFields').onclick=async()=>{const node=current();if(!node?.binding){$('seFieldsStatus').textContent='请先关联设备或库位。';return;}const id=node.id,binding=JSON.stringify(node.binding),request=++fieldsRequest,button=$('seLoadFields');button.disabled=true;$('seFieldsStatus').textContent='正在读取数据…';try{const data=await call(api+'/editor/preview-values/','POST',{document:clone(documentData)});if(request!==fieldsRequest||current()?.id!==id||JSON.stringify(current()?.binding)!==binding)return;const row=data.nodes.find(item=>item.id===id),entries=Object.entries(row?.values||{});fieldsNodeId=id;fieldsBinding=binding;$('seAvailableFields').replaceChildren(new Option('选择数据属性',''));for(const [key,value] of entries){const state=value.stale||value.quality&&value.quality!=='GOOD'?'数据过期或不可用':String(value.value??'无数据');$('seAvailableFields').add(new Option(key+' · '+state,key));}$('seFieldsStatus').textContent=entries.length?'请选择数据属性；数据过期时不会触发规则。':'未读取到数据，请检查设备点位绑定和采集状态。';}catch(e){if(current()?.id===id)$('seFieldsStatus').textContent='读取失败：'+e.message;}finally{button.disabled=!canWrite||!current()||locked(documentData,current());}};
 $('seAvailableFields').onchange=()=>{if(current()?.id!==fieldsNodeId||JSON.stringify(current()?.binding)!==fieldsBinding){$('seFieldsStatus').textContent='对象已切换，请重新读取数据。';return;}if($('seAvailableFields').value)$('seRuleField').value=$('seAvailableFields').value;};
 $('seRuleSave').onclick=()=>change(()=>{const kind=$('seRuleKind').value,field=$('seRuleField').value.trim(),threshold=Number($('seRuleThreshold').value);if(kind&&(!field||!Number.isFinite(threshold)))throw Error('请填写数据属性与数值阈值');current().behaviors=kind?[{kind,property:field,operator:$('seRuleOperator').value,threshold,color:$('seRuleColor').value}]:[];});
 function restoreDisplay(){for(const g of groups.values()){g.visible=true;g.traverse(o=>{for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[]))if(m.userData.seBase)m.color?.copy(m.userData.seBase);});}render();}
 async function runtimePreview(){if(!liveMode||liveBusy||disposed||!documentData)return;liveBusy=true;const request=liveSequence;try{const data=await call(api+'/editor/preview-values/','POST',{document:clone(documentData)});if(request!==liveSequence||disposed)return;restoreDisplay();const selectedRow=data.nodes.find(r=>r.id===current()?.id);$('seLiveReadout').textContent=selectedRow?Object.entries(selectedRow.values).slice(0,6).map(([k,p])=>k+'：'+(p.stale||p.quality&&p.quality!=='GOOD'?'数据过期或不可用':String(p.value??'无数据'))).join(' · '):'当前对象尚未关联数据';for(const row of data.nodes){const n=documentData.nodes.find(n=>n.id===row.id),g=groups.get(row.id);if(!n||!g)continue;for(const rule of n.behaviors||[]){const point=row.values[rule.property];if(!point||point.stale||point.quality&&point.quality!=='GOOD'||point.value==null)continue;const v=typeof point.value==='boolean'?Number(point.value):Number(point.value),t=rule.threshold;const active={gte:v>=t,gt:v>t,eq:v===t,lt:v<t,lte:v<=t}[rule.operator||'gte'];if(rule.kind==='visibility')g.visible=active;if(rule.kind==='highlight'&&active)g.traverse(o=>{for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[])){if(m.color){m.userData.seBase||=m.color.clone();m.color.set(rule.color);}}});}}gisTools.values(data.nodes);let alarmSummary='';try{if(window.sceneLogic&&documentData.logic){const vals={};for(const row of data.nodes)for(const [k,v]of Object.entries(row.values||{}))if(!vals[k]||v.quality==='GOOD'&&!v.stale)vals[k]=v;const judged=window.sceneLogic.evaluateAlarms(documentData.logic,vals,new Date().toISOString());const active=Object.values(judged.statuses).filter(s=>s!=='ok');documentData.logic.events=judged.events;alarmSummary=active.length?' · 报警 '+active.join('/'):' · 无报警';const acts=window.sceneLogic.evaluateRules(documentData.logic,vals);if(acts.length)alarmSummary+=' · 联锁 '+acts.map(a=>a.action+'@'+a.ref).join(',');if(documentData.logic.sim&&documentData.logic.sim.enabled)alarmSummary+=' · 仿真×'+documentData.logic.sim.speed;}}catch(e){alarmSummary=' · 报警判定暂不可用';}render();say('运行预览 · '+data.nodes.length+' 个已关联对象'+alarmSummary+' · '+new Date().toLocaleTimeString());}catch(e){restoreDisplay();say(e.message,true);}finally{liveBusy=false;}}
 const liveTimer=setInterval(runtimePreview,2500);$('seRunPreview').onclick=()=>{liveMode=!liveMode;liveSequence++;$('seRunPreview').setAttribute('aria-pressed',String(liveMode));$('seRunPreview').textContent=liveMode?'停止预览':'运行预览';if(liveMode)runtimePreview();else{restoreDisplay();say('已返回编辑模式');}};
 $('seArray').onclick=()=>{if(current())$('seArrayDialog').showModal();};$('seArrayCancel').onclick=()=>$('seArrayDialog').close();$('seArrayConfirm').onclick=()=>{change(()=>{const count=Number($('seArrayCount').value),dx=Number($('seArrayX').value),dz=Number($('seArrayZ').value),source=current(),ids=descendants(documentData.nodes,[source.id]),branch=documentData.nodes.filter(n=>ids.has(n.id));if(!Number.isInteger(count)||count<1||count>100||!Number.isFinite(dx)||!Number.isFinite(dz)||documentData.nodes.length+count*branch.length>256)throw Error('请输入1～100个副本，且场景不超过256个元素');for(let i=1;i<=count;i++)documentData.nodes.push(...duplicateNodes(branch,uuid,[dx*i,0,dz*i]));});$('seArrayDialog').close();};

 $('seCopy').onclick=()=>change(()=>{const ids=descendants(documentData.nodes,selected),copies=duplicateNodes(documentData.nodes.filter(n=>ids.has(n.id)),uuid,[1,0,1]);copies.forEach(n=>n.name+=' 副本');if(documentData.nodes.length+copies.length>256)throw Error('元素数量超过256');documentData.nodes.push(...copies);selected=new Set(copies.map(n=>n.id));});
 /* ---------- 缺陷 2：删父级必须问一句，并且告诉他要删掉多少东西 ----------
    实测（2026-10-29 走查）：选中「1号楼」按一下 Delete，元素数 12 → 1，
    连楼里 10 个子孙（楼层/车间/设备）一起没了，全程零提示，只有 Ctrl+Z 能救。
    分寸：**只有带子级的删除才问**。无子级的一键删（那是最高频操作，
    每次都弹框等于把常用动作变慢两倍），多选删除按"含子级"再问一次。 */
let confirmResolve=null;
function askConfirm(text){
 const dlg=$('seConfirmDialog'),ok=$('seConfirmOk'),cancel=$('seConfirmCancel');
 if(!dlg)return Promise.resolve(window.confirm(text));
 $('seConfirmText').textContent=text;
 if(dlg.open)dlg.close();
 dlg.showModal();
 return new Promise(resolve=>{
  const finish=value=>{confirmResolve=null;if(dlg.open)dlg.close();resolve(value);};
  confirmResolve=finish;
  ok.onclick=()=>finish(true);
  cancel.onclick=()=>finish(false);
  /* Esc 与点遮罩都算取消：dialog 的 cancel 事件在 Esc 时触发，
     close 事件兜住任何"用户把框关掉"的路径 —— 否则这个 await 永远不落地，
     下一次删除会带着上一次的 resolve 一起挂住（同 app.js askConfirm 的注释）。 */
  dlg.oncancel=e=>{e.preventDefault();finish(false);};
  dlg.onclose=()=>{if(confirmResolve===finish)finish(false);};
 });
}
async function removeSelection(){
 if(!canWrite||!selected.size)return;
 const ids=descendants(documentData.nodes,selected),extra=ids.size-selected.size;
 if(extra>0){
  const names=[...selected].map(id=>documentData.nodes.find(n=>n.id===id)).filter(Boolean);
  const ok=await askConfirm(selected.size===1
   ?`删除「${names[0]?.name||'选中对象'}」会同时删除它下面的 ${extra} 个子元素（共 ${ids.size} 个），确定删除吗？`
   :`已选 ${selected.size} 个元素（${names.slice(0,3).map(n=>n.name).join('、')}${names.length>3?' 等':''}），其中含子级：共会删除 ${ids.size} 个（另有 ${extra} 个子元素），确定删除吗？`);
  if(!ok)return;
 }
 change(()=>{const remove=descendants(documentData.nodes,selected);documentData.nodes=documentData.nodes.filter(n=>!remove.has(n.id));selected.clear();});
}
$('seRemove').onclick=()=>removeSelection();
 /* 折算按钮的处理器**只在这里绑一次**（节点是模板里的静态节点，不随属性面板重画），
    见 refreshActualSize() 里那段关于"按钮被换掉就点不动"的实测注释。 */
 $('seBakeScale').onclick=()=>{const id=$('seBakeScale').dataset.nodeId;if(id)bakeScale(id);};$('seRotate').onclick=()=>change(()=>documentData.nodes.filter(n=>selected.has(n.id)).forEach(n=>n.rotation+=15));
 for(const [id,axis]of [['seAlignX',0],['seAlignZ',2]])$(id).onclick=()=>change(()=>{const value=current()?.position[axis];documentData.nodes.filter(n=>selected.has(n.id)).forEach(n=>n.position[axis]=value);});
 $('seUndo').onclick=()=>{if(!history.length)return;redo.push(clone(documentData));documentData=history.pop();dirty=true;$('seName').value=documentData.name;buttons();properties();redraw();clearTimeout(saveTimer);saveTimer=setTimeout(()=>save().catch(e=>say(e.message,true)),1400);};$('seRedo').onclick=()=>{if(!redo.length)return;history.push(clone(documentData));documentData=redo.pop();dirty=true;$('seName').value=documentData.name;buttons();properties();redraw();clearTimeout(saveTimer);saveTimer=setTimeout(()=>save().catch(e=>say(e.message,true)),1400);};
 $('seSave').onclick=()=>save().then(()=>say(asset?'已保存 · 草稿 '+revision:'先添加组件或底图，画布会自动保存')).catch(e=>say(e.message,true));
 $('seInsertModel').onclick=()=>{const id=Number($('seModel').value);if(id)add('model',null,{model_version_id:id,name:$('seModel').selectedOptions[0].textContent});};
 /* 「插入立库示例」按钮于 2026-11-12 删除（v1.12）：它一次放下地面+两排示意货架+输送线，
    与新建立库 / 参数化立库组件重复，而且画出来像"这座库已经存在"——
    画布上多一座假库，比少一个按钮危险。历史模板不受影响（模板是数据，不是这个按钮）。 */
 $('seSlots').onclick=()=>change(()=>{const n=current();if(n?.kind!=='rack')return;const p=n.params,count=p.bays*p.layers;if(documentData.nodes.length+count>256)throw Error('库位数量超过当前画布256个元素限制，请分区处理');const a=THREE.MathUtils.degToRad(n.rotation);for(let l=0;l<p.layers;l++)for(let c=0;c<p.bays;c++){const x=(c+.5-p.bays/2)*p.bay_width*(n.scale?.[0]||1);documentData.nodes.push({id:uuid(),kind:'location',parent_id:n.id,navigation:{role:'location'},name:n.name+' · '+(c+1)+'列'+(l+1)+'层',position:[n.position[0]+x*Math.cos(a),n.position[1]+(.2+l*p.layer_height)*(n.scale?.[1]||1),n.position[2]-x*Math.sin(a)],rotation:n.rotation,color:'#65aec0',scale:[...(n.scale||[1,1,1])],params:{width:p.bay_width-.15,depth:p.depth-.1,height:.04},binding:null});}});
 $('seBindingKind').onchange=()=>{if(!canWrite||!current())return;const kind=$('seBindingKind').value;change(()=>{current().binding=null;delete current().position_mapping;delete current().detached_machine_id;});$('seBindingKind').value=kind;bindings();};
 $('sePositionSave').onclick=()=>{const n=current(),out=$('sePositionStatus');if(!canWrite||n?.binding?.kind!=='equipment'){out.textContent='请先关联 WCS 设备。';return;}if(!$('sePositionEnabled').checked){change(()=>{delete current().position_mapping;});out.textContent='已关闭位置映射，保存并发布后生效。';return;}const source=$('sePositionSource').value.trim(),offset=['sePositionX','sePositionY','sePositionZ'].map(k=>$(k).value.trim()?Number($(k).value):NaN);if(!source||source.length>64||/[\x00-\x1f\x7f]/.test(source)||offset.some(x=>!Number.isFinite(x)||Math.abs(x)>10000)){out.textContent='请填写上报来源及有效偏移（每轴 ±10000 米）。';return;}change(()=>{current().position_mapping={enabled:true,source,offset};});out.textContent='位置设置已写入草稿，保存并发布后生效。';};
 $('seBindingSearch').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(bindings,250);};$('seBindingObject').onchange=()=>change(()=>{const id=Number($('seBindingObject').value);if(current().binding?.kind!==$('seBindingKind').value||current().binding?.id!==id)delete current().position_mapping;current().binding=id?{kind:$('seBindingKind').value,id}:null;delete current().detached_machine_id;});
 $('seCompile').onclick=async()=>{try{$('seCompile').disabled=true;await call(api+'/editor/worker/ensure/','POST',{});await save();if(dirty)throw Error('仍有修改正在保存，请保存完成后生成');if(!asset)throw Error('请先添加元素');const data=await call(api+'/assets/'+asset+'/editor/compile/','POST',{revision});await onCompiled(data);}catch(e){say(e.message,true);}finally{buttons();}};
 dialog.addEventListener('keydown',e=>{if(['INPUT','TEXTAREA','SELECT'].includes(e.target.tagName))return;if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='z'){e.preventDefault();$(e.shiftKey?'seRedo':'seUndo').click();}if(!e.ctrlKey&&!e.metaKey&&{q:'select',w:'translate',e:'rotate',r:'scale'}[e.key.toLowerCase()]){e.preventDefault();toolMode={q:'select',w:'translate',e:'rotate',r:'scale'}[e.key.toLowerCase()];configureTool();highlight();}if(e.key==='Delete'){e.preventDefault();$('seRemove').click();}});
 /* ---------- 排障钩子 window.__seDebug（只读快照，不改任何状态）----------
    为什么必须有：缺陷 1（尺寸）和缺陷 3（新建场景看不见东西）都不是"哪个 DOM
    写错了"，而是"面板上的数字 / 屏幕上的像素"与"数据库里的 params"分叉。
    验收必须能同时读到三边，否则只能说"看着不对"。
    同 twin.js 的 window.__twinDebug 一个套路：只暴露一个返回快照的函数，
    页面逻辑一条都不走它 —— 它坏了最多少一条验收手段，不会把画布弄坏。 */
 function debugState(){
  const rect=$('seViewport').getBoundingClientRect();
  if(camera){camera.updateMatrixWorld();camera.matrixWorldInverse.copy(camera.matrixWorld).invert();}
  const toScreen=v=>{const q=v.clone().project(camera);return{x:rect.left+(q.x+1)/2*rect.width,y:rect.top+(1-q.y)/2*rect.height};};
  const pxWidth=box=>{const xs=[];for(let i=0;i<8;i++){const q=new THREE.Vector3(i&1?box.max.x:box.min.x,i&2?box.max.y:box.min.y,i&4?box.max.z:box.min.z).project(camera);xs.push((q.x+1)/2*rect.width);}return Math.max(...xs)-Math.min(...xs);};
  const out={mode,span:+span.toFixed(2),nodes:documentData?.nodes.length||0,focusId:focusId||null,selected:[...selected],
   viewport:{left:rect.left,top:rect.top,width:rect.width,height:rect.height,cx:rect.left+rect.width/2,cy:rect.top+rect.height/2},
   onScreen:[]};
  if(!documentData||!camera)return out;
  for(const n of documentData.nodes){const g=groups.get(n.id);if(!g||!g.visible)continue;
   const box=new THREE.Box3().setFromObject(g);if(box.isEmpty())continue;
   const c=toScreen(box.getCenter(new THREE.Vector3())),px=pxWidth(box);
   /* "看得见"的判据写死成：中心落在视口内 且 屏幕宽 ≥8px。
      8px 是能认出"这里有个东西"的下限；1~2px 的点在验收里不算"看见了"。 */
   if(c.x>=rect.left&&c.x<=rect.right&&c.y>=rect.top&&c.y<=rect.bottom&&px>=8){
    const size=box.getSize(new THREE.Vector3());
    out.onScreen.push({id:n.id,name:n.name,role:n.navigation?.role||'',px:+px.toFixed(1),cx:+c.x.toFixed(1),cy:+c.y.toFixed(1),
     bbox:{w:+size.x.toFixed(3),d:+size.z.toFixed(3),h:+size.y.toFixed(3)}});}}
  const node=current(),group=node?groups.get(node.id):null;
  if(group){const box=new THREE.Box3().setFromObject(group);
   if(!box.isEmpty()){const size=box.getSize(new THREE.Vector3()),c=toScreen(box.getCenter(new THREE.Vector3()));
    out.bbox={w:+size.x.toFixed(3),d:+size.z.toFixed(3),h:+size.y.toFixed(3)};
    out.screen={w:+pxWidth(box).toFixed(1),cx:+c.x.toFixed(1),cy:+c.y.toFixed(1)};
    out.node={id:node.id,name:node.name,kind:node.kind,params:clone(node.params),scale:[...(node.scale||[1,1,1])],children:documentData.nodes.filter(x=>x.parent_id===node.id).length};}}
  return out;
 }

 function deleted(e){if(String(e.detail?.assetId)===String(asset)){clearTimeout(saveTimer);dirty=false;previewSequence++;asset=null;onProject('').then(open).catch(e=>say(e.message,true));}else{projects().catch(e=>say(e.message,true));}}
 function beforeUnload(e){if(dirty){e.preventDefault();e.returnValue='';}}
 window.addEventListener('beforeunload',beforeUnload);document.addEventListener('twinassetdeleted',deleted);
 window.__seDebug=debugState;
 return {open,save,get assetId(){return asset;},async insertImported(versionId,name){await libraries();add('model',null,{model_version_id:versionId,name});await redraw(true);await save();await projects();say('模型已加入画布，可拖动摆放并配置数据。');},dispose(){zonePanel.dispose();pointPanel.dispose();themeObserver.disconnect();libraryUi.dispose();processUi.dispose();if(logicUi)logicUi.dispose();controlPanel.dispose();gisTools.dispose();levelRail.dispose();clearInterval(liveTimer);if(dropPreview)dropPreview.dispose();if(inlinePanel)inlinePanel.dispose();liveSequence++;if(dirty)save().catch(e=>console.error('画布自动保存失败',e));window.removeEventListener('beforeunload',beforeUnload);disposed=true;closed=true;previewSequence++;clearTimeout(saveTimer);clearTimeout(searchTimer);clearTimeout(guideTimer);if(window.__seDebug===debugState)delete window.__seDebug;document.removeEventListener('twinassetdeleted',deleted);resize?.disconnect();gizmo?.dispose();if(modelRoot)disposeGroup(modelRoot);if(outline){outline.removeFromParent();outline.material.dispose();outline=null;}outlineGeometry?.dispose();cancelAnimationFrame(renderPending);renderer?.dispose();for(const promise of loaded.values())promise.then(g=>disposeGroup(g.scene)).catch(()=>{});}};
}
