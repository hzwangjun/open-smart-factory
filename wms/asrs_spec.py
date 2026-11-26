"""立库规格 —— **后端**的唯一来源（列/排/深/层）。

## 为什么需要这份文件

`static/js/asrs_params.js` 里已经有一份（3D / 2.5D 几何要用它）。现在后端也要
同一批数字：批量生成库位、校验库位编号、算占用率分母。**两处各写一份必然漂移，
而且漂移不报错** —— 前端按 13 列画、后端按 14 列建，图上会多一列点不出的格子；
或者反过来，某些库位在图上根本没有位置。**这种不一致只有到现场才穿帮。**

所以本文件与 `asrs_params.js` 是"同一份规格的两种读法"：

  · 前端那份 → 渲染用（带颜色/尺寸/巷道偏移）
  · 本文件   → 数据用（排/列/深/层，生成与校验）

数值必须一致，由 `wms/tests_asrs_spec.py::SpecMatchesFrontendTests` 逐库比对，
不一致直接红。**改规格的正确动作：两处同时改 + 跑测试**，不是只改一处。

## 口径（与前端一致）

    cols    列数（沿库长方向）
    rows    排数（巷道两侧各若干排）
    depths  深数（单深 1 / 双深 2）
    levels  层数（高度方向）
    格口数 = cols × rows × depths × levels

## 三座库用 `Location.library` 区分，**不是**三个 Warehouse

`Location.library`（`stacker_a / stacker_b / multishuttle`）就是这件事的区分器，
唯一约束也建在它上面。模型注释写得很明白：**三座立库同属 WH-ASRS-01、
坐标空间完全重叠**，所以"哪座库"只能由 `library` 说，不能靠 warehouse 或多建一条仓库记录。

⚠ 这条是本方案写过一版、被代码纠正回来的：初版打算新建 `WH-ASRS-02` 表示四向库，
那会造出**两套"哪座库"的表达**（warehouse + library），而两套表达必然分叉，
且分叉不报错。菜单切换库 = 切 `library`，不是切 warehouse。

## 2026-11 起：参数**可配置**，本文件的常量退为"出厂默认值"

现场要能在画布上改参数（列/排/深/层、库房尺寸），改完必须能存下来 ——
所以参数搬进了 `wms.AsrsRackConfig` 表。本文件的 `ASRS_SPEC` 常量**保留不动**，
原因有两层：

1. 它是 `SpecMatchesFrontendTests` 的比对锚点（那条测试逐库拿它比 `asrs_params.js`），
   删了守卫就没了；
2. 全新库 / 迁移还没跑时，`iter_racks()` 要靠它回落 —— 否则立库视图会是空白，
   而空白最像"数据丢了"。

⇒ **读规格一律走 `iter_racks()`，不要直接 import `ASRS_SPEC`。**
   直接读常量等于绕开配置表：改完参数后那条路径还是老值，而且不报错。
"""

# 立库规格（改这里必须同步改 static/js/asrs_params.js，并跑测试）
ASRS_SPEC = [
    {
        "warehouse": "WH-ASRS-01",
        "name": "立库",
        "racks": [
            # A：标称 1892 货位，几何格口 13×17×4×2 = 1768（差 124，见前端文件头说明）
            # 层数按行业实际：成品袋属轻泡货，堆垛机立库常见 **3–5 层**
            # （机械制造类 3–5 层/12–20m；电商托盘 5–8 层）。原 17 层是拍脑袋值。
            {"zone": "A", "library": "stacker_a", "short": "A",
             "cols": 13, "rows": 4, "depths": 2, "levels": 5},
            # ⚠ B 库**双深**（2026-10-31 用户口述改：原按单深 depths=1 建）。
            #   数字后果要说清：几何格口 = 16×2×2×22 = **1408**，
            #   而设备清单的**标称 704**（16×22×2×1）正好是它的一半 ——
            #   两条口径必有一方要改，现场核实后定；在此之前**图上按双深画**。
            {"zone": "B", "library": "stacker_b", "short": "B",
             # 同 A：堆垛机库 5 层
             "cols": 16, "rows": 2, "depths": 2, "levels": 5},
            # 四向库 68×45×4×2 = 24480 格。默认**不落库位主数据**：
            # 一屏 1366 宽下一格约 5px，点不中；且 24480 行没人维护。
            # 视图按参数生成格子，只有"有状态"的才落行（见 docs/twin_exec_plan.md 决策 5）。
            # 四向料箱库：层数受提升机限制，行业常见 8–18m（约 10–20 层）。
            # 原 45 层偏高（那是"每层 1m 以下"的极端密集库），改 12 层；
            # 列数 68 保留 —— 它本来就是**长方形**（宽远大于高）。
            {"zone": "F", "library": "multishuttle", "short": "四向",
             "cols": 68, "rows": 4, "depths": 2, "levels": 12},
        ],
    },
]


def slots_of(rack):
    """这一组货架的几何格口数（= 排 × 列 × 深 × 层）。"""
    return (int(rack["rows"]) * int(rack["cols"])
            * int(rack["depths"]) * int(rack["levels"]))


def rack_label(rack):
    """人读名字，如 ``堆垛机库 · A 货架``（错误信息里要能指到具体一组）。"""
    return f"{rack['_warehouse_name']} · {rack['zone']} 货架"


def iter_racks(only=None, include_fourway=False):
    """遍历货架规格。**优先读表**（`wms.AsrsRackConfig`），表空才回落常量。

    ``only`` 可限定仓库编码；四向库默认跳过（见下）。

    为什么默认跳过四向库：它 24480 格，落主数据没意义（见 ASRS_SPEC 里的注释）。
    需要时显式 ``include_fourway=True``，而不是"因为它在规格里所以顺手落了"。

    ## 为什么改成"读表优先"（2026-11 立库参数可配置）

    参数从"代码常量"变成"库里的配置"之后，**所有读规格的地方都必须读表**，
    否则改完配置只有一半的地方生效 —— 而这半边失效不会报错：

        用户把 A 库改成 14 列 → 网格接口按表画出 14 列
                              → 但 seed 命令仍按常量建 13 列
        结果：图上有一列格子点不出库位。

    所以本函数是**唯一入口**，`asrs_grid` / `asrs_vehicles` /
    `seed_asrs_locations` 全部经过它，签名一个字没变。

    ## 回落规则（两种"没有"必须分开，否则会出现"删了又活了"）

      · **表里一行都没有**（全新库、迁移还没跑、测试环境）→ 回落 `ASRS_SPEC` 常量。
        不回落的话，全新库上打开立库视图会是一片空白，而空白最像"数据丢了"。
      · **表里有行但全被停用**（用户主动把三座库都关了）→ **返回空**，不回落。
        这时候回落等于"软删了却还在用"，用户停不掉任何东西。

    区分这两种情况的判据是 "表里有没有任何行（含停用）"，不是 "有没有启用行"。
    """
    from wms.models import AsrsRackConfig

    # 全表的行数（不过滤 is_active）—— 只为区分上面那两种"没有"。
    if AsrsRackConfig.objects.exists():
        racks = [rack_from_config(c) for c in
                 AsrsRackConfig.objects.filter(is_active=True).order_by("zone")]
    else:
        # ⚠ 回落分支：常量里没有 aisle_width / 单排进深这类字段，
        # 消费者目前也都不读它们（`asrs_vehicles` 用 rows // 2 推巷道数），
        # 所以这里不需要补齐 —— 补齐反而会让"表路径"和"常量路径"给出不同形状。
        racks = []
        for wh in ASRS_SPEC:
            for rack in wh["racks"]:
                racks.append(dict(rack, _warehouse=wh["warehouse"],
                                  _warehouse_name=wh["name"]))

    for rack in racks:
        if only and rack["_warehouse"] != only:
            continue
        if rack.get("library") == "multishuttle" and not include_fourway:
            continue
        yield rack


def mm_to_m(value):
    """毫米整数 → 米浮点。**整个项目里唯一的一处换算**。

    为什么只留一处：表里存毫米（`mdm` 的口径，也是设备标注的最小单位），
    而 `asrs_params.js` / `asrs_scene.js` 全用米（`w: 17.6`）。换算散在两三个
    视图里各写一遍 `/ 1000`，将来改精度（比如毫米改 0.5mm 单位）就会漏一处，
    而漏掉的地方**不会报错**，只会让某个界面上的库房大 1000 倍或小 1000 倍。

    `round(..., 3)` 是为了掐掉二进制浮点的尾巴（21.95 → 21.949999999999999），
    接口里给前端看的是"米"，3 位小数（= 毫米级）已经超过这批设备的精度。
    """
    return round(int(value) / 1000.0, 3)


def rack_from_config(cfg):
    """`AsrsRackConfig` 一行 → 与 `ASRS_SPEC` 同形状的 dict。

    形状必须一致：`asrs_grid` / `asrs_vehicles` / `seed_asrs_locations`
    三个消费者都按 `rack["cols"]` 这种写法取值，两条路径给出不同形状的话，
    表路径会 KeyError → 500（而常量路径照常跑，测试里也照常绿）。

    公开（不带下划线）是因为接口层 `POST /asrs/racks/<pk>/apply/` 也要用它：
    重建必须按**表里刚改过的参数**算，而不是按 `iter_racks()`（那个只返回启用的行）。
    """
    from django.conf import settings
    warehouse, warehouse_name = _warehouse_of(cfg.library)
    result = {
        "zone": cfg.zone,
        "library": cfg.library,
        "short": cfg.short,
        "kind": cfg.kind,
        "cols": cfg.cols, "rows": cfg.rows,
        "depths": cfg.depths, "levels": cfg.levels,
        "aisles": cfg.aisles,
        "revision": cfg.revision,
        # 下面这几个只有渲染用；给出来是为了让"新增消费者"不必再回表查一次。
        "w": mm_to_m(cfg.w_mm), "d": mm_to_m(cfg.d_mm), "h": mm_to_m(cfg.h_mm),
        "x": mm_to_m(cfg.x_mm), "y": mm_to_m(cfg.y_mm),
        "slots_nameplate": cfg.slots_nameplate,
        "_warehouse": warehouse,
        "_warehouse_name": warehouse_name,
    }
    # Rollout is gated until the schema and every consumer are deployed together.
    if getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False):
        from wms.models import AsrsRackSlotLayout
        row = AsrsRackSlotLayout.objects.filter(rack_id=cfg.pk).values_list('excluded_slots', flat=True).first()
        result['excluded_slots'] = row if row is not None else []
    return result


def _warehouse_of(library):
    """库身份 → 它所属的仓库（编码, 名称）。

    为什么不给 `AsrsRackConfig` 加一个 warehouse 字段：**三座立库同属
    `WH-ASRS-01`、坐标空间完全重叠**，这是已经裁定过的结构（见
    `Location.library` 的长注释与 `test_apply_creates_3176_in_one_warehouse`）。
    多一个字段 = 多一处可以填错的地方，而填错不会报错 —— 会造出第二个 asrs 仓，
    于是"哪座库"有两种表达。

    所以仓库归属从常量里查：`ASRS_SPEC` 说 A/B/F 都属于 `WH-ASRS-01`。
    现场将来真加了一座库（表里有、常量里没有）→ 仍归同一个立库仓，
    因为本系统里"立库"只有一个仓，库与库的区别由 `library` 说。
    """
    for wh in ASRS_SPEC:
        for rack in wh["racks"]:
            if rack.get("library") == library:
                return wh["warehouse"], wh["name"]
    return ASRS_SPEC[0]["warehouse"], ASRS_SPEC[0]["name"]


def location_code(zone, row, col, layer, depth):
    """库位编码：``区-排-列-层-深``（与库里既有 7 条完全一致）。

    例：``A-01-01-02-01`` = A 区第 1 排第 1 列第 2 层第 1 深。

    ⚠ 这是**人读标签与扫码内容**，定位仍以四个数字列（row/col/layer/depth）为准。
    两者由同一条命令一次写死；改 code 不改四列，会得到"名字说 2 层、数据说 3 层"
    的格子 —— 不报错，只有盘点时对不上。
    """
    return f"{zone}-{int(row):02d}-{int(col):02d}-{int(layer):02d}-{int(depth):02d}"
