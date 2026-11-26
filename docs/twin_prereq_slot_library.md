# 占位单：库键词表（`slotGrid()` 补 `library` 键）

**状态**：占位，**现在不执行**。等 P0-b 派单时一次性交给前端 owner。
**来源**：`report/twin_asset_ddl.md` §12 / `report/twin_asset_contract.md` §6.5（team-lead 已批）
**为什么不现在做**：P0-a 的完成判据是 `static/js/**` 的 git diff 为空；这条改动只有在端点 `/api/v1/wms/locations/slots/` 上线后才需要（P0-a 不做该端点）。现在改会让验收基线作废，且两个人各补一次键的风险更高。

---

## 要改

`static/js/asrs_params.js` 的 `slotGrid()` 返回对象补一个 `library` 键，取值用 **DB 的 `wms.Location.library` 值域**：

```js
// A 库
{ ...现有返回值, library: "stacker_a" }
// B 库
{ ...现有返回值, library: "stacker_b" }
// 四向车库
{ ...现有返回值, library: "multishuttle" }
```

## 验收

喂端点 `/api/v1/wms/locations/slots/` 返回的 7 条 `records`，`ws_slots.js::splitRecords(records, grids)` 的 **`rejected` 必须是空数组**（今天全部落 `unresolved/unknown-library`，因为 `library` 全是空串 —— 这是数据缺口，上色前必须先填 `Location.library`）。

## ⚠ 缺键时必须 fail-fast，不许退化成"全 rejected"

在 `splitRecords` 开头加一条断言（**与补键同一个提交**）：

```js
// grids 里任何一个缺 library 键 ⇒ 立即 throw，不许继续跑
need(Array.isArray(grids) && grids.every((g) => typeof g.library === "string" && g.library),
  "splitRecords：grids 里缺 library 键 —— 补库键之前无法定位归属。" +
  "此处必须 fail-fast：继续跑会把『还没有库键』演成 7 条 rejected（红字=数据非法），" +
  "而现场会去改根本没有错的 Location.library。");
```

**为什么这条不能省**：没有它，`byLib[undefined]` 会让每一行都走 `rejected / unknown-library-id`。`rejected` 的语义是"数据非法、要人修"，而真实原因是"前端还没补库键" —— **让一个正常状态长得像数据故障，比直接报错更贵**（本项目已反复栽在这上面，见 `ws_slots.js:719-723` 的原话）。

## ⚠ 接线后必须验证"屏幕真的变了"，不能只看 `applied` 数

这条是 2026-10-22 真事：`setSlotStates()` 末尾漏了一次 `render()`，账面 `applied:221`、**屏幕一动不动**（数据写进了 buffer，没人画）。抓这个 bug 花了 qa 一轮 —— 因为"applied 221"看起来完全正常。

接上数据之后，验收必须包含**一条渲染层断言**（不是只看返回值）：

```
① 画上了：applied > 0（数据进了 buffer）
② 真画了：取一帧像素 / frameStats，证明颜色真的变了
③ 还真是"画掉了"：setSlotStates({}) 清空后，像素必须回到未上色时的值
④ 三条分别断言 ——
     只断 ① 抓不到"没 render"；
     只断 ② 抓不到"数据没进来"；
     只断 ①② 抓不到"清空没重绘"
```

**第 ③ 条为什么必须单独写**：清空那一帧 `applied` 恰好是 **0**，所以任何 `if (applied) render()` 式的修法都会漏掉它。表现是"先亮后清的场景**停在旧颜色上**，看起来像数据还在"，而报告里 `states: 0`。

**通用形态**：**"算对了"和"画出来了"是两件事，而它们的返回值常常都正常；"清掉了"是第三件。**

## 禁止

**Python 侧禁止把 `stacker_a` 翻译成 `A`**（或 `B`/`四向`）。一旦有翻译函数，就等于承认"库里一套词表、前端一套词表"，翻译函数是第三处 —— 三处里任何两处不一致都不报错。

## 执行时机

P0-b 派单时，**一次性**交给前端 owner（`fv-rackscene`，`asrs_params.js` 的现有实现方）。**不许两个人各补一次键** —— 那会让"哪一份生效"无从判断。
