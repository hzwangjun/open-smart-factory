const assert = require('node:assert/strict');
const {test} = require('node:test');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const source = readFileSync(join(__dirname,'component_behaviors.js'),'utf8');
const api = import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));

test('停机、通讯中断、未采集和延迟分别显示，异常时隐藏历史值',async()=>{
 const {componentReading:read}=await api;
 const time='2026-10-25T07:08:09Z';
 const good={value:false,quality:'GOOD',stale:false,collected_at:time};
 assert.match(read(good,'running'),/^未运行 · 最后采集 .+08:09/);
 assert.equal(read({value:'standby',collected_at:time},'status'),'待机');
 assert.equal(read({value:0,unit:'℃'}),'0 ℃');
 assert.equal(read({quality:'UNCERTAIN',stale:true}),'等待首次采集');
 const lost={...good,value:9876,unit:'℃',quality:'BAD',quality_reason:'网关离线'};
 assert.match(read(lost),/^网关离线 · 最后采集 /);
 assert.doesNotMatch(read(lost),/9876|℃/);
 assert.match(read({...good,quality:'STALE'},'running'),/^数据已过期 · 最后采集 /);
 assert.equal(read({...good,stale:true,quality_reason:'数据未更新'}).split(' · ')[0],'数据未更新');
});

test('异常或超时立即撤销动画，恢复时重新驱动，业务状态继续可用',async t=>{
 const {componentBehaviors}=await api;
 const callbacks=new Map();
 let counter=0;
 global.document={hidden:false};
 global.requestAnimationFrame=fn=>{callbacks.set(++counter,fn);return counter;};
 global.cancelAnimationFrame=id=>callbacks.delete(id);
 t.after(()=>{delete global.requestAnimationFrame;delete global.cancelAnimationFrame;delete global.document;});
 const obj={userData:{},quaternion:{clone(){return {};},copy(){}},traverse(fn){fn(this);}};
 const engine=componentBehaviors(obj,new Map([[obj,{nodes:1}]]),()=>{});
 const update=point=>engine.update([{node_index:1,values:{run:point},behaviors:[{property:'run',kind:'rotate',threshold:1}]}]);
 for(const invalid of [{quality:'BAD'},{quality:'UNCERTAIN'},{quality:'STALE'},{stale:true,quality:'GOOD'},{stale:true},{value:false}]){
  update({value:true,stale:false,quality:'GOOD'});
  assert.equal(callbacks.size,1);
  update({value:true,...invalid});
  assert.equal(callbacks.size,0);
 }
 update({value:true,stale:false});
 assert.equal(callbacks.size,1);
 engine.update([]);
 assert.equal(callbacks.size,0);
 engine.dispose();
});
