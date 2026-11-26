const assert=require('node:assert/strict');
const fs=require('node:fs');const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'scene_process.js'),'utf8');
function observesAccent(text){const match=text.match(/themeObserver\.observe\(document\.documentElement,\s*\{attributes:\s*true,\s*attributeFilter:\s*\[([^\]]+)\]/);return !!match&&match[1].split(',').map(x=>x.trim().replace(/^['"]|['"]$/g,'')).includes('data-accent')}
assert.equal(observesAccent(source),true,'流程画布必须监听主色变化');
assert.equal(observesAccent(source.replace("'data-accent', ",'')),false,'移除主色监听时守卫必须变红');
console.log('process canvas accent observer passed');
