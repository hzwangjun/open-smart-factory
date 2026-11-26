"""车间数据范围过滤 —— 全系统唯一收口。

为什么要单独一个模块
--------------------
车间过滤此前散落在三处，各写各的：
    common/repository.py  Repository.qs()          （mdm / mes 的 ViewSet 用）
    om/views.py           _scoped_orders()         （按 product__workshop）
    wms/views.py          _scoped()                （按 workshop）
而 dashboard/views.py 的 dashboard_summary **完全没有过滤**，导致车间主任在列表页
看到 0 条数据、在首页却看到全厂 KPI —— 同一账号两套口径，既是越权也是自相矛盾。

本模块提供统一实现，所有"按车间可见性过滤"的需求都必须走这里，禁止再手写 filter。

用法
----
    from common.scope import scoped

    scoped(WorkOrder)                        # 模型自身有 workshop 字段
    scoped(SalesOrder, "product__workshop")  # 通过关联路径过滤（订单无车间字段）
    scoped(ReportRecord, "work_order__workshop")

语义约定
--------
    None      -> 管理层/超管，不限车间
    空集合    -> 未授权任何车间，返回空集（qs.none()，不是全量）
    非空集合  -> 只返回这些车间的数据 **以及** workshop='' 的全厂共用数据（规则 R0）

注意：common/repository.py 的 Repository.qs() 是历史实现，没有 R0；
新代码一律用本模块的 scoped()，旧的 Repository 只是兼容保留。
"""

from django.db.models import Q

from common.models import current_workshops


def visible_workshops():
    """当前请求可见的车间 code 集合；None = 不限"""
    return current_workshops.get()


def is_all_workshops():
    """是否可见全部车间"""
    return current_workshops.get() is None


def scoped(model, workshop_path="workshop", shared=True):
    """按当前用户的车间可见性过滤 queryset。

    :param model:           模型类
    :param workshop_path:   模型上（或关联路径上）表示车间的字段，支持 "a__b" 形式
    :param shared:          该模型是不是"全厂共用的实物"。默认 True，
                           即现行口径：``workshop=''`` 对所有车间可见。

    规则 R0（shared=True 时生效，默认）
    ------------------------------------
    ``workshop=''`` 视为「全厂共用资源」，对任何车间都可见。
    实测依据：``wms_warehouse`` 里成品仓/原料仓的 workshop 全为空，
    ``wms_inventory`` 的 4 条库存 workshop 也全为空。若不让它们可见，
    车间主任打开「库存查询 / 出入库流水」永远是 0 条数据。

    shared=False 是留给未来的收窄开关，现在**默认不使用**
    ----------------------------------------------------
    理论上 ``workshop=''`` 有两种含义：
      · 共享实物（仓库/库位/库存/流水）—— 本就该全厂可见；
      · 还没归属到任何车间的主数据（产品/机台/工单）—— 让所有车间看到
        可能是噪声，还会掩盖"主数据没维护干净"。
    但现在**不拆开**，原因有二：
      1. 拆开会让订单、工单、看板等一大片"跟着产品走"的查询同时变窄，
         已经写好的 300+ 条回归断言要连带改，属于高返工；
      2. 真要治理"无归属主数据"，正确的解法不是改可见性，
         而是**在主数据录入时强制选车间**（产品/机台/工单必填校验），
         从源头不让 ``workshop=''`` 产生 —— 这比在查询层打补丁更彻底。

    ⚠️ 因此：若将来要做"未归属产品对车间不可见"，
       请连同主数据必填校验一起做，并把受影响的查询一次性改完，
       不要只切这一个开关 —— 那会造成"有的接口看得到、有的看不到"，
       正是我们要消灭的那种两套口径。

    另外注意：``shops`` 为空集合时**不能**加 R0 ——
    那表示"未授权任何车间"，连公共数据也不该看到，必须返回 ``qs.none()``。
    """
    qs = model._default_manager.all()
    shops = current_workshops.get()
    if shops is None:
        return qs                      # 不限车间（管理层/超管）
    shops = list(shops)
    if not shops:
        return qs.none()               # 未授权任何车间 -> 明确返回空，绝不放全量
    if shared:
        return qs.filter(
            Q(**{f"{workshop_path}__in": shops})   # 本车间的数据
            | Q(**{workshop_path: ""})             # 全厂共用（workshop 为空）
        )
    return qs.filter(**{f"{workshop_path}__in": shops})


def visible_workshop_choices(enum_cls):
    """把车间枚举按可见性裁剪，供看板/下拉框使用。

    返回 [(code, label), ...]；None（不限）时返回全部。
    """
    shops = current_workshops.get()
    if shops is None:
        return list(enum_cls.choices)
    shops = set(shops)
    return [(c, l) for c, l in enum_cls.choices if c in shops]


def can_see_workshop(code):
    """当前用户是否可见某车间；None 表示"不限"→ 任意车间都可见"""
    shops = current_workshops.get()
    return True if shops is None else code in set(shops)


def assert_in_scope(code, label="车间"):
    """写入前校验：目标车间必须在当前用户可见范围内，否则抛 PermissionDenied。

    为什么写操作要用"服务端校验"而不是"列表过滤"
    --------------------------------------------
    scoped() 解决的是**读**（别车间的数据不给你看）。
    但写操作如果接受客户端传的 workshop 字段，车间用户就能：
      - 把本车间的出库流水记成别的车间 → 污染别车间的产量/成本报表；
      - 或者反过来给自己的车间造一批不存在的入库 → 虚增可发货量。
    列表过滤管不住写入，所以必须在写之前显式拒绝。

    注意 ``workshop=""`` 的语义：空串表示"全厂共用"（见规则 R0），
    对所有车间都可见，因此这里放行。
    """
    from django.core.exceptions import PermissionDenied

    code = code or ""
    if not code or can_see_workshop(code):
        return code
    raise PermissionDenied(f"无权操作{label} {code} 的数据")
