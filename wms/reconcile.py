"""库存单位治理：对账报告 + 单位更正（**只补更正流水，不 UPDATE 原行**）。

## 这份报告回答三个问题

① **按 `(物料, 批次, 库位, 单位)` 分组求和，与库存行对得上吗？**
   —— 对不上就列出来（流水净额 / 库存数量 / 差多少 / 为什么）。
② **哪些行会被本方案改动？**
   —— 只有"另一种单位有净额"的那几条；列清楚改哪个单位、多少量、变成什么。
③ **哪些库位混了单位？**
   —— 同一库位同一物料出现两种单位（跨批次也算），这类会让 FIFO 出库
      把两个单位的数量加在一起。

## 三条纪律

1. **默认 dry-run**：本模块所有函数都不写库，写库只发生在
   `apply_plan()` 里，且必须由命令显式 `--apply` 才调到。
   （"声称只读却写库"是最坏的一种诊断命令。）
2. **不 UPDATE 历史行**：单位错的流水原样留着，另补一对 `adjust`
   （`-量 错单位` + `+量 对单位`）。净效果是"按 unit 分组求和"与库存对得上，
   而"当时谁记错了"这个事实仍在账上。唯一被改的是原行的 `remark`
   （追加一行更正标记，不改数值）—— 这是本轮明确允许的。
3. **幂等**：更正流水的 `ref_no` 存**原流水单号**，`ref_type="unit_correction"`。
   同一条原流水不会被更正第二遍；重复执行 `--apply` 只会打印"已更正过"。

## 一个刻意的口径：按**原样单位**分组，不做写法归一
`万个` 与 `wan_piece` 在本报告里是**两个桶**。写法归一只有一处实现
（`common.units.normalize_unit`），用在"分桶展示"那一侧（`wms/wip.py` 等）；
对账这一侧刻意用原值，因为"库存行写 `万个`、流水写 `wan_piece`"本身就是
一条值得看见的差异 —— 归一之后它会被合并掩盖掉。
`""` → `unknown` 的归一还是要做（`unit_or_unknown`），否则"没填单位"的
库存行会被当成一个叫空串的单位。
"""

from collections import defaultdict
from decimal import Decimal

from django.db import transaction

from .models import (UNIT_UNKNOWN, Inventory, Location, MovementType,
                     StockMovement, unit_or_unknown)
from .services import _trim_qty, wms_service

# ==================== 白名单 ====================
# 已知的造数遗留：**不进差异清单、不进更正计划**，单独列出来让人看见。
#
# 为什么要有白名单而不是"让它显示成差异"：一条每次都出现、每次都没人处理的
# 差异，会让真正的差异失去注意力 —— 报告从此没人看。
# 但白名单必须带理由，否则三个月后没人知道它为什么在里面。
#
# `moved_to`：这笔流水的"另一头"落在哪条库存行上。
# 为什么必须有（2026-10-24 实测踩到）：`MV-20261017-0049` 是 B-01 的 +300，
# 而库存行后来被**人工搬到** A-01（无对应移库流水）—— 于是 A-01 的
# `P-LT-001` 只能被解释一半：流水净额 -41（0007 出 27 + 0008 出 14），
# 库存 259 = 300 - 41。只把流水排进白名单、不管它的另一头，
# 同一条遗留会被报两遍：一次"已裁定不修"，一次"需人工确认"。
# 后者每次 dry-run 都出现，迟早有人去修一个已裁定不修的东西。
# 条件写成**精确等值匹配**（缺口 == 白名单数量），不做区间/近似 ——
# 否则白名单会开始吞掉真差异。
WHITELIST_MOVEMENTS = {
    "MV-20261017-0049": {
        "why": "seed 造数遗留（B-01 初始 300 wan_piece）"
               "—— 2026-10-22 裁定不修",
        "moved_to": {"material_code": "P-LT-001", "location_code": "A-01"},
    },
}


def _signed(movement):
    """这笔流水对库存的**带符号**贡献；无法判向则返回 ``None``。

    `adjust` 的 quantity 自带符号（见 `wms_service.record_unit_correction`）。
    `transfer` 这个 mtype 在现有数据里**一条都没有**（移库都记成
    inbound/outbound），字段里也没有方向信息 —— 所以宁可返回 None 报"需人工"，
    也不猜一个方向：猜错的后果是账面上多一笔或少一笔，而且不报错。
    """
    qty = Decimal(str(movement.quantity))
    if movement.mtype == MovementType.INBOUND:
        return qty
    if movement.mtype == MovementType.OUTBOUND:
        return -qty
    if movement.mtype == MovementType.ADJUST:
        return qty
    return None


def _key(obj):
    return (obj.material_code, obj.batch_no or "", obj.location_id)


def _rows_of(location_id, material_code):
    return list(Inventory.objects.select_related("location").filter(
        location_id=location_id, material_code=material_code
    ).order_by("batch_no", "unit"))


def build_report():
    """生成对账报告（**纯读**）。返回 dict，见模块头部三个问题。"""
    inv_by_key = defaultdict(list)
    for row in (Inventory.objects.select_related("location")
                .order_by("location__code", "material_code", "batch_no", "unit")):
        inv_by_key[_key(row)].append(row)

    mv_by_key = defaultdict(list)
    whitelisted = []
    whitelist_qty = {}          # movement_no → Decimal，供"另一头"等值匹配
    for m in (StockMovement.objects.select_related("location")
              .order_by("created_at", "id")):
        if m.movement_no in WHITELIST_MOVEMENTS:
            spec = WHITELIST_MOVEMENTS[m.movement_no]
            whitelist_qty[m.movement_no] = Decimal(str(m.quantity))
            whitelisted.append({
                "movement_no": m.movement_no, "location": m.location.code,
                "material_code": m.material_code, "batch_no": m.batch_no,
                "quantity": m.quantity, "unit": unit_or_unknown(m.unit),
                "why": spec["why"],
                "moved_to": spec.get("moved_to"),
            })
            continue
        mv_by_key[_key(m)].append(m)

    diffs, plan, manual, blocked = [], [], [], []
    for key in sorted(set(inv_by_key) | set(mv_by_key),
                      key=lambda k: (k[2], k[0], k[1])):
        material, batch, loc_id = key
        rows = inv_by_key.get(key, [])
        mvs = mv_by_key.get(key, [])
        location = rows[0].location if rows else mvs[0].location

        sums = defaultdict(Decimal)
        undirected = []
        for m in mvs:
            signed = _signed(m)
            if signed is None:
                undirected.append(m.movement_no)
                continue
            sums[unit_or_unknown(m.unit)] += signed

        base = {"material_code": material, "batch_no": batch,
                "location": location.code, "location_id": loc_id}

        if not rows:
            # 有流水、没有库存行：无法判定"正确的单位是什么"，只能报。
            # 但净额为 0 时不报 —— 那个库位上本来就没有货，进出已经抵平，
            # 报出来只是噪音（而"每次都出现、没人处理"的差异会让真差异失去注意力）。
            net_all = _sum_all(sums)
            if net_all == 0 and not undirected:
                continue
            item = dict(base, unit="", movement_sum_net=net_all,
                        inventory_qty=None, inventory_unit="", kind="manual",
                        note="有流水但该库位没有库存行")
            diffs.append(item)
            manual.append(item)
            continue

        if len(rows) > 1:
            # 同一 (物料,批次,库位) 多行 —— 唯一键含 unit 之后不该出现，
            # 出现就是迁移前的老数据或绕过服务层的写入。不自动处理。
            item = dict(base, kind="manual",
                        units=" / ".join(unit_or_unknown(r.unit) for r in rows),
                        note="同一库位同一批次存在多行库存（唯一键应已拦住）")
            diffs.append(item)
            manual.append(item)
            continue

        inv = rows[0]
        inv_unit = unit_or_unknown(inv.unit)
        inv_qty = Decimal(str(inv.quantity))

        # 第一遍：算出这个 key 的更正计划（"别的单位有净额" = 单位录错）。
        # 必须**先算计划再出差异条目**：同一 key 上"同单位净额不符"往往正是
        # 这笔单位错误造成的，先出条目就分不清"要不要人工介入"。
        #
        # ⚠ 目标单位是 `unknown` 的行**不进计划**（2026-10-24 采纳 PM 的读法）：
        # `unknown` 不是单位，是"没维护"的占位。补一条 `adjust +50000 unknown`
        # 等于往账里写一笔"单位未知的 50000" —— 它看着像一个量，实际什么也没说，
        # 而且下游按 `unit` 聚合时会被当成一个真单位算进去。
        # 这类只能等业务补维护单位（或裁定单位），所以单列 `blocked`，不自动改。
        key_plan, key_blocked = [], []
        for unit, net in sorted(sums.items()):
            if unit == inv_unit or net == 0:
                continue
            origins = [m for m in mvs
                       if unit_or_unknown(m.unit) == unit and _signed(m)]
            item = dict(
                base, unit=unit, movement_sum_net=net,
                inventory_qty=inv_qty, inventory_unit=inv_unit,
                wrong_unit=unit, right_unit=inv_unit, quantity=net,
                origin_movement_nos=[m.movement_no for m in origins],
                note="单位录错：库存行是 %s，这 %s %s 记成了别的单位"
                     % (inv_unit, _trim_qty(abs(net)), unit))
            if inv_unit == UNIT_UNKNOWN:
                item["kind"] = "blocked"
                item["note"] = (
                    f"库存行单位未维护（unknown），流水记 {'%s %s' % (_trim_qty(abs(net)), unit)}"
                    f" —— 谁对谁错要业务定，本方案不改"
                    f"（补 adjust 到 unknown 等于往账里添一笔'单位未知的量'）")
                key_blocked.append(item)
            else:
                item["kind"] = "auto"
                key_plan.append(item)
        credit = sum((p["quantity"] for p in key_plan), Decimal("0"))

        for unit, net in sorted(sums.items()):
            if unit != inv_unit:
                continue
            if net == inv_qty:
                continue
            expected = net + credit
            kind, note = "manual", "同单位流水净额与库存数量不符（流水账与库存行不同源，需人工）"
            if expected == inv_qty:
                kind = "explained"
                note = (f"同单位净额 {_trim_qty(net)} 与库存 {_trim_qty(inv_qty)} "
                        f"不符，但 ② 的更正流水补 {_trim_qty(credit)} 后正好对上")
            else:
                legacy = _legacy_explains(material, location.code,
                                          inv_qty - net, whitelist_qty)
                if legacy:
                    kind = "legacy"
                    note = (f"缺口 {_trim_qty(inv_qty - net)} 就是白名单 {legacy} 的"
                            f"另一头（那笔流水的库存起点已被人工搬到本库位，"
                            f"没有对应移库流水）—— 已裁定不修，不列需人工")
            item = dict(base, unit=unit, movement_sum_net=net,
                        inventory_qty=inv_qty, inventory_unit=inv_unit,
                        kind=kind, note=note)
            diffs.append(item)
            if kind == "manual" and not undirected:
                manual.append(item)

        diffs.extend(key_plan)
        plan.extend(key_plan)
        diffs.extend(key_blocked)
        blocked.extend(key_blocked)

        if undirected:
            manual.append(dict(base, kind="manual",
                               note="流水方向无法判定，需人工：" +
                                    "、".join(undirected)))

    # ---- ③ 同库位混单位（跨批次）----
    # 同一库位上同一物料有多个单位：FIFO 出库会把它们相加。
    # 这与"同一 (物料,批次,库位) 多行"不是一回事 —— 后者是唯一键的事。
    units_by_loc_mat = defaultdict(set)
    for row in Inventory.objects.all():
        units_by_loc_mat[(row.location_id, row.material_code)].add(
            unit_or_unknown(row.unit))
    mixed = []
    for (loc_id, material), units in sorted(units_by_loc_mat.items()):
        if len(units) < 2:
            continue
        rows = _rows_of(loc_id, material)
        mixed.append({
            "location": rows[0].location.code if rows else str(loc_id),
            "material_code": material,
            "units": " / ".join(sorted(units)),
            "rows": [{"unit": unit_or_unknown(r.unit),
                      "quantity": r.quantity, "batch_no": r.batch_no}
                     for r in rows],
        })

    # ---- 单位未标注（unknown）的库存行：要能被看见 ----
    unknown_rows = [
        {"location": r.location.code, "material_code": r.material_code,
         "batch_no": r.batch_no, "quantity": r.quantity}
        for r in (Inventory.objects.select_related("location")
                  .filter(unit__in=[UNIT_UNKNOWN, ""])
                  .order_by("location__code", "material_code"))
    ]

    counts = {
        "diffs": len(diffs),
        "auto": sum(1 for d in diffs if d.get("kind") == "auto"),
        "explained": sum(1 for d in diffs if d.get("kind") == "explained"),
        "blocked": sum(1 for d in diffs if d.get("kind") == "blocked"),
        "legacy": sum(1 for d in diffs if d.get("kind") == "legacy"),
        "manual": sum(1 for d in diffs if d.get("kind") == "manual"),
        "plan": len(plan),
        "mixed": len(mixed),
        "unknown_rows": len(unknown_rows),
        "whitelisted": len(whitelisted),
    }
    return {
        "inventory_rows": Inventory.objects.count(),
        "movement_rows": StockMovement.objects.count(),
        "diffs": diffs,
        "plan": plan,
        "manual": manual,
        "blocked": blocked,
        "mixed_units": mixed,
        "unknown_rows": unknown_rows,
        "whitelisted": whitelisted,
        "counts": counts,
    }


def _sum_all(sums):
    return sum(sums.values(), Decimal("0"))


def _legacy_explains(material_code, location_code, gap, whitelist_qty):
    """这个缺口是不是某条白名单流水的"另一头"？**等值才算**。

    不做区间、不做近似：白名单一旦能"大致解释"缺口，它就会开始吞掉真差异，
    而吞掉的时候不报错 —— 那比没有白名单更糟。
    """
    for movement_no, spec in WHITELIST_MOVEMENTS.items():
        target = spec.get("moved_to")
        if not target or movement_no not in whitelist_qty:
            continue
        if target.get("material_code") != material_code:
            continue
        if target.get("location_code") != location_code:
            continue
        if abs(Decimal(str(gap))) == abs(Decimal(str(whitelist_qty[movement_no]))):
            return movement_no
    return None


# ==================== 执行（唯一写库的地方） ====================
def _append_remark(movement_no, tag):
    """给原流水追加更正标记。**只追加，不改数值**；已有标记则跳过。"""
    m = StockMovement.objects.get(movement_no=movement_no)
    if "已更正" in (m.remark or ""):
        return False
    max_len = m._meta.get_field("remark").max_length
    new = f"{m.remark or ''}{tag}"
    if len(new) > max_len:
        # 标记不能截（它是唯一的线索），宁可截原备注
        new = f"{(m.remark or '')[:max(0, max_len - len(tag))]}{tag}"
    m.remark = new
    m.save(update_fields=["remark", "updated_at"])
    return True


def apply_plan(plan, operator="reconcile_stock"):
    """按计划补更正流水。**幂等**：重复执行不会产生第二遍。

    :return: (applied, skipped) 两个 list，便于命令打印实际做了什么。
    """
    applied, skipped = [], []
    with transaction.atomic():
        for item in plan:
            origins = item.get("origin_movement_nos") or []
            if not origins:
                skipped.append(dict(item, why="没有可追溯的原流水，跳过"))
                continue
            origin_no = origins[0]

            # 幂等键：同一条原流水只更正一次。
            # 判据放在"是否已有更正流水"上，而不是"备注里有没有标记" ——
            # 备注是人可读的，可能被手工改；流水是账，不会。
            if (StockMovement.objects
                    .filter(ref_type="unit_correction", ref_no=origin_no)
                    .exists()):
                skipped.append(dict(item, why=f"{origin_no} 已更正过"))
                continue

            note = ("涉及流水 " + "、".join(origins)) if len(origins) > 1 else ""
            out, inn = wms_service.record_unit_correction(
                material_code=item["material_code"],
                location=Location.objects.get(pk=item["location_id"]),
                batch_no=item["batch_no"],
                wrong_unit=item["wrong_unit"],
                right_unit=item["right_unit"],
                quantity=abs(Decimal(str(item["quantity"]))),
                origin_movement_no=origin_no,
                operator=operator, remark=note)

            for no in origins:
                _append_remark(no, f"[已更正：单位应为 {item['right_unit']}，"
                                    f"见 {out.movement_no}]")
            applied.append(dict(item, out_no=out.movement_no,
                                 in_no=inn.movement_no))
    return applied, skipped
