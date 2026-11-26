"""抓取验收用的干净模型（2026-10-22）

用法：python tools/fetch_sample_models.py
清单：docs/sample_models_manifest.json

三条纪律：
  1. **许可随模型一起落盘**：每下一个模型就连同它的 README.md（许可声明）一起存，
     否则清单里写"CC0"只是我们的记忆，不是证据。
  2. **每个模型都要过体检**（twin/glb_inspect.py）：面数超预算的当场标出来 ——
     样本本身不合规的话，拿它验收"超面数被拒"就是自相矛盾。
  3. **下载失败要记下来，不许静默跳过**：清单说有 8 个、实际拿到 6 个，
     报告里必须写 6 —— 否则"样本集"这件事本身就是猜的。

关于镜像（2026-10-22 实测补充）：
  本机直连 raw.githubusercontent.com 返回 000（SSL exit 35），而 ghproxy.net /
  gh-proxy.com 两个镜像返回 200 且字节数与上游一致。所以这里按
  「直连 → 镜像1 → 镜像2」的顺序降级，并把命中的路径写进报告的 via 字段。
  为什么要记 via：如果哪天上游和镜像给出的文件不一样，光看「拿到了」三个字
  是查不出从哪条路来的。
"""
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from twin.glb_inspect import inspect_glb  # noqa: E402

OUT = os.path.join(ROOT, "twin_samples", "clean")
MANIFEST = os.path.join(ROOT, "docs", "sample_models_manifest.json")
REPORT = os.path.join(ROOT, "twin_samples", "REPORT.json")
TIMEOUT = 60

# 空字符串代表直连；其余为「镜像前缀 + 原始 URL」的拼接式代理。
# 顺序按 2026-10-22 实测吞吐排：gh-proxy.com ≈4MB/s，ghproxy.net ≈0.7MB/s。
# 会变的是速度，不会变的是「两条都留着」——单镜像限速时另一条能顶。
ROUTES = [
    ("https://gh-proxy.com/", "gh-proxy.com"),
    ("https://ghproxy.net/", "ghproxy.net"),
    ("", "direct"),
]
PROBE_TIMEOUT = 8      # 探测用：短超时，死的路不能拖住整个脚本
PROBE_BYTES = 2048     # 探测只读个头，不落盘
RETRY = 2              # 整轮失败后再来一遍：限速/抖动是瞬时的，不是"文件不存在"


def probe_routes(url):
    """用第一个模型的 URL 探一次，返回真正可用的路径列表（保持优先级顺序）。

    为什么必须先探测：直连不通时每个请求要等满 60 秒超时，8 个模型就是 8 分钟，
    表现为脚本"卡死"。探测把"这条路不通"这件事花 6 秒证明一次就够了。
    """
    alive = []
    for prefix, label in ROUTES:
        try:
            req = urllib.request.Request(
                prefix + url, headers={"User-Agent": "mes-demo/1.0"})
            with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT) as r:
                head = r.read(PROBE_BYTES)
            if head:
                alive.append((prefix, label))
                print("  探测 OK  ", label)
            else:
                print("  探测 空响应", label)
        except Exception as exc:
            print("  探测 FAIL", label, type(exc).__name__)
    return alive


def readme_url_of(url):
    """从模型 URL 推出它的 README.md 地址。

    ⚠ 这里踩过一次：Khronos 的目录结构是
        Models/BoxTextured/README.md
        Models/BoxTextured/glTF-Binary/BoxTextured.glb
    许可声明在**上一级**，不在放 glb 的 glTF-Binary/ 里。
    按「同目录」去拼（只砍掉文件名）会得到 glTF-Binary/README.md → 404，
    而 404 被 except 吞掉后只留下一句"未取到"，看不出来是路径写错了。
    """
    parent = url.rsplit("/", 1)[0]          # …/Models/X/glTF-Binary
    if parent.endswith("/glTF-Binary"):
        parent = parent[: -len("/glTF-Binary")]   # …/Models/X
    return parent + "/README.md"


def _download(url, dest, routes=None, timeout=TIMEOUT, what="模型"):
    """按路径顺序降级下载，整轮失败再重试 RETRY 次。返回 (字节数, 命中的路径名)。

    为什么要重试：镜像限速是瞬时的。同一时刻实测 Avocado 只有 21KB/s、
    而 Lantern 能到 4MB/s —— 把这种抖动当成"文件不存在"记进报告，
    报告就会撒谎（说 0/8，而其实全都拿得到）。
    """
    routes = routes or ROUTES
    if not routes:
        raise RuntimeError("没有任何可用下载路径（直连与镜像全不通）")
    last_exc = None
    for attempt in range(RETRY + 1):
        for prefix, label in routes:
            target = prefix + url
            try:
                req = urllib.request.Request(
                    target, headers={"User-Agent": "mes-demo/1.0"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    declared = r.headers.get("Content-Length")
                    data = r.read()
                if not data:
                    # 镜像对不存在的文件可能返回 200 + 空体，不能当成成功
                    raise ValueError("响应为空")
                # 体积校验：镜像被截断时同样返回 200，只有长度能识破。
                # 少了这一步，"下载成功"可能是一份残缺的 glb。
                if declared and declared.isdigit() and len(data) != int(declared):
                    raise ValueError(
                        f"体积不符：声明 {declared}B，实收 {len(data)}B（被截断）")
                with open(dest, "wb") as f:
                    f.write(data)
                return len(data), label
            except Exception as exc:
                last_exc = exc
        if attempt < RETRY:
            # 带上 what：否则 README 的重试会印在模型 OK 后面，
            # 看起来像模型下载出了问题，实际是另一个文件。
            print(f"    [{what}] 重试第 {attempt + 1} 轮：{type(last_exc).__name__}")
    raise last_exc


def fetch(url, dest):
    size, _via = _download(url, dest)
    return size


def write_attribution(man, items):
    """生成 twin_samples/ATTRIBUTION.md —— CC BY 系列要求署名，署名不能只活在脑子里。

    CC0 的不用署名；CC BY 的必须署名；NC 的连商用都不许，所以单独列一段警告。
    """
    ok = [r for r in items if r.get("commercial_ok") is not False]
    nc = [r for r in items if r.get("commercial_ok") is False]
    lines = [
        "# 验收样本来源与署名",
        "",
        "> 本文件由 `tools/fetch_sample_models.py` 生成，请勿手改。",
        "> 许可结论以每个样本旁的 `<名称>.README.md` 原文为准。",
        "",
        "## 可随产品分发（commercial_ok = true）",
        "",
        "| 样本 | 作者 | 许可 | 署名要求 |",
        "| --- | --- | --- | --- |",
    ]
    for r in ok:
        lines.append("| {} | {} | {} | {} |".format(
            r["name"], r.get("author") or "", r.get("license") or "",
            r.get("attribution") or "无需署名"))
    if nc:
        lines += ["", "## ⚠ 不可商用（仅本机开发期测试，禁止进交付包/演示包）", ""]
        for r in nc:
            src = next((m for m in man["干净样本"] if m["name"] == r["name"]), {})
            lines.append("- **{}**：`{}` —— {}".format(
                r["name"], r.get("license") or "",
                src.get("commercial_note", "")))
    lines += ["", "来源仓库：https://github.com/KhronosGroup/glTF-Sample-Assets", ""]
    path = os.path.join(ROOT, "twin_samples", "ATTRIBUTION.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print("署名文件 →", os.path.relpath(path, ROOT))


def main():
    man = json.load(open(MANIFEST, encoding="utf-8"))
    os.makedirs(OUT, exist_ok=True)
    print("探测下载路径（最多 6 秒一条）...")
    routes = probe_routes(man["干净样本"][0]["url"])
    if not routes:
        print("直连与镜像全部不可达，抓取中止。")
        json.dump({"expected": len(man["干净样本"]), "got": 0,
                   "routes": [], "abort": "所有下载路径不可达"},
                  open(REPORT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        return 1

    items = []
    for m in man["干净样本"]:
        name = m["name"]
        dest = os.path.join(OUT, name + ".glb")
        rec = {"name": name, "url": m["url"], "author": m["author"],
               "source": m["source"],
               "license": m.get("license"),
               "commercial_ok": m.get("commercial_ok"),
               "attribution": m.get("attribution", "")}
        try:
            # 已落盘且非空就复用：重跑只为补 README 时，没必要再搬 41MB。
            # 报告里 via 写 "cached" —— 这是事实，不是"又下载了一次"。
            if os.path.exists(dest) and os.path.getsize(dest) > 0:
                size, via = os.path.getsize(dest), "cached"
            else:
                size, via = _download(m["url"], dest, routes=routes)
            rec["downloaded"] = True
            rec["size_bytes"] = size
            rec["via"] = via
            rep = inspect_glb(open(dest, "rb").read())
            rec["triangles"] = rep["triangles"]
            rec["inspect_ok"] = rep["ok"]
            rec["issues"] = [i["code"] for i in rep["issues"]]
        except Exception as exc:
            rec["downloaded"] = False
            rec["error"] = f"{type(exc).__name__}: {exc}"
        # 许可文件（README.md）—— 有就存，没有就记明"未取到"
        readme_url = readme_url_of(m["url"])
        try:
            _size, readme_via = _download(
                readme_url, os.path.join(OUT, name + ".README.md"),
                routes=routes, what="README")
            rec["license_file"] = name + ".README.md"
            rec["license_via"] = readme_via
        except Exception as exc:
            rec["license_file"] = None
            rec["license_note"] = f"未取到 README.md（{type(exc).__name__}）—— 许可需人工核对后填入本清单"
        items.append(rec)
        print(("OK  " if rec.get("downloaded") else "FAIL"), name,
              rec.get("triangles"), (rec.get("via") or rec.get("error", "")))

    summary = {
        "expected": len(man["干净样本"]),
        "got": sum(1 for r in items if r.get("downloaded")),
        "inspect_ok": sum(1 for r in items if r.get("inspect_ok")),
        "commercial_ok": sum(1 for r in items if r.get("commercial_ok")),
        "non_commercial": [r["name"] for r in items if r.get("commercial_ok") is False],
        "routes": [label for _p, label in routes],
        "items": items,
    }
    json.dump(summary, open(REPORT, "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    write_attribution(man, items)
    print("拿到", summary["got"], "/", summary["expected"],
          "| 体检通过", summary["inspect_ok"],
          "| 可商用", summary["commercial_ok"],
          "| 不可商用", summary["non_commercial"],
          "→ twin_samples/REPORT.json")
    return 0 if summary["got"] == summary["expected"] else 2


if __name__ == "__main__":
    sys.exit(main())
