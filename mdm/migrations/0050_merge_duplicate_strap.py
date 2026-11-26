"""合并重复的打包带物料（2026-11-26 用户确认"是同一个东西"）。

## 现状（迁移前实测）

    M-STRAP-001  PP 打包带   unit=meter  包材  单价 0.18   BOM 引用 7 次
    PACK-STR-01  打包带      unit=roll   原料  无单价        仅 1 条库存（120 卷）

同一条打包带被拆成两个身份，根因就是"采购按卷、消耗按米"在一个物料上表达不出来
—— 而这正是多单位要解决的（见 `docs/material_dual_uom_design.md` §1.2）。

## 合并口径

1. **保留 `M-STRAP-001`**：它被 7 条 BOM 引用，是事实上的主档案；
   `PACK-STR-01` 没有任何 BOM/批次/流水引用，改起来代价最小。
2. 给 `M-STRAP-001` 配 `1 卷 = 1000 米`（**假设值**，见下面 ⚠）。
3. `PACK-STR-01` 的 120 卷库存并入，按 1000 折算成 120000 米，
   库位/批次保持原样（不同库位不同批次本来就是不同的库存行）。
4. 删除 `PACK-STR-01` 档案。

## ⚠ 1000 米/卷是假设值，不是实测

用户 2026-11-26 明确"**每卷都要称重**" —— 意味着真实换算率因卷而异。
本迁移里 1000 只是为了让现有 120 卷有个口径可落账，`remark` 里写明了待修正。
等批次级浮动换算（catch weight）落地后，这 120 卷应按实际称重复核。

## 为什么写成迁移而不是跑 shell

迁移可复现、可回滚、在别人的机器上也成立；shell 改数据只在本机生效，
下一次 `migrate` 到新库时数据仍然分叉。
"""
from decimal import Decimal

from django.db import migrations

OLD_CODE = "PACK-STR-01"
NEW_CODE = "M-STRAP-001"
ASSUMED_FACTOR = Decimal("1000")
NOTE = "合并自 PACK-STR-01；按假设 1000 米/卷折算，实际称重后需复核"


def merge(apps, schema_editor):
    Product = apps.get_model("mdm", "Product")
    MaterialUom = apps.get_model("mdm", "MaterialUom")
    Inventory = apps.get_model("wms", "Inventory")

    kept = Product.objects.filter(code=NEW_CODE).first()
    old = Product.objects.filter(code=OLD_CODE).first()
    if kept is None or old is None:
        return          # 幂等：已经合并过（或数据不在这台库）就跳过

    # 1) 配换算率（假设值，标在 remark 里）
    MaterialUom.objects.get_or_create(
        product=kept, unit="roll",
        defaults={"factor": ASSUMED_FACTOR, "sort": 10,
                  "is_active": True, "remark": NOTE})

    # 2) 库存并入：数量按换算率折成基本单位，库位/批次不动
    #    ⚠ `Inventory` 没有 remark 字段（实测字段清单里没有），所以"这批是假设折算"
    #      只能记在 MaterialUom.remark 上 —— 账面上看不出来，别在这里编一个字段名。
    for row in Inventory.objects.filter(material_code=OLD_CODE):
        row.material_code = NEW_CODE
        row.material_name = kept.name
        row.quantity = (Decimal(str(row.quantity)) * ASSUMED_FACTOR
                        ).quantize(Decimal("0.001"))
        row.unit = kept.unit
        row.save(update_fields=["material_code", "material_name", "quantity", "unit"])

    # 3) 删旧档案（有外键引用时会 PROTECT 拦住，那说明还有别处引用要一起看）
    if not old.used_in_bom.exists() and not old.bom_headers.exists():
        old.delete()


def unmerge(apps, schema_editor):
    """反向只做能确定的部分：把换算行停用。

    库存数量已经折算成米，反算回"卷"需要知道当时用的是哪个假设值 ——
    写死反算会让回滚看起来成功、实际数据已经错了。所以只停用换算行，
    剩下的交人工按备份恢复（备份在 output/uom_merge_backup.json）。
    """
    Product = apps.get_model("mdm", "Product")
    MaterialUom = apps.get_model("mdm", "MaterialUom")
    kept = Product.objects.filter(code=NEW_CODE).first()
    if kept is not None:
        MaterialUom.objects.filter(product=kept, unit="roll").update(is_active=False)


class Migration(migrations.Migration):
    dependencies = [
        ("mdm", "0049_clean_unit_values"),
        ("wms", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(merge, unmerge),
    ]
