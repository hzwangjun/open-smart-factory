"""把演示库做成「四档质量位齐全」的样子（2026-10-26，质量位验收用）。

## 为什么需要这个命令

质量位有四档 `GOOD / STALE / BAD / UNCERTAIN`，但演示库原来的状态是
**12 台设备全是 BAD**（3 个网关心跳都在 7 天前停了）。全红只能验证一档：
前端的「延迟 12s」「未知」两种渲染根本没有任何数据能让它出现，
验收时就只能靠脑补 —— 那等于没验。

## 场景（按网关分组，一个网关一种状态）

| 网关 | 心跳 | 其下设备的数据时间 | 预期质量位 |
|---|---|---|---|
| `GW-MB-01` 制袋 Modbus | 现在 - 30 秒（在线） | 现在 - 5 秒 | **GOOD**（6 台） |
| `GW-HTTP-01` 能源直连 | 现在 - 30 秒（在线） | 现在 - 40 分钟 | **STALE**（3 台） |
| `GW-EDGE-01` 淋膜边缘 | **不动**（7 天前） | 不动 | **BAD**（2 台，级联） |
| `GW-HTTP-01` 下的 `DEV-PM-04` | — | 清空所有数据点 | **UNCERTAIN**（1 台） |

## 口径说明（别把演示数据当成真实采集）

- 数据点是**平移** `collected_at`，不改 `value` —— 数字还是原来那些数，
  变的只是"什么时候采的"。数值是假造的会让后面调试报工/能耗的人踩坑。
- 心跳只改 `last_seen_at`，不改 `status`：`status` 归 `status_bridge` 维护，
  这里改了会掩盖"状态字段会骗人"这个真实现象 —— 而那个现象正是质量位存在的理由。
- 幂等：每次都从"现在"重新算目标时间，所以反复跑会一直保持新鲜。

## 用法

    python manage.py seed_quality_demo --dry-run    # 只看会怎么改
    python manage.py seed_quality_demo              # 真改
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Max
from django.utils import timezone

from openplatform.models import DataPoint, Device, Gateway

#: (网关编码, 心跳回溯秒数, 数据回溯秒数) —— 数据为 None 表示不动这个网关
SCENARIO = [
    ("GW-MB-01", 30, 5),              # 心跳在线 + 数据新鲜 → GOOD
    ("GW-HTTP-01", 30, 40 * 60),      # 心跳在线 + 数据 40 分钟前 → STALE
    # GW-EDGE-01 故意不列：心跳停在 7 天前 → 其下设备全部 BAD（级联）
]

#: 清空数据点的设备 → UNCERTAIN（"从没采到过"和"采过但过期"是两回事）
CLEAR_DEVICES = ["DEV-PM-04"]


class Command(BaseCommand):
    help = "把演示库做成四档质量位齐全（GOOD / STALE / BAD / UNCERTAIN）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印将要做什么，不写库")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        now = timezone.now()
        tag = "[dry] " if dry else ""

        for gw_code, hb_ago, data_ago in SCENARIO:
            gw = Gateway.objects.filter(code=gw_code).first()
            if gw is None:
                self.stdout.write(f"· 网关 {gw_code} 不存在，跳过")
                continue

            beat = now - timedelta(seconds=hb_ago)
            if dry:
                self.stdout.write(f"{tag}{gw_code}: 心跳 → 现在 -{hb_ago}s")
            else:
                gw.last_seen_at = beat
                gw.save(update_fields=["last_seen_at"])

            target = now - timedelta(seconds=data_ago)
            devices = list(Device.objects.filter(gateway=gw))
            for d in devices:
                self._shift(d, target, dry, tag)
            self.stdout.write(
                f"{tag}{gw_code}: 心跳 -{hb_ago}s · {len(devices)} 台设备数据 "
                f"-{data_ago}s → 预期 "
                f"{'GOOD' if data_ago < 120 else 'STALE'}")

        for code in CLEAR_DEVICES:
            d = Device.objects.filter(code=code).first()
            if d is None:
                self.stdout.write(f"· 设备 {code} 不存在，跳过")
                continue
            n = d.datapoints.count()
            if dry:
                self.stdout.write(f"{tag}{code}: 将清空 {n} 个数据点（→ UNCERTAIN）")
                continue
            DataPoint.objects.filter(device=d).delete()
            self.stdout.write(f"{code}: 清空 {n} 个数据点 → 预期 UNCERTAIN")

        if not dry:
            self.stdout.write(self.style.SUCCESS(self._verify()))
            # 一定要说清"多久之后会变"：演示库里没有配采集源（IotSource 表是空的），
            # 所以 TTL 走兜底 120 秒、网关宽限走 240 秒。GOOD 4 分钟后就会翻成
            # STALE/BAD —— 这是质量位的定义，不是 bug，但不说清楚就会被当成 bug。
            hold = now + timedelta(seconds=240)
            self.stdout.write(
                "⚠ 没有配采集源 → TTL 走兜底 120 秒、网关宽限 240 秒。"
                f"GOOD 大约保活到 {timezone.localtime(hold).strftime('%H:%M:%S')}"
                "（之后自动转 STALE / BAD，这是质量位的正常行为）。演示前重跑本命令即可。")

    def _shift(self, device, target_newest, dry, tag):
        """把一台设备的数据点整体平移到「最新一条 = target_newest」。

        平移而不是重写：**保持点与点之间的间隔**。原来 6 个点是一分钟一个的
        历史序列，直接全部改成同一时刻，曲线就变成一条竖线了。

        顺手把 `Device.status` 置为 online：**一条 5 秒前刚上报的数据，
        和"设备离线"是不可能同时成立的**。改之前 demo 库里 `DEV-TC-04`
        就是 `status=offline` 而数据被刷成 5 秒前 —— 页面上一行同时写着
        「离线」和「可信」，比不修更让人怀疑。这条改的是**自洽性**，
        不是"用 status 冒充质量位"：质量位仍由 quality.py 现算。
        """
        from openplatform.models import ConnStatus

        newest = device.datapoints.aggregate(m=Max("collected_at"))["m"]
        if newest is None:
            return
        delta = target_newest - newest
        if dry:
            return
        for dp in device.datapoints.all():
            dp.collected_at = dp.collected_at + delta
            dp.save(update_fields=["collected_at"])
        if device.status != ConnStatus.ONLINE:
            was = device.status
            device.status = ConnStatus.ONLINE
            device.last_seen_at = target_newest
            device.save(update_fields=["status", "last_seen_at"])
            # 先存旧值再改：改完再打印会把 "online → online" 打出来，等于没说
            self.stdout.write(f"  · {device.code}: status {was} → online"
                              "（数据刚更新过，不可能同时离线）")

    def _verify(self):
        """改完**自己算一遍**，把四档分布打出来 —— 别让人去页面上一台台数。"""
        from collections import Counter

        from openplatform import quality as iot_quality

        qs = Device.objects.select_related("gateway").annotate(
            last_collected=Max("datapoints__collected_at"))
        rows, dist = [], Counter()
        for d in qs.order_by("code"):
            r = iot_quality.quality_of(d, last_at=d.last_collected)
            dist[r["quality"]] += 1
            rows.append(f"  {d.code:12s} {d.gateway.code if d.gateway else '-':12s} "
                        f"{r['quality']:9s} {r['reason'][:44]}")
        return ("四档分布：" + " · ".join(f"{k} {v}" for k, v in sorted(dist.items()))
                + "\n" + "\n".join(rows))
