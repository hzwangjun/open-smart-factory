"""把现有物模型按行业惯例 struct 化（2026-10-26，四件事第 3 条收尾）。

## 为什么分组由平台给、不让用户填

上一版把"哪个属性归哪个组件"做成一份待填 JSON 交给用户 —— 这是错的。
分组是**行业惯例**，不是业务机密：制袋机的 speed 归主传动、temperature 归
加热/料筒，这条跟现场用哪家 PLC 无关，也不需要用户来拍。把这件事回推给
用户，只会得到一份空文件，或者一次"填完发现方向不对"的返工。

所以分组以内置 `PLAN` 固化：可复现、可 diff、改一行再跑就行。
用户真正要维护的是**数值和阈值**，不是层级。

## 幂等

做法是「先摘平、再重挂」：
  1. `export_payload()` 导出当前库里的**真实树**；
  2. 不管叶子原来挂在哪，全部摘平成一个字典（`_flatten`）；
  3. 按 `PLAN` 重新组装组件 → 校验 → 写库。

所以跑一次和跑十次结果一样。`PLAN` 只覆盖它认识的属性，
**没提到的属性原样保留在顶层**（宁可露在顶层，也不要悄悄丢掉）。

## 用法

    python manage.py seed_thing_model_struct --dry-run          # 只统计
    python manage.py seed_thing_model_struct                    # 写库
    python manage.py seed_thing_model_struct --out docs/samples/thing_models_grouped.json
"""
from pathlib import Path

from django.core.management.base import BaseCommand

from openplatform import thing_model_io
#: 点位默认分级。方案 §2.7：L1 驱动 3D 动画、L2 上卡片/看板、L3 只进历史库。
#: 只有 `PLAN[*]["l1"]` 里点名的才是 L1，其余一律 L2。
DEFAULT_LEVEL = "L2"

#: 分组清单 —— 键是物模型 code。
#:   components：[(组件标识, 组件中文名, [叶子属性标识, ...]), ...]，列表顺序即界面展示顺序
#:   l1：驱动 3D 动画的点位（status/speed/temperature 这类"一眼要看出转没转"的）
#:
#: 分组理由（不是随手分的）：
#:   · 控制器三件套（状态/报警/运行时长）永远一起看，合成一个折叠组；
#:   · 传动 / 加热是**两个独立的控制回路**，混在一起会让"温度到了但转速没到"看不出来；
#:   · 计数是产量口径，跟工单报工对账，单独一组；
#:   · 电表按「计量」（瞬时量+累计量）与「电能质量」（功率因数）拆开 ——
#:     前者进能耗看板，后者进设备健康度，两张屏的人不是同一批。
PLAN = {
    "TM-BAG-MACHINE": {
        "components": [
            ("controller", "控制器", ["status", "alarm_code", "run_hours"]),
            ("drive", "主传动", ["speed"]),
            ("heater", "加热/料筒", ["temperature"]),
            ("counter", "计数", ["output_count"]),
        ],
        "l1": ["status", "speed", "temperature"],
    },
    "TM-COATING-MACHINE": {
        "components": [
            ("controller", "控制器", ["status"]),
            ("extruder", "挤出", ["melt_temp"]),
            ("roller", "压辊", ["pressure"]),
            ("line", "线速度/膜厚", ["line_speed", "film_thickness"]),
        ],
        "l1": ["status", "line_speed"],
    },
    "TM-POWER-METER": {
        "components": [
            ("metering", "计量", ["voltage", "current", "power", "energy"]),
            ("quality", "电能质量", ["power_factor"]),
        ],
        "l1": [],
    },
    "TM-TEMP-CTRL": {
        "components": [
            ("controller", "控制器", ["mode", "heating"]),
            ("measure", "实测", ["temperature"]),
            ("setpoint", "设定", ["set_point"]),
        ],
        "l1": ["heating", "temperature"],
    },
}


def _flatten(props):
    """把一份导出结果里的叶子属性全部摘平 → {identifier: 叶子字典}。

    为什么必须摘平：`export_payload()` 导出的是真实树，第二次执行时叶子已经
    挂在组件下面了。不摘平就会"组件套组件"，而 struct 只允许一层 —— 校验会红。
    """
    out = {}
    for it in props:
        if it.get("type") == "struct":
            for child in it.get("specs") or []:
                out[child["identifier"]] = dict(child)
        else:
            out[it["identifier"]] = dict(it)
    return out


def build_payload():
    """导出 → 按 PLAN 重新分组 → 返回 (payload, warnings)。不写库。"""
    data = thing_model_io.export_payload()
    warnings = []
    seen_models = set()

    for m in data["models"]:
        spec = PLAN.get(m["modelId"])
        if not spec:
            continue
        seen_models.add(m["modelId"])
        leaves = _flatten(m["properties"])
        l1 = set(spec.get("l1") or [])
        tree, used = [], set()

        for ident, cname, members in spec["components"]:
            picked = []
            for leaf_id in members:
                if leaf_id not in leaves:
                    warnings.append(f"{m['modelId']}.{ident}: PLAN 里的 `{leaf_id}` "
                                    f"模型里没有，跳过（改 PLAN 或先建属性）")
                    continue
                picked.append(leaf_id)
                used.add(leaf_id)
            if not picked:
                warnings.append(f"{m['modelId']}.{ident}: 一个叶子都没匹配上，跳过该组件")
                continue
            kids = []
            for leaf_id in picked:
                item = leaves[leaf_id]
                item["level"] = "L1" if leaf_id in l1 else DEFAULT_LEVEL
                kids.append(item)
            tree.append({"identifier": ident, "type": "struct",
                         "name": cname, "specs": kids})

        # PLAN 没收纳的叶子留在顶层：露出来是可见的问题，丢掉是不可见的事故
        leftover = [k for k in leaves if k not in used]
        for k in leftover:
            warnings.append(f"{m['modelId']}: 属性 `{k}` 不在 PLAN 里，保留在顶层")
        tree.extend(leaves[k] for k in leftover)

        m["properties"] = tree

    for code in PLAN:
        if code not in seen_models:
            warnings.append(f"PLAN 里的物模型 `{code}` 库里没有，跳过")

    return data, warnings


class Command(BaseCommand):
    help = "按行业惯例把物模型 struct 化（幂等，可反复执行）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只校验和统计，不写库")
        parser.add_argument("--out", help="把生成的分组结果另存为 JSON（便于 diff / 备份）")

    def handle(self, *args, **opts):
        data, warnings = build_payload()
        for w in warnings:
            self.stdout.write(self.style.WARNING("· " + w))

        # 先校验再写库：分组写错的话，宁可一条都不写，也不要写一半留下半成品
        errors, vwarn = thing_model_io.validate_payload(data)
        for w in vwarn:
            self.stdout.write(self.style.WARNING("⚠ " + w))
        if errors:
            for e in errors:
                self.stdout.write(self.style.ERROR("✗ " + e))
            self.stdout.write(self.style.ERROR("分组结果不合规，未写库"))
            raise SystemExit(1)

        if opts["out"]:
            import json
            # 目录不存在就建：`--out docs/samples/x.json` 第一次跑时 docs/samples 通常还没建，
            # 直接 open 会抛 FileNotFoundError，看起来像"命令坏了"。
            Path(opts["out"]).parent.mkdir(parents=True, exist_ok=True)
            with open(opts["out"], "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=2))
            self.stdout.write(f"分组结果已写出 → {opts['out']}")

        # 逐模型报一行：光看总数看不出"哪台设备的组没了"
        for m in data["models"]:
            comps = [p for p in m["properties"] if p.get("type") == "struct"]
            leaves = sum(len(c.get("specs") or []) for c in comps)
            leaves += len([p for p in m["properties"] if p.get("type") != "struct"])
            self.stdout.write(f"  {m['modelId']:22s} 组件 {len(comps)} / 叶子 {leaves}")

        summary, failed = thing_model_io.import_payload(data, dry_run=opts["dry_run"])
        for e in failed:
            self.stdout.write(self.style.ERROR("✗ " + e))
        tag = "[dry] " if opts["dry_run"] else ""
        self.stdout.write(self.style.SUCCESS(
            f"{tag}struct 化完成：模型 {summary['models']} 个，组件 {summary['components']} 个，"
            f"属性 {summary['properties']} 个；未纳入、原样保留 {summary['kept']} 个"))
        if failed:
            raise SystemExit(1)
