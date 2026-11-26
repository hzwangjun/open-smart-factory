"""工序主数据（Operation）+ BOM 行挂工序 + 工序挂工序类型（2026-10-27）。

## 这一步解决什么

`Bom.step`（指向某条路线里的具体工序行）撑不住业务，实测证据：

- 「制布」在 **7 条路线里各有一份**，而 4 个半成品的路线**只有一道「质检入库」** ——
  它们的粒子行/膜料行**无处可挂**；
- ERP-A那种"一个产品多套 BOM、工艺路线共用"的玩法，必须让 BOM 行指向
  **跨路线共享的工序**，而不是某条路线的一步。

所以新建 `Operation`（工序主数据），`Bom.step` 撤掉，换 `Bom.operation`；
`ProcessStep` 也加 `operation`（工序 → 工序类型）。

## 存量数据：只建主数据、不猜归属

本迁移只做三件事：
  1. 建 5 条工序主数据（制布 / 凹印 / 淋膜 / 制袋 / 质检入库）；
  2. `ProcessStep.operation` 按**同名**回填（名字对不上的留空，不动）；
  3. `Bom.operation` **一条都不回填**。

第 3 条是上一轮的教训：上一版按"路线里唯一一道「原位流转」工序"回填，结果
5 个成品的行全挂到「凹印」——纸箱、打包带、提手织带、半成品布都错。
**留空比挂错好**：留空会在审核前检查里被拦住，人来补；挂错直接扣错料且不报错。

BOM 行的工序归属改由 `manage.py set_bom_operations` 带**显式映射表**完成
（可 dry-run、可审阅、可改），不在迁移里猜。
"""
from django.db import migrations, models

#: 工序主数据初值：(code, name, sort)
OPERATIONS = [
    ("FABRIC", "制布", 10),
    ("PRINT", "凹印", 20),
    ("COATING", "淋膜", 30),
    ("BAG", "制袋", 40),
    ("QC", "质检入库", 50),
    # 「提手」只在保鲜袋那一条路线里出现（一道原位流转工序），
    # 但它确实是独立的一道加工，建进来；没有它那条路线的工序类型会留空。
    ("HANDLE", "提手", 45),
]


def seed(apps, schema_editor):
    Operation = apps.get_model("mdm", "Operation")
    ProcessStep = apps.get_model("mdm", "ProcessStep")

    by_name = {}
    for code, name, sort in OPERATIONS:
        op, _ = Operation.objects.get_or_create(
            code=code, defaults={"name": name, "sort": sort})
        by_name[name] = op

    filled, missing = 0, {}
    for step in ProcessStep.objects.all():
        op = by_name.get((step.name or "").strip())
        if op is None:
            missing[step.name] = missing.get(step.name, 0) + 1
            continue
        step.operation = op
        step.save(update_fields=["operation"])
        filled += 1

    print(f"\n  工序主数据：{len(by_name)} 条")
    print(f"  工序（ProcessStep）挂上工序类型：{filled} 道")
    if missing:
        detail = "、".join(f"{k or '(空)'}×{v}" for k, v in missing.items())
        print(f"  ⚠ 名字对不上工序主数据、留空：{detail}")
    print("  BOM 行的工序归属：**不回填**（用 manage.py set_bom_operations）")


def unseed(apps, schema_editor):
    ProcessStep = apps.get_model("mdm", "ProcessStep")
    ProcessStep.objects.update(operation=None)


class Migration(migrations.Migration):

    dependencies = [
        ("mdm", "0023_bom_header_and_step"),
    ]

    operations = [
        migrations.CreateModel(
            name="Operation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True,
                                                    verbose_name="创建时间")),
                ("updated_at", models.DateTimeField(auto_now=True,
                                                    verbose_name="更新时间")),
                ("code", models.CharField(max_length=32, unique=True,
                                          verbose_name="工序编码")),
                ("name", models.CharField(max_length=64, verbose_name="工序名称")),
                ("sort", models.PositiveSmallIntegerField(default=10,
                                                          verbose_name="默认序号")),
                ("remark", models.CharField(blank=True, max_length=128,
                                            verbose_name="备注")),
            ],
            options={
                "verbose_name": "工序",
                "verbose_name_plural": "工序",
                "ordering": ["sort", "code"],
            },
        ),
        # Bom.step（指向具体工序行）撤掉，换 operation（指向工序主数据）
        migrations.RemoveField(model_name="bom", name="step"),
        migrations.AddField(
            model_name="bom",
            name="operation",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.deletion.PROTECT,
                related_name="bom_lines", to="mdm.operation",
                verbose_name="消耗工序",
                help_text="这一行的料在哪道工序被消耗；留空表示未指定（审核时应清零）"),
        ),
        migrations.AddField(
            model_name="processstep",
            name="operation",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.deletion.PROTECT,
                related_name="steps", to="mdm.operation", verbose_name="工序类型"),
        ),
        migrations.RunPython(seed, unseed),
    ]
