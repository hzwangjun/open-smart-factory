# 回标：把被 0018 的 `default="collect"` 误标成"真实采集"的演示快照改回 `seed`。
#
# ## 为什么需要这一步（2026-11-19）
# 0018 加了 `origin` 列，`default="collect"`。当时理由是"存量行分不清来源，按真实
# 对待更安全"—— 这条对**存量行**成立，但 0018 把同一个值同时当成了**字段 default**，
# 于是种子的每一次写入只要漏写 `origin=`，就被兜底成"真实采集"。
# 结果：34,416 条演示快照全部自称真实采集，`data_mode` 报 live、质量告警照响、
# 率值照算，而且**没有任何报错**。默认值已改为 `unknown`（0019），这一步负责
# 把已经被冤枉成 collect 的存量行改回来 —— 只改默认值不动存量，等于只堵住新数据。
#
# ## 判据：为什么认 scope_key，且必须带 `OPSA-`
# 快照没有可辨认的业务前缀（那是设备/物模型的判据），可用的确定性证据只有
# scope_key 的取值集合。种子命令 `seed_ops_analytics_demo` 只会写三种 scope：
#   · L3 全厂桶：`ALL`
#   · L2 产线桶：`LINE-01` … `LINE-04`
#   · L2/L1 机台桶：设备编码，即 `DEMO_PREFIX + ...`，而 `DEMO_PREFIX = "OPSA-"`
# 实测本库 67 个 distinct scope_key = ALL + LINE-01..04 + 62 个 `OPSA-*`。
#
# ⚠ 判据里**必须**含 `OPSA-`：若只认 `^(ALL|LINE-\d+)$`，则 25,056 行机台级演示数据
#   不匹配，"有任一不匹配就跳过"直接触发 → 整个回标静默不生效，34,416 行继续
#   自称 live。这正是本次要修的那种失败方式（做得像成功）。`OPSA-` 不是为这次
#   补的补丁，它就是种子命令自己声明的专属前缀（见 seed_ops_analytics_demo.py
#   的 DEMO_PREFIX），认它等于认种子命令的写入口径。
#
# ## 失败方向：宁可不动，不可错标
# 只要出现**一个**不符合演示特征的 scope_key，就整批跳过并打印警告。
# 因为"错标成 seed"会让真实快照在 `--reset` 时被删掉（丢事实），
# 而"漏标成 seed"只是多留一堆脏数据（可见、可修）。两者代价不对称，所以选保守方向。

import re

from django.conf import settings
from django.db import migrations

# 种子命令写入口径的完整枚举：全厂 / 产线 / 机台（OPSA- 前缀）
DEMO_SCOPE_RE = re.compile(r"^(ALL|LINE-\d+|OPSA-[A-Z0-9_-]+)$")

SEED = "seed"
COLLECT = "collect"


def _warn(msg):
    print(f"[0020] ⚠ {msg}")


def backfill(apps, schema_editor):
    MetricSnapshot = apps.get_model("common", "MetricSnapshot")

    total = MetricSnapshot.objects.count()
    if not total:
        print("[0020] 库中无快照记录，回标无需执行")
        return

    # ① 配置了真实数据起始时间 → 说明这个库有真实采集，不做任何猜测
    real_since = getattr(settings, "REAL_DATA_SINCE", None)
    if real_since:
        _warn(f"REAL_DATA_SINCE={real_since!r} 已配置，视为存在真实数据，"
              f"跳过回标（{total} 条快照保持原样，需人工核对来源）")
        return

    # ② 只判断"准备改标"的那些行；已经标成 seed/manual/acceptance 的不动
    candidates = MetricSnapshot.objects.filter(origin=COLLECT)
    n_candidates = candidates.count()
    if not n_candidates:
        print(f"[0020] 无 origin={COLLECT} 的快照（共 {total} 条），无需回标")
        return

    scope_keys = sorted(candidates.values_list("scope_key", flat=True).distinct())
    outliers = [k for k in scope_keys if not DEMO_SCOPE_RE.match(k)]
    if outliers:
        # ③ 有任一不匹配 → 整批跳过，绝不猜
        sample = ", ".join(repr(k) for k in outliers[:10])
        more = "" if len(outliers) <= 10 else f" …共 {len(outliers)} 个"
        _warn(f"发现 {len(outliers)} 个非演示 scope_key（{sample}{more}），"
              f"说明库中存在非演示数据。跳过回标：{n_candidates} 条 origin={COLLECT} "
              f"保持原样，需人工判断来源")
        return

    n = candidates.update(origin=SEED)
    print(f"[0020] 回标 {n} 条快照 origin={COLLECT} -> {SEED}")


def unbackfill(apps, schema_editor):
    """反向：把回标成 seed 的行改回 collect，回到 0019 之后的状态。

    只做 seed→collect（不删行），因为 0018 时的状态就是"全库 collect"。
    范围同样限定演示特征，避免把**种子命令正常写入的**非演示行（如有）一起改掉。
    """
    MetricSnapshot = apps.get_model("common", "MetricSnapshot")
    qs = MetricSnapshot.objects.filter(origin=SEED)
    n = (qs.filter(scope_key="ALL").update(origin=COLLECT)
         + qs.filter(scope_key__regex=r"^LINE-[0-9]+$").update(origin=COLLECT)
         + qs.filter(scope_key__regex=r"^OPSA-[A-Z0-9_-]+$").update(origin=COLLECT))
    print(f"[0020] 反向回滚 {n} 条快照 origin={SEED} -> {COLLECT}")


class Migration(migrations.Migration):

    dependencies = [
        ("common", "0019_alter_metricsnapshot_origin"),
    ]

    operations = [
        migrations.RunPython(backfill, unbackfill),
    ]
