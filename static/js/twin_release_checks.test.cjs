const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const source=fs.readFileSync(require('node:path').join(__dirname,'twin_release_checks.js'));
const api=import('data:text/javascript;base64,'+source.toString('base64'));

test('未绑定场景无需读取采集点或库位',async()=>{
 const {releaseCheckLines}=await api;
 const lines=await releaseCheckLines({nodes:[{navigation:{role:'device'}}]},null,()=>assert.fail());
 assert.equal(lines.length,1);
 assert.match(lines[0],/未关联 1 台/);
});

test('显示已关联数、数据质量和有效库位覆盖，库位按库去重',async()=>{
 const {releaseCheckLines}=await api;
 const doc={nodes:[{id:1,binding:{kind:'machine'}},{id:2,binding:{kind:'device'}}]};
 const rack={library:'stacker_a',revision:2,name:'示例库'};
 let requests=0;
 const lines=await releaseCheckLines(doc,{a:rack,b:rack},async(url,method)=>{
  requests++;
  if(method==='POST')return {nodes:[{id:1,values:{status:{stale:false},a:{quality:'STALE'},b:{quality:'BAD'}}},{id:2,values:{}}]};
  return {...rack,expected:519,matched:518,duplicates:0,missing:1,outside:0,code_mismatch:0};
 });
 assert.equal(requests,2);
 assert.match(lines[0],/已关联 2 台/);
 assert.equal(lines[1],'延迟 1 · 通讯异常 1 · 待采集 1');
 assert.match(lines[2],/518\/519 · 未建档 1/);
});

test('采集检查失败和立库版本变化给出可操作提示',async()=>{
 const {releaseCheckLines}=await api;
 const lines=await releaseCheckLines({nodes:[{binding:{kind:'device'}}]},{a:{library:'a',revision:2}},async(url,method)=>{
  if(method==='POST')throw Error('network');
  return {library:'a',revision:3};
 });
 assert.match(lines[1],/无法核对/);
 assert.match(lines[2],/重新载入/);
});

for(const firstFailure of ['twin','warehouse'])test('部分失败仅重试 '+firstFailure,async()=>{
 const {screenRelease}=await api;
 const calls=[];
 const session=screenRelease(30,async(url,method,body)=>{
  const target=url.split('/')[5];
  calls.push([target,method,body]);
  if(target===firstFailure&&calls.length<3)throw Error('未确认');
 });
 const run=()=>session.publish('both',17,()=>{});
 const partial=await run();
 assert.equal(partial.done.length,1);
 assert.deepEqual(session.pending('both',17),[firstFailure]);
 assert.deepEqual((await run()).done,['twin','warehouse']);
 assert.deepEqual(calls.map(c=>c[0]),['twin','warehouse',firstFailure]);
 assert.equal(calls[0][2].root_component_id,null);
 assert.deepEqual(calls[1].slice(1),['POST',{version_id:30,set_root:true,root_component_id:17}]);
});

test('已成功的仓库屏切换入口后需要更新',async()=>{
 const {screenRelease}=await api;
 const session=screenRelease(9,async url=>{if(url.endsWith('/twin/publish/'))throw Error();});
 await session.publish('both',17,()=>{});
 assert.deepEqual(session.pending('both',18),['twin','warehouse']);
});
