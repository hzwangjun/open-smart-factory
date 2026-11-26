import {call,esc} from './runtime_client.js';
export function batchControls(root,canWrite,getVersion,canLeave,updated){
 const $=id=>root.querySelector('#'+id);let versionId=null,components=[],selection=new Set(),plan=null,busy=false;
 function invalidate(){plan=null;$('batchApply').disabled=true;$('batchResult').replaceChildren();$('batchStatus').textContent='';}
 function filtered(){const q=$('batchSearch').value.trim().toLowerCase();return components.filter(c=>(c.name+' '+c.path).toLowerCase().includes(q));}
 function draw(){const rows=filtered();$('batchComponents').innerHTML=rows.slice(0,500).map(c=>`<label title="${esc(c.path)}"><input autocomplete="off" type="checkbox" value="${c.id}" ${selection.has(c.id)?'checked':''} ${canWrite?'':'disabled'}><span>${esc(c.name)}<small>${esc(c.path)}</small></span></label>`).join('');$('batchCount').textContent=`已选 ${selection.size} 项 · 匹配 ${rows.length} 项${rows.length>500?'（请筛选，最多显示500项）':''}`;}
 $('batchSearch').oninput=draw;
 $('batchComponents').onchange=e=>{const id=Number(e.target.value);if(e.target.checked){if(selection.size>=500){e.target.checked=false;$('batchStatus').textContent='每次最多选择500项';return;}selection.add(id);}else selection.delete(id);invalidate();draw();};
 $('batchSelect').onclick=()=>{for(const c of filtered().slice(0,500)){if(selection.size>=500)break;selection.add(c.id);}invalidate();draw();};$('batchClear').onclick=()=>{selection.clear();invalidate();draw();};
 for(const id of ['batchOperation','batchTemplate','batchKind','batchField','batchPrefix','batchOverwrite'])$(id).addEventListener('input',()=>{invalidate();$('batchMatchFields').hidden=$('batchOperation').value==='copy';});
 function payload(){if(!selection.size)throw Error('请先选择组件');const source=$('batchTemplate').value;if($('batchOperation').value==='copy'&&!source)throw Error('请选择已保存配置的模板组件');return {operation:$('batchOperation').value,component_ids:[...selection],source_component_id:source?Number(source):null,kind:$('batchKind').value,match_field:$('batchField').value,prefix:$('batchPrefix').value,overwrite:$('batchOverwrite').checked};}
 async function run(apply){if(busy)return;if(!canLeave())return;if(apply&&!plan)throw Error('请先预览配置');const version=getVersion();if(!version?.import_confirmed)throw Error('请先导入模型');busy=true;root.querySelectorAll('#batchBinding input,#batchBinding select,#batchBinding button').forEach(e=>e.disabled=true);
 try{const data=apply?{...plan.payload,preview:false,plan_token:plan.token}:{...payload(),preview:true};const response=await call('/api/v1/twin/versions/'+version.id+'/batch-bind/','POST',data);if(getVersion()?.id!==version.id||!root.isConnected)return;
 $('batchResult').innerHTML=response.items.map(r=>`<div class="batch-result-row"><strong>${esc(r.name)}</strong><span>${esc(r.target?.name||r.target?.code||'')}</span><span>${r.status==='ready'?'✓ ':r.status==='error'?'! ':''}${esc(r.reason)}</span></div>`).join('');
 $('batchStatus').textContent=apply?`已应用 ${response.applied} 项配置`:`可应用 ${response.ready} 项，其余保留；请核对后确认`;
 plan=apply?null:{token:response.plan_token,payload:data};$('batchApply').disabled=!plan||!response.ready||response.items.some(r=>r.status==='error');if(apply)await updated();
 }finally{busy=false;const applyDisabled=$('batchApply').disabled;root.querySelectorAll('#batchBinding input,#batchBinding select,#batchBinding button').forEach(e=>e.disabled=!canWrite);$('batchApply').disabled=applyDisabled||!canWrite;}}
 for(const [id,apply]of [['batchPreview',false],['batchApply',true]])$(id).onclick=()=>run(apply).catch(e=>{$('batchStatus').textContent=e.message;});
 if(!canWrite)root.querySelectorAll('#batchBinding input,#batchBinding select,#batchBinding button').forEach(e=>e.disabled=true);
 return {load(version){if(versionId===version?.id)return;versionId=version?.id;components=version?.components||[];selection.clear();invalidate();$('batchSearch').value='';$('batchTemplate').innerHTML='<option value="">不使用模板</option>'+components.map(c=>`<option value="${c.id}">${esc(c.name)} · ${esc(c.path)}</option>`).join('');draw();},invalidate};
}
