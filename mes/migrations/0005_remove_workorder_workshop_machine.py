"""删掉 ``WorkOrder.workshop`` 与 ``WorkOrder.machine``（单据层级的纠正）。

契约 / 用户原话
---------------
> 销售订单转工单时是不能指定到具体车间的；只是业务单据的转换，业务单据从销售部门
> 转到生产部门了…派工单才能指派到车间、机台。

所以层级的正确形状是：

    SalesOrder（无车间） → WorkOrder（无车间、无机台） → DispatchList（车间 + 机台）

本迁移只做"删列"。下游（可见性 / 完工入库 / 车间统计）在代码里同步改成了
"从派工单推"，见 ``mes/scoping.py`` 与 ``mes/handlers.resolve_work_order_workshop``。

⚠ **删列前先把原值打出来**（本文件第一步就是它）
------------------------------------------------
这是**唯一**一次删除"工单 → 车间"的历史映射。删完之后，"这批工单原来记在哪个
车间"就只剩派工单一条线索了（实测 40/40 张工单的派工车间与旧值完全一致，
但那是**今天的**数据，不代表将来回看时还能对上——工单备注、外部报表、
历史截图里提到的车间，只能靠这份输出解释）。

所以这里用 ``print()`` 把 ``wo_no / workshop / machine_id`` 全量打到迁移输出里，
**同时**往仓库根写一份 CSV（``wo_workshop_machine_backup.csv``）。两份都留：
前者跟着部署日志走，后者跟着代码走。
"""

import csv
import os

from django.conf import settings
from django.db import migrations, models

BACKUP_NAME = "wo_workshop_machine_backup.csv"


def dump_work_order_workshops(apps, schema_editor):
    """删列前把 40 条工单的车间/机台原值打出来 + 落一份 CSV。

    为什么用历史模型（``apps.get_model``）而不是 import 当前模型：
    迁移必须能在任何代码版本下重放。当前模型里这两个字段已经没了，
    import 它会直接 FieldError —— 这就是"迁移不能依赖业务代码"的典型场景。

    幂等：删列之前跑一次；如果列已经不存在（迁移被反向执行后又前滚），
    这里读不到字段，捕获后直接返回。
    """
    WorkOrder = apps.get_model("mes", "WorkOrder")
    try:
        rows = list(WorkOrder.objects.order_by("wo_no")
                    .values("wo_no", "workshop", "machine_id", "status"))
    except Exception:                      # noqa: BLE001 - 列已不存在时静默跳过
        print("[0005] workorder 已无 workshop/machine 字段，跳过导出")
        return
    if not rows:
        print("[0005] workorder 表为空，无需导出")
        return

    print(f"[0005] 即将删除 WorkOrder.workshop / machine，"
          f"先导出 {len(rows)} 条原值（这是唯一的历史映射证据）：")
    for row in rows:
        print(f"[0005]   {row['wo_no']} | workshop={row['workshop']!r} | "
              f"machine_id={row['machine_id']} | status={row['status']}")

    path = os.path.join(str(settings.BASE_DIR), BACKUP_NAME)
    try:
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(
                fh, fieldnames=["wo_no", "workshop", "machine_id", "status"])
            writer.writeheader()
            writer.writerows(rows)
        print(f"[0005] 已写入 CSV：{path}")
    except OSError as exc:                 # 只读文件系统 / 权限
        # 写文件失败**不能**阻止迁移：CSV 是第二份证据，第一份（上面的 print）
        # 已经进了部署日志。为了一份副本让迁移失败，等于用"留痕"挡住"上线"。
        print(f"[0005] CSV 写入失败（{exc}），但上面的 print 输出仍是完整证据")


def restore_from_backup(apps, schema_editor):
    """**反向**迁移：从 CSV 把车间/机台值写回去。

    为什么反向必须还原而不是留空：删列是有意的，但"回滚"意味着
    "我们改主意了，回到旧结构"——那时如果 40 张工单的车间全变成空串，
    回滚就只是"结构回来了、数据没了"，比不能回滚更危险：
    它看起来成功了。
    """
    WorkOrder = apps.get_model("mes", "WorkOrder")
    path = os.path.join(str(settings.BASE_DIR), BACKUP_NAME)
    if not os.path.exists(path):
        print(f"[0005 反向] 找不到 {BACKUP_NAME}，车间/机台留空")
        return
    restored = 0
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            data = {"workshop": row.get("workshop") or ""}
            mid = row.get("machine_id") or ""
            if mid:
                data["machine_id"] = int(mid)
            restored += WorkOrder.objects.filter(
                wo_no=row["wo_no"]).update(**data)
    print(f"[0005 反向] 已从 {BACKUP_NAME} 还原 {restored} 张工单的车间/机台")


class Migration(migrations.Migration):

    dependencies = [
        ('mdm', '0009_backfill_bom_path'),
        ('mes', '0004_alter_dispatchlist_step_and_more'),
        ('om', '0003_salesorder_ship_to_address_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # ① 先留痕，再删列 —— 顺序反了就没有数据可导了。
        migrations.RunPython(dump_work_order_workshops, restore_from_backup),
        # ② 索引跟着字段走：workshop 索引必须删，否则 SQLite 重建表时找不到列。
        #    换成 (status, plan_end)：删掉车间维度后，剩余的热路径是
        #    "按状态筛 + 按计划结束时间排序"（超期、在制两处都用它）。
        migrations.RemoveIndex(
            model_name='workorder',
            name='mes_workord_worksho_c7d12f_idx',
        ),
        migrations.AddIndex(
            model_name='workorder',
            index=models.Index(fields=['status', 'plan_end'],
                               name='mes_workord_status_c1a6f4_idx'),
        ),
        # ⚠ 下面这条 AlterField **不是**给业务用的，纯为"可回滚"：
        # SQLite 反向重加一列 NOT NULL 且无默认值的字段时，会用 NULL 填既有行 →
        # `NOT NULL constraint failed`（实测回滚直接炸）。
        # 先把它改成 `default=""`，反向就能带着默认值重加列，
        # 再由反向的 restore_from_backup 用 CSV 把真实值写回去。
        migrations.AlterField(
            model_name='workorder',
            name='workshop',
            field=models.CharField(default="", max_length=32, db_index=True,
                                   verbose_name="车间"),
        ),
        migrations.RemoveField(
            model_name='workorder',
            name='machine',
        ),
        migrations.RemoveField(
            model_name='workorder',
            name='workshop',
        ),
    ]
