# jsQR（二维码解码兜底）

| 项 | 值 |
|---|---|
| 上游 | https://github.com/cozmo/jsQR （npm 包名 `jsqr`） |
| 版本 | 1.4.0（上游 `package.json` 最后的发布版本） |
| 许可 | Apache-2.0，全文见同目录 `LICENSE` |
| 入口 | `static/vendor/jsqr/jsQR.js`（webpack UMD 产物，挂 `window.jsQR`） |
| 引入页面 | `templates/scan/h5.html`（现场作业 H5 扫码） |

## 为什么本地 vendor 而不是 CDN

`docs/constraints.md` C-407：前端离线可用、三方资源全部 vendor。
现场 PDA 走的是车间内网，CDN 在离线/内网下不可达 —— 走 CDN 等于
「扫码在办公室好使、到现场就白屏」。

## 什么时候用得上它

`h5.html` 的扫码是双通道：

1. 原生 `BarcodeDetector` —— Android Chrome 有，最快；
2. `jsQR` —— PDA 常用 Android WebView，多数**没有** `BarcodeDetector`；
3. 手输 / 硬件扫码枪（HID 键盘）—— 没有摄像头时的唯一路径。

**边界**：jsQR 只解二维码（QR）。一维码（Code128 / Code39）它解不了，
现场标签若印成一维码，PDA 上只能走原生 API 或扫码枪。

## 更新方式

上游 `dist/jsQR.js` 直接覆盖同名文件即可，改完版本号同步本表。
产物里不带版本号，所以**别省这一步** —— 否则下次没人说得清现场跑的是哪一版。
