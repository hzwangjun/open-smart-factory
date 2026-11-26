/* =====================================================================
   tools/probes 的公共基建（参数 / playwright / PASS-FAIL / 登录 / 布局常量）
   ---------------------------------------------------------------------
   为什么要有这一份：五个探针都要做同样四件事 —— 读 `--base-url`、拒绝开发端口、
   按统一格式打 PASS/FAIL、从 `mdm/views.py` 读布局常量。抄五遍的结果一定是
   某一份先漂（最典型的是某一份又把 140 当节距、把 8000 当默认地址）。

   ⚠ 这里**只做基建，不含任何断言**。断言属于各个探针自己 ——
   一旦断言被抽到公共库里，就会有人按"让公共库通过"去改它。
   ===================================================================== */
import fs from "node:fs";
import path from "node:path";
import {fileURLToPath} from "node:url";
import {createRequire} from "node:module";

export const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(HERE, "..", "..");      // 仓库根

/** 截图/JSON 落这里。选 tmp/ 是因为它已在 .gitignore 里（见根 .gitignore 末段），
 *  探针产物是"跑一遍就能再生成"的东西，不该进版本库、也不该为了它去改 .gitignore。 */
export const DEFAULT_OUT = path.join(ROOT, "tmp", "probes-out");

/** 默认夹具：真库 route 9 的 config-graph 响应（见 fixtures/ 里那份文件头注释）。 */
export const DEFAULT_PAYLOAD = path.join(HERE, "fixtures", "route9-config-graph.json");

/** 开发服务端口。**不许探它**：那是用户日常在看的实例，探针会往里发登录请求、
 *  跑完可能留下会话/脏数据。判据很直白 —— 探针只该打"自己起的"或"明确指定的"实例。 */
export const DEV_PORT = "8000";

const USAGE = `用法：node <probe>.mjs --base-url <url> [--user U --pass P | --storage-state F]
                            [--payload <route9 夹具.json>] [--out <目录>]

  --base-url      必填（或用环境变量 PROBE_BASE_URL）。**禁止 8000**（那是开发服务）。
  --user/--pass   能登录后台的 staff 账号（或用环境变量 PROBE_USER / PROBE_PASS）。
  --storage-state 已登录的 playwright storageState 文件（省掉每次登录）。
  --payload       route9 config-graph 夹具；默认 tools/probes/fixtures/ 里那份。
  --out           截图与 JSON 落盘目录，默认 tmp/probes-out/（已被 .gitignore 覆盖）。
  --lane-h        仅在自动读布局常量失败时兜底手填（正常情况下不传）。
  -h, --help      这一屏。
`;

/** 解析命令行。未知参数直接报错 —— 静默忽略会让"我传了 --base-url 却没生效"变成谜。 */
export function parseArgs(argv = process.argv.slice(2)) {
  const args = {
    baseUrl: process.env.PROBE_BASE_URL || "",
    user: process.env.PROBE_USER || "",
    pass: process.env.PROBE_PASS || "",
    storageState: process.env.PROBE_STORAGE_STATE || "",
    payload: process.env.PROBE_PAYLOAD || DEFAULT_PAYLOAD,
    out: DEFAULT_OUT,
    laneH: 0,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    const value = () => {
      const v = argv[i + 1];
      if (v === undefined || v.startsWith("--")) die(`${key} 后面缺值`);
      i += 1;
      return v;
    };
    switch (key) {
      case "--base-url": args.baseUrl = value(); break;
      case "--user": args.user = value(); break;
      case "--pass": args.pass = value(); break;
      case "--storage-state": args.storageState = value(); break;
      case "--payload": args.payload = path.resolve(value()); break;
      case "--out": args.out = path.resolve(value()); break;
      case "--lane-h": args.laneH = Number(value()); break;
      case "-h": case "--help": console.log(USAGE); process.exit(0); break;
      default: die(`不认识的参数 ${key}\n\n${USAGE}`);
    }
  }
  args.baseUrl = args.baseUrl.replace(/\/+$/, "");
  return args;
}

export function die(message, code = 2) {
  console.error("⛔ " + message);
  process.exit(code);
}

/** 需要真服务的探针（大屏那两个）调它；离线探针（M1 三个）不调。 */
export function needBaseUrl(args, who) {
  if (!args.baseUrl) {
    die(`${who} 需要 --base-url（或用环境变量 PROBE_BASE_URL）。\n` +
        `   ⚠ 不设默认值是有意的：猜一个地址，量出来的东西是"另一个实例"的，比不量更糟。`);
  }
  return refuseDevPort(args.baseUrl);
}

/** 8000 一律拒绝。这条规则由 run.sh 和每个探针各守一遍 ——
 *  探针可以被单独调用（README 里就是这么教的），只在 run.sh 守等于没守。 */
export function refuseDevPort(baseUrl) {
  let parsed;
  try {
    parsed = new URL(baseUrl);
  } catch (error) {
    die(`--base-url 不是合法 URL：${baseUrl}`);
  }
  if (parsed.port === DEV_PORT) {
    die(`拒绝探测 ${baseUrl}：8000 是开发服务，用户在用它。\n` +
        `   探针会登录、会截图、跑完可能影响那个实例的观感与数据。\n` +
        `   正确做法：不传 --base-url，让 run.sh 自己挑一个 8800+ 的空闲端口起临时实例。`);
  }
  return baseUrl;
}

/** 登录态：给了 storageState 就复用它（省 3 秒且不受验证码/限流影响），
 *  否则用账号密码走真登录表单 —— 与用户实际路径一致，能顺带验"登录还能用"。 */
export async function newContext(browser, args, viewport) {
  const options = {viewport: viewport || {width: 1920, height: 1080}};
  if (args.storageState) {
    if (!fs.existsSync(args.storageState)) die(`--storage-state 指向的文件不存在：${args.storageState}`);
    options.storageState = args.storageState;
  }
  const context = await browser.newContext(options);
  if (!args.storageState) {
    if (!args.user || !args.pass) {
      die(`需要 --user/--pass（或用环境变量 PROBE_USER/PROBE_PASS），或改用 --storage-state。\n` +
          `   探针不替你猜账号：猜出来的那个登不进去，失败原因会指向功能，而实际是凭据问题。`);
    }
  }
  return context;
}

export async function login(page, args) {
  if (args.storageState) return;              // 已带登录态
  await page.goto(args.baseUrl + "/login/", {waitUntil: "domcontentloaded"});
  await page.fill('input[name="username"]', args.user);
  await page.fill('input[name="password"]', args.pass);
  await Promise.all([
    page.waitForNavigation({waitUntil: "domcontentloaded"}).catch(() => {}),
    page.click('button[type="submit"], input[type="submit"]'),
  ]);
  /* 判据不是"点过登录按钮"，而是"真的离开了登录页"：
     账号密码错、账号非 staff、CSRF 失败都会停在 /login/，
     而那时候后面每一条断言都会以"找不到元素"的形式变红 —— 报错指向功能，浪费一轮排查。 */
  if (/\/login\/?$/.test(new URL(page.url()).pathname)) {
    die(`登录失败（仍停在 /login/）：检查 --user/--pass，且该账号必须能进后台（staff）。`);
  }
}

/** 加载 playwright。三种方式依次试，因为"装在哪"在不同机器上不一样：
 *  ① 仓库内 node_modules（npm i playwright 在仓库根）
 *  ② 上层目录的 node_modules（本机是 D:/claudecode/node_modules，CJS 解析能上去）
 *  ③ NODE_PATH（只对 CJS require 生效） */
export async function loadPlaywright() {
  try {
    return await import("playwright");
  } catch (error) {
    /* ignore：落到 CJS 解析 */
  }
  try {
    return createRequire(path.join(ROOT, "noop.js"))("playwright");
  } catch (error) {
    /* ignore */
  }
  die(`找不到 playwright。装法（三选一）：\n` +
      `   · 仓库根：npm i playwright && npx playwright install chromium\n` +
      `   · 复用机器上已有的：NODE_PATH=<某个 node_modules 的父目录> bash tools/probes/run.sh ...\n` +
      `   · 只装浏览器不装包是不行的，探针需要 playwright 的 API。`);
}

/** 从 `mdm/views.py` 读**唯一那处**布局常量。
 *
 *  为什么必须读、不能在探针里抄第二份：
 *   `LANE_H` 曾经是 140，某轮改成 152；当时有探针/脚本还按 140 算，
 *   结果"量出来的越界 4px"和"实际不越界"两个结论同时存在，谁也说不清信哪个。
 *   常量只有一个定义处（views.py 的注释里写着"只在这里定义一处"），探针就只能在运行时读它。 */
export function readLayoutConstants(overrideLaneH) {
  const file = path.join(ROOT, "mdm", "views.py");
  const text = fs.readFileSync(file, "utf8");
  const four = text.match(/^\s*W,\s*H,\s*GAP,\s*LANE_H\s*=\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/m);
  const two = text.match(/^\s*POOL_DY,\s*POOL_H\s*=\s*(\d+)\s*,\s*(\d+)/m);
  if (!four || !two) {
    if (overrideLaneH) {
      return {W: 200, H: 64, GAP: 58, LANE_H: overrideLaneH, POOL_DY: 96, POOL_H: 48,
        source: "手填(--lane-h)"};
    }
    die(`读不到 mdm/views.py 里的布局常量（正则没匹配上）。\n` +
        `   说明那行定义被改写成别的形状了 —— 请改这里的正则，或用 --lane-h 兜底并说明原因。`);
  }
  return {
    W: +four[1], H: +four[2], GAP: +four[3], LANE_H: +four[4],
    POOL_DY: +two[1], POOL_H: +two[2],
    source: "mdm/views.py",
  };
}

/** PASS/FAIL 计数器。失败不抛异常而是记账，这样"前面已经量到的"照样打得出来 ——
 *  探针的价值一半在红，一半在红了之后还能看见其余的读数。 */
export function makeChecker() {
  let pass = 0;
  const fails = [];
  return {
    ok(cond, name, extra) {
      if (cond) {
        pass += 1;
        console.log("  PASS " + name);
      } else {
        const tail = extra === undefined || extra === null ? "" : "  -> " + String(extra);
        fails.push(name + tail);
        console.log("  FAIL " + name + tail);
      }
      return !!cond;
    },
    note(message) { console.log("    · " + message); },
    get failed() { return fails.length; },
    summary() {
      console.log(`\n=== ${pass} PASS / ${fails.length} FAIL ===`);
      if (fails.length) {
        console.log("失败明细：");
        fails.forEach((f) => console.log("  - " + f));
      }
      return fails.length ? 1 : 0;
    },
  };
}

export function ensureDir(dir) {
  fs.mkdirSync(dir, {recursive: true});
  return dir;
}

/** 统一的收尾：浏览器关掉 + 退出码。忘了 close 会留一堆僵尸 chromium（本机实测攒到 7 个）。 */
export async function finish(browser, checker) {
  await browser.close();
  process.exit(checker.summary());
}

export function readText(relPath) {
  return fs.readFileSync(path.join(ROOT, relPath), "utf8");
}

export function readJson(file) {
  return JSON.parse(fs.readFileSync(file, "utf8"));
}
