import {mapCanvas} from './scene_gis_map.js';
import {applyLayers3D} from './scene_gis_shared.js';

export function publishedGIS({root,host,controls,tree,getModel,getRenderer,onSelect,onEnter,onView,getVisible,getFocus,getBounds,render}){
 if(!document.querySelector('link[data-scene-gis]')){const css=document.createElement('link');css.rel='stylesheet';css.href='/static/css/scene_gis.css'+new URL(import.meta.url).search;css.dataset.sceneGis='1';document.head.append(css);}
 let documentData,resources=[],components=[],map,pending,mode='2.5d',disposed=false;
 /* ==================================================================
    「观众可见」的唯一判据 —— 大屏只认 audience，不认 visible。
    ------------------------------------------------------------------
    图层上有两个长得像的开关：
      · visible  —— **编辑态显隐**：人在画布建模时随手关掉一层图个清静；
      · audience —— **观众可见**：发布出去的这屏能不能看到这一层。
    这个模块是**只读的大屏**（editable:false），所以判据必须是 audience：
    编辑时随手关掉一层，观众那屏就凭空少一整块，而没有任何人改过观众设置 ——
    现场只会说"图缺了"，查三天也查不到是谁关的。
    老文档（audience 未上线前存的）没有这个字段，回落到 visible：
    不能默认 true —— 编辑时故意关掉的底图会在大屏上突然冒出来。
    ================================================================== */
 const audienceOf=layer=>layer?(layer.audience===undefined||layer.audience===null?layer.visible!==false:layer.audience!==false):true;
 const viewTools=document.createElement('span');viewTools.className='gis-view-switch';viewTools.setAttribute('role','group');viewTools.setAttribute('aria-label','模型展示视图');viewTools.hidden=true;for(const [id,label]of[['2d','2D'],['2.5d','2.5D'],['3d','3D']]){const b=document.createElement('button');b.type='button';b.textContent=label;b.dataset.gisView=id;b.setAttribute('aria-pressed',String(id===mode));b.onclick=()=>show(id).catch(e=>{viewTools.title=e.message;});viewTools.append(b);}controls.prepend(viewTools);
 const mapHost=document.createElement('div');mapHost.className='gis-published-map';mapHost.hidden=true;host.append(mapHost);
 function scope(fit=false){if(map&&documentData){map.update(documentData,resources,getVisible(),getFocus());if(fit)map.fit();}}
 async function show(next){mode=next;viewTools.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.gisView===mode)));mapHost.hidden=mode!=='2d';const renderer=getRenderer();if(renderer)renderer.domElement.style.display=mode==='2d'?'none':'block';if(mode==='2d'){if(!map){pending||=mapCanvas(mapHost,{editable:false,getBounds,onSelect,onEnter});map=await pending;if(disposed){map.dispose();return;}}scope(true);map.resize();}else{onView(mode);render();}}
 function load(version){documentData=version.scene_document?structuredClone(version.scene_document):null;
  /* 把「观众可见」落到**渲染真正读的那个字段**上，只改这一处判据、不碰渲染管线：
     `scene_gis_shared.js::applyLayers3D()` 与 `scene_gis_map.js::update()` 都读
     `layer.visible`，直接去改它们等于动编辑器共用的模块，而编辑态**必须**用 visible。
     所以在大屏这份**内存克隆**上做一次换算（不写库、不影响任何人）：
     渲染读 visible，而 visible 的值来自 audience。 */
  for(const layer of (documentData&&documentData.gis&&documentData.gis.layers)||[])layer.visible=audienceOf(layer);
  resources=version.map_images||[];components=version.components;viewTools.hidden=!documentData;if(!documentData){mapHost.hidden=true;const renderer=getRenderer();if(renderer)renderer.domElement.style.display='block';}else if(mode==='2d')show(mode);layers();}
 function layers(){tree.querySelector('.gis-display-layers')?.remove();if(!documentData?.gis)return;const panel=document.createElement('details');panel.className='gis-display-layers';const summary=document.createElement('summary');summary.textContent='显示图层';panel.append(summary);for(const l of [...documentData.gis.layers].reverse()){const label=document.createElement('label'),input=document.createElement('input');input.type='checkbox';
   /* 勾选状态按「观众可见」算（= 观众真的看得到的那一层）。
      这里写回的是 `visible`（本次预览的显示状态），不是 `audience` ——
      写 audience 会有两个问题：① 渲染读的是 visible，勾选框会变成"点了没反应"的死控件；
      ② 大屏是只读的，让人以为在这里改的是发布配置，比不能改更糟。 */
   input.checked=audienceOf(l);input.setAttribute('autocomplete','off');input.setAttribute('aria-label','显示图层 '+l.name);input.onchange=()=>{l.visible=input.checked;scope();render();};label.append(input,document.createTextNode(l.name));panel.append(label);}tree.prepend(panel);}
 return {load,scope,layers,apply(){if(documentData&&getModel())applyLayers3D(getModel(),documentData);},values(rows){if(!map)return;const indexes=new Map(components.map(c=>[c.id,c.path.split('/').at(-1).replace(/^canvas_/, '')]));map.values(rows.map(r=>({...r,editor_id:indexes.get(r.id)})));},dispose(){disposed=true;map?.dispose();mapHost.remove();viewTools.remove();}};
}
