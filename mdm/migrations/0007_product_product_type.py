"""``Product`` 扩成「可生产物」：加 ``product_type``，``category`` 只对成品必填。

契约：``report/bom_tree_contract.md`` §1.1 / §7.1

为什么这一条**没有** RunPython 回填：``product_type`` 带 ``default="finished"``，
Django 在建列时就把 35 条存量全部填成 ``finished`` —— 它们本来就是成品。
这是"用字段默认值表达存量语义"，比再写一段迁移脚本更不容易错。

``category`` 只是 ``blank=True``（表单可空），**数据库列仍然 NOT NULL**，
值域一个字都没动 —— 所以 ``dashboard/trace.py``、``/mdm/choices``、
前端下拉全都不用改（契约 §7.1 的改动面）。

⚠️ 回滚限制（实测，务必读）
---------------------------
``migrate mdm 0006`` 本身**能成功**（``product_type`` 列被删掉，库回到
"只有成品"的状态）。但如果在库里已经有半成品之后再前滚回来：

  1. 重加 ``product_type`` 列时所有行拿到默认值 ``finished``
     —— 原来的那 4 条半成品**变成成品了**（它们的类型信息随列一起没了，
     恢复不了，这不是本迁移的疏忽，是"删列必然丢信息"）；
  2. 紧接着加 ``product_finished_has_category`` 约束时，
     这 4 行恰好是"成品但没有袋型"（半成品的 category 本来就是空），
     于是 ``migrate`` 当场报
     ``IntegrityError: CHECK constraint failed: product_finished_has_category``。

这是**刻意不自动修复**的：能做的"修复"只有给它们硬塞一个袋型
（比如 sterilization），那正是本迁移要禁止的语义污染 —— 用一个假值换
迁移成功，等于把数据问题埋进报表里。正确做法：回滚前先导出
``code, product_type``（或直接重建演示库），前滚后按导出的值回填。
"""

import django.db.models.deletion  # noqa: F401  （Django 生成迁移的固定导入）
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('mdm', '0006_building_floorlevel_spacezone_machine_space_zone'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='product_type',
            field=models.CharField(
                choices=[('finished', '成品'), ('semi', '半成品')],
                db_index=True, default='finished', max_length=16,
                verbose_name='物料类型'),
        ),
        migrations.AlterField(
            model_name='product',
            name='category',
            field=models.CharField(
                blank=True,
                choices=[('sterilization', '立体袋'), ('vest', '背心袋'),
                         ('freshness', '保鲜袋'), ('composite', '复合手提袋'),
                         ('hanging', '吊带吨袋'), ('roll', '连卷保鲜袋'),
                         ('ziplock', '自封骨袋')],
                max_length=32, verbose_name='产品类别'),
        ),
        migrations.AddConstraint(
            model_name='product',
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(('product_type', 'finished'), _negated=True),
                    models.Q(('category', ''), _negated=True),
                    _connector='OR'),
                name='product_finished_has_category'),
        ),
    ]
