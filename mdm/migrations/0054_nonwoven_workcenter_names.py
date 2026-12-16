"""工作中心（机组）主数据改名：塑料薄膜袋机组名 → 无纺布袋工艺对应的机组名（2026-12-16 用户拍板）。

## 为什么必须和 0053 同批

`mdm/0053_nonwoven_demo_routes` 已把 7 条 demo 路线的工序改成无纺布袋工艺并挂上
Operation，但 `ProcessStep.work_center` 指向的机组名还是塑料薄膜袋时代的 ——
`制布` 挂在「吹膜机组」、`凹印` 挂在「柔印机组 / 印刷机组」、`淋膜` 挂在「复合机组」、
`制袋` 挂在「分切机组 / 热切机组 / 提手机 / 分切卷筒机 / 缝合机组 / 切袋机组」。
工序名与机组名自相矛盾（工序页上一行写着「制布」、下一行工作中心写「吹膜机组」）。

`mes_demo` 的 WorkCenter 仍是旧名（吹膜/柔印/印刷/复合机组），**没有照抄**它 ——
本仓按用户裁定改成无纺布袋工艺名。

## 改名表（只改 name 与 remark；**不**改 code、**不**改任何 ProcessStep.work_center 外键）

| code（不变） | 旧 name | 新 name | 挂在哪些工序 |
|---|---|---|---|
| BLOWN | 吹膜机组 | 制布机组 | 制布（7 条路线） |
| FLEXO | 柔印机组 | 凹印机组1# | 凹印（BQ/BX/LT/ZF 里的 BX/LT/ZF） |
| PRINT | 印刷机组 | 凹印机组2# | 凹印（DD、RH） |
| LAMINATE | 淋膜机组 | 淋膜机组1# | 淋膜（DD、LT、ZF） |
| COMPOSITE | 复合机组 | 淋膜机组2# | 淋膜（RH） |
| WC-分切机组 | 分切机组 | 制袋机组1# | 制袋（BQ-003） |
| WC-热切机组 | 热切机组 | 制袋机组2# | 制袋（BX-002、LT-001） |
| WC-提手机 | 提手机 | 制袋机组3# | 制袋（DD-005） |
| WC-分切卷筒机 | 分切卷筒机 | 制袋机组4# | 制袋（LJ-006） |
| WC-缝合机组 | 缝合机组 | 制袋机组5# | 制袋（RH-004） |
| WC-切袋机组 | 切袋机组 | 制袋机组6# | 制袋（ZF-007） |

* 同一道 Operation 有多台机组（凹印 2 台、淋膜 2 台、制袋 6 台，来自不同产品的
  不同设备/机台分组）→ 统一用 `<工艺>机组<序号>#` 命名，name 唯一约束不会撞；
  原设备类型（热切/提手/缝合/切袋/分切卷筒）写进 `WorkCenter.remark` 保留可追溯。
* **不改的两类**：
  · 质检/人工工位：`包装台`(PACK)、`卷筒包装台`(WC-卷筒包装台) 维持现状（与 mes_demo 一致）；
  · 没有被任何工序引用的 `冲孔机组`(WC-冲孔机组)：随 0053 把「冲孔」并入制袋后已闲置，
    本轮不猜它该对应什么，保持原样。
* **不改外键**：`ProcessStep.work_center` 仍指向同一个 WorkCenter 行（只改行的 name），
  所以「哪道工序用哪台机组」的分组不变，只是名字对齐了工艺。

## 正向 / 反向（都幂等、按 name 定位）

* 正向：旧 name 在、新 name 不在 → 改 name + remark 追加「2026-12-16 随无纺布袋工艺改名（原「旧名」）」；
  旧 name 不在、新 name 在 → 已改过，跳过；两个都存在 → 抛错（歧义，不猜）；
* 反向：新 name 在 → 改回旧 name，并把上述 remark 片段剥掉（回到原 remark）。
* 全新库（未 seed，没有这些机组）→ 两个都不在 → 跳过（幂等 no-op）。
"""
from django.db import migrations

#: (旧 name, 新 name) —— 顺序即 制袋机组1#..6# 的编号顺序
RENAMES = [
    ("吹膜机组", "制布机组"),
    ("柔印机组", "凹印机组1#"),
    ("印刷机组", "凹印机组2#"),
    ("淋膜机组", "淋膜机组1#"),
    ("复合机组", "淋膜机组2#"),
    ("分切机组", "制袋机组1#"),
    ("热切机组", "制袋机组2#"),
    ("提手机", "制袋机组3#"),
    ("分切卷筒机", "制袋机组4#"),
    ("缝合机组", "制袋机组5#"),
    ("切袋机组", "制袋机组6#"),
]

REMARK_MAX = 128


def _note(old_name):
    return f"2026-12-16 随无纺布袋工艺改名（原「{old_name}」）"


def _append_note(remark, note):
    remark = remark or ""
    if note in remark:
        return remark
    if not remark:
        return note
    combined = f"{remark}；{note}"
    # 备注有 128 上限；放不下就不动旧备注（不截断已有内容），改名本身仍生效
    return combined if len(combined) <= REMARK_MAX else remark


def _strip_note(remark, note):
    remark = remark or ""
    if remark == note:
        return ""
    if remark.startswith(note + "；"):
        return remark[len(note) + 1:]
    if remark.endswith("；" + note):
        return remark[:-(len(note) + 1)]
    return remark.replace(note, "").strip("；")


def forward(apps, schema_editor):
    WorkCenter = apps.get_model("mdm", "WorkCenter")
    for old, new in RENAMES:
        src = WorkCenter.objects.filter(name=old).first()
        dst = WorkCenter.objects.filter(name=new).first()
        if src is None:
            # 已改过（dst 在）或这台库没有该机组（全新库）→ 跳过
            continue
        if dst is not None:
            raise RuntimeError(
                f"工作中心「{old}」与「{new}」同时存在，无法自动改名（需人工裁决）")
        src.name = new
        src.remark = _append_note(src.remark, _note(old))
        src.save(update_fields=["name", "remark"])


def backward(apps, schema_editor):
    WorkCenter = apps.get_model("mdm", "WorkCenter")
    for old, new in RENAMES:
        obj = WorkCenter.objects.filter(name=new).first()
        if obj is None:
            continue        # 已回滚过，或这台库本来就没有该机组
        if WorkCenter.objects.filter(name=old).exists():
            raise RuntimeError(
                f"回滚冲突：工作中心「{old}」已存在，无法把「{new}」改回")
        obj.name = old
        obj.remark = _strip_note(obj.remark, _note(old))
        obj.save(update_fields=["name", "remark"])


class Migration(migrations.Migration):

    dependencies = [
        ("mdm", "0053_nonwoven_demo_routes"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
