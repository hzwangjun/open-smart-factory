"""运营分析 demo 数据生成器 —— 参数全在 dashboard/ops_demo_config.json，改数不改代码。

用法
----
    python manage.py seed_ops_analytics_demo              # 首次生成（幂等，重跑覆盖）
    python manage.py seed_ops_analytics_demo --reset      # 先清旧 demo 再生成（改配置后用）
    python manage.py seed_ops_analytics_demo --config path/to/other.json

设计要点（为什么这么做）
------------------------
1. **不硬编码在 Python 里**：用户明确要求"设备数量按行业情况、支持后期修改"。
   放 JSON 配置，业务方改数字不用碰代码、不用懂 Python；命令是唯一写入口，
   重跑即全量覆盖，不存在"改了配置但旧数据还在"的半更新态。
2. **设备写真实表 `openplatform.Device`**，用 `DEMO-` 前缀标记：
   后期接真系统时，把前缀换成厂商编码即可，前端/API 一行不用改。
   清 demo 只删 `DEMO-` 前缀，不会碰到真实设备台账。
   **指标快照靠 `origin="seed"` 标记**（见 `common.MetricOrigin`）：
   设备能靠编码前缀区分，靠时间桶写的快照没有可辨认的前缀，
   只能显式落一列来源 —— 否则 `--reset` 只能整表删，会顺手删掉真实采集数据。
3. **快照用固定随机种子**：同样配置重跑得到同样的曲线，演示可复现；
   演示时数字变化是"刷新生效"的证据，不是每次都换一套数让人以为是新数据。
4. **`sample_count=0` 的点刻意保留**：界面要能显示「无数据」而不是「0」——
   这是契约 §6 最容易被忽略、也最容易导致错误运营结论的一条。
"""

import json
import random
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from common.models import (MetricDefinition, MetricOrigin, MetricSnapshot,
                           MetricSource, MetricTier)
from openplatform.models import ConnStatus, Device, ThingModel


DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "ops_demo_config.json"
# ⚠ 前缀不能只用 DEMO-：openplatform 已有 12 台 `DEMO-IOT-*` 数采模拟设备，
#   且被 IotSource.device 外键保护，误删会抛 ProtectedError（实测踩过）。
#   OPSA- = OPerations Analytics，专属前缀，与既有 demo 数据互不干扰。
DEMO_PREFIX = "OPSA-"


class Command(BaseCommand):
    help = "生成运营分析 demo 数据（设备台账 + 指标定义 + 分钟/小时快照）"

    def add_arguments(self, parser):
        parser.add_argument("--config", type=str, default=str(DEFAULT_CONFIG),
                            help=f"配置文件路径（默认 {DEFAULT_CONFIG}）")
        parser.add_argument("--reset", action="store_true",
                            help="先删除旧 demo 数据再生成（改配置后必用）")
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印将生成什么，不写库")

    def handle(self, *args, **opts):
        cfg_path = Path(opts["config"])
        if not cfg_path.exists():
            raise CommandError(f"配置文件不存在：{cfg_path}")
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

        plan = self._plan(cfg)
        self._print_plan(plan, cfg_path)

        if opts["dry_run"]:
            self.stdout.write(self.style.WARNING("dry-run：未写库"))
            return

        with transaction.atomic():
            if opts["reset"]:
                removed = self._reset()
                self.stdout.write(f"清理旧 demo：{removed}")
            created = self._write(cfg, plan)
        self.stdout.write(self.style.SUCCESS(f"生成完成：{created}"))

    # ---------- 只算不写：给干跑与日志用 ----------
    def _plan(self, cfg):
        lines = cfg["lines"]
        types = cfg["equipment_types"]
        shared = cfg["shared_equipment"]
        per_line = sum(t["per_line"] for t in types) * len(lines)
        n_shared = sum(s["count"] for s in shared)
        points = (sum(t["per_line"] * t["points"] for t in types) * len(lines)
                  + sum(s["count"] * s["points"] for s in shared))
        return {
            "lines": len(lines),
            "devices_per_line": sum(t["per_line"] for t in types),
            "line_devices": per_line,
            "shared_devices": n_shared,
            "devices": per_line + n_shared,
            "points": points,
            "metrics": len(cfg["metrics"]),
        }

    def _print_plan(self, plan, cfg_path):
        self.stdout.write(f"配置：{cfg_path}")
        self.stdout.write(
            f"规模：{plan['lines']} 条线 × {plan['devices_per_line']} 台 = "
            f"{plan['line_devices']} 台 + 公用 {plan['shared_devices']} 台 = "
            f"**{plan['devices']} 台设备 / {plan['points']} 个采集点**")
        self.stdout.write(f"指标：{plan['metrics']} 个定义（三档快照按配置步长生成）")

    def _reset(self):
        """只删 demo 痕迹：设备/物模型认前缀，快照认 `origin="seed"`。

        ## 为什么快照不再整表删（2026-11-18 修）
        原来这里是 `MetricSnapshot.objects.all().delete()`，而**同一个函数往上 6 行**
        删设备/物模型时已经用了 `filter(code__startswith="OPSA-")` 保护 ——
        两种做法并存说明那是疏漏，不是设计。后果：谁在有真实采集数据的库上跑一次
        `--reset`，就会把**全部真实快照**一起清掉，且不报错、日志只写"清理旧 demo"。
        现在改成按 `origin="seed"` 删：判据落在数据上，不再依赖"跑命令的人记得"。

        ## 为什么 MetricDefinition 一行都不删
        指标定义**没有**来源列，且它的 `code`（`oee` / `line.output` / `device.utilization`）
        是业务通用名 —— 种子写的那条和真实接入写的那条**同名同码，物理上无法区分**。
        这种情况下"删全部"会误删真实定义；而 `MetricSnapshot.metric` 是
        `on_delete=CASCADE`，删定义会**连带删掉刚才特意保护下来的真实快照**
        （保护等于白做）。所以这里选择**一条都不删**：`_write()` 用
        `update_or_create(code=...)` 覆盖，重跑是幂等的，不需要删。
        代价：配置里删掉的指标，它的旧定义会留在库里（`is_active` 仍是 True）。
        这是"宁可留脏数据，不可丢事实"的取舍，记在这里避免下一个人重新踩一遍。
        """
        # ⚠ IotSource.device / thing_model 都是 PROTECT：设备或物模型被来源引用时
        #   直接删会抛 ProtectedError（实测）。这里只删"没被引用"的物模型，
        #   被引用的留着（来源配置由 seed_integration_links 管）。
        n_dev = Device.objects.filter(code__startswith=DEMO_PREFIX).delete()[0]
        from openplatform.connection_models import IotSource
        used_tm = set(IotSource.objects.exclude(thing_model=None)
                      .values_list("thing_model__code", flat=True))
        n_tm = ThingModel.objects.filter(
            code__startswith=DEMO_PREFIX).exclude(code__in=used_tm).delete()[0]
        # 只删本命令自己写的行（见上面"为什么"）：origin 是 0018 迁移加的数据血缘列
        n_snap = MetricSnapshot.objects.filter(origin=MetricOrigin.SEED).delete()[0]
        return (f"设备 {n_dev} / 物模型 {n_tm} / 快照 {n_snap} / 定义 0（不删，见注释）")

    def _write(self, cfg, plan):
        now = timezone.now().replace(second=0, microsecond=0)
        rng = random.Random(cfg["generation"].get("seed", 20261117))

        # ---------- 1. 物模型 + 设备台账 ----------
        models_by_type = {}
        devices = []          # (scope_key, code, name, type) 供后面生成机台级快照
        for t in cfg["equipment_types"] + cfg["shared_equipment"]:
            code = f"{DEMO_PREFIX}TM-{t['type']}"
            tm, _ = ThingModel.objects.update_or_create(
                code=code,
                defaults={"name": f"{t['name']}物模型（demo）",
                          "category": t["category"],
                          "description": f"demo 物模型；采集点 {t['points']} 个",
                          "is_active": True})
            models_by_type[t["type"]] = tm

        dev_objs = []
        for line in cfg["lines"]:
            for t in cfg["equipment_types"]:
                for i in range(1, t["per_line"] + 1):
                    code = f"{DEMO_PREFIX}{t['type']}-{line['code']}-{i:02d}"
                    dev_objs.append(Device(
                        code=code, name=f"{line['name']} {t['name']} {i:02d}",
                        thing_model=models_by_type[t["type"]],
                        scope_workshop=line["workshop"],
                        status=ConnStatus.ONLINE if rng.random() > 0.08 else ConnStatus.OFFLINE,
                        last_seen_at=now - timedelta(seconds=rng.randint(0, 30)),
                        address=f"DEMO:{line['code']}:{i}", is_active=True))
                    devices.append((code, code, t["name"], t["type"]))

        for s in cfg["shared_equipment"]:
            for i in range(1, s["count"] + 1):
                code = f"{DEMO_PREFIX}{s['type']}-{i:02d}"
                dev_objs.append(Device(
                    code=code, name=f"{s['name']} {i:02d}",
                    thing_model=models_by_type[s["type"]],
                    scope_workshop=s.get("workshop", ""),
                    status=ConnStatus.ONLINE if rng.random() > 0.05 else ConnStatus.OFFLINE,
                    last_seen_at=now - timedelta(seconds=rng.randint(0, 30)),
                    address=f"DEMO:SHARED:{i}", is_active=True))
                devices.append((code, code, s["name"], s["type"]))

        # code 唯一 → 重跑时先删旧 demo 再建（--reset 已删；未 reset 时靠 code 覆盖）
        existing = set(Device.objects.filter(
            code__in=[d.code for d in dev_objs]).values_list("code", flat=True))
        if existing:
            Device.objects.filter(code__in=existing).delete()
        Device.objects.bulk_create(dev_objs, batch_size=200)

        # ---------- 2. 指标定义 ----------
        defs = {}
        for m in cfg["metrics"]:
            obj, _ = MetricDefinition.objects.update_or_create(
                code=m["code"],
                defaults={
                    "name": m["name"],
                    "source_system": m["source"],
                    "formula": m["formula"],
                    "unit": m["unit"],
                    "tier": m["tier"],
                    "refresh_sec": m["refresh_sec"],
                    "owner": m["owner"],
                    "description": m["description"],
                    "is_active": True,
                })
            defs[m["code"]] = obj

        # ---------- 3. 三档快照 ----------
        # L3 全厂：1 小时一桶；L2 产线：5 分钟一桶；L1 机台：1 分钟一桶。
        # 为什么步长不同：不是"随便设的"，是 §5 的三档观众距离决定的 ——
        # 厂长 8 m 看趋势不需要分钟粒度，工程师 0.5 m 排故障必须看到分钟。
        g = cfg["generation"]
        missing = float(g.get("missing_ratio", 0.04))
        snaps = []
        line_codes = [x["code"] for x in cfg["lines"]]
        for m in cfg["metrics"]:
            tier = m["tier"]
            if tier == "L3":
                scopes, hours, step = ["ALL"], g["l3_hours"], g["l3_step_min"]
            elif tier == "L2":
                # 产线级是 L2 的主口径。
                # ⚠ 但 `device.utilization` 还要支持"点机台下钻"——API 按 OPSA-*
                #   机台 scope 查它。上一版只生成 LINE-* scope，结果 36 台机台卡
                #   全是「—」（不是缺数，是 scope 口径对不上）。这里显式声明
                #   哪些 L2 指标需要机台级快照，用配置控制、不写死在分支里。
                scopes = list(line_codes)
                for extra in m.get("machine_scopes", []):
                    if extra == "devices":
                        scopes += [d[0] for d in devices]
                hours, step = g["l2_hours"], g["l2_step_min"]
            else:
                # L1 只给前 12 台设备建档：够演示下钻，避免分钟桶行数爆炸
                scopes = [d[0] for d in devices[:12]]
                hours, step = g["l1_hours"], g["l1_step_min"]

            n = max(1, int(hours * 60 / step))
            base, spread = float(m["base"]), float(m["spread"])
            for scope in scopes:
                # 每条线/每台机给一个固定偏移，让曲线不重叠（否则像复制粘贴）
                offset = (hash(scope) % 1000) / 1000.0 * spread
                for k in range(n):
                    bucket = now - timedelta(minutes=step * (n - 1 - k))
                    # 缓慢正弦 + 小抖动：比纯随机数更像真实产线节拍
                    wave = spread * 0.3 * __import__("math").sin(
                        k / max(1, n) * 6.28 + offset)
                    value = round(base + offset * 0.3 + wave
                                  + rng.uniform(-spread * 0.15, spread * 0.15), 3)
                    is_missing = rng.random() < missing
                    snaps.append(MetricSnapshot(
                        metric=defs[m["code"]], bucket_at=bucket, scope_key=scope,
                        value=None if is_missing else Decimal(str(max(0, value))),
                        sample_count=0 if is_missing else rng.randint(60, 600),
                        completeness=Decimal("0") if is_missing else Decimal("1"),
                        # 数据血缘：本命令写的行必须自报 seed，否则 --reset 分不清
                        # "演示数"和"真实采集数"，只能整表删（就是 0018 修的缺陷）。
                        origin=MetricOrigin.SEED))

        # 快照表联唯一约束 (metric,bucket,scope)；--reset 已清，未 reset 重跑要去重。
        # ⚠ 只删 seed 行：真实采集行（origin=collect）即使撞了同一个 (metric,bucket,scope)
        #   也不许在这里被删 —— 那等于把"重跑演示"变成"删真实数据"的第二个入口。
        MetricSnapshot.objects.filter(origin=MetricOrigin.SEED).delete()
        MetricSnapshot.objects.bulk_create(snaps, batch_size=500)

        return (f"设备 {len(dev_objs)} / 定义 {len(defs)} / 快照 {len(snaps)}；"
                f"最新桶 {now:%Y-%m-%d %H:%M}")
