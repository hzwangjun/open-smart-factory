"""用户可见车间（workshop）范围的**唯一判据**（2026-11-13）。

## 为什么要有这个文件

在此之前，同一件事被算了两遍：

  · `common/middleware.py::resolve_workshops()` —— 每个请求进 ContextVar，
    是 `scoped()` 真正用来过滤数据的边界；
  · `dashboard/roles.py::visible_workshops()` —— `user_profile()` 出参，
    前端车间下拉和菜单按它渲染。

两份实现的口径**不一样**：后者会把角色里硬编码的 `workshops` 并进来，
前者只读 `UserWorkshop` 表。于是可能出现"界面上能看到这个车间，
点进去一条数据都没有"，而不报任何错。

现在两处都委托 `resolve_user_workshops()`，一份逻辑、一个结果。

## 判定顺序（用户裁定：调岗要真的影响数据范围）

```
未登录                       -> set()     看不到任何车间数据
超管                         -> None      不限
任一角色 workshops is None   -> None      管理层不限（既有口径保留）
UserWorkshop 有显式授权行     -> 这些行    例外覆盖，优先级高于部门派生
Employee.org_unit 能派生车间 -> 派生集合  调岗即改范围（本次新增）
以上都没有                   -> 角色声明的 workshops / 空集合
```

### 为什么「显式授权」排在「部门派生」前面

现场确实存在"这个人被特批可以看到别的车间"的情况。若部门派生优先，
那条特批会被调岗 silently 抹掉，而且界面上没有痕迹。
于是 `UserWorkshop` 从"唯一的授权表"变成"**例外表**"：
有行 = 显式覆盖，没行 = 跟着组织走。语义没变窄，只是多了一条默认路径。

### 为什么不需要数据迁移

判据是**纯函数**：不存派生结果、不写冗余表。组织一改，下一个请求
立刻按新部门算，不会出现"表里存了旧值、改了不生效"。
存一份派生结果反而要处理失效时机，做错的代价是"调岗了还能看老车间数据"。

`ORG_SCOPE_DERIVATION_ENABLED`（Django setting，默认 True）可整体关掉
部门派生，回落到本次改动前的口径 —— 现场万一发现某个岗位被收权，
改一行配置就能回滚，不必回滚代码。
"""

from django.conf import settings


def _derived_workshops(user):
    """从员工档案的组织节点派生车间集合；没有可派生的返回 None。

    team 节点：直接用它自己的 `workshop` 码。
    dept / site / group：收集其子树下所有 team 节点的车间码。

    ## 为什么一次取全量再在内存里上溯

    `OrgUnit.parent` 是外键，逐个 `node.parent` 会变成 N+1 次查询；
    而组织树只有几十个节点，一次 `values()` 全取回来、在内存里顺着
    parent_id 上溯，比给 `select_related` 写一串 `parent__parent__...`
    更省心，也不会因为层级变深而漏掉某一层。
    """
    try:
        emp = user.employee
    except Exception:
        # `Employee.user` 是可为空的 OneToOne，反向取不到时会抛
        # RelatedObjectDoesNotExist —— 这是"账号没建档"的常态，不是异常。
        return None
    unit = emp.org_unit if emp else None
    if unit is None or unit.pk is None:
        return None

    from mdm.models import OrgUnit

    rows = list(OrgUnit.objects.values("id", "parent_id", "kind", "workshop"))
    parent_of = {r["id"]: r["parent_id"] for r in rows}
    codes = set()
    for row in rows:
        if row["kind"] != "team" or not row["workshop"]:
            continue
        if row["id"] == unit.pk:
            codes.add(row["workshop"])
            continue
        parent_id, seen = row["parent_id"], 0
        while parent_id and seen < 8:        # 8 层足够；防脏数据成环
            if parent_id == unit.pk:
                codes.add(row["workshop"])
                break
            parent_id = parent_of.get(parent_id)
            seen += 1
    return codes or None


def _declared_workshops(names):
    """角色配置里硬编码的车间（旧口径的最后回落）。"""
    from dashboard.roles import role_config

    granted = set()
    for name in names:
        cfg = role_config(name)
        if cfg is not None:
            granted |= set(cfg["workshops"] or [])
    return granted


def _compute(user):
    """返回 `(车间集合或 None, 来源标记)`；来源标记只用于排障。"""
    if not user or not getattr(user, "is_authenticated", False):
        return set(), "anonymous"
    if user.is_superuser:
        return None, "superuser"

    from dashboard.roles import role_config

    names = list(user.groups.values_list("name", flat=True))
    for name in names:
        cfg = role_config(name)
        if cfg is not None and cfg["workshops"] is None:
            # 「不限车间」是管理层口径，优先于一切显式授权 —— 否则
            # 给管理层手滑加一行授权，反而把他从全厂收窄到一个车间。
            return None, "role_unrestricted"

    from common.models import UserWorkshop

    explicit = set(UserWorkshop.objects.filter(user=user)
                   .values_list("workshop", flat=True))
    if explicit:
        return explicit, "explicit"

    if getattr(settings, "ORG_SCOPE_DERIVATION_ENABLED", True):
        derived = _derived_workshops(user)
        if derived:
            return derived, "org"

    declared = _declared_workshops(names)
    return declared, "role_declared" if declared else "none"


def resolve_user_workshops(user):
    """该用户可见的车间 code 集合；`None` = 不限，`set()` = 一个都看不到。"""
    return _compute(user)[0]


def scope_source(user):
    """这个范围是从哪一层来的（排障用）：superuser / role_unrestricted /
    explicit / org / role_declared / none / anonymous。

    用户报"我调岗了怎么还能看老车间数据"时，先看这个标记：
      · explicit  -> 他有一行特批授权，调岗不会覆盖（去用户管理清掉那行）
      · org       -> 已经跟着组织走，去核对 Employee.org_unit
      · role_unrestricted -> 他的角色本来就不限车间，与部门无关
    """
    return _compute(user)[1]
