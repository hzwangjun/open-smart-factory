"""回填存量 ``Bom`` 的 ``path`` / ``level``（I1 / I2 不变式对存量也成立）。

契约：``report/bom_tree_contract.md`` §2.1

为什么必须做（而不是"新数据才需要 path"）
------------------------------------------
树接口靠 ``path`` 前缀扫描取子树。存量 4 行如果 ``path`` 为空，
它们要么整枝消失、要么所有节点共用空串（前端 key 全撞在一起）。
两种坏法都**不报错**，所以在迁移里一次算干净。

为什么用 ``apps.get_model`` 而不是 import 模型
----------------------------------------------
迁移里的历史模型不带你现在的 ``save()``。这正是我们要的：
这里显式算 ``path``/``level``，而不是指望 ``save()`` 被调用 ——
迁移必须能在任何代码版本下重放。

为什么按"层级升序"写
--------------------
``path`` 依赖父的 ``path``。按层级升序处理，父一定先于子被写好，
于是每条只需要读一次父的现值，不需要递归。

幂等：重复执行只是把同样的值再写一遍。反向直接 noop ——
回滚到 0008 时这一列会被整个删掉，没有"恢复旧值"的语义可做（旧值就是空）。
"""

from django.db import migrations


def _depth(row, rows, guard=64):
    """沿 parent 链算深度（防环：链长超过 guard 就当根，绝不死循环）。"""
    d, cur, hops = 1, row, 0
    while cur.parent_id and hops < guard:
        parent = rows.get(cur.parent_id)
        if parent is None:
            break
        d += 1
        cur = parent
        hops += 1
    return d


def forwards(apps, schema_editor):
    Bom = apps.get_model("mdm", "Bom")
    rows = {r.pk: r for r in Bom.objects.all()}
    for row in sorted(rows.values(), key=lambda r: (_depth(r, rows), r.pk)):
        parent = rows.get(row.parent_id) if row.parent_id else None
        path = (parent.path if parent is not None else "") + f"{row.pk:06d}/"
        level = (parent.level + 1) if parent is not None else 1
        if row.path != path or row.level != level:
            Bom.objects.filter(pk=row.pk).update(path=path, level=level)
            # ⚠️ 必须同时改**内存里的那个对象**。
            #
            # 这一步曾经漏了，后果是：`.update()` 只改数据库，`rows` 里的
            # Python 对象还是旧值（path=""），于是孙节点读到的父路径是空串，
            # 路径变成 000010/ 而不是 000009/000010/ ——
            # 而这只影响深度 ≥2 的节点，最上面一层看起来完全正常。
            # 这类"父子不同步"正是路径方案唯一的坏法（I3），
            # 所以这里显式写回，而不是指望 update() 顺手改对象。
            row.path = path
            row.level = level


class Migration(migrations.Migration):

    dependencies = [
        ('mdm', '0008_bom_material_path'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
