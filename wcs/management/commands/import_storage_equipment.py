"""把设备清单（.xls）导入仓储设备台账。

## 为什么要有这个命令，而不是让人手工录

清单有 179 个设备行、13 种单位、3 个 sheet，还有小计/备注/签署行夹在中间。
手工录一遍要两天，且必然漏行 —— 而漏行在台账里看不出来：少了 3 台四向车，
页面只是显示 10 台，没有任何地方会报警。

## 清单的四个结构坑（实测，解析时必须处理）

1. **合计/总价/备注/签署行混在数据里**（堆垛机库 117–126、多穿 45–54、AGV 14–23）。
   它们有的还有"数量"，直接按"数量>0"过滤会漏进来 → 按**名称关键词**排除。
2. **分区标题行**（「一、货架部分」「二楼南侧」）：只有 A 列有值、B 列空。
   它不是设备，但**决定后面设备的安装位置** → 当上下文，写进 location_desc。
3. **序号每个分区从 1 重来**（堆垛机库出现 7 次「1」）→ 序号不能当主键，
   本命令用「类型 + 全局序号」生成 code，天然唯一。
4. **单位混用 13 种**（台/套/个/组/米/m/㎡/平米/项/年/人天/卷/货位）→
   只有台/套类才谈得上逐台一码；米/㎡ 是工程量，不是设备。

## 三类处理（用户 2026-10-21 拍板）

- **A 单体设备**：台/套 + 命中白名单 → **逐台一条**（数量 4 = 4 条台账）
- **B 批量件**：其余有数量的 → **一条 + 数量写 qty_note**（暂存模组 180 台不建 180 条）
- **C 非设备**：安装费/运输/调试/质保/强弱电/护栏/平台/地轨 → **跳过**

## 幂等

按 `code` update_or_create：重复跑不会产生重复台账，只会把规格刷新成最新清单值。
**不删除**清单里已没有的设备（删了会连带丢报警与任务关联）——
真要清理请人工确认后单独处理。
"""

import re

from django.core.management.base import BaseCommand, CommandError

from wcs.models import EquipmentStatus, EquipmentType, LibraryKind, WcsEquipment

# ---------- 分类规则 ----------

# C 类：花钱买了、但东西本身不干活 —— 费用项 / 土建项 / 纯结构件
SKIP_WORDS = (
    "安装", "运输", "调试", "陪产", "质保", "包装", "强弱电", "护栏", "护网",
    "钢平台", "塌台", "地轨", "轨道", "滑触线", "桥架", "动力柜", "控制柜",
    "电控", "设计费", "新增费用", "实施工具", "反光筒", "反光贴", "防撞",
    "检修平台", "支架", "线缆", "电缆", "安全门",
)

# 检测与识别设备（2026-11-12 从「附件」里拆出来，对齐国标术语的同类大类）：
# 入库外形检测 / 称重模块 / 扫码仪 / 固定条码扫描设备BCR 在现场是同一种东西 ——
# 装在线上、只报结果（合格/超差/重量/条码）、不执行动作。
# 它们要接采集（IoT），所以不能和「显示屏 / 充电桩 / 控制系统」一起归到附件。
INSPECTION_WORDS = ("检测", "称重", "扫码", "条码", "BCR", "计量")

# 附件/控制件：有数量、但没有独立运行状态 —— 归 B 类批量件。
# 为什么单列一张表而不是靠 A_CLASS 的否定：清单里「RGV」既是设备名，
# 也出现在「RGV 控制系统」里；只靠包含匹配会把控制柜算成一台 RGV。
ATT_WORDS = (
    "控制系统", "定位系统", "电控", "配件", "检测", "称重", "扫码", "显示",
    "触摸", "LCD", "LED", "无线AP", "AP及", "支架", "模组", "电源", "充电桩",
    "安全门", "转运车", "调度管理",
)

# A 类：单体执行设备（逐台一码）。键是清单里的名称关键词。
# 顺序有意义：先匹配先赢（「机器人拆码垛系统」不能被后面的再匹配一次）。
A_CLASS = (
    ("堆垛机本体", EquipmentType.STACKER),
    ("四向穿梭车", EquipmentType.SHUTTLE),
    ("三合一提升机", EquipmentType.LIFT),
    ("提升机", EquipmentType.LIFT),
    ("RGV", EquipmentType.RGV),
    ("双链输送机", EquipmentType.CONVEYOR),
    ("辊道输送机", EquipmentType.CONVEYOR),
    ("辊道移栽机", EquipmentType.CONVEYOR),
    ("直线辊筒输送机", EquipmentType.CONVEYOR),
    ("移载机", EquipmentType.CONVEYOR),
    ("KBK", EquipmentType.HOIST),
    ("液压升降平台", EquipmentType.LIFTER),
    ("机器人拆码垛", EquipmentType.DEPALLETIZER),
    ("堆高叉车 AGV", EquipmentType.AGV),
    ("堆高叉车AGV", EquipmentType.AGV),
)

PREFIX = {
    EquipmentType.STACKER: "STACKER",
    EquipmentType.SHUTTLE: "SHUTTLE",
    EquipmentType.LIFT: "LIFT",
    EquipmentType.RGV: "RGV",
    EquipmentType.CONVEYOR: "CONV",
    EquipmentType.HOIST: "HOIST",
    EquipmentType.LIFTER: "LIFTER",
    EquipmentType.AGV: "AGV",
    EquipmentType.DEPALLETIZER: "DEPAL",
    EquipmentType.RACK: "RACK",
    EquipmentType.OTHER: "ATT",
}

# sheet 名 → 所属库区（清单里的 sheet 名带编号前缀，用包含匹配）
SHEET_LIBRARY = (
    ("堆垛机库", LibraryKind.STACKER),
    ("多穿", LibraryKind.MULTI),
    ("四向车", LibraryKind.MULTI),
    ("AGV", LibraryKind.WORKSHOP),
)


def _s(v):
    """单元格 → 去空格字符串。xlrd 的整数浮点带 .0，要抹掉。"""
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v == int(v) else str(v)
    return str(v).strip()


def _qty(v):
    """数量列 → int。空或非数字一律 0，交给分类逻辑判断。"""
    s = _s(v)
    if not s:
        return 0
    try:
        return int(float(s))
    except (TypeError, ValueError):
        return 0


def _num(pattern, text, cast=float):
    m = re.search(pattern, text)
    if not m:
        return None
    try:
        return cast(m.group(1))
    except (TypeError, ValueError):
        return None


def parse_spec(name, raw):
    """把「技术规格」那串人话抽成结构化键值。

    原则：**抓不到就不写**。宁可详情页少一个字段，也不要编一个看起来像真的数
    （把"承载 2T"猜成别的型号的载重，比空着更糟）。原文永远保留在 spec.raw。
    """
    spec = {"raw": raw} if raw else {}
    if not raw:
        return spec

    # 载重：「额载 1000kg」「承载 2T」「单次 ≤500kg」
    # ⚠ 关键字后面可能是空格，也可能是全角冒号或换行 —— 清单里三种都有
    m = re.search(r"(?:额载|承载|负载|单次)[：:\s]*[≤<]?\s*([\d.]+)\s*(kg|KG|t|T)", raw)
    if m:
        v = float(m.group(1))
        spec["load_kg"] = int(v * 1000) if m.group(2).lower() == "t" else int(v)

    # 外形：W1020,L2280,H900 → 三段；600×400 → 两段（周转箱）
    m = re.search(r"W\s*(\d+)\s*,\s*L\s*(\d+)\s*,\s*H\s*(\d+)", raw, re.I)
    if m:
        spec["width_mm"], spec["length_mm"], spec["height_mm"] = (
            int(m.group(1)), int(m.group(2)), int(m.group(3)))
    else:
        m = re.search(r"(\d+)\s*[×x]\s*(\d+)", raw)
        if m:
            spec["box_w_mm"], spec["box_h_mm"] = int(m.group(1)), int(m.group(2))

    # 高度：「堆垛机高度：22175mm」「货架高度约 21.7m」
    m = re.search(r"(?:堆垛机高度|货架高度约)[：:\s]*([\d.]+)\s*(mm|m)", raw)
    if m:
        v = float(m.group(1))
        spec["height_mm"] = int(v) if m.group(2) == "mm" else int(v * 1000)

    # 货架三维：4 排 × 13.5 列 × 17 层
    m = re.search(r"(\d+(?:\.\d+)?)\s*排\s*[×x]\s*(\d+(?:\.\d+)?)\s*列\s*[×x]\s*(\d+)\s*层", raw)
    if m:
        spec["rows"] = float(m.group(1))
        spec["cols"] = float(m.group(2))
        spec["levels"] = int(m.group(3))

    aisles = _num(r"(\d+)\s*个?巷道", raw, int)
    if aisles:
        spec["aisles"] = aisles
    if "levels" not in spec:
        lv = _num(r"(\d+)\s*层", raw, int)
        if lv:
            spec["levels"] = lv
    if "双深" in raw or "双伸" in raw:
        spec["depth"] = 2
    elif "单深" in raw or "单伸" in raw:
        spec["depth"] = 1

    slots = _num(r"货位[：:\s]*([\d]+)\s*个", raw, int)
    if slots:
        spec["slots"] = slots

    sp = _num(r"([\d.]+)\s*m/s", raw, float)
    if sp:
        spec["speed_mps"] = sp

    dur = _num(r"连续\s*(\d+)\s*h", raw, int)
    if dur:
        spec["endurance_h"] = dur
    return spec


class Command(BaseCommand):
    help = "从设备清单 .xls 导入仓储设备台账（幂等，按 code 更新）"

    def add_arguments(self, parser):
        parser.add_argument("xls", help="设备清单 .xls 路径")
        parser.add_argument("--dry-run", action="store_true",
                            help="只解析并打印统计，不写库")
        parser.add_argument("--verbose", action="store_true",
                            help="逐行打印分类结果")

    def handle(self, *args, **opts):
        try:
            import xlrd
        except ImportError:
            raise CommandError("缺少 xlrd（读 .xls 用）。装：pip install xlrd==2.0.1")

        try:
            book = xlrd.open_workbook(opts["xls"])
        except Exception as exc:                        # noqa: BLE001
            raise CommandError(f"打不开 {opts['xls']}：{exc}")

        self.created = 0
        self.updated = 0
        self.counter = {}
        stats = {"A": 0, "B": 0, "C": 0, "RACK": 0, "rows": 0}
        skipped = []

        for sheet in book.sheets():
            library = self._library_of(sheet.name)
            if library is None:
                self.stdout.write(f"  · 跳过 sheet「{sheet.name}」（不是设备清单页）")
                continue
            self.stdout.write(self.style.MIGRATE_HEADING(
                f"\n【{sheet.name}】共 {sheet.nrows} 行 → 库区 {library}"))

            location = ""                               # 当前分区（设备继承它）
            for r in range(4, sheet.nrows):             # 前 4 行是表头/客户/日期
                cells = [sheet.cell_value(r, c)
                         for c in range(min(10, sheet.ncols))]
                name = _s(cells[1])
                brand = _s(cells[2])
                model_no = _s(cells[3])
                raw_spec = _s(cells[4])
                unit = _s(cells[5])
                qty = _qty(cells[7]) if len(cells) > 7 else 0
                stats["rows"] += 1

                if not name:
                    # 分区标题行（「一、货架部分」「二楼南侧」）是**只有 A 列有值、
                    # B 列空**的行。一开始只读 B 列，于是全被判成空行 continue 掉，
                    # 结果所有设备的 location 都是空 —— 台账里"这台设备在哪"答不出来。
                    head = _s(cells[0]) if cells else ""
                    if head and (head[0] in "一二三四五六七八九十"
                                 or "部分" in head or head.endswith(("侧", "层"))):
                        location = head
                        if opts["verbose"]:
                            self.stdout.write(f"      分区 → {location}")
                    continue
                # ① 合计/总价/备注/签署
                if self._is_footer(name):
                    skipped.append((sheet.name, r + 1, name, "合计/备注/签署"))
                    continue
                # ③ C 类：费用 / 土建
                if any(w in name for w in SKIP_WORDS):
                    skipped.append((sheet.name, r + 1, name, "非设备（费用/土建）"))
                    stats["C"] += 1
                    continue
                # ④ D 类：货架系统（不逐货位）
                if "货架" in name:
                    self._save(name, brand, model_no, EquipmentType.RACK, library,
                               location or name, parse_spec(name, raw_spec), "",
                               opts)
                    stats["RACK"] += 1
                    continue

                # ⑤ A / B 类
                etype, per_unit = self._classify(name, unit, qty)
                spec = parse_spec(name, raw_spec)
                if per_unit:
                    # 逐台一码：4 台双链输送机 → 4 条
                    for _ in range(max(qty, 1)):
                        self._save(name, brand, model_no, etype, library,
                                   location, spec, "", opts)
                        stats["A"] += 1
                else:
                    note = f"共 {qty} {unit or '台'}，本行 1 条" if qty else ""
                    self._save(name, brand, model_no, etype, library,
                               location, spec, note, opts)
                    stats["B"] += 1

        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING("=== 统计 ==="))
        self.stdout.write(f"  扫描行数          {stats['rows']}")
        self.stdout.write(f"  A 单体设备        {stats['A']} 条（逐台一码）")
        self.stdout.write(f"  B 批量件          {stats['B']} 条（一条 + 数量备注）")
        self.stdout.write(f"  D 货架系统        {stats['RACK']} 条")
        self.stdout.write(f"  C 跳过（非设备）  {stats['C']} 行")
        self.stdout.write(f"  新建 {self.created} / 更新 {self.updated}")
        if skipped and opts["verbose"]:
            self.stdout.write("\n  被跳过的行：")
            for row in skipped[:40]:
                self.stdout.write(f"    {row[0]} 第{row[1]}行「{row[2]}」—— {row[3]}")
        if opts["dry_run"]:
            self.stdout.write(self.style.WARNING("\n  --dry-run：未写库"))
        else:
            self.stdout.write(self.style.SUCCESS("\n  已写入"))

    # ---------- 辅助 ----------

    @staticmethod
    def _library_of(sheet_name):
        for kw, lib in SHEET_LIBRARY:
            if kw in sheet_name:
                return lib
        return None

    @staticmethod
    def _is_footer(name):
        return any(w in name for w in ("小计", "总价", "合计", "备注", "购货方",
                                       "供货方", "税率", "优惠", "折扣"))

    @staticmethod
    def _classify(name, unit, qty):
        """→ (设备类型, 是否逐台一码)。「套」也逐台：一套 KBK 就是一台可监控设备。"""
        # 检测识别优先于附件：ATT_WORDS 里也有「检测」，若先判附件，
        # 「入库外形检测」会永远归到其他辅助设备，永远接不上采集。
        if any(w in name for w in INSPECTION_WORDS):
            return EquipmentType.INSPECTION, False
        # 附件优先于 A 类：「RGV 控制系统」不能被判成一台 RGV
        if any(w in name for w in ATT_WORDS):
            return EquipmentType.OTHER, False
        for kw, etype in A_CLASS:
            if kw in name:
                return etype, (unit in ("台", "套", "") and qty > 0)
        return EquipmentType.OTHER, False

    def _next(self, prefix):
        self.counter[prefix] = self.counter.get(prefix, 0) + 1
        return f"{prefix}-{self.counter[prefix]:02d}"

    def _save(self, name, brand, model_no, etype, library, location, spec,
              qty_note, opts):
        """写一条台账。新建时状态默认「离线」——
        还没接过心跳就显示在线，是骗人。"""
        code = self._next(PREFIX[etype])
        if opts["verbose"]:
            self.stdout.write(f"      [{code}] {name} @ {location}")
        if opts["dry_run"]:
            return
        fields = {
            "name": name,
            "equipment_type": etype,
            "brand": "" if brand == "/" else brand,
            "model_no": "" if model_no == "/" else model_no,
            "library": library,
            "location_desc": location[:64],
            "spec": spec,
            "qty_note": qty_note[:64],
        }
        obj, is_new = WcsEquipment.objects.update_or_create(
            code=code, defaults=fields)
        if is_new:
            # update_or_create 建记录时用的是**模型默认值**（offline），
            # 所以这里不用再写 status —— 显式再写一次反而多一次 UPDATE。
            self.created += 1
        else:
            self.updated += 1
