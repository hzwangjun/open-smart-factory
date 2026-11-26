"""灌一套能演示"多层 BOM"的数据（幂等，可反复执行）。

数据规格：``report/bom_demo_data_spec.md``（华务本，制造业业务）§2 / §3 / §7
接口契约：``report/bom_tree_contract.md`` §6 / §2.3
裁决：P1（编码风格 S-/M-）、P3（旧 4 行"删根行 + 3 行搬到复合树"）、P4（任意层，上限 8）

## 这个命令解决什么问题

用户要看的是"一级成品袋 → 二级按工序（制布/淋膜/复合）→ 三级原材料（粒子）"。
库里原来只有 4 行 BOM（立体袋 → PE薄膜/油墨/胶水，全是原料叶子，而且
**那是胶复合的料单挂在了淋膜工艺上**），树只有两层且工艺错配。

按规格补三棵树，一次把 5 个车间用全（fabric → blown → composite → print → bag）：

    P-LT-001 立体阀口袋  4 层 / 8 行物料  走**淋膜**（子件是 LDPE 粒子，不是膜）
    P-BX-002 背心购物袋  3 层 / 7 行物料  无淋膜无复合（同一页的"真实浅树"）
    P-RH-004 复合手提袋  4 层 / 11 行物料 走**胶复合**（膜 + 胶 + 凹版油墨）

## 六条不能违反的规则（每条都对应一种"不报错"的坏法）

1. **同一物料在一棵树里只能出现一次**（规格 §5 陷阱 1 / 契约 §2.3）。
   布在"淋膜"层已被消耗，袋消耗的是淋膜布；再让袋吃一次布 = MRP 需求翻倍。
   写完后 `_assert_no_double_hang()` 会沿树走一遍（**环检测抓不到它**）。
2. **两个基准不能混**：成品树的用量是"每 **1 万个** 成品"（根行 `unit=万个`）；
   半成品自己的 BOM 是"每 **1 吨** 产出"（根行 `unit=吨`）。
   布/膜是连续物料，"1 万个布"是循环定义，单位也不成立（规格 §3.5）。
3. **`quantity` 是净用量，损耗只走 `loss_rate`**（规格 §3 通用约定）。
   把损耗既加进 quantity 又填 loss_rate 就是双算 —— 下一版调损耗率会重复放大。
   所以 `48 kg PE 膜 ← 48 kg PE 粒子` 写 1:1，**不要**"顺手改成 47.76"。
4. **父行净用量 = 子行净用量之和**，差额只能是物料组成（助剂/色母粒/胶水），
   不能是损耗。写完 `IDENTITIES` / `RATIO_LINKS` 两条断言都会跑。
5. **原料不建 `Product`**（契约 §0.2）：粒子/膜/油墨/胶/纸箱/打包带/织带
   只以 `material_code` 字符串存在于叶子行 —— 它们的身份空间在
   ``wms.Inventory``，再建一条 `Product` 就是第二个身份。
6. **半成品必须建 `Product`**（``product_type="semi"``，前缀 ``S-``），
   因为它必须可展开（布 → 粒子），字符串展开不了。

## 旧 4 行怎么处置（规格 §7，team-lead 裁决）

不是"保留"，也不是"全删"：

| 旧行 | 处置 |
|---|---|
| `pk=9` 空根行（`material_code=''`，`unit=个`） | **删**（基准不明，且一个产品只能有一个 BOM 头） |
| `M-FILM-01` PE薄膜 | **删**（概念被 `S-PE-401` 半成品取代：膜是吹膜的产出，有自己的 BOM） |
| `M-INK-02` 凹版油墨 | **搬到 `P-RH-004`**（它的路线第 3 步是 print 凹印） |
| `M-GLUE-03` 复合胶水 | **搬到 `S-CP-301` 复合布下**（胶水只属于胶复合） |

**删除前必须留痕**：这是唯一一次删存量 BOM 数据，将来要解释"为什么立体袋的
BOM 变了"，命令输出就是唯一证据。所以每次运行都会把原值打印出来
（`--dry-run` 也会打印，但不动库）。

## 为什么不做成数据迁移

迁移里的数据操作**回滚困难、且会在生产库上重跑**；而演示数据会随用户口味反复调。
所以做成幂等的 management command（契约 §6 末尾）。

用法::

    python manage.py seed_bom_demo --dry-run     # 只看会建/会删什么
    python manage.py seed_bom_demo               # 执行（含旧行搬迁）
    python manage.py seed_bom_demo --reset-bom   # 先清掉本命令涉及产品的全部 BOM 行，再重建
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from common.enums import Workshop
from mdm.bom_tree import material_key
from mdm.models import Bom, Product, ProductType, Uom

# ------------------------------------------------------------------
# 三棵成品树（库里已有，是 seed_master_data 建的 35 个成品袋里的三个）
# ------------------------------------------------------------------
FINISHED = ["P-LT-001", "P-BX-002", "P-RH-004"]

# 根行的 unit 就是**数量基准**。两个基准不能混（规则 2）：
#   成品 → "万个"（每 1 万个袋子领多少 kg）
#   半成品 → "吨"（每 1 吨产出耗多少 kg）——布/膜按 kg/卷流转，不按"个"
FINISHED_ROOT_UNIT = "万个"
SEMI_ROOT_UNIT = "吨"

# ------------------------------------------------------------------
# 半成品：建 Product。编码前缀 S-（P1 裁决：S- 半成品 / M- 原料 / P- 成品）
#   (code, 名称, 产出车间)
# `workshop` = 产出它的工序所在车间，也就是用户在树上看到的"二级按工序"
# （契约 §7.2：不新造字段，就用 Product.workshop；也不插虚拟工序节点——
# 虚拟节点没有用量、不可展开，会引出"这个工序分组的数量是多少"这种没法回答的问题）。
SEMI_PRODUCTS = [
    ("S-BU-101", "无纺布-本白 100g", Workshop.FABRIC),
    ("S-BU-102", "无纺布-有色（藏青）60g", Workshop.FABRIC),
    ("S-LM-201", "单淋膜无纺布 100g+PE20g", Workshop.COATING),
    ("S-CP-301", "复合无纺布 100g+PE15g+胶3g", Workshop.COMPOSITE),
    ("S-PE-401", "PE 薄膜 15g/m²", Workshop.BLOWN),
]

# 原料中文名（只用于叶子行的 material_name 展示，**不建 Product**）
#
# ⚠ `M-PE-01`（挤出淋膜级）与 `M-PE-02`（吹膜级）是**两个采购牌号**，
# 熔指不同，不能合成一个码（规格 §3.3 第 11 行）。
RAW_NAMES = {
    "M-PP-01": "PP 粒子（纺粘级）",
    "M-AID-01": "抗静电/爽滑母粒",
    "M-MB-01": "色母粒（藏青）",
    "M-PE-01": "LDPE 淋膜料（挤出淋膜级）",
    "M-PE-02": "PE 粒子（吹膜级）",
    "M-INK-01": "柔印水性油墨",
    "M-INK-02": "凹版油墨",
    "M-CTN-001": "纸箱",
    "M-STRAP-001": "PP 打包带",
    "M-WEB-01": "提手用 PP 织带（25mm）",
    "M-GLUE-03": "复合胶水",
}

# 规格 §6 规则 8：含 [示意] 标签的行必须在 remark 里写明，
# 否则半年后有人把"100 只/箱"当成甲方口径抄进报价单。
REMARK_ASSUMED = "【示意】真实值待甲方提供"

# ------------------------------------------------------------------
# BOM 行：(类型, 目标, 净用量, 损耗率, 单位, 备注)
#
# ⚠ 用量**只对它的父生效**，永不跨层相加、永不汇总到上层（契约 §3.3 硬规则 1）。
#   184 个数字里没有一个"总用量"，因为单位不同（kg / 个 / 米）。
# ------------------------------------------------------------------
BOM_ROWS = {
    # ---------- L1 成品树：基准 = 每 1 万个 ----------
    "P-LT-001": [                     # 立体阀口袋：单淋膜 · 4 层
        # 只挂**淋膜布**，不再挂布 —— 布在淋膜层已被消耗（规则 1）
        ("semi", "S-LM-201", "1140.000", "6.00", "kg", ""),
        # 柔印水性油墨：这个产品路线第 3 步是柔印(flexo)，所以不是凹版油墨
        ("raw", "M-INK-01", "8.500", "8.00", "kg", REMARK_ASSUMED),
        ("raw", "M-CTN-001", "100.000", "0.50", "个", REMARK_ASSUMED),
        ("raw", "M-STRAP-001", "300.000", "2.00", "米", REMARK_ASSUMED),
    ],
    "P-BX-002": [                     # 背心购物袋：不淋膜 · 3 层
        # 直接吃**有色布**（背心袋就是单层布），没有淋膜布这一层
        ("semi", "S-BU-102", "140.400", "6.00", "kg", ""),
        ("raw", "M-INK-01", "1.000", "8.00", "kg", REMARK_ASSUMED),
        ("raw", "M-CTN-001", "50.000", "0.50", "个", REMARK_ASSUMED),
        ("raw", "M-STRAP-001", "150.000", "2.00", "米", REMARK_ASSUMED),
    ],
    "P-RH-004": [                     # 复合手提袋：胶复合 + 独立提手 · 4 层
        ("semi", "S-CP-301", "378.000", "4.00", "kg", ""),
        # 提手**只有这一棵树有物料**：立体袋/背心袋的提手是冲孔/冲切成型，零物料纯工序
        ("raw", "M-WEB-01", "9000.000", "3.00", "米", REMARK_ASSUMED),
        # 凹版油墨：这个产品路线第 3 步是 print（凹印），与柔印油墨不通用
        ("raw", "M-INK-02", "2.900", "8.00", "kg", REMARK_ASSUMED),
        ("raw", "M-CTN-001", "100.000", "0.50", "个", REMARK_ASSUMED),
        ("raw", "M-STRAP-001", "300.000", "2.00", "米", REMARK_ASSUMED),
    ],
    # ---------- 半成品自己的 BOM：基准 = 每 1 吨产出（规格 §3.5）----------
    "S-BU-101": [
        ("raw", "M-PP-01", "995.000", "2.00", "kg", ""),
        ("raw", "M-AID-01", "5.000", "2.00", "kg", ""),
    ],
    "S-BU-102": [
        ("raw", "M-PP-01", "965.000", "2.00", "kg", ""),
        ("raw", "M-MB-01", "30.000", "2.00", "kg", ""),
        ("raw", "M-AID-01", "5.000", "2.00", "kg", ""),
    ],
    "S-LM-201": [
        ("semi", "S-BU-101", "833.333", "2.00", "kg", ""),
        ("raw", "M-PE-01", "166.667", "3.00", "kg", ""),
    ],
    "S-CP-301": [
        ("semi", "S-BU-101", "846.561", "2.00", "kg", ""),
        ("semi", "S-PE-401", "126.984", "3.00", "kg", ""),
        # 胶水只在胶复合里出现（淋膜用粒子不用胶 —— 规格 §5 陷阱 4）
        ("raw", "M-GLUE-03", "26.455", "5.00", "kg", ""),
    ],
    "S-PE-401": [
        # 1:1：产 1 吨膜耗 1000 kg 粒子，吹膜的引料/边料由 3% 损耗率承担（规则 3）
        ("raw", "M-PE-02", "1000.000", "3.00", "kg", ""),
    ],
}

# ------------------------------------------------------------------
# 哪些行**不是**估算值（`is_illustrative=False`）
#
# 为什么必须留至少一行 False：**全是 True 的字段，验收时分不出"确实都是估算"
# 还是"根本没人标过"** —— 两种现实压成一个值，正是本项目一直在拆的那类混淆。
# 但也不能为了凑数把估算行标成实测（那是这条字段要防的错）。
#
# 所以只标**确实不含估算成分**的行：
#   `S-PE-401 → M-PE-02 1000.000` —— 这是**单位换算**（1 吨 = 1000 kg），
#   不是行业区间也不是假设，没有"估"的成分。
# 其余行（含所有损耗率）都是行业区间中值/假设 → 保持 True。
NON_ILLUSTRATIVE = {
    ("S-PE-401", "M-PE-02"),
}

# ------------------------------------------------------------------
# 断言一：每个半成品"每 1 吨"的子件净用量之和 == 1000 kg。
# 父行净用量 = 子行净用量之和，差额只能是物料组成，不能是损耗（规则 4）。
# ------------------------------------------------------------------
SEMI_SUM_IDENTITIES = [
    ("S-BU-101", Decimal("995.000") + Decimal("5.000")),
    ("S-BU-102", Decimal("965.000") + Decimal("30.000") + Decimal("5.000")),
    ("S-LM-201", Decimal("833.333") + Decimal("166.667")),
    ("S-CP-301", Decimal("846.561") + Decimal("126.984") + Decimal("26.455")),
    ("S-PE-401", Decimal("1000.000")),
]
SEMI_TON = Decimal("1000")

# ------------------------------------------------------------------
# 断言二：规格表里"每 1 万个"与"每 1 吨"两套基准必须**互相印证**。
#
# 例：立体袋每万个领 1140 kg 淋膜布，其中布 950 kg → 布占 83.33%；
# 而淋膜布自己每吨要 833.333 kg 布 → 也是 83.33%。两边不等，
# 说明有人只改了一套基准（这是最容易被改坏的地方，因为两处不在同一个屏幕里）。
# ------------------------------------------------------------------
RATIO_LINKS = [
    # (说明, 每万个那套的分子/分母, 每吨那套的分子/分母)
    ("淋膜布里的布占比", Decimal("950.000"), Decimal("1140.000"),
     Decimal("833.333"), SEMI_TON),
    ("淋膜布里的 PE 占比", Decimal("190.000"), Decimal("1140.000"),
     Decimal("166.667"), SEMI_TON),
    ("布里的 PP 占比", Decimal("945.250"), Decimal("950.000"),
     Decimal("995.000"), SEMI_TON),
    ("复合布里的布占比", Decimal("320.000"), Decimal("378.000"),
     Decimal("846.561"), SEMI_TON),
    ("复合布里的 PE 膜占比", Decimal("48.000"), Decimal("378.000"),
     Decimal("126.984"), SEMI_TON),
    ("复合布里的胶水占比", Decimal("10.000"), Decimal("378.000"),
     Decimal("26.455"), SEMI_TON),
]

# ------------------------------------------------------------------
# 断言三（V2）：克重反算 —— 最有效的防造假检查，只对**白名单**里的产品跑。
#
# 为什么不解析 `Product.spec`：
#   ① `spec` 是自由文本（`100g` / `100克` / `100g/㎡` / `0.5×0.7m 100g`），
#      正则一旦误判，就会把"规格写错了"报成"用量算错了"，然后有人去改
#      本来正确的 BOM —— **错误归因比漏报更贵**；
#   ② `P-LT-001` / `P-BX-002` 的 spec 是**空的**（代表规格借用了
#      `P-LT-106` 的 500×700mm/100g 与 `P-BX-101` 的 260×420mm/60g）。
#      从 spec 解析必然失败 → 跳过 → 断言看起来绿，实际一个都没验。
#      **那是最典型的假绿，比不做断言更危险。**
#
# 所以写成常量表 + 来源标注：只跑这两条，其余产品不跑、不报、不留绿点。
# 断言的价值在于**覆盖率明确**，不在于覆盖率高。
#
# ⚠ 单位链（写死在这里，因为这类错肉眼看不出来）：
#     kg ÷ 万个 ÷ m² × 1000 = g/m²
#   少乘 1000 会得到 0.1，直接 assert 0.1 == 100 是假红；
#   用 ±5% 容差比 0.1 vs 100 是假绿。两种都防不住"数值对、单位错 1000 倍"。
GRAMMAGE_CHECKS = [
    # (成品, 净面积 m², 目标克重 g/m², 规格来源)
    ("P-LT-001", Decimal("0.950"), Decimal("100"),
     "借用 P-LT-106 的 500×700mm 100g [需甲方确认]"),
    ("P-BX-002", Decimal("0.234"), Decimal("60"),
     "借用 P-BX-101 的 260×420mm 60g [需甲方确认]"),
]
GRAMMAGE_TOLERANCE = Decimal("0.05")      # ±5%

# ------------------------------------------------------------------
# 旧 4 行的处置（规格 §7 / team-lead 裁决）
# ------------------------------------------------------------------
# 上一轮曾经建过、规格明确"本轮不建"的半成品（没有产品走双面淋膜，不编）
OBSOLETE_SEMI_CODES = ["S-LM-202"]


class Command(BaseCommand):
    help = "按业务规格灌多层 BOM 演示数据（半成品 + 原料叶子），幂等"

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset-bom", action="store_true",
            help="先删掉本命令涉及产品的所有 BOM 行再重建（演示前清成一套）")
        parser.add_argument(
            "--dry-run", action="store_true", help="只统计会改什么，不写库")

    # ---------- 入口 ----------
    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        reset = opts["reset_bom"]

        missing = [c for c in FINISHED
                   if not Product.objects.filter(code=c).exists()]
        if missing:
            self.stderr.write(
                f"找不到成品 {missing}。请先跑 `manage.py seed_master_data`")
            return

        # 先跑断言：规格内部不闭合就什么都不做。
        # 宁可一行不写，也不要把"父行跟子行之和对不上"的 BOM 灌进库
        # ——那正是规格 §1 的病历（三个数字对不上任何口径）。
        self._assert_spec_consistent()

        scope_codes = FINISHED + [c for c, *_ in SEMI_PRODUCTS]

        if reset and not dry:
            with transaction.atomic():
                deleted, _ = Bom.objects.filter(
                    product__code__in=scope_codes).delete()
            self.stdout.write(f"reset: 删除 BOM {deleted} 行")

        legacy_deleted = self._prune_unexpected(dry)

        created_products = created_rows = skipped_rows = 0
        with transaction.atomic():
            created_products = self._seed_products(dry)
            created_rows, skipped_rows = self._seed_rows(dry)
            if not dry:
                self._assert_no_double_hang()
                self._assert_path_prefix()
                self._assert_grammage()

        verb = "将创建" if dry else "已创建"
        self.stdout.write(
            f"{verb} 半成品 {created_products} 个 / BOM 行 {created_rows} 行 / "
            f"跳过（已存在）{skipped_rows} 行 / 旧行清理 {legacy_deleted} 行")
        self._report_tree_sizes()
        if dry:
            self.stdout.write("（--dry-run，未写库）")

    # ---------- 断言：规格自洽 ----------
    def _assert_spec_consistent(self):
        for code, got in SEMI_SUM_IDENTITIES:
            if got != SEMI_TON:
                raise AssertionError(
                    f"{code} 每吨子件净用量之和 {got} != 1000 kg。"
                    f"父行净用量必须等于子行之和（差额只能是物料组成，不能是损耗）")
        for label, n1, d1, n2, d2 in RATIO_LINKS:
            r1, r2 = n1 / d1, n2 / d2
            if abs(r1 - r2) > Decimal("0.0005"):
                raise AssertionError(
                    f"{label} 两套基准不一致：每万个 {n1}/{d1}={r1:.4f}，"
                    f"每吨 {n2}/{d2}={r2:.4f}。只改了一套基准？")

    # ---------- 清理：不在规格内的行（含旧 4 行）----------
    def _expected_identities(self, parent_code):
        """该产品 BOM 里**应该**有哪些物料身份（不含根行）。

        身份口径与 ``mdm.bom_tree.material_key`` 严格一致：半成品用 **FK 的 pk**，
        原料用 **编码字符串**。所以这里要把规格里的半成品 code 先换成 pk ——
        直接拿 code 去比 `("material", 42)` 是永远不匹配的，
        结果会把所有半成品行都判成"不在规格内"然后删掉（第一次写就踩了）。
        """
        out = set()
        for kind, target, *_rest in BOM_ROWS.get(parent_code, []):
            if kind == "semi":
                pk = (Product.objects.filter(code=target)
                      .values_list("pk", flat=True).first())
                if pk is not None:
                    out.add(("material", pk))
            else:
                out.add(("code", target))
        return out

    def _prune_unexpected(self, dry):
        """把 scope 产品里**不在规格内**的 BOM 行删掉，删前逐行打印原值。

        为什么 seed 要能删东西：这个命令的职责是"让库变成规格描述的那个样子"，
        不是"在库上尽力加点东西"。只增不减的话，上一版留下的行（比如
        `P-RH-004` 下那份 `M-INK-01` 柔印油墨）会永远留着 —— 而它与
        规格里的 `M-INK-02` 凹版油墨**互相矛盾**（同一棵树两种油墨），
        界面上看起来完全正常，实际是两份料单混在一棵树上。

        删除是**留痕的**：每一行都打印 `pk/product/material_code/name/quantity/unit`。
        旧 4 行（`pk=9` 空根行 + PE薄膜/凹版油墨/复合胶水）就靠这份输出
        作为"为什么立体袋的 BOM 变了"的唯一证据（team-lead 要求）。

        ⚠ 作用域只有 `scope_codes`（3 个成品 + 5 个半成品）。别的产品、
        别的行一行不碰 —— 一条"顺手清全库"的 seed 一旦进了运维手册，
        早晚有人在真实库上执行。
        """
        scope = FINISHED + [c for c, *_ in SEMI_PRODUCTS]
        doomed_root = []          # (row, reason)
        doomed_rows = []          # (row, reason)
        obsolete = list(Product.objects.filter(
            code__in=OBSOLETE_SEMI_CODES, product_type=ProductType.SEMI))

        for code in scope:
            product = Product.objects.filter(code=code).first()
            if product is None:
                continue
            expected_root_unit = (FINISHED_ROOT_UNIT if code in FINISHED
                                  else SEMI_ROOT_UNIT)
            roots = list(Bom.objects.filter(product=product, parent__isnull=True)
                         .order_by("pk"))
            keep_root = None
            for root in roots:
                if keep_root is None and root.unit == expected_root_unit:
                    keep_root = root
                else:
                    # 基准变了（`个` → `万个`/`吨`）时整棵重建：
                    # 基准不对，它下面每一行的数字都无法解释
                    # （1140 kg 是"每万个"还是"每个"？）
                    doomed_root.append(
                        (root, f"根行基准不对（{root.unit!r} != "
                               f"{expected_root_unit!r}）"))
            for row in Bom.objects.filter(product=product).exclude(
                    parent__isnull=True):
                ident = material_key(row)
                if ident is None or ident not in self._expected_identities(code):
                    doomed_rows.append((row, "不在规格内"))
                elif keep_root is not None and row.parent_id != keep_root.pk:
                    doomed_rows.append((row, "挂错了父节点"))

        total = len(doomed_root) + len(doomed_rows) + len(obsolete)
        if not total:
            return 0

        self.stdout.write("—— 清理留痕（删除前原值，将来解释归属变化只有这份证据）——")
        for row, reason in doomed_root:
            self.stdout.write(
                f"  根行 pk={row.pk} product={row.product.code} "
                f"material_code={row.material_code!r} quantity={row.quantity} "
                f"unit={row.unit!r} level={row.level} → 删除（{reason}）")
            # 它的子行会随 CASCADE 一起走，先逐行打印，否则"静默少了几行"
            for child in row.children.all():
                self.stdout.write(
                    f"    连带子行 pk={child.pk} material_code="
                    f"{child.material_code!r} material_name="
                    f"{child.material_name!r} quantity={child.quantity} "
                    f"unit={child.unit!r}")
        for row, reason in doomed_rows:
            self.stdout.write(
                f"  BOM 行 pk={row.pk} product={row.product.code} "
                f"material={row.material.code if row.material_id else None} "
                f"material_code={row.material_code!r} "
                f"material_name={row.material_name!r} "
                f"quantity={row.quantity} unit={row.unit!r} → 删除（{reason}）")
        for p in obsolete:
            self.stdout.write(f"  过时半成品 {p.code} {p.name} → 删除（规格明确本轮不建）")

        if dry:
            self.stdout.write("  （--dry-run，以上仅打印，未删除）")
            return total

        with transaction.atomic():
            for row, _reason in doomed_root:
                row.delete()          # 子行随 parent CASCADE 一起删
            for row, _reason in doomed_rows:
                row.delete()
            for p in obsolete:
                # 先删引用关系，否则 PROTECT 会拦住
                Bom.objects.filter(product=p).delete()
                Bom.objects.filter(material=p).delete()
                p.delete()
        return total

    # ---------- 半成品 Product ----------
    def _seed_products(self, dry):
        created = 0
        for code, name, workshop in SEMI_PRODUCTS:
            exists = Product.objects.filter(code=code).first()
            if exists is None:
                created += 1
                if dry:
                    continue
                Product.objects.create(
                    code=code, name=name,
                    product_type=ProductType.SEMI,
                    # 半成品**不填袋型**：ProductCategory 是袋型，给布填"立体袋"
                    # 是语义污染，且会让"按袋型统计产量"把布也算进去。
                    category="",
                    # 半成品按 **kg** 过秤计量（布/膜都是）。
                    # ⚠ 2026-10-27 修：这里原来留空，理由是"Uom 枚举里没有 kg"——
                    # 但 `Uom.KG` 早在 2026-10-18 就补上了（原料档案要用它），
                    # 那条注释已过期。留空的实际后果是**半成品算不出成本**
                    # （卷积的分母是"每 1 吨"的基准量，没有档案单位就没法换成元/kg），
                    # 而且界面上只显示"—"，看不出是缺单位。
                    unit=Uom.KG,
                    workshop=workshop,
                    remark="半成品（BOM 中间层）；计量单位见 BOM 行 unit")
            elif not dry and exists.product_type != ProductType.SEMI:
                # 有人手工把这条编码建成了成品。**不静默改类型** ——
                # 改类型会让它从产品列表默认视图里消失（默认只列 finished）。
                self.stderr.write(
                    f"⚠ {code} 已存在且不是半成品（product_type="
                    f"{exists.product_type}），跳过，请人工确认")
        return created

    # ---------- BOM 行 ----------
    def _seed_rows(self, dry):
        created = skipped = 0
        for parent_code, rows in BOM_ROWS.items():
            parent = Product.objects.filter(code=parent_code).first()
            if parent is None:
                self.stderr.write(f"⚠ 找不到 {parent_code}，跳过它的 BOM")
                continue
            expected_unit = (FINISHED_ROOT_UNIT if parent_code in FINISHED
                             else SEMI_ROOT_UNIT)

            root = Bom.objects.filter(product=parent,
                                      parent__isnull=True).first()
            if root is None:
                created += 1
                if dry:
                    created += len(rows)        # 连父都没有，逐行无法判定
                    continue
                root = Bom.objects.create(product=parent, quantity=1,
                                          unit=expected_unit)
            else:
                skipped += 1

            for kind, target, qty, loss, unit, remark in rows:
                # 查询条件与写入值分开：`material__isnull` 是**查询**条件，
                # 传给 create() 会直接 TypeError。
                base = {"product": parent, "parent": root}
                create_kw = dict(base, quantity=Decimal(qty),
                                 loss_rate=Decimal(loss), unit=unit,
                                 remark=remark,
                                 # 逐行标死"是否示意值"，**不让代码去推断**
                                 # （推断出来的来源同样是假设）。
                                 # 只有 NON_ILLUSTRATIVE 里那几行是纯单位换算、
                                 # 不含估算成分，其余全是行业区间/假设。
                                 is_illustrative=(
                                     (parent_code, target) not in NON_ILLUSTRATIVE))
                if kind == "semi":
                    material = Product.objects.filter(code=target).first()
                    if material is None:
                        if not dry:
                            self.stderr.write(f"⚠ 找不到半成品 {target}，跳过")
                        created += 1
                        continue
                    create_kw["material"] = material
                    # B1：material 非空时 material_name 不参与展示，
                    # 这里也不写 —— 写副本就是给"改名后一边新一边旧"留门。
                    filter_kw = dict(base, material=material)
                else:
                    create_kw["material_code"] = target
                    create_kw["material_name"] = RAW_NAMES[target]
                    filter_kw = dict(base, material__isnull=True,
                                     material_code=target)

                existing = Bom.objects.filter(**filter_kw).first()
                if existing is not None:
                    skipped += 1
                    # 只校正**规格里明确是"非估算"**的那几行（纯单位换算）。
                    # 其余行不动 —— 人工标过的"实测"不该被 seed 覆盖。
                    if (kind, target) and ((parent_code, target)
                                           in NON_ILLUSTRATIVE
                                           and existing.is_illustrative):
                        existing.is_illustrative = False
                        existing.save(update_fields=["is_illustrative"])
                else:
                    created += 1
                    if not dry:
                        Bom.objects.create(**create_kw)
        return created, skipped

    # ---------- 断言：结构 ----------
    def _assert_no_double_hang(self):
        """灌完之后跑一遍全量审计，**任何结构错误都让事务炸掉**。

        重点不是"能不能跑通"，而是这几条断言拦的都是**不报错**的错：

        * 父子双挂（袋 → 布 且 袋 → 淋膜布 → 布）：树很整齐，只多一条枝，
          而 MRP 跑出来布的需求是 2 倍，采购照着下单；
        * A4 半成品根行用了计件单位：`吨` 写成 `万个` 之后，"1 万个布"是
          循环定义，而下面每个数字看起来都很正常；
        * A6 父行 != Σ子行：漏挂一个子件时，所有数字各自都对，只是不再闭合；
        * A3 孤儿半成品：占着编码但在任何树上都看不到，于是有人再造一个；
        * path 前缀断裂：子树从所有前缀查询里消失，数据还在。

        ⚠ 双挂的判据必须**沿树走**（`tree_rows_of`），不能只看"同一 product 的行"：
        布那一行的 `product` 是半成品（淋膜布），不是成品袋。走查实现与
        `check_bom_tree` 共用一份，避免两边分叉。
        """
        from mdm.bom_tree import audit

        errors = audit()["errors"]
        if not errors:
            return
        hang = [e for e in errors if e["code"] == "material_double_hang"]
        if hang:
            raise AssertionError(
                f"灌进去的数据有父子双挂：{hang}。"
                f"布在淋膜那一层已被消耗，袋不许再吃一次 —— 否则 MRP 需求翻倍")
        raise AssertionError(f"灌完后的 BOM 树审计不通过：{errors}")

    def _assert_path_prefix(self):
        """path 必须承住父子关系，且全局唯一（前端拿它当 key）。

        这条是 0009 那个 bug 的防线：回填时 `update()` 只写库不回写内存对象，
        子节点读到父的空 path，于是 `path='000010/'` 而不是 `'000009/000010/'`。
        后果是**子树从所有前缀查询里消失**（数据还在），界面表现是"料没了而总数没变"。

        为什么要再查唯一性：`path` 是前端渲染的 key，重复 key 会让
        "展开一个、另一个跟着变" —— 这类 bug 极难归因。
        """
        rows = list(Bom.objects.all())
        for row in rows:
            if row.parent_id and not row.path.startswith(row.parent.path):
                raise AssertionError(
                    f"BOM {row.pk} 的 path={row.path!r} 不以父 path="
                    f"{row.parent.path!r} 开头（I3 断裂，子树会从查询里消失）")
        paths = [r.path for r in rows]
        if len(paths) != len(set(paths)):
            raise AssertionError("path 有重复 —— 前端拿它当 key，重复会让节点串位")

    def _assert_grammage(self):
        """V2：`布用量 ÷ 1万 ÷ 净面积 × 1000` 必须等于目标克重（±5%）。

        立体袋：1140 kg 淋膜布/万个 × (833.333/1000) = 950 kg 布/万个
                → 950/10000 kg/袋 × 1000 = 95 g/袋 → 95/0.950 = 100 g/m² ✓
        背心袋：140.4 kg 有色布/万个 → 14.04 g/袋 → 14.04/0.234 = 60 g/m² ✓

        这条最有效的地方：用量和规格**任何一个被改动**都会当场对不上，
        而两者的修改通常发生在不同时间、由不同的人做。
        """
        for code, area, target, source in GRAMMAGE_CHECKS:
            product = Product.objects.filter(code=code).first()
            if product is None:
                continue
            root = Bom.objects.filter(product=product, parent__isnull=True).first()
            if root is None:
                raise AssertionError(f"{code} 没有 BOM 根行，V2 无法验证")
            # 布料用量（每万个成品）：先找直接挂的半成品，再乘它每吨的布料占比。
            # 背心袋是"直接吃布"，立体袋是"吃淋膜布"，两种都要能算。
            fabric_per_wan = None
            for row in root.children.all():
                if not row.material_id:
                    continue
                sub_root = Bom.objects.filter(product=row.material,
                                              parent__isnull=True).first()
                if sub_root is None:
                    continue
                fabric_row = [c for c in sub_root.children.all()
                              if c.material and c.material.name.startswith("无纺布")]
                if fabric_row:
                    fabric_per_wan = (row.quantity
                                      * fabric_row[0].quantity / Decimal("1000"))
                    break
                if row.material.name.startswith("无纺布"):
                    fabric_per_wan = row.quantity
                    break
            if fabric_per_wan is None:
                raise AssertionError(f"{code} 的树里找不到布料行，V2 无法验证")

            # 单位链：kg ÷ 万个 ÷ m² × 1000 = g/m²（少乘 1000 就是 0.1 vs 100）
            kg_per_bag = fabric_per_wan / Decimal("10000")
            g_per_m2 = kg_per_bag * Decimal("1000") / area
            low = target * (1 - GRAMMAGE_TOLERANCE)
            high = target * (1 + GRAMMAGE_TOLERANCE)
            if not (low <= g_per_m2 <= high):
                raise AssertionError(
                    f"{code} 克重反算 {g_per_m2:.2f} g/m² 不在 {target}±5% 内"
                    f"（布 {fabric_per_wan:.3f} kg/万个 ÷ 10000 × 1000 ÷ {area} m²；"
                    f"规格来源：{source}）。"
                    f"说明用量或规格被改过 —— 两边必须同时对得上")
            self.stdout.write(
                f"  V2 {code}: {fabric_per_wan:.3f} kg/万个 → "
                f"{g_per_m2:.2f} g/m²（目标 {target}，{source}）")

    # ---------- 报告：三棵树各多少行物料 ----------
    def _report_tree_sizes(self):
        """打印每棵成品树的**物料行数**（不含根行），供与规格表对账。

        规格 §3 三张表的行数分别是 8 / 7 / 11。对不上说明有节点漏建、
        或者某条料挂到了两处（双挂）。
        """
        from mdm.bom_tree import tree_rows_of

        rows = list(Bom.objects.all())
        root_of = {}
        children_of = {}
        for row in rows:
            if row.parent_id is None:
                root_of.setdefault(row.product_id, row)
            else:
                children_of.setdefault(row.parent_id, []).append(row)
        parts = []
        for code in FINISHED:
            product = Product.objects.filter(code=code).first()
            if product is None:
                continue
            n = len(tree_rows_of(product.pk, root_of, children_of))
            parts.append(f"{code} {n} 行")
        self.stdout.write("每棵树的物料行数：" + " / ".join(parts))
