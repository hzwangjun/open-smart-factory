"""工单的车间归属 —— 工单没有 workshop 字段之后的**唯一**过滤入口。

为什么需要这个模块
------------------
用户拍板的单据层级是：

    销售订单   销售部门，无车间
      ↓ 转工单（只是单据转换）
    生产工单   生产部门，无车间、无机台
      ↓ 派工
    派工单     车间 + 机台

所以 `WorkOrder` 上**没有** workshop 字段了，车间信息的唯一来源是
`DispatchList.workshop`。全项目原来有 9 处 `scoped(WorkOrder, "workshop")`、
还有 4 处 `.values("workshop")` 做车间维度聚合 —— 删列后它们全部 FieldError，
所以必须有一个统一封装，而不是每处各写一遍 join。

**三次踩过的坑，这个模块就是为了不再踩：**

1. **直接用 join 过滤会让行数翻倍**：一张工单有 3 张派工单，
   `filter(dispatches__workshop=...)` 会把它算成 3 行 ——
   于是 `Count("id")` 变 3、`Sum("plan_qty")` 变 3 倍。
   **这个错不报错，只让统计变大**，而且"变大"很难被肉眼发现。
   所以这里一律用 `Exists()` 子查询（不产生 join、不乘行）。

2. **"工单属于哪个车间"在跨车间时没有唯一答案**：
   一张工单可能先制布、再淋膜，两拨人各干一段。这时把它算进任何一个车间都是**错的**，
   而错法同样不报错。本模块的规则：**只有一个车间时才算它，多个车间时不归属**
   （`Q(..)` 里按 `annotate` 的计数判断）—— 与 `mdm/site_api.py` 的
   `_resolve_attribution`（"归属不唯一时不摊派"）同一条原则：
   **漏计有角标可以补，错计没有角标**。

3. **`workshop=""` 的语义**：与 `common/scope.py` 的规则 R0 不同，这里
   **不加 R0**。派工单的 workshop 是必填枚举（没有空串），所以不存在
   "全厂共用派工单"这种东西；空串只可能来自脏数据，不该被当成"对所有人可见"。
"""

from django.db.models import Count, Exists, Min, OuterRef, Q

from common.scope import visible_workshops


def _dispatch_exists(workshop_q):
    """子查询：这张工单是否存在满足 `workshop_q` 的派工单。"""
    from mes.models import DispatchList

    return Exists(DispatchList.objects.filter(work_order=OuterRef("pk"))
                  .filter(workshop_q))


def visible_work_orders(queryset=None):
    """当前用户可见的工单：**它至少有一张我可见车间的派工单**。

    对应团队裁决第 2 条：「车间主任在工单页只看得到'本车间有派工单'的工单」。

    三态与 `common.scope.scoped()` 保持一致：
      * `None`（管理层/超管）→ 不过滤；
      * 空集合（未授权任何车间）→ **空集**，绝不放全量；
      * 非空 → 存在本车间派工单的工单。

    ⚠ 为什么不用 `scoped(WorkOrder, "dispatches__workshop")`：
    那会产生 join，一张工单多张派工单时行数翻倍，随后的 `Count` / `Sum` 全部偏大。
    `Exists` 是 WHERE EXISTS 子查询，行数永远是工单数。
    """
    from mes.models import WorkOrder

    qs = queryset if queryset is not None else WorkOrder.objects.all()
    shops = visible_workshops()
    if shops is None:
        return qs
    shops = list(shops)
    if not shops:
        return qs.none()
    return qs.filter(_dispatch_exists(Q(workshop__in=shops)))


def work_orders_of_workshop(workshop_code, queryset=None):
    """某车间的工单（存在该车间派工单的工单）。空 `workshop_code` → 空集。

    空串返回空集而不是全量：派工单的 workshop 是必填枚举，
    "" 不是"全厂共用"，而是"没填对这个参数"，当成全量会静默放大数据。
    """
    from mes.models import WorkOrder

    qs = queryset if queryset is not None else WorkOrder.objects.all()
    if not workshop_code:
        return qs.none()
    return qs.filter(_dispatch_exists(Q(workshop=workshop_code)))


def annotate_unique_workshop(qs):
    """给每个工单标一个 ``ws``：它的**唯一**派工车间；跨车间或没派工 → None。

    用途：车间维度**聚合**（图表 / 数字孪生 / 看板）。这些地方必须是"一行工单
    算一次"，所以既不能 join（会乘行），也不能按 dispatch 分组（会把一张工单
    拆到两个车间、两边都算它全额）。

    做法是"聚合后再取值"：
      * ``_ws_n`` = 该工单的去重车间数；``_ws`` = 最小车间码（仅用于取值）；
      * ``ws = _ws if _ws_n == 1 else None``（None = 归属不唯一，不摊派）。

    这样结果仍是**一行一工单**，随后的 `Sum/Count` 不会被放大。
    ⚠ 用它聚合后要把 `ws is None` 的行**显式丢掉或单独计数**，
    不要静默 group 进 NULL 桶（那会让"跨车间的工单"从所有车间里消失而不留痕）。
    """
    from django.db.models import Case, Value, When
    from django.db.models.functions import Coalesce

    qs = qs.annotate(
        _ws_n=Count("dispatches__workshop", distinct=True),
        _ws=Min("dispatches__workshop"))
    return qs.annotate(
        ws=Case(
            When(_ws_n=1, then=Coalesce("_ws", Value(""))),
            default=Value(None),
        ))


def workshop_map(queryset):
    """``{工单 id: 唯一车间码 或 None}`` —— 一条 SQL，**不乘行**。

    用途：需要"按车间分组"的聚合（图表 / 数字孪生 L1 / 看板）。
    为什么不交给 ORM 的 `values("dispatches__workshop")`：

      * 那是 join，一张工单有 3 张派工单就变 3 行，`Sum(plan_qty)` 直接 3 倍；
      * 先 `annotate(Count(distinct))` 再 `values(注解)` 会触发"聚合套聚合"，
        Django 要么报错、要么生成一个难以验证的 GROUP BY。

    所以这里取"工单 id + 派工车间"的原始行，在 Python 里去重：
    行数 = 工单数 + 派工单数（今天 40 + 74），比一条错三倍的 SQL 便宜得多。
    触发换成纯 SQL 的条件写在契约里：派工单 > 50 万行时再优化。
    """
    result = {}
    rows = queryset.values_list("id", "dispatches__workshop")
    for wo_id, ws in rows:
        if wo_id not in result:
            result[wo_id] = ws if ws else None
        elif result[wo_id] != ws:
            # 第二个不同的车间 → 归属不唯一，置 None（不摊派）
            result[wo_id] = None
    return result


def scope_by_work_order(model, relation="work_order", queryset=None):
    """按"**它的工单**对我可见"过滤子表（报工 / 质检 / 派工）。

    替代原来的 `scoped(ReportRecord, "work_order__workshop")` ——
    那条路径经过 `WorkOrder.workshop`，字段已删，现在会 FieldError（整站 500）。

    ⚠ 为什么是 `work_order__in=<子查询>` 而不是 `filter(work_order__dispatches__workshop=...)`：
    后者是**两层 join**，一条报工会被该工单的**每一张**派工单匹配一次 ——
    报工量、质检数直接翻几倍，而且不会报错。用 `__in=子查询` 时，
    子查询已经对工单去重（Exists 语义），外层每条记录只匹配一次。
    """
    qs = (queryset if queryset is not None
          else model._default_manager.all())
    if visible_workshops() is None:
        return qs
    return qs.filter(**{f"{relation}__in": visible_work_orders().values("pk")})
