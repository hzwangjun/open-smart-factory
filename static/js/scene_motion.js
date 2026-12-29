import {createRackMotion} from './asrs_motion.js';
import {createFactoryMotion} from './factory_motion.js';

// Local simulation only. No telemetry writes, warehouse dispatch or device commands.
export function sceneMotion({host,menu,tree,controls,focus,current,prepare,render,refit,resume,signal}){
 const button=(label,parent)=>{
  const b=document.createElement('button');
  b.type='button';b.textContent=label;parent.append(b);return b;
 };
 const launch=button('作业演示',menu);
 launch.hidden=true;launch.id='startMotion';
 const bar=document.createElement('section');
 bar.className='scene-motion';bar.hidden=true;bar.setAttribute('aria-label','模拟作业回放');
 host.append(bar);
 const badge=document.createElement('strong'),phase=document.createElement('span');
 badge.textContent='模拟作业';phase.className='motion-phase';
 bar.append(badge);
 function select(label){
  const el=document.createElement('select');el.setAttribute('aria-label',label);bar.append(el);return el;
 }
 const area=select('演示区域'),level=select('展示层');
 bar.append(phase);
 const play=button('暂停',bar),slider=document.createElement('input');
 slider.type='range';slider.setAttribute('autocomplete','off');slider.setAttribute('aria-label','模拟作业进度');
 slider.min='0';slider.step='0.01';bar.append(slider);
 const speed=select('播放速度'),exit=button('退出',bar);
 for(const n of [.5,1,2,4])speed.add(new Option(n+'×',n));
 speed.value='1';
 let choices=[],active=null,origin=null,priorView=null,animation=0,previous=0,time=0,playing=false,generation=0;
 function update(entry,version){
  const objects=new Map(),doc=version?.scene_document;
  entry?.traverse(o=>{if(o.userData.canvas_id)objects.set(o.userData.canvas_id,o);});
  choices=[];
  area.replaceChildren();
  const rooms=new Set((doc?.nodes||[]).filter(n=>n.navigation?.role==='device').map(n=>n.parent_id));
  for(const spec of doc?.nodes||[]){
   const anchor=objects.get(spec.id),snapshot=version.asrs_snapshots?.[spec.id];
   if(!anchor||(!snapshot&&(spec.navigation?.role!=='workshop'||!rooms.has(spec.id))))continue;
   const layer=doc.gis?.layers?.find(l=>l.id===spec.layer_id);
   if((layer?.audience??layer?.visible)===false)continue;
   area.add(new Option(spec.name||anchor.name,choices.length));
   choices.push({anchor,spec,snapshot,documentData:doc});
  }
  launch.hidden=!choices.length;area.hidden=choices.length<2;
 }
 function show(){
  slider.value=String(time);
  const label=active.seek(time);
  if(phase.textContent!==label)phase.textContent=label;
  render();
 }
 function tick(now){
  if(!active||!playing||document.hidden)return;
  if(previous)time=(time+Math.min(.1,(now-previous)/1000)*Number(speed.value))%active.duration;
  previous=now;show();animation=requestAnimationFrame(tick);
 }
 function run(on){
  cancelAnimationFrame(animation);playing=on;previous=0;play.textContent=on?'暂停':'播放';
  if(on&&!document.hidden)animation=requestAnimationFrame(tick);
 }
 function clear(){
  generation++;run(false);active?.dispose();active=null;
 }
 function stop(restore=true){
  if(bar.hidden)return;
  clear();bar.hidden=true;launch.hidden=!choices.length;
  const before=origin;origin=null;
  if(restore&&before){
   focus(before);
   if(priorView?.dataset.gisView!=='3d')priorView?.click();
   resume();
  }
  priorView=null;
 }
 async function start(){
  const choice=choices[area.selectedIndex];if(!choice)return;
  clear();const request=generation;
  if(bar.hidden)origin=current();
  menu.open=false;tree.hidden=true;bar.hidden=false;launch.hidden=true;
  slider.disabled=play.disabled=true;level.hidden=true;
  phase.textContent='准备作业演示…';
  try{
   await prepare(choice.anchor);
   if(request!==generation)return;
   active=choice.snapshot?createRackMotion(choice):createFactoryMotion(choice);
   if(choice.snapshot){
    level.replaceChildren(new Option('整库','0'));
    for(let i=1;i<=choice.snapshot.levels;i++)level.add(new Option(i+' 层',i));
    level.hidden=false;
   }
   slider.max=String(active.duration);slider.disabled=play.disabled=false;time=0;
   show();refit(choice.anchor);render();run(true);
  }catch(e){
   if(request!==generation)return;
   clear();phase.textContent=e.message;
  }
 }
 launch.onclick=()=>{
  const idx=choices.findIndex(c=>c.anchor===current());
  if(idx>=0)area.selectedIndex=idx;
  priorView=controls.querySelector('[data-gis-view][aria-pressed=true]');
  controls.querySelector('[data-gis-view="3d"]')?.click();
  start();
 };
 exit.onclick=()=>stop();area.onchange=start;
 level.onchange=()=>{active?.setLevel(Number(level.value));render();};
 play.onclick=()=>run(!playing);
 slider.oninput=()=>{if(active){run(false);time=Number(slider.value);show();}};
 document.addEventListener('visibilitychange',()=>{if(active)run(playing);},{signal});
 document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!bar.hidden)stop();},{signal});
 controls.addEventListener('click',e=>{
  if(!bar.hidden&&e.target.closest('[data-gis-view]'))priorView=null;
  if(e.target.closest('[data-gis-view],#wsSceneLayers,#wsSceneToggle'))stop();
 },{signal,capture:true});
 document.getElementById('btnTopology')?.addEventListener('click',()=>stop(),{signal});
 return {update,stop,get clearance(){return bar.offsetHeight+24;},get group(){return active?.group;},get open(){return !bar.hidden;},get running(){return !!active;},
  dispose(){stop(false);bar.remove();launch.remove();}};
}
