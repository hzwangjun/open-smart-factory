/* twin_site.js 自测的 node 入口。
   跑法：node static/twin_site.test.js

   为什么单独一个文件：`TwinSite.selfTest()` 本身就是"纯数学断言集合"（不碰 DOM），
   以前只能在浏览器控制台或验收脚本里跑 —— 那意味着**不跑就不知道坏了**。
   现在 node 一条命令就能跑，改动 twin_site.js（投影/坐标/可见面/坡屋顶）之后
   第一件事就是跑它。
*/
const TwinSite = require("./js/twin_site.js");

const rows = TwinSite.selfTest();
const fail = rows.filter((r) => !r.pass);

console.log("── twin_site selfTest " + "-".repeat(40));
rows.forEach((r) => {
  console.log("  " + (r.pass ? "✓" : "✗") + " " + r.name +
    (r.detail === undefined || r.pass ? "" : "  → " + r.detail));
});
console.log("\n" + "=".repeat(64));
console.log(`断言总数 ${rows.length} 条：通过 ${rows.length - fail.length} / 失败 ${fail.length}`);
if (fail.length) { console.log("有断言失败 ❌"); process.exit(1); }
console.log("全部通过 ✅");
