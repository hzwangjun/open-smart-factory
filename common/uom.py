"""单位换算服务 —— **全站唯一的换算入口**（2026-11-26 多单位）。

## 为什么必须只有一个入口

改之前换算逻辑埋在 `mes/handlers.py::_UNIT_BASE`，只服务倒扣。出入库想用，
只能复制一份 —— 两份必然漂移，而漂移**不报错**：一处按 1000 换、一处按 1 换，
库存就悄悄差 999 倍。所以这里把表和服务一起提出来，谁要换算都调这里。

## 两种换算，作用域完全不同（这是本模块的核心）

| | 倍数 | 换算率 |
|---|---|---|
| 作用域 | 全局，所有物料一样 | 物料级，因物料而异 |
| 例子 | 1 万个 = 10000 个 | 1 卷打包带 = 1000 米 |
| 载体 | 本文件的 `_UNIT_BASE` | `mdm.MaterialUom` 表 |

**顺序不能反**：先查物料表，再查全局倍数。
反了会让"打包带 1 卷=1000 米"被全局的 `roll→卷(factor 1)` 抢先命中，
换算成 1 —— 库存凭空少 999 米。

## 只往"基本单位"折算

`Product.unit` 是基本单位（库存账的唯一基准）。所有换算都先归到它，
再往目标单位走。不做"卷→米→kg"这种多级链（见设计文档 §6 反判据）。
"""
from decimal import Decimal

#: 单位 → (换算成维度基准的倍数, 维度基准)。
#
# 这张表是**全局倍数**，不是物料换算率。判断标准：
# 把这条规则套到任何物料上都成立吗？
#   · "1 万个 = 10000 个" → 成立（任何物料都一样）→ 放这里
#   · "1 卷 = 1000 米"     → 不成立（膜卷不是 1000 米）→ 放 MaterialUom
#
# 两套写法都要覆盖：`Product.unit` 存枚举值（piece / wan_piece），
# 而 `Bom.unit` / `Inventory.unit` 的历史数据里混着中文（个 / 万个）。
# 实测踩到过只写中文那套，结果 product.unit='piece' 认不出来，
# 判定"不可折算"而跳过倒扣 —— 报错看着像数据问题，实际是这张表少了键。
_UNIT_BASE = {
    "个": (1, "个"), "万个": (10000, "个"),
    "piece": (1, "个"), "wan_piece": (10000, "个"),
    "米": (1, "米"), "万米": (10000, "米"),
    "meter": (1, "米"), "wan_meter": (10000, "米"),
    "kg": (1, "kg"), "千克": (1, "kg"),
    "吨": (1000, "kg"), "ton": (1000, "kg"),
    "卷": (1, "卷"), "roll": (1, "卷"),
}

#: 供 `MaterialUom.clean()` 判断"是否同维度"用（与 `_UNIT_BASE` 同源）。
BASE_OF_UNIT = {k: v[1] for k, v in _UNIT_BASE.items()}


def base_of(unit):
    """单位所属维度（个 / 米 / kg / 卷）。认不出来就返回它自己。"""
    return BASE_OF_UNIT.get(unit or "", unit or "")


def _unit_factor(unit):
    """(到维度基准的倍数, 维度基准)。认不出来的单位倍数为 1、维度是它自己。"""
    return _UNIT_BASE.get(unit or "", (1, unit or ""))


def _decimal(value):
    return value if isinstance(value, Decimal) else Decimal(str(value))


def to_base(qty, unit, product):
    """把 `qty` 个 `unit` 换成该物料的**基本单位**数量。

    顺序（不能反，见模块头）：
      1. 单位就是基本单位 → 原样返回；
      2. 查 `MaterialUom`（物料级换算率）；
      3. 查全局倍数；
      4. 都不行 → 报错（物料主数据缺换算率，不是数据脏）。

    报错而不是"当 1 处理"：把 2 卷当成 2 米入库，账面上看不出任何异常，
    要等盘点才对出来 —— 这是最难查的一类错。
    """
    qty = _decimal(qty)
    unit = (unit or "").strip()
    base_unit = (product.unit or "").strip() if product is not None else ""

    if not unit or unit == base_unit:
        return qty

    # 1) 物料级换算率（最具体，优先）
    if product is not None and product.pk:
        from mdm.models import MaterialUom

        row = (MaterialUom.objects
               .filter(product=product, unit=unit, is_active=True)
               .only("factor").first())
        if row is not None:
            return qty * _decimal(row.factor)

    # 2) 全局倍数
    f_in, dim_in = _unit_factor(unit)
    f_base, dim_base = _unit_factor(base_unit)
    if dim_in and dim_base and dim_in == dim_base:
        return qty * _decimal(f_in) / _decimal(f_base)

    code = getattr(product, "code", "?")
    raise ValueError(
        f"物料「{code}」没有「{unit}」→「{base_unit}」的换算关系，无法折算。"
        f"请在物料档案里补一条单位换算（1 {unit} = ? {base_unit}），"
        f"或把单据单位改成基本单位「{base_unit}」。")


def from_base(qty, product, unit):
    """把基本单位数量换成指定单位（显示用）。与 `to_base` 互逆。"""
    qty = _decimal(qty)
    unit = (unit or "").strip()
    base_unit = (product.unit or "").strip() if product is not None else ""
    if not unit or unit == base_unit:
        return qty
    if product is not None and product.pk:
        from mdm.models import MaterialUom

        row = (MaterialUom.objects
               .filter(product=product, unit=unit, is_active=True)
               .only("factor").first())
        if row is not None and row.factor:
            return qty / _decimal(row.factor)
    f_in, dim_in = _unit_factor(unit)
    f_base, dim_base = _unit_factor(base_unit)
    if dim_in and dim_base and dim_in == dim_base:
        return qty * _decimal(f_base) / _decimal(f_in)
    raise ValueError(
        f"物料「{getattr(product, 'code', '?')}」没有「{base_unit}」→「{unit}」的换算关系。")


def convert(qty, from_unit, to_unit, product):
    """任意两个单位互换（都先归到基本单位再往目标走）。"""
    if (from_unit or "") == (to_unit or ""):
        return _decimal(qty)
    return from_base(to_base(qty, from_unit, product), product, to_unit)


def available_units(product, uom_rows=None):
    """该物料可用的单位列表：基本单位 + 启用的替代单位（去重、按排序）。

    `uom_rows` 是可选的**预取行**：批量下发给前端时（如 /mdm/choices 一次给
    500 个产品），调用方先查一次再按 product_id 分组传入，避免 500 次单查。
    逻辑仍只有这一份 —— 传不传预取行，口径完全一致（C-36 同一事实一处算）。
    """
    base_unit = (product.unit or "").strip() if product is not None else ""
    units = [base_unit] if base_unit else []
    if product is not None and product.pk:
        from mdm.models import MaterialUom

        rows = uom_rows if uom_rows is not None else (
            MaterialUom.objects.filter(product=product, is_active=True)
            .order_by("sort", "unit"))
        for row in rows:
            if not getattr(row, 'is_active', True):
                continue
            if row.unit not in units:
                units.append(row.unit)
    return units


def display(qty_base, product, precision=3):
    """基本单位数量 → 展示串。

    有替代单位且**换算后是整数或 ≥1** 时附在后面（"1500 米（1.5 卷）"）；
    小于 1 的替代单位不展示（"0.02 卷"对现场没意义，反而干扰读数）。
    这是显示逻辑，**不参与任何计算** —— 计算一律用基本单位。
    """
    from common.dicts import label_of

    def _label(unit):
        return label_of("uom", unit) or unit

    def _num(value):
        """数量 → 干净的数字串：整数不带小数点，小数去掉尾零。

        为什么要处理尾零：`Decimal("3090.600")` 直接格式化出来是 "3090.600"，
        现场读数会以为是精度声明（"精确到 0.001"），而实际只是存储位宽。
        """
        if value == value.to_integral_value():
            return f"{int(value):,}"
        return f"{value:.{precision}f}".rstrip("0").rstrip(".")

    qty_base = _decimal(qty_base)
    base_unit = (product.unit or "").strip() if product is not None else ""
    text = f"{_num(qty_base)} {_label(base_unit)}".strip()
    if product is None or not product.pk:
        return text
    extras = []
    for unit in available_units(product)[1:]:
        try:
            value = from_base(qty_base, product, unit)
        except ValueError:
            continue
        if value >= 1:
            extras.append(f"{_num(value)} {_label(unit)}")
    return f"{text}（{' / '.join(extras)}）" if extras else text
