import {call,esc} from './runtime_client.js';

// Business data is saved independently from the canvas draft.
export function mountZoneConfig(container,{getNode,canWrite,notice,onChanged,onCreated,onLink,onDetach,onDeviceChange}) {
 let seq=0,disposed=false,shownId=null;
 const field=(label,key,value,type='text')=>`<label>${label}<input autocomplete="off" data-zone-field="${key}" type="${type}" value="${esc(value??'')}"></label>`;
 const choice=(label,key,value,items)=>`<label>${label}<select data-zone-field="${key}">${(items||[]).map(o=>`<option value="${esc(o.value)}" ${o.value===value?'selected':''}>${esc(o.label)}</option>`).join('')}</select></label>`;
 async function write(path,method,body){const headers={'Accept':'application/json','X-CSRFToken':document.querySelector('meta[name="csrf-token"]').content};if(body)headers['Content-Type']='application/json';const response=await fetch(path,{method,headers,credentials:'same-origin',body:body?JSON.stringify(body):undefined});const raw=await response.json();if(!response.ok)throw Error(raw.message||raw.detail||'操作失败');return {...(raw.data||{}),warnings:raw.warnings||[]};}
 async function select(){
  const selected=getNode(),id=selected?.zone_ref,request=++seq;
  if(!id&&selected?.floor_ref){
   const floorId=selected.floor_ref,key='floor:'+floorId;if(shownId===key)return;shownId=key;container.hidden=false;
   container.innerHTML='<details><summary>在此楼层新建区域</summary><p class="muted">创建后会加入当前画布，并建立实际区域资料。</p>'+field('区域编码','new-code','')+field('区域名称','new-name','')+field('原点 X（毫米）','new-ox',0,'number')+field('原点 Y（毫米）','new-oy',0,'number')+field('宽度（毫米）','new-w',10000,'number')+field('深度（毫米）','new-h',10000,'number')+'<button type="button" data-floor-create>创建区域</button><p data-floor-status role="status"></p></details>';
   container.querySelectorAll('input,button').forEach(el=>el.disabled=!canWrite);
   container.querySelector('[data-floor-create]').onclick=async e=>{if(!canWrite)return;const button=e.currentTarget,status=container.querySelector('[data-floor-status]'),get=k=>container.querySelector('[data-zone-field="new-'+k+'"]');button.disabled=true;try{const code=get('code').value.trim(),name=get('name').value.trim(),ox=Number(get('ox').value),oy=Number(get('oy').value),w=Number(get('w').value),h=Number(get('h').value);if(!code||!name||![ox,oy,w,h].every(Number.isFinite)||w<200||w>200000||h<200||h>200000)throw Error('请填写区域编码、名称和有效尺寸（0.2～200 米）');if(getNode()?.floor_ref!==floorId)throw Error('选择已改变，请重新选择楼层');const result=await write('/api/v1/mdm/zones/','POST',{floor:floorId,code,name,kind:'machine',workshop:'',ox,oy,w,h});try{await onCreated(result,{floorNode:true,id:floorId});notice?.('区域已创建并加入画布');}catch(err){status.textContent='区域已创建，但未加入画布：'+err.message+'；可重新生成楼层场景。';notice?.(status.textContent,true);}}catch(err){status.textContent=err.message;}finally{button.disabled=!canWrite;}};
   return;
  }
  if(!id&&selected?.kind==='floor'&&selected.navigation?.role==='workshop'){
   const nodeId=selected.id,key='link:'+nodeId;if(shownId===key)return;shownId=key;container.hidden=false;container.textContent='正在读取可关联区域…';
   try{const tree=await call('/api/v1/mdm/site/tree/');if(disposed||request!==seq||getNode()?.id!==nodeId)return;const zones=[];for(const b of tree.buildings||[])for(const f of b.floors||[])for(const z of f.zones||[])if(z.access==='full')zones.push(z);
    container.innerHTML='<details><summary>关联实际区域</summary><p class="muted">关联后可维护区域资料及设备归属，不会修改区域或画布位置。</p><label>实际区域<select data-zone-link><option value="">请选择实际区域</option>'+zones.map(z=>`<option value="${z.id}">${esc(z.display||z.name)}</option>`).join('')+'</select></label><button type="button" data-zone-link-save>关联区域</button><p data-zone-link-status role="status"></p></details>';
    const select=container.querySelector('[data-zone-link]'),button=container.querySelector('[data-zone-link-save]'),status=container.querySelector('[data-zone-link-status]');select.disabled=button.disabled=!canWrite;
    button.onclick=async()=>{if(!canWrite)return;button.disabled=true;try{const zoneId=Number(select.value);if(!zoneId)throw Error('请选择实际区域');await onLink(nodeId,zoneId);notice?.('已关联实际区域');}catch(e){status.textContent=e.message;notice?.(e.message,true);}finally{button.disabled=!canWrite;}};
   }catch(e){if(!disposed&&request===seq)container.textContent='区域读取失败：'+e.message;}return;
  }
  if(!id){shownId=null;container.hidden=true;container.replaceChildren();return;}
  if(id===shownId)return;
  container.hidden=false;container.textContent='正在读取实际区域…';
  try{
   const [zone,listing]=await Promise.all([call('/api/v1/mdm/zones/'+id+'/'),call('/api/v1/mdm/machines/all/')]);
   if(disposed||request!==seq||getNode()?.zone_ref!==id)return;
   const machines=listing.results||listing.data||listing||[];shownId=id;
   const shops=zone.workshop_options||[];if(!shops.some(o=>o.value===zone.workshop))shops.unshift({value:zone.workshop,label:zone.workshop?'当前所属车间':'全厂共用'});
   container.innerHTML='<details><summary>实际区域与设备归属</summary><p class="muted">以下操作立即修改实际资料，并同步当前画布。</p>'+field('区域名称','name',zone.name)+choice('区域类型','kind',zone.kind,zone.kind_options)+choice('所属车间','workshop',zone.workshop,shops)+field('原点 X（毫米）','ox',zone.ox,'number')+field('原点 Y（毫米）','oy',zone.oy,'number')+field('宽度（毫米）','w',zone.w,'number')+field('深度（毫米）','h',zone.h,'number')+'<button type="button" data-zone-save>保存区域</button><label>设备<select data-zone-machine><option value="">请选择设备</option>'+machines.map(m=>`<option value="${m.id}">${esc(m.name)} · ${esc(m.code)}${m.space_zone===id?' · 本区域':''}</option>`).join('')+'</select></label><button type="button" data-zone-assign>分配到本区域</button><button type="button" data-zone-remove>从本区域移出</button><p data-zone-status role="status"></p></details>';
   const status=container.querySelector('[data-zone-status]');
   const details=container.querySelector('details');
   const extra=document.createElement('div');
   extra.innerHTML='<details><summary>新建同层区域</summary>'+field('新区域编码','new-code','')+field('新区域名称','new-name','')+field('原点 X（毫米）','new-ox',Number(zone.ox)+Number(zone.w),'number')+field('原点 Y（毫米）','new-oy',zone.oy,'number')+field('宽度（毫米）','new-w',zone.w,'number')+field('深度（毫米）','new-h',zone.h,'number')+'<button type="button" data-zone-create>创建区域</button><p class="muted">沿用当前区域的类型和车间，默认放在右侧。</p></details><button type="button" data-zone-delete>删除实际区域</button><p class="muted">被设备、节点或画布引用的区域不可删除。</p>';
   details.insertBefore(extra,status);const detach=document.createElement('button');detach.type='button';detach.textContent='解除画布关联';detach.onclick=async()=>{if(!canWrite)return;try{await onDetach(selected.id,id);notice?.('已解除画布关联，实际区域未删除');}catch(e){status.textContent=e.message;notice?.(e.message,true);}};details.insertBefore(detach,status);
   container.querySelectorAll('input,button,select').forEach(el=>el.disabled=!canWrite);
   async function act(button,fn,machineId){if(!canWrite)return;button.disabled=true;try{const result=await fn();status.textContent=result?.skipped?.length?'部分设备未分配：'+result.skipped.map(x=>x.reason).join('；'):'已保存实际资料';if(result?.warnings?.length)status.textContent+='；'+result.warnings.map(w=>typeof w==='string'?w:(w.message||w.detail||'请检查区域位置')).join('；');if((button.hasAttribute('data-zone-assign')&&result?.moved)||(button.hasAttribute('data-zone-remove')&&result?.id)){try{status.textContent=await onDeviceChange(id,selected.id,machineId,button.hasAttribute('data-zone-remove'));}catch(e){status.textContent='实际归属已更改，但画布未同步：'+e.message;}}if(button.hasAttribute('data-zone-create')){try{if(!onCreated)throw Error('画布同步不可用');await onCreated(result,zone);}catch(e){status.textContent+='；区域已创建，但未加入画布：'+e.message+'。可从厂区树重新定位或重新生成场景。';}}notice?.(status.textContent);onChanged?.();}catch(e){status.textContent=e.message;}finally{button.disabled=false;}}
   container.querySelector('[data-zone-save]').onclick=e=>act(e.currentTarget,()=>{const data={};container.querySelectorAll('[data-zone-field]').forEach(el=>{if(!el.dataset.zoneField.startsWith('new-'))data[el.dataset.zoneField]=el.type==='number'?Number(el.value):el.value;});return write('/api/v1/mdm/zones/'+id+'/','PATCH',data);});
   container.querySelector('[data-zone-assign]').onclick=e=>{const mid=Number(container.querySelector('[data-zone-machine]').value);return act(e.currentTarget,()=>{if(!mid)throw Error('请先选择设备');return call('/api/v1/mdm/zones/'+id+'/machines/','POST',{machine_ids:[mid]});},mid);};
   container.querySelector('[data-zone-remove]').onclick=e=>{const mid=Number(container.querySelector('[data-zone-machine]').value);return act(e.currentTarget,()=>{if(!mid)throw Error('请先选择设备');return call('/api/v1/mdm/zones/'+id+'/machines/'+mid+'/','DELETE');},mid);};
   container.querySelector('[data-zone-create]').onclick=e=>act(e.currentTarget,()=>{const get=key=>container.querySelector('[data-zone-field="new-'+key+'"]'),code=get('code').value.trim(),name=get('name').value.trim(),ox=Number(get('ox').value),oy=Number(get('oy').value),w=Number(get('w').value),h=Number(get('h').value);if(!code||!name)throw Error('请填写区域编码和名称');if(![ox,oy,w,h].every(Number.isFinite)||w<=0||h<=0)throw Error('请填写有效的位置和尺寸');return write('/api/v1/mdm/zones/','POST',{floor:zone.floor,code,name,kind:zone.kind,workshop:zone.workshop,ox,oy,w,h});});
   container.querySelector('[data-zone-delete]').onclick=e=>act(e.currentTarget,()=>{if(!window.confirm('确定删除实际区域“'+zone.name+'”？此操作影响主数据。'))throw Error('已取消删除');return call('/api/v1/mdm/zones/'+id+'/','DELETE');});
  }catch(e){if(!disposed&&request===seq)container.textContent='区域读取失败：'+e.message;}
 }
 return {select,dispose(){disposed=true;seq++;container.replaceChildren();}};
}
