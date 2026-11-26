"""清洗单位字段的中文/空值（2026-11-26 多单位前置）。

## 为什么要清

实测 `Inventory.unit` 混着两套写法：

    kg 37 / piece 10 / **个 5** / 米 2 / wan_piece 2 / **万个 1** / roll 1 / **空 1**

`Bom.unit` 同样（kg 35 / 个 8 / 万个 5 / 米 5 / 吨 4 / wan_piece 3 / piece 3 / meter 3）。

枚举值和中文指同一个单位，却存成两个值。后果是每个换算函数都要写两套键
（`common/uom._UNIT_BASE` 的注释里承认踩过：只写中文那套时 `product.unit='piece'`
认不出来，判定"不可折算"而跳过倒扣，报错看着像数据问题）。

## 映射规则

中文 → 枚举值（与 `common/dicts.py` 的 uom 字典一致）：
    个→piece 万个→wan_piece 米→meter 万米→wan_meter 吨→ton 千克→kg 卷→roll

空值 → 按**物料档案的基本单位**补；查不到档案（原料身份是字符串）就按 `kg`。
不按 `piece` 兜底：原料几乎都是 kg，填 `piece` 会让"50000 piece 的布"这种
假数据留下来（实测 id=61 就是 `S-BU-101` 半成品、50000 单位）。

## 反向

反向迁移把枚举值**不**改回中文 —— 中文是历史写法，不是目标状态。
只把空值恢复为空（通过备份文件人工恢复，见 output/uom_clean_backup.json）。
"""
from django.db import migrations

CN_TO_ENUM = {
    "个": "piece",
    "万个": "wan_piece",
    "米": "meter",
    "万米": "wan_meter",
    "吨": "ton",
    "千克": "kg",
    "卷": "roll",
}


def clean_units(apps, schema_editor):
    Inventory = apps.get_model("wms", "Inventory")
    Bom = apps.get_model("mdm", "Bom")
    Product = apps.get_model("mdm", "Product")

    for cn, en in CN_TO_ENUM.items():
        Inventory.objects.filter(unit=cn).update(unit=en)
        Bom.objects.filter(unit=cn).update(unit=en)

    # 空单位：按物料档案的基本单位补
    base_by_code = dict(Product.objects.values_list("code", "unit"))
    for row in Inventory.objects.filter(unit=""):
        row.unit = base_by_code.get(row.material_code) or "kg"
        row.save(update_fields=["unit"])
    for row in Bom.objects.filter(unit=""):
        code = (row.material_code or "").strip()
        row.unit = base_by_code.get(code) or "kg"
        row.save(update_fields=["unit"])


class Migration(migrations.Migration):
    dependencies = [
        ("mdm", "0048_material_uom"),
        ("wms", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(clean_units, migrations.RunPython.noop),
    ]
