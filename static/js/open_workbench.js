import {mount as mountIotSources} from './iot_sources.js';
import { call, esc, ui } from './runtime_client.js';

export async function mount(root) {
if (!root || root.dataset.openRuntimeReady) return;
root.dataset.openRuntimeReady='1';
const {$,notice,action}=ui(root);

const API='/api/v1/open';let devices=[];
const id=()=>crypto.randomUUID();
function options(rows,name){return rows.map(r=>`<option value="${r.id}">${esc(name(r))}</option>`).join('');}
async function logs(){const d=await call(API+'/calls/'+(root.dataset.mode==='ai'?'?kind=ai':''));$('callRows').innerHTML=d.items.map(r=>`<tr><td>${r.id} / ${esc(r.kind)}</td><td>${esc(r.status)}</td><td>${r.duration_ms}ms</td><td>${esc(r.error_message||r.request_id)}</td></tr>`).join('')||'<tr><td colspan="4">暂无调用</td></tr>';}
async function example(){if(!$('device').value)throw Error('请先在开放平台配置设备和物模型');const data=await call(API+'/devices/'+$('device').value+'/properties/');const values={};for(const p of data.properties){let value='demo';if(['int','float'].includes(p.data_type))value=0;else if(p.data_type==='bool')value=false;else if(p.data_type==='enum')value=Array.isArray(p.enum_values)?p.enum_values[0]:Object.keys(p.enum_values||{})[0]||'0';values[p.identifier]=value;}$('telemetry').value=JSON.stringify({message_id:id(),collected_at:new Date().toISOString(),values},null,2);}
if ($('rotateToken')) $('rotateToken').onclick=action(async()=>{const d=await call(API+'/devices/'+$('device').value+'/ingest-token/','POST',{});$('ingestToken').value=d.token_plain_once;$('deviceResult').textContent='令牌已生成并填入密码框，仅显示本次；上报地址：'+d.endpoint;notice('设备令牌已轮换，请更新采集网关中的令牌');});
if ($('revokeToken')) $('revokeToken').onclick=action(async()=>{await call(API+'/devices/'+$('device').value+'/ingest-token/','DELETE');$('ingestToken').value='';notice('设备令牌已撤销');});
if ($('history')) $('history').onclick=action(async()=>{const d=await call(API+'/devices/'+$('device').value+'/history/');const latest=await call(API+'/devices/'+$('device').value+'/properties/');$('deviceResult').textContent=JSON.stringify({latest:latest.properties,history:d.items},null,2);});
if ($('device')) $('device').onchange=action(async()=>{$('ingestToken').value='';await example();});if ($('telemetryExample')) $('telemetryExample').onclick=action(example);
if ($('ingest')) $('ingest').onclick=action(async()=>{const device=devices.find(d=>d.id===Number($('device').value));if(!device||!$('ingestToken').value)throw Error('请选择设备并填写令牌');const response=await fetch(API+'/ingest/'+encodeURIComponent(device.code)+'/',{method:'POST',credentials:'omit',headers:{'Content-Type':'application/json',Authorization:'Bearer '+$('ingestToken').value},body:JSON.stringify(JSON.parse($('telemetry').value))});const data=await response.json();$('deviceResult').textContent=JSON.stringify(data,null,2);if(!response.ok)throw Error(data.message||data.detail||'上报失败');notice('真实上报已接收，可在「孪生配置 → 模型资产」关联此设备查看属性驱动画面');});
if ($('newRequestId')) $('newRequestId').onclick=()=>{$('requestId').value=id();$('confirmSend').checked=false;};
if ($('sample')) $('sample').onclick=action(async()=>{$('payload').value=JSON.stringify((await call(API+'/northbound/apis/'+$('api').value+'/sample-payload/')).payload,null,2);});
if ($('dryRun')) $('dryRun').onclick=action(async()=>{$('apiResult').textContent=JSON.stringify(await call(API+'/northbound/apis/'+$('api').value+'/dry-run/','POST',{payload:JSON.parse($('payload').value)}),null,2);});
if ($('execute')) $('execute').onclick=action(async()=>{if(!$('confirmSend').checked)throw Error('请先核对并勾选允许真实发送');try{$('apiResult').textContent=JSON.stringify(await call(API+'/northbound/apis/'+$('api').value+'/execute/','POST',{request_id:$('requestId').value,payload:JSON.parse($('payload').value)}),null,2);}finally{await logs();}});
if ($('invoke')) $('invoke').onclick=action(async()=>{if(!$('provider').value)throw Error('请先在 AI 接入页配置服务');try{$('aiResult').textContent=JSON.stringify(await call(API+'/ai-providers/'+$('provider').value+'/invoke/','POST',{request_id:id(),prompt:$('prompt').value}),null,2);}finally{await logs();}});
$('logs').onclick=action(logs);if ($('requestId')) $('requestId').value=id();
if ($('rotateInboundToken')) $('rotateInboundToken').onclick=action(async()=>{const system=$('inboundSystem').value;if(!system)throw Error('请先配置外部系统');const data=await call(API+'/northbound/systems/'+system+'/inbound-token/','POST',{});$('inboundToken').value=data.token_plain_once;$('inboundResult').textContent='入向地址：'+data.endpoint_pattern+'\n使用 Authorization: Bearer <令牌> 和 Idempotency-Key 请求头。接收结果为映射收据，不自动修改业务单据。';notice('入向令牌已轮换，请更新外部调用方');});
if ($('revokeInboundToken')) $('revokeInboundToken').onclick=action(async()=>{const system=$('inboundSystem').value;if(!system)throw Error('请先配置外部系统');await call(API+'/northbound/systems/'+system+'/inbound-token/','DELETE');$('inboundToken').value='';notice('入向令牌已撤销');});
$('runtimeRefresh').onclick=action(refresh);
async function refresh(){
 const jobs=[];
 if($('inboundSystem')) jobs.push(call(API+'/northbound/systems/?page_size=200&business_direction=north').then(d=>{$('inboundSystem').innerHTML=options(d.items||d.results||[],x=>x.code+' · '+x.name);}));
 if($('device')) jobs.push(call(API+'/devices/?page_size=200').then(d=>{devices=d.items||d.results||[];$('device').innerHTML=options(devices,x=>x.code+' · '+x.name);}));
 if($('api')) jobs.push(call(API+'/northbound/apis/?page_size=200&business_direction=north').then(d=>{$('api').innerHTML=options(d.items||d.results||[],x=>x.system_name+' / '+x.name+' · '+x.path);}));
 if($('provider')) jobs.push(call(API+'/ai-providers/').then(d=>{$('provider').innerHTML=options(d.items||d.results||[],x=>x.name+' / '+x.model_name);}));
 const results=await Promise.allSettled(jobs);if(!root.isConnected)return;
 const failed=results.find(r=>r.status==='rejected');notice(failed?'部分配置读取失败：'+failed.reason.message:'配置已刷新',!!failed);
 if(devices.length)try{await example();}catch(e){notice(e.message,true);}
 try{await logs();}catch(e){$('callRows').innerHTML='<tr><td colspan="4">调用记录暂不可查看</td></tr>';}
}
await refresh();
if(root.dataset.mode==='south')await mountIotSources(root);

}
