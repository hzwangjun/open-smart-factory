// Writes a draft and publishes to BOTH screens. Only run on a disposable copy.
// PROBE_ISOLATED=1 node tools/probes/factory-release.mjs --base-url http://127.0.0.1:8894
// Supply PROBE_USER + PROBE_PASS or --storage-state per tools/probes/README.md.
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {loadPlaywright,parseArgs,newContext,login} from './lib.mjs';

const args=parseArgs();
const url=new URL(args.baseUrl);
assert.ok(process.env.PROBE_ISOLATED==='1' && url.hostname==='127.0.0.1' &&
  Number(url.port)>=8800 && Number(url.port)<9000,'仅用于本机隔离测试库');
const {chromium}=await loadPlaywright();
const browser=await chromium.launch({args:['--enable-unsafe-swiftshader']});
const page=await (await newContext(browser,args,{width:1366,height:840})).newPage();
const errors=[];
page.on('pageerror',e=>errors.push(e.message));
page.on('response',r=>{if(r.status()>=500)errors.push(r.url());});
const click=selector=>page.locator(selector).first().click({timeout:10000});
const read=async path=>{
  const r=await page.request.get(args.baseUrl+'/api/v1/twin/'+path);
  assert.equal(r.status(),200,path);
  const data=await r.json();
  return data.data??data;
};
const shot=async name=>{
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
  await page.screenshot({path:args.out+'/factory-'+name+'.png'});
};
try{
  await mkdir(args.out,{recursive:true});
  await login(page,args);
  await page.goto(args.baseUrl+'/app/#twin_assets',{waitUntil:'networkidle'});
  await page.waitForSelector('#seRackList [data-rack]');
  assert.ok(await page.isVisible('#seNewRackQuick .se-tlabel'));
  await click('#seNewRackQuick');
  await click('#seFactoryCancel');
  await click('#seNew');
  await page.fill('#seFactoryName','示例智慧工厂');
  await page.selectOption('#seFactoryRack',{index:1});
  const rack=Number(await page.inputValue('#seFactoryRack'));
  await shot('setup');
  await click('#seFactoryCreate');
  await page.waitForSelector('[data-se-view="3d"][aria-pressed="true"]');
  const asset=await page.inputValue('#seProject');
  assert.ok(Number(asset)>0);
  const draft=async()=>read('assets/'+asset+'/editor/');
  const before=await draft();
  const nodes=before.document.nodes;
  assert.ok(nodes.some(n=>n.kind==='building'));
  assert.ok(nodes.some(n=>n.kind==='conveyor'));
  assert.equal(nodes.filter(n=>n.asrs_rack_id===rack).length,1);
  for(const view of ['2d','2.5d','3d']){
    await click('[data-se-view="'+view+'"]');
    await page.waitForSelector('[data-se-view="'+view+'"][aria-pressed="true"]');
    await shot(view);
  }
  // Add a second rack in place. Undo must preserve the initially generated factory.
  const second=page.locator('#seRackList [data-rack]').nth(1);
  assert.ok(await second.isVisible(),'隔离库需包含两座立库');
  const update=()=>page.waitForResponse(r=>r.url().endsWith('/assets/'+asset+'/editor/') &&
    r.request().method()==='PUT' && r.ok());
  await Promise.all([update(),second.click()]);
  assert.equal(await page.inputValue('#seProject'),asset);
  assert.equal((await draft()).document.nodes.length,nodes.length+1);
  await page.waitForSelector('#seInspector:visible');
  await second.click();
  await page.waitForFunction(()=>document.getElementById('seNotice').textContent.includes('当前场景已包含这座立库'));
  assert.equal((await draft()).document.nodes.length,nodes.length+1);
  await Promise.all([update(),click('#seUndo')]);
  assert.deepEqual((await draft()).document.nodes.map(n=>n.id),nodes.map(n=>n.id));
  assert.ok(await page.isHidden('#seInspector'),'撤销后不应保留已移除立库的属性栏');
  await click('#seCompile');
  await page.waitForSelector('#releaseNow:enabled',{timeout:45000});
  await click('#releaseTarget [data-choice="both"]');
  const entry=Number(await page.locator('#warehouseEntry [aria-pressed=true]').getAttribute('data-choice'));
  assert.ok(entry>0);
  await shot('review');
  await click('#releaseNow');
  await page.waitForSelector('#viewTwin:visible');
  await page.waitForSelector('#viewWarehouse:visible');
  const version=(await draft()).compiled_version_id;
  for(const [target,route,root] of [['twin','twin',null],['warehouse','wms-screen',entry]]){
    const live=await read('screens/'+target+'/');
    assert.equal(live.version.id,version);
    assert.equal(live.root_component_id,root);
    await page.goto(args.baseUrl+'/app/'+route+'/',{waitUntil:'domcontentloaded'});
    await page.waitForSelector('[data-imported-active="1"] #wsImportedScene canvas');
    if(root)for(const id of ['#wsTwinCanvas','#wsTwin3dCanvas'])assert.ok(await page.isHidden(id));
    await shot(target);
  }
  assert.deepEqual(errors,[]);
  console.log('PASS factory release, undo, 3 views, twin and warehouse roots');
}finally{
  await browser.close();
}
