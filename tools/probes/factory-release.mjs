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
  // Equal world geometry must remain equal at different depths in the editing view.
  const debug=()=>page.evaluate(()=>window.__seDebug());
  await click('[data-se-view="3d"]');
  const v=(await debug()).viewport;
  const building=page.locator('[data-se-kind="building"]');
  if(!await building.isVisible())await click('[data-se-group="basic"] summary');
  await page.mouse.move(v.cx,v.cy);
  await page.mouse.wheel(0,650);
  let first;
  for(const [i,[x,y]] of [[.28,.52],[.70,.39]].entries()){
    await building.hover();await page.mouse.down();
    const px=v.left+v.width*x,py=v.top+v.height*y;
    await page.mouse.move(px,py,{steps:12});await page.mouse.move(px,py);
    await page.mouse.up();
    await page.waitForFunction(count=>window.__seDebug().onScreen.length===count,i+1);
    const state=await debug();
    assert.deepEqual(state.viewport,v);
    assert.equal(Number(await page.inputValue('#seY')),0);
    first??=state.onScreen[0];
    assert.deepEqual(state.onScreen[0],first);
    assert.equal(state.onScreen[i].px,first.px);
    assert.deepEqual(state.onScreen[i].bbox,first.bbox);
    assert.ok(Math.abs(state.onScreen[i].cx-px)<6);
  }
  await shot('equal-buildings');
  const panX=v.left+v.width*.46,panY=v.top+115;
  await page.mouse.move(panX,panY);await page.mouse.down();
  for(let i=1;i<=5;i++){
    await page.mouse.move(panX+12*i,panY);
    assert.ok(Math.abs((await debug()).onScreen[0].cx-first.cx-12*i)<.3,'平移应逐步跟随鼠标');
  }
  await page.mouse.up();
  await click('#seNewRackQuick');
  await click('#seFactoryCancel');
  await click('#seNew');
  await page.fill('#seFactoryName','示例智慧工厂');
  await click('#sePlantFields details summary');
  await page.fill('#seRoomCount1','4');
  await page.selectOption('#seFactoryRack',{index:1});
  const rack=Number(await page.inputValue('#seFactoryRack'));
  await shot('setup');
  // The previous scene is already in 3D. Wait for this new draft to finish saving.
  await Promise.all([
    page.waitForResponse(r=>r.url().endsWith('/editor/drafts/')&&r.request().method()==='POST'&&r.ok()),
    click('#seFactoryCreate')
  ]);
  await page.waitForSelector('#seFactoryDialog',{state:'hidden'});
  await page.waitForSelector('[data-se-view="3d"][aria-pressed="true"]');
  const asset=await page.inputValue('#seProject');
  assert.ok(Number(asset)>0);
  const draft=async()=>read('assets/'+asset+'/editor/');
  const before=await draft();
  const nodes=before.document.nodes;
  assert.ok(nodes.some(n=>n.kind==='building'));
  assert.ok(nodes.some(n=>n.kind==='conveyor'));
  const rooms=nodes.filter(n=>n.navigation?.role==='workshop');
  assert.deepEqual(rooms.map(room=>nodes.filter(n=>n.parent_id===room.id).length),[3,4]);
  const store=nodes.find(n=>n.asrs_rack_id===rack);
  for(const kind of ['asrs_gate','conveyor'])assert.equal(nodes.filter(n=>n.kind===kind&&n.parent_id===store.id).length,2);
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
  await click('#seConnect');
  const link=async(i,j)=>{
    await page.locator('#seFlowBoard [data-from]').nth(i).click();
    assert.ok(await page.locator('#seFlowBoard [data-to]').nth(i).isDisabled());
    await page.locator('#seFlowBoard [data-to]').nth(j).click();
  };
  await link(0,1);
  await page.selectOption('#seScope',rooms[1].id);
  await link(0,1);await link(1,2);await link(1,3);
  await click('#seFlowList button');
  assert.equal(await page.locator('#seFlowList button').count(),2);
  await Promise.all([update(),click('#seUndo')]);
  assert.equal(await page.locator('#seFlowList button').count(),3);
  assert.equal((await draft()).document.process.elements.edges.length,4);
  await shot('connections');
  await click('#seFlowClose');
  // Edit a saved model without replacing it. Earlier rooms may gain devices
  // without changing the identity or links of later rooms.
  const original=(await draft()).document;
  const edit=async()=>{
    await click('#seReconfigure');
    await page.waitForSelector('#seLayoutNotice:visible');
    const details=page.locator('#seRoomNumbers').locator('..');
    if(!await page.locator('#seRoomNumbers').isVisible())await details.locator('summary').click();
  };
  await edit();
  assert.equal(await page.inputValue('#seRoomCount1'),'4');
  await page.fill('#seWorkshopCount','3');
  await page.fill('#seRoomName0','示例装配');
  await page.fill('#seRoomCount0','5');
  await page.fill('#seOutlets','2');
  await shot('adjust');
  await Promise.all([update(),click('#seFactoryCreate')]);
  await page.waitForSelector('#seFactoryDialog',{state:'hidden'});
  assert.equal(await page.inputValue('#seProject'),asset);
  const updated=(await draft()).document;
  for(const n of nodes)assert.ok(updated.nodes.some(other=>other.id===n.id),'保留已有设备、车间与出入口');
  assert.equal(updated.nodes.find(n=>n.id===rooms[0].id).name,'示例装配');
  assert.equal(updated.nodes.filter(n=>n.parent_id===rooms[0].id).length,5);
  assert.equal(updated.nodes.filter(n=>n.kind==='asrs_gate').length,3);
  assert.deepEqual(updated.process.elements.edges.map(e=>e.id),original.process.elements.edges.map(e=>e.id));
  await edit();
  assert.equal(await page.inputValue('#seOutlets'),'2');
  assert.equal(await page.inputValue('#seRoomName0'),'示例装配');
  await page.fill('#seRoomCount1','1');
  const dialog=page.waitForEvent('dialog').then(async d=>{
    const message=d.message();await d.dismiss();assert.match(message,/3 条工序连线/);
  });
  await Promise.all([dialog,click('#seFactoryCreate')]);
  await click('#seFactoryCancel');
  assert.deepEqual((await draft()).document,updated);
  await Promise.all([update(),click('#seUndo')]);
  assert.deepEqual((await draft()).document,original);
  await Promise.all([update(),click('#seRedo')]);
  assert.deepEqual((await draft()).document,updated);
  await Promise.all([update(),click('#seUndo')]);
  assert.deepEqual((await draft()).document,original);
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
    if(target==='twin'){
      assert.equal(live.version.scene_document.process.elements.edges.length,4);
      await click('#btnTopology');
      // The topology intentionally suspends the application's animation frames.
      await page.waitForFunction(()=>window.__twinTopoDebug?.().routes?.length===2,null,{polling:100,timeout:15000});
      const topology=await page.evaluate(()=>window.__twinTopoDebug());
      assert.deepEqual(topology.routes.map(r=>r.edges).sort(),[1,3]);
      assert.ok(topology.routes.every(r=>!r.dead&&!r.badCoords));
      await page.screenshot({path:args.out+'/factory-topology.png'});
    }
  }
  assert.deepEqual(errors,[]);
  console.log('PASS factory release, undo, 3 views, twin and warehouse roots');
}finally{
  await browser.close();
}
