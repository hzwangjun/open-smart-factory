"""客户 / 供应商主数据 + 销售订单的客户改为外键。

**这份迁移是手写的，不能用 makemigrations 自动生成的那版。**
自动生成的是 `AlterField(customer, ForeignKey)`：SQLite 会重建整张表并按新类型
转换旧值，而旧值 `"华南零食集团"` 转不成整数主键 —— 结果是历史订单的客户名
全部丢失（要么变 NULL 触发 NOT NULL 约束失败，要么静默清零）。
所以拆成四步：建新列 → 回填 → 删旧列 → 改回原名，保证一条历史数据不丢。
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def forwards(apps, schema_editor):
    """把订单里现存的客户名去重，建成客户主数据，再回填外键。

    ⚠️ 这里有一个 Django 陷阱，写错会导致客户重复建两倍（本项目已实测踩到）：

        SalesOrder.objects.values_list("customer", flat=True).distinct()

    看起来没问题，但 `SalesOrder.Meta.ordering = ["-created_at"]`，
    Django 会把排序字段一起塞进 SELECT DISTINCT —— 实际执行的是

        SELECT DISTINCT customer, created_at FROM om_salesorder

    每张订单的 created_at 都不一样，所以 "10 张订单 / 5 个客户" 会返回
    **10 行**，5 个客户被建成 10 条记录。而且它不报错，只是数据多了一倍。
    必须先 `.order_by()` 显式清空排序，再 `distinct()`。

    只按**完全相同的字符串**合并，不做模糊匹配：模糊匹配会把"华南零食集团"和
    "华南零食集团上海分公司"合成一家，那比不合并更糟，且事后无法发现。
    真正的合并留给人工建档（V1.2）。

    编码用 C0001 顺序占位并写进备注：编码一旦被订单引用就不可再改
    （编码是历史数据的锚点），所以必须一眼看出"这是导入的占位值"。
    """
    Customer = apps.get_model("om", "Customer")
    SalesOrder = apps.get_model("om", "SalesOrder")

    raw = (SalesOrder.objects
           .order_by()                      # ← 关键：清掉 Meta.ordering，否则 distinct 失效
           .values_list("customer", flat=True)
           .distinct())

    # 归一化后再去重：strip 掉首尾空格后可能又出现重复（"万得隆超市 " vs
    # "万得隆超市"），这一步不能省 —— 编码冻结之后，一个带空格的编码
    # 就是一个永远匹配不上的值。
    names = sorted({n.strip() for n in raw if n and n.strip()})

    mapping = {}
    for i, name in enumerate(names, start=1):
        obj = Customer.objects.create(
            code=f"C{i:04d}", name=name,
            remark="由历史订单客户名自动建立，联系方式待补全")
        mapping[name] = obj.pk

    # 逐行回填（而不是 filter(customer=name) 一条 SQL 一个客户）：
    # 库里的原始值可能带首尾空格，SQL 等值匹配会漏掉那些行，
    # 结果就是"客户建出来了，但订单没挂上"——静默的半成品。
    rows = list(SalesOrder.objects.order_by().values_list("pk", "customer"))
    for order_pk, raw_name in rows:
        key = (raw_name or "").strip()
        if key in mapping:
            (SalesOrder.objects.filter(pk=order_pk)
             .update(customer_new_id=mapping[key]))


class Migration(migrations.Migration):

    dependencies = [
        ('om', '0002_salesorder_over_delivery_rate'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # ---------- 1. 建两张主数据表 ----------
        migrations.CreateModel(
            name='Customer',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='创建时间')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新时间')),
                ('code', models.CharField(max_length=32, unique=True, verbose_name='编码')),
                ('name', models.CharField(max_length=128, verbose_name='名称')),
                ('short_name', models.CharField(blank=True, max_length=64, verbose_name='简称')),
                ('contact', models.CharField(blank=True, max_length=64, verbose_name='联系人')),
                ('phone', models.CharField(blank=True, max_length=64, verbose_name='电话')),
                ('address', models.CharField(blank=True, max_length=256, verbose_name='地址')),
                ('tax_no', models.CharField(blank=True, max_length=64, verbose_name='税号')),
                ('payment_days', models.IntegerField(default=0, help_text='0 表示现结', verbose_name='账期(天)')),
                ('is_active', models.BooleanField(default=True, verbose_name='启用')),
                ('remark', models.TextField(blank=True, verbose_name='备注')),
                ('credit_limit', models.DecimalField(decimal_places=2, default=0, help_text='0 表示不控制信用额度', max_digits=14, verbose_name='信用额度(元)')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('updated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='最后修改人')),
            ],
            options={
                'verbose_name': '客户',
                'verbose_name_plural': '客户',
                'ordering': ['code'],
            },
        ),
        migrations.CreateModel(
            name='Supplier',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='创建时间')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新时间')),
                ('code', models.CharField(max_length=32, unique=True, verbose_name='编码')),
                ('name', models.CharField(max_length=128, verbose_name='名称')),
                ('short_name', models.CharField(blank=True, max_length=64, verbose_name='简称')),
                ('contact', models.CharField(blank=True, max_length=64, verbose_name='联系人')),
                ('phone', models.CharField(blank=True, max_length=64, verbose_name='电话')),
                ('address', models.CharField(blank=True, max_length=256, verbose_name='地址')),
                ('tax_no', models.CharField(blank=True, max_length=64, verbose_name='税号')),
                ('payment_days', models.IntegerField(default=0, help_text='0 表示现结', verbose_name='账期(天)')),
                ('is_active', models.BooleanField(default=True, verbose_name='启用')),
                ('remark', models.TextField(blank=True, verbose_name='备注')),
                ('supply_type', models.CharField(blank=True, choices=[('film', '薄膜'), ('fabric', '无纺布'), ('ink', '油墨'), ('outsource', '外协加工'), ('other', '其他')], max_length=16, verbose_name='供应类别')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='创建人')),
                ('updated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='最后修改人')),
            ],
            options={
                'verbose_name': '供应商',
                'verbose_name_plural': '供应商',
                'ordering': ['code'],
            },
        ),

        # ---------- 2. 订单上的收货信息快照 + 指定供应商 ----------
        migrations.AddField(
            model_name='salesorder',
            name='ship_to_address',
            field=models.CharField(blank=True, max_length=256, verbose_name='收货地址'),
        ),
        migrations.AddField(
            model_name='salesorder',
            name='ship_to_contact',
            field=models.CharField(blank=True, max_length=64, verbose_name='收货联系人'),
        ),
        migrations.AddField(
            model_name='salesorder',
            name='ship_to_phone',
            field=models.CharField(blank=True, max_length=64, verbose_name='收货电话'),
        ),
        migrations.AddField(
            model_name='salesorder',
            name='supplier',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='orders', to='om.supplier', verbose_name='客户指定供应商'),
        ),

        # ---------- 3. customer: 字符串 → 外键（四步，不许合并） ----------
        # 3.1 先加一个**可空**的新外键列。可空是必须的：此刻还没有任何数据，
        #     NOT NULL 会让 AddField 在 SQLite 上直接失败。
        migrations.AddField(
            model_name='salesorder',
            name='customer_new',
            field=models.ForeignKey(
                blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='orders_migrating', to='om.customer',
                verbose_name='客户'),
        ),
        # 3.2 回填
        #
        # 反向是 noop，且**整条迁移实际不可回退**（实测）：
        #   回退走到 3.3 的反向操作时，要把旧列 `customer = CharField(NOT NULL,
        #   无默认值)` 重新加回已有 10 行数据的表 —— SQLite 重建表时新列只能填
        #   NULL，`NOT NULL constraint failed: new__om_salesorder.customer` 当场失败，
        #   连 3.2 的反向都轮不到执行。
        # 这是 RemoveField 反向操作的通病（不是本迁移写错）。所以：
        #   **回退 = 用迁移前的数据库备份还原**（备份命令 `cp` 不够，要
        #   `sqlite3 db.sqlite3 ".backup 'x.db'"`，cp 不是事务一致的）。
        # 另一条路是留一个 customer_legacy 死列换可回退性 —— 本项目不选：
        # 一个永远不用的列比"回退要还原备份"更难排查。
        migrations.RunPython(forwards, migrations.RunPython.noop),
        # 3.3 删掉旧的字符串列
        migrations.RemoveField(
            model_name='salesorder',
            name='customer',
        ),
        # 3.4 把新列改回原名 customer（外键指向 Customer，仍是可空）
        migrations.RenameField(
            model_name='salesorder',
            old_name='customer_new',
            new_name='customer',
        ),
        # 3.5 回填完成后才收紧为 NOT NULL。这一步如果放在回填之前，
        #     11 条历史订单全部违反约束，迁移直接失败。
        migrations.AlterField(
            model_name='salesorder',
            name='customer',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='orders', to='om.customer', verbose_name='客户'),
        ),
    ]
