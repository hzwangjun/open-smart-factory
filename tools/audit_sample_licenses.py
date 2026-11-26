"""复核样本许可：拿 README 原文去核对 docs/sample_models_manifest.json。

用法：
    python tools/audit_sample_licenses.py                  # 核对默认清单
    python tools/audit_sample_licenses.py --manifest X.json # 核对指定清单（用于变异自证）

为什么需要这个脚本（2026-10-22 的真实教训）：
  清单里原本每个样本的 license 只写了一句"见同目录 README.md"。
  抓下来一看，Duck 是 SCEA Shared Source（非开源）、DamagedHelmet 的原版是
  CC BY-NC 4.0（禁商用）—— 这两个都要进"能卖给 B 端客户"的样本集。
  也就是说：**只要许可结论只活在人脑子里，它就会和事实漂移，而且漂移得很安静。**

  所以这里做三件事：
    1. 断言"清单说有 N 个，磁盘上就得有 N 套 glb + README"（防路径写错变成 0 个全过）；
    2. 从 README Legal 段抽许可关键字，跟清单里的 license 对账；
    3. 只要 README 出现 NC / SCEA 这类限制，而清单写 commercial_ok=true，
       直接判红 —— 这正是本次抓到的那类错误。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLEAN = os.path.join(ROOT, "twin_samples", "clean")
DEFAULT_MANIFEST = os.path.join(ROOT, "docs", "sample_models_manifest.json")

# 判据关键字：README 原文里出现什么，就意味着什么
MARKERS = {
    "cc0": "Creative Commons Zero",
    "cc_by": "Creative Commons Attribution 4.0",
    "cc_by_nc": "Non Commercial",
    "scea": "SCEA Shared Source",
    "apache": "Apache License",
    "mit": "MIT License",
}
RESTRICTIVE = ("cc_by_nc", "scea")   # 出现任一 → 不可商用


def legal_section(path):
    """取 README 的 ## Legal 段落（许可声明只在这一段，别在全文里乱 grep）。"""
    text = open(path, encoding="utf-8", errors="replace").read()
    idx = text.find("## Legal")
    return text[idx:] if idx >= 0 else ""


def detect(path):
    sec = legal_section(path)
    found = {k: (v.lower() in sec.lower()) for k, v in MARKERS.items() if v.lower() in sec.lower()}
    return set(found), sec


def expected_licenses(license_text):
    """把清单里的 license 字段翻译成"期望在 README 里看到哪些标记"。"""
    t = (license_text or "").lower()
    want = set()
    if "cc0" in t:
        want.add("cc0")
    if "by-nc" in t or "non commercial" in t or "nc " in t:
        want.add("cc_by_nc")
    # 只在没有显式排除 NC 时才期望 CC BY（"CC BY 4.0（重制）+ CC BY-NC 4.0（原版）"两者都要）
    if "cc by 4.0" in t or "cc by" in t:
        want.add("cc_by")
    if "scea" in t:
        want.add("scea")
    return want


def audit(manifest_path):
    man = json.load(open(manifest_path, encoding="utf-8"))
    samples = man["干净样本"]
    problems, rows = [], []

    # ① 数量前提：清单说有 N 个，磁盘上就得有 N 套。少了不是"部分成功"，
    #    是"这一轮核对没做完"，必须先点名，否则后面全是空检查。
    if len(samples) < 1:
        problems.append("清单为空 —— 核对范围是 0 个，本脚本等于没跑")
    have = [f for f in os.listdir(CLEAN)] if os.path.isdir(CLEAN) else []
    if len(have) < len(samples):
        problems.append(
            f"磁盘只有 {len(have)} 个文件，清单声明 {len(samples)} 个样本 —— 先跑 fetch_sample_models.py")

    for m in samples:
        name = m["name"]
        glb = os.path.join(CLEAN, name + ".glb")
        rd = os.path.join(CLEAN, name + ".README.md")
        row = {"name": name, "license": m.get("license"),
               "commercial_ok": m.get("commercial_ok")}
        if not os.path.exists(glb):
            problems.append(f"{name}: 缺 {name}.glb")
            rows.append(row)
            continue
        if not os.path.exists(rd):
            problems.append(f"{name}: 缺许可文件 {name}.README.md —— 许可结论无据可查")
            rows.append(row)
            continue

        actual, _sec = detect(rd)
        want = expected_licenses(m.get("license"))
        row["readme_markers"] = sorted(actual)

        # ② 清单写的许可，README 里必须真的出现过
        missing = want - actual
        if missing:
            problems.append(f"{name}: 清单写「{m.get('license')}」，README 里找不到 {sorted(missing)}")

        # ③ 限制性许可 vs commercial_ok —— 这是本次真正抓到的错
        restrictive = actual & set(RESTRICTIVE)
        if restrictive and m.get("commercial_ok") is not False:
            problems.append(
                f"{name}: README 含限制性许可 {sorted(restrictive)}，但清单标 commercial_ok=true")
        if not restrictive and m.get("commercial_ok") is False:
            problems.append(
                f"{name}: README 未发现限制性许可，但清单标 commercial_ok=false —— 清单可能过时")

        # ④ 要署名就必须有署名内容
        if "cc_by" in actual and not (m.get("attribution") or "").strip():
            problems.append(f"{name}: 许可含 CC BY（需署名），但 attribution 为空")
        rows.append(row)

    print(f"{'样本':<16}{'清单许可':<38}{'README 标记':<24}可商用")
    for r in rows:
        print(f"{r['name']:<16}{str(r['license'])[:36]:<38}"
              f"{','.join(r.get('readme_markers') or ['-']):<24}{r['commercial_ok']}")
    print()
    if problems:
        print(f"发现 {len(problems)} 处不一致：")
        for p in problems:
            print("  ✗", p)
        return 1
    print(f"核对 {len(samples)} 个样本，清单与 README 原文一致。")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=DEFAULT_MANIFEST)
    sys.exit(audit(ap.parse_args().manifest))
