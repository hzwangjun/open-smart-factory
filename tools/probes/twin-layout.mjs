// Read-only check for a seeded twin screen with machines, a map and two published models.
// Include the multi-level factory demo with a playable workshop as one of the two models.
// PROBE_BASE_URL, PROBE_USER, PROBE_PASS use the common tools/probes conventions.
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {loadPlaywright, login, needBaseUrl, newContext, parseArgs} from './lib.mjs';

const args = parseArgs();
const base = needBaseUrl(args, 'twin-layout');
const {chromium} = await loadPlaywright();
const browser = await chromium.launch({args: ['--enable-unsafe-swiftshader']});
const context = await newContext(browser, args, {width: 2560, height: 1300});
const page = await context.newPage();
page.setDefaultTimeout(12000);
const find = selector => page.locator(selector);
const canvas = '#stageWrap[data-imported-active="1"] #wsImportedScene > canvas';
const errors = [];

async function visible(selector, expected = true) {
  await find(selector).waitFor({state: expected ? 'visible' : 'hidden'});
}

// A control hidden by overflow or another panel can still pass Playwright's visibility test.
async function reachable(selector) {
  await visible(selector);
  const box = await find(selector).evaluate(node => {
    const {x, y, width, height, right, bottom} = node.getBoundingClientRect();
    const hit = document.elementFromPoint(x + width / 2, y + height / 2);
    return {x, y, width, height, right, bottom, hit: node.contains(hit)};
  });
  const {width, height} = page.viewportSize();
  assert.ok(box.hit && box.x >= -1 && box.y >= -1 && box.right <= width + 1 && box.bottom <= height + 1,
    selector + ' clipped or obscured: ' + JSON.stringify(box));
  return box;
}

async function overview() {
  const {width, height} = page.viewportSize();
  const narrow = width <= 920;
  const rail = '#operationsRail';
  await visible(rail, !narrow);
  assert.equal(await find('#toggleRail').getAttribute('aria-expanded'), String(!narrow));
  for (const item of ['.top a[href="/app/"]', '#openLookup', '#btnTopology', '#toggleRail', '#screenTools summary']) {
    await reachable(item);
  }
  for (const item of ['#machineLookup', '#btnDensity', '#wsSceneVersion', '#wsSceneTree']) {
    await visible(item, false);
  }
  const scene = await reachable(canvas);
  assert.ok(scene.width > width * .60 && scene.height > height * .70, 'Canvas too small: ' + JSON.stringify(scene));
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
    document.querySelector('#twin').scrollWidth <= innerWidth), 'Horizontal overflow');
  console.log(width + 'x' + height, 'canvas', scene.width, scene.height);
  await page.screenshot({path: args.out + '/twin-layout-' + width + '.png'});

  await find('#toggleRail').click();
  await visible(rail, narrow);
  if (!narrow) {
    await page.waitForFunction(([selector, before]) => document.querySelector(selector).clientWidth > before, [canvas, scene.width]);
    assert.ok((await reachable(canvas)).width > scene.width, 'Collapsed rail left a blank column');
    await find('#toggleRail').click();
  }
  await reachable('#gRun');
  assert.match(await find('#kTotal').textContent(), /\d+/);
  await reachable('#alarmTag');
  assert.doesNotMatch(await find('#alarmBox').innerText(), /加载中|Machine\.status|AlarmEvent/);
  const panels = {stock: '#stockBox', kpis: '#kpis', chart: '#shopChart'};
  for (const [key, id] of Object.entries(panels)) {
    const selector = '[data-panel="' + key + '"]';
    await reachable(selector);
    await find(selector).click();
    assert.equal(await find(selector).getAttribute('aria-pressed'), 'true');
    for (const other of Object.values(panels)) await visible(other, other === id);
    await reachable(id);
  }
  const alarm = find('#alarmBox .alarm[title]').first();
  if (await alarm.count()) {
    const code = (await alarm.getAttribute('title')).split(' ').at(-1);
    await alarm.click();
    await checkDrawer(code);
  }
  if (narrow) {
    await page.keyboard.press('Escape');
    await visible(rail, false);
    await reachable(canvas);
  }
}

async function checkDrawer(code) {
  await visible('#drawer.open[aria-hidden="false"]');
  assert.ok((await find('#drCode').innerText()).includes(code), 'Incorrect machine details: ' + code);
  await find('#drClose').click({trial: true});
  await reachable('#drClose');
  await find('#drClose').click();
  await visible('#drawer[aria-hidden="false"]', false);
  await find('#drawer').evaluate(node => Promise.all(node.getAnimations().map(a => a.finished)));
}

async function tools() {
  const more = find('#screenTools summary');
  await more.click();
  await reachable('[data-testid="twin-goto-wms"][href="/app/wms-screen/"]');
  for (const selector of ['#btnNow', '#btnDensity', '#btnPalette', '#btnTheme']) await reachable(selector);
  await page.keyboard.press('Escape');
  await visible('#btnDensity', false);
  const mode = () => find('#densityText').textContent();
  const theme = () => find('html.dark').count();
  const palette = () => find('#btnPalette').getAttribute('title');
  for (const [selector, read] of [['#btnDensity', mode], ['#btnPalette', palette], ['#btnTheme', theme]]) {
    await more.click();
    const before = await read();
    await find(selector).click();
    await visible(selector, false);
    assert.notEqual(await read(), before, selector + ' has no effect');
  }
  await more.click();
  await Promise.all([
    page.waitForResponse(r => r.url().includes('/mdm/machines/all/') && r.ok()),
    find('#btnNow').click(),
  ]);
  await visible('#btnNow', false);
}

async function topologyAndLookup() {
  await find('#btnTopology').click();
  await visible('#topoView');
  await visible('#btnTopology.on[aria-pressed="true"]');
  await page.keyboard.press('Escape');
  await visible('#topoView', false);
  await visible('#btnTopology[aria-pressed="false"]');
  await reachable(canvas);
  await find('#openLookup').click();
  await reachable('#machineLookup');
  await page.keyboard.press('Escape');
  await visible('#lookupPanel', false);
  await visible('#openLookup:focus');
  await find('#openLookup').click();
  const code = await find('#machineLookupOptions option').first().getAttribute('value');
  await find('#machineLookup').fill(code);
  await reachable('#machineLookupOpen');
  await find('#machineLookupOpen').click();
  await visible('#lookupPanel', false);
  await checkDrawer(code);
}

async function trajectoryExample() {
  const selected = () => find('.gis-view-switch [aria-pressed=true]').getAttribute('data-gis-view');
  const before = await selected();
  await find('.twin-scene-options summary').click();
  await find('#openTrajectory').click();
  const bar = find('.trajectory-bar');
  const slider = bar.getByRole('slider');
  await slider.waitFor({state:'visible'});
  assert.match(await bar.innerText(), /模拟示例/);
  assert.match(await bar.innerText(), /一步回测误差/);
  await bar.getByLabel('预测时长').selectOption('10');
  await page.waitForFunction(() => document.querySelector('.trajectory-player input').max === '50');
  await slider.press('Home');
  await bar.getByRole('button',{name:'播放',exact:true}).click();
  await page.waitForFunction(() => Number(document.querySelector('.trajectory-player input').value) > 0);
  await bar.getByRole('button',{name:'暂停',exact:true}).click();
  await slider.press('End');
  assert.match(await bar.locator('output').innerText(), /预测/);
  await reachable('.trajectory-player input');
  assert.ok(await bar.evaluate(el=>el.scrollWidth<=el.clientWidth+1), 'Trajectory overflow');
  await page.screenshot({path: args.out + '/trajectory-' + page.viewportSize().width + '.png'});
  await page.keyboard.press('Escape');
  await visible('.trajectory-bar',false);
  assert.equal(await selected(),before);
}

async function playback() {
  const bar = find('.scene-motion');
  await find('.twin-scene-options summary').click();
  if (!await find('#startMotion').isVisible()) {
    await page.keyboard.press('Escape');
    return false;
  }
  await reachable('#startMotion');
  const selectedView = () => find('.gis-view-switch [aria-pressed=true]').getAttribute('data-gis-view');
  const originalView = await selectedView();
  await find('#startMotion').click();
  const slider = find('.scene-motion input[type=range]');
  await visible('.scene-motion input[type=range]:enabled');
  await reachable('.scene-motion input[type=range]');
  await bar.getByRole('button', {name: '暂停'}).click();
  await visible('.twin-level-rail', false);
  await page.screenshot({path: args.out + '/twin-playback-' + page.viewportSize().width + '.png'});
  await slider.press('Home');
  assert.equal(await slider.inputValue(), '0');
  await slider.press('ArrowRight');
  assert.ok(Number(await slider.inputValue()) > 0, 'Playback seek failed');
  await bar.getByRole('combobox', {name: '播放速度'}).selectOption('2');
  await bar.getByRole('button', {name: '播放'}).click();
  await page.waitForFunction(() => Number(document.querySelector('.scene-motion input[type=range]').value) > .1);
  await page.keyboard.press('Escape');
  await visible('.scene-motion', false);
  assert.equal(await selectedView(), originalView, 'Playback changed the original view');
  await reachable(canvas);
  return true;
}

async function models() {
  const gis = '.gis-view-switch';
  await visible(gis + ' button[aria-pressed="true"]');
  for (const mode of ['2d', '3d', '2.5d']) {
    const button = '[data-gis-view="' + mode + '"]';
    await reachable(button);
    await find(button).click();
    await visible(button + '[aria-pressed="true"]');
    await visible(canvas, mode !== '2d');
    if (mode === '2d') await reachable('.gis-published-map .ol-viewport');
  }
  await find('#wsSceneLayers').click();
  await visible('#wsSceneTree .hierarchy-tools');
  await find('#wsSceneTree .hierarchy-tools').getByRole('button', {name: '关闭', exact: true}).click();
  await visible('#wsSceneTree', false);
  await find('.twin-scene-options summary').click();
  await reachable('#wsSceneVersion');
  await find('#wsSceneToggle').click();
  await visible(canvas, false);
  await reachable('.twin-scene-options summary');
  await find('.twin-scene-options summary').click();
  await find('#wsSceneToggle').click();
  await reachable(canvas);
  const picker = find('#wsSceneVersion');
  const initial = await picker.inputValue();
  const alternate = await picker.evaluate(node => {
    const options = [...node.options].filter(o => o.value && o.value !== node.value);
    return (options.find(o => o.textContent.includes('演示工厂')) ?? options[0])?.value;
  });
  assert.ok(initial && alternate, 'Requires default model and a second published scene');
  let played = false, navigated = false;
  for (const id of [alternate, initial]) {
    if (!await picker.isVisible()) await find('.twin-scene-options summary').click();
    const response = page.waitForResponse(r => r.url().endsWith('/api/v1/twin/versions/' + id + '/scene/'));
    await picker.selectOption(id);
    assert.ok((await response).ok(), 'Model preview failed for ' + id);
    await page.waitForFunction(() => !document.querySelector('#wsSceneVersion').disabled);
    assert.equal(await picker.inputValue(), id);
    await visible('#wsSceneVersion', false);
    assert.match(await find('.twin-scene-options summary').textContent(), /预览/);
    await reachable(canvas);
    if (await playback()) played = true;
    const levels = '.twin-level-rail button[data-level]';
    const first = find(levels + ':not([data-level=""])').first();
    if (await first.isVisible()) {
      if (page.viewportSize().width <= 780) {
        const rail = await reachable('.twin-level-rail');
        assert.ok(rail.y > page.viewportSize().height * .75, 'Mobile level picker obstructs model');
      }
      await first.click();
      const path = '.twin-model-navigation nav:not([hidden])';
      await visible(path);
      await page.getByRole('button', {name: '返回上一级', exact: true}).click();
      await visible(path, false);
      await first.click();
      await find(levels + '[data-level=""]').click();
      await visible(levels + '[data-level=""][aria-pressed="true"]');
      navigated = true;
    }
  }
  assert.ok(played && navigated, 'Expected a factory demo with a playable workshop and building navigation');
}

try {
  await mkdir(args.out, {recursive: true});
  await login(page, args);
  page.on('pageerror', e => errors.push(e.message));
  page.on('response', r => { if (r.status() >= 500) errors.push(r.status() + ' ' + r.url()); });
  await page.route('**/api/**', route => {
    const req = route.request();
    if (['GET', 'HEAD', 'OPTIONS'].includes(req.method())) return route.continue();
    errors.push('Unexpected write: ' + req.method() + ' ' + req.url());
    return route.abort();
  });
  for (const [width, height] of [[2560, 1300], [1366, 768], [390, 844]]) {
    await page.setViewportSize({width, height});
    await page.goto(base + '/app/twin/', {waitUntil: 'domcontentloaded'});
    await visible(canvas);
    await find('#machineLookupOptions option').first().waitFor({state: 'attached'});
    await page.evaluate(() => document.fonts.ready);
    await overview();
    await tools();
    await topologyAndLookup();
    await trajectoryExample();
    await models();
  }
  assert.deepEqual(errors, []);
  console.log('PASS twin-layout');
} catch (e) {
  console.error(page.viewportSize(), errors);
  await page.screenshot({path: args.out + '/twin-layout-error.png'}).catch(() => {});
  throw e;
} finally {
  await browser.close();
}
