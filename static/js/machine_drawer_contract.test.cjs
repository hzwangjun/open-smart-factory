const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const template = fs.readFileSync(path.join(root, 'templates/app/base.html'), 'utf8');
const script = fs.readFileSync(path.join(root, 'static/js/app.js'), 'utf8');
const serializer = fs.readFileSync(path.join(root, 'mdm/serializers.py'), 'utf8');
const drawer = template.slice(template.indexOf('data-testid="mac-drawer"'), template.indexOf('data-testid="mac-drawer-save"'));
for (const field of ['workshop','status']) {
  assert.match(drawer, new RegExp(`<select[^>]*x-model="machineDrawer\\.draft\\.${field}"[^>]*disabled`), `${field} must be read only`);
}
for (const field of ['name','machine_type','rated_speed','remark']) {
  assert.match(drawer, new RegExp(`x-model="machineDrawer\\.draft\\.${field}"`), `${field} must remain editable`);
}
const save = script.slice(script.indexOf('async saveMachineDrawer()'), script.indexOf('machineDetailFields(row)', script.indexOf('async saveMachineDrawer()')));
assert.match(save, /\["name", "machine_type", "remark"\]/);
assert.doesNotMatch(save, /\["name", "workshop"/);
assert.match(save, /payload\.rated_speed/);
const machine = serializer.slice(serializer.indexOf('class MachineSerializer('), serializer.indexOf('class ', serializer.indexOf('class MachineSerializer(') + 1));
assert.match(machine, /CREATE_ONLY_FIELDS\s*=\s*\{"code",\s*"workshop"\}/);
assert.match(machine, /WRITABLE_FIELDS\s*=\s*\{"name",\s*"machine_type",\s*"rated_speed",\s*"utilization_rate",\s*"remark"\}/);
console.log('machine drawer contract: OK');

// Exercise the actual drawer methods while a request is pending and when it fails.
(async () => {
  const vm = require('node:vm');
  const start = script.indexOf('    openMachineDetail(row, trigger) {');
  const end = script.indexOf('    machineDetailFields(row)', start);
  assert.ok(start >= 0 && end > start);
  let rejectRequest, calls = 0;
  let focused = '';
  const context = {API:{patch(){ calls++; return new Promise((resolve, reject) => { rejectRequest = reject; }); }}, PAGES:{machines:{endpoint:'/machines/'}}, document:{getElementById(){ return {focus(){ focused = 'close'; }}; }}, String, Number};
  const methods = vm.runInNewContext('({' + script.slice(start, end) + '})', context);
  const app = Object.assign(methods, {machineDrawer:{open:false,saving:false,err:'',draft:null}, machinesPage:{sel:null}, $nextTick(fn){fn();}, toastMsg(){}, failMsg:e=>e.message, async loadMachinesList(){}});
  app.openMachineDetail({id:1,code:'M1',name:'Machine'}, {isConnected:true, focus(){ focused = 'trigger'; }});
  assert.equal(focused, 'close');
  const pending = app.saveMachineDrawer();
  assert.equal(app.machineDrawer.saving, true);
  app.closeMachineDrawer();
  app.openMachineDetail({id:2,code:'M2'});
  await app.saveMachineDrawer();
  assert.equal(app.machineDrawer.open, true);
  assert.equal(app.machineDrawer.draft.id, 1);
  assert.equal(calls, 1);
  rejectRequest(new Error('保存失败'));
  await pending;
  assert.equal(app.machineDrawer.open, true);
  assert.equal(app.machineDrawer.err, '保存失败');
  assert.equal(app.machineDrawer.saving, false);
  app.closeMachineDrawer();
  assert.equal(app.machineDrawer.open, false);
  assert.equal(focused, 'trigger');
  console.log('machine drawer pending and failure: OK');
})().catch(error => { console.error(error); process.exitCode=1; });
