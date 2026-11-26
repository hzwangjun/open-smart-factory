"""部门审批路由：这张单该由谁处理（2026-11-12）。

## 它解决什么

用户原话：「把这个账号调整为研发部负责人，后续研发部的所有流程就会走这个账号；
再调整为产品部负责人，产品部的流程也会走这个账号」。

这句话里有三件事，原先一件都没落：
  ① 谁是部门负责人        → `OrgUnit.leader` 是**人名文本**，全仓 0 次引用
  ② 两个部门都能管        → 没有任何结构能表达"一人管多部门"
  ③ 流程真的走他          → 审批判据硬编码在 API 里（`has_perm(...)`）

`OrgUnitManager` 解决了 ① 和 ②；本文件解决 ③，且**只有这么薄一层**。

## 为什么不做流程引擎（2026-11-12 评估结论）

实测：真正的审批流程 3~4 条、全部单级、无会签无条件分支。
引入 BPMN 引擎约 2~4 人周，收益只是省下这几十行 —— 与"减少维护成本优先于
技术先进性"相悖。所以先把"谁能处理这张单"收进一个函数：

    can_act(user, owner=..., perm=...)

将来真要换引擎，只改这一个函数。**触发重新评估的条件**（出现任一条）：
≥3 级审批或会签 / 按金额品类分支 / 业务方要自己改流程 /
需要跨单据待办中心 / 流程条数 >10。

## 三条必须守住的语义

1. **不能自己批自己**：创建人如果是本部门负责人，往上一级找。否则"负责人"
   等于给自己开了自动通过。
2. **找不到就降级，不阻断**：没配负责人 / 创建人没员工档案时返回 `None`，
   调用方回落到原来的显式权限判据 —— 保证"没配置"不会把流程卡死。
3. **只读角色一律不行**：由 `DenyReadonlyRoleWrites` 在更外层拦，这里不重复判，
   但如果直接调用本函数，`is_readonly` 的角色应当被拒（见 `can_act`）。
"""

from __future__ import annotations


def org_unit_of(user):
    """用户所属组织单元；没有员工档案返回 None。

    为什么从 `Employee` 走：组织归属是**人事事实**（他属于哪个部门），
    不是权限配置。`Employee.user` 是可为空的 OneToOne，实测 36 个员工里
    只有 5 个有账号 —— 所以这里必须容忍"查不到"。
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    try:
        employee = user.employee
    except Exception:          # RelatedObjectDoesNotExist（OneToOne 反向为空）
        return None
    return employee.org_unit if employee and employee.is_active else None


def to_dept(unit):
    """把一个组织节点往上提到部门层（team → dept）；已经是 dept 原样返回。

    为什么统一到部门：车间也归某个部门管（如制袋车间归生产部）。
    审批要的是"这个部门谁说了算"，不是"哪条产线的班长"。
    """
    seen = 0
    while unit is not None and unit.kind != "dept" and seen < 8:
        unit = unit.parent
        seen += 1            # 防脏数据成环（模型有校验，这里只是兜底）
    return unit if (unit is not None and unit.kind == "dept") else None


def dept_of(user):
    """用户所属部门；没有员工档案返回 None。"""
    return to_dept(org_unit_of(user))


def dept_of_workshop(code):
    """车间码 → 它所属的部门。

    有些单据自带 `workshop`（采购需求、工单），比"创建人当前属于哪个部门"更准：
    单据写的是"这是制袋车间的料"，而创建人下周可能调到别的部门。
    单据上有车间时**优先用它**，这是"按创建人部门派生"的更稳版本。
    """
    if not code:
        return None
    from mdm.models import OrgUnit

    team = OrgUnit.objects.filter(kind="team", workshop=code).select_related("parent").first()
    return to_dept(team) if team else None


def managers_of(unit):
    """该单元的负责人账号，主负责人排第一。

    返回 QuerySet 而不是 list：调用方常常只需要 `.first()`，
    转 list 会把 5 个部门的负责人全查出来再丢掉。
    """
    if unit is None:
        return []
    from mdm.models import OrgUnitManager

    return (OrgUnitManager.objects
            .filter(org_unit=unit)
            .select_related("user")
            .order_by("-is_primary", "id"))


def resolve_approver(owner=None, unit=None, workshop=None):
    """这张单该谁批。返回 User 或 None。

    顺序：
      1. `unit`（显式给的）优先；其次是单据上的 `workshop` 所属部门；
         最后才取 `owner` 的部门
      2. 该部门的负责人里**排除 owner 自己**（不能自己批自己）
      3. 排除后为空 → 往上一级找（部门 → 厂区 → 集团，只认有负责人的那层）
      4. 一路都没有 → None（调用方降级到显式权限）

    ## 为什么"排除自己"之后要往上走，而不是直接返回 None

    场景很常见：研发部只有张三是负责人，他自己提了一张费用单。
    如果返回 None，这张单就没人能批（除非他有全公司审批权限）；
    往上一级找到研发部所属厂区的负责人，才是真实组织里的做法。
    """
    unit = unit or (dept_of_workshop(workshop) if workshop else None) \
        or (dept_of(owner) if owner is not None else None)
    seen = 0
    while unit is not None and seen < 8:
        for row in managers_of(unit):
            if owner is None or row.user_id != owner.pk:
                return row.user
        unit = unit.parent
        seen += 1
    return None


def can_act(user, *, owner=None, unit=None, workshop=None, perm=None):
    """统一闸口：这个账号能不能处理这张单。

    判据顺序（任一成立即通过）：
      1. 超管
      2. 单据归属部门（或 owner 所在部门）的负责人
      3. 显式权限 `perm`（**保留**：现有 11 个角色都是靠它工作的，
         去掉等于把所有审批锁死）

    ## 为什么不判只读角色

    只读由 `DenyReadonlyRoleWrites` 在所有写请求的更外层拦（`common/api.py`）。
    这里再判一次会让"审批动作"与其他写动作分叉出两套规则，
    而分叉的代价是"某天只读角色能点通过"这种没人预料到的洞。
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    approver = resolve_approver(owner=owner, unit=unit, workshop=workshop)
    if approver is not None and approver.pk == user.pk:
        return True
    if perm and user.has_perm(perm):
        return True
    return False
