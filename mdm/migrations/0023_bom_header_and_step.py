"""BOM 单头（多版本）+ BOM 行挂工序（2026-10-27 用户拍板）。

## 这次改的是什么

用户三条口径：
  1. 同一产品**多套 BOM 共存**，用"默认"决定当前用哪套；其他版本也能用，手动选；
  2. **审核要人工点击**；
  3. **BOM 行要挂工序** —— 每个 BOM 行都要对应一道生产工序。

第 1、2 条需要"单头"这个载体（改之前 BOM 是纯行级，没有地方挂审核/默认/版本）；
第 3 条给行加 `step`。

## 存量数据怎么处理（这是本迁移最容易出错的部分）

**单头**：给每个"已经有 BOM 行"的产品建一张单（V1.0），状态**直接标已审核**。
为什么不标未审核：这些 BOM 此刻正在被报工/倒扣使用，标未审核等于当场宣布
"现有的全部不算数"，而界面上不会有任何报错，只是工单突然找不到 BOM。
标已审核是**承认现状**；谁要改，走"反审核 → 改 → 再审核"。

**工序**：**一条都不回填，全部留空，等人工指定。**

### 2026-10-27 第二次修订：我原来的回填规则是错的

第一版按"该产品路线上**唯一一道**「原位流转（不入库）」的工序"回填。
在演示库里跑出来是：5 个成品的行**全挂到了「凹印」**。实测对照：

| 物料 | 该挂 | 第一版挂到 | |
|---|---|---|---|
| `M-INK-02` 凹版油墨 | 凹印 | 凹印 | ✅ |
| `M-CTN-001` 纸箱 | 包装/制袋 | 凹印 | ❌ |
| `M-STRAP-001` 打包带 | 包装/制袋 | 凹印 | ❌ |
| `S-LM-201` 单淋膜布 | 制袋 | 凹印 | ❌ |
| `M-WEB-01` 提手织带 | 制袋 | 凹印 | ❌ |

**留空比挂错好**：留空会被"审核前检查"拦住，人来补；
挂错会直接扣错料，而且不报错 —— 库存悄悄少了，没人知道为什么。

### 还有一个更硬的阻塞：工序没有"跨路线共享的身份"

「制布」在 **7 条路线里各有一份**（7 个不同的 `ProcessStep` 行）——
`ProcessStep` 是"某条路线下的一步"，不是"工序类型"。
而 4 个半成品的路线**只有一道「质检入库」**，里面压根没有制布/淋膜，
所以 `S-BU-101` 的粒子行（真正的原料投入点）**无处可挂**。

`Bom.step` 指向具体工序行，因此只对"本产品路线里存在的那道"有效。
ERP-A把「工序」做成**主数据**、BOM 行指向工序类型，正是为了绕开这件事。
我们下一步要引入「工作中心（work center）」来承担这个角色，届时再统一回填。
"""
from django.db import migrations, models


def backfill(apps, schema_editor):
    Product = apps.get_model("mdm", "Product")
    Bom = apps.get_model("mdm", "Bom")
    BomHeader = apps.get_model("mdm", "BomHeader")

    product_ids = (Bom.objects.values_list("product_id", flat=True)
                   .distinct().order_by("product_id"))
    made = 0

    for pid in list(product_ids):
        product = Product.objects.filter(pk=pid).first()
        if product is None:
            continue
        header = BomHeader.objects.create(
            product_id=pid,
            code=f"BOM-{product.code}"[:32],
            name=product.name,
            version="V1.0",
            status="audited",            # 承认现状：这批 BOM 正在被使用
            audited_by="migration",
            is_default=True,
        )
        made += 1
        Bom.objects.filter(product_id=pid).update(header=header)

    print(f"\n  BOM 单头：新建 {made} 张（V1.0，已审核，默认）")
    print("  工序归属：**全部留空，等人工指定**（理由见文件头 2026-10-27 第二次修订）")


def unbackfill(apps, schema_editor):
    """回滚：删掉本迁移建的单头（行上的 FK 会被 SET NULL？不会 —— CASCADE）。

    因为 `Bom.header` 是 CASCADE，删单头会连行一起删。所以回滚只清 FK 关系，
    不删单头 —— 让用户自己决定留不留数据。
    """
    Bom = apps.get_model("mdm", "Bom")
    Bom.objects.update(header=None, step=None)


class Migration(migrations.Migration):

    dependencies = [
        ("mdm", "0022_workshop_machine_type"),
    ]

    operations = [
        migrations.CreateModel(
            name="BomHeader",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                # 这两对字段来自 common.TimestampMixin / OperatorMixin。
                # ⚠ 手写迁移**必须与 mixin 完全一致**，否则 `makemigrations --check`
                # 会立刻提出一条"只改 verbose_name/类型"的无意义迁移 ——
                # 那种迁移在 review 时看起来像漏了什么，其实什么都没有。
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True,
                                                    verbose_name="创建时间")),
                ("updated_at", models.DateTimeField(auto_now=True,
                                                    verbose_name="更新时间")),
                ("created_by", models.ForeignKey(
                    blank=True, null=True, on_delete=models.deletion.SET_NULL,
                    related_name="+", to="auth.user", verbose_name="创建人")),
                ("updated_by", models.ForeignKey(
                    blank=True, null=True, on_delete=models.deletion.SET_NULL,
                    related_name="+", to="auth.user", verbose_name="最后修改人")),
                ("code", models.CharField(max_length=32, unique=True,
                                          verbose_name="BOM 编号")),
                ("name", models.CharField(blank=True, max_length=128,
                                          verbose_name="BOM 名称")),
                ("version", models.CharField(default="V1.0", max_length=16,
                                             verbose_name="版本")),
                ("status", models.CharField(
                    choices=[("draft", "未审核"), ("audited", "已审核")],
                    default="draft", max_length=16, verbose_name="审核状态")),
                ("audited_by", models.CharField(blank=True, max_length=64,
                                                verbose_name="审核人")),
                ("audited_at", models.DateTimeField(blank=True, null=True,
                                                    verbose_name="审核时间")),
                ("is_default", models.BooleanField(default=False,
                                                   verbose_name="默认BOM")),
                ("remark", models.CharField(blank=True, max_length=256,
                                            verbose_name="备注")),
                ("product", models.ForeignKey(
                    on_delete=models.deletion.CASCADE, related_name="bom_headers",
                    to="mdm.product", verbose_name="产品")),
            ],
            options={
                "verbose_name": "BOM 单",
                "verbose_name_plural": "BOM 单",
                "ordering": ["product__code", "-is_default", "version"],
            },
        ),
        migrations.AddConstraint(
            model_name="bomheader",
            constraint=models.UniqueConstraint(
                fields=("product", "version"),
                name="uniq_bom_version_per_product"),
        ),
        migrations.AddConstraint(
            model_name="bomheader",
            constraint=models.UniqueConstraint(
                condition=models.Q(("is_default", True)), fields=("product",),
                name="uniq_default_bom_per_product"),
        ),
        # ① 先加**可空**外键（否则存量 34 行没有 header 无法落库）
        migrations.AddField(
            model_name="bom",
            name="step",
            field=models.ForeignKey(
                blank=True, null=True, on_delete=models.deletion.SET_NULL,
                related_name="bom_lines", to="mdm.processstep",
                verbose_name="消耗工序",
                help_text="这一行的料在哪道工序被消耗；留空表示未指定（审核时应清零）"),
        ),
        migrations.AddField(
            model_name="bom",
            name="header",
            field=models.ForeignKey(
                null=True, on_delete=models.deletion.CASCADE,
                related_name="lines", to="mdm.bomheader", verbose_name="BOM 单"),
        ),
        # ② 回填（必须在 ③ 之前）
        migrations.RunPython(backfill, unbackfill),
        # ③ 收成非空
        migrations.AlterField(
            model_name="bom",
            name="header",
            field=models.ForeignKey(
                on_delete=models.deletion.CASCADE,
                related_name="lines", to="mdm.bomheader", verbose_name="BOM 单"),
        ),
    ]
