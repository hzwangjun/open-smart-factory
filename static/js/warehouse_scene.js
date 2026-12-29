import {trajectoryView} from './trajectory_view.js';
import {createFinish} from './twin_finish.js';
import {sceneMotion} from './scene_motion.js';
import {makeRackSlots,updateRackSlots} from '/static/js/asrs_slots_overlay.js';
import {addPlacements,placementObject} from './scene_instances.js';
import * as THREE from 'three';
import {GLTFLoader} from '../vendor/three/addons/loaders/GLTFLoader.js';
import {DRACOLoader} from '../vendor/three/addons/loaders/DRACOLoader.js';
import {hierarchy} from './model_hierarchy.js';
import {readWarehouseGrid,rackSummary,slotStates} from './warehouse_mapping.js';
import {componentBehaviors,componentReading} from './component_behaviors.js';
import {levelNavigator} from './level_navigator.js';
import {publishedGIS} from './scene_gis_runtime.js';
import {deviceControlPanel} from './device_control_panel.js';

// Shared renderer: screen configuration selects a model and optional subtree entry.
export function mount(root,options={}){
 const target=options.target==='twin'?'twin':'warehouse',base='/api/v1/twin/screens/'+target+'/',fallback=target==='twin'?'厂区组态':'参数化示意';
 const roles={site:'厂区',building:'楼栋',floor:'楼层',workshop:'车间',line:'产线',storage_zone:'库区',rack:'货架',device:'设备',location:'库位',module:'设备模块',part:'部件',custom:'自定义'};
 let disposed=false,renderer,finish,model,resize,sequence=0,data=null,pointer=null,behaviorEngine,timer,runtimeLoading=false,selectedObject=null,lastStates=[],loadedModel,modelTree,entryObject,focusObject,runtimeEndpoint='',manifestEndpoint=base,transitioning=false,runtimeOverride=null;
 if(!document.querySelector('link[data-twin-navigation]')){const css=document.createElement('link');css.rel='stylesheet';css.href='/static/css/model_navigation.css'+new URL(import.meta.url).search;css.dataset.twinNavigation='1';document.head.append(css);}
 root.dataset.importedActive='0';
 const history=[],abort=new AbortController(),scene=new THREE.Scene(),camera=new THREE.PerspectiveCamera(45,1,.1,100000),center=new THREE.Vector3();let distance=30,angle=.6,pitch=.55,zUp=false;
 const host=root.querySelector('#wsImportedScene'),status=root.querySelector('#wsSceneStatus'),tree=root.querySelector('#wsSceneTree'),toggle=root.querySelector('#wsSceneToggle'),layers=root.querySelector('#wsSceneLayers');
 const draco=new DRACOLoader();draco.setDecoderPath(new URL('../vendor/three/addons/libs/draco/',import.meta.url).href);const loader=new GLTFLoader().setDRACOLoader(draco);
 const controls=toggle.parentElement,nav=document.createElement('div');nav.className='twin-model-navigation';nav.hidden=true;
 const levelRail=levelNavigator(host.parentElement,id=>focus(id?model.getObjectByProperty('uuid',id):entryObject));
 const back=document.createElement('button'),home=document.createElement('button'),enter=document.createElement('button'),crumb=document.createElement('nav');
 back.type=home.type=enter.type='button';back.textContent='返回上一级';home.textContent='回到入口';enter.textContent='进入选中对象';crumb.setAttribute('aria-label','模型浏览路径');nav.append(back,home,enter,crumb);controls.append(nav);

 const picker=document.createElement('select'),apply=document.createElement('button'),sceneOptions=document.createElement('details'),sceneOptionsTitle=document.createElement('summary');sceneOptions.className='twin-scene-options';sceneOptionsTitle.textContent='场景设置';sceneOptions.append(sceneOptionsTitle,picker,apply);controls.insertBefore(sceneOptions,status);picker.id='wsSceneVersion';picker.setAttribute('aria-label','已发布场景模型');picker.title='选择已发布模型进行预览';apply.id='wsSceneApply';apply.textContent='设为大屏默认';apply.type='button';apply.hidden=true;
 const compact=target==='twin';
 function sceneTitle(){
  if(!compact)return;
  const v=data?.version;
  sceneOptionsTitle.textContent=v&&!host.hidden?v.asset_name+' · '+v.version_no+(manifestEndpoint!==base&&!history.length?' · 预览':''):'场景设置';
  sceneOptionsTitle.title='切换场景与设置默认模型';
 }
 if(compact){
  const panel=document.createElement('div');
  panel.className='scene-popover';
  panel.append(picker,apply,toggle,status);
  sceneOptions.append(panel);
  document.addEventListener('click',e=>{if(!sceneOptions.contains(e.target))sceneOptions.open=false;},{signal:abort.signal});
  document.addEventListener('keydown',e=>{
   if(e.key==='Escape'&&sceneOptions.open){sceneOptions.open=false;sceneOptionsTitle.focus();}
  },{signal:abort.signal});
  document.addEventListener('twin:locate-machine',e=>{
   if(host.hidden||!entryObject||demo.open||trajectory.open)return;
   const code=e.detail?.code;
   const state=code&&lastStates.find(s=>s.business?.kind==='machine'&&s.business.code===code);
   if(!state)return;
   let found;
   entryObject.traverse(o=>{if(!found&&component(o)?.id===state.id)found=o;});
   if(found)focus(found);
  },{signal:abort.signal});
 }
 let optionsBusy=false,canManage=false;
 async function json(endpoint,options={}){const response=await fetch(endpoint,{signal:abort.signal,credentials:'same-origin',cache:'no-store',...options});const raw=await response.json();if(!response.ok)throw Error(raw.message||raw.detail||'场景请求失败');return raw.data??raw;}
 async function refreshOptions(){if(disposed||optionsBusy)return;optionsBusy=true;try{const payload=await json(base+'options/');if(disposed)return;const value=picker.value||String(data?.version?.id||payload.current_version_id||'');picker.replaceChildren(new Option('选择已发布的场景模型',''));for(const row of payload.items)picker.add(new Option(row.name+' · '+row.version_no,row.id));if([...picker.options].some(o=>o.value===value))picker.value=value;canManage=payload.can_manage;apply.hidden=!canManage;apply.disabled=!picker.value;picker.disabled=!payload.items.length;if(!payload.items.length)picker.options[0].textContent='暂无已发布场景，请先在画布生成并发布';}catch(e){status.textContent='场景列表读取失败：'+e.message;}finally{optionsBusy=false;}}
 picker.onchange=async()=>{const id=picker.value;if(!id)return;picker.disabled=true;apply.disabled=true;try{history.length=0;await load('/api/v1/twin/versions/'+id+'/scene/');status.textContent+=' · 预览中'+(canManage?'，点击「设为大屏默认」保存':'');}catch{}finally{picker.disabled=false;apply.disabled=!picker.value;}};

 apply.onclick=async()=>{if(!canManage||!picker.value)return;apply.disabled=true;try{const token=document.querySelector('meta[name="csrf-token"]')?.content;if(!token)throw Error('登录状态缺失，请刷新页面');await json(base+'publish/',{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':token},body:JSON.stringify({version_id:Number(picker.value),set_root:true,root_component_id:null})});history.length=0;await load(base);await refreshOptions();status.textContent+=' · 已设为默认场景';}catch(e){status.textContent='设置未完成：'+e.message;}finally{apply.disabled=!picker.value;}};
 const optionsTimer=setInterval(()=>{if(!document.hidden)refreshOptions();},15000);
 const info=document.createElement('pre');info.className='ws-component-data';
 const closeTree=document.createElement('button');
 closeTree.type='button';closeTree.textContent='关闭';
 closeTree.onclick=()=>{tree.hidden=true;layers.focus();};
 const tasks=document.createElement('p');tasks.className='ws-component-data';tasks.hidden=true;
 let taskCode='',taskReadAt=0,taskSequence=0;
 async function equipmentTasks(business){
  const code=business?.kind==='equipment'?business.code:'';
  if(!code){taskSequence++;taskCode='';tasks.hidden=true;tasks.textContent='';return;}
  if(taskCode===code&&Date.now()-taskReadAt<4500)return;
  if(taskCode!==code)tasks.textContent='正在读取作业任务…';
  tasks.hidden=false;taskCode=code;taskReadAt=Date.now();
  const request=++taskSequence;
  try{
   const result=await json('/api/v1/wms/tasks/?status=running&executor='+encodeURIComponent('wcs:'+code));
   if(disposed||request!==taskSequence)return;
   const rows=Array.isArray(result)?result:result.results;
   if(!Array.isArray(rows))throw Error();
   tasks.textContent=rows.length?rows.slice(0,3).map(t=>[
    t.task_type_display+' · '+t.task_no,t.source_no?'来源单号 '+t.source_no:'',
    [t.material_code,t.batch_no,t.quantity,t.unit].filter(Boolean).join(' '),
    t.from_location_code?'起点 '+t.from_location_code:'',t.to_location_code?'终点 '+t.to_location_code:''
   ].filter(Boolean).join('\n')).join('\n\n'):'暂无执行中的仓储任务';
  }catch{if(!disposed&&request===taskSequence)tasks.textContent='作业任务暂不可用，稍后自动重试。';}
 }
 const locate=document.createElement('button');
 locate.type='button';locate.hidden=true;locate.className='twin-constraint';
 nav.insertBefore(locate,crumb);
 let constraints=[];
 function showConstraints(){
  const indices=new Set(lastStates.filter(s=>s.business?.operations?.bottleneck===true&&!s.instance_key)
    .map(s=>s.node_index).filter(Number.isInteger));
  constraints=[];
  if(indices.size)entryObject.traverse(o=>{
   if(indices.has(loadedModel.parser.associations.get(o)?.nodes))constraints.push(o);
  });
  locate.hidden=!constraints.length;
  locate.textContent='定位瓶颈 · '+constraints.length;
 }
 locate.onclick=()=>{
  if(!constraints.length)return;
  const object=constraints[(constraints.indexOf(selectedObject)+1)%constraints.length];
  tree.hidden=false;focus(object);modelTree.select(object);
 };
 const positionInfo=document.createElement('p');positionInfo.className='ws-component-data';positionInfo.setAttribute('role','status');positionInfo.hidden=true;
 const simulationBadge=document.createElement('span');simulationBadge.className='twin-simulation-badge';simulationBadge.textContent='模拟设备位置';simulationBadge.setAttribute('role','status');simulationBadge.hidden=true;controls.insertBefore(simulationBadge,layers);
 let positionSequence=0,positionCode='',positionPending=false,positionLast=0;
 let motionBusy=false,motionFrame=0,motionSequence=0,positionPoll,lastPoll=-Infinity;const motionEntries=new Map();
 function restoreMotion(){motionSequence++;lastPoll=-Infinity;cancelAnimationFrame(motionFrame);motionFrame=0;for(const [o,e] of motionEntries)if(o.parent)o.position.copy(e.original);motionEntries.clear();simulationBadge.hidden=true;if(renderer)draw();}
 function animateMotion(){motionFrame=0;if(disposed||!model)return;let moving=false,now=performance.now();for(const [o,e] of motionEntries){if(!o.parent)continue;if(now>=e.expiry)e.target.copy(e.original);const t=Math.min(1,Math.max(0,(now-e.started)/500));o.position.lerpVectors(e.start,e.target,t);if(t<1)moving=true;}draw();if(moving)motionFrame=requestAnimationFrame(animateMotion);}
 async function updateMotion(){if(disposed||trajectory.open||demo.open||motionBusy||!model||host.hidden||document.hidden||
   performance.now()-lastPoll<850||root.querySelector('#topoView:not([hidden])'))return;const nodes=(data?.version?.scene_document?.nodes||[]).filter(n=>n.position_mapping?.enabled===true&&typeof n.position_mapping.source==='string'&&Array.isArray(n.position_mapping.offset));if(!nodes.length){if(motionEntries.size)restoreMotion();return;}lastPoll=performance.now();motionBusy=true;const current=++motionSequence,modelAtStart=model,loadSeq=sequence;try{const response=await fetch('/api/v1/wcs/equipments/positions/',{signal:abort.signal,credentials:'same-origin',cache:'no-store'});if(!response.ok)throw Error('位置读取失败');const payload=await response.json();if(disposed||current!==motionSequence||model!==modelAtStart||sequence!==loadSeq)return;const rows=Array.isArray(payload.data)?payload.data:[],ttl=Number(payload.ttl_seconds),objects=new Map();model.traverse(o=>{if(o.userData.canvas_id)objects.set(o.userData.canvas_id,o);});const now=performance.now(),keep=new Set();scene.updateMatrixWorld(true);for(const node of nodes){const o=objects.get(node.id),c=o&&component(o),state=lastStates.find(s=>s.id===c?.id),business=state?.business,config=node.position_mapping;if(!o||!o.parent||business?.kind!=='equipment'||typeof business.code!=='string')continue;keep.add(o);let entry=motionEntries.get(o);if(!entry){entry={original:o.position.clone(),start:o.position.clone(),target:o.position.clone(),started:now,expiry:now};motionEntries.set(o,entry);}const point=rows.find(x=>x.code===business.code&&x.source===config.source),offset=config.offset;const valid=point&&offset.length===3&&offset.every(Number.isFinite)&&[point.x,point.y,point.z,point.age_seconds].every(v=>typeof v==='number'&&Number.isFinite(v))&&point.age_seconds>=0&&Number.isFinite(ttl)&&point.age_seconds<ttl&&Number.isFinite(Date.parse(point.ts))&&[point.x+offset[0],point.y+offset[1],point.z+offset[2]].every(v=>Number.isFinite(v)&&Math.abs(v)<=10000);entry.simulated=!!(valid&&point.source==='sim');entry.start.copy(o.position);entry.started=now;if(valid){const dest=new THREE.Vector3(point.x+offset[0],point.y+offset[1],point.z+offset[2]);entry.target.copy(o.parent.worldToLocal(dest));entry.expiry=now+Math.max(0,(ttl-point.age_seconds)*1000);}else{entry.target.copy(entry.original);entry.expiry=now+501;}}for(const [o,e] of motionEntries)if(!keep.has(o)){o.position.copy(e.original);motionEntries.delete(o);}simulationBadge.hidden=![...motionEntries.values()].some(e=>e.simulated&&e.expiry>now);if(!motionFrame&&[...motionEntries].some(([o,e])=>o.position.distanceToSquared(e.target)>1e-12)){
   motionFrame=requestAnimationFrame(animateMotion);
  }}catch(e){if(!disposed&&current===motionSequence){simulationBadge.hidden=true;for(const [o,entry]of motionEntries){entry.start.copy(o.position);entry.target.copy(entry.original);entry.started=performance.now();entry.expiry=entry.started+501;}if(!motionFrame&&[...motionEntries].some(([o,e])=>o.position.distanceToSquared(e.target)>1e-12)){
   motionFrame=requestAnimationFrame(animateMotion);
  }}}finally{motionBusy=false;}}

 async function showEquipmentPosition(business){
  const code=business?.kind==='equipment'&&typeof business.code==='string'?business.code:'';
  if(!code){positionSequence++;positionCode='';positionInfo.hidden=true;positionInfo.textContent='';return;}
  positionInfo.hidden=false;
  if(code!==positionCode){positionCode=code;positionSequence++;positionPending=false;positionLast=0;positionInfo.textContent='正在读取设备位置…';}
  if(positionPending||Date.now()-positionLast<5000)return;
  const request=++positionSequence;positionPending=true;positionLast=Date.now();
  try{const response=await fetch('/api/v1/wcs/equipments/positions/',{signal:abort.signal,credentials:'same-origin',cache:'no-store'});if(!response.ok)throw Error('读取失败');const payload=await response.json();if(disposed||request!==positionSequence||positionCode!==code)return;
   const rows=Array.isArray(payload.data)?payload.data:[],point=rows.find(p=>p.code===code),ttl=Number(payload.ttl_seconds);
   const valid=point&&[point.x,point.y,point.z,point.age_seconds].every(v=>typeof v==='number'&&Number.isFinite(v))&&point.age_seconds>=0&&Number.isFinite(ttl)&&point.age_seconds<=ttl&&Number.isFinite(Date.parse(point.ts));
   if(!valid){positionInfo.textContent='设备位置暂无数据或已过期，模型保持原位。';return;}
   const rawSource=typeof point.source==='string'&&point.source.trim()?point.source.trim():'unknown';
   const source=({iot:'物联网采集',sim:'模拟',manual:'手动上报',unknown:'未标注'})[rawSource]||rawSource;
   const mapping=(data?.version?.scene_document?.nodes||[]).find(n=>n.id===selectedObject?.userData?.canvas_id)?.position_mapping;const note=mapping?.enabled===true?(mapping.source===rawSource?'已启用场景相对坐标映射':'上报来源不匹配，模型保持原位'):'未启用相对坐标映射，模型保持原位';
   positionInfo.textContent=`设备位置：X ${point.x}，Y ${point.y}，Z ${point.z} · 来源 ${source} · 上报 ${point.ts} · ${point.age_seconds} 秒前。${note}。`;
  }catch(e){if(!disposed&&request===positionSequence)positionInfo.textContent='设备位置暂不可用，模型保持原位。';}
  finally{if(request===positionSequence)positionPending=false;}
 }
 const asrsInfo=document.createElement('div'), rackInfo=document.createElement('p'), rackLink=document.createElement('a');
 asrsInfo.className='ws-component-data';
 rackLink.target='_blank';rackLink.rel='noopener';rackLink.textContent='查看立库与库位详情';
 let asrsSelected=null,asrsReadAt=0,asrsPending=null,activeRack=null,asrsCells=new Map(),slotOutline=null;
 const slotInput=document.createElement('input'),slotButton=document.createElement('button'),slotDetail=document.createElement('p'),rackReset=document.createElement('button');
 slotInput.type='search';slotInput.placeholder='输入库位编码';slotInput.setAttribute('aria-label','查询库位编码');slotInput.setAttribute('autocomplete','off');
 slotButton.type=rackReset.type='button';slotButton.textContent='定位库位';rackReset.textContent='查看整架';slotDetail.setAttribute('role','status');

 function clearRackOverlay(){
  asrsCells.clear();
  if(!activeRack)return;
  activeRack.removeFromParent();
  release(activeRack);
  activeRack.dispose();
  slotOutline=activeRack=null;
  draw();
 }
 function showSlot(zoom=false){
  const code=slotInput.value.trim(),entry=asrsCells.get(code);
  if(!entry){
   if(slotOutline){slotOutline.userData.userHidden=true;slotOutline.visible=false;draw();}
   slotDetail.textContent=code?'没有找到该库位，请检查编码。':'请输入库位编码。';
   return;
  }
  const {cell,layer,index}=entry,stock=cell.stock;
  const lines=[code+' · '+slotStates[cell.state],cell.row+' 排 '+cell.col+' 列 '+layer+' 层 '+cell.depth+' 深'];
  if(cell.damage_reason)lines.push('损坏原因 '+cell.damage_reason);
  if(stock){
   lines.push((stock.material_name||stock.material_code||'物料')+' · '+(stock.quantity??cell.qty??'')+' '+(stock.unit||''));
   if(stock.batch_no)lines.push('批次 '+stock.batch_no);
   if(stock.ref_no)lines.push('关联单据 '+stock.ref_no);
   if(stock.rows>1)lines.push('仅显示主货物，全部库存请查看库位详情。');
  }
  slotDetail.textContent=lines.join('\n');
  if(!slotOutline){
   slotOutline=new THREE.Box3Helper(new THREE.Box3(),0xf97316);
   slotOutline.material.depthTest=false;slotOutline.material.depthWrite=false;
   slotOutline.renderOrder=10;slotOutline.raycast=()=>{};
   activeRack.add(slotOutline);
  }
  const matrix=new THREE.Matrix4();
  activeRack.getMatrixAt(index,matrix);
  if(!activeRack.geometry.boundingBox)activeRack.geometry.computeBoundingBox();
  const box=slotOutline.box.copy(activeRack.geometry.boundingBox).applyMatrix4(matrix);
  slotOutline.userData.userHidden=false;slotOutline.visible=true;
  if(zoom){
   activeRack.updateWorldMatrix(true,false);
   const world=box.clone().applyMatrix4(activeRack.matrixWorld);
   world.getCenter(center);
   distance=Math.max(.1,world.getSize(new THREE.Vector3()).length()*3.2);
  }
  draw();
 }
 slotInput.oninput=()=>{slotDetail.textContent='';if(slotOutline){slotOutline.userData.userHidden=true;slotOutline.visible=false;draw();}};
 slotButton.onclick=()=>showSlot(true);
 slotInput.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();showSlot(true);}};
 rackReset.onclick=()=>{slotInput.value='';slotInput.oninput();focus(asrsSelected);};

 const controlHost=document.createElement('div'),controlPanel=deviceControlPanel(controlHost);
 const gisDisplay=publishedGIS({root,host,controls,tree,getModel:()=>model,getRenderer:()=>renderer,onSelect:id=>{let object;model?.traverse(o=>{if(o.userData.canvas_id===id)object=o;});if(object){selectedObject=object;tree.hidden=false;modelTree.select(object);componentInfo();}},onEnter:id=>{let object;model?.traverse(o=>{if(o.userData.canvas_id===id)object=o;});if(object)focus(object);},onView:mode=>{if(mode==='2.5d'){angle=.6;pitch=.55;if(focusObject)fitView(focusObject);}draw();},getFocus:()=>focusObject?.userData.canvas_id||null,getVisible:()=>{const ids=new Set();model?.traverse(o=>{if(!o.userData.canvas_id)return;if(focusObject?.userData.canvas_id){if(o!==focusObject&&o.parent!==focusObject)return;if(o===focusObject&&o.userData.canvas_kind!=='floor')return;}for(let p=o;p&&p!==scene;p=p.parent)if(!p.visible)return;ids.add(o.userData.canvas_id);});return ids;},getBounds:id=>{let object;model?.traverse(o=>{if(o.userData.canvas_id===id)object=o;});return object?new THREE.Box3().setFromObject(object):null;},render:draw});

 function release(object){object?.traverse(o=>{o.geometry?.dispose();for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[])){for(const v of Object.values(m))if(v?.isTexture)v.dispose();m.dispose();}});}
 let rackReady;
 const demo=sceneMotion({host,menu:sceneOptions,tree,controls,focus,current:()=>focusObject,
  prepare:async anchor=>{
   restoreMotion();behaviorEngine?.update([]);
   if(asrsPending){asrsPending.abort();asrsPending=null;asrsReadAt=0;}
   focus(anchor,true);controlPanel.select('');
   await rackReady;
  },
  render:draw,refit:fitView,resume:runtime,signal:abort.signal});
 let savedCamera;
 const trajectory=trajectoryView({host,menu:sceneOptions,scene,controls,signal:abort.signal,draw,fit:fitView,
  choices(){
   demo.stop();restoreMotion();tree.hidden=true;controlPanel.select('');
   savedCamera={center:center.clone(),angle,pitch,distance,automaticFit,zUp};
   const rows=[],doc=data?.version.scene_document;
   const mapped=(doc?.nodes||[]).filter(n=>n.position_mapping?.enabled);
   const byId=new Map(mapped.map(n=>[n.id,n]));
   entryObject.traverse(o=>{
    const node=byId.get(o.userData.canvas_id);
    if(!node)return;
    const id=component(o)?.id,business=lastStates.find(s=>s.id===id)?.business;
    const layer=doc.gis?.layers?.find(l=>l.id===node.layer_id);
    if(business?.kind!=='equipment'||!business.code||(layer?.audience??layer?.visible)===false)return;
    const {source,offset}=node.position_mapping;
    rows.push({object:o,code:business.code,name:node.name+' · '+business.code,source,offset});
   });
   if(!mapped.length)rows.push({example:true,name:'示例转运车',offset:[0,0,0]});
   return rows;
  },
  prepare(choice){
   if(choice.example){model.visible=false;zUp=false;angle=.36;pitch=.72;}
   else{
    const o=choice.object;
    choice.visible=o.visible;
    // Keep hidden floors and user-disabled components hidden during playback.
    for(let parent=o;parent&&parent!==scene;parent=parent.parent){
     if(!parent.visible)throw Error('请先进入设备所在楼层并显示对应图层。');
    }
   }
  },
  restore(resume){
   if(!savedCamera)return;
   const c=savedCamera;savedCamera=null;
   model.visible=true;center.copy(c.center);angle=c.angle;pitch=c.pitch;distance=c.distance;automaticFit=c.automaticFit;zUp=c.zUp;
   finish.frame(center,distance);draw();
   if(resume)runtime();
  }});
 function draw(){if(!renderer||disposed)return;if(!demo.running&&!trajectory.group){gisDisplay.apply();model?.traverse(o=>{if(o.userData.navigationHidden)o.visible=false;});}const a=distance*Math.cos(pitch)*Math.sin(angle),b=distance*Math.sin(pitch),c=distance*Math.cos(pitch)*Math.cos(angle);camera.up.set(0,zUp?0:1,zUp?1:0);camera.position.set(center.x+a,center.y+(zUp?c:b),center.z+(zUp?b:c));camera.lookAt(center);renderer.render(scene,camera);}
 function active(show){root.dataset.importedActive=show?'1':'0';host.hidden=!show;sceneOptions.querySelector('#openTrajectory').hidden=!show;sceneTitle();if(compact)sceneOptions.open=false;tree.hidden=true;nav.hidden=!show;toggle.textContent=show?'切回'+fallback:'查看发布场景';toggle.setAttribute('aria-pressed',String(show));if(show)root.dispatchEvent(new Event('wsimportedscene'));else if(target==='warehouse')window.WmsScreen?.mount();}
 function index(object){for(let o=object;o&&o!==scene;o=o.parent){const i=loadedModel?.parser.associations.get(o)?.nodes;if(i!==undefined)return i;}return null;}
 function component(object){const placement=placementObject(object);if(placement){const p=placement.userData.twinPlacement;return {id:'placement:'+p.id,instance_key:p.id,name:p.name,node_index:null,detail_version_id:p.model_version_id};}const i=index(object);return data?.version.components.find(c=>c.node_index===i);}
 function title(object){return object?.userData.twinNavigation?.label||object?.userData.cad_name||object?.name||data?.version.asset_name||'整体模型';}
 function detailId(object){const c=component(object);const id=lastStates.find(s=>s.id===c?.id)?.detail_version_id??c?.detail_version_id;return id===data?.version.id?null:id;}
 async function showAsrs(){
  const anchor=selectedObject,node=anchor?.userData?.canvas_id,snapshot=data?.version?.asrs_snapshots?.[node];
  if(asrsSelected!==anchor||!snapshot){
   asrsPending?.abort();asrsPending=null;
   asrsSelected=snapshot?anchor:null;asrsReadAt=0;
   clearRackOverlay();asrsInfo.replaceChildren();
   slotInput.value='';slotDetail.textContent='';
   if(!snapshot)return;
   rackLink.href='/app/asrs-3d/?library='+encodeURIComponent(snapshot.library);
   rackInfo.textContent='正在读取立库数据…';
   asrsInfo.append(rackInfo,rackLink);
  }
  // The runtime ticks every five seconds. Refresh larger slot grids every other tick.
  if(asrsPending||Date.now()-asrsReadAt<9500)return;
  asrsReadAt=Date.now();
  const request=asrsPending=new AbortController();
  try{
   const spec=data.version.scene_document?.nodes?.find(n=>n.id===node);
   const result=await readWarehouseGrid(snapshot,spec,path=>json(path,{signal:request.signal}));
   if(disposed||request!==asrsPending)return;
   if(!activeRack||!updateRackSlots(activeRack,result.grid)){
    clearRackOverlay();
    activeRack=makeRackSlots(spec,snapshot,result.grid);
    if(!activeRack)throw Error('立库模型尺寸无效，请检查画布参数并发布。');
    anchor.add(activeRack);
   }
   asrsCells=result.slots;
   rackInfo.textContent=rackSummary(result);
   if(!asrsInfo.contains(slotInput))asrsInfo.append(slotInput,slotButton,rackReset,slotDetail);
   if(slotDetail.textContent&&slotInput.value.trim())showSlot();
   else draw();
  }catch(e){
   if(disposed||request!==asrsPending)return;
   clearRackOverlay();
   rackInfo.textContent='立库数据读取失败：'+e.message;
   asrsInfo.replaceChildren(rackInfo,rackLink);
  }finally{if(request===asrsPending)asrsPending=null;}
 }
 function componentInfo(){rackReady=showAsrs();const isAsrs=!!data?.version?.asrs_snapshots?.[selectedObject?.userData?.canvas_id],c=component(selectedObject),state=lastStates.find(s=>s.id===c?.id);showEquipmentPosition(state?.business);equipmentTasks(state?.business);controlPanel.select(state?.device_code||'');const labels={running:'运行状态',fault:'故障',online:'在线',occupied:'有库存',available:'可入库',locked:'锁定',estop:'急停',status:'状态',utilization_rate:'利用率'};const lines=[title(selectedObject),roles[state?.navigation?.role||selectedObject?.userData.twinNavigation?.role]||'模型组件'];if(state){if(state.business)lines.push('关联：'+(state.business.name||state.business.code));else if(state.device_code)lines.push('IoT设备：'+state.device_code);const ops=state.business?.operations;
   if(ops){
    if(ops.summary)lines.push(ops.summary);
    for(const order of (ops.orders||[]).slice(1)){
     lines.push([order.wo_no,order.dispatch_no,order.step_name,order.status_label].filter(Boolean).join(' · '),
      '已完工 '+order.done_qty+' / '+order.plan_qty+(order.progress_pct==null?'':' · '+order.progress_pct+'%'));
    }
   }
   const values=Object.entries(state.values||{});for(const [key,point]of values)lines.push((labels[key]||point.label||key)+'：'+componentReading(point,key));if(!isAsrs&&!state.business&&!state.device_code)lines.push((state.navigation?.role||selectedObject?.userData.twinNavigation?.role)==='location'?'尚未关联 WMS 库位，请在模型资产中配置':'尚未关联实时设备');}else if(!isAsrs)lines.push('尚未配置实时数据');info.textContent=selectedObject?lines.join('\n'):'选择设备查看属性与实时数据';enter.disabled=!selectedObject;if(compact)enter.hidden=!selectedObject||(selectedObject===focusObject&&!detailId(selectedObject));enter.textContent=detailId(selectedObject)?'进入精细模型':'进入选中对象';}
 function path(object){const result=[];for(let p=object;p&&p!==scene;p=p.parent){result.unshift(p);if(p===entryObject)break;}return result;}
 function breadcrumbs(){crumb.replaceChildren();const chain=path(focusObject);for(const object of chain){const button=document.createElement('button');button.type='button';const role=roles[object.userData.twinNavigation?.role];button.textContent=(role?role+' · ':'')+title(object);button.onclick=()=>focus(object);crumb.append(button);}back.disabled=focusObject===entryObject&&!history.length;if(compact){back.hidden=crumb.hidden=back.disabled;home.hidden=chain.length<3&&!history.length;sceneTitle();}const building=chain.find(o=>o.userData.twinNavigation?.role==='building'),floor=chain.find(o=>o.userData.twinNavigation?.role==='floor'),parent=building||entryObject,children=parent.children.filter(o=>building?o.userData.twinNavigation?.role==='floor':o.userData.twinNavigation?.role==='building');levelRail.update(children.map(o=>({id:o.uuid,name:title(o),elevation:building?o.userData.canvas_elevation:null})),floor?.uuid||(!building?'':focusObject.uuid));}
 function focus(object,simulation=false){if(!object)return;if(!simulation){trajectory.stop(false);demo.stop(false);}let inside=false;for(let p=object;p;p=p.parent)if(p===entryObject){inside=true;break;}if(!inside)return;focusObject=object;selectedObject=object;const keep=new Set();object.traverse(o=>keep.add(o));for(let p=object;p;p=p.parent)keep.add(p);model.traverse(o=>{o.userData.navigationHidden=!keep.has(o);o.visible=keep.has(o)&&!o.userData.userHidden;});
  // A canvas level shows its immediate children. Entering a building hides its
  // shell, keeping the workshop and device view unobstructed.
  if(object.userData.canvas_id&&object.children.some(c=>c.userData.canvas_id)){for(const child of object.children){if(child.userData.canvas_id){for(const nested of child.children)if(nested.userData.canvas_id&&child.userData.canvas_kind!=='asrs'){nested.userData.navigationHidden=true;nested.visible=false;}}else if(!['floor','asrs'].includes(object.userData.canvas_kind)){child.userData.navigationHidden=true;child.visible=false;}}}
  breadcrumbs();componentInfo();gisDisplay.scope(true);fitView(object);draw();}
 // Frame visible geometry in camera space. Hidden floors and entry shells must
 // not pull the camera away from the selected machines.
 let automaticFit=true;
 function fitView(object){
  automaticFit=true;
  object.updateWorldMatrix(true,true);
  const bounds=new THREE.Box3(),points=[],box=new THREE.Box3();
  object.traverseVisible(o=>{
   if(!o.isMesh||o.userData.navigationHidden)return;
   if(demo.group){
    let child=o;
    while(child.parent&&child.parent!==object)child=child.parent;
    if(child!==demo.group&&child.userData.twinNavigation?.role!=='device')return;
   }
   const source=o.isInstancedMesh?o:o.geometry;
   if(!source.boundingBox)source.computeBoundingBox();
   if(!source.boundingBox||source.boundingBox.isEmpty())return;
   box.copy(source.boundingBox).applyMatrix4(o.matrixWorld);
   bounds.union(box);
   for(const x of [box.min.x,box.max.x])for(const y of [box.min.y,box.max.y])for(const z of [box.min.z,box.max.z])points.push(new THREE.Vector3(x,y,z));
  });
  if(trajectory.group===object&&trajectory.asset){
   const equipmentBox=new THREE.Box3().setFromObject(trajectory.asset);
   if(!equipmentBox.isEmpty()){
    bounds.union(equipmentBox);
    for(const x of [equipmentBox.min.x,equipmentBox.max.x])for(const y of [equipmentBox.min.y,equipmentBox.max.y])
     for(const z of [equipmentBox.min.z,equipmentBox.max.z])points.push(new THREE.Vector3(x,y,z));
   }
  }
  if(!points.length)return;
  bounds.getCenter(center);
  const up=new THREE.Vector3(0,zUp?0:1,zUp?1:0);
  const view=new THREE.Vector3(Math.sin(angle)*Math.cos(pitch),Math.sin(pitch),Math.cos(angle)*Math.cos(pitch));
  if(zUp)view.set(view.x,view.z,view.y);
  const right=view.clone().cross(up).negate().normalize(),vertical=view.clone().cross(right);
  const aspect=(host.clientWidth||host.parentElement.clientWidth||1)/(host.clientHeight||host.parentElement.clientHeight||1);
  const half=Math.tan(camera.fov*Math.PI/360);
  const allowance=trajectory.open?trajectory.clearance:demo.running?demo.clearance:0;
  const reserve=Math.max(0,Math.min(.35,allowance/(host.clientHeight||1)-.08));
  const ty=half*(.80-reserve),tx=half*.80*aspect;
  let left=-Infinity,rightEdge=-Infinity,top=-Infinity,bottom=-Infinity;
  for(const point of points){
   point.sub(center);
   const x=point.dot(right),y=point.dot(vertical),z=point.dot(view);
   left=Math.max(left,z-x/tx);rightEdge=Math.max(rightEdge,z+x/tx);
   top=Math.max(top,z+y/ty);bottom=Math.max(bottom,z-y/ty);
  }
  distance=Math.max(.2,(left+rightEdge)/2,(top+bottom)/2);
  center.addScaledVector(right,(rightEdge-left)*tx/2).addScaledVector(vertical,(top-bottom)*ty/2-reserve*half*distance);
  finish.frame(center,distance);
 }
 async function runtime(){if(disposed||trajectory.open||demo.open||runtimeLoading||document.hidden||host.hidden||!runtimeEndpoint)return;runtimeLoading=true;const request=sequence,endpoint=runtimeEndpoint;try{const response=await fetch(endpoint,{signal:abort.signal,credentials:'same-origin'});if(!response.ok)throw Error('绑定数据读取失败');const rawState=await response.json();const state=rawState.data??rawState;if(disposed||trajectory.open||demo.open||request!==sequence)return;if((!runtimeOverride&&(state.version?.id!==data.version.id||(manifestEndpoint===base&&state.root_component_id!==data.root_component_id)||state.layout_revision!==data.version.layout_revision))||(runtimeOverride&&(state.version?.id!==runtimeOverride.versionId||state.layout_revision!==runtimeOverride.layoutRevision))){behaviorEngine.update([]);lastStates=[];showConstraints();componentInfo();if(manifestEndpoint===base){await load(base);}else{status.textContent='场景版本已更新，请重新选择模型';}return;}lastStates=runtimeOverride?(state.components||[]).filter(s=>s.instance_key===runtimeOverride.item.id):(state.components||[]);updateMotion();showConstraints();behaviorEngine.update(lastStates);gisDisplay.values(lastStates);componentInfo();sceneTitle();status.textContent=data.version.asset_name+' · '+data.version.version_no+' · '+lastStates.length+'个组件已配置'+(manifestEndpoint!==base&&!history.length?' · 预览中':'');}catch(error){if(!disposed&&!trajectory.open&&!demo.open&&request===sequence){behaviorEngine?.update([]);restoreMotion();lastStates=[];showConstraints();componentInfo();status.textContent='实时数据暂不可用，保留场景模型';if(compact)sceneOptionsTitle.textContent='数据暂不可用 · '+data.version.asset_name;}}finally{runtimeLoading=false;}}
 async function load(endpoint=base,restore=null){trajectory.stop(false);demo.stop(false);const request=++sequence;status.textContent='正在加载模型…';enter.disabled=true;try{
  const response=await fetch(endpoint,{signal:abort.signal,credentials:'same-origin'});if(!response.ok)throw Error('场景配置读取失败');const rawNext=await response.json();const next=rawNext.data??rawNext;if(disposed||request!==sequence)return;
  if(!next.version){clearInterval(positionPoll);demo.update(null,null);active(false);status.textContent='当前为'+fallback+' · 可在场景画布发布整场景';toggle.hidden=true;layers.disabled=true;nav.hidden=true;return;}
  const file=await fetch(next.version.render_url,{signal:abort.signal,credentials:'same-origin'});if(!file.ok)throw Error('模型文件不可用');const loaded=await loader.parseAsync(await file.arrayBuffer(),location.origin+'/');
  if(disposed||request!==sequence){release(loaded.scene);return;}
  await addPlacements(loaded.scene,loaded.parser.associations,next.version.components,restore?.runtimeOverride?[]:(next.version.placements||[]),['step','stp','iges','igs'].includes(next.version.job?.report?.source_format));if(disposed||request!==sequence){release(loaded.scene);return;}const previous=model;
  if(!renderer){renderer=new THREE.WebGLRenderer({alpha:true,antialias:true});renderer.setPixelRatio(Math.min(devicePixelRatio,2));host.append(renderer.domElement);finish=createFinish({renderer,scene});resize=new ResizeObserver(()=>{const w=host.clientWidth,h=host.clientHeight;if(!w||!h)return;renderer.setSize(w,h);camera.aspect=w/h;camera.updateProjectionMatrix();if(automaticFit&&focusObject)fitView(trajectory.group||focusObject);draw();});resize.observe(host);bindPointer();}
  trajectory.stop(false);demo.stop(false);restoreMotion();behaviorEngine?.dispose();clearRackOverlay();if(previous){scene.remove(previous);release(previous);}loadedModel=loaded;model=loaded.scene;data=next;manifestEndpoint=endpoint;runtimeOverride=restore?.runtimeOverride||null;lastStates=[];showConstraints();if(runtimeOverride){model.userData.twinPlacement=runtimeOverride.item;model.userData.twinNavigation={role:'device',label:runtimeOverride.item.name};}scene.add(model);selectedObject=null;
  const byIndex=new Map(data.version.components.map(c=>[c.node_index,c]));let entryId=restore?.entryId??data.root_component_id,focusId=restore?.focusId;
  entryObject=model;let restoredFocus=null;model.traverse(o=>{const c=byIndex.get(loaded.parser.associations.get(o)?.nodes);if(!o.userData.twinPlacement)o.userData.twinNavigation=c?.navigation||{};if(entryId!=null&&c?.id===entryId)entryObject=o;if(focusId!=null&&(c?.id===focusId||('placement:'+o.userData.twinPlacement?.id)===focusId))restoredFocus=o;});
  if(entryId==null&&!runtimeOverride){const sites=[];model.traverse(o=>{if(o.userData.canvas_id&&o.userData.twinNavigation?.role==='site')sites.push(o);});if(sites.length===1)entryObject=sites[0];}
  zUp=['step','stp','iges','igs'].includes(data.version.job?.report?.source_format);finish.apply(model,zUp);behaviorEngine=componentBehaviors(model,loaded.parser.associations,draw,zUp);
  clearInterval(positionPoll);
  if(data.version.scene_document?.nodes?.some(n=>n.position_mapping?.enabled)){
   positionPoll=setInterval(updateMotion,1000);
  }
  gisDisplay.load(data.version);demo.update(entryObject,data.version);modelTree=hierarchy(tree,entryObject,draw,o=>{selectedObject=placementObject(o)||o;componentInfo();},entryObject!==model,!!entryObject.userData.canvas_id);tree.querySelector('.hierarchy-tools').append(closeTree);tree.append(info,tasks,positionInfo,asrsInfo,controlHost);gisDisplay.layers();focus(restoredFocus||entryObject);
  runtimeEndpoint=runtimeOverride?runtimeOverride.endpoint:endpoint===base?base+'runtime/':'/api/v1/twin/versions/'+data.version.id+'/runtime/';if(endpoint===base&&[...picker.options].some(o=>o.value===String(data.version.id)))picker.value=String(data.version.id);toggle.hidden=false;layers.disabled=false;active(true);
  status.textContent=data.version.asset_name+' · '+data.version.version_no+' · 正在展示';runtime();
 }catch(error){if(!disposed&&request===sequence){status.textContent='模型未加载：'+error.message;if(!model)active(false);if(compact)sceneOptions.open=true;enter.disabled=!selectedObject;}throw error;}}
 async function enterSelected(){if(!selectedObject||transitioning)return;const detail=detailId(selectedObject);if(detail){transitioning=true;const frame={endpoint:manifestEndpoint,entryId:component(entryObject)?.id,focusId:component(focusObject)?.id,runtimeOverride};const p=placementObject(selectedObject);const override=p?{endpoint:runtimeEndpoint,versionId:runtimeOverride?.versionId||data.version.id,layoutRevision:runtimeOverride?.layoutRevision??data.version.layout_revision,item:p.userData.twinPlacement}:null;try{await load('/api/v1/twin/versions/'+detail+'/scene/',override?{runtimeOverride:override}:null);history.push(frame);breadcrumbs();}catch{/* Current scene is retained on a failed detail load. */}finally{transitioning=false;}}else focus(selectedObject);}
 function bindPointer(){renderer.domElement.onpointerdown=e=>{pointer={x:e.clientX,y:e.clientY,ox:e.clientX,oy:e.clientY};renderer.domElement.setPointerCapture(e.pointerId);};renderer.domElement.onpointermove=e=>{if(!pointer)return;automaticFit=false;angle-=(e.clientX-pointer.x)*.006;pitch=Math.max(-1.4,Math.min(1.4,pitch+(e.clientY-pointer.y)*.006));pointer.x=e.clientX;pointer.y=e.clientY;draw();};
  renderer.domElement.onpointerup=e=>{if(trajectory.open||demo.open){pointer=null;return;}if(pointer&&Math.hypot(e.clientX-pointer.ox,e.clientY-pointer.oy)<5){const box=renderer.domElement.getBoundingClientRect(),ray=new THREE.Raycaster();ray.setFromCamera(new THREE.Vector2((e.clientX-box.left)/box.width*2-1,-(e.clientY-box.top)/box.height*2+1),camera);const hit=ray.intersectObject(model,true).find(h=>{for(let o=h.object;o&&o!==scene;o=o.parent)if(!o.visible)return false;return true;});if(hit?.object?.userData?.asrsSlots&&Number.isInteger(hit.instanceId)){const cell=hit.object.userData.asrsSlots[hit.instanceId];if(cell){tree.hidden=false;slotInput.value=cell.code;showSlot();}pointer=null;return;}if(hit){let picked=hit.object;for(let o=picked;o&&o!==model;o=o.parent)if(o.userData.canvas_id){picked=o;break;}tree.hidden=false;modelTree.select(picked);}}pointer=null;};renderer.domElement.onpointercancel=()=>pointer=null;
  renderer.domElement.ondblclick=()=>{if(!trajectory.open&&!demo.open)enterSelected();};renderer.domElement.addEventListener('wheel',e=>{e.preventDefault();automaticFit=false;distance=Math.max(.01,Math.min(100000,distance*Math.exp(e.deltaY*.001)));draw();},{passive:false});}
 back.onclick=async()=>{if(transitioning)return;if(focusObject!==entryObject&&focusObject.parent){focus(focusObject.parent);return;}if(history.length){transitioning=true;const frame=history[history.length-1];try{await load(frame.endpoint,frame);history.pop();breadcrumbs();}catch{}finally{transitioning=false;}}};
 home.onclick=async()=>{if(transitioning)return;transitioning=true;try{if(manifestEndpoint!==base)await load(base);else focus(entryObject);history.length=0;breadcrumbs();}catch{}finally{transitioning=false;}};enter.onclick=enterSelected;
 toggle.onclick=()=>{if(model){active(host.hidden);demo.update(host.hidden?null:entryObject,data?.version);if(data?.version)status.textContent=data.version.asset_name+' · '+data.version.version_no+(host.hidden?'（点「查看发布场景」切换）':' · 正在展示');}};layers.onclick=()=>{if(model&&!host.hidden)tree.hidden=!tree.hidden;};
 refreshOptions();load().catch(()=>{});timer=setInterval(runtime,5000);
 return()=>{trajectory.dispose();demo.dispose();restoreMotion();disposed=true;asrsPending?.abort();clearRackOverlay();sequence++;controlPanel.dispose();gisDisplay.dispose();levelRail.dispose();clearInterval(positionPoll);clearInterval(timer);clearInterval(optionsTimer);abort.abort();draco.dispose();sceneOptions.remove();simulationBadge.remove();resize?.disconnect();behaviorEngine?.dispose();release(model);finish?.dispose();renderer?.dispose();host.replaceChildren();nav.remove();root.dataset.importedActive='0';};
}
