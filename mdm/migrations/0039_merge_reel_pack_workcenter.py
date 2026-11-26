"""「卷筒包装台」并入「包装台」（2026-11-20 用户拍板）。

## 背景

工作中心主数据迁移（0036）按**现场字符串原样**建了 7 个中心，其中
「包装台」(39 道工序) 与「卷筒包装台」(1 道工序) 名字不同，迁移**没有合并** ——
因为"名字不同是否同一机组"是业务判断，迁移不替人做。

用户 2026-11-20 明确：「卷筒包装台」并入「包装台」。本迁移执行该合并。

## 安全边界

- 只动 REEL_PACK（code）这一个中心；按 code 定位，不按名字猜（名字可能被改）。
- 先把引用它的工序改挂到 PACK，再删 REEL_PACK（PROTECT 会拦住倒序）。
- 若 REEL_PACK 不存在（新库/已合并过），整步 no-op（幂等）。
- 反向迁移**不恢复**：合并是单向业务决定，把一条工序重新拆回"卷筒包装台"
  需要新信息（哪几道是卷筒的），不该由一条回滚自动决定。
"""
from django.db import migrations


def merge_reel_pack(apps, schema_editor):
    WorkCenter = apps.get_model("mdm", "WorkCenter")
    ProcessStep = apps.get_model("mdm", "ProcessStep")

    reel = WorkCenter.objects.filter(code="REEL_PACK").first()
    pack = WorkCenter.objects.filter(code="PACK").first()
    if reel is None:
        return  # 已合并或新库，无事可做
    if pack is None:
        # 目标不存在就建一个（防止只跑本迁移、0036 未建 PACK 的极端顺序）
        pack = WorkCenter.objects.create(code="PACK", name="包装台", sort=10)
    # 先改挂引用，再删（PROTECT）
    ProcessStep.objects.filter(work_center=reel).update(work_center=pack)
    WorkCenter.objects.filter(pk=reel.pk).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("mdm", "0038_bom_selection_rule"),
    ]

    operations = [
        migrations.RunPython(merge_reel_pack, migrations.RunPython.noop),
    ]
