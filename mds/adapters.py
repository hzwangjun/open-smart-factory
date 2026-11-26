"""WMS 适配器：把"库存从哪来、货往哪去"收敛成 4 个方法。

为什么要有这一层
----------------
换一家 WMS = 实现一个子类，MES 与 OM 一行不改。
这就是"生产管理可以单独使用、也能对接其他厂商 WMS"的技术落点。

四个方法的最小集，是有讲究的：**多一个都不加**。
每一家 WMS 都能做到这四件事；一旦为了某家厂商的独有能力加第五个方法，
这个接口就不再是中立的了，别家实现不了，适配层重新变成耦合。
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from django.utils import timezone

from wms.models import Inventory

logger = logging.getLogger(__name__)
from wms.services import wms_service


class WmsError(Exception):
    """适配器层的统一异常。上层只认它，不认各家 SDK 的异常类型。"""


class WmsNotConfigured(WmsError):
    """该仓库接的是外部 WMS，但还没配置适配器。"""


@dataclass
class StockLine:
    """一条"某仓某区某物料有多少"的库存行。

    `captured_at` / `stale` 不是装饰：机台终端的库存显示是**决策依据**，
    操作工据此决定要不要跑一趟仓库。显示一个不带时间的数，等于让他
    在不知情的情况下用过期数据做判断 —— 错一次他就不再用这个终端了。
    """

    warehouse_id: int
    warehouse_code: str
    warehouse_name: str
    zone: str
    material_code: str
    quantity: Decimal
    is_local: bool
    captured_at: datetime | None = None
    stale: bool = False


class WmsAdapter(ABC):
    """所有 WMS 适配器的基类。"""

    #: 适配器标识，写进调度单/快照，便于对账时知道数是谁给的
    name = "base"

    @abstractmethod
    def query_stock(self, material_code, warehouse_ids, workshop=""):
        """查可用量。**可用量 = 库存 − 已预占**，不是库存量。"""

    @abstractmethod
    def submit(self, dispatch):
        """提交出/入库申请，返回对方单号（本地仓返回空串）。"""

    @abstractmethod
    def query(self, dispatch):
        """查执行结果，返回 {"status": ..., "executed_qty": ...}。"""

    @abstractmethod
    def cancel(self, dispatch):
        """撤销申请。已开始执行的未必撤得回，由实现方决定抛不抛 WmsError。"""


class LocalWmsAdapter(WmsAdapter):
    """本系统自管仓（线边库 / 临时库）。

    它做的事很少——把调度单翻译成 wms_service 的入/出库调用。
    真正的价值在于：**MES 从此不直接调 wms_service**，只调这里。
    """

    name = "local"

    def query_stock(self, material_code, warehouse_ids, workshop=""):
        qs = Inventory.objects.filter(
            material_code=material_code,
            location__warehouse_id__in=list(warehouse_ids),
        ).exclude(location__status="locked").select_related("location", "location__warehouse")
        if workshop:
            # 必须连 `workshop=""`（全厂共用仓）一起算 —— 这是项目的规则 R0：
            # workshop 为空表示"全厂共用，对任何车间可见"。
            # 只写 `workshop=workshop` 会把立库这类全厂仓排除掉，
            # 表现为"线边仓有 200、立库有 800，但系统只看到 200"，
            # 然后老老实实报缺料 800 —— 数据没错、逻辑错了，最难查。
            qs = qs.filter(location__warehouse__workshop__in=[workshop, ""])

        # 按"仓 + 区"聚合：机台终端要显示"线边仓·无纺布区 1240"，而不是
        # 一堆库位行。线边仓只建到区级，所以这里的聚合天然不会丢信息。
        bucket = {}
        now = timezone.now()
        for inv in qs:
            w = inv.location.warehouse
            key = (w.pk, inv.location.zone or "")
            row = bucket.get(key)
            if row is None:
                row = StockLine(
                    warehouse_id=w.pk, warehouse_code=w.code,
                    warehouse_name=w.name, zone=inv.location.zone or "",
                    material_code=material_code, quantity=Decimal("0"),
                    is_local=True, captured_at=now, stale=False)
                bucket[key] = row
            row.quantity += inv.quantity
        return list(bucket.values())

    def _pick_location(self, dispatch):
        """按**调度单指定的库区**挑执行库位（2026-10-18 缺陷的修复点）。

        原实现只有一行 ``dispatch.warehouse.locations.order_by("code").first()``
        —— 恒取仓内编码最小的库位，与"哪个区/哪个库位有货"完全无关。于是
        油墨在 A-02、胶水在 A-03 时，领它们都去 A-01 找 → 报"库存不足"，
        而账面明明有货。**它的表现是"缺料"**：一线会去补料/催采购，
        没人会想到是系统扣错了库位。

        四条规则（顺序不能换）：

        ① **出库**：在（指定的区内）挑**真正有这个物料、数量>0** 的库位。
           为什么不是"区里第一个库位"：区比库位粗（A 区下有 A-01/A-02/A-03），
           同一物料可能只放在其中某一个库位，按编码取第一个仍然是错的。
        ② **入库**：区内任一库位即可 —— 货是第一次进来，不存在"哪个库位有货"。
        ③ **单据没有 zone**（历史单据/上游没传）→ 降级为全仓范围，
           并**必须记 warning**：这是兼容路径，不是正常路径，
           要能在日志里查出来"为什么这单扣到了 A-01"。
        ④ **区内找不到承载该物料的库位 → 抛错，绝不静默退回别的区**。
           退回就是重新制造原 bug，而且是"静默扣错"，比报错危险得多。
        """
        qs = dispatch.warehouse.locations.exclude(status="locked")
        zone_label = dispatch.zone or "（未指定）"
        if dispatch.zone:
            qs = qs.filter(zone=dispatch.zone)
        else:
            logger.warning(
                "调度单 %s 未指定库区，降级为在全仓范围挑库位"
                "（历史单据兼容路径，非正常路径）",
                dispatch.dispatch_no)

        if not qs.exists():
            raise WmsError(
                f"仓库 {dispatch.warehouse.code} 下没有库区为 "
                f"{zone_label} 的库位，无法执行")

        if dispatch.direction == "out":
            loc = (qs.filter(inventories__material_code=dispatch.material_code,
                             inventories__quantity__gt=0)
                     .distinct().order_by("code").first())
            if loc is None:
                raise WmsError(
                    f"库区 {zone_label} 下没有物料 {dispatch.material_code}"
                    f"（或无可用数量）；申请的库区与实际存货位置不一致，"
                    f"请检查可用量来源")
            return loc

        # 入库：区内任一库位都可以（货第一次进这个库区）
        return qs.order_by("code").first()

    def submit(self, dispatch):
        """本地仓：提交即执行（同一个数据库事务里完成），没有"对方单号"。"""
        from django.db import transaction

        with transaction.atomic():
            loc = self._pick_location(dispatch)
            # 挑选后重新锁定并检查，避免库位在执行前被人工锁定。
            from wms.models import Location
            loc = Location.objects.select_for_update().get(pk=loc.pk)
            if loc.status == 'locked':
                raise WmsError(f'库位 {loc.code} 已锁定，请重新选择可用库存。')
            qty = dispatch.qty
            if dispatch.direction == "out":
                wms_service.outbound(
                    dispatch.material_code, loc, qty,
                    workshop=dispatch.workshop or "",
                    ref_type="material_dispatch", ref_no=dispatch.dispatch_no,
                    operator=dispatch.created_by.get_username()
                    if dispatch.created_by else "",
                    remark=f"{dispatch.get_biz_type_display()}"
                           f"（来源 {dispatch.source_no}）")
            else:
                wms_service.inbound(
                    dispatch.material_code, loc, qty,
                    material_name=dispatch.material_name,
                    workshop=dispatch.workshop or "",
                    unit=dispatch.unit or "个",
                    ref_type="material_dispatch", ref_no=dispatch.dispatch_no,
                    operator=dispatch.created_by.get_username()
                    if dispatch.created_by else "",
                    remark=f"{dispatch.get_biz_type_display()}"
                           f"（来源 {dispatch.source_no}）")
        return ""

    def query(self, dispatch):
        """本地仓提交时就已执行完，无需再查。"""
        return {"status": "done", "executed_qty": dispatch.qty}

    def cancel(self, dispatch):
        """本地仓没有"待执行"状态，走到这里说明逻辑出了问题。"""
        raise WmsError("本地仓的调度单提交即执行，不支持撤销")


class ExternalWmsAdapter(WmsAdapter):
    """外部 WMS 适配器**基类**。接一家厂商 = 继承它、覆盖四个方法。

    这里刻意不提供任何默认实现：默认实现会让"忘了覆盖"变成"静默返回空"，
    而空结果的语义是"没库存"，比报错危险得多。
    """

    name = "external"


class NullExternalWmsAdapter(ExternalWmsAdapter):
    """未配置对接时的占位适配器。

    它**能做一件事**：查询时明确告诉调用方"这家仓的数据拿不到"，
    而不是返回 0 库存 —— "拿不到"和"没有"是两件事，混在一起会让
    机台操作工以为仓库真的空了。
    """

    name = "external:unconfigured"

    def query_stock(self, material_code, warehouse_ids, workshop=""):
        raise WmsNotConfigured(
            "该仓库由外部 WMS 管理，但尚未配置适配器；"
            "请先完成对接配置，或改用本地仓")

    def submit(self, dispatch):
        raise WmsNotConfigured(
            f"仓库 {dispatch.warehouse.code} 尚未配置外部 WMS 适配器")

    def query(self, dispatch):
        raise WmsNotConfigured("尚未配置外部 WMS 适配器")

    def cancel(self, dispatch):
        raise WmsNotConfigured("尚未配置外部 WMS 适配器")


def get_adapter(warehouse):
    """按仓库归属选适配器。

    真实对接时改这里：读仓库上的 `external_code` 或一张"仓库→适配器"配置表，
    返回对应厂商的适配器实例。**只有这一个函数需要改，调用方无感。**
    """
    from wms.models import StockOwner

    if warehouse.stock_owner == StockOwner.LOCAL:
        return LocalWmsAdapter()
    return NullExternalWmsAdapter()
