"""按行业点表配置生成设备采集点数据 —— 参数全在 dashboard/iot_point_table.json。

用法
----
    python manage.py seed_iot_point_table --dry-run     # 先看规模，不写库
    python manage.py seed_iot_point_table               # 生成（幂等）
    python manage.py seed_iot_point_table --reset       # 清旧 demo 点再生成

## 为什么不硬编码点表在 Python 里
用户要求"点表搜索行业数据，自己建，支持后期修改"。行业点位的名称/量程/单位
是会随设备型号变的，放 JSON 里业务方能直接改；命令是唯一写入口，重跑即覆盖。

## 写进哪些表（不新建任何表）
  · `openplatform.DataPoint`        每台设备每个标识的最新值（unique=device+identifier）
  · `TelemetryMessage` + `Sample`   历史采样（12 桶 × 60s），供曲线/排障用
  · `ThingModel` 只做模板分类，不加属性表（现有物模型就是这么设计的）

## 为什么不写控制指令
命令只写采集数据点，不调用任何下发接口。分析/演示系统反向下发控制
会让一次错误归因直接停线（契约 §3.1 只读边界）。

## 与既有 demo 的关系
设备实例仍用 OPSA- 前缀（`seed_ops_analytics_demo` 生成的 62 台），
本命令只给这些设备补点表数据，不重复建设备。
"""

import json
import random
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from openplatform.models import DataPoint, Device
from openplatform.runtime_models import TelemetryMessage, TelemetrySample
from openplatform.services import record_datapoint


# __file__ = <root>/dashboard/management/commands/seed_...py
DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "iot_point_table.json"
PREFIX = "OPSA-"


class Command(BaseCommand):
    help = "按行业点表配置生成设备采集点（DataPoint 最新值 + 历史采样）"

    def add_arguments(self, parser):
        parser.add_argument("--config", type=str, default=str(DEFAULT_CONFIG))
        parser.add_argument("--reset", action="store_true",
                            help="先删本命令生成的旧点表数据（不动设备台账）")
        parser.add_argument("--dry-run", action="store_true", help="只打印规模，不写库")

    def handle(self, *args, **opts):
        path = Path(opts["config"])
        if not path.exists():
            raise CommandError(f"点表配置不存在：{path}")
        cfg = json.loads(path.read_text(encoding="utf-8"))

        types = dict(cfg["equipment_types"])
        types.update(cfg["shared_equipment"])
        total_points = sum(len(t["points"]) for t in types.values())
        devices = list(Device.objects.filter(code__startswith=PREFIX))
        self.stdout.write(f"点表：{len(types)} 类设备 / {total_points} 个点位定义")
        self.stdout.write(f"目标设备：{len(devices)} 台（OPSA- 前缀）")
        if opts["dry_run"]:
            self.stdout.write("dry-run：未写库")
            return
        if not devices:
            raise CommandError("没有 OPSA- 设备。先跑 seed_ops_analytics_demo --reset")

        with transaction.atomic():
            if opts["reset"]:
                n = DataPoint.objects.filter(device__code__startswith=PREFIX).delete()[0]
                # 历史采样挂在消息上，消息按设备关联；只删 OPSA- 设备的消息
                m = TelemetryMessage.objects.filter(device__code__startswith=PREFIX).delete()[0]
                self.stdout.write(f"清理旧点表：DataPoint {n} / 消息 {m}")
            stats = self._write(cfg, types, devices)

        self.stdout.write(self.style.SUCCESS(
            f"完成：DataPoint {stats['points']} 行 / 消息 {stats['msgs']} / "
            f"采样 {stats['samples']} 行；点表来源：{cfg['source_note']}"))

    def _write(self, cfg, types, devices):
        g = cfg["generation"]
        rng = random.Random(g.get("seed", 20261118))
        now = timezone.now().replace(second=0, microsecond=0)
        missing = float(g.get("missing_ratio", 0.02))
        stats = {"points": 0, "msgs": 0, "samples": 0}

        for dev in devices:
            # 设备 code 形如 OPSA-PAPER_BAG-LINE-01-01 → 取第二段为型号
            parts = dev.code.split("-")
            etype = parts[1] if len(parts) > 1 else ""
            tmpl = types.get(etype)
            if not tmpl:
                continue

            # 每次上报一条消息，包含该设备全部点位的一个采样
            for k in range(int(g.get("history_buckets", 12))):
                at = now - timedelta(seconds=int(g.get("history_step_sec", 60))
                                     * (int(g["history_buckets"]) - 1 - k))
                samples = []
                for p in tmpl["points"]:
                    ident = p["identifier"]
                    value = self._fake_value(p, rng)
                    # 最新值表只在第一轮写：DataPoint 存"当前值"，同一点位
                    # 12 轮写 12 次没意义（unique 约束下后面是覆盖）。
                    if k == 0:
                        obj = record_datapoint(dev, ident, value, when=at)
                        # record_datapoint 只在传 prop 时才解析 num_value；
                        # 点表是 JSON 配置、没有 ThingModel 属性对象，所以这里自己填。
                        # 不填的话数值点 num_value 全是 None，排序/阈值判断全失效。
                        obj.num_value = (float(value) if _is_number(value) else None)
                        obj.save(update_fields=["num_value"])
                        stats["points"] += 1
                    # 缺数点：value 留空 + num_value=None，界面据此显示「无数据」
                    is_missing = rng.random() < missing
                    samples.append(TelemetrySample(
                        message=None, identifier=ident,
                        value="" if is_missing else str(value),
                        num_value=None if is_missing else (
                            float(value) if _is_number(value) else None)))
                msg = TelemetryMessage.objects.create(
                    device=dev,
                    message_id=f"demo-{dev.code}-{at.strftime('%Y%m%d%H%M%S')}",
                    collected_at=at, payload_hash=f"demo-{dev.code}-{k}")
                for s in samples:
                    s.message = msg
                TelemetrySample.objects.bulk_create(samples, batch_size=200)
                stats["msgs"] += 1
                stats["samples"] += len(samples)
        return stats

    def _fake_value(self, point, rng):
        """按点表 range 生成 demo 值；枚举点取枚举文字，字符串点取模拟码。"""
        dtype = point.get("data_type", "float")
        rng_range = point.get("range") or []
        enums = point.get("enums") or []
        if dtype == "string":
            return rng.choice(["", "E001", "E012", "E104"])
        if enums:
            # 多数时候正常（第一个），小概率取其它，让界面有状态变化
            return rng.choice(enums) if rng.random() < 0.2 else enums[0]
        if len(rng_range) == 2:
            lo, hi = float(rng_range[0]), float(rng_range[1])
            v = rng.uniform(lo, hi)
            return int(round(v)) if dtype == "int" else round(v, 2)
        return "0"


def _is_number(v):
    try:
        float(str(v))
        return True
    except (TypeError, ValueError):
        return False
