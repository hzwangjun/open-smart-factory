"""把立库的出厂参数灌进 `wms.AsrsRackConfig`（三行 = 三座库）。

## 这份数据从哪来（两处，都必须照抄，不许"顺手改一下"）

| 来源 | 抄什么 |
|---|---|
| `wms/asrs_spec.py::ASRS_SPEC` | zone / library / cols / rows / depths / levels（**库位几何的真值**） |
| `static/js/asrs_params.js` | short / name / kind / aisles / w / d / h / x / y / slots（**三维渲染的真值**） |

两边本来由 `wms/tests_asrs_spec.py::SpecMatchesFrontendTests` 逐库锁死，
所以这里灌进去的初值**必然与常量一致** —— 这正是"表是常量的可写副本"这句话
能被验证的部分（`wms/tests_asrs_rack_config.py` 再断言一次）。

## 为什么用 get_or_create 而不是 update_or_create

迁移已经跑过就不会再跑（`django_migrations` 有记录），"可重复执行"是给
手工重放/回滚再前滚的场景兜底。那种场景下**绝不能覆盖**：如果现场已经把
A 库改成 14 列，重放迁移把它改回 13，就是一次静默的数据回退 —— 而且没人会知道。

用 get_or_create：缺就建，有就一个字都不动。

## 为什么 `aisles` / 尺寸不写在 ASRS_SPEC 里，而要从 js 抄

`ASRS_SPEC` 只管"生成库位需要的四个维度"，它的注释第一句就写着**数据用**。
巷道数、库房长宽高只有渲染需要，写进 `ASRS_SPEC` 会让那份文件长出第二职责，
而 `SpecMatchesFrontendTests` 只比对四元组，多出来的字段没人守 —— 那就成了
"看着像有真值、其实没人校验"的字段。所以它们在迁移里一次性抄准，之后由本表持有。
"""

from django.db import migrations

#: 三座库的出厂值。数字与来源严格一一对应，改任何一个都要说明为什么。
#:
#: `slots_nameplate` 取 `asrs_params.js` 各库的 `slots:`（520 / 320 / 6528）。
#: ⚠ 这三个数目前**恰好等于几何派生值**，但字段语义不变：它是铭牌口径，
#:   将来清单上写 704 而几何算出 1408 时（B 库曾经就是这种情况），
#:   两个字段会各自说各自的话 —— 那才是这字段存在的意义。
SEED = [
    {
        "library": "stacker_a", "zone": "A", "short": "A",
        "name": "堆垛机库 · 货架A", "kind": "stacker",
        # ASRS_SPEC：13 列 / 4 排 / 双深 2 / 5 层 → 几何格口 520
        "cols": 13, "rows": 4, "depths": 2, "levels": 5,
        # asrs_params.js：aisles 2；w 17.6 / d 9.6 / h 21.7 / x 0 / y 0（米）
        "aisles": 2,
        "w_mm": 17600, "d_mm": 9600, "h_mm": 21700,
        "x_mm": 0, "y_mm": 0,
        # 单排进深 = 库深 ÷ 排数 = 9600 ÷ 4 = 2400，与"双深 2×1200mm"吻合
        "rack_depth_mm": 2400,
        "slots_nameplate": 520,
        "note": "13.5 列 × 17 层 / 4 排双深；列数取整 13 画（那 0.5 列留在标称货位里）",
    },
    {
        "library": "stacker_b", "zone": "B", "short": "B",
        "name": "堆垛机库 · 货架B", "kind": "stacker",
        # ASRS_SPEC：16 列 / 2 排 / 双深 2 / 5 层 → 几何格口 320
        "cols": 16, "rows": 2, "depths": 2, "levels": 5,
        # asrs_params.js：aisles 1；w 20.8 / d 4.0 / h 21.95 / x 19.5 / y 0
        "aisles": 1,
        "w_mm": 20800, "d_mm": 4000, "h_mm": 21950,
        "x_mm": 19500, "y_mm": 0,
        "rack_depth_mm": 2000,          # 4000 ÷ 2 排
        "slots_nameplate": 320,
        "note": "2026-10-31 按用户口述改为双深（原单深）；标称同步订正",
    },
    {
        "library": "multishuttle", "zone": "F", "short": "四向",
        "name": "四向车库（料箱多穿）", "kind": "multi",
        # ASRS_SPEC：68 列 / 4 排 / 双深 2 / 12 层 → 几何格口 6528
        "cols": 68, "rows": 4, "depths": 2, "levels": 12,
        # asrs_params.js：aisles 2；w 53.0 / d 3.84 / h 21 / x 40.6 / y 0
        "aisles": 2,
        "w_mm": 53000, "d_mm": 3840, "h_mm": 21000,
        "x_mm": 40600, "y_mm": 0,
        "rack_depth_mm": 960,           # 3840 ÷ 4 排；双深 2×480，与料箱深 0.5m 吻合
        "slots_nameplate": 6528,
        "note": "53.0m = 68 列 × 0.78m（CAD 货架单元 L780×W500 含箱）",
    },
]


def seed(apps, schema_editor):
    AsrsRackConfig = apps.get_model("wms", "AsrsRackConfig")
    for row in SEED:
        defaults = dict(row)
        library = defaults.pop("library")
        AsrsRackConfig.objects.get_or_create(library=library, defaults=defaults)


def unseed(apps, schema_editor):
    """回滚：只删这三条出厂行，绝不碰现场新增/改过的其它行。

    为什么按 library 白名单删而不是 ``all().delete()``：回滚一次迁移
    不该顺手清掉现场自己配的库 —— 那是一次看不见的数据丢失。
    """
    AsrsRackConfig = apps.get_model("wms", "AsrsRackConfig")
    AsrsRackConfig.objects.filter(
        library__in=[r["library"] for r in SEED]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("wms", "0023_asrsrackconfig"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
