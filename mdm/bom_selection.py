"""BOM 选版引擎（P2-1，2026-11-20）。

## 分层

- **上下文（context）**：一组 `{维度: 值}`，从工单/订单/产品属性派生；
- **规则（BomSelectionRule）**：`conditions` 是 `{维度: 值}` 子集；
- **引擎**：按优先级匹配规则，命中返回目标 BOM；无命中返回 None（交回默认逻辑）。

## 为什么独立成模块

`bom_lifecycle.production_header()` 是投料/倒扣共用的**唯一选版入口**。
把"规则匹配"抽成纯函数：
  · 可以不碰数据库事务单独测（见 `mdm/tests_bom_selection.py`）；
  · 必须让它返回 None 而不是抛异常（"没有规则"是正常情况，不是错误）；
  · 让 `production_header` 只多一行调用，不改变它原有的冻结/默认语义。

## 维度从哪来（context 构造）

**2026-11-24 起由「特性」（`Characteristic`）表驱动**：每条特性给出
`code`（规则里引用的键）和 `source`（取值路径），`build_context()` 按表解析。

  · `customer`   ← `order.customer.code`
  · `grammage`   ← `product.attributes.grammage`
  · `plant`      ← `plan.plant.code`
  · `order_date` ← `order.business_date`

**新增一个维度 = 在后台加一条特性 = 0 迁移、0 行 Python**（这是 G1 的验收判据）。
特性表为空时（全新库、迁移前）回落到原来的三条硬编码取值，保证行为不变。
"""
from datetime import date

from .models import BomSelectionRule, BomStatus

#: `source` 允许的根对象 —— 白名单是安全边界，不是配置项。
#: 只做属性/dict 读取，**绝不 eval**：否则等于把"执行任意 Python"放进数据库。
ROOT_RESOLVERS = {
    "work_order": lambda wo, prod: wo,
    "order": lambda wo, prod: getattr(wo, "sales_order", None) if wo else None,
    "product": lambda wo, prod: prod or (getattr(wo, "product", None) if wo else None),
    "plan": lambda wo, prod: getattr(wo, "production_plan", None) if wo else None,
}


def resolve_source(source, work_order=None, product=None):
    """按点号路径取值，如 ``product.attributes.grammage``。

    只用 getattr / dict.get 逐段下钻；任何一段取不到就返回 None（不抛异常）——
    维度取不到是常态（工单没选方案就没有工厂），不该让选版崩掉。
    """
    parts = (source or "").strip().split(".")
    if len(parts) < 2:
        return None
    root = ROOT_RESOLVERS.get(parts[0])
    if root is None:
        return None
    obj = root(work_order, product)
    for attr in parts[1:]:
        if obj is None:
            return None
        if isinstance(obj, dict):
            obj = obj.get(attr)
        else:
            obj = getattr(obj, attr, None)
    return obj


def _normalize(value):
    """把取到的值归一成字符串；空值返回 None（调用方据此不放键）。

    为什么不放空串：空串会让 conditions 里同名维度**意外匹配**，
    那是最难查的一类错（见 `_matches` 的注释）。
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _legacy_context(work_order, product):
    """特性表为空时的回落（存量行为，逐字保留）。

    存在的理由：全新部署还没跑种子数据、或迁移刚建表还没插值的窗口里，
    直接按空表构造会让所有规则失配 —— 而"失配"的表现是**静默改用默认 BOM**，
    比报错难查得多。这与 `choices` 端点"字典空则回落枚举"是同一条规矩。
    """
    ctx = {}
    if work_order is not None:
        so = getattr(work_order, "sales_order", None)
        if so is not None:
            cust = getattr(so, "customer", None)
            code = getattr(cust, "code", "") if cust is not None else ""
            if code:
                ctx["customer"] = str(code)
            bdate = getattr(so, "business_date", None) or getattr(so, "created_at", None)
            if bdate:
                ctx["order_date"] = bdate.date().isoformat() if hasattr(bdate, "date") else str(bdate)
        plan = getattr(work_order, "production_plan", None)
        if plan is not None:
            plant = getattr(plan, "plant", None)
            pcode = getattr(plant, "code", "") if plant is not None else ""
            if pcode:
                ctx["plant"] = str(pcode)
    prod = product or (getattr(work_order, "product", None) if work_order else None)
    if prod is not None:
        attrs = getattr(prod, "attributes", None) or {}
        if isinstance(attrs, dict):
            g = attrs.get("grammage")
            if g not in (None, ""):
                ctx["grammage"] = str(g)
    return ctx


def build_context(work_order=None, product=None, extra=None):
    """从工单/产品派生选版上下文（`{维度: 字符串值}`）。

    优先按 `Characteristic` 表解析（2026-11-24 P0 / G1）；表为空则回落 legacy。
    取不到的维度**不放键**，理由见 `_normalize`。
    """
    from .models import Characteristic

    ctx = {}
    chars = list(Characteristic.objects.filter(is_active=True))
    if chars:
        for ch in chars:
            v = _normalize(resolve_source(ch.source, work_order, product))
            if v is not None:
                ctx[ch.code] = v
    else:
        ctx.update(_legacy_context(work_order, product))
    if extra:
        for k, v in extra.items():
            if v not in (None, ""):
                ctx[k] = str(v)
    return ctx


def _within_period(rule, today=None):
    today = today or date.today()
    if rule.effective_from and today < rule.effective_from:
        return False
    if rule.effective_to and today > rule.effective_to:
        return False
    return True


def _matches(rule, ctx):
    """规则的所有条件都要在上下文里且相等（子集匹配）。

    缺维度 = 不匹配（不是"通配"）—— 否则一条只写 customer 的规则会命中
    所有没有 grammage 的工单，变成"越写越宽"的隐式兜底。
    """
    cond = rule.conditions or {}
    if not isinstance(cond, dict) or not cond:
        return False
    for key, want in cond.items():
        if key not in ctx:
            return False
        if str(ctx[key]) != str(want):
            return False
    return True


def resolve_bom_header(product, context, today=None):
    """按规则选 BOM。返回 BomHeader 或 None。

    排序：priority 升序（小优先），同 priority 按 id（稳定）。
    - 无命中 → None（调用方回落默认逻辑）；
    - 命中多条**同优先级**且指向不同 BOM → 抛 ValueError（不替人选）。
      指向同一 BOM 的多条同优先级规则不算冲突（幂等）。
    """
    if not context:
        return None
    rules = (BomSelectionRule.objects
             .filter(product=product, is_active=True,
                     header__status=BomStatus.AUDITED)
             .select_related("header")
             .order_by("priority", "id"))
    hit = [r for r in rules if _within_period(r, today) and _matches(r, context)]
    if not hit:
        return None
    top_priority = hit[0].priority
    top = [r for r in hit if r.priority == top_priority]
    headers = {r.header_id for r in top}
    if len(headers) > 1:
        raise ValueError(
            f"{product.code} 有 {len(headers)} 条同优先级({top_priority})的选版规则同时命中，"
            f"请调整优先级或条件，系统不替你猜。")
    return top[0].header


# ==================== 行级选择条件（P0 / G2，2026-11-24）====================

_CMP_OPS = ("eq", "ne", "in", "gte", "lte")


def _as_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _compare(actual, op, want):
    """单个条件的比较。缺维度由调用方处理（这里假设 actual 非 None）。"""
    if op == "eq":
        return str(actual) == str(want)
    if op == "ne":
        return str(actual) != str(want)
    if op == "in":
        if not isinstance(want, (list, tuple)):
            want = [want]
        return str(actual) in {str(w) for w in want}
    if op in ("gte", "lte"):
        a, w = _as_number(actual), _as_number(want)
        if a is None or w is None:
            return False
        return a >= w if op == "gte" else a <= w
    return False


def line_selected(condition, context):
    """判断一条 BOM 行在当前上下文下是否被选中。

    - 空 / 非 dict → **选中**（存量 18 张 BOM 的每一行都是空条件，行为不变）；
    - 未知操作符 → **不选中**，并在异常里说明（不静默当成 eq）。
      为什么这里反过来：配置写错时"少一行料"比"多一行料"安全得多 ——
      多扣料会让库存凭空减少且难追溯，少扣料只是缺料报警。
    """
    if not isinstance(condition, dict) or not condition:
        return True
    ctx = context or {}
    items = condition.get("items") or []
    if not items:
        return True
    logic = (condition.get("op") or "and").lower()
    results = []
    for it in items:
        if not isinstance(it, dict):
            results.append(False)
            continue
        char = it.get("char")
        op = (it.get("op") or "eq").lower()
        if char not in ctx:          # 缺维度 = 不满足（不是通配）
            results.append(False)
            continue
        if op not in _CMP_OPS:       # 未知操作符 → 不选中（宁可少扣）
            raise ValueError(
                f"BOM 行选择条件里的操作符「{op}」不认识，只支持 {'/'.join(_CMP_OPS)}；"
                f"请修正配置。")
        results.append(_compare(ctx[char], op, it.get("value")))
    if logic == "or":
        return any(results)
    return all(results)


def filter_bom_lines(lines, context):
    """按上下文过滤 BOM 行；空条件全部保留。返回 list。

    单独抽出来是为了让"倒扣"和"领料"两处共用同一套判据 ——
    两处各写一遍必然漂移，而漂移不报错（一处扣了、一处没扣）。
    """
    return [ln for ln in lines if line_selected(getattr(ln, "selection_condition", None), context)]


# ==================== 替代组（P1 / G3，2026-11-24）====================

def pick_alternatives(lines):
    """同一替代组只保留**一个**主选行；非替代行原样保留。

    选择规则：(alt_priority, id) 升序取第一 —— 优先级相同按 id，
    结果确定且可复现（不用 set 迭代，那在不同进程里顺序可能不同）。

    为什么不在展开时查库存：库存是"此刻"的状态，而 BOM 展开结果要能被
    解释、被复现。缺料时由计划员改优先级（一次显式动作），
    比"系统悄悄换了料、事后没人知道为什么"好得多。
    """
    plain, groups = [], {}
    for ln in lines:
        grp = (getattr(ln, "alt_group", "") or "").strip()
        if not grp:
            plain.append(ln)
        else:
            groups.setdefault(grp, []).append(ln)
    chosen = list(plain)
    for grp, members in groups.items():
        members.sort(key=lambda x: (getattr(x, "alt_priority", 1) or 1, x.pk or 0))
        chosen.append(members[0])
    return chosen


def filter_alternatives(lines):
    """`pick_alternatives` 的别名，供只关心"过滤后结果"的调用方使用。"""
    return pick_alternatives(list(lines))


# ==================== 虚拟件穿透（P1 / G4，2026-11-24）====================

PHANTOM_MAX_DEPTH = 5


def expand_phantoms(rows, product=None, context=None, depth=0, seen=None):
    """把虚拟件行替换成它自己的 BOM 子件（用量按比例相乘）。

    - 非虚拟件行原样保留（存量数据 `is_phantom=False` → 行为完全不变）；
    - 虚拟件必须有**已审核** BOM，否则抛 ValueError（配置错不能静默跳过，
      否则表现为"这包料根本没扣"，而库存看起来正常）；
    - 防环：`seen` 记录已展开的产品 id；深度上限 `PHANTOM_MAX_DEPTH`。
      环或过深都抛错 —— 沉默截断会少扣料。子件行上写 `_qty_scale`，
      调用方乘进应扣量里。
    """
    from decimal import Decimal

    from .models import Bom, BomHeader, BomStatus

    seen = set() if seen is None else seen
    out = []
    for row in rows:
        material = getattr(row, "material", None)
        if material is None or not getattr(material, "is_phantom", False):
            out.append(row)
            continue
        if material.pk in seen or depth >= PHANTOM_MAX_DEPTH:
            raise ValueError(
                f"虚拟件「{material.code}」展开成环或层级超过 {PHANTOM_MAX_DEPTH} 层，"
                f"请检查 BOM 结构。")
        header = (BomHeader.objects
                  .filter(product=material, status=BomStatus.AUDITED)
                  .order_by("-is_default", "id").first())
        if header is None:
            raise ValueError(
                f"虚拟件「{material.code}」没有已审核的 BOM，无法展开 —— "
                f"它既不入库也不建工单，没有 BOM 就等于这包料永远不扣。")
        subs = list(Bom.objects.filter(product=material, header=header)
                    .select_related("material"))
        # 排除"产品基准行"（parent 空 + material 空 + 无编码），其余都算子件。
        # ⚠ 不能只写 `parent__isnull=False`：那等于假设 BOM 一定是树形，
        #   而本项目存在**平铺**的 BOM（所有行 parent 都为空），
        #   按树形过滤会把平铺行的子件全滤掉 → 虚拟件展开成空 → 少扣料。
        subs = [x for x in subs
                if x.parent_id is not None
                or x.material_id is not None
                or (x.material_code or "").strip()]
        if not subs:
            raise ValueError(f"虚拟件「{material.code}」的 BOM 没有明细行，无法展开。")
        scale = Decimal(str(row.net_quantity()))
        for sub in subs:
            sub._qty_scale = scale
        out.extend(expand_phantoms(subs, material, context,
                                   depth + 1, seen | {material.pk}))
    return out
