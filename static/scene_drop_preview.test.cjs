/* 拖放落点预览的纯逻辑测试（scene_drop_preview.test.cjs）
 *
 * 为什么只测对齐算法，不测 THREE 渲染
 * -----------------------------------
 * 渲染靠截图人眼验收（见文件头注释的同样口径）；这里锁的是最容易静默错的两条：
 *   ① 落点必须来自宿主的 ground()（同源），不能自己算 —— 否则"幽灵在这、落点在那"；
 *   ② 对齐只在 0.25m 容差内发生，且返回吸附后的坐标给宿主插入。
 */
const fs = require('fs');
const vm = require('vm');
const path = require('path');

let pass = 0, fail = 0;
const ok = (c, m) => { if (c) { pass++; console.log('  ✓ ' + m); } else { fail++; console.log('  ✗ ' + m); } };
const eq = (a, b, m) => ok(JSON.stringify(a) === JSON.stringify(b), m + '（实际=' + JSON.stringify(a) + '）');
const section = (t) => console.log('\n── ' + t + ' ' + '─'.repeat(Math.max(0, 56 - t.length)));

/* 最小 THREE stub：只实现模块用到的类，几何/材质 dispose 用空函数 */
class V3 { constructor(x=0,y=0,z=0){this.x=x;this.y=y;this.z=z;} set(x,y,z){this.x=x;this.y=y;this.z=z;return this;} clone(){return new V3(this.x,this.y,this.z);} }
class Obj3 { constructor(){this.children=[];this.position=new V3();this.visible=true;} add(o){this.children.push(o);} remove(o){this.children=this.children.filter(x=>x!==o);} }
const THREE = {
  Group: Obj3, Mesh: class extends Obj3 { constructor(g,m){super();this.geometry=g;this.material=m;} },
  BoxGeometry: class { constructor(w,h,d){Object.assign(this,{w,h,d});} dispose(){} },
  MeshBasicMaterial: class { constructor(o){Object.assign(this,o);this.color={copy(){}};} dispose(){} },
  LineBasicMaterial: class { constructor(o){Object.assign(this,o);this.color={copy(){}};} dispose(){} },
  Line: class extends Obj3 { constructor(g,m){super();this.geometry=g;this.material=m;} },
  BufferGeometry: class { setFromPoints(pts){this.pts=pts;return this;} dispose(){} },
  Color: class { constructor(c){this.c=c;} },
  Vector3: V3,
};

const sandbox = {console, document: {}};
sandbox.window = sandbox; sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname, 'js', 'scene_drop_preview.js'), 'utf8'), sandbox);
const make = sandbox.sceneDropPreview;

section('1. 落点来自宿主 ground()（同源）');
{
  const calls = [];
  const scene = new Obj3();
  const p = make(THREE, {
    scene,
    ground: (e) => { calls.push(e); return new V3(1.13, 0, 2.37); },
    render: () => {},
  });
  const ev = {clientX: 100, clientY: 200};
  const landed = p.show(ev, [2, 1, 1], []);
  eq(calls[0], ev, 'ground() 用的就是拖放事件对象');
  eq(landed, [1.25, 0, 2.25], '落点按 0.25 取整（与 gizmo 吸附步长同源）');
  p.hide(); p.dispose();
}

section('2. 对齐参考线只在 0.25m 容差内');
{
  const p = make(THREE, {scene: new Obj3(), ground: () => new V3(2.20, 0, 3.10), render: () => {}});
  /* 邻居 x=2.25（差 0.05，应吸附）、z=3.50（差 0.40，超出容差不吸附） */
  const landed = p.show({}, [1, 1, 1], [[2.25, 3.50]]);
  eq(landed[0], 2.25, 'x 差 0.05 → 吸附到邻居 2.25');
  eq(landed[2], 3.0, 'z 差 0.40 超容差 → 保持自身取整 3.0');
  p.hide(); p.dispose();
}

section('3. 无邻居时纯取整，不产生假对齐');
{
  const p = make(THREE, {scene: new Obj3(), ground: () => new V3(-1.12, 0, 0.87), render: () => {}});
  eq(p.show({}, [1, 1, 1], []), [-1.0, 0, 0.75], '无邻居 → 纯 0.25 取整（-1.12→-1.0，0.87→0.75）');
  eq(p.hide(), undefined, 'hide 无返回值（幂等）');
  p.dispose();
}

console.log('\n' + '='.repeat(50));
console.log(`断言总数 ${pass + fail} 条：通过 ${pass} / 失败 ${fail}`);
if (fail) { console.log('有断言失败 ❌'); process.exit(1); }
console.log('全部通过 ✅');
