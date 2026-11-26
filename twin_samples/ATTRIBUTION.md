# 验收样本来源与署名

> 本文件由 `tools/fetch_sample_models.py` 生成，请勿手改。
> 许可结论以每个样本旁的 `<名称>.README.md` 原文为准。

## 可随产品分发（commercial_ok = true）

| 样本 | 作者 | 许可 | 署名要求 |
| --- | --- | --- | --- |
| BoxTextured | Cesium | CC BY 4.0 | © 2017 Cesium（Cesium logo 为商标，见 LicenseRef-LegalMark-Cesium） |
| Avocado | Microsoft | CC0 1.0 | 无需署名 |
| BoomBox | Microsoft | CC0 1.0 | 无需署名 |
| Lantern | Microsoft | CC0 1.0 | 无需署名 |
| WaterBottle | Microsoft | CC0 1.0 | 无需署名 |
| Corset | Microsoft | CC0 1.0 | 无需署名 |
| CesiumMan | Cesium | CC BY 4.0 | © 2017 Cesium |
| Fox | PixelMannen / @tomkranis | CC0 1.0（模型）+ CC BY 4.0（绑定与动画） | 模型 PixelMannen（CC0）；绑定与动画 @tomkranis（CC BY 4.0） |

## ⚠ 不可商用（仅本机开发期测试，禁止进交付包/演示包）

- **Duck**：`SCEA Shared Source License 1.0` —— 非开源许可（索尼自有 Shared Source），条款未授予商用分发权。仅开发期本机测试用，不进交付包。
- **DamagedHelmet**：`CC BY 4.0（重制）+ CC BY-NC 4.0（原版）` —— 原版为 CC BY-NC 4.0，NC 限制随派生关系传导到整份模型。仅开发期本机测试用。

## 本仓库分发范围

**本仓库不包含任何第三方 `.glb` 二进制文件**（`.gitignore` 已排除 `twin_samples/clean/*.glb`）。
此处仅保留许可原文与署名，作为合规证据；模型由使用者按 `tools/fetch_sample_models.py`
自行下载，下载后的使用义务由下载者按上表承担。上述「不可商用」两项在开源仓库中
**不得以任何形式重新分发**。

例外：`twin_samples/dirty/*.glb` 两个文件是**本仓库自有产物**，由 `tools/make_dirty_models.py`
在内存中构造基础几何与测试扩展生成，不读取任何第三方模型，可随仓库分发。

来源仓库：https://github.com/KhronosGroup/glTF-Sample-Assets
