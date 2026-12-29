import * as THREE from 'three';

// Time is measured from the first returned sample, never from the browser clock.
const MAX_GAP=10;
const cyan=0x08cddd,amber=0xff9f23;
const stamp=t=>new Date(t).toLocaleTimeString('zh-CN',{hour12:false});
const localDate=t=>new Date(t).toLocaleDateString('zh-CN');
const point=(p,offset)=>new THREE.Vector3(p.x,p.y,p.z).add(offset);
function routeGeometry(scene,data,choice){
 const group=new THREE.Group(),stage=new THREE.Group();
 const offset=new THREE.Vector3().fromArray(choice.offset);
 const start=Date.parse(data.points[0].ts);
 const samples=data.points.map(p=>({v:point(p,offset),t:(Date.parse(p.ts)-start)/1000}));
 const last=samples.at(-1),f=data.forecast;
 const forecast=f.available?f.points.map(p=>({v:point(p,offset),t:last.t+p.dt})):[];
 const size=new THREE.Box3().setFromPoints([...samples,...forecast].map(s=>s.v)).getSize(new THREE.Vector3()).length();
 const radius=Math.max(.022,Math.min(.17,size*.003));
 const asset=choice.object,original=asset?.position.clone();
 function add(geometry,material,parent=group){
  const o=new THREE.Mesh(geometry,material);parent.add(o);return o;
 }
 function box(parent,color,w,h,d,x,y,z){
  const part=add(new THREE.BoxGeometry(w,h,d),new THREE.MeshStandardMaterial({color,roughness:.55,metalness:.24}),parent);
  part.position.set(x,y,z);part.castShadow=part.receiveShadow=true;return part;
 }
 const cart=new THREE.Group();
 if(choice.example){
  group.add(cart,stage);
  // The training pad is isolated from the published scene. Dimensions are in metres.
  box(stage,0x3b5268,22,.25,8,-3,-.15,1.8);
  for(const z of [-1.6,5.2]){
   box(stage,0xe5ad49,21.6,.018,.07,-3,0,z);
   for(let x=-13;x<=7;x+=2)box(stage,0x8aa0b6,.06,.018,.32,x,0,z);
  }
  for(const [x,z,len,depth] of [[-9.25,0,6.7,1.2],[-6.5,1.8,1.2,3.6],[.1,3.6,14.4,1.2]])
   box(stage,0x536c83,len,.01,depth,x,-.014,z);
  for(const x of [-12,6]){
   for(let j=0;j<3;j++){
    const z=x<0?3:0;
    box(stage,0x183145,1.45,.14,1.24,x,.08+j*.51,z);
    box(stage,0x93acbb,1.37,.4,1.15,x,.31+j*.51,z);
    box(stage,0x1e7187,.58,.14,.02,x,.33+j*.51,z+.58);
   }
  }
  box(cart,0x152e40,1.26,.23,.78,0,.2,0);
  box(cart,0xffae28,1.38,.24,.84,0,.41,0);
  box(cart,0xd3e6ed,1,.12,.72,0,.58,0);
  box(cart,0x38617d,.9,.42,.64,0,.84,0);
  for(const side of [-1,1])box(cart,0xf5cf65,.09,.44,.66,.26*side,.84,0);
  box(cart,0x8bffff,.04,.1,.55,.695,.4,0);
 }
 function overlay(geometry,color){
  const m=add(geometry,new THREE.MeshBasicMaterial({color,depthTest:!!choice.example,depthWrite:false,transparent:true}));
  m.renderOrder=60;return m;
 }
 function path(rows,color,dashed=false){
  const parts=[],axis=new THREE.Vector3(0,1,0),temp=new THREE.Object3D();
  let gaps=0;
  for(let i=1;i<rows.length;i++){
   const a=rows[i-1],b=rows[i];
   if(b.t-a.t>MAX_GAP){gaps++;continue;}
   const dir=b.v.clone().sub(a.v),len=dir.length();
   if(len<1e-7)continue;
   temp.quaternion.setFromUnitVectors(axis,dir.normalize());
   const count=dashed?Math.max(1,Math.min(10,Math.ceil(len/(radius*9)))):1;
   for(let j=0;j<count;j++){
    temp.scale.set(radius,len/count*(dashed ? .65 : 1),radius);
    temp.position.lerpVectors(a.v,b.v,(j+.5)/count);temp.position.y+=radius;
    temp.updateMatrix();parts.push(temp.matrix.clone());
   }
  }
  if(parts.length){
   const mesh=new THREE.InstancedMesh(new THREE.CylinderGeometry(1,1,1,8),
    new THREE.MeshBasicMaterial({color,depthTest:!!choice.example,depthWrite:false,transparent:true}),parts.length);
   parts.forEach((m,i)=>mesh.setMatrixAt(i,m));mesh.renderOrder=60;group.add(mesh);
  }
  return gaps;
 }
 const gaps=path(samples,cyan);
 path([last,...forecast],amber,true);
 for(const [p,c] of [[samples[0],cyan],[last,cyan],[forecast.at(-1),amber]]){
  if(p)overlay(new THREE.SphereGeometry(radius*2.4,14,8),c).position.copy(p.v);
 }
 const cursor=overlay(new THREE.TorusGeometry(radius*6,radius,8,36),0xffffff);
 cursor.rotation.x=Math.PI/2;cursor.renderOrder=61;
 const pos=new THREE.Vector3(),all=samples.concat(forecast);
 scene.add(group);
 function seek(t){
  let n=0;
  while(n+1<all.length&&all[n+1].t<=t)n++;
  const a=all[n],b=all[n+1]||a,gap=b.t-a.t>MAX_GAP&&t>a.t;
  pos.copy(a.v);
  if(!gap&&b!==a)pos.lerp(b.v,(t-a.t)/(b.t-a.t));
  cursor.visible=!gap;cursor.position.copy(pos);cursor.position.y+=radius*2;
  cursor.material.color.set(t>last.t?amber:0xffffff);
  if(choice.example){
   cart.position.copy(pos);
   if(b!==a)cart.rotation.y=-Math.atan2(b.v.z-a.v.z,b.v.x-a.v.x);
  }else if(asset?.parent){
   asset.visible=!gap;
   if(!gap)asset.position.copy(asset.parent.worldToLocal(pos.clone()));
  }
  return (gap?'采样中断':t>last.t?'预测 +'+(t-last.t).toFixed(1)+' 秒':stamp(start+t*1000));
 }
 return {group,asset,gaps,start,observed:last.t,duration:all.at(-1).t,seek,dispose(){
  if(asset){asset.position.copy(original);asset.visible=choice.visible;}
  scene.remove(group);
  group.traverse(o=>{o.geometry?.dispose();o.material?.dispose();if(o.isInstancedMesh)o.dispose();});
 }};
}

export function trajectoryView({host,menu,controls,scene,signal,choices,prepare,draw,fit,restore}){
 const launch=document.createElement('button');
 launch.id='openTrajectory';launch.type='button';launch.hidden=true;launch.textContent='运动轨迹';menu.append(launch);
 const bar=document.createElement('section');bar.hidden=true;bar.className='trajectory-bar';
 bar.setAttribute('aria-label','设备轨迹回放与预测');host.append(bar);
 const field=(type,label,parent=bar)=>{
  const el=document.createElement(type);if(type!=='button')el.setAttribute('aria-label',label);parent.append(el);
  if(type==='input')el.setAttribute('autocomplete','off');
  if(type==='button'){el.type='button';el.textContent=label;}
  return el;
 };
 const badge=field('strong','来源'),device=field('select','轨迹设备'),period=field('select','查询范围');
 for(const [s,title] of [[300,'5 分钟'],[3600,'1 小时'],[86400,'24 小时']])period.add(new Option(title,s));
 period.value='3600';
 const end=field('input','查询截止时间');end.type='datetime-local';end.title='截止时间，留空查询至当前';
 const refresh=field('button','查询'),horizon=field('select','预测时长');
 for(const n of [1,3,5,10])horizon.add(new Option('预测 '+n+' 秒',n));horizon.value='5';
 const exit=field('button','退出'),summary=field('div','历史与预测摘要');
 summary.className='trajectory-summary';summary.setAttribute('role','status');
 const player=field('div','轨迹播放');player.className='trajectory-player';
 const play=field('button','播放',player),slider=field('input','回放时间',player);
 slider.type='range';slider.min='0';slider.step='.01';
 const clock=field('output','回放时刻',player),speed=field('select','播放倍速',player);
 for(const n of [1,2,5,20,100])speed.add(new Option(n+'×',n));
 let list=[],route=null,frame=0,previous=0,request,priorView;
 function pause(){
  cancelAnimationFrame(frame);frame=0;previous=0;play.textContent='播放';
 }
 function seek(t){
  slider.value=String(t);
  clock.textContent=route.seek(t);draw();
 }
 function tick(now){
  const time=Number(slider.value)+(previous?Math.min(.25,(now-previous)/1000)*Number(speed.value):0);
  previous=now;seek(Math.min(time,route.duration));
  if(time>=route.duration)pause();else frame=requestAnimationFrame(tick);
 }
 function clear(){
  request?.abort();pause();route?.dispose();route=null;player.hidden=true;
 }
 function stop(resume=true){
  if(bar.hidden)return;
  clear();bar.hidden=true;launch.hidden=false;
  restore(resume);
  if(resume&&priorView?.dataset.gisView!=='3d')priorView?.click();
  priorView=null;
 }
 async function query(){
  clear();draw();
  const choice=list[device.selectedIndex];
  if(!choice){for(const el of [device,period,end,horizon,refresh])el.hidden=true;badge.textContent='历史回放';summary.textContent='请先在画布绑定可见的设备并发布位置设置。';return;}
  device.hidden=horizon.hidden=false;
  const example=choice.example;
  for(const el of [end,period,refresh])el.hidden=!!example;
  badge.textContent=example?'模拟示例':choice.source==='sim'?'模拟记录':'历史回放';
  const params=new URLSearchParams({horizon:horizon.value});
  if(!example){
   params.set('source',choice.source);params.set('seconds',period.value);
   if(end.value)params.set('end',new Date(end.value).toISOString());
  }
  const path=example?'/api/v1/twin/motion-example/':'/api/v1/wcs/equipments/'+encodeURIComponent(choice.code)+'/trajectory/';
  const controller=request=new AbortController();
  summary.textContent='正在读取轨迹…';
  try{
   const response=await fetch(path+'?'+params,{signal:controller.signal,cache:'no-store',credentials:'same-origin'});
   if(!response.ok)throw Error('轨迹暂不可用，请检查设备权限或时间范围。');
   const raw=await response.json(),data=raw.data??raw;
   if(controller.signal.aborted)return;
   if(!data.points.length){summary.textContent='所选时段暂无同来源坐标，请调整时间范围或检查采集。';draw();return;}
   prepare(choice);
   route=routeGeometry(scene,data,choice);
   const f=data.forecast;
   const history=(example?'示例路线':localDate(route.start)+' · '+stamp(route.start)+' – '+stamp(route.start+route.observed*1000))+
    ' · '+(data.truncated?'最近 ':'')+data.points.length+' 点'+(route.gaps?' · '+route.gaps+' 处断采':'');
   const estimation=f.available?'外推 · '+f.motion+' · '+f.speed_mps+' 米/秒 · 一步回测误差 '+f.validation_mae_m+' 米':f.reason;
   summary.replaceChildren();
   const measured=field('span','历史轨迹',summary),prediction=field('span','预测段',summary);
   measured.textContent=history;prediction.textContent=estimation;
   prediction.title='从最后观测点起推算，仅供仿真。回测样本 '+f.validation_samples+' 个。';
   player.hidden=false;slider.max=String(route.duration);play.disabled=slider.disabled=!route.duration;
   slider.style.setProperty('--trajectory-observed',(route.duration?100*route.observed/route.duration:100)+'%');
   seek(route.observed);fit(route.group);draw();
  }catch(e){
   if(!controller.signal.aborted){clear();summary.textContent=e.message.startsWith('请先进入')?e.message:'轨迹读取失败，请检查采集、权限与时间范围后重试。';draw();}
  }
 }
 launch.onclick=()=>{
  list=choices();menu.open=false;
  priorView=controls.querySelector('[data-gis-view][aria-pressed=true]');
  controls.querySelector('[data-gis-view="3d"]')?.click();
  device.replaceChildren();
  for(const row of list)device.add(new Option(row.name));
  bar.hidden=false;launch.hidden=true;query();
 };
 device.onchange=period.onchange=refresh.onclick=horizon.onchange=query;
 play.onclick=()=>{
  if(frame){pause();return;}
  if(Number(slider.value)>=route.duration-.001||Math.abs(Number(slider.value)-route.observed)<.001)seek(0);
  play.textContent='暂停';frame=requestAnimationFrame(tick);
 };
 slider.oninput=()=>{pause();seek(Number(slider.value));};
 exit.onclick=()=>stop();
 document.addEventListener('visibilitychange',()=>{if(document.hidden)pause();},{signal});
 document.addEventListener('keydown',e=>{if(e.key==='Escape')stop();},{signal});
 controls.addEventListener('click',e=>{
  if(!bar.hidden&&e.target.closest('[data-gis-view],#startMotion'))priorView=null;
  if(e.target.closest('[data-gis-view],#wsSceneLayers,#wsSceneToggle,#startMotion'))stop();
 },{capture:true,signal});
 document.getElementById('btnTopology')?.addEventListener('click',()=>stop(),{signal});
 return {stop,get open(){return !bar.hidden;},get group(){return route?.group;},get asset(){return route?.asset;},get clearance(){return bar.offsetHeight+24;},
  dispose(){stop(false);launch.remove();bar.remove();}};
}
