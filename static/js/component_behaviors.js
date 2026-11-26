export function componentBehaviors(model,associations,render,zUp=false){
 const objects=new Map(),base=new Map();let spinning=[],frame=0,last=0;
 model.traverse(o=>{const index=associations.get(o)?.nodes;if(o.userData.twinPlacement)objects.set('placement:'+o.userData.twinPlacement.id,o);else if(index!==undefined)objects.set('node:'+index,o);if(o.material){o.material=Array.isArray(o.material)?o.material.map(m=>m.clone()):o.material.clone();base.set(o,(Array.isArray(o.material)?o.material:[o.material]).map(m=>m.color?.clone()));}});
 const rotations=new Map();model.traverse(o=>rotations.set(o,o.quaternion.clone()));
 function draw(now){frame=0;if(document.hidden||!spinning.length)return;const dt=Math.min((now-last)*.001,.1);last=now;for(const [object,speed]of spinning){if(zUp)object.rotation.z+=dt*speed;else object.rotation.y+=dt*speed;}render();frame=requestAnimationFrame(draw);}
 function update(states){spinning=[];base.forEach((colors,o)=>{(Array.isArray(o.material)?o.material:[o.material]).forEach((m,i)=>{if(colors[i])m.color.copy(colors[i]);});});model.traverse(o=>{o.visible=!o.userData.userHidden;});
  for(const state of states){const object=objects.get(state.instance_key?'placement:'+state.instance_key:'node:'+state.node_index);if(!object)continue;let rotating=false;
   for(const rule of state.behaviors||[]){const point=state.values?.[rule.property];
    /* 数据不可信时不驱动行为（2026-10-26）。原来只判 `point.stale`，
       而 stale 只是一个布尔 —— 网关断了、从没采到过数据，`stale` 也未必是 true
       （老的出参里它只表示"超过硬编码 120 秒"）。用旧值继续转、继续高亮，
       就是让孪生"演戏"：现场设备早停了，模型还在转。
       现在按质量位判：只有 GOOD 才允许驱动动画/高亮/可见性。 */
    const q=point?.quality;
    if(!point||point.value===null||(q&&q!=='GOOD')||(!q&&point.stale))continue;
    const value=point.value,t=rule.threshold??0;const active=({gte:()=>value>=t,gt:()=>value>t,lte:()=>value<=t,lt:()=>value<t,eq:()=>typeof value==='boolean'?Number(value)===t:String(value)===String(t)})[rule.operator||'gte']?.();
    if(rule.kind==='visibility')object.visible=!!active&&!object.userData.userHidden;
    if(active&&rule.kind==='highlight')object.traverse(o=>{for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[]))m.color?.set(rule.color||'#ff4444');});
    if(active&&rule.kind==='rotate'){spinning.push([object,Math.max(-5,Math.min(5,rule.speed??.5))]);rotating=true;}
   }if(!rotating&&rotations.has(object))object.quaternion.copy(rotations.get(object));
  }render();if(spinning.length&&!frame&&!document.hidden){last=performance.now();frame=requestAnimationFrame(draw);}
 }
 return {update,dispose(){cancelAnimationFrame(frame);spinning=[];}};
}
