"""工序主数据：「提手」改为「分切」，排序挪到制布之后（2026-12-16 用户裁定）。

## 现状（迁移前实测 `mdm_operation`，6 条）

    code     name      sort
    FABRIC   制布      10
    PRINT    凹印      20
    COATING  淋膜      30
    BAG      制袋      40
    HANDLE   提手      45   ← 排在制袋之后
    QC       质检入库  50

## 裁定与业务口径（用户给定，不自行扩写）

无纺布袋工艺：粒子料 → **制布** → 无纺布卷料。
「提手」不是制袋之后的独立工序 —— 是**制布产出的半成品再经一道【分切】
得到提手卷料**；提手的**使用**发生在**制袋**工序。
所以这条工序主数据的名字是「分切」，排位在制布之后。

    name:   提手 → 分切
    sort:   45 → 15（制布 10 之后、凹印 20 之前；现有主数据无 15，不冲突）
    code:   HANDLE → SPLIT（原 code 描述的是产出物「提手」，不是工序「分切」；
            全仓引用点：`0024` 历史迁移之外只有 `dashboard/production_screen.py`
            的 `TOC_NON_INDEPENDENT_OPERATION_CODES` —— 2026-12-16 业务裁定
            「分切是独立产能单元」，该常量与 `non_independent` 分组已一并删除）
    remark: 「产出物料是提手」记在 `Operation.remark`（模型已有该字段，不另造字段）

## 反向

改回 HANDLE / 提手 / 45 / remark 空 —— 与 `0024` seed 的初值一致。
正反都按 code 定位、找不到就跳过（幂等）。
"""
from django.db import migrations

BEFORE = {"code": "HANDLE", "name": "提手", "sort": 45, "remark": ""}
AFTER = {
    "code": "SPLIT",
    "name": "分切",
    "sort": 15,
    # 「产出物料=提手」属于工序备注；Operation 没有单独的产出物料字段。
    "remark": "制布半成品经分切得到提手卷料；提手在制袋工序使用",
}


def _switch(apps, src, dst):
    Operation = apps.get_model("mdm", "Operation")
    op = Operation.objects.filter(code=src["code"]).first()
    if op is None:
        return      # 幂等：已经迁过 / 这条主数据不在这台库
    if Operation.objects.filter(code=dst["code"]).exclude(pk=op.pk).exists():
        raise RuntimeError(
            f"工序编码 {dst['code']!r} 已存在，无法把 {src['code']!r} 改过去")
    op.code = dst["code"]
    op.name = dst["name"]
    op.sort = dst["sort"]
    op.remark = dst["remark"]
    op.save(update_fields=["code", "name", "sort", "remark"])


def forward(apps, schema_editor):
    _switch(apps, BEFORE, AFTER)


def backward(apps, schema_editor):
    _switch(apps, AFTER, BEFORE)


class Migration(migrations.Migration):

    dependencies = [
        ("mdm", "0051_materiallot_uom_qty"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
