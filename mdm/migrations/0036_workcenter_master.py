"""工作中心主数据 + ProcessStep.work_center 字符串改 FK（2026-11-20 用户拍板 P1-4）。

## 为什么不直接 AlterField

直接把 CharField 改成 ForeignKey，SQLite 会把旧字符串（如「包装台」）当 FK 值写进
work_center_id 列，Django 读出来全部指向不存在的主键 —— 一条不报错的静默损坏。
所以走"加临时列 → 回填 → 删旧列 → 改名"四步，任何一步失败都回滚，历史数据零丢失。

## 存量数据：实测 86 道工序 / 7 种非空 / 30 条空（2026-11-20 db.sqlite3）

- 7 种非空值：包装台39、吹膜机组7、柔印机组3、淋膜机组3、印刷机组2、
  卷筒包装台1、复合机组1 —— 全部建成主数据，同名归一。
- 30 条空值：留 NULL，不猜（沿用 Operation 迁移"留空比挂错好"的规矩）。
- **「卷筒包装台」与「包装台」不合并**：名字不同，是否为同一机组由人确认后
  在主数据页合并；迁移不替人做这个决定。
- workshop 不猜：工序的车间可能跨机组，迁移只按名字建中心，车间留空由人补。
"""
import django.db.models.deletion
from django.db import migrations, models


#: 工作中心初值 (code, name, sort)。code 用稳定 ASCII，不用中文名当 key。
#: 顺序按实测条数降序；命名照搬现场字符串，不翻译、不改写。
WORK_CENTERS = [
    ("PACK", "包装台", 10),
    ("BLOWN", "吹膜机组", 20),
    ("FLEXO", "柔印机组", 30),
    ("LAMINATE", "淋膜机组", 40),
    ("PRINT", "印刷机组", 50),
    ("REEL_PACK", "卷筒包装台", 60),
    ("COMPOSITE", "复合机组", 70),
]


def seed_and_backfill(apps, schema_editor):
    WorkCenter = apps.get_model("mdm", "WorkCenter")
    ProcessStep = apps.get_model("mdm", "ProcessStep")

    # 先建主数据（get_or_create 保证幂等；name 唯一已由模型约束）
    for code, name, sort in WORK_CENTERS:
        WorkCenter.objects.get_or_create(
            name=name, defaults={"code": code, "sort": sort})

    # 再回填：只处理非空字符串；空串保持 NULL。
    # code→name 用映射，不用"按名字猜 code"。
    name_to_pk = {wc.name: wc.pk for wc in WorkCenter.objects.all()}
    for step in ProcessStep.objects.exclude(work_center="").exclude(work_center=None):
        pk = name_to_pk.get(step.work_center)
        if pk is None:
            # 出现初值表没覆盖的字符串：按原名建一条，不丢数据。
            wc, _ = WorkCenter.objects.get_or_create(
                name=step.work_center,
                defaults={"code": f"WC-{len(name_to_pk) + 1:03d}", "sort": 999,
                          "remark": "迁移时发现的未登记机组，待人工核对"})
            pk = wc.pk
            name_to_pk[step.work_center] = pk
        ProcessStep.objects.filter(pk=step.pk).update(work_center_new_id=pk)


def unseed(apps, schema_editor):
    """反向迁移：断开 FK 引用后删主数据。

    反向执行时上面的 AddField(work_center_old) 已被撤销、字符串列 work_center 尚未
    恢复，所以这里不写回字符串 —— 反向只保证结构能退回去，不承诺内容复原。
    真要回退数据请从备份恢复；本迁移的正向已保证零丢失。
    """
    ProcessStep = apps.get_model("mdm", "ProcessStep")
    WorkCenter = apps.get_model("mdm", "WorkCenter")
    ProcessStep.objects.exclude(work_center=None).update(work_center=None)
    WorkCenter.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("mdm", "0035_product_default_warehouse"),
    ]

    operations = [
        migrations.CreateModel(
            name="WorkCenter",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True,
                                                    verbose_name="创建时间")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新时间")),
                ("code", models.CharField(max_length=32, unique=True,
                                          verbose_name="工作中心编码")),
                ("name", models.CharField(max_length=64, unique=True,
                                          verbose_name="工作中心名称")),
                ("workshop", models.CharField(blank=True,
                                              choices=[("fabric", "制布车间"), ("coating", "淋膜车间"),
                                                       ("flexo", "柔印车间"), ("bag", "制袋车间"),
                                                       ("blown", "吹膜车间"), ("print", "凹印车间"),
                                                       ("composite", "复合车间")],
                                              max_length=32, verbose_name="所属车间")),
                ("sort", models.PositiveSmallIntegerField(default=10, verbose_name="排序")),
                ("remark", models.CharField(blank=True, max_length=128, verbose_name="备注")),
            ],
            options={
                "verbose_name": "工作中心",
                "verbose_name_plural": "工作中心",
                "ordering": ["sort", "code"],
            },
        ),
        # 第一步：加可空临时 FK 列，旧字符串列 work_center 原样保留
        migrations.AddField(
            model_name="processstep", name="work_center_new",
            # 字段属性（related_name/help_text/verbose_name）在这里就写成最终值：
            # RenameField 只改列名，不改这些属性，留到下一版就变成多余的 AlterField。
            field=models.ForeignKey(
                blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                related_name="steps", to="mdm.workcenter", verbose_name="工作中心",
                help_text="用哪组机器做；留空表示未指定"),
        ),
        # 第二步：建主数据 + 回填临时列
        migrations.RunPython(seed_and_backfill, unseed),
        # 第三步：删旧字符串列
        migrations.RemoveField(model_name="processstep", name="work_center"),
        # 第四步：临时 FK 列改名为正式列名
        migrations.RenameField(
            model_name="processstep", old_name="work_center_new", new_name="work_center"),
    ]
