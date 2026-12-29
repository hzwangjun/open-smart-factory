// 只有采集点的 collected_at 表示采集时刻。业务值的时间是接口快照时间。
const timeFormat=new Intl.DateTimeFormat('zh-CN',{dateStyle:'short',timeStyle:'medium',hour12:false});
const statusText=new Map(Object.entries({
 running:'运行中',standby:'待机',fault:'故障',maintenance:'保养',retired:'停用',
 online:'在线',offline:'离线',manual:'手动',estop:'急停',
}));

export function componentReading(point,key){
 if(!point)return '暂无数据';
 const time=point.quality&&point.collected_at?Date.parse(point.collected_at):NaN;
 const updated=Number.isFinite(time)?' · 最后采集 '+timeFormat.format(time):'';
 const {value,quality,quality_reason:reason}=point;
 if(quality==='BAD')return (reason||'通讯异常')+updated;
 if(quality==='UNCERTAIN')return reason||'等待首次采集';
 if(point.stale||quality==='STALE')return (reason||'数据已过期')+updated;
 if(value==null||(quality&&quality!=='GOOD'))return '暂无可信数据';
 if(typeof value==='boolean'){
  if(key==='running'||key==='iot.running')return (value?'运行中':'未运行')+updated;
  return (value?'是':'否')+updated;
 }
 const numeric=typeof value==='number'&&!Number.isInteger(value)?Number(value.toPrecision(6)):value;
 const text=key==='status'&&statusText.has(value)?statusText.get(value):String(numeric);
 return text+(point.unit?' '+point.unit:'')+updated;
}

export function componentBehaviors(model,associations,render,zUp=false){
 const objects=new Map(),base=new Map();let spinning=[],frame=0,last=0;
 model.traverse(o=>{const index=associations.get(o)?.nodes;if(o.userData.twinPlacement)objects.set('placement:'+o.userData.twinPlacement.id,o);else if(index!==undefined)objects.set('node:'+index,o);if(o.material){o.material=Array.isArray(o.material)?o.material.map(m=>m.clone()):o.material.clone();base.set(o,(Array.isArray(o.material)?o.material:[o.material]).map(m=>m.color?.clone()));}});
 const rotations=new Map();model.traverse(o=>rotations.set(o,o.quaternion.clone()));
 function draw(now){frame=0;if(document.hidden||!spinning.length)return;const dt=Math.min((now-last)*.001,.1);last=now;for(const [object,speed]of spinning){if(zUp)object.rotation.z+=dt*speed;else object.rotation.y+=dt*speed;}render();frame=requestAnimationFrame(draw);}
 function update(states){spinning=[];base.forEach((colors,o)=>{(Array.isArray(o.material)?o.material:[o.material]).forEach((m,i)=>{if(colors[i])m.color.copy(colors[i]);});});model.traverse(o=>{o.visible=!o.userData.userHidden;});
  for(const state of states){const object=objects.get(state.instance_key?'placement:'+state.instance_key:'node:'+state.node_index);if(!object)continue;let rotating=false;
   for(const rule of state.behaviors||[]){const point=state.values?.[rule.property];
    // 业务值只有 stale 标记。采集点另须质量可信，两者不能相互覆盖。
    if(point?.value==null||point.stale||(point.quality&&point.quality!=='GOOD'))continue;
    const value=point.value,t=rule.threshold??0;const active=({gte:()=>value>=t,gt:()=>value>t,lte:()=>value<=t,lt:()=>value<t,eq:()=>typeof value==='boolean'?Number(value)===t:String(value)===String(t)})[rule.operator||'gte']?.();
    if(rule.kind==='visibility')object.visible=!!active&&!object.userData.userHidden;
    if(active&&rule.kind==='highlight')object.traverse(o=>{for(const m of(o.material?(Array.isArray(o.material)?o.material:[o.material]):[]))m.color?.set(rule.color||'#ff4444');});
    if(active&&rule.kind==='rotate'){spinning.push([object,Math.max(-5,Math.min(5,rule.speed??.5))]);rotating=true;}
   }if(!rotating&&rotations.has(object))object.quaternion.copy(rotations.get(object));
  }
  if(!spinning.length&&frame){cancelAnimationFrame(frame);frame=0;}
  render();if(spinning.length&&!frame&&!document.hidden){last=performance.now();frame=requestAnimationFrame(draw);}
 }
 return {update,dispose(){cancelAnimationFrame(frame);spinning=[];}};
}
