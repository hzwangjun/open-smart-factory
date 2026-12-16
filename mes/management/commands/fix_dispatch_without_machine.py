"""把「已派工（及之后）却没有机台」的派工单退回「待派工」。

## 为什么需要这个命令
用户报的 BUG：派工单 WO-20261021-0001-01 没有指定机台，状态却是「已派工」。
业务口径是 **生产工单按工序分配到设备才能成功生成派工单**，
所以"已派工 + 无机台"是非法组合。根因已修（见 mes/models.py）：
  · 批量建单改成"有设备才已派工，没设备留待派工"；
  · 数据库层加了 CheckConstraint 兜底。
但**存量数据不会自己变合法** —— 已经躺在库里的那一行仍然是非法组合，
而加了约束之后，任何一次 UPDATE 到它上面都会被数据库拒绝（`migrate` 建约束时
也会因为存量违规行而失败）。所以必须先把存量理顺。

## 关键：机台是业务事实，代码不许猜
这条命令**绝不**给某张单"编"一台机器（不按车间轮转、不挑空闲机台、不取第一台）。
理由：
  · 机台决定领料地点、工时归属、OEE 分母、以及"这台机器上在做什么"的现场认知。
    代码猜错一台，现场就会拿着单子跑去错的机台，而系统里看起来一切正常；
  · 猜错的代价远大于"多一次人工指派"：退回 pending 只是多一步，
    猜错是**无声的事实污染**，事后要靠人回忆才能纠正。
所以这里只做一件被动的事：**把状态退回 pending**（`--dry-run` 先看、`--apply` 才写），
让计划员按真实产能把活重新派到具体设备上。

## 不动的东西（边界）
  · 不改 `machine`（本来就是要它空着，等人工指定）；
  · 不改 `plan_qty`（数量是已确认的计划，与机台无关）；
  · 不删行（派工单是"曾经派过工"的事实记录，删掉等于抹掉追溯链；
    工单侧 `dispatched_qty` 的"可重算"前提也会跟着失效）。

## 幂等
筛选条件是 `status in (...违规状态...) AND machine_id IS NULL`，
修正后这些行的状态变成 pending，不再命中 —— 重复跑只会报「影响 0 条」。
"""

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from mes.models import DispatchList, DispatchStatus

# 「已派工及其之后」的状态：一旦进入这些状态，机台就必须有值。
# 与 DispatchList.Meta.constraints 里那条 CheckConstraint 保持同一份口径 ——
# 两处必须一致，否则命令会"漏修"某些真正违规的行（约束建不上，migrate 卡住）。
VIOLATING_STATUSES = [
    DispatchStatus.ASSIGNED.value,
    DispatchStatus.RUNNING.value,
    DispatchStatus.PAUSED.value,
    DispatchStatus.DONE.value,
]

# 退回的目标状态：pending 的语义就是"还没落实到机台"，
# 是这条数据唯一合法的去处（见 DispatchStatus 定义处的注释）。
FALLBACK_STATUS = DispatchStatus.PENDING.value


def violating_dispatches():
    """所有「状态已越过 pending 但机台为空」的派工单（按 id 升序，输出稳定可 diff）。"""
    return (DispatchList.objects
            .filter(machine__isnull=True, status__in=VIOLATING_STATUSES)
            .order_by("id"))


class Command(BaseCommand):
    help = ("把「已派工/执行中/暂停/已完工」但机台为空的派工单退回「待派工」"
            "（不猜机台；默认 dry-run）")

    def add_arguments(self, parser):
        # 为什么默认 dry-run、写库必须显式 --apply：
        # 这条命令会改生产单据的状态。默认写库意味着"手滑回车就改了一批数据"，
        # 而这类改动在界面上看不出痕迹（状态从已派工变待派工，谁都以为是别人改的）。
        # 默认只看、要写再加参数，是数据修复命令应有的人机边界。
        parser.add_argument(
            "--dry-run", action="store_true",
            help="只打印将要修正的行，不写数据库（**不加 --apply 时就是默认行为**）")
        parser.add_argument(
            "--apply", action="store_true",
            help="真正写库：把违规行退回「待派工」")
        parser.add_argument(
            "--actor", default="",
            help="操作人用户名，写进 updated_by。不留就无法追溯这批数据是谁改的。")

    def handle(self, *args, **opts):
        if opts["apply"] and opts["dry_run"]:
            raise CommandError("--dry-run 与 --apply 只能二选一")
        apply_changes = opts["apply"]

        actor = self._resolve_actor(opts.get("actor") or "")
        rows = list(violating_dispatches())

        mode = "APPLY（写库）" if apply_changes else "DRY-RUN（只看不写）"
        self.stdout.write(f"模式：{mode}")
        self.stdout.write(
            f"筛选条件：status in {VIOLATING_STATUSES} 且 machine_id IS NULL")
        self.stdout.write(f"命中 {len(rows)} 条：")

        for d in rows:
            # 每条都打 id + 单号 + 原状态 → 新状态：
            # 事后有人问"你改了哪几条"，直接贴这段输出，不用再查库。
            self.stdout.write(
                f"  id={d.id}  {d.dispatch_no}  "
                f"{self._label(d.status)} → {self._label(FALLBACK_STATUS)}"
                f"（车间 {d.workshop}，计划量 {d.plan_qty}）")

        if not rows:
            # 不 early-return 之前就 return 的话，下面的复查也要跑 ——
            # 这条命令的核心交付是"复查违规数为 0"，没有命中更要证明这一点。
            self.stdout.write(self.style.SUCCESS("影响 0 条（幂等：没有需要修正的行）"))
        elif apply_changes:
            changed = self._apply(rows, actor)
            self.stdout.write(self.style.SUCCESS(
                f"影响 {changed} 条：已退回「待派工」，等计划员按真实产能重新派到机台"))
        else:
            self.stdout.write(self.style.WARNING(
                f"影响 {len(rows)} 条**待**修正（未写库）；"
                f"确认无误后加 --apply 执行"))

        self._assert_clean(expect_zero=bool(apply_changes), planned=len(rows))

    # ---------- 内部 ----------
    def _apply(self, rows, actor):
        """真正写库。返回实际更新条数（由数据库报告的 rowcount 说了算，不是"我打算改 N 条"）。"""
        ids = [d.id for d in rows]
        with transaction.atomic():
            # 用 `.update()` 而不是逐条 save()：
            #   1. 一条 UPDATE ... WHERE id IN (...) 就够，不用 N 次往返；
            #   2. WHERE 里**再带一次** `machine__isnull=True` 和状态条件 ——
            #      这是为了并发：万一在我们列完行之后、写之前，有人正好给某张单
            #      补上了机台（那条行就合法了），这条 UPDATE 会自动跳过它，
            #      而不是把"已经派好的单"又拍回待派工。
            #
            # ⚠ `.update()` 绕过 auto_now，updated_at 必须显式写（同 mes/services.py 的做法）。
            #   不写的话，按"最近更新"排序的列表看不到这批刚被改的单，
            #   调度员会以为数据没动过。
            # 退回待派工 = 撤销放行：与 DispatchList.withdraw() 同口径清空
            # 放行时刻，否则这张单回到待派工却还带着旧的 released_at。
            return (DispatchList.objects
                    .filter(pk__in=ids, machine__isnull=True,
                            status__in=VIOLATING_STATUSES)
                    .update(status=FALLBACK_STATUS,
                            released_at=None,
                            updated_at=timezone.now(),
                            updated_by=actor))

    def _assert_clean(self, *, expect_zero, planned):
        """收尾复查：违规条数。apply 之后必须为 0，否则大声失败（不是打印一句了事）。"""
        left = violating_dispatches().count()
        if not expect_zero:
            # dry-run 时"仍有 N 条违规"是**预期**结果（我们故意没写），
            # 所以这里不能报成功也不能报失败，只能如实说明。
            self.stdout.write(
                f"复查：仍违规 {left} 条（dry-run 未写库，预期就是 {planned} 条）")
            return
        if left:
            raise CommandError(
                f"修正后仍有 {left} 条违规（已派工及之后 + 机台为空）。"
                f"这说明有写入口绕过了本次修复 —— 请检查是否还有代码在"
                f"不带机台的情况下把状态写成 assigned/running/paused/done。")
        self.stdout.write(self.style.SUCCESS(
            "复查：status in "
            f"{VIOLATING_STATUSES} 且 machine_id IS NULL 的行数 = 0 ✅"))

    def _label(self, value):
        """状态码 → 中文。给命令输出用：不要把 assigned/pending 甩给看日志的人。"""
        return dict(DispatchStatus.choices).get(value, value)

    def _resolve_actor(self, username):
        """把 --actor 解析成 User；不指定就返回 None 并**明确提示**。

        同 assign_missing_machine.py 的理由：管理命令没有 request.user，
        updated_by 留空的行事后完全看不出是谁改的，容易被当成"野脚本改的"。
        """
        from django.contrib.auth import get_user_model

        if not username:
            self.stdout.write(self.style.WARNING(
                "⚠ 未指定 --actor：updated_by 会留空，事后无法追溯是谁改的。"))
            return None
        U = get_user_model()
        try:
            u = U.objects.get(username=username)
        except U.DoesNotExist:
            raise CommandError(f"找不到用户 {username}，停止（不留无法追溯的改动）")
        self.stdout.write(f"操作人：{u.username}（写入 updated_by）")
        return u
