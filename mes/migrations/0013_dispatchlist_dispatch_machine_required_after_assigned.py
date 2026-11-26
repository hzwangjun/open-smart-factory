"""派工单：加「已派工之后必须有机台」的数据库约束（2026-10-22 口径变更）。

用户报的 BUG：派工单 WO-20261021-0001-01 无机台却是「已派工」。
业务口径：**生产工单按工序分配到设备才能成功生成派工单**。

这个迁移做两件事，**顺序不能反**：
  1. 先把存量违规行退回「待派工」（RunPython）；
  2. 再建 CheckConstraint（AddConstraint）。

为什么不能只建约束：
    建约束时 SQLite 会重建整张表并校验现有数据，只要库里还留着一条
    "已派工 + 无机台"，`migrate` 就直接失败 —— 而那时表结构正处在半迁移状态，
    现场只能靠手改库救回来。所以数据修正必须写在**同一个迁移里、约束之前**，
    让 `migrate` 在任何环境（含生产库、含开发机那份旧 db.sqlite3）都能一次跑通。

为什么数据修正写在这里，而不是只依赖
`mes/management/commands/fix_dispatch_without_machine.py`：
    命令是给人**看**的（逐条打印、dry-run、--apply），迁移是给**机器**的
    （部署时无人值守、必须成功）。两者都要有，但不能互相替代：
    只有命令 → 别人 clone 下来的旧库跑 migrate 会失败；
    只有迁移 → 现场改了什么、为什么改，日志里看不出来。
    两边的筛选条件与目标状态**必须保持一致**，否则会出现
    "命令说修完了，migrate 还是失败"。

数据修正的边界（与命令一致）：
    · 只把状态退回 pending，**不填机台** —— 机台是业务事实，代码不许猜；
    · 不改 plan_qty、不删行。
"""

from django.conf import settings
from django.db import migrations, models

# 「已派工及其之后」——与 mes/models.py 的 DispatchList.Meta.constraints
# 和 fix_dispatch_without_machine.py 的 VIOLATING_STATUSES 是**同一份口径**。
VIOLATING_STATUSES = ["assigned", "running", "paused", "done"]
FALLBACK_STATUS = "pending"


def send_back_to_pending(apps, schema_editor):
    """把「已派工及之后 + 机台为空」的行退回「待派工」，并打印每一条。"""
    DispatchList = apps.get_model("mes", "DispatchList")

    rows = (DispatchList.objects
            .filter(machine__isnull=True, status__in=VIOLATING_STATUSES)
            .order_by("id"))
    items = list(rows)
    if not items:
        # 幂等：命令已经修过、或者本来就没有违规行，两种都算正常。
        # 注意这里**不能 return 到"跳过 AddConstraint"**，那是下一步的事。
        print("  [mes.0013] 没有「已派工及之后却无机台」的行，数据修正跳过（幂等）")
        return

    print(f"  [mes.0013] 发现 {len(items)} 条违规行，退回「待派工」"
          f"（不填机台：机台由计划员重新指派）：")
    for d in items:
        print(f"    id={d.id}  {d.dispatch_no}  {d.status} → {FALLBACK_STATUS}"
              f"（车间 {d.workshop}，计划量 {d.plan_qty}）")

    # 逐条 update：迁移里不用 bulk 的 update，是为了让"改了哪几条"留在输出里。
    # 数量级只有个位数（本次全库 127 条里 1 条），性能不是问题。
    for d in items:
        d.status = FALLBACK_STATUS
        # 迁移里不走模型 save()，auto_now 不会触发 → updated_at 显式写。
        d.save(update_fields=["status", "updated_at"])


def restore(apps, schema_editor):
    """反向迁移：**故意什么都不做**。

    把状态改回 assigned 会立刻再次违反约束（约束是在回滚时最后被去掉的），
    而且"哪些行原本是已派工"这个信息没有被保存下来 —— 撤回只能是
    "约束撤掉"，不能是"数据恢复"。写下这个空函数是为了让
    `migrate mes 0012` 不会因为 RunPython 没有反向函数而报错。
    """
    print("  [mes.0013] 反向迁移：不动数据（原状态已不可考，不猜）")


class Migration(migrations.Migration):

    dependencies = [
        ('mdm', '0019_alter_machine_pos_src'),
        ('mes', '0012_dispatchlist_schedule_run'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # ① 先理数据（否则 ② 一定失败）
        migrations.RunPython(send_back_to_pending, restore),
        # ② 再上约束：从这一刻起，"已派工 + 无机台"在任何写入口都写不进去
        migrations.AddConstraint(
            model_name='dispatchlist',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('status__in', ['assigned', 'running', 'paused', 'done']), _negated=True), ('machine__isnull', False), _connector='OR'), name='dispatch_machine_required_after_assigned', violation_error_message='已派工及之后的派工单必须指定机台：没有机台的单只能停在「待派工」'),
        ),
    ]
