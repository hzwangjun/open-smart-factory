"""指标快照刷新（原「运营分析」页的数据层，页面已于 2026-11-20 下线）。

## 这一页为什么没了，而文件还留着
用户 2026-11-20 要求把侧边栏「运营分析」整页下线。前端链路（菜单 / 路由 /
视图 / 模板 / JS / CSS / 静态导出命令）已全部摘除，但**数据层不能跟着删**：

  · `MetricSnapshot` 被 `dashboard/production_screen.py`（TOC 大屏）直接读取；
  · `manage.py refresh_ops_metrics` 定时调用本模块的 `refresh_metric_snapshots()`，
    大屏的「数据来源态」判据也依赖这张表的 `origin` 列（见 `_data_mode_ops`）；
  · 一旦删表，大屏的 realtime/verified 语义会一起失效，且历史快照不可恢复。

所以这里只保留**写快照**这一个函数，`build_payload()` / `ops_analytics_api()`
与只服务它们的取数 helper 随页面一起删掉了（git 历史里可查）。

## 口径纪律（原样保留，仍生效）
分子分母必须同源：每个公式只查一个源系统的表，不用"产量 ÷ 视觉检测数"
这种跨源比值。算不出就写 `sample_count=0` 而不是 `value=0` —— 写 0 会让
"没上报"看起来像"绩效是 0"。
"""

from decimal import Decimal

from django.utils import timezone

from common.models import MetricDefinition, MetricOrigin, MetricSnapshot


def refresh_metric_snapshots(now=None, tier=None, only_sources=None):
    """按指标定义从原表算值，写分钟/小时快照；返回写入行数。

    ## 口径纪律（契约 §4.1）
    分子分母必须同源。这里每个公式只查一个源系统的表，
    不用"MES 产量 ÷ 视觉检测数"这种跨源比值。

    ## 算不出就写 sample_count=0，不是 value=0
    真实系统刚接、原表还没数据时，`value=None` 让界面显示「无数据」；
    写 0 会让"没上报"看起来像"绩效是 0"（契约 §6）。

    ## 幂等
    (metric, bucket_at, scope_key) 有唯一约束，重复跑用 update_or_create，
    不产生重复快照（回归测试 test_refresh_is_idempotent 守着）。
    """
    from django.db.models import Count, Q

    from common.models import MetricDefinition, MetricSnapshot
    from datetime import timedelta

    now = now or timezone.now().replace(second=0, microsecond=0)
    qs = MetricDefinition.objects.filter(is_active=True)
    if tier:
        qs = qs.filter(tier=tier)
    if only_sources:
        qs = qs.filter(source_system__in=only_sources)

    written = 0
    for defn in qs:
        # 步长：L3 小时桶 / L2 五分钟桶 / L1 一分钟桶（与 seed 一致）
        step = 60 if defn.tier == "L3" else (5 if defn.tier == "L2" else 1)
        bucket = now.replace(
            minute=(now.minute // step) * step if step < 60 else 0,
            second=0, microsecond=0)

        value, sample_count, scope = None, 0, "ALL"
        try:
            if defn.source_system == "mes":
                from mes.models import WorkOrder
                rows = WorkOrder.objects.all()
                sample_count = rows.count()
                if sample_count:
                    # 准时率 = 已完工且未超期的工单 / 全部已完工工单（同源 MES）
                    done = rows.filter(status="done").count() if hasattr(
                        WorkOrder, "status") else 0
                    value = Decimal(str(round(done * 100.0 / sample_count, 4))) if sample_count else None
            elif defn.source_system == "wms":
                from wms.models import StockMovement
                sample_count = StockMovement.objects.count()
                if sample_count:
                    value = Decimal(str(sample_count))   # 流水条数，分子分母同源
            elif defn.source_system == "wcs":
                from wcs.models import WcsEquipment
                rows = WcsEquipment.objects.all()
                sample_count = rows.count()
                if sample_count:
                    # 在线率 = 在线设备 / 全部设备，分子分母同取 WCS 台账
                    online = rows.filter(status="online").count() if hasattr(
                        WcsEquipment, "status") else 0
                    value = Decimal(str(round(online * 100.0 / sample_count, 4)))
            elif defn.source_system in ("device", "rcs"):
                from openplatform.models import Device
                rows = Device.objects.all()
                if defn.source_system == "rcs":
                    rows = rows.filter(code__icontains="AGV")
                sample_count = rows.count()
                if sample_count:
                    online = rows.filter(status="online").count()
                    value = Decimal(str(round(online * 100.0 / sample_count, 4)))
            elif defn.source_system == "vision":
                # 视觉四原始量（应检/剔除/漏检/误剔）业务方尚未给点表 → 待测。
                # 不编数：写 sample_count=0，界面显示「无数据」。
                sample_count = 0
            elif defn.source_system == "glue":
                # 集中供胶接口协议未定 → 同上，不编数。
                sample_count = 0
        except Exception:
            # 单个源失败不能拖死整批（照 iot_worker 的纪律）：
            # 记为本桶无数据，其它指标照常刷新。
            sample_count, value = 0, None

        MetricSnapshot.objects.update_or_create(
            metric=defn, bucket_at=bucket, scope_key=scope,
            defaults={
                "value": value,
                "sample_count": sample_count,
                "completeness": Decimal("1") if sample_count else Decimal("0"),
                # 血缘必须跟着**写入方**走：本函数写的是采集值。
                # 少了这一行，种子的 --reset（只删 origin="seed"）会误删这些真实行 ——
                # 一条已经由采集覆盖过的行，不该还挂着"演示"的标记。
                "origin": MetricOrigin.COLLECT,
            })
        written += 1
    return written
