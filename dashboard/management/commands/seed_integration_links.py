"""补全七源数据链路配置 —— 让开放平台两个页签都能看到实际对接信息。

用法
----
    python manage.py seed_integration_links --dry-run
    python manage.py seed_integration_links
    python manage.py seed_integration_links --reset

## 为什么需要这个命令（2026-11-18 用户反馈）
用户打开「开放平台」看不到对接信息。实测原因是**数据本身缺**，不是页面坏：
  · 北向只有 3 条，其中 2 条 `business_direction=south`，唯一的 north（ERP-D）
    还是 0 接口、无 base_url —— 前端默认停在南向页签，看起来就是空的；
  · 12 条 `IotSource` 全部 `device=0`，188 台设备也没挂来源 ——
    "系统接口"页签有来源行、但看不到它管哪些设备。
（命中数：NorthboundSystem 3 / NorthboundApi 5 / FieldMapping 15 / IotSource 12）

## 配什么
**北向系统**（我们与上下游系统的 API 契约，系统 → 接口 → 字段映射）：
  · MES 制造执行系统（上游）：收工单、回报工
  · ERP 系统（ERP-D）-D ERP（上游）：销售订单、物料主数据、库存同步
  · WMS 仓储管理（下游）：完工入库、库存查询、调度回执
  · WCS 仓储控制（下游）：任务下发、任务回执
  · RCS 机器人调度（下游）：AGV 任务、状态回执、电量
**南向来源**（设备/视觉/供胶的采集入口）：
  · 视觉检测、集中供胶：各建一条 IotSource 并关联 OPSA- 设备

## 方向不能猜（models.ApiDirection 的注释）
  OUT = 我们调对方（出向）；IN = 对方调我们（入向）。
同一个接口在两种方向上字段映射是**反的**，所以每条都显式写。

## 只读边界
本命令只写配置（系统/接口/映射/来源），不写任何业务单据，
也不下发控制指令。配置里的 `enabled=False` 是刻意的：
演示环境不真的去调对方接口，避免误发请求。
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from openplatform.connection_models import IotSource
from openplatform.models import (AuthType, Device, FieldMapping, NorthboundApi,
                                 NorthboundSystem, ThingModel)

DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "integration_links.json"
PREFIX = "OPSA-"          # 本命令建的配置统一前缀，便于 --reset 精确清理


class Command(BaseCommand):
    help = "补全七源北向接口与南向来源配置（系统/接口/字段映射/来源）"

    def add_arguments(self, parser):
        parser.add_argument("--config", default=str(DEFAULT_CONFIG))
        parser.add_argument("--reset", action="store_true",
                            help="先删本命令建的配置（OPSA- 前缀），不动既有 TMS/WMS")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        cfg = json.loads(Path(opts["config"]).read_text(encoding="utf-8"))
        systems = cfg["systems"]
        sources = cfg.get("sources", [])
        n_api = sum(len(s["apis"]) for s in systems)
        n_map = sum(len(a.get("mappings", []))
                    for s in systems for a in s["apis"])
        self.stdout.write(f"北向：{len(systems)} 系统 / {n_api} 接口 / {n_map} 条字段映射")
        self.stdout.write(f"南向：{len(sources)} 个采集来源")
        if opts["dry_run"]:
            self.stdout.write("dry-run：未写库")
            return

        with transaction.atomic():
            if opts["reset"]:
                self.stdout.write("清理：" + self._reset())
            stats = self._write(systems, sources)
        self.stdout.write(self.style.SUCCESS(
            f"完成：系统 {stats['sys']} / 接口 {stats['api']} / 映射 {stats['map']} / "
            f"来源 {stats['src']}（关联设备 {stats['dev']} 台）"))

    def _reset(self):
        """只删本命令创建的 OPSA- 配置；TMS/WMS 等既有数据不动。

        IotSource.device / system 是 PROTECT 外键：先删来源再删系统，
        否则删系统会被来源挡住（ProtectedError，实测会直接报错回滚）。
        """
        # ⚠ Device.external_source 是 PROTECT：设备还挂着来源时直接删来源会抛
        #   ProtectedError（实测）。先把这些设备的来源解绑，再删。
        Device.objects.filter(external_source__code__startswith=PREFIX).update(
            external_source=None, external_id="")
        src = IotSource.objects.filter(code__startswith=PREFIX).delete()[0]
        api = NorthboundApi.objects.filter(code__startswith=PREFIX).delete()[0]
        sys_ = NorthboundSystem.objects.filter(code__startswith=PREFIX).delete()[0]
        return f"来源 {src} / 接口 {api} / 系统 {sys_}"

    def _write(self, systems, sources):
        stats = {"sys": 0, "api": 0, "map": 0, "src": 0, "dev": 0}
        for s in systems:
            # 只写模型**真实存在**的字段：NorthboundSystem 没有 remark/description，
            # 硬塞会抛 FieldError（实测踩过）。备注留在 JSON 里供人看，不入库。
            sys_obj, _ = NorthboundSystem.objects.update_or_create(
                code=s["code"],
                defaults={
                    "name": s["name"],
                    "business_direction": s["direction"],
                    "base_url": s.get("base_url", ""),
                    "auth_type": s.get("auth_type", AuthType.TOKEN),
                    "auth_config": s.get("auth_config", {}),
                })
            stats["sys"] += 1
            for a in s["apis"]:
                api_obj, _ = NorthboundApi.objects.update_or_create(
                    system=sys_obj, code=a["code"],
                    defaults={
                        "name": a["name"],
                        "direction": a["direction"],
                        "method": a.get("method", "POST"),
                        "path": a["path"],
                        "request_schema": {"fields": a.get("request", [])},
                        "response_schema": {"fields": a.get("response", [])},
                    })
                stats["api"] += 1
                # 映射整批替换：先删后建，避免改配置后留下旧行
                api_obj.mappings.all().delete()
                for m in a.get("mappings", []):
                    FieldMapping.objects.create(
                        api=api_obj,
                        source_field=m["source"],
                        target_field=m["target"],
                        transform=m.get("transform", ""),
                        is_required=m.get("required", False),
                    )
                    stats["map"] += 1

        for s in sources:
            tm = ThingModel.objects.filter(code=s.get("thing_model", "")).first()
            src_obj, _ = IotSource.objects.update_or_create(
                code=s["code"],
                defaults={
                    "name": s["name"],
                    "kind": s["kind"],
                    "thing_model": tm,
                    "workshop": s.get("workshop", ""),
                    "config": s.get("config", {}),
                    "mappings": s.get("mappings", {}),
                    # 演示环境不真的去调对方：避免误发请求到 example.com
                    "enabled": False,
                    "interval_seconds": s.get("interval_seconds", 30),
                })
            stats["src"] += 1
            # 把该类型的 OPSA- 设备挂到这条来源上（南向页签才能看到"它管哪些设备"）
            devs = Device.objects.filter(code__startswith=s.get("device_prefix", "\0"))
            # ⚠ 不能批量 update(external_source=...)：Device 有唯一约束
            #   (external_source, external_id)，批量写会让多台设备都是 (源, '')
            #   第二台就撞 UNIQUE（实测）。逐台写，external_id 用设备 code 保证唯一。
            for dev in devs:
                dev.external_source = src_obj
                dev.external_id = dev.code
                dev.save(update_fields=["external_source", "external_id"])
                stats["dev"] += 1
        return stats
