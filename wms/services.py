"""WMS 领域服务：出入库 / 移库 / 盘点。

核心铁律
--------
1. **一次业务操作 = 一个事务**：改库存 + 记流水必须同时成功或同时失败。
2. **库存不许为负**：出库前校验，不够就抛 StockShortage。
3. **一切变动有流水**：不提供"直接改 quantity"的接口。
"""

from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from common.models import today
from .models import (UNIT_UNKNOWN, Inventory, Location, MovementType,
                     StockMovement, Warehouse, unit_or_unknown)


def workshop_of_location(location):
    """从**库位所属仓库**推导车间（服务端可信来源）。

    为什么不能用调用方传的 workshop：仓库/库位是仓管维护的基础数据，
    归属车间是它的属性；请求体里的字符串是不可信输入，不能作为数据隔离依据。
    原来客户端传 workshop=flexo、实际库位在 print 车间的仓，会生成
    "flexo 的库位里流出 print 的货"这种流水 —— 而账面上完全正常。

    返回空字符串表示"全厂共用仓"，与 common/scope.py 规则 R0 同义。

    放在 services 而不是 views：入库/出库/转库三条写入路径都要用它，
    留在视图层的话，服务层的调用点会各自传各自的（那正是本函数要消灭的东西）。
    """
    return (location.warehouse.workshop or "") if location and location.warehouse_id else ""


class StockShortage(Exception):
    """库存不足"""


class WmsService:
    """仓储业务服务"""

    # ---------- 外部仓守卫 ----------
    @staticmethod
    def assert_local(location):
        """**只有"真值在本系统"的仓，才允许被本系统直接改库存。**

        这条约束不是"MES 不许碰仓库"——本系统自己就带完整 WMS，线边库、
        自建立库本来就该自己写。它约束的是另一件事：

            一个仓只能有一个库存真值拥有者。

        owner=external 的仓（已经接了厂家 WMS 的立库/成品仓），真值在对方系统。
        本系统一旦也写它的 Inventory，账对不上时**没有任何人能判定谁对**，
        而且不报错，只会慢慢错开。这类仓的正确做法是：走物料搬运提交申请、
        接回执、存快照。

        放在最底层，是因为调用方太多（完工入库、发货、调度单、种子、后台），
        逐个加检查必然漏一个；放在 inbound/outbound 里，谁都绕不过去。
        """
        from wms.models import StockOwner

        wh = getattr(location, "warehouse", None)
        if wh is not None and wh.stock_owner != StockOwner.LOCAL:
            raise ValueError(
                f"仓库「{wh.name}」已配置为由外部 WMS 管理，本系统不直接改它的库存；"
                f"请通过物料搬运提交申请、由对方执行并回传结果。"
                f"若希望由本系统自己管，请把该仓的「库存归属」改为「本系统自管」。")

    # ---------- 入库 ----------
    @transaction.atomic
    def inbound(self, material_code, location, quantity, batch_no="",
                material_name="", workshop="", unit=UNIT_UNKNOWN, ref_type="",
                ref_no="", ref_name="", operator="", remark=""):
        """入库：增加库存 + 记流水。

        ## 单位必须校验：不同单位**拒绝合并**，不静默相加（2026-10-22 修）

        修复前的写法是 `get_or_create(material_code, batch_no, location,
        defaults={"unit": unit})` + `quantity = F("quantity") + qty`：
        查找键里没有 `unit`，于是"落在同一行"这件事与单位无关 ——
        第二个不同单位的数量被直接加了进去。

        实测后果（现网库位 id=40 / `A-01`）：`P-BX-002` 库存 `100000`、
        单位 `wan_piece`，而流水是 `50000 wan_piece` + `50000 个`。
        业务裁定那 `50000 个` 是单位录错（应为万个），**库存 100000 是对的** ——
        也就是说，一个错单位的流水会让"看似正确"的库存变成一个没人能解释的数。

        所以：查找键含 `unit`；**发现同一 (物料, 批次, 库位) 下已有别的单位，
        整笔拒绝**（抛 ValueError，消息可直接展示给仓管）。
        不做自动换算、不做"以先来的为准"：两者都是替业务做判断，
        而且都不会报错 —— 只会在某天对账时变成一个差额。

        :param unit: 不传 = ``unknown``。**不落 "个"、不落 "piece"** ——
            替业务随便选一个单位，等于把"没填"伪装成"填了"。
            对账命令（`manage.py reconcile_stock`）会把 unknown 单列出来。
        """
        self.assert_local(location)
        location = Location.objects.select_for_update().get(pk=location.pk)
        from django.conf import settings
        if getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
            from .models import AsrsLocationDamage
            if AsrsLocationDamage.objects.filter(location=location).exists():
                raise ValueError('该库位标记为损坏，不能入库；请先处理损坏状态')
        if location.status == 'locked':
            raise ValueError('该库位已锁定，不能入库；请先处理锁定原因')
        quantity = Decimal(str(quantity or 0))
        if quantity <= 0:
            raise ValueError("入库数量必须大于 0")
        unit = unit_or_unknown(unit)

        # 同一库位的入库串行化。
        #
        # 为什么唯一约束兜不住这件事：约束里含 `unit`，所以
        # (物料, 批次, 库位, "个") 与 (物料, 批次, 库位, "万个") **并存是合法的** ——
        # 两个并发请求各自"查一下有没有别的单位"都查不到，然后各建一行。
        # 防混放只能靠应用层的 check-then-act，而 check-then-act 必须有锁。
        #
        # 锁**库位行**而不是库存行：库存行可能还不存在，而
        # `select_for_update()` 对不存在的行拿不到任何锁（同
        # `common.models.NoSequence` 里"没有那一行就锁不住"的说明）。
        # 代价是同一库位的入库变成串行 —— 库位是天然的分片键，够用。
        Location.objects.select_for_update().filter(pk=location.pk).first()

        rows = list(Inventory.objects.select_for_update().filter(
            material_code=material_code, batch_no=batch_no, location=location
        ).order_by("created_at", "id"))

        inv = None
        for row in rows:
            if unit_or_unknown(row.unit) != unit:
                # 消息要能**直接贴给仓管**：物料、库位、已有多少、什么单位、
                # 本次是什么单位、为什么不行、该怎么办。少任何一段，
                # 现场就得回来问一次。
                where = (f"{material_code}（批次 {batch_no}）在 {location.code}"
                         if batch_no else f"{material_code} 在 {location.code}")
                raise ValueError(
                    f"「{where} 已有 {_trim_qty(row.quantity)} "
                    f"{unit_or_unknown(row.unit)}，本次入库单位是「{unit}」"
                    f"——同一库位不允许混单位，请先确认单位或改用移库」")
            inv = row

        if inv is None:
            inv = Inventory.objects.create(
                material_code=material_code, batch_no=batch_no,
                location=location, quantity=Decimal("0"),
                material_name=material_name, unit=unit, workshop=workshop)

        # 数量只在这一处相加（新建的行也从 0 起加）：两处相加早晚会有一处
        # 忘了做单位校验，而那一处不会报错。
        inv.quantity = F("quantity") + quantity
        if material_name and not inv.material_name:
            inv.material_name = material_name
        if workshop and not inv.workshop:
            inv.workshop = workshop
        # 来源单据：**后到的覆盖先到的**（不是"有就不写"）。
        # 为什么：这三个字段回答的是"这格货现在压的是哪张单"，问的是**当前**，
        # 所以最近一次入账就是答案。历史上有过哪几张单，去流水里查（那里不可变）。
        if ref_no or ref_type or ref_name:
            inv.ref_type = ref_type or ""
            inv.ref_no = ref_no or ""
            inv.ref_name = ref_name or ""
        # ⚠ 这里**不再**有 `if unit and inv.unit in (None, "", "个")`：
        # 命中它的行会带着自己的单位走（单位已进查找键），别的单位在上面
        # 已经被拒绝了。原来那句把中文量词「个」当"还没设置"，
        # 是本次缺陷的直接成因。
        inv.save()
        inv.refresh_from_db()

        # ⚠ 这一行只是留痕，不是占用事实的来源。
        # ``Location.status`` 的语义是"人为锁定/停用标记，**不表示有货**"
        # （2026-10-18 的裁定，见 ``wms.models.Location`` 上的注释）。入库顺手置
        # ``used`` 的意思是"这个货位动过"，而出库**不回滚**它 —— 于是它只增不减。
        # 因此**任何统计 / 判据都不许依赖 status**：占用看
        # ``SUM(Inventory.quantity) > 0``，预占看未完成入库任务。
        # 依赖它的后果不是报错，是占用率单调爬向 100%（人点了 used、出完库没人改回来），
        # 而全程没有任何断言会红。
        #
        # status 的取值来源不同，可信度也不同：
        #   used / free  —— 系统自动流转（入库置 used、出库不回滚），只增不减
        #                   → 不可信，统计口径只看库存
        #   locked       —— 人为设定（盘点 / 待检 / 故障隔离）
        #                   → 可信，"能否放货"必须读它
        # 一句话：used/free 是流水痕迹，locked 是业务决定。
        location.status = "used"
        location.save(update_fields=["status"])

        self._log(MovementType.INBOUND, material_code, location, quantity,
                  batch_no, material_name, workshop, unit, ref_type, ref_no,
                  operator, remark)
        return inv

    # ---------- 出库 ----------
    @transaction.atomic
    def outbound(self, material_code, location, quantity, batch_no="",
                 workshop="", ref_type="", ref_no="", operator="", remark=""):
        """出库：扣减库存 + 记流水

        批次策略（本方法唯一一次修复的既有缺陷）
        ----------------------------------------
        原来这里是 `filter(material_code, batch_no, location).first()` ——
        **单批次精确匹配**。问题有两个：
          1. 不传 batch_no 时（API 允许不传）查询直接命中 0 行 → 必抛"库存不足"，
             等于"只能整批出库"；
          2. 完工入库时按工单拆批（batch_no=工单号），同一库位里会有多个批次，
             发 30 实际是 12+18 分在两批，单批次匹配必然取不出来。
        现在改成：
          传了 batch_no  → 仍按该批次精确扣（向后兼容，保留原语义）；
          没传 batch_no  → **跨批次 FIFO 扣减**：按入库时间从早到晚依次扣。
        固定 order_by("created_at", "id") 再加锁，是为了让并发出库按同一顺序拿锁，
        顺带消除了"双向移库"交叉锁导致的死锁。
        每个实际扣减的批次各记一条流水 —— 批次信息因此不会丢。
        """
        self.assert_local(location)
        location = Location.objects.select_for_update().get(pk=location.pk)
        if location.status == 'locked':
            raise ValueError('该库位已锁定，不能出库或移库；请先解除锁定。')
        quantity = Decimal(str(quantity or 0))
        if quantity <= 0:
            raise ValueError("出库数量必须大于 0")

        # 传了批次号：精确扣这一个批次
        if batch_no:
            inv = (Inventory.objects.select_for_update()
                   .filter(material_code=material_code, batch_no=batch_no,
                           location=location).first())
            if inv is None or inv.quantity < quantity:
                have = inv.quantity if inv else Decimal("0")
                raise StockShortage(
                    f"库存不足：{material_code}@{location.code} 批次 {batch_no} "
                    f"可用 {have}，需 {quantity}")
            inv.quantity = F("quantity") - quantity
            inv.save()
            inv.refresh_from_db()
            self._log(MovementType.OUTBOUND, material_code, location, quantity,
                      batch_no, inv.material_name, workshop, inv.unit,
                      ref_type, ref_no, operator, remark)
            if inv.quantity <= 0:
                self._free_if_empty(location)
            return inv

        # 没传批次号：跨批次 FIFO 扣减
        rows = list(
            Inventory.objects.select_for_update()
            .filter(material_code=material_code, location=location,
                    quantity__gt=0)
            .order_by("created_at", "id")
        )
        total = sum((r.quantity for r in rows), Decimal("0"))
        if total < quantity:
            raise StockShortage(
                f"库存不足：{material_code}@{location.code} "
                f"可用 {total}，需 {quantity}")

        left = quantity
        last = None
        for row in rows:
            if left <= 0:
                break
            take = row.quantity if row.quantity <= left else left
            # updated_at 必须显式写：.update() 绕过 auto_now（B13）。
            # 不写的话"按最近更新排序"的库存列表看不到刚出库的批次。
            Inventory.objects.filter(pk=row.pk).update(
                quantity=F("quantity") - take,
                updated_at=timezone.now())
            row.refresh_from_db()
            self._log(MovementType.OUTBOUND, material_code, location, take,
                      row.batch_no, row.material_name, workshop, row.unit,
                      ref_type, ref_no, operator, remark)
            left -= take
            last = row

        self._free_if_empty(location)
        return last

    def _free_if_empty(self, location):
        """该库位下已无任何库存时，把库位状态置回空闲"""
        left = (Inventory.objects
                .filter(location=location, quantity__gt=0).exists())
        location.refresh_from_db(fields=['status'])
        if not left and location.status not in ("free", "locked"):
            location.status = "free"
            location.save(update_fields=["status"])

    # ---------- 移库 ----------
    @transaction.atomic
    def transfer(self, material_code, from_location, to_location, quantity,
                 batch_no="", operator="", remark="", workshop=None):
        """移库：先出后入，同一事务。

        ## 两行流水必须共用**配对键**（2026-10-22 修）

        移库落两行流水（出 + 入），能配成一对的前提是它们指向同一个**单号**。
        修复前的写法是：

            outbound(...)                                    # ref_type="" ref_no=""
            inbound(..., ref_type="transfer", ref_no=inv.material_code)   # ← 物料编码

        两个错叠在一起，而这正是"配不上对"的完整成因：

          · 出侧 `ref_type/ref_no` **根本没传** → 空的；
          · 入侧 `ref_no` 填的是**物料编码** —— 物料编码不是单号。任何
            "按 ref_no 配对"的实现都会把同一个物料的所有移库配对到一起，
            而且**不会报错**：它能配出对来，只是配错了。
          · 顺带：入侧没传 `unit`，落成默认的「个」，于是同一笔移库的
            出侧记 `万个`、入侧记 `个` —— 账面上凭空多出一次换算。

        现在：一次移库取**一个** `MT-YYYYMMDD-NNNN`（`common.models.next_no`，
        序列表 + 行锁；不是"查最大单号+1"，那在并发下必撞号），两行都写
        `ref_type="transfer"` + `ref_no=<移库单号>`，入侧单位沿用出侧实际扣减的单位。
        """
        quantity = Decimal(str(quantity or 0))
        # workshop 默认从移出货位推导：移库的两端常常跨车间（线边→立库），
        # 归属应记"货从哪个车间出来"，而不是"货去了哪"。
        if workshop is None:
            workshop = workshop_of_location(from_location)

        # 出侧可能有多个批次（FIFO 会跨批扣），它们的单位必须一致 ——
        # 否则"入侧记一个单位"这句话本身就不成立（两行流水只能有一个单位）。
        # 在扣减**之前**判：扣完再说就晚了，那时库存已经动了。
        unit = self.source_unit(material_code, from_location, batch_no)

        from common.models import next_no

        transfer_no = next_no("MT")

        self.outbound(material_code, from_location, quantity,
                      batch_no=batch_no, workshop=workshop,
                      ref_type="transfer", ref_no=transfer_no,
                      operator=operator, remark=f"移库出（{transfer_no}）")
        # 按实际出库流水逐批入账，避免未指定批次时把多个批次合并成空批次。
        outflows = list(StockMovement.objects.filter(ref_type="transfer", ref_no=transfer_no,
                                                    mtype=MovementType.OUTBOUND).order_by("id"))
        result = None
        for move in outflows:
            result = self.inbound(material_code, to_location, move.quantity,
                                  batch_no=move.batch_no,
                                  material_name=move.material_name,
                                  workshop=move.workshop,
                                  unit=unit,
                                  ref_type="transfer", ref_no=transfer_no,
                                  operator=operator, remark=f"移库入（{transfer_no}）")
        return result

    @staticmethod
    def source_unit(material_code, location, batch_no=""):
        """移出侧"这批货是什么单位"，用于给移入侧记同一个单位。

        为什么单独查一次而不直接读 `outbound()` 的返回值：FIFO 跨批次扣减时
        返回值只是**最后一行**，读它等于用"最后一个批次"的单位代表整笔移库 ——
        批次之间单位不同时，这个代表值是错的，而且不会报错。
        所以先按**将被扣减的范围**（同物料 + 同库位 + 有量 + 指定批次）
        求出唯一单位；不唯一就直接拒绝，让人先确认。
        """
        qs = Inventory.objects.filter(material_code=material_code,
                                      location=location, quantity__gt=0)
        if batch_no:
            qs = qs.filter(batch_no=batch_no)
        units = sorted({unit_or_unknown(u) for u in qs.values_list("unit", flat=True)})
        if not units:
            # 没货不是"单位未知"，交给 outbound 报库存不足（那句话更准确）
            return UNIT_UNKNOWN
        if len(units) > 1:
            raise ValueError(
                f"货位 {location.code} 上 {material_code} 同时存在多个单位"
                f"（{' / '.join(units)}），无法确定移库后的单位。"
                f"请先确认这批货的真实单位（或先做单位更正），再移库")
        return units[0]

    # ---------- 查询 ----------
    def on_hand(self, material_code):
        """某物料的在手库存合计（按当前用户可见车间过滤）。

        越权修复：原来这里是裸 Inventory.objects.filter()，
        车间用户传别的物料编码就能查出别车间的库存量。
        现在统一走 common.scope.scoped()（含规则 R0：全厂共用库存对所有人可见）。
        """
        from common.scope import scoped

        # 可见性按仓库级（同 InventoryViewSet 的理由：物理事实，不是权限）
        rows = (scoped(Inventory, "location__warehouse__workshop", shared=True)
                .filter(material_code=material_code)
                .values("location__code", "batch_no", "quantity", "unit"))
        return {"material_code": material_code,
                "total": sum(float(r["quantity"]) for r in rows),
                "detail": list(rows)}

    def _log(self, mtype, material_code, location, quantity, batch_no,
             material_name, workshop, unit, ref_type, ref_no, operator,
             remark):
        """落一条库存流水。**返回创建出来的流水**（对账命令要拿它的单号做留痕）。

        `unit` 走 `unit_or_unknown`：原来这里是 `unit or "个"` —— 又一处把中文量词
        当"未设置"。它比库存行上那句更隐蔽：流水是**对账的分子**，
        这里悄悄记成「个」，会让一笔本来只是"没填单位"的业务，
        在按单位分组求和时变成一笔真真实实的"个"数量。
        """
        return StockMovement.objects.create(
            movement_no=self._next_no(),
            mtype=mtype, material_code=material_code,
            material_name=material_name or "", batch_no=batch_no or "",
            location=location, quantity=quantity, unit=unit_or_unknown(unit),
            workshop=workshop,
            ref_type=ref_type, ref_no=ref_no,
            operator=operator, remark=remark)

    # ---------- 单位更正（只补流水，不动库存数量） ----------
    @transaction.atomic
    def record_unit_correction(self, *, material_code, location, batch_no,
                               wrong_unit, right_unit, quantity,
                               material_name="", origin_movement_no="",
                               operator="", remark=""):
        """为「单位录错的流水」补一对调整流水，**库存数量一点不动**。

        ## 为什么是补流水，不是 UPDATE 原行
        流水是历史事实。改它 = 篡改历史：事后问"当时为什么记成个"，
        谁也答不上来，因为记录已经被改成"对的"了。
        补一对 `adjust` 的效果一样（按 unit 分组求和从此对上库存），
        而且两条都留在账上，谁都看得见"这里曾经错过、何时由谁更正"。

        ## 符号约定
        `MovementType` 没有"调整出/调整入"两档，所以 `adjust` 的 `quantity`
        **自带符号**：`-50000 个` + `+50000 万个` = 净 0，但两个单位各自归零/到位。
        `inbound`/`outbound` 的 quantity 仍然一律为正（方向由 mtype 表达）。

        :param quantity: 需要从 wrong_unit 搬到 right_unit 的数量（正数）
        :param origin_movement_no: 被更正的原流水单号 → 存进 `ref_no`，
            这是**幂等键**：同一条原流水不会被更正第二遍。
        """
        quantity = Decimal(str(quantity or 0))
        if quantity <= 0:
            raise ValueError("更正数量必须大于 0")
        wrong_unit = unit_or_unknown(wrong_unit)
        right_unit = unit_or_unknown(right_unit)
        if wrong_unit == right_unit:
            raise ValueError(f"更正前后的单位相同（{right_unit}），没有可更正的内容")

        head = (f"单位更正（{origin_movement_no}：{wrong_unit} → {right_unit}）"
                if origin_movement_no else
                f"单位更正（{wrong_unit} → {right_unit}）")
        tail = f"；{remark}" if remark else ""

        out = self._log(
            MovementType.ADJUST, material_code, location, -quantity, batch_no,
            material_name, workshop_of_location(location), wrong_unit,
            "unit_correction", origin_movement_no, operator,
            f"{head} 冲销 {wrong_unit}{tail}")
        inn = self._log(
            MovementType.ADJUST, material_code, location, quantity, batch_no,
            material_name, workshop_of_location(location), right_unit,
            "unit_correction", origin_movement_no, operator,
            f"{head} 记入 {right_unit}{tail}")
        return out, inn

    @staticmethod
    def _next_no():
        """流水单号：MV-20261016-0001。

        用 common.next_no()（序列表 + select_for_update）而不是"最大单号+1"：
        出入库是高频写操作，并发下单撞唯一键的概率最高。
        """
        from common.models import next_no

        return next_no("MV")


wms_service = WmsService()


# ==================== 立库占用率（只读统计） ====================
def asrs_occupancy(warehouse_code=None):
    """立库占用率：**有库存的货位 / 立库总货位**（整体 + 按排）。

    "有库存"的判据是 ``Inventory.quantity > 0`` ——
    **不是** ``Location.status == 'used'``：那个字段是人手点的，
    而库存是业务动作留下的。两者会不一致（出完库没人把状态改回去），
    而"占用率"要回答的是"库里还有多少货"，所以只认库存。

    为什么不取整：30/96 = 31.25%，报 31% 会让人以为多占了 0.25 个货位
    （看起来是"约等于"，实际是"少报了"）。比例保留两位小数，
    同时给分子分母 —— 只有比率没有分子分母时，没人能验。

    :param warehouse_code: 限定某座立库；None = 全部立库仓
    :return: {"total": {...}, "warehouses": [...], "by_row": [...]}
    """
    from wms.models import Inventory, Location, Warehouse

    warehouses = Warehouse.objects.filter(wtype="asrs")
    if warehouse_code:
        warehouses = warehouses.filter(code=warehouse_code)

    # 只统计"真给了几何坐标"的货位：立库仓里也可能有人先建了没排层的库位
    # （比如暂存位），把它算进分母会让占用率无故变小。
    locations = list(
        Location.objects.filter(warehouse__in=warehouses, row__isnull=False)
        .values("id", "warehouse_id", "warehouse__code", "warehouse__name", "row"))
    total_ids = [loc["id"] for loc in locations]

    occupied_ids = set(
        Inventory.objects.filter(location_id__in=total_ids, quantity__gt=0)
        .values_list("location_id", flat=True).distinct()) if total_ids else set()

    def rate(occupied, total):
        if not total:
            # 没有货位时报 None，不报 0.0：0% 的意思是"有货位但全空着"，
            # 而"一个货位都没有"是另一件事（还没建模），不能压成一个数。
            return None
        return round(occupied / total * 100, 2)

    by_wh, by_row = {}, {}
    for loc in locations:
        key = (loc["warehouse_id"], loc["warehouse__code"], loc["warehouse__name"])
        w = by_wh.setdefault(key, {"locations": 0, "occupied": 0})
        w["locations"] += 1
        if loc["id"] in occupied_ids:
            w["occupied"] += 1

        rkey = (loc["warehouse__code"], loc["row"])
        r = by_row.setdefault(rkey, {"locations": 0, "occupied": 0})
        r["locations"] += 1
        if loc["id"] in occupied_ids:
            r["occupied"] += 1

    total = len(locations)
    occupied = len(occupied_ids)
    return {
        "total": {"locations": total, "occupied": occupied,
                  "rate": rate(occupied, total)},
        "warehouses": [
            {"code": code, "name": name, "locations": v["locations"],
             "occupied": v["occupied"],
             "rate": rate(v["occupied"], v["locations"])}
            for (wid, code, name), v in sorted(by_wh.items(), key=lambda kv: kv[0][1])
        ],
        "by_row": [
            {"warehouse": code, "row": row, "locations": v["locations"],
             "occupied": v["occupied"],
             "rate": rate(v["occupied"], v["locations"])}
            for (code, row), v in sorted(by_row.items(), key=lambda kv: (kv[0][0], kv[0][1]))
        ],
    }


def _task_warehouse_id(task):
    """任务所属仓：入库看上架单的目标仓，出库看来源货位所在仓。

    为什么不用一个字段存：任务表已经有两端货位 + 单据外键，再存一个 warehouse_id
    就是第三份事实源；三份之间不一致时不会报错，只会"改派校验按错的那个仓通过"。
    """
    if task.inbound_line_id:
        return task.inbound_line.order.warehouse_id
    if task.outbound_line_id:
        return task.outbound_line.order.warehouse_id
    if task.from_location_id:
        return task.from_location.warehouse_id
    if task.to_location_id:
        return task.to_location.warehouse_id
    return None


# ==================== 预占：同格未完成入库任务只能有一条 ====================
# 报错文案里的动作词。**这只是文案，不是判据** —— 判据（哪些任务类型占位）
# 只有 `wms.models.OPEN_INBOUND_TASK_TYPES` 一份，本字典不参与任何判断。
_INBOUND_VERBS = {"putaway": "上架", "move": "移库", "replenish": "补货"}


def _trim_qty(value):
    """数量去尾零：``60.000`` → ``60``，``5.500`` → ``5.5``。

    ⚠ 和 ``wms.views._fmt_qty`` **不是同一个东西，别合并**：那个是单据列表
    列宽用的"统一 3 位小数"（``60.000``），本函数是**给人读的一句话**。
    合并的结果只能是其中一处变难看：要么报错里出现 "60.000 kg"，
    要么表格里出现 "60 kg" 导致列不对齐。两个需求方向相反。
    `normalize()` 会给出科学计数（``6E+1``），必须用 ``format(..., "f")`` 展开。
    """
    if value in (None, ""):
        return "0"
    return format(Decimal(str(value)).normalize(), "f")


def assert_inbound_slot_free(location, task_type, exclude_task=None,
                             incoming_qty=None, incoming_unit=""):
    """检查目标货位是否已被别的未完成入库任务占住。被占则抛 ``ValueError``。

    ## 为什么这一层必须有，不能只靠数据库约束
    约束是**最后一道防线**，它拦下来时抛的是 `IntegrityError`，而
    `common/api.py` 把它统一映射成

        {"code": "conflict", "message": "数据已存在或正在使用，请刷新后重试"}  409

    这句话在"新建上架/移库任务"的场景里是**错话**：用户是在新建，不存在
    "数据已存在"；而且"刷新后重试"永远不会成功 —— 那条占着位子的旧任务还在。
    现场会反复点、反复失败，然后来找人。

    所以这里先查、先说清楚：哪个位子、被哪条任务占着、占了多少、从什么时候
    开始等、该怎么办。走 `ValueError` → 现有视图映射成 400（`views.py` 里
    `except ValueError` 就是这个模式），绕开那句统一文案。
    数据库约束仍然保留 —— 它管的是并发（两个请求同时过了这一层检查）。

    ## 文案的四个硬要求（少一个现场就得多走一趟）
    1. **必须给任务号**：用户下一步就是去任务列表里找它，没号码等于让他翻。
    2. **时间必须带日期**：跨天等待在车间是常态，只给时刻会让人以为是今天的。
    3. **数量去尾零、后面跟单位**：``60 kg`` 而不是 ``60.000 kg``；
       数量和单位分家（``60`` 后面空一格）等于少了一半信息。
    4. **说"完成或取消"，不说"改派"**：改派是调度口径，仓管照着做会去找调度员，
       而这条任务他自己就能关掉。

    ## 判据必须和数据库约束用同一份常量
    `OPEN_INBOUND_TASK_TYPES` / `OPEN_TASK_STATUSES` 来自 `wms.models`，
    数据库约束的 `condition` 用的也是它们。各写一份的后果是"应用层放行、
    数据库拒绝"，表现为 400 和 409 随机出现，而不报任何错。

    :param location:     目标货位（`Location` 实例）
    :param task_type:    将要创建的任务类型（`TaskType` 值）
    :param exclude_task: 改派时排除任务自己，否则"改到原货位"会被自己挡住
    :param incoming_qty: 本次要放进去的数量（只用于文案；不给就说得笼统些）
    :param incoming_unit: 本次数量的单位
    """
    from wms.models import (OPEN_INBOUND_TASK_TYPES, OPEN_TASK_STATUSES,
                            WarehouseTask)

    if location is None or task_type not in OPEN_INBOUND_TASK_TYPES:
        # 出库方向（pick）不占位：它的 to_location 本来是空的。
        return

    qs = WarehouseTask.objects.filter(
        to_location=location,
        task_type__in=OPEN_INBOUND_TASK_TYPES,
        status__in=OPEN_TASK_STATUSES,
    ).select_related("to_location")
    if exclude_task is not None:
        qs = qs.exclude(pk=exclude_task.pk)

    # 按 (created_at, id) 排序取最早那条：单键在时间相同时顺序不确定，
    # 会让同一场景下的报错文案在两次请求里指向不同的任务。
    blocker = qs.order_by("created_at", "id").first()
    if blocker is None:
        return

    # 模块顶部已 `from django.utils import timezone`，直接用，
    # 不再在函数里 import 一次 —— 两个名字指向同一个模块，但这种重复迟早
    # 会有一处被改成别的时区工具而另一处没改。
    waited = timezone.localtime(blocker.created_at).strftime("%Y-%m-%d %H:%M")
    label = dict(WarehouseTask._meta.get_field("task_type").choices).get(
        blocker.task_type, blocker.task_type)
    # 货位编码从实例上取；location 可能还没保存（调用方只给了 id）也不影响，
    # 这里的 location 一定是已存在的库位。
    code = getattr(location, "code", location.pk)

    blocker_qty = _trim_qty(blocker.quantity)
    if blocker.unit:
        blocker_qty = f"{blocker_qty} {blocker.unit}"

    if incoming_qty is None:
        tail = "再重试"
    else:
        in_qty = _trim_qty(incoming_qty)
        if incoming_unit:
            in_qty = f"{in_qty} {incoming_unit}"
        tail = f"再{_INBOUND_VERBS.get(task_type, '入库')}这 {in_qty}"

    raise ValueError(
        f"货位 {code} 已有一条未完成的{label}任务 {blocker.task_no}"
        f"（{blocker_qty}，自 {waited} 起等待）。"
        f"请先把它完成或取消，{tail}。")


# ==================== 入库单 / 作业任务（B1 + C1 最小片） ====================
def create_inbound_order(warehouse, lines, biz_type="purchase", source_no="",
                         remark="", actor=""):
    """建入库单（草稿）+ 行。``lines`` = [{material_code, plan_qty, ...}]"""
    from common.models import next_no
    from wms.models import InboundOrder, InboundOrderLine

    if not lines:
        raise ValueError("入库单至少要有一行")
    with transaction.atomic():
        order = InboundOrder.objects.create(
            order_no=next_no("IN"), biz_type=biz_type, source_no=source_no,
            warehouse=warehouse, remark=remark, created_by=_user(actor))
        for row in lines:
            if not (row.get("material_code") or "").strip():
                raise ValueError("入库行必须有物料编码")
            InboundOrderLine.objects.create(
                order=order,
                material_code=row["material_code"].strip(),
                material_name=row.get("material_name", ""),
                unit=row.get("unit", "个"),
                plan_qty=Decimal(str(row.get("plan_qty") or 0)),
                batch_no=row.get("batch_no", ""),
                target_location=row.get("target_location"))
    return order


def confirm_inbound_order(order, actor=""):
    """确认：草稿 → 已确认。**确认后才能收货。**"""
    order.move_to("confirmed", actor)
    return order


def receive_inbound_line(line, qty, actor="", target_location=None):
    """收货：登记实收 + **生成一条上架任务**；**不写库存**。

    为什么这里绝不写 Inventory：收货只是"货到了收货区"，
    上架失败时货并不在任何货位上。写完库存再上架，
    失败就是"账上有货、货找不到" —— 而账面不会报错。
    库存统一在 `complete_warehouse_task` 里增加。
    """
    from common.models import next_no
    from wms.models import (InboundOrderLine, InboundStatus, TaskType,
                            WarehouseTask)

    qty = Decimal(str(qty or 0))
    if qty <= 0:
        raise ValueError("收货数量必须大于 0")

    with transaction.atomic():
        line = InboundOrderLine.objects.select_for_update().select_related(
            "order").get(pk=line.pk)
        order = line.order
        if hasattr(order, 'production_request'):
            raise ValueError('生产入库申请请通过对应搬运任务确认到达。')
        if order.status not in (InboundStatus.CONFIRMED,
                                InboundStatus.RECEIVING):
            raise ValueError(
                f"入库单 {order.order_no} 当前「{order.get_status_display()}」，"
                f"不能收货（需先确认）")
        remaining = Decimal(str(line.plan_qty)) - Decimal(str(line.received_qty))
        if qty > remaining:
            # 超收不是"多收一点"，而是"账面与合同不符" —— 拒绝，不静默截断
            raise ValueError(
                f"{line.material_code} 应收 {line.plan_qty}、"
                f"已收 {line.received_qty}，本次 {qty} 超过剩余 {remaining}。"
                f"请改小本次收货数量，或先调整单据的应收数量")

        line.received_qty = Decimal(str(line.received_qty)) + qty
        line.save(update_fields=["received_qty", "updated_at"])
        if target_location is not None:
            line.target_location = target_location
            line.save(update_fields=["target_location"])

        # 预占检查放在**生成任务之前、写库存之前**：
        # 这一步命中就整笔拒绝（事务回滚，received_qty 的修改一并撤销）。
        # 放在 create() 之后不行 —— 那时已经撞上数据库约束，用户看到的
        # 会是 409「数据已存在或正在使用，请刷新后重试」那句错话。
        assert_inbound_slot_free(line.target_location, TaskType.PUTAWAY,
                                 incoming_qty=qty, incoming_unit=line.unit)

        if order.status == InboundStatus.CONFIRMED:
            order.move_to("receiving", actor)

        task = WarehouseTask.objects.create(
            task_no=next_no("WT"),
            task_type=TaskType.PUTAWAY,
            source_type="inbound_order", source_no=order.order_no,
            inbound_line=line,
            material_code=line.material_code,
            quantity=qty, unit=line.unit, batch_no=line.batch_no,
            to_location=line.target_location,
            created_by=_user(actor),
            remark=f"{order.order_no} 收货上架")
    return line, task


def _inventory_qty(material_code, qty, unit, actual_qty=None):
    """把单据单位的数量折算成**物料基本单位**（多单位 P1，2026-11-26）。

    优先级（顺序不能反）：
      1. **实称数量**（`actual_qty`）—— 逐卷称重的真实值，最高优先。
         每卷重量不同，用主数据换算率折算会把账面越算越偏；
      2. 单位相同 → 原样；
      3. 单位不同 → 走 `common.uom.to_base`（物料表 → 全局倍数）；
      4. 物料没有档案（原料身份是字符串）→ 原样，不强行换算。

    返回 `(数量, 单位)`，单位恒为物料基本单位（或原单位）。
    """
    from mdm.models import Product

    product = Product.objects.filter(code=material_code).only("unit").first()
    base_unit = (product.unit or "").strip() if product is not None else ""

    # 1) 实称优先：它已经是基本单位数量，不再折算
    if actual_qty is not None and base_unit:
        return actual_qty, product.unit

    if product is None or not base_unit:
        return qty, unit
    if (unit or "").strip() == base_unit:
        return qty, unit

    from common.uom import to_base

    return to_base(qty, unit, product), product.unit


def receive_inbound_line_by_weights(line, weights, actor="", target_location=None):
    """逐卷称重收货（2026-11-26）：一次收货生成**一个上架任务 + 逐卷实重明细**。

    ## 为什么不是"每卷一个任务"

    `WarehouseTask` 上有约束 `uniq_open_inbound_task_per_location`：**同一货位
    未完成的入库任务只能一条**（这就是货位预占，完成/取消自动释放）。
    3 卷都上同一个货位时会当场撞约束 —— 而这条约束不能放宽：放宽等于允许
    两条任务抢同一格，货就乱了。

    物理上也确实是排队：叉车一次搬一卷，上完再搬下一卷。所以系统里就是
    **一个任务搬 N 卷**（`quantity` = N 卷），逐卷重量记在 `weights` 里，
    `actual_qty` 记实称合计 —— 库存按合计增加，追溯按明细查。

    ## 参数

    :param weights: 每卷的**实称基本单位数量**（如 [287.5, 280, 291.5]）。
       收几卷就传几个数：`qty = len(weights)`，不另外传数量 ——
       两个来源一起传一定会不一致（"收 3 卷、称了 2 个数"没人拦）。

    :return: `(line, task)`，task 是单个任务（与 `receive_inbound_line` 同形状）。
    """
    from common.models import next_no
    from wms.models import (InboundOrderLine, InboundStatus, TaskType,
                            WarehouseTask)

    weights = [Decimal(str(w or 0)) for w in (weights or [])]
    if not weights:
        raise ValueError("逐卷称重至少要有一卷的实称数量")
    if any(w <= 0 for w in weights):
        raise ValueError("每一卷的实称数量都必须大于 0 —— 0 或负数是称错或称漏了")

    qty = Decimal(len(weights))
    total = sum(weights)
    with transaction.atomic():
        line = InboundOrderLine.objects.select_for_update().select_related(
            "order").get(pk=line.pk)
        order = line.order
        if hasattr(order, 'production_request'):
            raise ValueError('生产入库申请请通过对应搬运任务确认到达。')
        if order.status not in (InboundStatus.CONFIRMED, InboundStatus.RECEIVING):
            raise ValueError(
                f"入库单 {order.order_no} 当前「{order.get_status_display()}」，"
                f"不能收货（需先确认）")
        remaining = Decimal(str(line.plan_qty)) - Decimal(str(line.received_qty))
        if qty > remaining:
            raise ValueError(
                f"{line.material_code} 应收 {line.plan_qty}、"
                f"已收 {line.received_qty}，本次 {qty} 超过剩余 {remaining}。"
                f"请减少本次卷数，或先调整单据的应收数量")

        line.received_qty = Decimal(str(line.received_qty)) + qty
        line.save(update_fields=["received_qty", "updated_at"])
        if target_location is not None:
            line.target_location = target_location
            line.save(update_fields=["target_location"])

        assert_inbound_slot_free(line.target_location, TaskType.PUTAWAY,
                                 incoming_qty=qty, incoming_unit=line.unit)

        if order.status == InboundStatus.CONFIRMED:
            order.move_to("receiving", actor)

        detail = "、".join(str(w) for w in weights)
        task = WarehouseTask.objects.create(
            task_no=next_no("WT"),
            task_type=TaskType.PUTAWAY,
            source_type="inbound_order", source_no=order.order_no,
            inbound_line=line,
            material_code=line.material_code,
            # quantity/unit 保持**单据口径**（3 卷）：入库单行的 putaway_qty
            # 要能跟 received_qty 对上，否则界面显示"收了 3 卷、上架 858.5"。
            quantity=qty, unit=line.unit,
            actual_qty=total,
            weights=[str(w) for w in weights],
            batch_no=line.batch_no,
            to_location=line.target_location,
            created_by=_user(actor),
            remark=f"{order.order_no} 收货上架（{len(weights)} 卷，逐卷实称 {detail}）")
    return line, task


def complete_warehouse_task(task, executor="", actor="", location=None,
                            ref_type=None, ref_no=None):
    """完成任务 → **这一步才写库存**。

    幂等：已经 done 的任务再完成 → 直接拒绝（不是"再加一遍"）。
    这个判据比"记得别重复调"可靠 —— 补做按钮/重试/WCS 重发都会调第二次。

    :param location: 任务没有目标货位时（立库待分配）必须在这里给
    :param ref_type/ref_no: 流水的业务来源。默认记任务号（`warehouse_task`）。
        工序完工入库传 `dispatch_step` / 派工单号 —— **保留"从派工单能查到
        库存变动"这条路**：任务号只说明"哪次执行"，派工单号才说明"哪批活"。
        改成只记任务号，现场对账就得先查任务再查派工单，多一跳。
    """
    from wms.models import (InboundOrderLine, InboundStatus, TaskStatus,
                            WarehouseTask)

    with transaction.atomic():
        task = WarehouseTask.objects.select_for_update().select_related(
            "inbound_line", "inbound_line__order").get(pk=task.pk)
        if task.status == TaskStatus.DONE:
            raise ValueError(
                f"任务 {task.task_no} 已完成，不能重复完成（库存不会再增加）")
        if task.status == TaskStatus.CANCELLED:
            raise ValueError(f"任务 {task.task_no} 已取消，不能完成")

        target = location or task.to_location
        if target is None:
            raise ValueError(
                f"任务 {task.task_no} 还没有目标货位，无法完成（立库需先分配货位）")
        if target.warehouse_id != task.inbound_line.order.warehouse_id:
            raise ValueError(
                f"目标货位 {target.code} 不在入库单的目标仓"
                f"（{task.inbound_line.order.warehouse.code}）里")

        if task.source_type == 'production_request':
            if target.warehouse.stock_owner != 'local':
                raise ValueError('外部管理的仓库不能在本地确认入账。')
            line = InboundOrderLine.objects.select_for_update().select_related('order').get(pk=task.inbound_line_id)
            order = line.order
            if not hasattr(order, 'production_request') or order.status not in (InboundStatus.CONFIRMED, InboundStatus.RECEIVING):
                raise ValueError('入库申请状态不允许确认到达。')
            if (task.material_code != line.material_code or task.batch_no != line.batch_no or task.unit != line.unit
                    or task.quantity <= 0 or task.quantity > line.plan_qty - line.received_qty):
                raise ValueError('搬运任务与申请明细不一致，请先核对。')
            from mes.receipt_applications import validate_claim_before_arrival
            if not hasattr(line, 'production_claim'):
                raise ValueError('未找到生产申请来源，请先核对。')
            validate_claim_before_arrival(line.production_claim, task.material_code)
            assert_inbound_slot_free(target, task.task_type, exclude_task=task, incoming_qty=task.quantity, incoming_unit=task.unit)
            line.received_qty += task.quantity
            line.save(update_fields=['received_qty', 'updated_at'])
            task.inbound_line = line
            if order.status == InboundStatus.CONFIRMED:
                order.move_to(InboundStatus.RECEIVING, actor)
            origin = order.production_request.work_order.wo_no
            ref_type = 'work_order' if order.source_no == origin else 'dispatch_step'
            ref_no = order.source_no

        executor = executor or task.executor or f"human:{actor or ''}"
        # 已经在执行中的任务（WCS 先 accept 再 done）不再重复流转 ——
        # 从 running 到 running 不是合法流转，但它是**正常路径**，不是错误。
        if task.status != TaskStatus.RUNNING and not task.can_move_to(
                TaskStatus.RUNNING):
            raise ValueError(
                f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                f"不能开始执行")
        if not task.started_at:
            task.started_at = timezone.now()
        task.status = TaskStatus.RUNNING
        task.executor = executor
        task.save(update_fields=["status", "executor", "started_at", "updated_at"])

        # 入库换算（2026-11-26 多单位 P1）：单据可能按**替代单位**（卷/桶）录入，
        # 而 `Inventory` 只存物料基本单位 —— 落库前折算，库存账保持单一基准。
        #
        # 为什么在**写库存这一步**而不是收单时：收货数量 `received_qty` 要与单据
        # 单位同口径（"应收 2 卷、已收 2 卷"才对得上）；只有进库存账才需要换算。
        # 早一步换会让"收了 2000 米"和"应收 2 卷"永远对不平。
        inv_qty, inv_unit = _inventory_qty(task.material_code, task.quantity,
                                           task.unit, task.actual_qty)

        # 库存 + 流水：复用 wms_service.inbound，不自己写 Inventory ——
        # 那里已经有"库存行 upsert + 流水落一条"的完整逻辑，
        # 复制一份出来早晚分叉（分叉的表现是"库存动了、流水没记"）。
        wms_service.inbound(
            material_code=task.material_code,
            location=target,
            quantity=inv_qty,
            batch_no=task.batch_no,
            material_name=(task.inbound_line.material_name
                           if task.inbound_line else ""),
            unit=inv_unit,
            # workshop 必须从**目标库位所属仓库**推导（与旧端点同一条规则）。
            # 漏传的后果不报错：库存行 workshop 为空 = "全厂共用"，
            # 车间用户从此看不到这批货 —— 少了一半数据，而账面看不出异常。
            workshop=workshop_of_location(target),
            ref_type=ref_type or "warehouse_task",
            ref_no=ref_no or task.task_no,
            operator=actor,
            remark=f"{task.get_task_type_display()}完成（{task.task_no}）")

        task.status = TaskStatus.DONE
        task.to_location = target
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "to_location", "finished_at",
                                 "updated_at"])

        line = task.inbound_line
        if line is not None:
            line.putaway_qty = Decimal(str(line.putaway_qty)) + task.quantity
            # 「这批货实际落在哪个货位」必须写回**入库单行**（用户 2026-10-31 要求：
            # 库位 ↔ 物料是双向的 —— 位置能查物料，单据也要能查到位置）。
            # 之前这一列只有种子数据在写，真实上架路径**从来不填**，
            # 于是入库单详情里"目标货位"永远是空的，而没有任何断言会红。
            #
            # 口径：**后到的覆盖先到的**。一行入库单可能被拆到多个货位（多次上架），
            # 这一列回答"最后上到哪儿"；完整的分次记录在库存流水里（写了不可变）。
            line.target_location = target
            line.save(update_fields=["putaway_qty", "target_location",
                                     "updated_at"])
            _maybe_finish_order(line.order)
    return task


def _maybe_finish_order(order):
    """全行都已上架 → 单据 done。**按行判断**，不看单据上的总数。"""
    from wms.models import InboundStatus

    lines = list(order.lines.all())
    if hasattr(order,'purchase_order') and any(l.received_qty<l.plan_qty for l in lines):
        return
    if lines and all(Decimal(str(l.putaway_qty)) >= Decimal(str(l.received_qty))
                     and Decimal(str(l.received_qty)) > 0 for l in lines):
        if order.can_move_to(InboundStatus.DONE):
            order.move_to(InboundStatus.DONE)


def receive_all_and_putaway(order, actor="", executor="",
                            ref_type=None, ref_no=None):
    """把一张入库单的**所有未收行**收货并上架 → 库存当场增加。

    ## 这是「确认入库」的唯一实现（2026-10-26）

    三个入口都走它：扫报工二维码、作业台「按单号入库」、出入库管理列表上的收货按钮。
    为什么必须合并：这三处各写一遍，早晚会出现"一处按应收收、一处按实收、
    一处忘了幂等"，而三处都**不会报错**，只是库存数不一样了。

    ## 幂等

    已收满的行跳过；全部收满时直接返回原单，不再收货（扫码页会被连点）。

    ## 为什么允许在 draft 上直接调用

    生产入库单是系统按工序配置生成的，"要不要这张单"不是人的决策 ——
    所以这里顺手把它确认掉再收货，省掉一次没有业务含义的点击。

    :return: (order, rows)；rows = [{line, qty}] 本次实际收货的行
    """
    from wms.models import InboundStatus

    rows = []
    with transaction.atomic():
        order = type(order).objects.select_for_update().get(pk=order.pk)
        if hasattr(order, 'production_request'):
            raise ValueError('生产入库申请请通过对应搬运任务确认到达。')
        if hasattr(order,'purchase_order') and order.lines.filter(received_qty__lt=F('plan_qty')).exists():
            raise ValueError('采购入库必须先在采购订单完成到货验收，不能跳过检验直接收货入库')
        if order.status == InboundStatus.DRAFT:
            confirm_inbound_order(order, actor=actor)
        for line in order.lines.all():
            pending = Decimal(str(line.plan_qty or 0)) - Decimal(
                str(line.received_qty or 0))
            if pending <= 0:
                continue
            _, task = receive_inbound_line(
                line, pending, actor=actor, target_location=line.target_location)
            complete_warehouse_task(
                task, executor=executor or f"human:{actor or ''}", actor=actor,
                ref_type=ref_type, ref_no=ref_no)
            rows.append({"line": line.pk,
                         "material": line.material_code, "qty": str(pending)})
    order.refresh_from_db()
    return order, rows


# 无批次领料的标记：写进流水 remark，让谱系查询和巡检能揪出来
NO_BATCH_NOTE = "无批次领料（追溯断点，待补批次）"


@transaction.atomic
def outbound_across(material_code, quantity, *, workshop="", unit="",
                    ref_type="", ref_no="", operator="", remark="",
                    prefer_location=None):
    """按库位**从多到少跨库位**扣减，返回 `(moves, short_qty)`。

    ## 为什么必须跨库位（2026-10-27 修）

    原来领料/倒扣都是 `Inventory.objects.filter(material_code=..).order_by(
    "-quantity").first()` —— **只取库存最大的那一个库位行**，扣不下就报
    "库存不足"。而同一批料常常散在几个库位（补料、退货、不同批次），
    实测就出现过：油墨 A-02 有 85、A-01 有 45.9，要 109 —— 报"可用 85，不够"，
    实际仓里有 130.9。表现是"明明有料却领不出来"，而人只会去催采购。

    ## 扣减顺序

    `prefer_location` 优先（通常指来源仓/工位旁的库位），其余按数量降序。
    先扣大行、再扣小行 —— 减少扣出来的碎行，账更好对。

    :return: (moves, short_qty)。short_qty > 0 表示所有库位加起来都不够。
    """
    from decimal import Decimal

    from wms.models import Inventory, StockOwner

    remaining = Decimal(str(quantity or 0))
    if remaining <= 0:
        return [], Decimal("0")

    qs = (Inventory.objects.filter(material_code=material_code, quantity__gt=0,
                                   location__warehouse__stock_owner=StockOwner.LOCAL)
          .exclude(location__status='locked')
          .exclude(location__warehouse__wtype__in=['finished', 'scrap']))
    if workshop:
        qs = qs.filter(location__warehouse__workshop__in=[workshop, ''])
    rows = list(qs.select_related("location").order_by("-quantity", "id"))
    from common.dicts import label_of
    units = {label_of('uom', unit_or_unknown(inv.unit)) for inv in rows}
    requested_unit = label_of('uom', unit) if unit else ''
    if len(units) > 1 or (requested_unit and units and requested_unit not in units):
        raise ValueError(f"物料 {material_code} 的库存单位与领料单位不一致，请核对并更正单位后再领料。")
    if prefer_location is not None:
        rows.sort(key=lambda r: (0 if r.location_id == prefer_location.pk else 1,
                                 -Decimal(str(r.quantity))))

    moves = []
    for inv in rows:
        if remaining <= 0:
            break
        # 领料批次校验（2026-11-18，ISA-95 谱系要求）。
        #
        # 根因不是"忘了填"：出库按"每条库存行的批次"各记一条流水
        # （见 WmsService.outbound），批次空 = **库存行本身没批次**。
        #
        # ## 为什么默认软标记、不硬拦
        # 硬拦的代价是停线：库存行没批次的料就领不出来，产线等料。
        # 而"没批次"是历史数据问题，不是本次领料人的错 —— 拿停线去治
        # 一个能事后补的数据问题，成本方向反了。
        # 所以默认：**放行 + 在 remark 标出"无批次领料"**，让谱系查询和
        # 日常巡检能把它揪出来（`lot_trace` 的 gaps 已经在报）。
        # 需要强硬治理时开 settings.WMS_STRICT_LOT_ISSUE = True，改为拒绝。
        if ref_type == "material_issue" and not (inv.batch_no or "").strip():
            from django.conf import settings
            if getattr(settings, "WMS_STRICT_LOT_ISSUE", False):
                raise ValueError(
                    f"物料 {material_code} 在库位 {inv.location.code} 的库存没有批次号，"
                    f"领料后无法追溯到供应商与 COA。请先补该库存行的批次再领料。")
            row_remark = f"{remark} {NO_BATCH_NOTE}" if remark else NO_BATCH_NOTE
        row_remark = remark
        have = Decimal(str(inv.quantity))
        take = min(have, remaining)
        if take <= 0:
            continue
        # ⚠ `WmsService.outbound()` **没有** `unit` 参数：出库单位由库存行
        # 自己决定（同一物料混了单位时它自己会拒）。这里传 unit 会 TypeError，
        # 而它在 try 里，表现成"库存只够 0"。
        mv = wms_service.outbound(
            material_code=material_code,
            location=inv.location,
            quantity=take,
            workshop=workshop or inv.workshop,
            ref_type=ref_type, ref_no=ref_no, operator=operator,
            remark=row_remark)
        moves.append(mv)
        remaining -= take
    return moves, remaining


def _user(actor):
    """用户名 → User 实例（后台/脚本可能没有登录用户，返回 None）。"""
    if not actor:
        return None
    from django.contrib.auth.models import User

    return User.objects.filter(username=actor).first()


# ==================== 出库单（B2） ====================
def create_outbound_order(warehouse, lines, biz_type="issue", source_no="",
                          remark="", actor=""):
    """建出库单（草稿）+ 行。``lines`` = [{material_code, plan_qty, ...}]"""
    from common.models import next_no
    from wms.models import OutboundOrder, OutboundOrderLine

    if not lines:
        raise ValueError("出库单至少要有一行")
    with transaction.atomic():
        order = OutboundOrder.objects.create(
            order_no=next_no("OUT"), biz_type=biz_type, source_no=source_no,
            warehouse=warehouse, remark=remark, created_by=_user(actor))
        for row in lines:
            if not (row.get("material_code") or "").strip():
                raise ValueError("出库行必须有物料编码")
            plan = Decimal(str(row.get("plan_qty") or 0))
            if plan <= 0:
                raise ValueError("出库计划数量必须大于 0")
            OutboundOrderLine.objects.create(
                order=order,
                material_code=row["material_code"].strip(),
                material_name=row.get("material_name", ""),
                unit=row.get("unit", "个"),
                plan_qty=plan,
                batch_no=row.get("batch_no", ""),
                from_location=row.get("from_location"))
    return order


def confirm_outbound_order(order, actor=""):
    """确认：草稿 → 已确认。**确认后才能生成拣货任务。**"""
    order.move_to("confirmed", actor)
    return order


def create_pick_tasks(order, actor=""):
    """确认后生成拣货任务。

    **一个货位 + 一个批次 = 一条任务**。行里指定了货位就照它；没指定就按最简
    FIFO 挑（同批次按库存行创建时间，再按货位编码），数量够多少就开多少条。

    为什么这里就分配、而不是等拣货时再查：
    拣货任务一旦发给执行者（人或 WCS），**货位必须是确定的** ——
    让执行者自己去"找货"等于把分配逻辑放进现场，而现场找不到时不会报错，
    只会少拣一点。
    """
    from common.models import next_no
    from wms.models import (Inventory, OutboundStatus, TaskType, WarehouseTask)

    with transaction.atomic():
        order = (type(order).objects.select_for_update()
                 .select_related("warehouse").get(pk=order.pk))
        if order.status not in (OutboundStatus.CONFIRMED,
                                OutboundStatus.PICKING):
            raise ValueError(
                f"出库单 {order.order_no} 当前「{order.get_status_display()}」，"
                f"不能生成拣货任务（需先确认）")

        created = []
        for line in order.lines.all():
            remain = Decimal(str(line.plan_qty)) - Decimal(str(line.picked_qty))
            if remain <= 0:
                continue
            allocs = _allocate(order, line, remain)
            if not allocs:
                raise ValueError(
                    f"{line.material_code} 在 {order.warehouse.name} 没有可用库存，"
                    f"无法生成拣货任务（计划 {line.plan_qty}）。"
                    f"请先补货，或改从其他有货的仓库/货位出库")
            total = sum((a[2] for a in allocs), Decimal("0"))
            if total < remain:
                raise ValueError(
                    f"{line.material_code} 可用量不足：需要 {remain}，"
                    f"仓库里只有 {total}。已中止，不会生成半套任务。"
                    f"请先补货，或指定一个有货的货位后再拣货")
            for loc, batch, qty in allocs:
                created.append(WarehouseTask.objects.create(
                    task_no=next_no("WT"),
                    task_type=TaskType.PICK,
                    source_type="outbound_order", source_no=order.order_no,
                    outbound_line=line,
                    material_code=line.material_code,
                    quantity=qty, unit=line.unit, batch_no=batch,
                    from_location=loc, to_location=None,
                    created_by=_user(actor),
                    remark=f"{order.order_no} 拣货"))
        if order.status == OutboundStatus.CONFIRMED and created:
            order.move_to("picking", actor)
    return created


def _allocate(order, line, need):
    """最简 FIFO：在出库仓里按库存行创建时间挑，凑够 need 为止。

    **本轮刻意不做**：FEFO（按效期）、库区优先级、拣货路径优化 —— 那些要等
    仓储专家给口径（C3）。这里只保证"先进先出"这一条，且写在注释里，
    免得后来人以为"已经是完整拣货策略"。

    指定了 `from_location` 或 `batch_no` 时按指定的过滤，不做跨位平衡 ——
    开单的人明确指定了，就不该替他改。
    """
    from wms.models import Inventory

    qs = (Inventory.objects
          .filter(material_code=line.material_code,
                  quantity__gt=0,
                  location__warehouse=order.warehouse)
          .select_related("location")
          .order_by("created_at", "batch_no", "location__code"))
    if line.from_location_id:
        qs = qs.filter(location_id=line.from_location_id)
    if line.batch_no:
        qs = qs.filter(batch_no=line.batch_no)

    allocs, got = [], Decimal("0")
    for inv in qs:
        if got >= need:
            break
        take = min(Decimal(str(inv.quantity)), need - got)
        if take <= 0:
            continue
        allocs.append((inv.location, inv.batch_no, take))
        got += take
    return allocs


def complete_outbound_task(task, executor="", actor=""):
    """完成拣货任务 → **校验可用量后再扣库存**。

    拒绝的情形集中在这里，因为**出库超发是货没了账还在**：
    账面看起来有货，发货会一直"成功"，直到客户收到少货。

    幂等：已 done 的任务再完成 → 拒绝（不加、也不重复扣）。
    """
    from wms.models import (Inventory, OutboundOrderLine, OutboundStatus,
                            TaskStatus, WarehouseTask)

    with transaction.atomic():
        task = WarehouseTask.objects.select_for_update().select_related(
            "outbound_line", "outbound_line__order").get(pk=task.pk)
        if task.status == TaskStatus.DONE:
            raise ValueError(
                f"任务 {task.task_no} 已完成，不能重复完成（库存不会再减少）")
        if task.status == TaskStatus.CANCELLED:
            raise ValueError(f"任务 {task.task_no} 已取消，不能完成")
        if task.from_location_id is None:
            raise ValueError(f"任务 {task.task_no} 没有来源货位，无法拣货")

        # 可用量校验：**按货位 + 物料 + 批次**算，不看仓库总量。
        # 仓库里别的位置有货，不代表这个货位能拣出来 —— 人得到现场去拿。
        qs = Inventory.objects.filter(
            material_code=task.material_code, location_id=task.from_location_id)
        if task.batch_no:
            qs = qs.filter(batch_no=task.batch_no)
        available = sum((Decimal(str(i.quantity)) for i in qs), Decimal("0"))
        if available < Decimal(str(task.quantity)):
            raise ValueError(
                f"可用量不足：货位 {task.from_location.code} 现有 {available}，"
                f"需要 {task.quantity}（{task.material_code}）。"
                f"请补货，或改从其他有货的货位拣货")

        executor = executor or task.executor or f"human:{actor or ''}"
        # 已经在执行中的任务（WCS 先 accept 再 done）不再重复流转 ——
        # 从 running 到 running 不是合法流转，但它是**正常路径**，不是错误。
        if task.status != TaskStatus.RUNNING and not task.can_move_to(
                TaskStatus.RUNNING):
            raise ValueError(
                f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                f"不能开始执行")
        task.executor = executor
        if not task.started_at:
            task.started_at = timezone.now()
        task.status = TaskStatus.RUNNING
        task.save(update_fields=["status", "executor", "started_at", "updated_at"])

        wms_service.outbound(
            material_code=task.material_code,
            location=task.from_location,
            quantity=task.quantity,
            batch_no=task.batch_no,
            workshop=workshop_of_location(task.from_location),
            ref_type="warehouse_task", ref_no=task.task_no,
            operator=actor,
            remark=f"{task.get_task_type_display()}完成（{task.task_no}）")

        task.status = TaskStatus.DONE
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "finished_at", "updated_at"])

        line = task.outbound_line
        if line is not None:
            line.picked_qty = Decimal(str(line.picked_qty)) + task.quantity
            line.save(update_fields=["picked_qty", "updated_at"])
            _maybe_finish_outbound(line.order)
    return task


def _maybe_finish_outbound(order):
    """全行都已拣够 → 单据 done。**按行判断**，不看总数。"""
    from wms.models import OutboundStatus

    lines = list(order.lines.all())
    if lines and all(Decimal(str(l.picked_qty)) >= Decimal(str(l.plan_qty))
                     and Decimal(str(l.plan_qty)) > 0 for l in lines):
        if order.can_move_to(OutboundStatus.DONE):
            order.move_to(OutboundStatus.DONE)


# ==================== 任务失败 / 改派（换货位的唯一入口） ====================
MAX_REASSIGN = 2      # 重派上限（team-lead 2026-10-18 代裁）：第 3 次失败 → 报警人工介入


def fail_warehouse_task(task, reason="", fault_code="", actor=""):
    """把任务置为失败。**WCS 只做这一件事**：上报失败 + 故障码，不改货位。

    为什么 WCS 不许自己换货位：它不知道哪些货位有空、哪些批次不许混放、
    哪些货位属于别的巷道。**它换的位置 WMS 只能无条件接受 —— 那等于把
    "任务分配"的策略权偷偷交给了设备层**，而用户口径是"WMS 管任务分配"。
    """
    from wms.models import TaskStatus, WarehouseTask

    with transaction.atomic():
        task = WarehouseTask.objects.select_for_update().get(pk=task.pk)
        if task.status == TaskStatus.DONE:
            raise ValueError(f"任务 {task.task_no} 已完成，不能标记失败")
        task.move_to(TaskStatus.FAILED, actor)
        task.fault_code = fault_code or task.fault_code
        task.remark = (f"{task.remark}；失败：{reason}"
                       f"{f'（故障码 {fault_code}）' if fault_code else ''}")[:256]
        task.save(update_fields=["remark", "fault_code", "updated_at"])
    return task


def reassign_warehouse_task(task, new_location, reason="", actor="",
                            fault_code=""):
    """WMS 改派：换目标货位 → 任务退回 pending 重新执行。

    两件事一次做完（改货位 + 退回 pending），**不留"failed 但已经换了货位"的中间态** ——
    那种中间态会让"要不要重跑"变成一个只能靠人记的问题。

    重派上限 2 次：第 3 次失败说明这个货位/这条路径有系统性问题，
    再自动重试只是把人工介入往后拖，同时把现场搞得越来越乱。
    """
    from wms.models import (Location, TaskReassignLog, TaskStatus, WarehouseTask)

    with transaction.atomic():
        task = WarehouseTask.objects.select_for_update().get(pk=task.pk)
        if task.status == TaskStatus.DONE:
            raise ValueError(f"任务 {task.task_no} 已完成，不能改派")
        if task.task_type not in ("putaway", "pick", "move", "replenish"):
            raise ValueError(f"任务类型 {task.task_type} 不支持改派")

        attempts = task.reassign_logs.count()
        if attempts >= MAX_REASSIGN:
            raise ValueError(
                f"任务 {task.task_no} 已改派 {attempts} 次（上限 {MAX_REASSIGN}），"
                f"不再自动重派 —— 请人工排查该货位/设备")

        new_location = Location.objects.get(pk=new_location.pk)
        wh_id = _task_warehouse_id(task)
        if wh_id is not None and new_location.warehouse_id != wh_id:
            raise ValueError(
                f"新货位 {new_location.code} 不在任务所属仓里"
                f"（任务所属仓 id={wh_id}）")

        # 改派会改 `to_location`（pick 除外），所以这里同样可能把两条未完成
        # 入库任务挤到同一个格子上 —— **这是第三条撞位子的入口**，
        # 和前两条（收货、移库确认）一样必须查。
        # `exclude_task=task` 不能省：改派到"原货位"是合法操作（比如设备故障
        # 后原地重试），不排除自己就会被自己挡住，报"已被任务自己占用"。
        if task.task_type != "pick":
            assert_inbound_slot_free(new_location, task.task_type,
                                     exclude_task=task)

        TaskReassignLog.objects.create(
            task=task, attempt=attempts + 1,
            old_location=task.to_location or task.from_location,
            new_location=new_location, reason=reason,
            # 没显式传就沿用任务上记的最近故障码 —— 否则留痕里会少掉
            # "这次为什么改派"的那一半信息，而它恰恰是最需要复核的
            fault_code=fault_code or task.fault_code,
            created_by=_user(actor))
        if task.task_type == "pick":
            task.from_location = new_location
        else:
            task.to_location = new_location
        # 状态机允许 failed → pending；如果本来就是 pending（还没执行就改派）也合法
        if task.status != TaskStatus.PENDING:
            if not task.can_move_to(TaskStatus.PENDING):
                raise ValueError(
                    f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                    f"不能退回待执行")
            task.move_to(TaskStatus.PENDING, actor, save=False)
        task.executor = ""
        task.save(update_fields=["from_location", "to_location", "status",
                                 "executor", "updated_at"])
    return task


# ==================== 移库单（B3） ====================
def create_transfer_order(from_warehouse, to_warehouse, lines, source_no="",
                          remark="", actor=""):
    """建移库单（草稿）+ 行。两端货位都由人指定。"""
    from common.models import next_no
    from wms.models import TransferOrder, TransferOrderLine

    if not lines:
        raise ValueError("移库单至少要有一行")
    with transaction.atomic():
        order = TransferOrder.objects.create(
            order_no=next_no("TR"), source_no=source_no,
            from_warehouse=from_warehouse, to_warehouse=to_warehouse,
            remark=remark, created_by=_user(actor))
        for row in lines:
            if not (row.get("material_code") or "").strip():
                raise ValueError("移库行必须有物料编码")
            plan = Decimal(str(row.get("plan_qty") or 0))
            if plan <= 0:
                raise ValueError("移库计划数量必须大于 0")
            src, dst = row.get("from_location"), row.get("to_location")
            if src is None or dst is None:
                # 移库是"从 A 搬到 B"，两端必须明确 —— 让系统猜一端就是让现场找货
                raise ValueError("移库行必须同时提供移出货位和移入货位")
            if src.warehouse_id != from_warehouse.pk:
                raise ValueError(f"移出货位 {src.code} 不在移出仓")
            if dst.warehouse_id != to_warehouse.pk:
                raise ValueError(f"移入货位 {dst.code} 不在移入仓")
            TransferOrderLine.objects.create(
                order=order,
                material_code=row["material_code"].strip(),
                material_name=row.get("material_name", ""),
                unit=row.get("unit", "个"),
                plan_qty=plan, batch_no=row.get("batch_no", ""),
                from_location=src, to_location=dst)
    return order


def confirm_transfer_order(order, actor=""):
    order.move_to("confirmed", actor)
    return order


def create_move_tasks(order, actor=""):
    """确认后生成移库任务（task_type='move'，两端货位照单据）。"""
    from common.models import next_no
    from wms.models import TaskType, TransferStatus, WarehouseTask

    with transaction.atomic():
        order = (type(order).objects.select_for_update().get(pk=order.pk))
        if order.status not in (TransferStatus.CONFIRMED, TransferStatus.MOVING):
            raise ValueError(
                f"移库单 {order.order_no} 当前「{order.get_status_display()}」，"
                f"不能生成移库任务（需先确认）")
        created = []
        for line in order.lines.all():
            remain = Decimal(str(line.plan_qty)) - Decimal(str(line.moved_qty))
            if remain <= 0:
                continue
            # 移库的**目标端**同样构成预占（货要落到 dst 上），所以也要查。
            # 移库单一行都不许放过：一张单三行、第二行撞位子时，第一行已经
            # 建的任务靠 transaction.atomic 一起回滚 —— 不会留下半套任务。
            assert_inbound_slot_free(line.to_location, TaskType.MOVE,
                                     incoming_qty=remain,
                                     incoming_unit=line.unit)
            created.append(WarehouseTask.objects.create(
                task_no=next_no("WT"), task_type=TaskType.MOVE,
                source_type="transfer_order", source_no=order.order_no,
                transfer_line=line,
                material_code=line.material_code, quantity=remain,
                unit=line.unit, batch_no=line.batch_no,
                from_location=line.from_location, to_location=line.to_location,
                created_by=_user(actor),
                remark=f"{order.order_no} 移库"))
        if order.status == TransferStatus.CONFIRMED and created:
            order.move_to("moving", actor)
    return created


def complete_move_task(task, executor="", actor=""):
    """完成移库任务：**一次事务里先出后入**，只回写已移库数量。

    为什么用 `wms_service.transfer` 而不是自己写两条库存：
    移库是"同一次事务里出和入"，中途失败必须整体回滚 ——
    先出库成功、再入库失败，货就凭空消失了（账面两个货位都没了）。
    这个方法内部已经是同一个事务。
    """
    from wms.models import (Inventory, TaskStatus, TransferStatus,
                            WarehouseTask)

    with transaction.atomic():
        task = WarehouseTask.objects.select_for_update().select_related(
            "transfer_line", "transfer_line__order").get(pk=task.pk)
        if task.status == TaskStatus.DONE:
            raise ValueError(
                f"任务 {task.task_no} 已完成，不能重复完成（库存不会再变动）")
        if task.status == TaskStatus.CANCELLED:
            raise ValueError(f"任务 {task.task_no} 已取消，不能完成")
        if task.from_location_id is None or task.to_location_id is None:
            raise ValueError(f"任务 {task.task_no} 缺移出/移入货位，无法移库")

        if task.transfer_line_id and hasattr(task.transfer_line, 'production_claim'):
            from mes.receipt_applications import validate_claim_before_arrival
            if task.transfer_line.order.status not in (TransferStatus.CONFIRMED, TransferStatus.MOVING):
                raise ValueError('生产转库申请已取消或状态已变化，请先核对。')
            validate_claim_before_arrival(task.transfer_line.production_claim, task.material_code)

        qs = Inventory.objects.filter(material_code=task.material_code,
                                      location_id=task.from_location_id)
        if task.batch_no:
            qs = qs.filter(batch_no=task.batch_no)
        available = sum((Decimal(str(i.quantity)) for i in qs), Decimal("0"))
        if available > 0:
            from common.dicts import label_of
            source_unit = wms_service.source_unit(task.material_code, task.from_location, task.batch_no)
            if label_of("uom", unit_or_unknown(source_unit)) != label_of("uom", unit_or_unknown(task.unit)):
                raise ValueError("移库任务的单位与来源库存单位不一致，请先核对。")
        if available < Decimal(str(task.quantity)):
            raise ValueError(
                f"可用量不足：货位 {task.from_location.code} 现有 {available}，"
                f"需要 {task.quantity}（{task.material_code}）")

        executor = executor or task.executor or f"human:{actor or ''}"
        # 已经在执行中的任务（WCS 先 accept 再 done）不再重复流转 ——
        # 从 running 到 running 不是合法流转，但它是**正常路径**，不是错误。
        if task.status != TaskStatus.RUNNING and not task.can_move_to(
                TaskStatus.RUNNING):
            raise ValueError(
                f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                f"不能开始执行")
        task.executor = executor
        if not task.started_at:
            task.started_at = timezone.now()
        task.status = TaskStatus.RUNNING
        task.save(update_fields=["status", "executor", "started_at", "updated_at"])

        wms_service.transfer(
            material_code=task.material_code,
            from_location=task.from_location,
            to_location=task.to_location,
            quantity=task.quantity,
            batch_no=task.batch_no,
            operator=actor,
            remark=f"移库完成（{task.task_no}）")

        task.status = TaskStatus.DONE
        task.finished_at = timezone.now()
        task.save(update_fields=["status", "finished_at", "updated_at"])

        line = task.transfer_line
        if line is not None:
            line.moved_qty = Decimal(str(line.moved_qty)) + task.quantity
            line.save(update_fields=["moved_qty", "updated_at"])
            lines = list(line.order.lines.all())
            if all(Decimal(str(l.moved_qty)) >= Decimal(str(l.plan_qty))
                   and Decimal(str(l.plan_qty)) > 0 for l in lines):
                if line.order.can_move_to(TransferStatus.DONE):
                    line.order.move_to(TransferStatus.DONE, actor)
    return task


# ==================== 派任务给设备（E1） ====================
def can_assign_task_to_equipment(task):
    from wms.models import TaskStatus
    production_transfer = (task.source_type == 'transfer_order' and task.transfer_line_id
                           and hasattr(task.transfer_line.order, 'production_request'))
    return bool(task.status == TaskStatus.PENDING and not task.executor
                and task.source_type != 'production_request' and not production_transfer)


def assign_task_to_equipment(task, equipment_code, operator=""):
    """把一条 pending 任务派给某台 WCS 设备。

    **wms 不认识 wcs 的模型** —— 设备是否存在、是否启用，由调用方先问
    `wcs.services.get_active_equipment(code)`，通过了再把 code 传进来。
    这里只校验"任务本身能不能被派"。

    为什么不让 wms 依赖 wcs 的任何模型：一旦互相引用，两个 app 就变成
    "必须一起部署、一起改"的一个泥球；而拆分的目的正是设备层换代时业务层不用动。
    设备在 wms 这一侧的表示就是 `executor='wcs:<编号>'` 这个字符串协议。
    """
    from wms.models import TaskStatus, WarehouseTask

    if not (equipment_code or "").strip():
        raise ValueError("派工必须指定设备编号")

    with transaction.atomic():
        task = WarehouseTask.objects.select_for_update().get(pk=task.pk)
        if (task.source_type == 'production_request' or
                (task.source_type == 'transfer_order' and task.transfer_line_id and
                 hasattr(task.transfer_line.order, 'production_request'))):
            # 自由文本取货位置并非设备站点码；真实设备派发需等南向站点映射与身份校验完成。
            raise ValueError('设备站点映射尚未配置，暂不能派给设备；请使用人工搬运。')
        if task.status != TaskStatus.PENDING:
            # 已派过的不许重复派：重复派会让两台设备各跑一遍同一个任务，
            # 而两边都成功 → 库存加两次
            raise ValueError(
                f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                f"只有待执行的任务可以派工")
        if task.executor:
            raise ValueError("任务已被接管，请刷新后核对执行者")
        task.executor = f"wcs:{equipment_code.strip()}"
        task.move_to(TaskStatus.ASSIGNED, operator, save=False)
        task.save(update_fields=["status", "executor", "updated_at"])
    return task


# ==================== 盘点 ====================
def create_stock_count(warehouse, scope="full", locations=None, remark="",
                       actor=""):
    """建盘点单，并**按账面库存自动带出明细行**。

    为什么要自动带出：一次全盘可能几百上千行，让仓管手工敲是纯粹浪费 ——
    而且手工敲的那份"账面数"永远不可能是准的（他会照着自己的印象填）。
    账面数只能由系统在**建单那一刻**从 `Inventory` 抄下来，
    之后即使库存再变动，这张单记的仍是"盘点开始时账上是多少"。

    :param locations: 可选，限定盘哪些货位（抽盘/动碰盘用）；None = 整个仓
    """
    from common.models import next_no
    from wms.models import (CountScope, CountStatus, Inventory, StockCount,
                            StockCountLine)

    if scope not in CountScope.values:
        raise ValueError(f"盘点范围只能是 {CountScope.values}，收到 {scope}")
    with transaction.atomic():
        count = StockCount.objects.create(
            count_no=next_no("CK"), warehouse=warehouse, scope=scope,
            status=CountStatus.DRAFT, remark=remark,
            created_by=actor_obj(actor))

        inv_qs = Inventory.objects.filter(location__warehouse=warehouse)
        if locations is not None:
            ids = [getattr(x, "pk", x) for x in locations]
            if not ids:
                raise ValueError(
                    "指定的盘点范围里没有货位 —— 抽盘/动碰盘必须给出至少一个货位")
            inv_qs = inv_qs.filter(location_id__in=ids)

        rows = [
            StockCountLine(
                count=count,
                location_id=inv.location_id,
                material_code=inv.material_code,
                material_name=inv.material_name,
                batch_no=inv.batch_no,
                book_qty=inv.quantity,
                unit=inv.unit,
            )
            for inv in inv_qs.order_by("location__code", "material_code",
                                       "batch_no")
        ]
        StockCountLine.objects.bulk_create(rows)
    return count


def actor_obj(username):
    """用户名 → User 实例（留痕用）。取不到就 None，不阻断业务。"""
    from django.contrib.auth.models import User

    if not username:
        return None
    return User.objects.filter(username=username).first()


def record_count_line(line, counted_qty, counted_by="", remark="", actor=""):
    """填一行实盘数（可分批填，未填的保持空）。

    `diff_qty` 在这里算好存下来，而不是每次查询时算 —— 过账要看它，
    报表也要看它；算两遍就有两处可能算错（尤其"未盘"那行）。
    """
    from decimal import Decimal

    from django.utils import timezone

    from wms.models import CountStatus

    if line.count.status == CountStatus.POSTED:
        raise ValueError(
            f"盘点单 {line.count.count_no} 已过账，明细不可再修改"
            f"（已过账的差异已经变成库存流水，改它等于篡改历史）")
    if counted_qty is not None and Decimal(str(counted_qty)) < 0:
        raise ValueError("实盘数量不能为负；盘亏请填比账面小的正数")

    line.counted_qty = (None if counted_qty is None
                        else Decimal(str(counted_qty)))
    line.diff_qty = (None if line.counted_qty is None
                     else line.counted_qty - line.book_qty)
    line.counted_at = timezone.now() if counted_qty is not None else None
    line.counted_by = counted_by or actor
    if remark:
        line.remark = remark
    line.save(update_fields=["counted_qty", "diff_qty", "counted_at",
                             "counted_by", "remark", "updated_at"])
    return line


def start_stock_count(count, actor=""):
    from django.utils import timezone

    from wms.models import CountStatus

    count.move_to(CountStatus.COUNTING, actor=actor)
    if count.started_at is None:
        count.started_at = timezone.now()
        count.save(update_fields=["started_at", "updated_at"])
    return count


def finish_stock_count(count, actor=""):
    """盘点完成 → 待审核。

    允许"只盘了一部分"：实盘为空的明细行不进差异统计，也不会被过账调整。
    但**一行都没盘**的单不允许提交 —— 那种单过账等于"什么都不改却把状态推到最后"，
    看起来像盘过了，实际什么都没核。
    """
    from django.utils import timezone

    from wms.models import CountStatus

    if not count.lines.filter(counted_qty__isnull=False).exists():
        raise ValueError(
            f"盘点单 {count.count_no} 还没有任何一行填了实盘数量，不能提交审核。"
            f"请至少盘一行（未盘的行不会参与过账调整）。")
    count.move_to(CountStatus.REVIEW, actor=actor)
    count.finished_at = timezone.now()
    count.save(update_fields=["finished_at", "updated_at"])
    return count


def post_stock_count(count, actor=""):
    """过账：按差异生成库存调整流水（**事务内，全成或全不成**）。

    三条硬约束：
      1. 只允许从「待审核」过账（见 COUNT_TRANSITIONS 的注释）——
         必须先有人看过差异，否则一次点击就把账改成实物数。
      2. 每一行调整都用 `wms_service.inbound/outbound`（不直接改 Inventory）：
         那样才会留下 `StockMovement` 流水；直接改库存会得到"账变了但没有凭据"，
         对账时无法解释差异来自哪里。
      3. 整单一个事务：任何一行失败（比如盘亏超过现存量）就整单回滚，
         不允许"改了一半"—— 半张盘点单过账后，账面既不是旧数也不是新数。
    """
    from decimal import Decimal

    from wms.models import CountStatus

    if count.status != CountStatus.REVIEW:
        raise ValueError(
            f"盘点单 {count.count_no} 当前是「{count.get_status_display()}」，"
            f"只有「待审核」的盘点单能过账。请先完成盘点并提交审核。"
            f"（过账会改账面库存，必须经过人工确认这一步）")

    moved = 0
    with transaction.atomic():
        for line in (count.lines.select_for_update()
                     .select_related("location")):
            if line.counted_qty is None:
                continue          # 未盘的行不参与调整
            diff = Decimal(str(line.counted_qty)) - Decimal(str(line.book_qty))
            if diff == 0:
                continue
            if diff > 0:
                wms_service.inbound(
                    line.material_code, line.location, diff,
                    batch_no=line.batch_no, material_name=line.material_name,
                    unit=line.unit, ref_type="stock_count",
                    ref_no=count.count_no, operator=actor,
                    remark=f"盘点盘盈（{count.get_scope_display()}）")
            else:
                # ⚠ outbound 的签名没有 material_name / unit（它按库存行取），
                # 多传会 TypeError —— 这里只传它接受的参数
                wms_service.outbound(
                    line.material_code, line.location, -diff,
                    batch_no=line.batch_no, ref_type="stock_count",
                    ref_no=count.count_no, operator=actor,
                    remark=f"盘点盘亏（{count.get_scope_display()}）")
            moved += 1

        count.move_to(CountStatus.POSTED, actor=actor)
    count.refresh_from_db()
    return count, moved


# ==================== 立库库位重建（seed 命令与 apply 接口共用的**唯一实现**）===
#
# ## 为什么这一段必须只有一个实现
#
# "按参数生成库位"这件事有两个入口：
#   · 命令行 `manage.py seed_asrs_locations`（装机、造数）
#   · 接口 `POST /api/v1/wms/asrs/racks/<pk>/apply/`（现场改完参数后重建）
#
# 两处各写一遍遍历逻辑，是本项目反复踩的那个坑的完美版本：**两份都会跑通**，
# 只在"改了参数之后"分叉 —— 命令行按新参数建了一套、接口按另一套删，
# 或者两边的 `location_code()` 参数顺序不同（row/col/layer/depth 四个都是小整数，
# 传错顺序不报错，只会把库位建到错误的位置）。
#
# ## 铁律：参数变更**绝不许静默让已有库位失联**
#
# 改 `cols` 13→14 之后，库里 520 行库位并不自动变成 560 行。剩下那些
# 对不上新几何的格子会怎样？三种可能，只有一种是可接受的：
#
#   ✗ 悄悄留着     → 图上没有它（网格按新参数画）、库里却有它，
#                    库存可能正压在这些"图上不存在"的格子上一辈子没人发现。
#   ✗ 悄悄删掉     → 库存被连带清空。`Inventory.location` 是 PROTECT，
#                    删不动时会 500 —— 那是运气；换个 FK 就真删了。
#   ✓ 先算清楚再动手 → 新增/删除/保持三类摆出来给人看，有货的一律不删。
#
# 所以本段的分工是：`asrs_location_diff()` 只算不写（纯读），
# `sync_asrs_locations()` 才写，而且写之前先过库存闸门。
#
# ⚠ `Inventory.location` / `WarehouseTask.from_location` / `StockCountLine.location`
#   全是 `on_delete=PROTECT` —— 这不是巧合，是"库位是事实记录的锚点"这个口径的
#   代码表达。本段删库位时**绝不**先删引用再删库位（那等于绕过 PROTECT 自己造
#   CASCADE）。删不动就报出来让人清，这是 `mdm/zone_views.py` 删区的同一条铁律。

#: 报告里每类最多带多少个 code 样本。为什么不是全部：A 库改参数可能一次动 520 个，
#: 全量塞进响应既没人看得完，也会让一次 409 的响应体涨到几十 KB。
#: 要全量清单的话，接口另给计数 —— 计数足以判断"要不要继续做"。
DIFF_SAMPLE = 20


class AsrsLocationsInUse(Exception):
    """要删的库位里还有库存（或仍被单据引用）→ 拒绝重建。

    为什么抛异常而不是返回 False：调用方（命令 / 接口）需要拿到**哪些** code
    被挡住了才能告诉用户去清货。返回布尔会把这份清单丢掉，
    于是用户只看到"操作失败"，不知道该清哪个格口。
    """

    def __init__(self, blocked, message=""):
        #: ``{code: 原因}`` —— 原因要具体到"有货 12 个"还是"还有 3 条任务引用"
        self.blocked = dict(blocked)
        if not message:
            sample = "、".join(list(self.blocked)[:10])
            message = (f"{len(self.blocked)} 个库位不能删除：{sample}"
                       f"{'…' if len(self.blocked) > 10 else ''}。"
                       f"请先清空这些格口的库存（或处理引用它的单据）再重建。")
        super().__init__(message)


def asrs_planned_codes(rack):
    """一座库按参数应有的库位：``code -> (row, col, layer, depth)``。

    遍历顺序 row → col → layer → depth，与 `asrs_params.js::slotGrid()` 的
    键生成顺序不同但**结果集合相同**；这里只要集合，顺序不影响任何判据。
    """
    from .asrs_spec import location_code

    from .asrs_slot_exclusions import validate_exclusions

    excluded = {tuple(coord) for coord in validate_exclusions(
        rack.get('excluded_slots', []), int(rack['rows']), int(rack['cols']),
        int(rack['levels']), int(rack['depths']))}
    out = {}
    for row in range(1, int(rack["rows"]) + 1):
        for col in range(1, int(rack["cols"]) + 1):
            for layer in range(1, int(rack["levels"]) + 1):
                for depth in range(1, int(rack["depths"]) + 1):
                    if (row, col, layer, depth) in excluded:
                        continue
                    out[location_code(rack["zone"], row, col, layer, depth)] = (
                        row, col, layer, depth)
    return out


def asrs_location_diff(rack, warehouse=None):
    """目标集合 vs 库里现状 → ``(add, remove, keep, unattributed)``。**只读，不写库。**

    | 分类 | 判据 | 后续动作 |
    |---|---|---|
    | add | 参数里有、库里没有 | 批量建 |
    | remove | 库里这个库/这个分区有、参数里没有 | 清货后可删 |
    | keep | 两边都有 | 不动（只回填空的 library） |
    | unattributed | 同分区但**归属是别的库或未知** | **只报告，绝不自动删** |

    为什么 `unattributed` 要单独一类而不是并进 `remove`：
    `Location.library` 为空表示"归属未知"（迁移当时刻意不回填，见模型注释）。
    把一批"归属未知"的行按 A 库的参数删掉，就是**替人做了一次归属判断** ——
    万一它们其实是 B 库的（编码前缀撞了），删掉就再也说不清原来有什么。
    所以这类只列清单，等人确认。

    为什么 ``existing`` 按**仓库全量**读、而删除候选再按 ``zone`` 筛：
    编码首段就是分区（`A-01-01-01-01`），所以全量读不会误判"已存在"；
    但真去删的时候必须限定本库本分区，否则一次 apply 可能删到隔壁库的格子。
    窄一点只会少删，不会多删 —— 这个方向必须选对。
    """
    from .models import Location, Warehouse

    planned = asrs_planned_codes(rack)
    add, remove, keep, unattributed = {}, {}, {}, {}

    wh = warehouse if warehouse is not None else Warehouse.objects.filter(
        code=rack["_warehouse"]).first()
    if wh is None:
        # 仓库还没建（全新库 / dry-run）→ 目标集合全部算新增。不查库也查不到。
        return dict(planned), remove, keep, unattributed

    # 一次读回该仓全部库位（A+B+四向几千行，一次查询；逐条查是几千次往返）
    existing = {loc.code: loc for loc in Location.objects.filter(warehouse=wh)}

    for code, coord in planned.items():
        if code in existing:
            keep[code] = coord
        else:
            add[code] = coord

    for code, loc in existing.items():
        if code in planned:
            continue
        if loc.zone != rack["zone"]:
            # 别的分区（别的库 / 平库库位）不归本库管
            continue
        if loc.library == rack["library"]:
            remove[code] = (loc.row, loc.col, loc.layer, loc.depth)
        else:
            unattributed[code] = (loc.library or "", loc.zone)
    return add, remove, keep, unattributed


def _asrs_blocked_reasons(warehouse, codes):
    """这些 code 里哪些动不了、为什么。``{code: 原因}``（空 = 都能删）。

    两道理由：
      · **有货**（`Inventory.quantity > 0`）—— 业务上不许删，让人先清库；
      · **还有库存行** —— 即使数量是 0，`Inventory.location` 是 PROTECT，
        删库位会被数据库拒。这种情况也要提前说清楚，而不是等 ProtectedError 冒成 500。
    """
    from django.db.models import Sum

    from .models import Inventory, Location, WarehouseTask
    from django.db.models import Q

    if not codes:
        return {}
    # 一次任务查询含两组 IN 参数。分批避免较低数据库参数上限，且保持整批阻断。
    if len(codes) > 400:
        codes = list(codes)
        result = {}
        for start in range(0, len(codes), 400):
            result.update(_asrs_blocked_reasons(warehouse, codes[start:start + 400]))
        return result
    rows = (Inventory.objects
            .filter(location__warehouse=warehouse, location__code__in=list(codes))
            .values("location__code")
            .annotate(total=Sum("quantity")))
    out = {}
    for row in rows:
        code, total = row["location__code"], row["total"] or 0
        if total > 0:
            out[code] = f"仍有库存 {total}，请先出库/移库清空"
        else:
            out[code] = "仍有库存记录（数量为 0），库位被库存行引用不能删"
    # 任务的起点和终点均为 PROTECT；预览阶段就指出引用，避免应用时才失败。
    tasks = WarehouseTask.objects.filter(
        Q(from_location__warehouse=warehouse, from_location__code__in=codes)
        | Q(to_location__warehouse=warehouse, to_location__code__in=codes)
    ).values_list("from_location__code", "from_location__warehouse_id",
                  "to_location__code", "to_location__warehouse_id")
    for from_code, from_wh, to_code, to_wh in tasks:
        for code, wh_id in ((from_code, from_wh), (to_code, to_wh)):
            if wh_id == warehouse.pk and code in codes:
                out.setdefault(code, "仍有关联仓库任务，不能删除库位")
    # 单据、库存流水及盘点记录也可能保护库位，预览与实际删除应一致。
    from django.db.models import PROTECT, RESTRICT
    from django.conf import settings
    for relation in Location._meta.related_objects:
        if relation.on_delete not in (PROTECT, RESTRICT) or relation.related_model in (Inventory, WarehouseTask):
            continue
        if relation.related_model._meta.label_lower == 'wms.asrslocationdamage' and not getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
            continue
        field = relation.field.name
        referenced = relation.related_model.objects.filter(**{
            field + '__warehouse': warehouse, field + '__code__in': codes,
        }).values_list(field + '__code', flat=True).distinct()
        for code in referenced:
            out.setdefault(code, '仍有关联业务单据或库存流水，不能删除库位')
    return out


def sync_asrs_locations(racks, *, apply=True, delete_removed=False,
                        guard_inventory=True):
    """按参数把库位主数据对齐到目标集合。**seed 命令与 apply 接口都调它。**

    :param racks: `iter_racks()` 产出的 rack dict（必须带 `_warehouse`）
    :param apply: False = 只算不写（dry-run），**绝不落任何一行**
    :param delete_removed: 参数外的库位要不要删。命令侧永远是 False
        （原行为：只报告不删），接口 apply 传 True（用户明确要"按新参数重建"）
    :param guard_inventory: 删之前是否过库存闸门。命令侧 False（它不删）；
        接口侧 True —— **这一项是"绝不静默让库存失联"的开关，不要在图省事时关掉**
    :return: 报告 dict（见函数末尾的键说明），**数字全是实际发生的**

    ## dry-run 也绝不建仓库
    原命令的注释写着"预览把库建出来，等于看一眼就改了数据"。这条口径原样保留：
    ``apply=False`` 时仓库不存在就当作空的，只报告"apply 时会新建"。
    """
    from django.db import transaction
    from django.db.models import ProtectedError

    from .models import Location, Warehouse

    report = {
        "apply": bool(apply), "delete_removed": bool(delete_removed),
        "racks": [],
        "created": 0, "existed": 0, "backfilled": 0, "deleted": 0,
        "total_plan": 0, "blocked": {},
    }

    with transaction.atomic():
        for rack in racks:
            item = {
                "library": rack["library"], "zone": rack["zone"],
                "short": rack.get("short", ""),
                # 仓库归属是常量事实（三座库同属一个 asrs 仓），带出来只为打印，
                # 不是为了让人以为"每座库能各配一个仓"。
                "warehouse": rack["_warehouse"],
                "warehouse_name": rack["_warehouse_name"],
                "cols": rack["cols"], "rows": rack["rows"],
                "depths": rack["depths"], "levels": rack["levels"],
                "planned": int(rack["rows"]) * int(rack["cols"])
                           * int(rack["depths"]) * int(rack["levels"]),
                "warehouse_created": False, "warehouse_missing": False,
                "warehouse_warning": "",
                "created": 0, "deleted": 0, "existed": 0, "backfilled": 0,
                "conflicts": [],
            }

            wh = None
            if apply:
                wh, wh_created = Warehouse.objects.get_or_create(
                    code=rack["_warehouse"],
                    defaults={"name": rack["_warehouse_name"], "wtype": "asrs"})
                item["warehouse_created"] = wh_created
                if not wh_created and wh.wtype != "asrs":
                    # 类型不对不改（改类型会改变"该不该生成搬运任务"的整套逻辑）
                    item["warehouse_warning"] = (
                        f"{wh.code} 已存在但类型是 {wh.wtype}，未改动")
            else:
                # dry-run **绝不建仓库**：预览把库建出来，等于"看一眼就改了数据"。
                # 仓库不存在时下面按"全部都是新增"算（那正是 apply 会做的事）。
                wh = Warehouse.objects.filter(code=rack["_warehouse"]).first()
                item["warehouse_missing"] = wh is None

            add, remove, keep, unattributed = asrs_location_diff(rack, wh)
            # 规则网格中的物理缺口不计入目标库位数。
            item['planned'] = len(add) + len(keep)

            # 一次读回"要保留的那些"库位 —— 冲突检测与 library 回填都用它。
            # ⚠ 不要为每条库位单独查一次：A 库 520 条 = 520 次往返，
            #   而这条路径在"改完参数点重建"时是同步执行的。
            kept_locs = {}
            if wh is not None and keep:
                kept_locs = {loc.code: loc for loc in Location.objects.filter(
                    warehouse=wh, code__in=list(keep))}

            # ---- 冲突检测（只报告，不覆盖）----
            # 已有库位的四列与参数不符，可能是人调过（锁定/备用格口），
            # 机器没有资格替人决定；但必须让人看见，否则"改完参数没生效"永远查不出来。
            for code, loc in kept_locs.items():
                now = (loc.row, loc.col, loc.layer, loc.depth)
                if now != tuple(keep[code]):
                    item["conflicts"].append(
                        f"{wh.code}/{code}：库里是 {'-'.join(str(x) for x in now)}，"
                        f"参数是 {'-'.join(str(x) for x in keep[code])}")

            # 同编码但属于其他立库不能视为本库已建，不能回填或覆盖。
            ownership_blocked = {code: '库位编码已属于其他立库，请更换编码前缀'
                                 for code, loc in kept_locs.items()
                                 if loc.library and loc.library != rack['library']}
            if apply and ownership_blocked:
                raise AsrsLocationsInUse(ownership_blocked, '库位编码与其他立库冲突，未执行任何更改')
            # ---- 库存闸门（删之前，且在**任何写入之前**）----
            blocked = dict(ownership_blocked)
            if delete_removed and guard_inventory and wh is not None:
                blocked.update(_asrs_blocked_reasons(wh, remove))
                if apply and blocked:
                    # 一有货就整体放弃：不做"删一半留一半"——
                    # 半套几何比整套旧几何更难解释，而且用户会以为操作成功了。
                    raise AsrsLocationsInUse(blocked)

            # ---- 写 ----
            if apply and add:
                Location.objects.bulk_create([
                    Location(warehouse=wh, code=code, zone=rack["zone"],
                             # library 是"哪座立库"的区分器，唯一约束含它。
                             # 不填会让 A 库与 B 库的同号坐标互相冲突。
                             library=rack["library"],
                             row=coord[0], col=coord[1],
                             layer=coord[2], depth=coord[3],
                             status="free")
                    for code, coord in add.items()], batch_size=1000)
                item["created"] = len(add)
            elif not apply:
                item["created"] = len(add)          # dry-run：报告"将新建"

            if apply and kept_locs:
                # 老库位的 library 是空（= 归属未知）**必须补**：
                # 视图按 library 过滤，空值会让这些格口"数据在、图上没有"。
                # 只填空值，不动已有人工设定（回填的过滤条件里带 library=""）。
                backfill = [c for c, loc in kept_locs.items() if not loc.library]
                if backfill:
                    Location.objects.filter(
                        warehouse=wh, code__in=backfill, library=""
                    ).update(library=rack["library"])
                    item["backfilled"] = len(backfill)

            if delete_removed and remove:
                deletable = [c for c in remove if c not in blocked]
                if apply and deletable:
                    try:
                        n, _ = (Location.objects
                                .filter(warehouse=wh, library=rack["library"],
                                        zone=rack["zone"], code__in=deletable)
                                .delete())
                        item["deleted"] = n
                    except ProtectedError as e:
                        # 还有单据（任务/盘点行/移库行）引用这些库位。
                        # **不绕过** PROTECT（绕过等于自己造一套 CASCADE），
                        # 转成"哪些被挡住了"的清单往上抛。
                        refs = {f"{obj.code}": "仍被单据引用（任务/盘点/移库）"
                                for obj in getattr(e, "protected_objects", [])}
                        raise AsrsLocationsInUse({**blocked, **refs}) from e
                elif not apply:
                    item["deleted"] = len(deletable)     # dry-run：报告"将删除"
                if blocked:
                    report["blocked"].update(dict(blocked))

            item.update({
                "add": len(add), "remove": len(remove), "keep": len(keep),
                "unattributed": len(unattributed),
                "add_codes": sorted(add)[:DIFF_SAMPLE],
                "remove_codes": sorted(remove)[:DIFF_SAMPLE],
                "keep_codes": sorted(keep)[:DIFF_SAMPLE],
                "unattributed_codes": sorted(unattributed)[:DIFF_SAMPLE],
                "blocked_codes": sorted(blocked)[:DIFF_SAMPLE],
            })
            item["existed"] = len(keep)
            report["racks"].append(item)
            report["total_plan"] += item["planned"]
            for key in ("created", "existed", "backfilled", "deleted"):
                report[key] += item[key]
    return report
