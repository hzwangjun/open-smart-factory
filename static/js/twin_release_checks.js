// 发布提示仅供核对，设备未接入、库位未建档的演示场景也可以发布。
async function checkRack(rack,call){
 const name=rack.name||'立库';
 try{
  const row=await call('/api/v1/wms/asrs/canvas-mapping/?library='+encodeURIComponent(rack.library));
  if(row.library!==rack.library||row.revision!==rack.revision)return name+' 参数已变化，请回画布重新载入';
  const issues={missing:'未建档',duplicates:'重复',outside:'额外',code_mismatch:'编码不一致'};
  if(['matched','expected',...Object.keys(issues)].some(k=>!Number.isInteger(row[k])||row[k]<0))return name+' 库位检查结果不完整';
  const counts=Object.entries(issues).filter(([k])=>row[k]).map(([k,label])=>label+' '+row[k]);
  return [name+' 库位匹配 '+row.matched+'/'+row.expected,...counts].join(' · ');
 }catch{return name+' 暂时无法核对库位';}
}

async function checkPoints(document,call){
 try{
  const result=await call('/api/v1/twin/editor/preview-values/','POST',{document});
  let delayed=0,offline=0,unknown=0,good=0;
  const direct=new Set(document.nodes.filter(n=>n.binding?.kind==='device').map(n=>n.id));
  for(const node of result.nodes){
   const points=Object.values(node.values).filter(p=>p.quality);
   if(!points.length&&direct.has(node.id))unknown++;
   for(const p of points){
    if(p.quality==='BAD')offline++;
    else if(p.quality==='UNCERTAIN')unknown++;
    else if(p.stale||p.quality==='STALE')delayed++;
    else if(p.quality==='GOOD')good++;
   }
  }
  return [[good,'正常'],[delayed,'延迟'],[offline,'通讯异常'],[unknown,'待采集']]
   .filter(([n])=>n).map(([n,label])=>label+' '+n).join(' · ');
 }catch{return '暂时无法核对设备数据';}
}

export async function releaseCheckLines(document,snapshots,call){
 const devices=document.nodes.filter(n=>n.navigation?.role==='device'||['device','machine','equipment'].includes(n.binding?.kind));
 const bound=devices.filter(n=>n.binding).length;
 const summary=[document.nodes.length+' 个对象'];
 if(devices.length)summary.push('已关联 '+bound+' 台',...(devices.length>bound?['未关联 '+(devices.length-bound)+' 台，仅展示外观']:[]));
 const racks=new Map(Object.values(snapshots||{}).map(r=>[r.library,r]));
 const details=await Promise.all([
  devices.some(n=>['machine','device'].includes(n.binding?.kind))?checkPoints(document,call):'',
  ...Array.from(racks.values(),rack=>checkRack(rack,call))
 ]);
 return [summary.join(' · '),...details.filter(Boolean)];
}

export const screenLabels={twin:'数字孪生',warehouse:'仓库大屏'};

// 成功记录只在本次预览的部分失败期间有效。变更入口后仓库屏需要重新发布。
export function screenRelease(versionId,call){
 const succeeded=new Map();
 const choices=target=>target==='both'?['twin','warehouse']:[target];
 const root=(screen,entry)=>screen==='warehouse'?entry:null;
 function pending(target,entry){
  return choices(target).filter(screen=>succeeded.get(screen)!==root(screen,entry));
 }
 async function publish(target,entry,onStart){
  const failed=[];
  for(const screen of pending(target,entry)){
   const rootId=root(screen,entry);
   onStart(screen);
   try{
    await call('/api/v1/twin/screens/'+screen+'/publish/','POST',{version_id:versionId,set_root:true,root_component_id:rootId});
    succeeded.set(screen,rootId);
   }catch(error){failed.push({screen,message:error.message});}
  }
  const done=choices(target).filter(screen=>succeeded.get(screen)===root(screen,entry));
  if(!failed.length)succeeded.clear();
  return {done,failed};
 }
 return {pending,publish};
}
