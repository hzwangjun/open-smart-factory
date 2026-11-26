"""`manage.py twin_archive_assets` —— 归档（停用）模型资产，让它们从前端页面消失。

## 为什么是"归档"而不是"删除"

用户要求：「之前导入的模型 删除掉 或者 归档掉，不用再出现在前端页面」。
选归档有三条硬理由：

1. **删除会连带删掉事实记录**：`TwinAssetVersion` / `TwinScreenPublish` 通过
   `PROTECT` 挂在资产上，硬删要么被数据库拦住，要么得级联删掉发布流水 ——
   而流水是"谁在哪天把哪一版发上大屏"的唯一证据，不能为了清理界面而消灭。
2. **停用是已有语义**：`TwinModelAsset.is_active` 的 help_text 写的就是
   「停用而非删除；停用后不出现在『可插入资产』里」。前端各处（`screen_options`、
   `screen_scene`）本来就按 `is_active=True` 过滤 —— 改状态即可生效，不用改代码。
3. **可回滚**：归档是 `--revoke` 一条命令的事；删了就没了。

## 用法

    python manage.py twin_archive_assets --prefix LIB-KENNEY-            # 看会归档哪些（dry-run）
    python manage.py twin_archive_assets --prefix LIB-KENNEY- --apply    # 真归档
    python manage.py twin_archive_assets --codes CANVAS-abc --codes CANVAS-def --apply
    python manage.py twin_archive_assets --revoke --apply               # 反向：全部恢复启用
    python manage.py twin_archive_assets --prefix CANVAS- --keep CANVAS-xxx

## ⚠ 归档必须显式指定范围（`--prefix` / `--codes` / `--all`），否则拒绝执行

这不是洁癖，是一次真实事故换来的。

2026-11-01：这个命令当时的默认作用域是"所有 `is_active=True` 的资产"，于是一条
不带范围的 `--apply` 把**全库 153 个资产（含 49 个内置组件库）全部停用**。
后果不是"少看见几个模型"，是 `screen_options` 按 `is_active=True` 过滤 →
**孪生配置页的「发布到大屏」下拉变成空的**，核心功能完全不可用。
而当时的执行报告只写了"153 个全部归档"，**没有一个人发现功能已经死了** ——
半小时后是另一个 worker 查别的问题时偶然撞出来的。

两条结论：
1. **破坏性操作的作用域必须是人打出来的，不能是默认的。** 默认值只该在
   "安全方向"上兜底（所以 `--revoke` 不要求范围：全量恢复是正常的救援动作）。
2. **批量操作的成功标准不是"改了多少行"，是"核心功能还能不能用"。**
   归档的正确验证是去调一次 `GET /screens/<target>/options/` 看它非空，
   而不是看 `update()` 返回了几。

## 归档后前端表现（已实测）
- `/api/v1/twin/screens/<target>/options/` 的可选清单变为空 → 大屏不再列"已发布场景模型"；
- `/api/v1/twin/screens/<target>/` 返回 `version: null` → 仓库大屏与数字孪生大屏
  的导入场景容器保持隐藏、按钮也不出现（`warehouse_scene.js` 的 `!next.version` 分支）；
- 仓库大屏中间改为**参数化立库模型**（三座库轮播），这正是用户要的默认。

⚠ 上面第一条同时也是**副作用清单**：如果你还想发布大屏，别把可用于发布的资产归档掉。
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q

from twin.models import TwinModelAsset, TwinScreenScene


class Command(BaseCommand):
    help = ("归档（停用）模型资产，使其不再出现在大屏/孪生等前端页面"
            "（默认 dry-run；归档必须用 --prefix/--codes/--all 指定范围）")

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="真的写库；不加只打印计划")
        parser.add_argument("--revoke", action="store_true",
                            help="反向操作：把已归档的恢复启用（不要求范围）")
        parser.add_argument("--prefix", action="append", default=[],
                            help="只处理编码以该前缀开头的资产，可重复（如 LIB-KENNEY-）")
        parser.add_argument("--codes", action="append", default=[],
                            help="只处理指定编码，可重复")
        parser.add_argument("--all", action="store_true",
                            help="明确表示『全部』—— 归档时必须有它或 --prefix/--codes")
        parser.add_argument("--keep", action="append", default=[],
                            help="保留（不归档）的资产编码，可重复")

    def handle(self, *args, **opts):
        apply_it = bool(opts["apply"])
        revoke = bool(opts["revoke"])
        keep = set(opts["keep"] or [])
        prefixes = list(opts["prefix"] or [])
        codes = set(opts["codes"] or [])

        # 作用域保护见文件头「归档必须显式指定范围」。
        # 只对归档设卡，不对 revoke 设卡：恢复启用是安全方向。
        if not revoke and not prefixes and not codes and not opts["all"]:
            self.stderr.write(self.style.ERROR(
                "拒绝执行：归档是破坏性操作，必须显式指定范围。\n\n"
                "  --prefix LIB-KENNEY-        按编码前缀（可重复）\n"
                "  --codes CANVAS-abc          指定编码（可重复）\n"
                "  --all                       明确表示『全部』\n\n"
                "为什么必须显式：2026-11-01 有一次不带范围的全量归档，把 153 个资产\n"
                "（含 49 个内置组件库）全部停用，导致孪生配置页的「发布到大屏」下拉\n"
                "变成空的 —— 而当时的报告只写『153 个全部归档』，没人发现核心功能已不可用。\n"
                "破坏性操作的范围必须是打出来的，不能是默认的。\n\n"
                "（--revoke 不要求范围：恢复启用是安全方向，全量恢复是正常救援动作。）\n"
                "先不带 --apply 跑一次看计划。"))
            raise SystemExit(2)

        target = (TwinModelAsset.objects.filter(is_active=True)
                  if not revoke else
                  TwinModelAsset.objects.filter(is_active=False))
        qs = target.exclude(code__in=keep)
        if prefixes:
            rule = Q()
            for p in prefixes:
                rule |= Q(code__startswith=p)
            qs = qs.filter(rule)
        if codes:
            qs = qs.filter(code__in=codes)
        rows = list(qs.order_by("code"))

        # 作用域回显：让人一眼看出这次动的是哪一批，而不是"反正它说 153 个"。
        scope_bits = []
        if prefixes:
            scope_bits.append("前缀 " + "/".join(prefixes))
        if codes:
            scope_bits.append(f"{len(codes)} 个指定编码")
        if opts["all"]:
            scope_bits.append("全部（--all）")
        if not scope_bits:
            scope_bits.append("全部（revoke 默认）")
        self.stdout.write(f"作用域：{'、'.join(scope_bits)}")

        if not rows:
            self.stdout.write("没有需要处理的资产（已是目标状态）。")
            return

        verb = "恢复启用" if revoke else "归档"
        self.stdout.write(f"将要{verb} {len(rows)} 个模型资产"
                          f"（另有 {len(keep)} 个按 --keep 保留）：")
        for a in rows[:20]:
            self.stdout.write(f"  {a.code:32s} {a.name[:24]}")
        if len(rows) > 20:
            self.stdout.write(f"  … 其余 {len(rows) - 20} 个略")

        # 归档前提醒：这两块屏当前指向的版本如果属于被归档资产，
        # 归档后它们会退回"参数化模型"。这是预期，但要说出来，别让人以为是丢了配置。
        pointers = list(TwinScreenScene.objects.select_related("version__asset")
                        .filter(version__asset__in=rows))
        for p in pointers:
            self.stdout.write(self.style.WARNING(
                f"  注意：{p.target} 屏当前指向 {p.version.asset.name} "
                f"v{p.version.version_no}，归档后该屏将回退到参数化模型"))

        if not apply_it:
            self.stdout.write(self.style.WARNING(
                "（dry-run，未写库）确认后加 --apply 执行。"))
            return

        with transaction.atomic():
            ids = [a.pk for a in rows]
            TwinModelAsset.objects.filter(pk__in=ids).update(is_active=revoke)
        self.stdout.write(self.style.SUCCESS(
            f"已{verb} {len(rows)} 个模型资产。"))

        # 收尾提示：归档后**必须**去验一下发布候选还在不在 —— 这是那次事故的教训，
        # 当时只报了"153 个全部归档"，没人发现下拉已经空了。
        if not revoke:
            self.stdout.write(self.style.WARNING(
                "下一步请验：GET /api/v1/twin/screens/warehouse/options/ 是否仍有可选版本。\n"
                "  它按 is_active=True 过滤 —— 把它清空就等于让「发布到大屏」不可用。"))
