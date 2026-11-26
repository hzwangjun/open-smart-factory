"""物料流（收货 → 上架 → 存储 → 拣选 → 发货）——**全厂链路**聚合接口。

`GET /api/v1/wms/flow/?zone=<pk>`

## 为什么是"全厂链路"而不是"这个区内部有多少流量"

流向本身就是跨区的路径：收货区（8#/1F）、立库（4#/7#/8#）、发货月台（7#/1F）
分属不同空间。做成"这个区内部的流量"就没有链路可看了 —— 收货区里的
"上架量"永远是 0，因为上架的**终点**在别的区。

所以口径分两层，**不许混**：

| 层 | 范围 | 字段 |
|---|---|---|
| 数字 | 全厂（受车间隔离约束，见下） | `stages[*].today / pending / current / occupancy / slots` |
| 高亮 | 所选区域 | `stage`（该区处于链路哪一环；不参与链路时为 `null`） |

响应里必须有 `scope_note` 把这件事说给用户听 —— 否则看到"收货 12 单"的人
会以为这是**这个区**的 12 单，而实际上全厂只有这一个区在收货，两个数
今天恰好一样、明天不一样，没人能解释。

## 四条硬判据（改代码前先读这四条，它们比实现细节重要）

### 1. `null ≠ 0`

- **有这个概念、今天真的是 0** → 返回 `0`（"今天一单没来"是业务事实）；
- **没有这个概念** → 返回 `null`（存储环节没有"今日"）；
- **概念在、但这个数说不出口** → 返回 `null` + 原因（见第 2 条的跨单位）。

两者混用的后果：仓库闲着（0 单）和"这个字段没实现"（null）在屏上长得一样，
于是没人能判断该去找仓管还是找开发。所以每个环节带
`today_applicable` / `pending_applicable` 两个布尔，让"null 是哪一种"
**在响应里就可判**，不用读代码；存储环节另有 `null_reason` 逐条写明。

### 2. 每个数字必须能对账

每个环节的 `basis` 字段写清"哪个模型 / 什么过滤条件 / 什么时间范围"，
用户问"这个 12 是怎么来的"时能照着它去库里数出来。代码里的注释更细。

已知的一处**近似**写在响应里（不藏在代码里）：发货环节没有 `shipped_at`
字段，"今日已发货"只能用 `status=done` + `updated_at ∈ 今日` 近似，
单据后续被编辑会把时间推后。要根治得加字段 + 迁移，不在本轮范围。

### 3. 不许 N+1

固定 **8 条聚合 SQL**（无 `zone` 参数时 7 条），与数据量无关：

| # | 查什么 | 怎么查 |
|---|---|---|
| 1 | 区域（含楼层/楼栋） | `scoped()` + `select_related("floor__building")` |
| 2 | 收货 today/pending | `InboundOrder.aggregate`（一次条件聚合两个数） |
| 3 | 上架 today/pending | `WarehouseTask.aggregate`（同上） |
| 4 | 存储 库存量 | `Inventory.values("unit").annotate(Sum)` |
| 5 | 单位中文名 | `common.units.uom_labels()`（`dict_labels` 有意不缓存，见其模块头） |
| 6 | 存储 库位占用 | `wms.views._location_usage`（一次条件聚合） |
| 7 | 拣选 today/pending | `WarehouseTask.aggregate` |
| 8 | 发货 today/pending | `OutboundOrder.aggregate` |

实测（真实库，超管，`?zone=16`）：**10 条** = 2 条登录态（session + user）
+ 8 条上表；不带 `zone` 时 9 条。测试里钉的就是这个数。

`wms/tests_flow.py::QueryBudgetTests` 用 `assertNumQueries` 钉住这个数，
再用"加 20 行数据后查询数不变"防 N+1 —— 后者才是真正防 N+1 的那条
（前者只能证明今天没多查）。

### 4. 权限降级要一致

`zone` 查不到 **或** 不可见 → 一律 404（同一个响应，不泄露"存在但你看不到"）。
判据与 `mdm/zone_views.py::_get_zone` 同源：`scoped(SpaceZone, "workshop")`。
`zone` 不是整数 → 400（参数格式错 ≠ 查不到，也不能让它冒成 500）。

## 车间隔离：这条接口也要遵守

"全厂口径"指的是**口径**，不是"绕过车间隔离"。五个聚合全部套 `scoped()`，
关联路径与对应列表页一致（库存 `location__warehouse__workshop`、
库位 `warehouse__workshop`、任务走 `views.scoped_tasks()`）。于是：

- 管理层 / 超管（`visible_workshops() is None`）→ 真的是全厂；
- 有车间范围的账号 → 是他**可见范围**的汇总。

`scope_note` 因此是**按账号算出来的两句话之一**，不是写死一句"全厂"。
写死会把"你看到的是局部"说成"全厂"，而这正是本项目修过好几次的那类
"同一屏两套口径"（见 `common/scope.py` 模块头）。

## 单位：跨单位合计**不存在**

`Inventory.quantity` 的行是**分单位**的（`kg` / `piece` / `wan_piece` / `米`…），
把它们加成一个数在业务上不存在这个量。实测本库 19 行库存横跨 7 种写法
（`kg` 10 / `piece` 2 / `wan_piece` 2 / `万个` 1 / `个` 1 / `米` 2 / 空 1），
所以下面两种必然出现一种：

- **只有一种（归一后）单位** → `current` = 该单位的数量，`unit` = 它的中文标签；
- **多于一种** → `current = null`、`unit = null`、`mixed_unit = true`，
  明细在 `by_unit` 里逐单位给出。

为什么不照 `warehouse_dashboard` 的做法"照实求和 + 标一个 mixed_unit_hint"：
那里标了提示，但**数字本身仍然是一个跨单位合计**，它进了 KPI 环就会被
当真的量往上报。`wms/wip.py` 的模块头把这条写成硬口径：
"不许出在制总量……任何合计都是物理上不存在的数"。
本接口是新代码，按后者（更严的那条）做 —— `current` 为 `null` 是
**"说不出口"**，不是"没有"（`by_unit` 同时给了可对账的明细）。
单位归一化走 `common.units`（**全系统唯一实现**），不在本文件再写一份。
"""
import datetime
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from common.api import CODE_NOT_FOUND, fail, ok
from common.scope import scoped, visible_workshops
from common.units import normalize_unit, uom_labels
from mdm.models import SpaceZone
from wms.models import (OPEN_TASK_STATUSES, InboundOrder, InboundStatus,
                        Inventory, Location, OutboundOrder, OutboundStatus,
                        TaskType, WarehouseTask)
# 三个**口径**从 views 借，不在这里复制：
#   `_day_start`      "今日 00:00"的本地时区算法（`__date` 会随数据库时区漂，
#                     见它自己的 docstring）。
#   `_location_usage` 库位四分类（占用 = `SUM(Inventory.quantity) > 0`，
#                     **不是** `Location.status != 'free'` —— 那是 2026-10-18
#                     已被推翻的口径，见 `wms/views.py` 的注释块）。
#   `scoped_tasks`    任务的车间可见性（四个落点，只看 to_location 会漏掉
#                     下架与跨仓移库，见它的 docstring）。
# 各写一份的后果在项目里出现过：合计 18.8%、明细行加起来 34.4%，两个数都"看着合理"。
from wms.views import _SUM_DECIMAL, _day_start, _location_usage, scoped_tasks

# ==================== 口径常量（唯一一份）====================

#: 环节顺序 —— 响应里 `stages` 的顺序**固定按这个来**，不按字典顺序。
#: 前端按数组下标画链路，顺序一变整条链就错位（而界面看起来仍然"有条链"）。
STAGE_ORDER = ("receiving", "putaway", "storage", "picking", "shipping")

STAGE_LABELS = {
    "receiving": "收货",
    "putaway": "上架",
    "storage": "存储",
    "picking": "拣选",
    "shipping": "发货",
}

#: 区域类型 → 该区处在链路的哪一环。
#:
#: 键取自 `mdm.models.ZoneKind`（`mdm/models.py:1222`）。**白名单**：
#: 不在表里的 `kind`（含历史脏值）一律 `null` —— 不报错、不猜。
#: `machine` / `office` / `utility` 有意**不出现**在表里：生产车间、办公、
#: 辅助不参与仓储链路，给它们编一环会让"制布车间处在存储环节"这种话出现在屏上。
ZONE_STAGE = {
    "receiving": "receiving",   # ZoneKind.RECEIVING 收货/发货区
    "asrs": "storage",          # ZoneKind.ASRS      立体库区
    "storage": "storage",       # ZoneKind.STORAGE   平库/货架库
}

#: 入库单的"未完成"（白名单）。
#: 为什么是白名单而不是 `exclude(status__in=(done, cancelled))`：
#: 以后新增一个 `rejected` / `on_hold` 状态时，黑名单会**自动**把它算成
#: "待收货"（多算），白名单会**自动**把它漏掉（少算）。两种都错，但白名单
#: 会在加状态的那一刻被 `PendingWhitelistTests` 拦住（它断言
#: "枚举全集 == 白名单 ∪ 终态"），而黑名单不会报任何错。
INBOUND_PENDING_STATUSES = (
    InboundStatus.DRAFT, InboundStatus.CONFIRMED, InboundStatus.RECEIVING,
)
INBOUND_TERMINAL_STATUSES = (InboundStatus.DONE, InboundStatus.CANCELLED)

OUTBOUND_PENDING_STATUSES = (
    OutboundStatus.DRAFT, OutboundStatus.CONFIRMED, OutboundStatus.PICKING,
)
OUTBOUND_TERMINAL_STATUSES = (OutboundStatus.DONE, OutboundStatus.CANCELLED)

#: 任务的"未完成" —— **不另定义**，直接用模型上那份常量。
#: `OPEN_TASK_STATUSES = (pending, assigned, running)`，其补集
#: `{done, failed, cancelled}` 正是"不再占位、也不再等活干"的三种终态：
#:   done      已完成
#:   failed    失败（货没进去；可退回 pending 重试，但**当下**不占位）
#:   cancelled 人明确放弃
#: 复用而不是自己写一份：这个集合同时被数据库唯一约束
#: （`uniq_open_inbound_task_per_location`）和服务层校验用，
#: 长出第二份就会"应用层说未完成、数据库说已完成"，且不报错。
TASK_PENDING_STATUSES = OPEN_TASK_STATUSES


# ==================== 小工具 ====================
def _dec(value):
    """None / "" → Decimal(0)，其余原样（累加前统一类型）。"""
    return Decimal(str(value)) if value not in (None, "") else Decimal("0")


def _qty(value):
    """Decimal → float（3 位）；``None`` **原样返回 None**。

    注意与 `wms/views.py::_num` 的区别：那个把 None 变 0.0（大屏要一个占位数），
    这里必须保留 None —— 本文件的第 1 条判据就是 `null ≠ 0`，
    一个"None→0"的小 helper 会把那条判据从底下抽掉，而且没有任何报错。
    """
    if value is None:
        return None
    return float(round(Decimal(str(value)), 3))


def _today_q(day_start, next_day_start, field="created_at"):
    """[今日 00:00, 明日 00:00) 的半开区间。

    为什么不用 `created_at__date=today`：`__date` 走数据库的 `DATE()` 截断，
    取连接/当前时区，换库后可能整体差一天而**不报错**（见 `views._day_start`）。
    半开区间把口径写在代码里，并且能吃到 `created_at` 上的索引。
    """
    return Q(**{f"{field}__gte": day_start, f"{field}__lt": next_day_start})


def _base_stage(key, today, pending, unit, basis,
                today_applicable=True, pending_applicable=True):
    """五个环节**共有的字段**在这里一次成型 —— 不让每个环节各拼一份。

    少了 `today_applicable` / `pending_applicable`，前端就只能靠"值是 null"
    去猜"是这个环节没这个概念，还是今天恰好没有"（判据 1）。
    """
    return {
        "key": key,
        "label": STAGE_LABELS[key],
        "today": today,
        "today_applicable": today_applicable,
        "pending": pending,
        "pending_applicable": pending_applicable,
        "unit": unit,
        "basis": basis,
    }


# ==================== 五个环节 ====================
def _order_stage(key, day_start, next_day_start):
    """收货 / 发货：单据头计数（各 1 条 SQL，两个数一次条件聚合）。"""
    if key == "receiving":
        qs = scoped(InboundOrder, "warehouse__workshop")
        today_q = _today_q(day_start, next_day_start)
        basis = ("wms.InboundOrder；today = created_at ∈ [今日00:00, 明日00:00) "
                 "的单据数（不筛状态：今天建的单就是今天收的活）；"
                 "pending = status ∈ {draft, confirmed, receiving}")
        pending = INBOUND_PENDING_STATUSES
    elif key == "shipping":
        qs = scoped(OutboundOrder, "warehouse__workshop")
        # ⚠ 发货没有 `shipped_at` 字段（模型上只有 created_at / confirmed_at /
        #   updated_at）。"今日已发货"只能用 `status=done` + `updated_at ∈ 今日`
        #   近似：状态机写 DONE 时会刷新 updated_at（`OutboundOrder.move_to`），
        #   所以它**通常是**完成时刻；但单据之后被任何编辑（哪怕只改备注）都会
        #   把 updated_at 推到编辑那一刻 —— 一条上周发的单今天被改个备注，
        #   就会被算进"今日已发货"。
        #   这是已知近似，**写在 basis 里给用户看**，而不是留在代码里自我安慰。
        #   要根治得加 `shipped_at` 字段（动 models.py + 迁移），本轮不许改模型。
        today_q = _today_q(day_start, next_day_start, "updated_at")
        # 必须叠加"已完成"：否则今天建的草稿也算"今日已发货"。
        today_q &= Q(status=OutboundStatus.DONE)
        basis = ("wms.OutboundOrder；today = status=done 且 updated_at ∈ "
                 "[今日00:00, 明日00:00)（无 shipped_at 字段，用 updated_at 近似，"
                 "单据后续被编辑会把时间推后）；"
                 "pending = status ∈ {draft, confirmed, picking}")
        pending = OUTBOUND_PENDING_STATUSES
    else:                                   # pragma: no cover - 调用方写死三个 key
        raise ValueError(f"未知的单据环节 {key}")

    agg = qs.aggregate(
        today=Count("id", filter=today_q),
        pending=Count("id", filter=Q(status__in=list(pending))),
    )
    return _base_stage(key, agg["today"] or 0, agg["pending"] or 0, "单", basis)


def _task_stage(key, task_type, day_start, next_day_start):
    """上架 / 拣选：`WarehouseTask` 计数（各 1 条 SQL）。"""
    qs = scoped_tasks().filter(task_type=task_type)
    agg = qs.aggregate(
        today=Count("id", filter=_today_q(day_start, next_day_start)),
        pending=Count("id", filter=Q(status__in=list(TASK_PENDING_STATUSES))),
    )
    # today 按 created_at 而不是 finished_at：屏上问的是"今天来了多少活"，
    # 而一条任务可能昨天建、今天完成。用 finished_at 会让"今日 0 单"和
    # "今天刚完成 5 条昨天的任务"同时出现在同一行（两个数都对，读起来矛盾）。
    # created_at 和 pending（还没干完的）在同一个时间轴上，两个数能拼成
    # "今天来的 / 还剩多少"；finished_at 拼不出这个关系。
    # 若产品要"今日完成量"，那要**新增一个字段**，不许改这一个的含义。
    basis = (f"wms.WarehouseTask；task_type={task_type}；"
             "today = created_at ∈ [今日00:00, 明日00:00) 的任务数；"
             "pending = status ∈ {pending, assigned, running}"
             "（= wms.models.OPEN_TASK_STATUSES，补集为终态 done/failed/cancelled）")
    return _base_stage(key, agg["today"] or 0, agg["pending"] or 0, "单", basis)


def _storage_stage():
    """存储：库存量（分单位）+ 库位占用（2 条 SQL：库存 1 + 库位 1）。

    `today` / `pending` **恒为 None 且 `*_applicable=False`** ——
    存储是**存量**概念，没有"今天存储了多少"，也没有"待办"。
    给它们填 0 会让屏上出现"今日存储 0"，读的人会以为"今天没进货"，
    而真实意思是"这一环没有日增量这个维度"。
    """
    inv_qs = scoped(Inventory, "location__warehouse__workshop", shared=True)
    rows = list(
        # `.order_by()` 必须清掉 `Inventory.Meta.ordering`：不清的话 GROUP BY
        # 会把 (material_code, batch_no) 一起带进 SELECT，于是分组变成
        # "按单位 × 物料 × 批次" —— 每个单位返回 N 行，让下面的累加把同一单位
        # 拆成多行（数字偏小、不报错）。这个坑在 `views.warehouse_dashboard`
        # 里已经记过一次（见那里的 unit_count 注释）。
        inv_qs.values("unit").order_by()
        .annotate(qty=Sum("quantity", output_field=_SUM_DECIMAL)))

    labels = uom_labels()
    label_to_code = {v: k for k, v in labels.items()}
    # 归一化会把多个写法折进同一个码（`万个` → `wan_piece`），而 SQL 每个写法
    # 各返回一行，所以这里**必须累加、不能赋值** —— 赋值会让后一行覆盖前一行，
    # 合并后总数反而变小（`wms/wip.py` 里同样注过这一条）。
    groups = {}
    for row in rows:
        raw = row["unit"] or ""
        code, _moved = normalize_unit(raw, label_to_code)
        slot = groups.setdefault(code, {"unit": code, "quantity": Decimal("0")})
        slot["quantity"] += _dec(row["qty"])

    by_unit = sorted(groups.values(), key=lambda g: (-g["quantity"], g["unit"]))
    for g in by_unit:
        g["unit_display"] = labels.get(g["unit"]) or g["unit"] or "未标注"
        g["quantity"] = _qty(g["quantity"])

    mixed = len(by_unit) > 1
    if mixed:
        current, unit = None, None          # 跨单位合计不存在（见模块头"单位"一节）
    elif by_unit:
        current, unit = by_unit[0]["quantity"], by_unit[0]["unit_display"]
    else:
        # 一行库存都没有：0 是**业务值**（仓库就是空的），不是"没实现"。
        # unit 仍是 None —— 没有行就没有单位，编一个"件"会让人以为有 0 件货。
        current, unit = 0.0, None

    # 库位占用：口径的唯一来源是 `views._location_usage`（占用 = 库存合计 > 0）。
    usage = _location_usage(scoped(Location, "warehouse__workshop", shared=True))
    used, total = usage["occupied"], usage["total"]
    # 分母为 0（还没建库位）时给 0.0 而不是 None —— 与 `views._rate` 同口径：
    # 一块屏因为"还没建库位"就黑掉，比老实显示 0% 糟得多。前端可凭
    # `slots.total == 0` 走空态，所以这里不必用 null 表达"没库位"。
    occupancy = round(used / total, 4) if total else 0.0

    stage = _base_stage(
        "storage", None, None, unit,
        basis=("wms.Inventory；current/by_unit = 按 unit 归一后分组求和"
               "（quantity，全部批次与库位）；occupancy/slots = wms.Location "
               "四分类，used = SUM(Inventory.quantity) > 0 的库位数"
               "（**不是** Location.status —— 那个只增不减，见 Location 模型注释）"),
        today_applicable=False, pending_applicable=False)
    stage.update({
        "current": current,
        "mixed_unit": mixed,
        "by_unit": by_unit,
        "occupancy": occupancy,
        "slots": {"used": used, "total": total},
        # 为什么有两个 null，逐条写在响应里（判据 1：null 是哪一种必须可判）
        #
        # ⚠ 这里是**给人看的话**，不许出现字段名/英文 key：
        #   第一版写的是"在途量看上一环（上架）的 pending""明细见 by_unit"，
        #   会逐字显示在右栏（290px）里 —— 现场读到一个 JS 字段名，等于把
        #   "机器 key 漏到人眼前"重演一次（`common/api.py::exception_handler`
        #   里记过同款事故：仓管看到「detail: 发布到大屏需要…」）。
        #   对账用的模型名/字段名放在 `basis` 里（那一串本来就是对账用的），
        #   两者不要混。守卫：`tests_flow.ProseLeakTests`。
        "null_reason": {
            "today": "存储是存量概念，没有「今日」这个维度（不是今天为 0）",
            "pending": "存储没有「待办」这个维度；在途量看上架那一环的待办数",
            **({"current": f"库存横跨 {len(by_unit)} 种单位，跨单位合计不存在，"
                           "明细见下方分单位列表"} if mixed else {}),
        },
    })
    return stage


# ==================== 区域 ====================
def _zone_block(zone):
    """所选区域在响应里的形状。**只在这里定义一次。**

    `floor` 给人读（"1F"），`floor_id` / `floor_name` 给程序用。
    ⚠ 与 `mdm/zone_views.py::_zone_row` 的 `floor`（那里是楼层 **id**）
    **语义不同** —— 所以这里把 id 单独叫 `floor_id`，不让同一个键名
    在两个接口里指两种东西。
    """
    floor = zone.floor
    building = floor.building
    return {
        "id": zone.pk,
        "code": zone.code,
        "name": zone.name,
        "kind": zone.kind,
        # 脏 kind（不在 ZoneKind 里）时 Django 原样返回值、不抛 —— 我们要的
        # 正是"显示原值、不报错"（配合 `ZONE_STAGE` 的白名单 → stage=null）。
        "kind_display": zone.get_kind_display(),
        "workshop": zone.workshop,
        "building": building.code,
        "building_name": building.name,
        "floor": floor.name or f"{floor.level + 1}F",
        "floor_id": floor.pk,
        "floor_name": floor.name,
    }


def _scope_note():
    """把"数字是什么口径"说给用户听 —— 两句话之一，不写死"全厂"。

    写死"全厂"在有车间范围的账号上就是假话（见模块头"车间隔离"一节）。
    """
    tail = ("（数字不是这个区自己的量 —— 收货/上架/发货分属不同区域，"
            "链路本身就是跨区的）")
    if visible_workshops() is None:
        return "数字为全厂口径；高亮的是所选区域所处的环节" + tail
    return "数字为你的车间可见范围的汇总（不是全厂）；高亮的是所选区域所处的环节" + tail


# ==================== 端点 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def material_flow(request):
    """物料流全厂链路：`GET /api/v1/wms/flow/?zone=<pk>`。

    **纯只读**：不挂 `DenyReadonlyRoleWrites`（它只拦写方法，挂在这里空转，
    还会让人误以为这里有写入口）。只读角色、访客都能看。
    """
    now = timezone.now()
    today = timezone.localdate(now)     # 不用 date.today()：那个丢时区
    day_start = _day_start(today)
    next_day_start = _day_start(today + datetime.timedelta(days=1))

    # ---------- 区域（可选）：查不到 / 不可见一律 404，不泄露存在性 ----------
    raw_zone = request.query_params.get("zone")
    zone = None
    if raw_zone not in (None, ""):
        try:
            zone_id = int(raw_zone)
        except (TypeError, ValueError):
            # 参数格式错 ≠ 查不到。给 400 并说清怎么传，别让 500 冒出去
            # （`filter(pk="abc")` 在 SQLite 上抛 ValueError → 500，
            #  用户看到的是"服务器内部错误"，完全猜不到是自己传错了）。
            return fail("zone 必须是区域 id（整数）")
        zone = (scoped(SpaceZone, "workshop")
                .select_related("floor", "floor__building")
                .filter(pk=zone_id).first())
        if zone is None:
            # `code` 显式给 40400：`fail()` 默认是 40000（参数错误），
            # 那会让 HTTP 404 的响应体里写着"业务码=参数错误"，
            # 前端只要读 `code` 就会把"没有这个区"显示成"你传错了参数"。
            return fail("区域不存在或无权访问", code=CODE_NOT_FOUND, status=404)

    # 顺序由 STAGE_ORDER 唯一决定（不是在列表字面量里排一遍）：
    # 加环节只改这一处，顺序不会有两份。
    builders = {
        "receiving": lambda: _order_stage("receiving", day_start, next_day_start),
        "putaway": lambda: _task_stage("putaway", TaskType.PUTAWAY,
                                       day_start, next_day_start),
        "storage": _storage_stage,
        "picking": lambda: _task_stage("picking", TaskType.PICK,
                                       day_start, next_day_start),
        "shipping": lambda: _order_stage("shipping", day_start, next_day_start),
    }
    stages = [builders[key]() for key in STAGE_ORDER]

    return ok({
        "zone": _zone_block(zone) if zone else None,
        # 该区所在环节；不参与链路（生产车间 / 办公 / 辅助 / 脏 kind）为 None
        "stage": ZONE_STAGE.get(zone.kind) if zone else None,
        "stages": stages,
        "scope_note": _scope_note(),
        "as_of": timezone.localtime(now).isoformat(timespec="seconds"),
    })
