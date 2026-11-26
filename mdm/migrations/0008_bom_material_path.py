"""``Bom`` 加 ``material``（可展开的子件）与 ``path``（物化路径），``level`` 改成系统维护。

契约：``report/bom_tree_contract.md`` §1.2 / §2

这一条**不动存量数据**：4 行 BOM 的 ``material`` 全为 NULL（它们都是原料叶子，
符合 B2 规则），``level`` 现有值（1/1/2/2…实测根=1、子=2）与
"由 parent 推出"的结果一致。

``path`` 是新列，建列时只能用一次性默认值 ``""``（``preserve_default=False``，
所以模型上并不存在这个默认值 —— 将来谁用 ``bulk_create`` 绕过 ``save()``
会得到空路径，而空路径由 ``check_bom_tree`` 报成 I1 违规，不会静默通过）。
真正的回填在下一条迁移里做，因为它需要父子的 ``path`` 一起算。
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('mdm', '0007_product_product_type'),
    ]

    operations = [
        migrations.AddField(
            model_name='bom',
            name='material',
            field=models.ForeignKey(
                blank=True,
                help_text='指向半成品/成品；为空表示原料，看 material_code',
                null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name='used_in_bom', to='mdm.product',
                verbose_name='子件（可生产物）'),
        ),
        migrations.AddField(
            model_name='bom',
            name='path',
            field=models.CharField(
                db_index=True, default='', editable=False,
                help_text='如 000004/000012/，由 save() 维护，勿手改',
                max_length=512, verbose_name='物化路径'),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name='bom',
            name='level',
            field=models.PositiveSmallIntegerField(
                default=1, editable=False, verbose_name='层级'),
        ),
        migrations.AddConstraint(
            model_name='bom',
            constraint=models.CheckConstraint(
                condition=models.Q(('material', models.F('product')),
                                   _negated=True),
                name='bom_no_self_reference'),
        ),
    ]
