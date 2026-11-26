"""给历史机台补「坐标来源」标注（A06，一次性工具）。

这是什么
--------
`Machine.pos_src`（坐标来源）是 A06 新加的列。新加列时存量数据全是默认值
`none`（未标注）——而实际上它们是有来源的，只是当年没地方记：
  · 125 台由 `seed_layout` 按车间台数规划摆成网格；
  · 5 台由 `sim_machine_layout` 按所属区域尺寸模拟布点。
本命令把这些"事实上已知、但没落库"的来源补上，**只改 `pos_src` 一列，
不动任何坐标值**。

为什么不做成数据迁移（Hard constraint）
--------------------------------------
因为迁移的**执行顺序**和这件事对不上：
  1. 迁移动在 `seed_layout` 之前跑；新环境里那一刻 `mdm_machine` 是**空表**，
     一条都没得标；
  2. 要在迁移里标，就得把"哪几台是 grid、哪几台是 sim"写死成编码清单——
     这个清单只对**当前这台 dev 库**成立。新环境重新 seed 之后，
     机台编码相同但生成方式可能不同（比如改成 CAD 导入），
     迁移里那份死清单会自信地标错，而且没人会重跑迁移去发现它错。
所以：一次性命令，由人显式跑一次；新环境**不需要**跑（新数据的来源由
`seed_layout` / `sim_machine_layout` / 导入程序自己写）。

怎么判断来源（不靠猜，靠重算）
------------------------------
不做"看着像网格就叫 grid"的观感判断，而是**拿两个命令自己的算法重算一遍**：
  · grid：直接 import `seed_layout.PLAN` 和 `seed_layout.grid_positions()`，
    按机台所属车间把该车间的网格位全部算出来，看这台机台的
    (x, y, w, h) 是否**恰好命中**其中一格。用的是同一个函数，
    所以命令改了参数（间距/台数），这里跟着变，不会各自维护一份公式。
  · sim：读 `sim_machine_layout._cfg()`（和命令同一个配置入口），
    用机台自己的占地尺寸算步长，看 (pos_x - margin) 能否被步长整除、
    且落点在所属区域内。同样不写第二份公式。
  · 两边都不命中 → **不猜**，标成 `none` 并打出来让人看。
    标错比不标更坏：标错会让将来 CAD 导入以为"这条可以覆盖"。

用法
----
    python manage.py label_pos_src              # 默认 dry-run，只打印计划（推荐先跑这个）
    python manage.py label_pos_src --apply      # 真正写库，逐台打印 旧值→新值

处理范围（只做一件事）
--------------------
只处理 `pos_src == none` **且已有坐标**的机台：
  · 已是 cad/field → 跳过（那是最坏的一种错：把量出来的值降级成编出来的值）；
  · 已是 grid/sim   → 跳过（幂等，重复跑不改）；
  · none 但**没有坐标** → 跳过（来源无从谈起，这类归 `sim_machine_layout` 布点）。
注意这里判"跳过"用的是 `PosSource.trusted()`（只管 cad/field），
**不是** `Machine.is_protected_from_sim`（后者把"none 且有坐标"也算保护）——
用错的话，本命令会把自己唯一的服务对象排除掉，然后打印"本次标注 0 台"。

退出码
------
    0 = 全部处理完了（该标都标了，没有遗留）
    1 = **仍有判不出来源的台**。这不是成功：它们正是 A12「来源标注」会红的那批。
        输出里会带上当时生效的 gap/margin、每台的坐标和不符合的原因，便于复现。
        若这里静默退 0，人会以为"回填完了"，等体检红才发现。

为什么默认是 dry-run 而不是默认写：
  这是个**一次性回填**，跑错了要么白白污染 130 行主数据，要么把将来的
  真坐标标成可覆盖。这种动作值得多按一次确认键；相比之下，
  `seed_layout` 这类可反复执行的命令默认写库是合理的——两者的风险不对称。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from mdm.management.commands import seed_layout, sim_machine_layout
from mdm.models import Machine, PosSource


def _grid_positions_by_workshop():
    """把 seed_layout 会摆出的每一格，按车间整理成集合。

    为什么要 import 而不是抄一份常量：一旦 `seed_layout` 调了间距或台数
    （它是会调的，注释里就写着"台数来自用户口径"），抄来的那份公式就会
    悄悄失效——失效的表现是"所有机台都判不出来"，然后人就会去手工补，
    补的时候又没过脑子，来源就又成假的了。
    """
    out = {}
    for ws, _prefix, target, cols in seed_layout.PLAN:
        # 同一个车间可能出现在多个 PLAN 行（当前没有，但结构上允许），
        # 所以用 set 的并集而不是直接赋值覆盖。
        out.setdefault(ws, set()).update(seed_layout.grid_positions(target, cols))
    return out


def _looks_like_sim(m, cfg):
    """用 sim_machine_layout 的配置口径，判断这条坐标是否落在它的网格上。

    返回 (命中与否, 说明文字)。说明文字会打印出来——
    "为什么这么判"必须可审计，否则以后没人敢信这份回填结果。
    """
    if not m.has_position:
        return False, "没有坐标"
    w = m.pos_w or cfg["default_w"]
    h = m.pos_h or cfg["default_h"]
    step_x = w + cfg["gap"]
    step_y = h + cfg["gap"]
    margin = cfg["margin"]
    dx = m.pos_x - margin
    dy = m.pos_y - margin
    if step_x <= 0 or step_y <= 0:
        return False, "步长异常"
    if dx < 0 or dy < 0 or dx % step_x or dy % step_y:
        return False, f"不落在 sim 网格（步长 {step_x}×{step_y}，留白 {margin}）"
    zone = m.space_zone
    if zone is not None and (m.pos_x + w > zone.w or m.pos_y + h > zone.h):
        return False, "超出所属区域边界"
    return True, f"命中 sim 网格（步长 {step_x}×{step_y}，留白 {margin}）"


class Command(BaseCommand):
    help = ("给历史机台补「坐标来源」标注（一次性工具，新环境不需要跑）；"
            "只改 pos_src，不动坐标值；默认 dry-run，加 --apply 才写库")

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真正写库（不加则只打印计划，不写库）")
        parser.add_argument("--dry-run", action="store_true",
                            help="显式干跑（与默认行为相同，写出来是为了让人一眼看懂命令在干什么）")

    def handle(self, *args, **opts):
        # 刻意**不用** `@transaction.atomic` 装饰整个 handle：
        # 末尾"有判不出的台 → 退出码 1"要靠抛 SystemExit 实现，而 atomic 块里
        # 抛任何异常（含 BaseException）都会回滚——那会把已经写好的回填全部撤掉，
        # 命令却报"失败"，人再跑一次还是失败。写入范围用下面的 with 精确框住。
        apply_ = opts["apply"] and not opts["dry_run"]
        cfg = sim_machine_layout._cfg()
        grid_by_ws = _grid_positions_by_workshop()

        self.stdout.write(
            f"{'[APPLY 写库]' if apply_ else '[dry-run 不写库]'} "
            f"坐标来源回填：只改 pos_src，坐标值一个字节都不动")
        self.stdout.write("")

        changed = {"grid": 0, "sim": 0}
        already = 0
        trusted_skipped = []
        no_coord = []
        unknown = []      # [(code, 坐标, 判不出的原因)]

        with transaction.atomic():
            for m in Machine.objects.select_related("space_zone").order_by("code"):
                # ① 人工权威来源：这是硬护栏，写在最前面。
                #    永远不许把 cad/field 改成 grid/sim —— 那等于把"量出来的值"
                #    降级成"编出来的值"，将来导入程序就敢覆盖它了。
                #    注意这里用的是 `PosSource.trusted()`（只管 cad/field），
                #    **不是** `is_protected_from_sim`：后者把"none 且有坐标"
                #    也算作受保护，而那种机台正是本命令要处理的对象 ——
                #    用错判据，回填就把自己唯一的服务对象排除了。
                if m.pos_src in PosSource.trusted():
                    trusted_skipped.append((m.code, m.get_pos_src_display()))
                    continue

                # ② 已经标过（不是 none）：这条数据是在字段上线之后由命令自己标的，
                #    再跑本命令不该改它（幂等）。例如 sim 的机台标过 sim 就保持 sim。
                if m.pos_src != PosSource.NONE:
                    already += 1
                    continue

                # ③ 没有坐标：来源无从谈起。不标（标成 grid 是凭空编来源），
                #    这类机台归 `sim_machine_layout` 布点，不归回填。
                if not m.has_position:
                    no_coord.append(m.code)
                    continue

                # ④ 重算来源
                new_src, evidence = PosSource.NONE, "无法判定"
                grid = grid_by_ws.get(m.workshop)
                if grid and (m.pos_x, m.pos_y, m.pos_w, m.pos_h) in grid:
                    new_src = PosSource.GRID
                    evidence = "命中 seed_layout 该车间的网格位"
                else:
                    hit, why = _looks_like_sim(m, cfg)
                    if hit:
                        new_src = PosSource.SIM
                        evidence = why

                if new_src == PosSource.NONE:
                    # 判不出来**不许猜**。带上当时的 gap/margin：换过参数之后
                    # 这批就是"按当前口径复现不出来"的证据，人能据此判断该重跑哪个命令。
                    unknown.append((m.code,
                                    (m.pos_x, m.pos_y, m.pos_w, m.pos_h),
                                    evidence))
                    self.stdout.write(self.style.WARNING(
                        f"  ? {m.code:14} 判不出来源（{evidence}），保持 none，请人工核对"))
                    continue

                changed[new_src.value] += 1
                self.stdout.write(
                    f"  {m.code:14} {m.pos_src} → {new_src.value:6} "
                    f"| ({m.pos_x}, {m.pos_y}, {m.pos_w}×{m.pos_h}) {evidence}")
                if apply_:
                    m.pos_src = new_src
                    # 只写这两列：这是"一次性回填"，任何手滑的整行 save()
                    # 都可能顺手写回内存里那份旧坐标。
                    m.save(update_fields=["pos_src", "updated_at"])

        # ---------------- 汇总 ----------------
        self.stdout.write("")
        if trusted_skipped:
            codes = ", ".join(f"{c}({label})" for c, label in trusted_skipped)
            self.stdout.write(self.style.WARNING(
                f"⚠ 跳过 {len(trusted_skipped)} 台来源为图纸/实测的机台，未改动：{codes}"))
        if no_coord:
            self.stdout.write(f"· {len(no_coord)} 台没有坐标，不标来源"
                              f"（归 sim_machine_layout 布点）：{', '.join(no_coord)}")
        if already:
            self.stdout.write(f"· {already} 台已有非 none 来源（命令后续标注过 / 已回填），保持原样")
        if unknown:
            # 判不出来不是"成功"的一种。这里必须给出**可复现的现场**：
            # 当时生效的 gap/margin + 每台的坐标 + 为什么不符合。
            # 只写"3 台判不出来"，人的下一步动作是"再跑一次"；
            # 写清口径和示例，人的下一步动作才是"接受 none 或人工标 sim"。
            self.stdout.write(self.style.ERROR(
                f"⚠ {len(unknown)} 台判不出来源"
                f"（当前口径 gap={cfg['gap']}mm、margin={cfg['margin']}mm，"
                f"与库内坐标不匹配）："))
            for code, pos, why in unknown:
                self.stdout.write(self.style.ERROR(
                    f"    {code} {pos[:2]}（{pos[2]}×{pos[3]}mm）—— {why}"))
            self.stdout.write(self.style.ERROR(
                "  不要手工猜：要么接受它们保持 none（等 A12 体检点名），"
                "要么确认来历后人工标 sim。"))

        self.stdout.write(self.style.SUCCESS(
            f"{'[APPLY] ' if apply_ else '[dry-run] '}"
            f"本次计划标注 grid {changed['grid']} 台 / sim {changed['sim']} 台"))
        if not apply_:
            self.stdout.write("未加 --apply，本次没有写库。确认上面的清单无误后加 --apply 执行。")

        # 来源分布：写库就直接数库，干跑就用"当前 + 本次计划"推算。
        # 为什么不只报增量：验收要的是"grid 几台 / sim 几台 / none 几台"这三个数，
        # 而只报增量的话，"本来就有 3 台标错成 grid"这种问题完全看不出来。
        # 注：键用**字符串**而不是 PosSource 成员，`changed[PosSource.CAD]`
        # 会抛 KeyError —— 干跑模式下这种崩溃发生在"什么都没写"之后，
        # 最容易让人以为命令成功了。
        delta = {
            "grid": changed["grid"],
            "sim": changed["sim"],
            "none": -(changed["grid"] + changed["sim"]),
        }
        self.stdout.write("")
        self.stdout.write("来源分布（" + ("写库后实测" if apply_ else "若执行后预计") + "）：")
        for value, label in PosSource.choices:
            n = Machine.objects.filter(pos_src=value).count()
            if not apply_:
                n += delta.get(value, 0)
            self.stdout.write(f"  {value:10} {label:24} {n:4} 台")

        # ---------------- 退出码 ----------------
        # 判不出来的那批，就是 A12「来源标注 130/130」会红的那批。
        # 若这里静默退出 0，人会以为"回填完了"，等体检红了才发现。
        # "没做完"不是成功 —— 所以只要有判不出的，一律退出码 1。
        # 注意陷阱："处理了 0 台、退出 0"和"没有可处理的、退出 0"在输出上
        # 长得一模一样，退出码就是唯一能区分它们的机器信号。
        if unknown:
            self.stdout.write(self.style.ERROR(
                f"仍有 {len(unknown)} 台判不出来源，退出码 1（不是成功）。"))
            raise SystemExit(1)
