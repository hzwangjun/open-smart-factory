"""材料成本卷积（2026-10-27）——**全站唯一**的单价解析入口。

## 为什么需要它

`Product.unit_price` 是**人工**填的标准单价。原料/包材这么填没问题（它就是采购价），
但半成品不同：它的价**应该由下级料算出来**。人工填有三个后果：

  · 原料涨价 → 半成品价不动 → 上层成品成本偏低，而界面一切正常；
  · 同一个半成品在两张 BOM 里被算进不同的成本，取决于谁手工填过；
  · 没人能回答"这个 12.40 元/kg 是怎么来的"。

所以引入 `Product.price_mode`：

    manual  —— 人工标准单价（默认；原料/包材就是它）
    rollup  —— 按**自己的默认 BOM** 卷积出材料成本

## 卷积口径（写死在这里，别在别处再算一遍）

    半成品单价 = Σ(子行净用量 × 子件单价) ÷ 根行基准量

  · 净用量 = 用量 ×(1+损耗率)（与领料/倒扣同源，见 `Bom.net_quantity`）
  · 子件单价递归解析（半成品再卷积、原料取人工价），带环检测与深度上限
  · **只算材料成本，不含加工费**（人工/能耗/折旧）。库里没有"这个半成品该摊多少
    工序成本"的数据源（`ProcessStep.std_hours/std_rate` 是路线级的，且没和 BOM
    挂上关系）。**不许**用"再加个 5% 加工费"之类拍脑袋的系数把它凑成全成本 ——
    那样算出来的数字没人能对账，而"看起来像全成本"比"明确只是材料成本"危险得多。
  · 子件缺价的行**不计入**，但把条数报出去（`partial_rows`）：静默跳过会让
    "只有一半料有价"看起来像"这个半成品很便宜"。

## 三种"算不出来"必须分开说（否则人会去补错的东西）

    no_default_bom —— 这个半成品没有设默认 BOM  → 去 BOM 维护设默认
    cycle           —— 自己的 BOM 绕回自己      → 修数据（环）
    unpriced        —— 一条子件都没有价           → 去物料档案补单价

三者都返回 `value=None`，但 `reason` 不同、界面文案不同。
"""
from decimal import Decimal, ROUND_HALF_UP

from mdm.models import Bom, BomHeader, BomStatus, PriceMode, Product

MAX_DEPTH = 8
ZERO = Decimal("0")

#: 单位别名 → (量纲, 换算到该量纲基准单位的系数)。
#
# ⚠ 这里必须同时收 **枚举码**（`kg` / `wan_piece`）和 **中文标签**（`吨` / `万个`）：
# `Product.unit` 存的是枚举码，而 `Bom.unit` 是自由文本、存量里写的是中文
# （"吨"/"万个"/"kg"）。只认一种，就会一半的料被判成"单位未知"。
_UNIT_ALIAS = {
    "kg": ("mass", Decimal(1)), "千克": ("mass", Decimal(1)),
    "公斤": ("mass", Decimal(1)),
    "ton": ("mass", Decimal(1000)), "吨": ("mass", Decimal(1000)),
    "piece": ("count", Decimal(1)), "个": ("count", Decimal(1)),
    "只": ("count", Decimal(1)),
    "wan_piece": ("count", Decimal(10000)), "万个": ("count", Decimal(10000)),
    "meter": ("length", Decimal(1)), "米": ("length", Decimal(1)),
    "wan_meter": ("length", Decimal(10000)), "万米": ("length", Decimal(10000)),
    "roll": ("roll", Decimal(1)), "卷": ("roll", Decimal(1)),
}


def _base_in_product_unit(base, base_unit, product_unit):
    base = Decimal(base)
    left = _UNIT_ALIAS.get((base_unit or "").strip())
    right = _UNIT_ALIAS.get((product_unit or "").strip())
    if left is None or right is None:
        return None
    if left[0] != right[0]:
        return None
    # 先化到量纲基准（kg/个/米），再化到档案单位
    return base * left[1] / right[1]


def _cost_header(product):
    """卷积用哪张 BOM 单：默认单 → 唯一已审核单 → 没有。

    为什么要第二档：现实中一个产品常常只有一张单，而"设为默认"是个额外动作，
    很多人不会点。只看 `is_default` 会让"明明配了 BOM 却算不出成本"变成常态 ——
    而界面只显示一个「—」，没人知道是缺默认。
    为什么**不**退到草稿单：草稿会被人随手改，成本跟着忽高忽低，
    对账时无法解释"同一个料昨天 8.86、今天 7.4"。
    """
    header = BomHeader.objects.filter(product=product, is_default=True).first()
    if header is not None:
        return header
    audited = list(BomHeader.objects.filter(product=product,
                                            status=BomStatus.AUDITED)[:2])
    return audited[0] if len(audited) == 1 else None


def _q(value):
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def resolve(code, *, cache=None, stack=(), depth=0):
    """解析一个物料编码的**生效单价**。

    返回 dict（不抛异常 —— 缺价是常态，不是异常）：
        value        Decimal | None  生效单价（元/本位单位）
        source       "manual" | "rollup" | "none"
        reason       "" | no_default_bom / cycle / unpriced / no_archive / depth
        partial_rows int             卷积时缺价的子件行数（0=完整）

    `cache` 由调用方传同一个 dict，一次请求内同一物料只算一次（递归里也该传）。
    不加缓存时，一张 BOM 里有 3 个半成品就会把同一棵子树算 3 遍 ——
    数据量小不致命，但这是每次翻页都付的成本，没有理由付。
    """
    cache = {} if cache is None else cache
    key = (code or "").strip()
    if not key:
        return {"value": None, "source": "none", "reason": "no_archive",
                "partial_rows": 0, "broken": {}}
    if key in cache:
        return cache[key]

    # 环：必须在查库之前判，否则 A→B→A 会一直递归下去（Python 会先撞递归上限，
    # 报一个和业务毫无关系的 RecursionError）
    if key in stack:
        return {"value": None, "source": "none", "reason": "cycle",
                "partial_rows": 0, "broken": {}}
    if depth > MAX_DEPTH:
        return {"value": None, "source": "none", "reason": "depth",
                "partial_rows": 0, "broken": {}}

    product = Product.objects.filter(code=key).first()
    if product is None:
        return {"value": None, "source": "none", "reason": "no_archive",
                "partial_rows": 0, "broken": {}}

    if product.price_mode != PriceMode.ROLLUP:
        # 人工价：null 就是"未维护"，不拿 0 冒充
        return {"value": product.unit_price, "source": "manual", "reason": "",
                "partial_rows": 0, "broken": {}}

    header = _cost_header(product)
    if header is None:
        return {"value": None, "source": "rollup", "reason": "no_default_bom",
                "partial_rows": 0, "broken": {}}

    lines = list(Bom.objects.filter(header=header)
                 .select_related("material").order_by("path", "id"))
    # ⚠ `Bom.is_root` 是 **@property**（不是方法）：写成 `line.is_root()` 会得到
    # "TypeError: 'bool' object is not callable"。同一份代码里有 `net_quantity()`
    # 这种**方法**，两者混着用最容易踩 —— 这里显式写注释，别再改回去。
    root = next((line for line in lines if line.is_root), None)
    # 基准量：根行代表"这一批做多少"。没有根行就无法把总材料费摊到单位上 ——
    # 硬算会得出"每 1 个袋子 2000 元"这种数，而没人看得出是分母错了。
    if root is None:
        return {"value": None, "source": "rollup", "reason": "no_default_bom",
                "partial_rows": 0, "broken": {}}
    # ⚠ 必须把基准量换算成**档案单位**再当分母：半成品的 BOM 根行常写"1 吨"，
    # 而档案单位是 kg —— 不换算会大 1000 倍（实测：无纺布算出 8855 元/kg）。
    base = _base_in_product_unit(root.quantity, root.unit, product.unit)
    if base is None:
        # 换算不了：宁可说"算不出来"，也不要给一个差 1000 倍的价。
        # 缺单位与量纲冲突分开报 —— 前者是"去档案补一个单位"，
        # 后者是数据错（吨 vs 个），处理动作完全不同。
        reason = ("unit_missing"
                  if not (product.unit or "").strip()
                  or _UNIT_ALIAS.get((product.unit or "").strip()) is None
                  or _UNIT_ALIAS.get((root.unit or "").strip()) is None
                  else "unit_mismatch")
        return {"value": None, "source": "rollup", "reason": reason,
                "partial_rows": 0, "broken": {}}
    if base <= ZERO:
        return {"value": None, "source": "rollup", "reason": "no_default_bom",
                "partial_rows": 0, "broken": {}}

    child_stack = stack + (key,)
    total = ZERO
    priced_rows = 0
    unpriced_rows = 0
    # 子件失败原因计数：**环/缺默认/缺单位不能都缩成"缺价"** ——
    # 缩成一句的话，用户看到"N 行未定价"会去补价格，而真正的问题是环。
    broken = {}
    for line in lines:
        if line.pk == (root.pk if root is not None else None):
            continue
        child_code = (line.material.code if line.material_id
                      else (line.material_code or ""))
        child = resolve(child_code, cache=cache, stack=child_stack,
                        depth=depth + 1)
        if child["value"] is None:
            unpriced_rows += 1
            why = child.get("reason") or "unpriced"
            broken[why] = broken.get(why, 0) + 1
            # 把子件更深的坏法也带上来（环在孙子里也要能看见）
            for k, v in (child.get("broken") or {}).items():
                broken[k] = broken.get(k, 0) + v
            continue
        # 子件**自己有值、但是部分缺价** → 上层同样不完整。
        # 漏了这一段，A 少算的钱会在 B 身上变成"完整"的成本 —— 一路向上传，
        # 越上层越看不出来（金额小，也没有任何提示）。
        if child.get("partial_rows"):
            unpriced_rows += child["partial_rows"]
            for k, v in (child.get("broken") or {}).items():
                broken[k] = broken.get(k, 0) + v
        total += line.net_quantity() * child["value"]
        priced_rows += 1

    if priced_rows == 0:
        # 一条都没价：不能返回 0（"免费"）—— 返回 None，让调用方显示"未维护"
        result = {"value": None, "source": "rollup", "reason": "unpriced",
                  "partial_rows": unpriced_rows, "broken": broken}
    else:
        result = {"value": _q(total / base), "source": "rollup", "reason": "",
                  "partial_rows": unpriced_rows, "broken": broken}
    cache[key] = result
    return result
