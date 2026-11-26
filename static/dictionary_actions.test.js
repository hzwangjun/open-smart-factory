const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('static/js/app.js', 'utf8');
const start = source.indexOf('function dictionaryActionAllowed(');
const end = source.indexOf('\nconst B =', start);
assert(start >= 0 && end > start);
const ctx = {}; vm.runInNewContext(source.slice(start, end) + '\nthis.allow = dictionaryActionAllowed;', ctx);
const allowed = ctx.allow;
for (const view of ['categories','units','dict-items']) {
  const add = {permissions:['common.add_dictitem']};
  assert(allowed(add,view,'create',true)); assert(!allowed(add,view,'edit',true)); assert(!allowed(add,view,'del',true));
  const change = {permissions:['common.change_dictitem']};
  assert(!allowed(change,view,'create',true)); assert(allowed(change,view,'edit',true)); assert(!allowed(change,view,'del',true));
  assert(allowed({permissions:['common.delete_dictitem']},view,'del',true));
  assert(!allowed({is_superuser:true},view,'del',false));
  assert(allowed({is_superuser:true},view,'del',true));
}
assert(allowed({permissions:['common.add_dicttype']},'dicts','create',true));
assert(!allowed({permissions:['common.add_dictitem']},'dicts','create',true));
assert(allowed({permissions:[]},'orders','edit',true));
assert(!allowed({permissions:[]},'orders','edit',false));
assert(source.includes('const permittedActs = acts.filter') && source.includes('this.dictActionAllowed(a.key)'));
assert(source.includes('get canCreate() { return this.dictActionAllowed("create"); }'));
assert(fs.readFileSync('templates/app/base.html','utf8').includes('canCreate && cfg.form && !cfg.hideCreate'));
console.log('dictionary action display checks passed');
