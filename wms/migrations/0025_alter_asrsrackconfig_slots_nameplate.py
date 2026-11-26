"""把三座库的 `slots_nameplate` 清成 null，并把 `note` 改成可追溯的一句话。

## 为什么清掉（team-lead 2026-11 裁决）

`0024` 当时按 `static/js/asrs_params.js` 的 `slots:` 灌了 520 / 320 / 6528。
逐行核完发现：**这三个数恰好等于 `cols × rows × depths × levels`**，也就是说
`asrs_params.js` 里现在的 `slots` 存的其实是**几何派生值**，标称与几何完全重合。

而 `slots_nameplate` 这个字段存在的**唯一意义**，是记录"点货口径、推不出来"的那个数
（见 `wms/models.py` 里那段注释：清单标称、端头位、拣选位、异常位）。
填成几何值等于**把字段废掉**，还会让下一个人以为"A 库现在标称和几何对得上了"。

更深一层：`asrs_params.js` 文件头那套"1892 vs 1768 差 124"的论证是 **17 层时代**的
（`levels: 17`、几何 1768、清单标称 1892）；`levels` 后来按"成品袋轻泡货、堆垛机库
常见 3–5 层"改成 5，**1892 随 17 层一起作废**；四向库的 24480 是 45 层时代
（68×45×4×2），现在 12 层，同样作废。
⇒ 今天**没有任何一个可信的标称数**，正确的值是 **null（清单口径未知）**。

## 为什么只清"等于 0024 灌进去的那几个数"的行

如果现场已经有人手工填了一个**真的**标称值，这条迁移不能把它抹掉。
判据是"值仍等于 0024 写的那三个数之一" —— 那几个数已经被判定为假事实，
清掉它们是对的；而任何别的数字都是人给的，保留。

## 为什么回滚是 noop

反向操作只有一种含义：把三个**已知错误**的数字写回去。那不是"恢复状态"，
是"恢复一个假事实"。字段结构由 `0024` 负责（它才是建表那条），
数据口径的更正不需要可逆。

## 为什么不去改 `0024` 本身

`0024` 已经应用在运行中的库上、也已经提交。改一条**已应用**的迁移会让
"新装的库"和"已上线的库"走两条不同的历史，而两条历史迟早不一致 ——
那时排查的人看到的是同一个 migration 名字、不同的结果。所以用 0025 追加更正，
让这张表**自己带着这段来龙去脉**。
"""

from django.db import migrations, models

#: 0024 当年灌进去的值（= 那一版几何格口数），也是本次要清的判据。
BOGUS_SEED = {
    "stacker_a": 520,
    "stacker_b": 320,
    "multishuttle": 6528,
}

#: 可追溯的说明：谁改的、为什么、原来那个数为什么不能用。
NOTES = {
    "stacker_a": (
        "标称货位数待设备清单确认（当前 null = 清单口径未知，不是等于几何）。"
        "原 1892 是 17 层时代的口径（13.5 列 × 17 层 / 4 排双深，与几何 1768 差 124："
        "半列 68 + 非标格口 56），层数按轻泡货改为 5 后已作废。"
        "几何格口 13 × 4 × 2 × 5 = 520"),
    "stacker_b": (
        "标称货位数待设备清单确认（当前 null = 清单口径未知，不是等于几何）。"
        "原 704（16 × 22 × 2 × 1，单深 22 层）与后来的 1408（双深）都是旧层数口径，"
        "层数改为 5 后已作废。几何格口 16 × 2 × 2 × 5 = 320"),
    "multishuttle": (
        "标称货位数待设备清单确认（当前 null = 清单口径未知，不是等于几何）。"
        "原 24480 是 45 层时代的口径（68 × 45 × 4 × 2），层数改为 12 后已作废。"
        "几何格口 68 × 4 × 2 × 12 = 6528"),
}


def clear_nameplate(apps, schema_editor):
    AsrsRackConfig = apps.get_model("wms", "AsrsRackConfig")
    for library, bogus in BOGUS_SEED.items():
        cfg = AsrsRackConfig.objects.filter(library=library).first()
        if cfg is None:                      # 现场可能已经物理删过这一行
            continue
        if cfg.slots_nameplate == bogus:     # 只有"还是 0024 灌的那个数"才清
            cfg.slots_nameplate = None
        cfg.note = NOTES[library]
        cfg.save(update_fields=["slots_nameplate", "note"])


class Migration(migrations.Migration):

    dependencies = [
        ("wms", "0024_seed_asrs_rack_config"),
    ]

    operations = [
        migrations.AlterField(
            model_name="asrsrackconfig",
            name="slots_nameplate",
            field=models.PositiveIntegerField(
                blank=True, null=True, verbose_name="标称货位数",
                help_text="设备清单/图纸上的货位数（点货口径，推不出来）。"
                          "与几何派生值 slot_count **不是一回事**，不许为了对齐去改它；"
                          "留空(null) = 清单口径未知（**不等于**等于几何格口数，"
                          "两者恰好相等只是巧合，不能拿来做判断）"),
        ),
        migrations.RunPython(clear_nameplate, migrations.RunPython.noop),
    ]
