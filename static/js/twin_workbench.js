import {releaseCheckLines,screenLabels,screenRelease} from './twin_release_checks.js';
import {sceneEditor} from './scene_editor.js';
import {applyLayers3D} from './scene_gis_shared.js';
import {placementControls} from './twin_placements.js';
import * as THREE from 'three';
import { GLTFLoader } from '../vendor/three/addons/loaders/GLTFLoader.js';
/* Draco 解码器（2026-10-28）：GLB 若用 Draco 压缩（上传时的可选开关），
   没有它 GLTFLoader 会直接报 "no DRACOLoader instance provided"。
   解码器与 three 一起放在本地 vendor —— 厂区内网可能离线，不许引 CDN。 */
import { DRACOLoader } from '../vendor/three/addons/loaders/DRACOLoader.js';
import { call, esc, ui } from './runtime_client.js';
import {profileEditor} from './twin_profile_editor.js';
import {hierarchy} from './model_hierarchy.js';
import {componentEditor} from './component_binding_editor.js';
import {batchControls} from './component_batch.js';
import {generationControls} from './twin_generation.js';
/* GLTFLoader 单例：Draco 解码器要复用（它内部维护 worker 池，每次新建都要重新
   下载 wasm 并起 worker；连续预览几个模型会明显卡顿）。 */
let _gltfLoader = null;
function gltfLoader() {
  if (_gltfLoader) return _gltfLoader;
  const draco = new DRACOLoader();
  /* decoderPath 用 import.meta.url 推出来，不写死 /static：
     换部署路径（子目录部署）时写死的那份会 404，而且只在控制台报一句。 */
  draco.setDecoderPath(new URL('../vendor/three/addons/libs/draco/', import.meta.url).href);
  _gltfLoader = new GLTFLoader().setDRACOLoader(draco);
  return _gltfLoader;
}

/* ⚠ 这个 `export` 必须紧贴 `async function mount` ——
   2026-10-28 事故：我把上面的单例插在 `export` 和 `async function` 之间，
   文件变成 `export let _gltfLoader = ...` + 一个没有 export 的 mount，
   整页报 `module.mount is not a function`，左侧组件库/模板全空（因为根本没挂载）。
   插代码前先看清 `export` 是不是和它的声明连在一起。 */
export async function mount(root, initialAsset='') {
const {notice,action}=ui(root);const $=id=>root.querySelector('[id="'+id+'"]')||document.querySelector('#previewPanel.preview-expanded [id="'+id+'"]');
if(!root.isConnected)return;
const API='/api/v1/twin';
const canWrite=root.dataset.canWrite!=='0';
let importCaps=null, uploading=false;
let generator=null,placementEditor=null;
let importToCanvas=false;
const tools=$('assetTools');
async function closeTools(){if(!canLeave())return;tools.close();if(importToCanvas){importToCanvas=false;assetId=String(canvasEditor.assetId||'');await loadAssets();}}
$('assetToolsClose').onclick=()=>closeTools().catch(e=>notice(e.message,true));tools.addEventListener('cancel',e=>{e.preventDefault();closeTools().catch(e=>notice(e.message,true));});
/* ---------- 「导入模型」弹窗：header 当拖动条（2026-10-28）----------
   用户原话："导入模型 的页面 位置要在中间，并支持移动；现在在左上方，且不可移动"。
   "在左上方"的根因不在 JS，而在 CSS：全局重置 `* {margin:0}` 压掉了浏览器给
   `dialog` 的 `margin:auto`（改前实测 margin 计算值 0px、rect {0,0}，见
   runtime_workbench.css 的 .asset-tools 注释）。居中已经写回 CSS，这里只管拖动。
   四条设计取舍：
   ① **首次拖动才转内联坐标**：不拖就一直是 CSS 的居中盒子，窗口缩放自动跟着居中；
      一开拖就把当前 rect 固化成 inline left/top 且 margin 归零 ——
      否则 margin:auto 与 left/top 同时存在是 over-constrained，盒子会先跳一下。
   ② clamp 用"至少留 KEEP 宽 / 整条 header 可见"，不是"完全不许出视口"：
      1280 宽的弹窗在 1280 视口里完全不许出界 = 横向一点也拖不动，手感是坏的；
      但 header 绝不许可拖到视口上边界之外 —— 那是"拖没了找不回来"的经典事故。
   ③ **不记忆位置**：每次打开都居中。上次拖到副屏、这次副屏没接，弹窗就丢了。
      做法是监听 dialog 的 close 事件清内联，而不是在每个 showModal() 前各清一遍
      （showModal 有四处调用点，早晚漏一个）。
   ④ 双击 header 复位；键盘步长与本文件 .se-resizer 一致（方向键 ±16、Shift ±4）。
      触摸屏没有 hover，所以拖动手势必须是真手势（pointer 事件 + touch-action:none），
      不能只靠 cursor:move 暗示。 */
function bindDialogDrag(dialog){
 const header=dialog.querySelector('.asset-tools-header');
 if(!header)return;
 const KEEP=160;                     // 横向至少留 160px 可见（够看到标题与关闭按钮）
 header.tabIndex=0;                  // 键盘可达
 header.title='拖动可移动窗口 · 双击回到居中 · 方向键微调';
 const clampPosition=(left,top)=>{
   const rect=dialog.getBoundingClientRect(),vw=innerWidth,vh=innerHeight;
   return {left:Math.max(-Math.max(0,rect.width-KEEP),Math.min(vw-KEEP,left)),
           top:Math.max(0,Math.min(Math.max(0,vh-rect.height),top))};
 };
 const freeFromCentering=()=>{       // 居中盒子 → 内联坐标（只做一次）
   if(dialog.style.left)return;
   const rect=dialog.getBoundingClientRect();
   dialog.style.position='fixed';dialog.style.margin='0';
   dialog.style.right='auto';dialog.style.bottom='auto';
   dialog.style.left=rect.left+'px';dialog.style.top=rect.top+'px';
 };
 const move=(left,top)=>{const p=clampPosition(left,top);dialog.style.left=p.left+'px';dialog.style.top=p.top+'px';};
 const reset=()=>{for(const p of ['left','top','right','bottom','margin'])dialog.style.removeProperty(p);};
 let dragging=false,originX=0,originY=0,startLeft=0,startTop=0;
 header.addEventListener('pointerdown',ev=>{
   if(ev.target.closest('button'))return;          // 点关闭按钮不是要拖
   if(ev.pointerType==='mouse'&&ev.button!==0)return;
   freeFromCentering();
   const rect=dialog.getBoundingClientRect();
   dragging=true;originX=ev.clientX;originY=ev.clientY;startLeft=rect.left;startTop=rect.top;
   dialog.classList.add('is-dragging');
   try{header.setPointerCapture(ev.pointerId);}catch(e){/* 老浏览器没有，忽略 */}
   ev.preventDefault();                            // 防止拖动时选中文字/触发原生拖拽
 });
 header.addEventListener('pointermove',ev=>{
   if(!dragging)return;
   move(startLeft+(ev.clientX-originX),startTop+(ev.clientY-originY));
 });
 const finish=ev=>{
   if(!dragging)return;
   dragging=false;dialog.classList.remove('is-dragging');
   try{header.releasePointerCapture(ev.pointerId);}catch(e){}
 };
 header.addEventListener('pointerup',finish);
 header.addEventListener('pointercancel',finish);
 header.addEventListener('dblclick',reset);
 header.addEventListener('keydown',ev=>{
   if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(ev.key))return;
   ev.preventDefault();
   const step=ev.shiftKey?4:16,rect=dialog.getBoundingClientRect();
   freeFromCentering();
   move(rect.left+(ev.key==='ArrowRight'?step:ev.key==='ArrowLeft'?-step:0),
        rect.top+(ev.key==='ArrowDown'?step:ev.key==='ArrowUp'?-step:0));
 });
 /* 关闭即复位：保证"每次打开都在中间"（不做跨会话/跨次位置记忆） */
 dialog.addEventListener('close',reset);
}
bindDialogDrag(tools);
const canvasEditor=sceneEditor(root,{canWrite,getAsset:()=>assetId,onSaved:data=>{assetId=String(data.asset_id);if(![...$('asset').options].some(o=>o.value===assetId))$('asset').add(new Option(data.document.name+' · 草稿',assetId));$('asset').value=assetId;describeAsset();},onProject:async id=>{if(!canLeave())throw Error('请先保存组件配置');editor.saved();assetId=String(id||'');$('assetSearch').value='';await loadAssets();},onTool:async kind=>{
 if(!canLeave())throw Error('请先保存组件配置');importToCanvas=kind==='import';
 if(importToCanvas){await $('startImport').onclick({currentTarget:$('startImport')});$('modelScope').value='scene';$('modelScope').onchange();$('target').closest('details').open=false;$('assetToolsTitle').textContent='导入模型 · 转换后加入画布';}
 else{assetId=String(canvasEditor.assetId||'');if(!assetId)throw Error('请先添加组件并保存画布');await loadAssets();if(kind==='profile'&&(!selected||!selected.import_confirmed))throw Error('请先生成并确认导入，再配置模型内部组件；画布组件可直接在右侧配置');stage(kind==='profile'?'profile':'bind');$('assetToolsTitle').textContent=kind==='profile'?'模型内部组件（高级）':'当前画布 · 版本与发布';if(kind==='publish'){const draft=await call(API+'/assets/'+assetId+'/editor/');const document=draft.document||{},nodes=document.nodes||[],layers=document.gis?.layers||[];const unbound=nodes.filter(n=>n.navigation?.role==='device'&&!n.binding).length,hidden=layers.filter(l=>l.visible===false).length;const status=!draft.compiled_version_id?'画布尚未生成模型版本，请先生成。':draft.compiled_revision!==draft.revision?'画布有未生成的修改。下方版本不包含这些修改，请生成新版本后发布。':'当前画布已生成模型，请选择需要预览、确认或发布的版本。';$('publishSummary').textContent=status+(unbound?` ${unbound} 个设备未关联数据，可在画布选择设备配置。`:'')+(hidden?` ${hidden} 个图层已隐藏，请检查展示需要。`:'');}}
 tools.showModal();
},onCompiled:async data=>{
 /* 「生成并预览」点完的落点（2026-10-28 改）。
    改前最后一句是 stage('import')：左栏切到整张上传表单，用户看到的
    "和刚才点导入新模型一样"，还会以为生成失败了。现在切到精简的
    data-stage="result"（结果摘要 + 确认导入 + 去配置组件）。
    ⚠ 顺序是有讲究的：先 adoptPrepared（登记 staging 资产 + 记住 pendingVersionId），
      再 loadAssets（刷新资产下拉、版本表拿到新行），然后立刻切阶段，
      最后才 await 预览。实测 compile 接口 + loadAssets 一共只花 144ms，
      而转换要 3 秒级 —— 阶段必须在"等转换"之前就切好，
      否则用户盯着旧界面等，看起来就是"点了没反应"。 */
 importToCanvas=false;
 adoptPrepared(data);
 const compiledId=data.version?.id;
 releaseVersion=null;
 releaseSession=null;
 $('releaseNow').textContent='确认审核并发布';
 $('releaseNow').disabled=true;
 $('releaseCheck').textContent='正在准备当前版本…';
 $('releaseProgress').textContent='';
 $('viewTwin').hidden=$('viewWarehouse').hidden=true;
 choose($('releaseTarget'),'twin');
 $('warehouseEntryLabel').hidden=true;
 renderResult(data.version);
 await loadAssets();
 stage('result');
 $('assetToolsTitle').textContent='场景预览与发布';
 if(!tools.open)tools.showModal();
 notice('画布已生成版本，正在准备预览…');
 await awaitCompiledPreview(compiledId);
}});
function checkFile(){
 const file=$('modelFile').files[0];let error='';
 if(file&&importCaps){
  const ext=file.name.split('.').pop().toLowerCase();
  if(![...importCaps.formats,...importCaps.cad_formats].includes(ext))error='当前不支持此格式直接导入，请按「轻量化参数与格式说明」先转换。';
  else if(file.size>importCaps.max_upload_mb*1024*1024)error=`文件 ${(file.size/1024/1024).toFixed(1)}MB，超过当前 ${importCaps.max_upload_mb}MB 上限；请先减面、缩小贴图并导出 GLB，或联系管理员调整上限。`;
 }
 $('modelFile').setCustomValidity(error);
 $('fileHelp').textContent=error||(file?`已选择 ${(file.size/1024/1024).toFixed(1)}MB；上传后在后台转换。`:'');
 $('fileHelp').classList.toggle('error',!!error);
 $('uploadSubmit').disabled=!canWrite||!importCaps||![...importCaps.formats,...importCaps.cad_formats].length||uploading||!!error;
 return error;
}
let nodes=[], assetSequence=0, modelTree=null, zUp=false, activeComponent=null, loadedModel=null, componentSequence=0;
const editor=profileEditor(root,canWrite);
function canLeave(){return editor.canLeave()&&(!placementEditor||placementEditor.canLeave());}
const dataEditor=componentEditor(root,canWrite,()=>editor.changed());
const batch=batchControls(root,canWrite,()=>selected,()=>canLeave(),async()=>{wholeTarget();const data=await call(API+'/assets/'+assetId+'/versions/');editor.load(data.properties,data.behaviors);notice('批量配置已保存；选择组件可检查结果，两端展示共用此配置。');});
function wholeTarget(){placementEditor?.clearSelection();modelTree?.clearSelection();$('selectedComponent').textContent='组件：未选择';componentSequence++;activeComponent=null;dataEditor.clear();$('componentDataPanel').hidden=true;$('profileTarget').textContent='当前配置：整体资产';}
function selectComponent(object){
 if(!canLeave())return false;editor.saved();if(placementEditor?.selectObject(object))return;placementEditor?.clearSelection();
 const index=loadedModel?.parser.associations.get(object)?.nodes;
 const component=selected?.components?.find(c=>c.node_index===index);
 $('selectedComponent').textContent='组件：'+(object.userData.cad_name||object.name);
 if(!component){notice('该版本尚无此节点的组件记录，请重新导入版本生成完整层级。',true);return;}
 const request=++componentSequence;activeComponent=component;
 $('profileTarget').textContent='当前配置：'+component.name;$('componentDataPanel').hidden=false;$('profileSave').disabled=true;
 call(API+'/components/'+component.id+'/binding/').then(async data=>{if(request!==componentSequence||!root.isConnected)return;await dataEditor.load(data);if(request!==componentSequence)return;editor.load(data.properties,data.behaviors);$('profileSave').disabled=!canWrite;}).catch(error=>{if(request===componentSequence){activeComponent=null;notice('组件绑定读取失败：'+error.message,true);}});
}
$('editWholeAsset').onclick=action(async()=>{if(!canLeave())return;wholeTarget();const data=await call(API+'/assets/'+assetId+'/versions/');editor.load(data.properties,data.behaviors);$('profileSave').disabled=!canWrite;});
/* 阶段切换。守卫的用意：没导入过的版本不许进"组件配置/发布"——
   这两级会把配置写进组件绑定，而待导入草稿将来可能被丢弃，写了就白写。
   `result` 必须显式放行（2026-10-28）：它正是"刚编译完、还没确认导入"的状态，
   如果也被守卫拦住，用户点完「生成并预览」会被一句
   「请先转换并预览，再点击「导入模型」」顶回来 —— 就是他报的那个毛病。
   ⚠ 只放行 import 和 result，**不许**顺手写成 `if(!assetId)` 之类的宽条件，
     那等于把 profile/bind 的守卫拆了。 */
function stage(name){if(!['import','result','bind'].includes(name)&&(!assetId||selected?.import_confirmed===false)){notice('请先转换并预览，再点击「导入模型」。',true);return;}for(const el of root.querySelectorAll('[data-stage]')){const active=el.dataset.stage===name;el.setAttribute('aria-selected',String(active));el.tabIndex=active?0:-1;}for(const el of tools.querySelectorAll('[role=tabpanel]'))el.hidden=el.id!=='stage-'+name;}
root.showStage=stage;root.querySelectorAll('[data-stage]').forEach(el=>{el.onclick=()=>stage(el.dataset.stage);el.onkeydown=e=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;e.preventDefault();const tabs=[...root.querySelectorAll('[data-stage]')];let i=tabs.indexOf(el);i=e.key==='Home'?0:e.key==='End'?tabs.length-1:(i+(e.key==='ArrowRight'?1:tabs.length-1))%tabs.length;tabs[i].focus();stage(tabs[i].dataset.stage);};});
$('modelScope').onchange=()=>{const whole=$('modelScope').value==='scene';$('target').max=whole?'500000':'30000';$('target').value=whole?'200000':'30000';};
$('conversionFormat').onchange=()=>root.querySelectorAll('[data-conversion]').forEach(el=>el.hidden=el.dataset.conversion!==$('conversionFormat').value);
$('modelFile').onchange=()=>{const ext=$('modelFile').files[0]?.name.split('.').pop().toLowerCase();if(ext==='glb')$('units').value='m';const guide={dwg:'cad',dxf:'cad',skp:'sketchup',step:'assembly',stp:'assembly',iges:'assembly',igs:'assembly',rvt:'bim',ifc:'bim',fbx:'mesh',obj:'mesh',blend:'mesh',gltf:'mesh',dae:'mesh','3ds':'mesh',glb:'direct',stl:'direct',ply:'direct'}[ext];if(guide){$('conversionFormat').value=guide;$('conversionFormat').onchange();}checkFile();};
const fullPanel=$('previewPanel');let fullMarker=null;function restoreFullPanel(){if(!fullMarker)return;if(fullMarker.isConnected)fullMarker.replaceWith(fullPanel);else fullPanel.remove();fullMarker=null;fullPanel.classList.remove('preview-expanded','runtime-workbench');document.body.classList.remove('twin-preview-fullscreen');}function expandFullPanel(){fullMarker=document.createComment('preview-position');fullPanel.before(fullMarker);document.body.append(fullPanel);fullPanel.classList.add('preview-expanded','runtime-workbench');document.body.classList.add('twin-preview-fullscreen');}function fullscreenState(){const full=document.fullscreenElement===fullPanel||fullPanel.classList.contains('preview-expanded');$('previewFullscreen').textContent=full?'退出全屏':'全屏预览';$('previewFullscreen').setAttribute('aria-label',full?'退出全屏预览':'全屏预览模型');$('previewFullscreen').setAttribute('aria-pressed',String(full));}
$('previewFullscreen').onclick=action(async()=>{if(document.fullscreenElement===fullPanel)await document.exitFullscreen();else if(fullPanel.classList.contains('preview-expanded'))restoreFullPanel();else{try{if(!fullPanel.requestFullscreen)throw Error();await fullPanel.requestFullscreen();}catch{expandFullPanel();}}fullscreenState();});
const onFullChange=()=>fullscreenState();const onEscape=e=>{if(e.key==='Escape'){restoreFullPanel();fullscreenState();}};document.addEventListener('fullscreenchange',onFullChange);document.addEventListener('keydown',onEscape);
$('nextProfile').onclick=()=>{if(document.fullscreenElement===fullPanel)document.exitFullscreen();restoreFullPanel();stage('profile');};
function syncPublishControls(){const select=$('publishVersion'),value=String(selected?.id||'');select.innerHTML='<option value="">请选择模型版本</option>'+versions.map(v=>`<option value="${v.id}">${esc(v.version_no)} · ${esc(v.status_label)}${v.job?.status==='queued'?' · 排队中':''}</option>`).join('');select.value=value;$('publishConfirm').disabled=!canWrite||!model||selected?.status!=='pending_review'||selected?.import_confirmed!==false;$('publishReview').disabled=!canWrite||!model||!selected?.import_confirmed||selected?.status!=='pending_review';$('publishGenerate').disabled=!canWrite;}
$('publishVersion').onchange=action(async()=>{const v=versions.find(v=>v.id===Number($('publishVersion').value));if(v?.render_url)await preview(v);else notice('该版本还未转换完成，请稍后查看。',true);});
$('publishGenerate').onclick=()=>{tools.close();$('seCompile').click();};
$('publishConfirm').onclick=action(async()=>{await doConfirmImport();stage('bind');});
$('publishReview').onclick=action(async()=>{if(!selected?.import_confirmed||selected.status!=='pending_review')throw Error('请先预览并确认导入所选版本');await call(API+'/versions/'+selected.id+'/publish/','POST',{});await loadVersions();notice('所选版本已发布，选择下面的仓库大屏或数字孪生界面即可上屏。');});
function bindingState(){syncPublishControls();$('importConfirmation').hidden=!$('stage-result').hidden||!selected||selected.import_confirmed!==false;$('confirmImport').disabled=!canWrite||!model||selected?.status!=='pending_review';$('resultConfirmImport').disabled=$('confirmImport').disabled;$('nextProfile').disabled=selected?.import_confirmed===false;$('showWarehouseScene').disabled=!canWrite||selected?.status!=='published'||!model;$('showTwinScene').disabled=$('showWarehouseScene').disabled;$('publishDeviceLayout').disabled=$('showWarehouseScene').disabled;batch.load(selected);if($('screenEntry').dataset.version!==String(selected?.id||'')){$('screenEntry').dataset.version=String(selected?.id||'');$('screenEntry').innerHTML='<option value="">整体模型</option>'+(selected?.components||[]).map(c=>`<option value="${c.id}">${esc(c.navigation?.label||c.name)} · ${esc(c.path)}</option>`).join('');}for(const b of root.querySelectorAll('[data-publish]'))b.disabled=!canWrite||!model||!selected?.import_confirmed||Number(b.dataset.publish)!==selected?.id;const ready=selected?.status==='published'&&!!$('node').value&&!!model;$('bind').disabled=!canWrite||!ready;$('bindHint').textContent=selected?.status==='published'?'当前预览：'+selected.version_no+'（已发布），选择节点后可绑定。':'请先在版本记录中预览并审核发布，再绑定节点。';}
let versions=[], selected=null, model=null, scene, camera, renderer, assetId=String(initialAsset||''), liveNode='', liveState=null;
let pendingVersionId=null;
function adoptPrepared(data){const v=data.version||data;if(v.asset_id){assetId=String(v.asset_id);if(![...$('asset').options].some(o=>o.value===assetId))$('asset').add(new Option((v.asset_name||'新模型')+' · 待导入',assetId));$('asset').value=assetId;}pendingVersionId=data.version?v.id:(v.version_id||null);selected=null;wholeTarget();if(model){scene.remove(model);disposeModel(model);model=null;render();}$('previewEmpty').hidden=false;$('previewEmpty').textContent='正在处理模型，完成后自动展示预览';bindingState();}
/* ---------- 生成结果阶段：摘要 + 等预览（2026-10-28）----------
   摘要**只写后端真返回的字段**。`version_row()`（twin/runtime_views.py:36）现在给的是
   version_no / triangle_count / status_label / job.out_triangles，**没有文件大小**。
   所以这里逐项判断"有值才出一行"：缺文件大小就少一行，不填 "—"、更不填编造的数字。
   为什么较真：这一级是给人核对"生成对了没有"的，假数字会被当成真的去复核。 */
function resultRows(version){
 const num=x=>{if(x===null||x===undefined||x==='')return null;const n=Number(x);return Number.isFinite(n)?n:null;};
 const rows=[];
 if(version?.version_no)rows.push(['版本号',esc(version.version_no)]);
 /* 三角形数：**转码中的 0 不是 0，是"还不知道"**。
    /editor/compile/ 返回的那一版状态是 transcoding，triangle_count 字段还是数据库默认的 0 ——
    实测摘要里出现过"三角形数 0"，看着像"生成了一个空模型"（而实际 v1 是 144 面）。
    所以任务没结束就不显示面数，转完由 awaitCompiledPreview 用最终版本行重画一次。
    真·0 面的版本（任务已结束）照实显示 0，那才是有意义的告警。 */
 const running=['queued','running'].includes(version?.job?.status)||version?.status==='transcoding';
 const triangles=num(version?.triangle_count)??num(version?.job?.out_triangles);
 if(triangles!==null&&!(running&&triangles===0))rows.push(['三角形数',triangles.toLocaleString('zh-CN')]);
 /* 文件大小：今天 version_row 没这个字段 ⇒ 不出这一行。
    等后端补了 file_size_bytes（模型里已有该列）它会自动出现，无需再改前端。 */
 const bytes=num(version?.file_size_bytes)??num(version?.job?.report?.out_bytes);
 if(bytes!==null&&bytes>0)rows.push(['文件大小',(bytes/1048576).toFixed(2)+' MB']);
 if(version?.status_label)rows.push(['状态',version.import_confirmed===false&&version.render_url?'待确认':esc(version.status_label)]);
 return rows;
}
function renderResult(version){
 const box=$('resultSummary');if(!box)return;
 const rows=resultRows(version);
 box.innerHTML=rows.map(([k,v])=>`<dt>${k}</dt><dd>${v}</dd>`).join('')
  ||'<dt>结果</dt><dd>后端未返回可用字段，请到「版本与转换记录」核对。</dd>';
}
/* ---------- 缺陷 6：转换服务没跑时要 3 秒说话，而且用人话（2026-10-29 走查）----------
   实测：twin_worker 没运行时点「生成并预览」，版本行停在"转码中 / 排队中 0"，
   **20 秒**后才出现红条，而红条写的是"就执行 manage.py twin_worker" ——
   这句话是给开发看的，现场的操作工看不懂也做不了。改三件事：
   ① 阈值 20 秒 → 3 秒。判据是**进度签名**（状态 + 输入/输出面数）3 秒没变化，
      不是"硬超时 3 秒"：worker 慢但一直在动，就不该报错（那是"慢"，不是"死"）。
   ② 文案换成现场能执行的动作（找管理员启动服务 / 稍后重试），
      技术指令 `manage.py twin_worker` 降为次行灰字，只在排查时用得上。
   ③ 给「重试」按钮：转换服务启回来点它就继续等，**不用刷整页** ——
      刷整页会把画布上还没自动保存的编辑一起丢掉。
   ⚠ 提示之后仍然继续轮询到 20 秒：3 秒就放弃会把"等了 4 秒其实成功了"判成失败。
   顺带说明为什么这里自己拉一条轮询：编译接口只把 GLB 排进队列（写 render_url
   的是 twin_worker 那个独立进程），复用 4 秒的总轮询等于"点了主操作 4 秒没动静"；
   而直接调 loadVersions() 会预览到"第一个可预览版本"（老资产多版本时是上一版），
   这里必须认准刚编译出来的那一版。 */
const QUEUE_STALL_MS=3000;      // 进度不变多久算"没响应"（必须 ≤5 秒）
const QUEUE_GIVE_UP_MS=20000;   // 提示之后再等多久才彻底放弃
let compileSequence=0;
function clearQueueNotice(){const b=$('noticeRetry');if(b)b.hidden=true;const t=$('noticeTech');if(t)t.hidden=true;}
function noticeQueueStalled(retry){
 notice('模型转换服务没有响应。请联系系统管理员启动转换服务（约 1 分钟），或稍后重试。',true);
 const button=$('noticeRetry');
 if(button){button.hidden=false;button.onclick=()=>{button.hidden=true;retry();};}
}
// Bind approval to the previewed revision, never to the newest version in a list.
let releaseVersion=null,releaseSession=null;
function releaseCaption(){
 const target=$('releaseTarget').dataset.value,entry=Number($('warehouseEntry').dataset.value)||null;
 const pending=releaseSession.pending(target,entry);
 const retry=target==='both'&&pending.length===1;
 $('releaseNow').textContent=retry?'仅重试'+screenLabels[pending[0]]
  :releaseVersion.status==='published'?'更新所选大屏':'确认审核并发布';
}
function choose(group,value){
 group.dataset.value=value;
 for(const button of group.children)button.setAttribute('aria-pressed',String(button.dataset.choice===value));
}
for(const group of [$('releaseTarget'),$('warehouseEntry')])group.onclick=e=>{
 if($('releaseNow').disabled)return;
 const option=e.target.closest('[data-choice]');if(!option)return;
 choose(group,option.dataset.choice);
 $('warehouseEntryLabel').hidden=$('releaseTarget').dataset.value==='twin';
 releaseCaption();
};
async function prepareRelease(v){
 if(!tools.open||selected?.id!==v.id||!model)return;
 const [options,draft]=await Promise.all([call(API+'/screens/twin/options/'),call(API+'/assets/'+v.asset_id+'/editor/')]);
 if(!tools.open||selected?.id!==v.id)return;
 const entry=$('warehouseEntry');
 function addView(label,id){
  const button=document.createElement('button');
  button.type='button';button.dataset.choice=id;button.textContent=label;entry.append(button);
 }
 entry.replaceChildren();
 addView('整个场景','');
 // Bindings are materialized on confirmation. Match only exact canvas anchors in this revision.
 const names=new Map(draft.document.nodes.filter(n=>n.kind==='asrs'||n.navigation?.role==='storage_zone').map(n=>['canvas_'+n.id,n.name]));
 for(const c of v.components){
  const name=names.get(c.path.split('/').pop());
  if(name)addView(name,c.id);
 }
 choose(entry,entry.children.length===2?entry.lastChild.dataset.choice:'');
 const check=$('releaseCheck');
 if(!canWrite||!options.can_manage){check.textContent='当前账号没有大屏发布权限。';return;}
 if(draft.compiled_version_id!==v.id||draft.compiled_revision!==draft.revision){
  check.textContent='画布已变化，请重新预览后再发布。';return;
 }
 check.textContent='正在核对设备与库位…';
 const session=screenRelease(v.id,call);
 releaseVersion=v;
 releaseSession=session;
 releaseCaption();
 $('importConfirmation').hidden=true;
 $('releaseNow').disabled=false;
 notice('请核对模型和展示范围。确认后将审核当前版本并更新所选大屏。');
 // 辅助检查不锁住发布按钮。结果只写回此次预览，切换画布后丢弃旧请求。
 const lines=await releaseCheckLines(draft.document,v.asrs_snapshots,call);
 if(!tools.open||selected?.id!==v.id||releaseSession!==session)return;
 check.replaceChildren(...lines.map(line=>{
  const row=document.createElement('div');row.textContent=line;return row;
 }));
}
$('releaseNow').onclick=action(async()=>{
 const v=releaseVersion,session=releaseSession,target=$('releaseTarget').dataset.value;
 const entry=Number($('warehouseEntry').dataset.value)||null;
 const progress=$('releaseProgress');
 const active=()=>tools.open&&v&&session&&releaseSession===session&&selected?.id===v.id&&model;
 if(!active())throw Error('当前预览已切换，请返回画布重新预览。');
 const draft=await call(API+'/assets/'+v.asset_id+'/editor/');
 if(!active())return;
 if(draft.compiled_version_id!==v.id||draft.compiled_revision!==draft.revision)throw Error('画布已变化，请重新预览后再发布。');
 try{
  if(!v.import_confirmed){
   progress.textContent='正在确认模型 '+v.version_no+'…';
   await confirmVersion(v,v.asset_name);
   v.import_confirmed=true;
  }
  if(!active())return;
  if(v.status!=='published'){
   progress.textContent='正在审核 '+v.version_no+'…';
   await call(API+'/versions/'+v.id+'/publish/','POST',{});
   v.status='published';v.status_label='已发布';
  }
 }catch(err){
  if(active())progress.textContent='审核尚未完成，大屏未更新。';
  throw err;
 }
 if(!active())return;
 renderResult(v);bindingState();
 const {done,failed}=await session.publish(target,entry,screen=>{
  if(active())progress.textContent='正在更新'+screenLabels[screen]+'…';
 });
 if(!active())return;
 $('viewTwin').hidden=!done.includes('twin');
 $('viewWarehouse').hidden=!done.includes('warehouse');
 const completed=done.length?done.map(s=>screenLabels[s]).join('、')+' 已发布 '+v.version_no:'';
 progress.textContent=[completed,...failed.map(f=>screenLabels[f.screen]+' 未确认更新')].filter(Boolean).join(' · ');
 releaseCaption();
 if(failed.length){
  notice(failed.map(f=>screenLabels[f.screen]+'更新未确认，'+f.message).join('。'),true);
  return;
 }
 notice('发布成功。打开大屏查看，已打开的页面请刷新。');
 loadVersions().catch(()=>notice('发布成功，版本列表暂未刷新。'));
});
async function awaitCompiledPreview(versionId){
 const start=Date.now(),seq=++compileSequence;
 let signature='',lastChange=Date.now(),warned=false;
 const retry=()=>{awaitCompiledPreview(versionId).catch(()=>{});};
 while(Date.now()-start<QUEUE_GIVE_UP_MS){
  if(!root.isConnected||seq!==compileSequence)return false;      // 页面已卸载 / 已被新一次生成取代
  const data=await call(API+'/assets/'+assetId+'/versions/').catch(()=>null);
  let running=false;
  if(data){
   versions=data.items;
   const target=versions.find(v=>v.id===versionId);
   if(target?.render_url){await preview(target);
    /* 用**最终**版本行重画摘要（转码中的 0 面数/转码中 状态都换成真值） */
    renderResult(target);clearQueueNotice();
    await prepareRelease(target);
    loadVersions().catch(()=>{});return true;}
   if(target&&['failed','cancelled'].includes(target.job?.status)){
    clearQueueNotice();
    notice('转换失败：'+(target.job?.error_message||'原因见版本记录'),true);return false;}
   running=!!target&&(['queued','running'].includes(target.job?.status)||target?.status==='transcoding');
   const sig=[target?.status,target?.job?.status,target?.triangle_count,
              target?.job?.in_triangles,target?.job?.out_triangles].join('|');
   if(sig!==signature){signature=sig;lastChange=Date.now();}      // 有进度就重新计时
  }
  if(running&&!warned&&Date.now()-lastChange>=QUEUE_STALL_MS){warned=true;noticeQueueStalled(retry);}
  /* 前 5 秒 300ms 快轮询，之后退到 900ms。
     实测这个间隔的来由：twin_worker 每 2 秒领一次任务（twin_worker.py:28 的
     time.sleep(2)），最近三次编译的实际耗时是 排队 0.23~1.59s + 转换 0.64~1.42s，
     合计 0.87~3.01s。所以"200ms 轮询"只能省下几十毫秒，而 20 秒 × 5 次/秒
     等于把每次都要算组件绑定的 /versions/ 读打 100 遍 —— 快在头几秒，
     慢下来的部分没人看，没必要。 */
  await new Promise(resolve=>setTimeout(resolve,Date.now()-start<5000?300:900));
 }
 if(seq===compileSequence&&!warned)noticeQueueStalled(retry);
 return false;
}
let resizeObserver; let pointer=null, angle=.6, pitch=.35, distance=5, loadSequence=0, lastTick=0, raf=0, spinning=false;
const center=new THREE.Vector3(), ray=new THREE.Raycaster();
function render() { if(!renderer)return; const a=distance*Math.cos(pitch)*Math.sin(angle),b=distance*Math.sin(pitch),c=distance*Math.cos(pitch)*Math.cos(angle);camera.up.set(0,zUp?0:1,zUp?1:0);camera.position.set(center.x+a,center.y+(zUp?c:b),center.z+(zUp?b:c)); camera.lookAt(center); renderer.render(scene,camera); }
function disposeModel(object) { object?.traverse(o=>{o.geometry?.dispose(); if(o.material) for(const m of (Array.isArray(o.material)?o.material:[o.material])) { for(const value of Object.values(m)) if(value?.isTexture)value.dispose(); m.dispose(); } }); }
function initViewer() {
  try {
    scene=new THREE.Scene(); camera=new THREE.PerspectiveCamera(45,1,.001,100000);
    renderer=new THREE.WebGLRenderer({antialias:true,alpha:true}); renderer.setPixelRatio(Math.min(devicePixelRatio,2)); $('viewer').append(renderer.domElement);
    scene.add(new THREE.HemisphereLight(0xffffff,0x51657a,2)); const light=new THREE.DirectionalLight(0xffffff,3);light.position.set(4,8,5);scene.add(light);
    resizeObserver=new ResizeObserver(()=>{const w=$('viewer').clientWidth,h=$('viewer').clientHeight;renderer.setSize(w,h);camera.aspect=w/h;camera.updateProjectionMatrix();render();});resizeObserver.observe($('viewer'));
    renderer.domElement.addEventListener('pointerdown',e=>{const r=renderer.domElement.getBoundingClientRect();ray.setFromCamera(new THREE.Vector2((e.clientX-r.left)/r.width*2-1,-(e.clientY-r.top)/r.height*2+1),camera);pointer={x:e.clientX,y:e.clientY,ox:e.clientX,oy:e.clientY,drag:placementEditor?.pointerDown(ray)};renderer.domElement.setPointerCapture(e.pointerId);});
    renderer.domElement.addEventListener('pointermove',e=>{if(!pointer)return;if(pointer.drag){const r=renderer.domElement.getBoundingClientRect();ray.setFromCamera(new THREE.Vector2((e.clientX-r.left)/r.width*2-1,-(e.clientY-r.top)/r.height*2+1),camera);placementEditor.pointerMove(ray.ray);return;}angle-=(e.clientX-pointer.x)*.008;pitch=Math.max(-1.4,Math.min(1.4,pitch+(e.clientY-pointer.y)*.008));pointer.x=e.clientX;pointer.y=e.clientY;render();});
    renderer.domElement.addEventListener('pointerup',e=>{if(pointer?.drag){placementEditor.pointerUp();pointer=null;return;}if(pointer&&Math.hypot(e.clientX-pointer.ox,e.clientY-pointer.oy)<5&&model){const r=renderer.domElement.getBoundingClientRect();ray.setFromCamera(new THREE.Vector2((e.clientX-r.left)/r.width*2-1,-(e.clientY-r.top)/r.height*2+1),camera);const hit=ray.intersectObject(model,true)[0];$('selectedComponent').textContent='组件：'+(hit?.object.userData.cad_name||hit?.object.name||'未选中');if(hit&&!placementEditor?.pick(hit.point)){$('hierarchyDetails').open=true;modelTree?.select(hit.object);}}pointer=null;});
    renderer.domElement.addEventListener('wheel',e=>{e.preventDefault();distance=Math.max(.01,Math.min(100000,distance*Math.exp(e.deltaY*.001)));render();},{passive:false});
  } catch(error){notice('当前浏览器无法开启 WebGL；仍可管理模型、版本和属性。'+error.message,true);}
}
async function preview(version) {
  if(!version?.render_url)return;
  placementEditor?.reset();selected=version;if(pendingVersionId===version.id)pendingVersionId=null;$('importName').value=version.asset_name||'';const title=version.version_no+' · '+version.triangle_count+' 三角形';
  if(!renderer){$('previewTitle').textContent=title;return;}
  $('previewTitle').textContent='正在加载 '+version.version_no+'…';
  const sequence=++loadSequence;
  if(version.scene_document_url&&!version.scene_document){const manifest=await call(version.scene_document_url);version={...version,scene_document:manifest.version.scene_document};}
  const loaded=await gltfLoader().loadAsync(version.render_url);
  if(sequence!==loadSequence||!root.isConnected){disposeModel(loaded.scene);return;}
  if(model){scene.remove(model);disposeModel(model);}
  loadedModel=loaded;model=loaded.scene;applyLayers3D(model,version.scene_document); model.traverse(o=>{if(o.material){o.material=Array.isArray(o.material)?o.material.map(m=>m.clone()):o.material.clone();o.userData.baseMaterials=(Array.isArray(o.material)?o.material:[o.material]).map(m=>({color:m.color?.clone(),emissive:m.emissive?.clone()}));}});
  model.traverse(o=>{const index=loaded.parser.associations.get(o)?.nodes;o.userData.twinNavigation=version.components.find(c=>c.node_index===index)?.navigation||{};
    /* 双面渲染（2026-10-27）：SketchUp 的面是**单面**的，法线朝一侧；
       导出的 GLB 默认 FrontSide，从背面看就整片消失 —— 实测一份围栏示意图
       （84% 是竖直薄面）预览时几乎只剩零星白点，看着像"模型碎了"。
       DoubleSide 对这种示意模型是正确取舍：多花一点填充率，换"看得见"。 */
    if(o.isMesh){const mats=Array.isArray(o.material)?o.material:[o.material];mats.forEach(m=>{if(m)m.side=THREE.DoubleSide;});}
  });scene.add(model);zUp=['step','stp','iges','igs'].includes(version.job?.report?.source_format);modelTree=hierarchy($('modelHierarchy'),model,render,selectComponent);const box=new THREE.Box3().setFromObject(model);box.getCenter(center);
  /* 取景（2026-10-27 改）：原来是包围盒对角线 ×1.5 —— 对"稀疏场景"（几段围栏
     散在 100m 见方场地上、建筑面积覆盖率只有 9%）等于把内容缩成几个像素。
     改成 ×0.9，让主体先把屏幕占住，剩下的靠滚轮/拖拽看。 */
  distance=Math.max(box.getSize(new THREE.Vector3()).length()*.9,.1);render();$('previewEmpty').hidden=true;$('previewTitle').textContent=title;bindingState();if(version.import_confirmed)await placementEditor?.load();
}
function describeAsset(){const option=$('asset').selectedOptions[0];$('asset').title=assetId?option?.textContent||'':'';$('assetSummary').textContent=assetId?option?.textContent||'':'选择文件或 AI 生成，转换预览后确认导入；无需预先建资产。';}
async function loadAssets(){if(!canLeave())return;const sequence=++assetSequence;const data=await call(API+'/assets/?include_pending=1&page_size=200&q='+encodeURIComponent($('assetSearch').value));if(sequence!==assetSequence||!root.isConnected)return;const previous=assetId;$('asset').innerHTML='<option value="">新模型 · 转换后确认导入</option>'+data.items.map(a=>`<option value="${a.id}">${esc(a.name)}${a.is_staging?' · 待导入':' · '+esc(a.code)}</option>`).join('');$('asset').disabled=false;if(data.items.some(a=>String(a.id)===previous))$('asset').value=previous;assetId=$('asset').value;describeAsset();await loadVersions(true);}
async function loadVersions(profile=false){
  if(!assetId){versions=[];$('versionNo').value='v1';wholeTarget();selected=null;liveNode='';liveState=null;loadSequence++;if(model){scene.remove(model);disposeModel(model);model=null;render();}$('previewTitle').textContent='暂无可预览版本';bindingState();editor.load({},[]);$('previewEmpty').hidden=false;$('versions').innerHTML='<tr><td colspan="4">选择文件或 AI 生成，转换后预览并确认导入</td></tr>';return;}
  const requestedAsset=assetId;const data=await call(API+'/assets/'+assetId+'/versions/');if(requestedAsset!==assetId||!root.isConnected)return;versions=data.items;
  if(profile){wholeTarget();editor.load(data.properties,data.behaviors);$('profileSave').disabled=!canWrite;selected=null;liveNode='';liveState=null;spinning=false;loadSequence++;if(model){scene.remove(model);disposeModel(model);model=null;render();}$('previewTitle').textContent='选择转换成功的版本查看';$('liveValues').textContent='尚未选择节点';}
  const versionHtml=versions.map(v=>`<tr><td>${esc(v.version_no)}</td><td><span class="tag">${esc(v.status_label)}</span><br>${esc(({queued:'排队中',running:'处理中',succeeded:'处理成功',failed:'处理失败',cancelled:'已取消'})[v.job?.status]||'')}${v.job?.stale?'<br><span class="tag" title="排队超过 2 分钟仍无人处理，转换服务可能未启动">⚠ 转换服务未运行</span>':''}</td><td>${v.job?.in_triangles??'—'} / ${v.job?.out_triangles??'—'}</td><td>${v.render_url?`<button data-preview="${v.id}">预览</button>`:''}${canWrite&&v.import_confirmed&&v.status==='pending_review'?`<button data-publish="${v.id}" ${selected?.id===v.id?'':'disabled title="请先预览此版本"'}>审核发布</button>`:''}${canWrite&&['failed','cancelled'].includes(v.job?.status)?`<button data-retry="${v.job.id}">重试</button>`:''}${canWrite&&v.job?.status==='queued'?`<button data-cancel="${v.job.id}">取消</button>`:''}<a href="${esc(v.source_url)}">源文件</a></td></tr>`).join('')||'<tr><td colspan="4">暂无版本，请上传模型</td></tr>';if($('versions').innerHTML!==versionHtml)$('versions').innerHTML=versionHtml;
  if(selected){const current=versions.find(v=>v.id===selected.id);if(current)selected=current;}bindingState();
  $('jobDetail').textContent=versions.map(v=>v.job?.error_message?`${v.version_no}: ${v.job.error_message}`:'').filter(Boolean).join('\n');
  if(!profile&&!selected){const ready=versions.find(v=>v.render_url&&(!pendingVersionId||v.id===pendingVersionId));if(ready)await preview(ready);}
  if(profile){/* 待预览的版本优先（2026-10-28）：loadAssets() 走的就是这个 profile 分支，
    原来它预览"列表里第一个有 render_url 的版本" —— 对已经编译过好几次的画布，
    那就是**上一版**：用户点完「生成并预览」，右侧先闪过旧模型再换成新的，
    看着像"生成没生效"。加上 pendingVersionId 条件后，等待中的新版本没转换完
    就宁可先不预览，转完由 awaitCompiledPreview / 4 秒轮询接手。 */
  const ready=versions.find(v=>v.render_url&&(!pendingVersionId||v.id===pendingVersionId));$('previewEmpty').hidden=!!ready;if(ready)await preview(ready);let n=1;while(versions.some(v=>v.version_no==='v'+n))n++;$('versionNo').value='v'+n;$('modelScope').value=versions[0]?.job?.model_scope||'device';$('modelScope').onchange();}
}
async function loadNodes(){const currentNode=$('node').value;const d=await call(API+'/nodes/?page_size=200&q='+encodeURIComponent($('nodeSearch').value));nodes=d.items.filter(n=>!['group','asrs_slots'].includes(n.node_type));$('node').innerHTML='<option value="">请选择节点</option>'+nodes.map(n=>`<option value="${n.id}">${esc(n.code)} · ${esc(n.name)}</option>`).join('');if(nodes.some(n=>String(n.id)===currentNode))$('node').value=currentNode;}
function evaluate(){
  if(!model||!liveState)return;
  model.visible=true;model.rotation.y=0;spinning=false;
  model.traverse(o=>{if(o.material){const ms=Array.isArray(o.material)?o.material:[o.material];ms.forEach((m,i)=>{const base=o.userData.baseMaterials?.[i];if(base?.color)m.color.copy(base.color);if(base?.emissive)m.emissive.copy(base.emissive);});}});
  /* 数据不可信时不驱动行为（2026-10-26）。只判 `point.stale` 不够：
     网关断了 / 从没采到过数据时老出参未必给 stale=true，模型就会拿旧值继续转 ——
     现场设备早停了，孪生还在演戏。按质量位判，只有 GOOD 才驱动。 */
  for(const rule of liveState.behaviors||[]){const point=liveState.values[rule.property];const q=point?.quality;if(!point||(q&&q!=='GOOD')||(!q&&point.stale))continue;const value=point.value,t=rule.threshold??0;const active=({gte:()=>value>=t,gt:()=>value>t,lte:()=>value<=t,lt:()=>value<t,eq:()=>String(value)===String(t)})[rule.operator||'gte']?.();
    if(rule.kind==='visibility')model.visible=!!active;
    if(active&&rule.kind==='highlight')model.traverse(o=>{if(o.material)for(const m of(Array.isArray(o.material)?o.material:[o.material])){m.color?.set(rule.color||'#ff4444');}});
    if(active&&rule.kind==='rotate')spinning=Math.max(-5,Math.min(5,rule.speed??.5));
  }render();if(spinning&&!raf){lastTick=performance.now();raf=requestAnimationFrame(animate);}
}
function animate(now){raf=0;if(document.hidden||!spinning||!model)return;model.rotation.y+=(now-lastTick)*.001*spinning;lastTick=now;render();raf=requestAnimationFrame(animate);}
async function updateLive(load=false){if(!liveNode)return;liveState=await call(API+'/nodes/'+liveNode+'/state/');if(load&&liveState.version)await preview(liveState.version);$('liveValues').textContent=JSON.stringify({device:liveState.device_code,properties:liveState.properties,values:liveState.values},null,2);evaluate();}
initViewer();
placementEditor=placementControls(root,{canWrite,getVersion:()=>selected,getModel:()=>model,getLoaded:()=>loadedModel,getZUp:()=>zUp,render,canLeave,notice,onTree:()=>{modelTree=hierarchy($('modelHierarchy'),model,render,selectComponent);},onTarget:item=>{activeComponent=null;componentSequence++;dataEditor.clear();$('componentDataPanel').hidden=true;$('profileTarget').textContent='当前配置：新增设备 · '+item.name;editor.load(item.properties,item.behaviors);$('profileSave').disabled=!canWrite;}});
generator=generationControls(root,{canWrite,getAsset:()=>assetId,getParams:()=>({version_no:$('versionNo').value,model_scope:$('modelScope').value,target_triangles:Number($('target').value),tolerance_mm:Number($('tolerance').value),draco:$('dracoCompress').checked}),onPrepared:data=>{if(!assetId)adoptPrepared(data);},onImported:async job=>{adoptPrepared(job);await loadVersions();},notice});
$('asset').onchange=action(async()=>{if(!canLeave()){$('asset').value=assetId;return;}assetId=$('asset').value;describeAsset();liveNode='';liveState=null;await loadVersions(true);});
$('refresh').onclick=action(()=>loadAssets());
$('startImport').onclick=action(async()=>{if(!canLeave())return;editor.saved();assetId='';pendingVersionId=null;$('asset').value='';describeAsset();stage('import');await loadVersions(true);notice('选择文件或 AI 生成，转换预览后点击右侧「导入模型」。');});
/* 「确认导入」的实体只有一份（2026-10-28 抽成函数）：
   现在有两个入口——右侧预览卡里的原按钮、以及「生成结果」阶段的主操作。
   两处各写一份必然走偏（改了一处忘另一处），所以只留这一个函数。
   注意：两条入口的**后续动作不同**（只有生成结果那条要顺势跳到组件配置），
   差异放在各自的 onclick 里，不塞进这里。 */
function confirmVersion(version,name){
 return call(API+'/versions/'+version.id+'/confirm-import/','POST',{name});
}
async function doConfirmImport(){if(!selected?.render_url||!model)throw Error('请先预览转换成功的模型');const result=await confirmVersion(selected,$('importName').value);assetId=String(result.asset_id);editor.saved();if(importToCanvas){await canvasEditor.insertImported(result.id,result.asset_name);importToCanvas=false;tools.close();assetId=String(canvasEditor.assetId||'');await loadAssets();}else{await loadAssets();notice('模型已导入。现在可以配置组件数据，并在版本记录中审核发布。');}}
$('confirmImport').onclick=action(doConfirmImport);
/* 生成结果阶段的两个按钮（2026-10-28）：
   · 「确认导入」= 同一个 doConfirmImport，成功后顺势进入 2 · 组件与数据
     —— 用户点这个按钮的意图就是"认了，去配数据"，不该让他再找一遍入口。
   · 「去配置组件」今天多半会被守卫拦住（还没确认导入），这正是**正确行为**：
     stage('profile') 会弹「请先转换并预览…」。所以按钮不禁用，而是让它**说清原因**，
     禁用一个按钮等于把原因藏起来。
   · #confirmImport 的可用性由 bindingState() 统一管（要求 canWrite + 模型已加载 +
     版本状态 pending_review）。直接 .click() 一个 disabled 按钮是静默无事发生，
     所以这里先判一次，把"还在加载"说出来。 */
$('resultConfirmImport').onclick=action(async()=>{if($('confirmImport').disabled)throw Error('预览还没准备好：等右侧出现模型后「确认导入」才可用');await doConfirmImport();stage('bind');$('assetToolsTitle').textContent='当前画布 · 版本与发布';notice('层级与数据配置已随模型保留。确认预览后审核发布，再选择展示页面。');});
$('resultNextProfile').onclick=()=>stage('profile');
$('upload').onsubmit=action(async e=>{e.preventDefault();if(generator.isActive()){await generator.submit();return;}if(uploading)return;if(!importCaps)throw Error('转换能力尚未读取，请刷新后重试');const invalid=checkFile();if(invalid)throw Error(invalid);uploading=true;checkFile();$('uploadSubmit').textContent='正在上传…';notice('正在上传并转换模型，请保持页面打开。');try{const data=await call(assetId?API+'/assets/'+assetId+'/versions/':API+'/imports/prepare/','POST',new FormData($('upload')));adoptPrepared(data);$('upload').reset();$('target').max='30000';await loadVersions();notice('模型正在转换，完成后自动预览；确认后点击右侧「导入模型」。');}finally{uploading=false;$('uploadSubmit').textContent='转换并预览';checkFile();}});
$('profileSave').onclick=action(async()=>{if(!assetId)throw Error('请先选择资产');const config=editor.read();if(placementEditor?.selected){await placementEditor.saveProfile(config);}else if(activeComponent){await call(API+'/components/'+activeComponent.id+'/binding/','PUT',{...config,...dataEditor.read()});batch.invalidate();await loadVersions();notice('组件配置已保存；模型发布后两端共用此绑定。');}else{await call(API+'/assets/'+assetId+'/profile/','PATCH',config);notice('整体资产属性和行为已保存');}editor.saved();});
$('versions').onclick=action(async e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.preview){if(!canLeave())return;if(selected?.id!==Number(b.dataset.preview)){wholeTarget();const data=await call(API+'/assets/'+assetId+'/versions/');editor.load(data.properties,data.behaviors);}liveNode='';liveState=null;await preview(versions.find(v=>v.id===Number(b.dataset.preview)));}if(b.dataset.publish){await call(API+'/versions/'+b.dataset.publish+'/publish/','POST',{});await loadVersions();notice('版本已发布，可绑定到设备节点');}for(const a of ['retry','cancel'])if(b.dataset[a]){await call(API+'/jobs/'+b.dataset[a]+'/'+a+'/','POST',{});await loadVersions();}});
$('node').onchange=()=>{const n=nodes.find(n=>String(n.id)===$('node').value);$('iotDevice').value=n?.iot_device_code||'';liveNode='';liveState=null;bindingState();};
$('mapDevice').onclick=action(async()=>{if(!$('node').value)throw Error('请先选择节点');await call(API+'/nodes/'+$('node').value+'/','PATCH',{dp_device_code:$('iotDevice').value,dp_identifier:''});notice('IoT 设备关联已保存，可读取实时属性');const n=nodes.find(n=>String(n.id)===$('node').value);if(n)n.iot_device_code=$('iotDevice').value;});
$('sceneTarget').onchange=()=>{const target=$('sceneTarget').value;$('sceneManifestApi').value=API+'/screens/'+target+'/';$('sceneRuntimeApi').value=API+'/screens/'+target+'/runtime/';};
$('showTwinScene').onclick=action(async()=>{if(selected?.status!=='published')throw Error('请先预览并发布版本');await call(API+'/screens/twin/publish/','POST',{set_root:true,version_id:selected.id,root_component_id:$('screenEntry').value?Number($('screenEntry').value):null});notice('当前版本已配置到数字孪生界面；组件绑定与仓库大屏共用。');});
$('showWarehouseScene').onclick=action(async()=>{if(selected?.status!=='published')throw Error('请先预览并发布版本');await call(API+'/screens/warehouse/publish/','POST',{set_root:true,version_id:selected.id,root_component_id:$('screenEntry').value?Number($('screenEntry').value):null});notice('整场景已配置，进入仓库大屏即可查看；可在大屏切回参数化示意。');});
$('bind').onclick=action(async()=>{if(!selected||!$('node').value)throw Error('请预览已发布版本并选择节点');await call(API+'/nodes/'+$('node').value+'/model/','POST',{version_id:selected.id,root_component_id:$('screenEntry').value?Number($('screenEntry').value):null});notice('模型已绑定到节点');});
$('live').onclick=action(async()=>{liveNode=$('node').value;if(!liveNode)throw Error('请选择节点');await updateLive(true);});
let searchTimer,nodeTimer;$('assetSearch').oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>loadAssets().catch(e=>notice(e.message,true)),300);};$('nodeSearch').oninput=()=>{clearTimeout(nodeTimer);nodeTimer=setTimeout(()=>loadNodes().catch(e=>notice(e.message,true)),300);};
const timer=setInterval(()=>{if(document.hidden||!root.isConnected)return;generator?.refresh().catch(e=>notice(e.message,true));if(versions.some(v=>['queued','running'].includes(v.job?.status)))loadVersions().catch(e=>notice(e.message,true));updateLive().catch(e=>notice(e.message,true));},4000);
function onAssetDeleted(event){const id=String(event.detail?.assetId||'');if(id!==assetId){$('asset').querySelector('option[value="'+id+'"]')?.remove();return;}editor.saved();placementEditor?.reset();assetId='';pendingVersionId=null;assetSequence++;loadSequence++;componentSequence++;$('assetSearch').value='';loadAssets().then(()=>{root.showStage?.('import');notice('模型已删除，可以重新导入。');}).catch(e=>notice(e.message,true));}
document.addEventListener('twinassetdeleted',onAssetDeleted);
let disposed=false;function dispose(){if(disposed)return;disposed=true;canvasEditor.dispose();document.removeEventListener('twinassetdeleted',onAssetDeleted);document.removeEventListener('fullscreenchange',onFullChange);document.removeEventListener('keydown',onEscape);restoreFullPanel();loadSequence++;placementEditor?.dispose();dataEditor.dispose();clearInterval(timer);clearTimeout(searchTimer);clearTimeout(nodeTimer);cancelAnimationFrame(raf);resizeObserver?.disconnect();disposeModel(model);renderer?.dispose();observer.disconnect();}
const observer=new MutationObserver(()=>{if(!root.isConnected)dispose();});observer.observe(document.body,{childList:true,subtree:true});
root.selectAsset=async id=>{if(!canLeave())return;await canvasEditor.save();editor.saved();assetId=String(id);$('assetSearch').value='';await loadAssets();await canvasEditor.open();};
try{const caps=await call(API+'/capabilities/');importCaps=caps;const formats=[...caps.formats,...caps.cad_formats];$('capabilities').textContent=formats.length?'当前支持：'+formats.map(f=>f.toUpperCase()).join(' / ')+(caps.cad_formats.length?'':'。STEP / IGES 转换能力未启用，请先转 GLB。'):'当前服务未启用模型转换，请联系管理员安装转换依赖。';$('modelFile').accept=formats.map(f=>'.'+f).join(',');$('uploadLimit').textContent=`最大 ${caps.max_upload_mb}MB`;$('guideUploadLimit').textContent=caps.max_upload_mb+'MB';checkFile();notice('选择模型文件 → 转换并预览 → 导入模型 → 配置组件与发布。');await loadAssets();await canvasEditor.open();await loadNodes();const iot=await call(API+'/nodes/iot-options/');$('iotDevice').innerHTML='<option value="">不关联</option>'+iot.items.map(d=>`<option value="${esc(d.code)}">${esc(d.code)} · ${esc(d.name)}</option>`).join('');if(!canWrite){for(const id of ['upload','properties','behaviors','profileSave','startImport','target','tolerance','bind','mapDevice','iotDevice']){const el=$(id);if(el.tagName==='FORM')el.querySelectorAll('input,select,button').forEach(e=>e.disabled=true);else el.disabled=true;}}}catch(e){notice(e.message,true);}

}
