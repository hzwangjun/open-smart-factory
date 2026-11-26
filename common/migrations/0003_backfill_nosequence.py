"""把 NoSequence 序列表按现有业务单号回填。

为什么需要这一步
----------------
序列表是新增的空表，它的 seq 从 0 开始。而 om/mes/wms 里**已经有**今天生成的
单号（SO-20261017-0011、WO-...-0008、MV-...-0006）。
如果不回填，序列表第一次 next() 会返回 -0001，与库里已有单号撞 unique 约束
→ 用户建单时直接 500。这属于典型的"加新表忘了迁老数据"事故。

回填规则：取每个前缀在**今天**已存在的最大序号作为起点。
只处理今天，是因为单号本身按天分段，跨天的序号互不冲突；
昨天的号是 SO-20261016-0005，今天的号必然是 SO-20261017-0001 开头，不打架。

幂等：用 update_or_create，重复执行不会把序号越推越高。
"""

from django.db import migrations


# 前缀 -> (app_label, model_name, 单号字段)
_SOURCES = [
    ("SO", "om", "SalesOrder", "order_no"),
    ("WO", "mes", "WorkOrder", "wo_no"),
    ("MV", "wms", "StockMovement", "movement_no"),
]


def _today_str():
    from django.utils import timezone

    return timezone.localdate().strftime("%Y%m%d")


def forwards(apps, schema_editor):
    from django.utils import timezone

    today = _today_str()
    prefix_today = f"-{today}-"

    for prefix, app_label, model_name, field in _SOURCES:
        model = apps.get_model(app_label, model_name)
        # 只看今天、且尾部能解析成整数的单号，取最大
        best = 0
        for no in model.objects.filter(
                **{f"{field}__contains": prefix_today}
        ).values_list(field, flat=True):
            try:
                best = max(best, int(str(no).rsplit("-", 1)[-1]))
            except (ValueError, IndexError):
                continue
        if best:
            apps.get_model("common", "NoSequence").objects.update_or_create(
                prefix=prefix, day=today, defaults={"seq": best})


def backwards(apps, schema_editor):
    """回填的数据无法与新建数据区分，只清掉今天的三条记录。

    只删今天，是因为回填本来就只写了今天。
    """
    Ns = apps.get_model("common", "NoSequence")
    Ns.objects.filter(day=_today_str(),
                      prefix__in=[s[0] for s in _SOURCES]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("common", "0002_nosequence"),
        ("om", "0001_initial"),
        ("mes", "0001_initial"),
        ("wms", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]