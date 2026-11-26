"""工艺路线加「分类」字段（2026-10-27 用户要求）。

## 分类规则（只这一条判据）

**看这条路线做到哪一步**，不看产品类别 —— 产品类别已经在物料档案里，
路线再分一次就是两套口径。

回填规则（可复核，不是猜的）：

    产品编码以 ``S-`` 开头  →  semi   半成品路线
    其余                   →  finished 成品路线（模型默认值已覆盖）

``shared``（通用路线：一条路线被多个产品共用）当前是 0 条：
``ProcessRoute.product`` 是单值外键，"共用"这件事现在**表达不出来**，
所以只留取值、不回填。要真支持共用得改成 M2M，那是另一件事。

## 实测（2026-10-27 本机库，39 条路线）

    7  条  完整链：制布→凹印→[淋膜]→制袋→质检入库
    4  条  半成品：S-BU-101 / S-BU-102 / S-CP-301 / S-LM-201
    28  条  只登记了一道「质检入库」→ 仍归 finished，
            但会被 ``chain_ok=False`` 标成「工序未配全」

⚠ 这 28 条**不能**因为"工序没配全"就归到一个单独的 category 里：
分类是业务属性（人工维护），完整度是算出来的。混在一起的话，
将来把工序补齐了还得回头改分类 —— 而那时没人记得这个字段。
"""

from django.db import migrations, models


def fill_category(apps, schema_editor):
    """按产品编码前缀回填：半成品（S-）→ semi，其余保持默认 finished。

    为什么用 ``update()`` 而不是逐条 ``save()``：39 条路线逐条 save 会触发
    39 次 UPDATE，且 ``ProcessRoute`` 上有 ``OperatorMixin``，save 还可能
    连带写 updated_by —— 迁移里不该产生这种业务副作用。
    """
    ProcessRoute = apps.get_model("mdm", "ProcessRoute")
    ProcessRoute.objects.filter(product__code__startswith="S-").update(
        category="semi")


def unfill_category(apps, schema_editor):
    """反向迁移什么都不做（noop）。

    为什么要显式写出来而不是用 ``migrations.RunPython.noop``：
    反正是 noop，但写出来能在这里说清"为什么不回滚数据"——
    回滚字段本身会把整列删掉，数据自然没了，再"恢复成 finished"
    纯属多一次全表 UPDATE，没有任何收益。
    """
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("mdm", "0024_operation_master"),
    ]

    operations = [
        migrations.AddField(
            model_name="processroute",
            name="category",
            field=models.CharField(
                choices=[("finished", "成品路线"),
                         ("semi", "半成品路线"),
                         ("shared", "通用路线")],
                db_index=True,
                default="finished",
                help_text="成品路线=产出可直接发货；半成品路线=产出交下游继续加工；"
                          "通用路线=不绑单一产品",
                max_length=16,
                verbose_name="路线分类"),
        ),
        migrations.RunPython(fill_category, unfill_category),
    ]
