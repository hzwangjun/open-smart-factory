// Creates drafts and publishes both screens. Run against a disposable copy only.
// PROBE_ISOLATED=1 node tools/probes/twin-retry.mjs --base-url http://127.0.0.1:8888
import assert from 'node:assert/strict';
import {loadPlaywright,login,newContext,parseArgs} from './lib.mjs';

const args=parseArgs();
const url=new URL(args.baseUrl);
assert.ok(process.env.PROBE_ISOLATED==='1'&&url.hostname==='127.0.0.1'&&
  Number(url.port)>=8800&&Number(url.port)<9000,'仅用于本机隔离测试库');
const {chromium}=await loadPlaywright();
const browser=await chromium.launch({args:['--enable-unsafe-swiftshader']});
const page=await (await newContext(browser,args,{width:1366,height:840})).newPage();
const calls=[],errors=[];
page.on('pageerror',error=>errors.push(error.message));
page.on('response',r=>{if(r.status()>=500&&r.status()!==503)errors.push(r.url());});
let inject=true;
await page.route('**/api/v1/twin/screens/*/publish/',route=>{
  const req=route.request();
  if(req.method()!=='POST')return route.continue();
  const screen=new URL(req.url()).pathname.split('/')[5];
  calls.push([screen,req.postDataJSON()]);
  if(screen==='warehouse'&&inject){
    inject=false;
    return route.fulfill({status:503,json:{detail:'测试服务暂不可用'}});
  }
  return route.continue();
});
const click=id=>page.locator(id).first().click({timeout:10000});
async function preview(name){
  await click('#seNew');
  await page.fill('#seFactoryName',name);
  await page.selectOption('#seFactoryRack',{index:1});
  await Promise.all([
    page.waitForResponse(r=>r.url().endsWith('/editor/drafts/')&&r.request().method()==='POST'&&r.ok()),
    click('#seFactoryCreate')
  ]);
  await page.waitForSelector('#seFactoryDialog',{state:'hidden'});
  await click('#seCompile');
  await page.waitForSelector('#releaseNow:enabled',{timeout:45000});
  await page.waitForFunction(()=>document.querySelector('#releaseCheck').textContent.includes('库位匹配'));
  assert.match(await page.textContent('#releaseCheck'),/未关联/);
  assert.equal(await page.textContent('#releaseProgress'),'');
  assert.equal(await page.textContent('#releaseNow'),'确认审核并发布');
  assert.equal(await page.isVisible('#viewTwin'),false);
  assert.equal(await page.isVisible('#viewWarehouse'),false);
  await click('#releaseTarget [data-choice="both"]');
  const entry=Number(await page.locator('#warehouseEntry [aria-pressed=true]').getAttribute('data-choice'));
  assert.ok(entry>0);
  return entry;
}
try{
  await login(page,args);
  await page.goto(args.baseUrl+'/app/#twin_assets',{waitUntil:'networkidle'});
  await page.waitForSelector('#seRackList [data-rack]');
  const entry=await preview('示例重试工厂');
  await click('#releaseNow');
  await page.waitForFunction(()=>document.querySelector('#releaseNow').textContent==='仅重试仓库大屏');
  assert.equal(await page.isVisible('#viewTwin'),true);
  assert.equal(await page.isVisible('#viewWarehouse'),false);
  assert.deepEqual(calls.map(c=>c[0]),['twin','warehouse']);
  await click('#releaseNow');
  await page.waitForSelector('#viewWarehouse:visible');
  assert.equal(await page.isVisible('#viewTwin'),true);
  assert.deepEqual(calls.map(c=>c[0]),['twin','warehouse','warehouse']);
  assert.deepEqual(calls[1],calls[2]);
  assert.equal(calls[1][1].root_component_id,entry);
  assert.equal(calls[0][1].root_component_id,null);
  for(const screen of ['twin','warehouse']){
    const response=await page.request.get(args.baseUrl+'/api/v1/twin/screens/'+screen+'/');
    assert.equal(response.status(),200);
    const raw=await response.json(),live=raw.data??raw;
    assert.equal(live.version.id,calls[0][1].version_id);
    assert.equal(live.root_component_id,screen==='twin'?null:entry);
  }
  await click('#assetToolsClose');
  await preview('示例新工厂');
  assert.deepEqual(calls.map(c=>c[0]),['twin','warehouse','warehouse']);
  assert.deepEqual(errors,[]);
  console.log('PASS warehouse 503, one retry, both pointers and clean new preview');
}finally{
  await browser.close();
}
