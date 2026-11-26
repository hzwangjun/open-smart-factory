"""物料属性模板（ISA-95 MaterialClass 的"类属性范围"轻量实现）。

## 为什么不建 MaterialClass 表

`docs/isa95_product_assessment.md` §5 已裁定：独立建表要动 Product 外键、字典、
序列化器、守卫，约 5~8 人天，收益主要是"标准更纯" —— **不做**。
触发门槛是"需要按物料类批量下发属性模板"，而本项目当前只有胶粘剂一类需要结构化。

所以这里用**常量模板 + Product.attributes JSONField**：
- 模板按 `Product.category`（或 product_type）决定该填哪些字段；
- 值存 `Product.attributes`，字段名稳定、可 JSON 查询；
- 新增一类物料 = 加一个模板条目，不动表结构。

## 字段取值依据（2026-11-20 网络核实）

- **GB 4806.15-2024**《食品接触材料及制品用黏合剂》，2025-02-08 实施，
  分"直接接触食品用"与"间接接触食品用" —— `food_contact_grade` 的枚举来源。
- **GB 9685-2016** 食品接触材料用添加剂使用标准 —— `compliance_standards` 之一。
- **GB/T 33372-2020** 胶粘剂 VOC 限量 —— `voc` 限值口径（水基 ≤50、溶剂型 ≤700 g/L）。
- **GB/T 2794-2022** 胶黏剂黏度测定 —— `viscosity` 单位 mPa·s。
- **GB 31604 系列** 迁移试验 —— `total_migration` / 重金属口径。
- **HJ 2541-2016** 环境标志产品技术要求 —— `free_formaldehyde` 等限值。

## 口径边界（不要越界）

这些属性是**物料档案的结构化描述**，不是检验记录：
- COA 编号/是否合格在 `MaterialLot`（按批次），不在这里重复；
- 实测值（某批粘度测了多少）也不在这里，这里填的是**规格/典型值**。
"""

#: 属性字段定义：key -> {label, unit, type, options?, group, standard}
#: type: text / number / select / multi
GLUE_ATTRIBUTES = {
    # ---------- 合规（食品接触）----------
    "food_contact_grade": {
        "label": "食品接触等级", "type": "select", "group": "合规",
        "options": ["直接接触", "间接接触", "不适用"],
        "standard": "GB 4806.15-2024",
    },
    "compliance_standards": {
        "label": "合规标准", "type": "multi", "group": "合规",
        "options": ["GB 4806.15", "GB 9685", "FDA 21 CFR 175.300",
                    "EU 10/2011", "HJ 2541"],
        "standard": "GB 4806.15 / GB 9685",
    },
    # ---------- 物理 ----------
    "solid_content": {"label": "固含量", "unit": "%", "type": "number", "group": "物理",
                      "standard": "烘箱法（不挥发物）"},
    "viscosity": {"label": "粘度", "unit": "mPa·s @25℃", "type": "number", "group": "物理",
                  "standard": "GB/T 2794-2022"},
    "density": {"label": "密度", "unit": "g/cm³", "type": "number", "group": "物理",
                "standard": "GB/T 13354"},
    "ph": {"label": "pH 值", "type": "number", "group": "物理", "standard": "厂家 TDS"},
    # ---------- 使用 ----------
    "mix_ratio": {"label": "配比", "type": "text", "group": "使用",
                  "placeholder": "如 20:1 / 100:50-70", "standard": "厂家 TDS"},
    "working_concentration": {"label": "工作液浓度", "unit": "%", "type": "number",
                              "group": "使用", "standard": "厂家 TDS"},
    "coating_weight": {"label": "涂布量", "unit": "g/m²（干胶）", "type": "number",
                       "group": "使用", "standard": "厂家 TDS"},
    "curing_condition": {"label": "熟化条件", "type": "text", "group": "使用",
                         "placeholder": "如 50-60℃ × 48-72h", "standard": "厂家 TDS"},
    "shelf_life": {"label": "保质期", "unit": "月", "type": "number", "group": "使用",
                   "standard": "厂家 TDS"},
    # ---------- 安全/环保 ----------
    "voc": {"label": "VOC", "unit": "g/L", "type": "number", "group": "安全",
            "standard": "GB/T 33372-2020（水基≤50/溶剂型≤700）"},
    "free_formaldehyde": {"label": "游离甲醛", "unit": "g/kg", "type": "number",
                          "group": "安全", "standard": "HJ 2541-2016（水基≤1.0）"},
    "benzene": {"label": "苯", "unit": "g/kg", "type": "number", "group": "安全",
                "standard": "≤0.2"},
    "toluene_xylene": {"label": "甲苯+二甲苯", "unit": "g/kg", "type": "number",
                       "group": "安全", "standard": "≤10"},
    "total_migration": {"label": "总迁移量", "unit": "mg/dm²", "type": "number",
                        "group": "安全", "standard": "GB 31604 系列"},
    # ---------- 性能 ----------
    "peel_strength": {"label": "剥离强度", "unit": "kN/m", "type": "number",
                      "group": "性能", "standard": "厂家 TDS"},
    # ---------- 适用基材 ----------
    "substrates": {
        "label": "适用基材", "type": "multi", "group": "适用",
        "options": ["OPP", "VMCPP", "PET", "PE", "PA", "铝箔", "纸张"],
        "standard": "厂家 TDS",
    },
}

#: 分类 -> 模板。key 用 Product.category 的字典值；空/未知分类返回 None（不填属性）。
#: 命名照现场习惯：胶粘剂（glue）。新增一类物料在这里加一行。
CATEGORY_TEMPLATES = {
    "glue": GLUE_ATTRIBUTES,
    "胶粘剂": GLUE_ATTRIBUTES,
    "胶水": GLUE_ATTRIBUTES,
}


def template_for(product):
    """按物料分类取属性模板；没有模板返回 None（=该物料不要求属性）。"""
    cat = (getattr(product, "category", "") or "").strip()
    return CATEGORY_TEMPLATES.get(cat)


def validate_attributes(product_type, category, attributes):
    """校验 attributes 的基本形状，返回错误列表（空 = 通过）。

    只做**不依赖业务假设**的校验：
      · 必须是 dict；
      · 有模板时，key 必须在模板里（防止手滑写错字段名静默丢值）；
      · number 类型必须是数字或空。
    不做"必填"校验 —— 现有物料本来就没这些数据，强必填会把编辑卡死。
    """
    errors = []
    if attributes in (None, ""):
        return errors
    if not isinstance(attributes, dict):
        return ["属性必须是键值对象"]
    tpl = CATEGORY_TEMPLATES.get((category or "").strip())
    if tpl:
        unknown = set(attributes) - set(tpl)
        if unknown:
            errors.append("未知属性字段：" + "、".join(sorted(unknown)))
        for k, v in attributes.items():
            spec = tpl.get(k) or {}
            if spec.get("type") == "number" and v not in (None, ""):
                try:
                    float(v)
                except (TypeError, ValueError):
                    errors.append(f"{spec.get('label', k)} 必须是数字")
    return errors
