"""按区域给「缺坐标」的机台生成模拟坐标（示意值，可反复执行）。

为什么要有这个命令
------------------
`seed_layout` 是按**车间台数计划**布点的（制布 10 / 凹印 15 / 淋膜 20 / 制袋 80），
计划外的车间（吹膜、柔印的演示设备）它刻意不动 —— 所以库里长期留着 5 台没坐标的机台：
    MC-BL-01 / MC-BL-02（吹膜，blown-10 区）
    MC-FL-01 / MC-FL-02 / MD-FLEXO-01（柔印/复合，flexo 区）

这 5 台卡住的是三级孪生的验收：「布点覆盖率」永远只能到 125/130，
而画面上它们会落进"未布点"托盘，看起来像系统缺数据。

本命令的定位：**通用兜底**，按「所属区域」而不是「车间计划」排布，
把 pos_x 为空的机台摆进一个规整网格里。它与 seed_layout 互补：
    seed_layout        → 有台数规划的主力车间，按车间排
    sim_machine_layout → 其余零散机台，按区域补

⚠️ 生成的坐标是**示意值，不是测量值**
  · 单位 mm，相对所属区域左上角，Y 向南为正（与 SpaceZone.ox/oy 同语义）；
  · 网格步长 = 该机台占地宽 + `MACHINE_LAYOUT_SIM["gap_mm"]`（默认净间距 1 米）；
  · 不考虑柱网、承重、安全通道、物流方向；
  · **不能用于施工、设备排布评审或安全距离计算**。
  拿到 CAD 或现场实测后直接 UPDATE `pos_*` 五个字段覆盖即可，前端与接口零改动
  （前端读的是接口里的 pos_*，不读本命令）。

参数从哪来
----------
默认全部读 `settings.MACHINE_LAYOUT_SIM`（配置入口在 settings.py），
命令行参数只用于**临时覆盖**（调参试验），不写回配置。
  这样"正式口径"只有一个地方，不会出现"命令行跑过之后就不知道库里是哪个口径排的"。

护栏：谁不许被示意值覆盖（A06）
----------------------------
本命令产生的是**示意值**，所以它有一条硬护栏。默认**跳过**两类机台：

  ① `pos_src ∈ {cad, field}` —— 图纸解析 / 现场实测，是量出来的真值；
  ② `pos_src == none` **且已有坐标** —— 来源不明，可能有人手工动过；
     被重排就会静默标成 `sim`，"来源不明"这个信息事后查不回来。

`pos_src == none` **且没有坐标**的机台**不跳过**：那是新机台的初始态，
必须能被本命令布点，否则命令对新建机台彻底失效（而且它会打印"布点 0 台"，
看起来像"没有需要补的"——静默空操作）。判据只有一份，见
`Machine.is_protected_from_sim`。

没有这条护栏，将来某个人跑一次 `sim_machine_layout --all` 就会把真实量出来的
坐标冲掉，**而且不报错**——命令照样打印"布点 130 台"。真要重排那些机台，
必须显式加 `--force`：把"覆盖权威数据"变成一个需要打字的动作。
本命令排过的机台会把 `pos_src` 标成 `sim`；被跳过的机台在输出里**点名**列出。

用法
----
    python manage.py sim_machine_layout --dry-run     # 只看会改什么
    python manage.py sim_machine_layout              # 只补 pos_x 为空的
    python manage.py sim_machine_layout --all        # 只打印影响面，**不执行**（缺 --yes，退出码 2）
    python manage.py sim_machine_layout --all --yes  # 真的全量重排（仍跳过 cad/field）
    python manage.py sim_machine_layout --all --yes --force  # 连 cad/field 也覆盖（极危险，一般不该用）

`--all` 为什么要 `--yes`：它会重排已有坐标。今天 125 台是 grid（命令自己摆的，
重排无害），但 A05/A07 上线后可能有人手工微调过某台位置却仍标 grid ——
一次 `--all` 就把那处微调**静默冲掉**，界面上只是"位置变了"，没有报警。
不加 `--yes` 时退出码是 **2（参数不完整）**，不是 1（1 在本项目约定为"体检失败"）。

退出码
------
    0 = 全部机台都有坐标了
    1 = 仍有机器排不进去（区域太小 / 区域为空 / 区域尺寸异常），需要人看一眼
"""

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.models import Machine, PosSource, SpaceZone

# 一屏/一个区里最多摆多少行 —— 防御性上限。
# 为什么要有：如果某个区域的 h 被填成一个天文数字，网格会算出几万行，
# 命令会跑很久且没有意义。超过这个行数就当作"区域尺寸异常"报出来，不硬排。
MAX_ROWS = 200


def _cfg():
    """读配置。集中在这里，方便测试时 monkeypatch，也让"默认值只定义一次"。"""
    c = getattr(settings, "MACHINE_LAYOUT_SIM", {}) or {}
    default_w, default_h = c.get("default_size_mm", (2400, 2000))
    return {
        "gap": int(c.get("gap_mm", 1000)),
        "margin": int(c.get("margin_mm", 800)),
        "default_w": int(default_w),
        "default_h": int(default_h),
        "max_per_row": int(c.get("max_per_row", 0) or 0),
        "origin": c.get("origin", "nw"),
    }


def _rect(m):
    """机台的占地矩形 (x0, y0, x1, y1)，缺尺寸用默认值补。

    为什么不是直接读 pos_w/pos_h：库里 5 台机台的尺寸字段也是空的（None），
    只用 pos_x/pos_y 判非空会让"补了坐标但没尺寸"的设备画成一个点。
    """
    cfg = _cfg()
    w = m.pos_w or cfg["default_w"]
    h = m.pos_h or cfg["default_h"]
    return m.pos_x, m.pos_y, m.pos_x + w, m.pos_y + h


def _overlaps(a, b):
    """两个矩形是否相交。贴边（a.x1 == b.x0）不算相交 —— 那是合法相邻。"""
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


class Command(BaseCommand):
    help = "按所属区域为缺坐标的机台生成模拟坐标（示意值，非测量值）"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印会改什么，不写库")
        parser.add_argument("--all", action="store_true",
                            help="区域内所有机台全部重排（会覆盖已有坐标，必须同时给 --yes）")
        parser.add_argument("--yes", action="store_true",
                            help="确认执行 --all 的全量重排（不给则只打印影响面并退出码 2）")
        parser.add_argument("--force", action="store_true",
                            help="连受保护的机台（cad/field、及 none 且已有坐标）也覆盖；默认跳过它们")
        # 以下只做临时覆盖，不写回配置 —— 正式口径以 settings.MACHINE_LAYOUT_SIM 为准
        parser.add_argument("--gap", type=int, default=None,
                            help="临时覆盖净间距（mm），默认读配置")
        parser.add_argument("--margin", type=int, default=None,
                            help="临时覆盖距区域边线的留白（mm）")
        parser.add_argument("--width", type=int, default=None,
                            help="临时覆盖默认占地宽（mm），仅对缺 pos_w 的机台生效")
        parser.add_argument("--height", type=int, default=None,
                            help="临时覆盖默认占地深（mm）")
        parser.add_argument("--max-per-row", type=int, default=None,
                            help="临时覆盖每行台数；0 = 按区域宽度自动算")

    def handle(self, *args, **opts):
        cfg = _cfg()
        # 命令行覆盖写回 cfg（只在本次进程内生效，不落配置）
        if opts["gap"] is not None:
            cfg["gap"] = opts["gap"]
        if opts["margin"] is not None:
            cfg["margin"] = opts["margin"]
        if opts["width"] is not None:
            cfg["default_w"] = opts["width"]
        if opts["height"] is not None:
            cfg["default_h"] = opts["height"]
        if opts["max_per_row"] is not None:
            cfg["max_per_row"] = opts["max_per_row"]

        dry = opts["dry_run"]
        redo_all = opts["all"]
        force = opts["force"]
        yes = opts["yes"]

        self.stdout.write(
            f"{'[dry-run] ' if dry else ''}排布口径：净间距 {cfg['gap']}mm、"
            f"留白 {cfg['margin']}mm、默认占地 {cfg['default_w']}×{cfg['default_h']}mm、"
            f"每行 {'自动' if not cfg['max_per_row'] else cfg['max_per_row']} 台"
            f"{'（--all 全量重排）' if redo_all else '（只补缺坐标的）'}"
            f"{'【--force：连图纸/实测坐标也覆盖】' if force else ''}")
        self.stdout.write("")

        # ---------------- `--all` 的闸门：先报影响面，再要 --yes ----------------
        #
        # 为什么 --all 必须二次确认：它会重排**已有坐标**的机台。
        # 今天 125 台是 grid（都是命令摆的，重排无害），但 A05/A07 上线后，
        # 可能有人手工微调过某台位置却仍标 grid —— 一次 `--all` 就把那处
        # 微调**静默冲掉**，画面上只是"位置变了"，没有任何报警。
        #
        # 为什么退出码是 2 而不是 1：本项目约定 1 = "体检失败"（如排不下）。
        # 参数不完整是另一类问题，混用会让 CI 把"忘了加 --yes"当成数据不合格。
        if redo_all:
            impact = self._impact(force)
            self._print_impact(impact, force)
            if not dry and not yes:
                self.stdout.write(self.style.ERROR(
                    "这是全量重排，会覆盖已有坐标。确认无误请加 --yes："
                    "\n    python manage.py sim_machine_layout --all --yes"))
                # 退出码 2 = 参数不完整（不是体检失败 1），CI 要能区分这两种。
                raise SystemExit(2)

        total_placed = 0
        total_skip = 0
        placed_from_empty = 0      # 其中"本次从无坐标变成有坐标"的台数（干跑报数要用）
        # 被护栏拦下的机台编码（跨区域汇总，最后一次性点名）。
        # 为什么要汇总而不是只写进每行统计：用户要看的是"具体哪几台没被摆"，
        # 只报个数的话，下次他就会用 --force 一把梭，护栏等于不存在。
        protected_skipped = []
        # 按区域分组处理：坐标是"相对区域"的，跨区域混排没有意义。
        # related_name 是 `machines`（见 mdm/models.py 的 Machine.space_zone），
        # 写成别的名字会在第一次运行时抛 FieldError —— 这是故意的：宁可启动就报错，
        # 也不要静默跳过所有区域（那会让人以为"没有需要排的机台"）。
        zones = (SpaceZone.objects
                 .filter(machines__isnull=False)
                 .distinct()
                 .order_by("code"))

        for zone in zones:
            machines = list(Machine.objects.filter(space_zone=zone).order_by("code"))

            # ---- 护栏：受保护的坐标不许被示意值覆盖 ----
            # 保护集 = cad/field（图纸/实测）+ **none 且已有坐标**（来源不明，
            # 可能有人手工动过）。`none` 且没有坐标的**不保护**——那是新机台的
            # 初始态，必须能被布点，否则本命令对新建机台彻底失效（判据与理由
            # 完整写在 `Machine.is_protected_from_sim` 的 docstring 里）。
            #
            # 注意这里过滤的是 candidates，而不是 todo：`--all` 的 todo 本来就是
            # "区域内所有机台"，只在 todo 里过滤等于漏掉 --all 这条最危险的路。
            # 被拦下的机台**仍然留在 machines 里**参与 placed_rects 计算——
            # 它们真实占着地面，新摆的机台不能压上去。
            if force:
                candidates = machines
            else:
                guarded = [m for m in machines if m.is_protected_from_sim]
                if guarded:
                    protected_skipped.extend(m.code for m in guarded)
                candidates = [m for m in machines if not m.is_protected_from_sim]

            todo = candidates if redo_all else [m for m in candidates if m.pos_x is None]
            if not todo:
                continue

            # 已占位矩形。
            #  · 只补缺坐标时：所有已有坐标的机台都占着地面；
            #  · --all 重排时：原本可以清空（因为全都要重排），但**被护栏拦下的
            #    机台不会动**——它们的位置必须继续算作已占用，否则命令会把另一台
            #    机台正好摆到那台实测设备的身上，画面上两台叠在一起。
            #    这是"加护栏"引入的新风险，靠这一行兜住。
            if redo_all:
                placed_rects = [_rect(m) for m in machines
                                if m.pos_x is not None and m.is_protected_from_sim]
            else:
                placed_rects = [_rect(m) for m in machines if m.pos_x is not None]

            # 网格参数：列数由区域宽度决定，行数够不够后面再判
            cell_w = max([(m.pos_w or cfg["default_w"]) for m in todo] or [cfg["default_w"]])
            cell_h = max([(m.pos_h or cfg["default_h"]) for m in todo] or [cfg["default_h"]])
            step_x = cell_w + cfg["gap"]
            step_y = cell_h + cfg["gap"]
            usable_w = zone.w - 2 * cfg["margin"]
            usable_h = zone.h - 2 * cfg["margin"]
            if usable_w <= 0 or usable_h <= 0:
                self.stdout.write(self.style.WARNING(
                    f"{zone.code:12} 区域尺寸 {zone.w}×{zone.h}mm 容不下 {cfg['margin']}mm 留白，跳过"))
                total_skip += len(todo)
                continue

            cols = max(1, (usable_w + cfg["gap"]) // step_x)
            if cfg["max_per_row"]:
                cols = min(cols, cfg["max_per_row"])
            rows_needed = (len(todo) + cols - 1) // cols
            if rows_needed > MAX_ROWS:
                self.stdout.write(self.style.WARNING(
                    f"{zone.code:12} 需要 {rows_needed} 行（上限 {MAX_ROWS}），疑似区域尺寸异常，跳过"))
                total_skip += len(todo)
                continue

            placed_here = 0
            out_of_room = []
            # 行优先走格子；已被真数据占掉的格子跳过（只补缺时会遇到）
            for idx, m in enumerate(todo):
                w = m.pos_w or cfg["default_w"]
                h = m.pos_h or cfg["default_h"]
                cell = self._find_free_cell(
                    idx, w, h, cols, cfg, placed_rects, zone, step_x, step_y, len(todo))
                if cell is None:
                    out_of_room.append(m.code)
                    continue
                x, y = cell
                # 干跑时要算"执行后有几台有坐标"，而这台**原本有没有坐标**决定了
                # 它是"净增"还是"原地重排"。分开计数才能诚实地报数：
                # 干跑 + --all 时把已在库的 130 台也加一遍，会打出"有坐标 257 台"
                # 这种根本不可能的数字（旧的实现就是这么算的）。
                if m.pos_x is None:
                    placed_from_empty += 1
                if not dry:
                    m.pos_x, m.pos_y = x, y
                    if m.pos_w is None:
                        m.pos_w = w
                    if m.pos_h is None:
                        m.pos_h = h
                    if m.pos_rot is None:
                        m.pos_rot = 0
                    # A06：谁产生坐标谁标注来源。这里是示意布点，标 sim。
                    # 不标的话，这条坐标的来源就只活在本命令的源码里，
                    # 库上一点痕迹都没有。
                    m.pos_src = PosSource.SIM
                    m.save(update_fields=["pos_x", "pos_y", "pos_w", "pos_h",
                                          "pos_rot", "pos_src", "updated_at"])
                placed_rects.append((x, y, x + w, y + h))
                placed_here += 1
                if dry:
                    self.stdout.write(f"    {m.code:14} → ({x}, {y})  {w}×{h}mm")

            total_placed += placed_here
            total_skip += len(out_of_room)
            line = (f"{zone.code:12} 待排 {len(todo):3} | 布点 {placed_here:3} | "
                    f"网格 {cols} 列 × {rows_needed} 行 | 区 {zone.w}×{zone.h}mm")
            if out_of_room:
                line += f" | ⚠ 排不下：{', '.join(out_of_room)}"
                self.stdout.write(self.style.WARNING(line))
            else:
                self.stdout.write(line)

        # ---------------- 收尾：报"还剩多少"，并据此定退出码 ----------------
        left = Machine.objects.filter(pos_x__isnull=True).count()
        blank_zone = Machine.objects.filter(space_zone__isnull=True).count()
        # dry-run 没有写库，直接数 left 会永远等于"改之前"，于是干跑恒定失败 ——
        # 那会让"干跑通过"这件事失去意义（和本项目反复在治的"空集断言永远为真"
        # 是同一类错误，只是方向相反：永远为假）。所以干跑要算"假如执行完还剩几台"。
        will_be_left = max(left - total_placed, 0) if dry else left
        # "有坐标 N 台"：干跑时只加**本来没坐标**的那几台，
        # 不能加全部布点数（--all 下它们本来就算过一次了）。
        have_pos = (Machine.objects.filter(pos_x__isnull=False).count()
                    + (placed_from_empty if dry else 0))

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS(
            f"{'[dry-run] ' if dry else ''}合计：布点 {total_placed} 台，排不下 {total_skip} 台"))
        if protected_skipped:
            # 点名，不只报数：下次有人想"一把梭"时，得先看到这几个编码。
            self.stdout.write(self.style.WARNING(
                f"⚠ 按护栏跳过 {len(protected_skipped)} 台受保护的机台"
                f"（cad/field 图纸实测、或 none 且已有坐标 = 来源不明），"
                f"坐标一个字节都没改："))
            self.stdout.write(self.style.WARNING(
                f"    {', '.join(sorted(protected_skipped))}"))
            self.stdout.write(
                "  这些是量出来的坐标或来源不明的数据，示意布点不许覆盖。"
                "确实要重排请显式加 --force。")
        self.stdout.write(
            f"{'若执行后' if dry else '当前'}状态：机台 {Machine.objects.count()} 台"
            f" | 有坐标 {have_pos} 台"
            f" | 仍缺坐标 {will_be_left} 台 | 无归属区域 {blank_zone} 台")

        if will_be_left or blank_zone:
            self.stdout.write(self.style.ERROR(
                "仍有机器没有坐标。区域尺寸/归属不对时本命令不会硬排 —— "
                "先修数据，再重跑。"))
            raise SystemExit(1)

    # ------------------------------------------------------------------
    def _impact(self, force):
        """`--all` 会动到哪些机台？动手**之前**按来源分档数一遍。

        为什么不用后面循环里的计数器：那是"已经改完之后"的结果。
        人需要的是执行前看到"哪一档要被覆盖几台"，看到之后才决定要不要加
        `--yes`。"先做再报"等于没得选。
        """
        from collections import Counter

        # 只统计**已归属区域**的机台：坐标是相对区域的，没有区域就排不进去，
        # 把它们算进"将重排"是虚报。
        qs = Machine.objects.filter(space_zone__isnull=False)
        no_zone = Machine.objects.filter(space_zone__isnull=True).count()

        # 分组用**同一份判据**（is_protected_from_sim），不另写一套条件：
        # 影响面和实际执行必须同源，否则"说跳过 3 台、实际跳过 5 台"这种事
        # 会在最需要信任的输出上发生。
        rearrange, skip = Counter(), Counter()
        for m in qs:
            (skip if (m.is_protected_from_sim and not force) else rearrange)[m.pos_src] += 1

        return {
            "rearrange": rearrange,
            "skip": skip,
            # `none` 且**已有坐标**：这是"来源不明"的那批，也是唯一会真的丢信息的
            # （被重排后变成 sim，事后无法还原）。单列出来（见 models 里
            # is_protected_from_sim 的 docstring）。
            "none_with_pos": qs.filter(pos_src=PosSource.NONE,
                                       pos_x__isnull=False).count(),
            "no_zone": no_zone,
        }

    def _print_impact(self, impact, force):
        """打印影响面。六档全列（含 0），因为"cad 0"本身是结论，不该被省掉。"""
        def fmt(counter):
            return " / ".join(f"{value} {counter.get(value, 0)}"
                              for value, _label in PosSource.choices)

        total_re = sum(impact["rearrange"].values())
        total_skip = sum(impact["skip"].values())
        n_none_pos = impact["none_with_pos"]
        self.stdout.write("全量重排影响面（--all）：")
        self.stdout.write(f"  将重排 {total_re} 台（{fmt(impact['rearrange'])}）")
        self.stdout.write(
            f"  将跳过 {total_skip} 台（{fmt(impact['skip'])}）"
            f"{'  ← --force：不跳过任何来源' if force else ''}")
        # 这一行是硬要求，不是装饰。它是"来源不明"那批唯一的出口：
        # 默认跳过时人要看到"有 N 台我没敢动"；--force 时要看到"这 N 台的信息会消失"。
        if force:
            self.stdout.write(self.style.WARNING(
                f"  其中 none 且已有坐标 {n_none_pos} 台将被标成 sim"
                f"（来源由「不明」变成「模拟」——这个信息事后无法还原）"))
        else:
            self.stdout.write(self.style.WARNING(
                f"  其中 none 且已有坐标 {n_none_pos} 台默认跳过"
                f"（来源不明，可能有人手工动过；加 --force 才会被重排并标成 sim）"))
        if impact["no_zone"]:
            self.stdout.write(
                f"  未归属区域、本命令不处理的机台：{impact['no_zone']} 台")

    # ------------------------------------------------------------------
    def _find_free_cell(self, idx, w, h, cols, cfg, placed_rects, zone, step_x, step_y, total):
        """从第 idx 个格子开始向右下找第一个空位；找不到返回 None。

        为什么从 idx 开始而不是每次从 0 开始：只补缺时，前面几个格子可能被
        真数据占着；从 0 开始会让每台机台都重复扫一遍，且容易把多台新机台
        摞在同一个格子上（因为 placed_rects 是边放边加的，逻辑上没错但慢且难读）。
        """
        margin = cfg["margin"]
        for k in range(idx, idx + cols * MAX_ROWS):
            cx = k % cols
            cy = k // cols
            x = margin + cx * step_x
            y = margin + cy * step_y
            # 不许越出区域（右上角也不能出）
            if x + w > zone.w - margin or y + h > zone.h - margin:
                continue
            if any(_overlaps((x, y, x + w, y + h), r) for r in placed_rects):
                continue
            return x, y
        return None
