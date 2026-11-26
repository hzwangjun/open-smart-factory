/* Published asset model inside the existing machine detail drawer. */
import * as THREE from '/static/vendor/three/three.module.min.js';
import { GLTFLoader } from '/static/vendor/three/addons/loaders/GLTFLoader.js';

export function mount(root, machineCode) {
  let disposed=false, renderer, observer, model, timer, frame=0, nodeId=null, versionId=null, refreshing=false;
  let scene, camera, radius=2, azimuth=.6, elevation=.35, pointer=null, spin=0, lastTime=0;
  const center=new THREE.Vector3();
  const controller=new AbortController();
  const heading=document.createElement('div');heading.className='sec-t';heading.textContent='数字孪生模型';
  const message=document.createElement('div');message.className='note';message.textContent='正在读取已绑定模型…';
  const viewport=document.createElement('div');viewport.className='twin-model-viewport';viewport.hidden=true;
  const info=document.createElement('pre');info.className='twin-model-properties';
  /* 质量角标（2026-10-26）：GOOD 时隐藏。挂在 viewport 里，跟着 3D 视口走。 */
  const qualityBadge=document.createElement('div');qualityBadge.className='twin-quality';qualityBadge.hidden=true;viewport.append(qualityBadge);
  root.append(heading,message,viewport,info);
  function release(object){object?.traverse(o=>{o.geometry?.dispose();for(const material of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[])){for(const value of Object.values(material))if(value?.isTexture)value.dispose();material.dispose();}});}
  function cleanup(){if(disposed)return;disposed=true;controller.abort();clearInterval(timer);cancelAnimationFrame(frame);observer?.disconnect();release(model);renderer?.dispose();root.replaceChildren();}
  function draw(){if(disposed||!renderer)return;camera.position.set(center.x+radius*Math.cos(elevation)*Math.sin(azimuth),center.y+radius*Math.sin(elevation),center.z+radius*Math.cos(elevation)*Math.cos(azimuth));camera.lookAt(center);renderer.render(scene,camera);}
  async function get(path){const response=await fetch(path,{credentials:'same-origin',signal:controller.signal,headers:{Accept:'application/json'}});if(!response.ok)throw Error('模型接口暂不可用（'+response.status+'）');const data=await response.json();return data.data??data;}
  function init(){
    scene=new THREE.Scene();camera=new THREE.PerspectiveCamera(45,1,.001,100000);
    renderer=new THREE.WebGLRenderer({antialias:true,alpha:true});renderer.setPixelRatio(Math.min(devicePixelRatio,2));viewport.append(renderer.domElement);
    scene.add(new THREE.HemisphereLight(0xffffff,0x506070,2));const light=new THREE.DirectionalLight(0xffffff,3);light.position.set(3,6,4);scene.add(light);
    observer=new ResizeObserver(()=>{const w=viewport.clientWidth,h=viewport.clientHeight;if(w&&h){renderer.setSize(w,h);camera.aspect=w/h;camera.updateProjectionMatrix();draw();}});observer.observe(viewport);
    renderer.domElement.addEventListener('pointerdown',e=>{pointer={x:e.clientX,y:e.clientY};renderer.domElement.setPointerCapture(e.pointerId);});
    renderer.domElement.addEventListener('pointermove',e=>{if(!pointer)return;azimuth-=(e.clientX-pointer.x)*.008;elevation=Math.max(-1.4,Math.min(1.4,elevation+(e.clientY-pointer.y)*.008));pointer={x:e.clientX,y:e.clientY};draw();});
    renderer.domElement.addEventListener('pointerup',()=>{pointer=null;});
    renderer.domElement.addEventListener('wheel',e=>{e.preventDefault();radius=Math.max(.01,Math.min(100000,radius*Math.exp(e.deltaY*.001)));draw();},{passive:false});
  }
  function animate(now){frame=0;if(disposed||document.hidden||!spin||!model)return;model.rotation.y+=(now-lastTime)*.001*spin;lastTime=now;draw();frame=requestAnimationFrame(animate);}
  /* 数据质量 → 视觉降级（2026-10-26）。
     GOOD：正常；STALE：半透明+降饱和（颜色向灰靠 60%）；BAD：灰+更透；
     UNCERTAIN：不动模型（没数据不等于坏），只在角标说明。
     ⚠ 为什么不用"模型抖动/闪烁"表示 BAD：抖动会被当成"正在加载"，
       而这里要表达的是"数据不可信、别看了"——静止的灰更准确、也不影响性能。 */
  function applyQuality(state){
    const q=state.quality||'GOOD';
    const age=(Object.values(state.values||{})[0]||{}).age_sec;
    qualityBadge.className='twin-quality';
    qualityBadge.hidden=(q==='GOOD');
    if(q==='STALE'){qualityBadge.classList.add('is-stale');qualityBadge.textContent='数据延迟 '+(age??'?')+' 秒';}
    if(q==='BAD'){qualityBadge.classList.add('is-bad');qualityBadge.textContent='数据源离线 · 不显示数值';}
    if(q==='UNCERTAIN'){qualityBadge.classList.add('is-uncertain');qualityBadge.textContent='尚未采集到数据';}
    if(!model)return;
    const dim=q==='STALE'?0.55:(q==='BAD'?0.32:1);
    model.traverse(o=>{for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[])){
      m.transparent=dim<1;m.opacity=dim;m.needsUpdate=true;
      if(q==='BAD')m.color?.set('#9ca3af');       // 灰：明确"这不是真实状态"
      else if(q==='STALE'&&m.color)m.color.lerp(new THREE.Color('#9ca3af'),0.6); // 降饱和
    }});
    draw();
  }
  function apply(state){
    if(!model)return;model.visible=true;spin=0;model.rotation.y=0;
    model.traverse(o=>{const materials=o.material?(Array.isArray(o.material)?o.material:[o.material]):[];materials.forEach((m,i)=>{const color=o.userData.baseColors?.[i];if(color)m.color?.copy(color);});});
    applyQuality(state);
    /* 只有 GOOD 才让行为规则驱动模型：STALE/BAD 时数值是旧的/假的，
       拿它驱动旋转或高亮等于"用过期数据演动画"。 */
    if((state.quality||'GOOD')!=='GOOD'){draw();return;}
    for(const rule of state.behaviors||[]){const point=state.values?.[rule.property];if(!point||point.stale)continue;const value=point.value,threshold=rule.threshold??0;const active=({gte:()=>value>=threshold,gt:()=>value>threshold,lte:()=>value<=threshold,lt:()=>value<threshold,eq:()=>String(value)===String(threshold)})[rule.operator||'gte']?.();
      if(rule.kind==='visibility')model.visible=!!active;
      if(active&&rule.kind==='highlight')model.traverse(o=>{for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[]))m.color?.set(rule.color||'#ff4444');});
      if(active&&rule.kind==='rotate')spin=Math.max(-5,Math.min(5,rule.speed??.5));
    }
    draw();if(spin&&!frame&&!document.hidden){lastTime=performance.now();frame=requestAnimationFrame(animate);}
  }
  async function refresh(){
    if(disposed||document.hidden||!root.isConnected)return;
    const state=await get('/api/v1/twin/nodes/'+nodeId+'/state/');if(disposed)return;
    const version=state.version;
    if(!version||version.status!=='published'||!version.render_url){if(model){scene.remove(model);release(model);model=null;versionId=null;}viewport.hidden=true;info.textContent='';message.textContent='该机台尚未绑定已发布模型；平面展示与业务数据照常可用。';return;}
    if(version.id!==versionId){
      viewport.hidden=false;if(!renderer)init();
      const response=await fetch(version.render_url,{credentials:'same-origin',signal:controller.signal});
      if(!response.ok)throw Error('模型文件暂不可用（'+response.status+'）');
      const loaded=await new GLTFLoader().parseAsync(await response.arrayBuffer(),location.origin+'/');if(disposed){release(loaded.scene);return;}
      if(model){scene.remove(model);release(model);}model=loaded.scene;scene.add(model);versionId=version.id;
      model.traverse(o=>{if(o.material)o.userData.baseColors=(Array.isArray(o.material)?o.material:[o.material]).map(m=>m.color?.clone());});
      const bounds=new THREE.Box3().setFromObject(model);bounds.getCenter(center);radius=Math.max(bounds.getSize(new THREE.Vector3()).length()*1.5,.1);
      const w=viewport.clientWidth,h=viewport.clientHeight;renderer.setSize(w,h);camera.aspect=w/h;camera.updateProjectionMatrix();
    }
    message.textContent=version.version_no+' · '+version.triangle_count+' 三角形 · 拖拽旋转，滚轮缩放';
    const vals=(state.quality==='BAD')
      ? '—（数据源离线，数值不予展示）'      // BAD 时**不显示数值**：显示了就会被当真
      : state.values;
    info.textContent=JSON.stringify({属性:state.properties,设备:state.device_code||'尚未关联IoT',
                                     质量:state.quality||'GOOD',原因:state.quality_reason||'',实时点位:vals},null,2);
    apply(state);
  }
  async function update(){if(refreshing)return;refreshing=true;try{await refresh();}finally{refreshing=false;}}
  (async function(){try{
    const nodes=await get('/api/v1/twin/nodes/?node_type=machine&page_size=200&q='+encodeURIComponent(machineCode));
    if(disposed)return;
    const node=nodes.items.find(n=>n.machine_code===machineCode||n.code===machineCode);
    if(!node){message.textContent='该机台尚未注册孪生节点；平面展示与业务数据照常可用。';return;}
    nodeId=node.id;await update();timer=setInterval(()=>update().catch(error=>{if(!disposed)message.textContent=error.message+'，保留已加载模型。';}),5000);
  }catch(error){if(!disposed)message.textContent=error.message+'；原平面图与业务详情照常可用。';}})();
  return cleanup;
}
