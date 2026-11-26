"""按立库参数（`wms.AsrsRackConfig` 表）批量生成立库库位（幂等）。

用法::

    # 先看会建多少（不写库）
    .venv/Scripts/python.exe manage.py seed_asrs_locations

    # 真的写：A/B 两组货架各按当前参数建满
    .venv/Scripts/python.exe manage.py seed_asrs_locations --apply

    # 连四向库一起（默认不做，理由见 asrs_spec.py）
    .venv/Scripts/python.exe manage.py seed_asrs_locations --apply --include-fourway

## 为什么默认 dry-run

这是批量写数据（上千行）。虽然幂等、可重跑，但"一按就改了两个库"这种动作，
默认应该是"先看清单"。与 `rebuild_dispatches` / `qc_exempt_history` 同一套规矩。

## 2026-11 重构：算法搬进 `wms/services.py::sync_asrs_locations`

原来这套遍历/比对/批量插入写在本文件里，接口 `POST /asrs/racks/<pk>/apply/`
又要用一次 —— 两处各写一遍的话**两边都会跑通**，只在"改完参数之后"分叉
（命令按一套、接口按另一套，而且 `location_code(row, col, layer, depth)`
传错顺序不报错，只会把库位建到错误的位置）。

所以算法抽成 `sync_asrs_locations()`，本命令只剩"参数解析 + 打印"。
**命令的外部行为一个字都没改**：还是默认 dry-run、还是不覆盖已有库位、
还是不删任何东西（`delete_removed=False` —— 删库位只发生在接口 apply，
且那边必须过库存闸门）。`wms/tests_asrs_spec.py::SeedAsrsLocationsTests`
那 4 条用例就是这次重构的回归网。

## 为什么用 bulk_create 而不是逐条 get_or_create

上千行逐条 get_or_create = 几千次 SQL。改用"先把已有 code 一次读进内存 →
只批量插缺的"，是 2 次查询 + 1 次批量插入。差别在数据量涨到四向库时是 25 倍。

## 幂等与"不覆盖"

已存在的库位**一律不动**（不改 zone/四列/status）。若已有行的四列与参数冲突，
不覆盖、只在末尾把冲突列出来 —— 因为那可能是人工调过（比如某个格口改成了
锁定/备用），机器没有资格替人做这个决定。
"""

from django.core.management.base import BaseCommand

from wms.asrs_spec import iter_racks, slots_of
from wms.services import AsrsLocationsInUse, sync_asrs_locations


class Command(BaseCommand):
    help = "按立库参数批量生成库位（幂等；默认只 A/B 两组货架，默认 dry-run）"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真的写库（不传则只预览）")
        parser.add_argument("--include-fourway", action="store_true",
                            help="连四向库一起生成（六千多行，通常不需要）")
        parser.add_argument("--only", default=None,
                            help="只处理某个仓库编码，如 WH-ASRS-01")

    def handle(self, *args, **opts):
        apply = opts["apply"]
        racks = list(iter_racks(only=opts["only"],
                                include_fourway=opts["include_fourway"]))
        if not racks:
            self.stdout.write("没有匹配的货架规格（检查 --only 是否写错）")
            return

        # 先把"这些库现在是什么参数"打出来 —— 参数已经可配置了，
        # 所以这行输出同时是"我读到的配置对不对"的第一道人工检查。
        for rack in racks:
            self.stdout.write(
                f"{rack['_warehouse']} / {rack['library']:12s} "
                f"{rack['zone']} 货架：{rack['cols']}列 × {rack['rows']}排 × "
                f"{rack['depths']}深 × {rack['levels']}层 = {slots_of(rack)} 格")

        try:
            report = sync_asrs_locations(
                racks, apply=apply,
                # 命令**永远不删库位**：它的职责是"补齐缺的"。
                # 删库位是接口 apply 的动作，那里有库存闸门和"三类清单"给人看。
                delete_removed=False, guard_inventory=False)
        except AsrsLocationsInUse as e:      # 防御性：本命令不该触发
            self.stderr.write(str(e))
            return

        for item in report["racks"]:
            if item["warehouse_created"]:
                self.stdout.write(
                    f"  + 新建仓库 {item['warehouse']} {item['warehouse_name']}")
            if item["warehouse_warning"]:
                self.stdout.write(f"  ⚠ {item['warehouse_warning']}")
            if item["warehouse_missing"]:
                self.stdout.write(
                    f"  (dry-run) 仓库 {item['warehouse']} 不存在，--apply 时会新建")

        mode = "已写入" if apply else "将写入（dry-run，未写库）"
        self.stdout.write("")
        self.stdout.write(
            f"{mode}：新建 {report['created']} 个库位；"
            f"已存在跳过 {report['existed']} 个；"
            f"规格合计 {report['total_plan']} 格")
        if report["backfilled"]:
            self.stdout.write(
                f"  ↩ 回填 library（原本为空）{report['backfilled']} 条")

        conflicts = [c for item in report["racks"] for c in item["conflicts"]]
        if conflicts:
            self.stdout.write(
                f"  ⚠ 已有库位与规格冲突 {len(conflicts)} 条（未覆盖）：")
            for line in conflicts[:10]:
                self.stdout.write(f"    {line}")
            if len(conflicts) > 10:
                self.stdout.write(f"    …… 还有 {len(conflicts) - 10} 条")

        # 规格外库位：库里有、参数里没有。**不能静默留着** ——
        # 典型来源是"参数写 B 单深、数据里却有 depth=2"，两边必有一方错，
        # 而这种错只有对着清单才看得出来（图上多画一格 / 少画一格都不会报错）。
        # 本命令只报告、不删除：删库位必须人能看见清单（走接口 apply）。
        orphans = []
        for item in report["racks"]:
            for code in item["remove_codes"]:
                orphans.append(
                    f"{item['warehouse']}/{code}：库里有，参数里没有")
            for code in item["unattributed_codes"]:
                orphans.append(
                    f"{item['warehouse']}/{code}：库里有，但归属未知/属于别的库")
        if orphans:
            self.stdout.write(
                f"  ⚠ 参数外库位 {len(orphans)} 条（未删除，请人工确认哪边错）：")
            for line in orphans[:10]:
                self.stdout.write(f"    {line}")
            if len(orphans) > 10:
                self.stdout.write(f"    …… 还有 {len(orphans) - 10} 条")
        if not apply:
            self.stdout.write("确认无误后加 --apply 执行。")
