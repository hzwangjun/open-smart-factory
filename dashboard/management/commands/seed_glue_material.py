"""胶水辅材物料建档 + 同步到 WMS（2026-11-18 用户要求）。

    python manage.py seed_glue_material --dry-run
    python manage.py seed_glue_material
    python manage.py seed_glue_material --reset

## 为什么分两步（用户明确要求的数据链路）
用户原话："物料的数据链路 要先在 物料管理 物料信息 中新增，再同步到 WMS"。
这正是系统的既有设计，不是新造：
  1. `mdm.Product(product_type='raw')` —— 物料信息（菜单 id `products`）。
     raw / packaging 的**身份仍是 material_code 字符串**，Product 只负责
     "给它一个可维护的名字 / 单位"（见 ProductType 的 docstring 三条守卫）。
  2. 同步到 WMS：建辅材库位 + `wms.Inventory(material_code=...)`。
     Inventory 的物料身份本来就是字符串，所以"同步"= 按编码写库存行，
     不需要给 WMS 加外键 —— 加外键就是契约 §9 R1 要消灭的双身份。

## 为什么胶水值得单独建档（业务依据）
纸包装行业公开数据：
  · 胶水只占包装总成本 **3%~5%**，但决定 **99% 的客诉是否发生**；
  · 选型/批次不稳：单日损耗率可飙升 **4.2%**，出口货柜高温开胶整批赔 **18 万**；
  · 吉鸿做**食品级纸包装**（纸杯/汉堡盒/披萨盒/食品容器），胶水直接接触食品，
    须符合 **GB 4806 系列 / GB 9685-2016 / FDA 21 CFR**，且 VOC ≤ GB 33372-2020；
  · 一个胶型号常跨多条产线使用 → **缺料会同时停多条线**，影响面比单台设备大。
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import LotStatus, MaterialLot, Product, ProductType
from wms.models import Inventory, Location, Warehouse

CFG = Path(__file__).resolve().parents[2] / "glue_materials.json"
PREFIX = "GLUE-"


class Command(BaseCommand):
    help = "胶水辅材建档（物料信息）并同步到 WMS 库存"

    def add_arguments(self, parser):
        parser.add_argument("--config", default=str(CFG))
        parser.add_argument("--reset", action="store_true")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        cfg = json.loads(Path(opts["config"]).read_text(encoding="utf-8"))
        rows = cfg["materials"]
        # 2026-11-24 术语统一：输出说"工厂"，不再说"基地"（JSON 里的键名 bases 不改，只改文案）
        self.stdout.write(f"胶水物料：{len(rows)} 个型号 / 工厂 {len(cfg['bases'])} 个")
        if opts["dry_run"]:
            self.stdout.write("dry-run：未写库")
            return

        with transaction.atomic():
            if opts["reset"]:
                codes = [m["code"] for m in rows]
                n_lot = MaterialLot.objects.filter(material_code__in=codes).delete()[0]
                n_inv = Inventory.objects.filter(material_code__in=codes).delete()[0]
                n_p = Product.objects.filter(code__in=codes).delete()[0]
                self.stdout.write(f"清理：物料 {n_p} / 库存行 {n_inv} / 批次 {n_lot}")

            # ① 物料信息（mdm.Product，raw = 原料档案）
            made = 0
            for m in rows:
                Product.objects.update_or_create(
                    code=m["code"],
                    defaults={
                        "name": m["name"],
                        "product_type": ProductType.RAW,
                        "category": m.get("category", "胶粘剂"),
                        # 字段名按 mdm.Product 实际：unit（不是 uom）、无 is_active
                        "unit": m.get("uom", "kg"),
                        "spec": m.get("spec", ""),
                        "remark": m.get("remark", "胶水辅材（demo）"),
                        # 搬运路由需要：没配默认仓库时新建搬运任务会直接报错
                        # （设计如此——料搬错仓是现场事故，不猜）
                        "default_warehouse_code": cfg["warehouse"]["code"],
                    })
                made += 1

            # ② 同步到 WMS：辅材库 + 库位 + 库存行
            wh, _ = Warehouse.objects.get_or_create(
                code=cfg["warehouse"]["code"],
                defaults={"name": cfg["warehouse"]["name"]})
            # Location 没有 name 字段（只有 code/zone/remark），用 remark 记名字
            loc, _ = Location.objects.get_or_create(
                code=cfg["warehouse"]["location_code"],
                defaults={"warehouse": wh,
                          "remark": cfg["warehouse"]["location_name"]})
            synced = 0
            for m in rows:
                Inventory.objects.update_or_create(
                    material_code=m["code"], location=loc,
                    batch_no=m.get("batch_no", ""),
                    defaults={
                        "material_name": m["name"],
                        "quantity": m.get("qty", 0),
                        "unit": m.get("uom", "kg"),
                    })
                synced += 1

        # ③ 物料批次（ISA-95 MaterialLot）：供应商/生产日期/有效期/COA/状态
        #    用户要求"功能要支持其它物料"——所以批次不绑胶水，按 category 通用。
        sup = {x["code"]: x["name"] for x in cfg.get("suppliers", [])}
        cat_of = {m["code"]: m.get("category", "") for m in rows}
        name_of = {m["code"]: m["name"] for m in rows}
        made_lot = 0
        for lot in cfg.get("lots", []):
            from datetime import date
            def d(k):
                v = lot.get(k)
                return date.fromisoformat(v) if v else None
            MaterialLot.objects.update_or_create(
                lot_no=lot["lot_no"],
                defaults={
                    "material_code": lot["material_code"],
                    "material_name": name_of.get(lot["material_code"], ""),
                    "category": cat_of.get(lot["material_code"], ""),
                    "supplier_code": lot.get("supplier", ""),
                    "supplier_name": sup.get(lot.get("supplier", ""), ""),
                    "produced_at": d("produced"),
                    "expiry_at": d("expiry"),
                    "coa_no": lot.get("coa_no", ""),
                    "coa_ok": lot.get("coa_ok", False),
                    "status": lot.get("status", LotStatus.RECEIVED),
                    "qty": lot.get("qty", 0),
                    "unit": lot.get("unit", "kg"),
                })
            made_lot += 1

        self.stdout.write(self.style.SUCCESS(
            f"完成：物料信息 {made} 条 / WMS 库存 {synced} 行（库位 {loc.code}）"
            f" / 批次 {made_lot} 条"))
