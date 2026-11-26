"""PM 业务规则（服务层）—— 所有"能不能这么改"的判断都在这里。

为什么规则不写在视图里、也不只写在前端
------------------------------------
前端可以绕过（改 URL、直接 curl PATCH）。状态机是**业务规则**，
必须在服务端；写在视图里则会出现"列表接口走了 A 套判断、详情接口走了 B 套"，
而两套判断打架时，表现是"同一个操作在两个页面结果不同"。

本文件里的三组核心规则
--------------------
1. **两个状态机**（项目 6 值 / 工作项 5 值）：非法转移 → 400 + 中文原因，
   文案里带上"当前允许哪些下一步"，否则用户只能一个个试。
2. **进度唯一来源**（``progress_map``）：
   挂工单 → 由工单完工数量派生、只读；阶段 → 由子项平均、只读；
   里程碑 → 由状态决定、只读；纯手工任务 → 可写。
   **一个百分比如果有两个来源，最后一定是"谁写得晚算谁的"。**
3. **工单可见性**（``visible_work_orders``）：PM 的可见性由项目成员决定，
   但"展示工单信息"这一步仍是车间维度的事 —— 工单对我不可见时，
   接口返回的 ``work_order_no`` / 产品名一律为 ``null``，不许泄露。
   泄露的坏法是不报错的：车间主任通过项目页看到了别的车间的在产型号。
"""

from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Q
from django.utils import dateparse, timezone

from rest_framework.exceptions import APIException
from rest_framework.exceptions import ValidationError as DRFValidationError

from pm.models import (COMMENT_MAX_LENGTH, DependencyType, ItemStatus,
                       MemberRole, PmComment, PmDependency, PmLabel, PmProject,
                       PmProjectMember, PmRaci, PmWorkItem, Priority,
                       ProjectStatus, RaciRole, WorkItemKind)


class StaleItem(APIException):
    """乐观锁冲突 → **HTTP 409**。

    为什么不复用 ``ValidationError`` 再改 code：DRF 的 ``code`` 只改响应体里
    ``detail.code`` 这一个小字段，**HTTP 状态码仍然是 400**。前端按
    ``res.status === 409`` 判断"刷新后再试"时会走进 else 分支，
    表现是"冲突被当成普通校验错误弹了一个红条，用户不知道要刷新"。

    单独一个异常类把它写成 409，``common/api.py::exception_handler`` 已经
    把 409 映射成业务码 ``40900``，前端两种判据都能用。
    """

    status_code = 409
    default_detail = "这条任务刚被别人改过，请刷新后再试"
    default_code = "conflict"

# ==================== 常量 ====================
# 「全局可见」的角色：这几个角色在 PM 域里等同超管（看全部项目）。
# 为什么按角色名而不是 Django 权限位：PM 的权限是"按项目"的，
# 而 Django 的 Permission 是"按模型"的；按项目授权要 object-level permission
# （引入 django-guardian 那种依赖），换来的只是"更规范"，而一张成员表就够。
GLOBAL_ROLES = {"系统管理员"}

K_STAGE = WorkItemKind.STAGE.value
K_TASK = WorkItemKind.TASK.value
K_MILESTONE = WorkItemKind.MILESTONE.value

# 终态：不再算延误（关掉的项目还挂着"超期 30 天"会让人以为它还在跑）
FINAL_PROJECT_STATUS = {ProjectStatus.CLOSED.value,
                        ProjectStatus.CANCELLED.value}
FINAL_ITEM_STATUS = {ItemStatus.DONE.value, ItemStatus.CANCELLED.value}

# ---------- 项目状态机（合法转移）----------
# 用 dict-of-set 而不是一堆 if：新增状态时只要在这里加一行，
# 忘了加等于"到不了"，比"到处都能到"安全。
PROJECT_TRANSITIONS = {
    ProjectStatus.PLANNING.value: {ProjectStatus.ACTIVE.value,
                                   ProjectStatus.CANCELLED.value},
    ProjectStatus.ACTIVE.value: {ProjectStatus.PAUSED.value,
                                 ProjectStatus.CLOSING.value,
                                 ProjectStatus.CANCELLED.value},
    ProjectStatus.PAUSED.value: {ProjectStatus.ACTIVE.value,
                                 ProjectStatus.CANCELLED.value},
    # 收尾中只能关单：这一步不可跳过，因为"主要交付完成"与"验收结款完成"
    # 之间通常隔着几周，跳过它会让人分不清"关掉的项目"到底是哪种完成。
    ProjectStatus.CLOSING.value: {ProjectStatus.CLOSED.value},
    # 终态不可回到 active：项目关掉通常是结款/结项，重开会让"这个项目的
    # 完成时间"这个数反复变。要复工请新建项目并引用旧项目编码。
    ProjectStatus.CLOSED.value: set(),
    ProjectStatus.CANCELLED.value: set(),
}

# ---------- 工作项状态机 ----------
ITEM_TRANSITIONS = {
    ItemStatus.TODO.value: {ItemStatus.DOING.value,
                            ItemStatus.CANCELLED.value},
    ItemStatus.DOING.value: {ItemStatus.BLOCKED.value, ItemStatus.DONE.value,
                             ItemStatus.CANCELLED.value},
    ItemStatus.BLOCKED.value: {ItemStatus.DOING.value,
                               ItemStatus.CANCELLED.value},
    # 允许"已完成 → 进行中"：任务完成后被发现不合格要返工，这是真实现象。
    # 若禁止，人会新建一条"返工任务"，于是同一件事在系统里有两行，
    # 且其中一行永远 100% —— 统计上等于凭空多了一条已完成任务。
    ItemStatus.DONE.value: {ItemStatus.DOING.value},
    # 允许撤销误操作（取消 → 待开始）。不设时间限制：
    # 加一条"只能当天撤销"会需要一个没人维护的判断，而误操作随时可能发现。
    ItemStatus.CANCELLED.value: {ItemStatus.TODO.value},
}


# ==================== 小工具 ====================
def _label(choices_cls, value):
    """状态码 → 中文显示名（码不认识就原样返回，别在报错路径上再抛异常）"""
    return dict(choices_cls.choices).get(value, value)


def _as_drf_error(exc):
    """把 Django 的 ``ValidationError`` 翻成 DRF 的 400。

    为什么必须翻：``django.core.exceptions.ValidationError`` 不在
    ``common/api.py::exception_handler`` 的分支里，它会被当成"未处理异常"
    → **500 + "服务器内部错误"**。用户看到的是一句没用的提示，
    而我们丢掉的是唯一有用的那句中文原因。
    """
    if getattr(exc, "message_dict", None):
        msgs = [str(m) for v in exc.message_dict.values() for m in v]
    else:
        msgs = [str(m) for m in getattr(exc, "messages", [exc])]
    return DRFValidationError("；".join(msgs))


def _round_half_up(value):
    """四舍五入到整数。

    为什么不用内置 ``round()``：它对 .5 走"银行家舍入"（round(66.5) == 66），
    同一个 66.5% 在不同位置会得到 66 或 67。用 Decimal + HALF_UP，
    结果与车间里的口算一致 —— 而"为什么他是 67 我是 66"这种争议最耗时间。
    """
    return int(Decimal(str(value)).quantize(Decimal("1"),
                                           rounding=ROUND_HALF_UP))


def local_date(dt):
    """aware datetime → 本地日期；naive 也容忍。

    ⚠ 踩过的坑：``timezone.localtime()`` 对 **naive** datetime 会直接抛
    ``ValueError``。项目里 ``USE_TZ=True``，正常读出来的都是 aware，
    但 seed 脚本/老数据可能塞进 naive 值 —— 一旦抛异常，整个甘特接口 500，
    而报错信息只说"naive datetime"，看不出是哪条数据。
    所以这里显式判一下。
    """
    if dt is None:
        return None
    if timezone.is_naive(dt):
        return dt.date()
    return timezone.localtime(dt).date()


def today():
    return timezone.localdate()


def fmt_ts(dt):
    """aware datetime → ``YYYY-MM-DD HH:MM:SS``（**当前时区**，不带微秒）。

    为什么要专门一个函数：项目里有两条格式化路径 —
    DRF 的 ``DATETIME_FORMAT``（会把 aware 时间转成当前时区）与我们自己
    ``strftime``（原样输出，UTC 就是 UTC）。两边差 8 小时，
    而乐观锁就是拿它比对的（见 ``reschedule_item``），
    一份字符串不一致 = 每次拖拽都 409。统一从这里出，只此一处。
    """
    if dt is None:
        return None
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


# ==================== 权限：项目成员制 ====================
def is_global(user):
    """是否"看全部项目"的角色（超管 / 系统管理员）。"""
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    names = set(user.groups.values_list("name", flat=True))
    return bool(names & GLOBAL_ROLES)


def visible_projects(user):
    """当前用户可见的项目。

    ⚠ **不使用** ``common.scope.scoped()``：项目跨车间是常态，
    按车间过滤会让跨车间项目在一半人眼里只剩一半任务（见 models 模块头）。
    """
    qs = PmProject.objects.all()
    if is_global(user):
        return qs
    return qs.filter(Q(members__user=user) | Q(owner=user)).distinct()


def member_role(user, project):
    """该用户在这个项目里的角色；``None`` = 不是成员（看不到）。"""
    if is_global(user):
        return MemberRole.OWNER.value
    rel = PmProjectMember.objects.filter(project=project, user=user).first()
    if rel:
        return rel.role
    # owner 字段也算：建项目时就算忘了写成员行，"负责人"也不该被挡在门外
    if project.owner_id and project.owner_id == getattr(user, "pk", None):
        return MemberRole.OWNER.value
    return None


def require_project_view(user, project):
    """看项目：不是成员 → 403「你不是该项目成员」。

    为什么 403 而不是 404（与"工单越权回 404"不同）：
    项目 id 是从列表页点进来的，列表里本来就只出现自己有权限的项目，
    所以"知道这个 id"已经隐含"它是从我的列表里来的"；
    此时回 403 才能让用户知道"该找人把我拉进项目"，而不是以为链接坏了。
    """
    from django.core.exceptions import PermissionDenied

    if member_role(user, project) is None:
        raise PermissionDenied("你不是该项目成员")


def require_project_write(user, project):
    """改项目（含 sync-milestones）：只有 owner / 全局角色。"""
    from django.core.exceptions import PermissionDenied

    role = member_role(user, project)
    if role is None:
        raise PermissionDenied("你不是该项目成员")
    if role != MemberRole.OWNER.value:
        raise PermissionDenied("只有项目负责人能修改项目本身")


def require_item_write(user, item):
    """改工作项：owner 全改；member 只能改**自己负责的**（或还没人认领的）。

    为什么 member 允许改"未指派"的项：否则 member 新建一条任务、忘了先指派给
    自己，就再也改不了它 —— 会逼着人去改数据库。
    viewer 一律只读。
    """
    from django.core.exceptions import PermissionDenied

    role = member_role(user, item.project)
    if role is None:
        raise PermissionDenied("你不是该项目成员")
    if role in (MemberRole.OWNER.value,):
        return
    if role == MemberRole.VIEWER.value:
        raise PermissionDenied("你在这个项目里是只读角色，不能修改")
    # member
    if item.assignee_id and item.assignee_id != getattr(user, "pk", None):
        raise PermissionDenied("你只能修改自己负责的工作项（或先让对方转派给你）")


# ==================== 状态机 ====================
def _assert_transition(table, choices_cls, current, target, what):
    """校验一次状态转移。返回 True 表示"确实要改"，False 表示"本来就是这个状态"。

    两种返回值的意义：PATCH 请求经常把没变的字段一起带上来，
    如果把"当前状态 == 目标状态"也判成非法，前端每次保存都得先比一遍 ——
    而"忘了比"的后果是 400，用户会以为"这单保存不了"。
    """
    valid = {c for c, _ in choices_cls.choices}
    if target not in valid:
        raise DRFValidationError(
            f"未知的{what}状态「{target}」，可选值：{'、'.join(sorted(valid))}")
    if target == current:
        return False
    allowed = table[current]
    if target not in allowed:
        if not allowed:
            raise DRFValidationError(
                f"「{_label(choices_cls, current)}」是终态，"
                f"不能再修改为「{_label(choices_cls, target)}」")
        raise DRFValidationError(
            f"「{_label(choices_cls, current)}」不能直接到"
            f"「{_label(choices_cls, target)}」，当前允许："
            f"{'、'.join(_label(choices_cls, a) for a in sorted(allowed))}")
    return True


def prepare_project_transition(project, target):
    """校验项目状态转移并在内存里改好；返回 ``True`` 表示确实有变化。

    拆成"准备 / 落库"的理由同 ``prepare_item_transition``：让
    "改状态 + 改字段"落在同一次 save 里，不留下半截写入。
    """
    if not _assert_transition(PROJECT_TRANSITIONS, ProjectStatus,
                              project.status, target, "项目"):
        return False
    project.status = target
    # 关单时补实际完成日期：这是"人点关单的那一天"，不填的话
    # 详情页上"实际完成"永远是空的，而空值会被读成"没完成"。
    if target == ProjectStatus.CLOSED.value and not project.actual_finish:
        project.actual_finish = today()
    return True


def transition_project(project, target, user=None):
    """推进项目状态（非法转移 → 400 + 中文原因）。"""
    if prepare_project_transition(project, target):
        save_project(project, user)
    return project


def prepare_item_transition(item, target, block_reason=""):
    """校验状态转移，并**在内存里**把 status/closed_at/actual_finish 改好。

    返回 ``True`` 表示确实有变化（调用方要落库）。

    为什么拆成"准备 / 落库"两步
    --------------------------
    PATCH 经常同时改字段和状态（"把这条标成完成，顺手改个标题"）。
    如果先在 transition 里落库、再校验字段，字段报错时状态已经存下了 ——
    用户看到 400 以为"什么都没变"，刷新后发现任务已经完成了。
    拆开之后，字段与状态在**同一次 save** 里提交。
    """
    old_reason = item.block_reason
    if target == ItemStatus.BLOCKED.value:
        reason = (block_reason or item.block_reason or "").strip()
        if not reason:
            # 没有原因的"阻塞"在周会上解释不清，而 PM 模块的全部价值
            # 就是"周会上能讲清楚"。
            raise DRFValidationError("标记为「阻塞」必须填写阻塞原因")
        item.block_reason = reason
    if not _assert_transition(ITEM_TRANSITIONS, ItemStatus,
                              item.status, target, "工作项"):
        # 状态没变：只有"顺手改了阻塞原因"这一种情况才值得落库。
        return item.block_reason != old_reason
    item.status = target
    if target in FINAL_ITEM_STATUS:
        item.closed_at = timezone.now()
    else:
        item.closed_at = None
    if target == ItemStatus.DONE.value and not item.actual_finish:
        item.actual_finish = today()
    return True


def transition_item(item, target, user=None, block_reason=""):
    """推进工作项状态（校验 + 落库）。"""
    changed = prepare_item_transition(item, target, block_reason)
    if changed:
        save_item(item, user)
    return item


# ==================== 进度：唯一来源 ====================
class Progress:
    """一个工作项的"展示进度"。

    value    : int 或 None。None 的语义是**不可算**（不是 0%）——
               前端必须显示 ``—``，不许画一根空进度条。
    source   : work_order / manual / stage / milestone
    editable : 能不能手工改
    hint     : 给用户看的一句话（"由工单 WO-xxx 派生"）
    """

    __slots__ = ("value", "source", "editable", "hint")

    def __init__(self, value, source, editable, hint):
        self.value = value
        self.source = source
        self.editable = editable
        self.hint = hint

    def as_dict(self):
        return {"progress": self.value, "progress_source": self.source,
                "progress_editable": self.editable, "hint": self.hint}


HINT_STAGE = "阶段进度由子项平均得出（不含里程碑）"
HINT_MILESTONE = "里程碑进度由状态决定：已完成 100，否则 0"
HINT_MANUAL = "手工填写"


def work_order_progress(wo):
    """工单派生进度 → ``(值, 备注)``。

    规则（``report/pm_module_spec.md`` §2.8 + team-lead 终裁）：
      · ``plan_qty > 0``：``min(100, round(finished/plan×100))``，封顶 100。
        为什么封顶：120% 会让人以为"这条任务比计划还多"，而那是**工单超交**，
        那件事应该在工单侧表达，不该借 PM 的进度条说出来。
      · ``plan_qty = 0``：返回 **None**（不可算）。
        这里与规格 §2.8 的表格有一处冲突 —— 那张表写"工单 done → 100，否则 0"，
        而终裁与 §2.8 后半段都要求"返回 None"。取 None 的理由更硬：
        ``x/0`` 算出来的 0 是"看起来正常的假数"，没人会去核对分母。
    """
    plan = wo.plan_qty or Decimal("0")
    if plan <= 0:
        return None, "计划量未填"
    finished = wo.finished_qty or Decimal("0")
    pct = Decimal(finished) / Decimal(plan) * Decimal("100")
    return min(100, max(0, _round_half_up(pct))), ""


def _leaf_progress(item):
    """里程碑 / 任务 / （占位）阶段的进度。"""
    if item.kind == K_MILESTONE:
        return Progress(100 if item.status == ItemStatus.DONE.value else 0,
                        "milestone", False, HINT_MILESTONE)
    if item.kind == K_TASK:
        if item.work_order_id:
            value, note = work_order_progress(item.work_order)
            hint = f"由工单 {item.work_order.wo_no} 派生"
            if note:
                hint = f"{hint}（{note}）"
            return Progress(value, "work_order", False, hint)
        return Progress(item.progress, "manual", True, HINT_MANUAL)
    # stage 的最终值在 progress_map 的第二趟算
    return Progress(item.progress, "stage", False, HINT_STAGE)


def progress_map(items):
    """一次算完一批工作项的展示进度，返回 ``{pk: Progress}``。

    为什么要"一批"而不是"一条"：
    项目详情一次要算 50~200 条。逐条算阶段进度就是逐条查子项 ——
    200 次 SQL，页面上表现为"点开项目要等两秒"，而它不会报错，
    所以只会在某天有人抱怨"系统变慢了"时才被发现。
    """
    items = list(items)
    by_parent = {}
    for it in items:
        by_parent.setdefault(it.parent_id, []).append(it)

    out = {it.pk: _leaf_progress(it) for it in items}

    # 第二趟：阶段 = 子项平均（**不按工期加权**）。
    # 为什么按条数而不是按工期：工期多数是空的（可空），按工期加权会在
    # 工期缺失时算出 0 或 100 的跳变；"完成 3/5 条 = 60%" 在工期不可靠时更稳。
    for it in items:
        if it.kind != K_STAGE:
            continue
        kids = [c for c in by_parent.get(it.pk, [])
                if c.kind != K_MILESTONE and out[c.pk].value is not None]
        if not kids:
            out[it.pk] = Progress(None, "stage", False, HINT_STAGE)
            continue
        avg = Decimal(sum(out[c.pk].value for c in kids)) / Decimal(len(kids))
        out[it.pk] = Progress(_round_half_up(avg), "stage", False, HINT_STAGE)
    return out


def item_progress(item):
    """单条工作项的展示进度（阶段会顺带取它的子项）。"""
    if item.kind == K_STAGE:
        kids = list(item.children.all().select_related("work_order"))
        return progress_map([item, *kids])[item.pk]
    return progress_map([item])[item.pk]


def manual_progress_error(item):
    """如果要手改进度，会得到哪句错误；可手改时返回 ``None``。

    文案里的工单号是必须的：只说"不能改"会让人去翻接口文档，
    说了工单号，用户当场就知道"哦这数跟工单走"。
    """
    if item.kind == K_STAGE:
        return "阶段进度由子项平均得出，不能手改"
    if item.kind == K_MILESTONE:
        return "里程碑进度由状态决定（已完成 100，否则 0），不能手改"
    if item.work_order_id:
        return (f"该任务进度由工单 {item.work_order.wo_no} 派生，不能手改")
    return None


def check_manual_progress(item, value):
    """校验"这条工作项能不能手改进度、值合不合法"，返回规范化后的整数。

    **不落库** —— 理由同 ``prepare_item_transition``：字段与进度要在
    同一次 save 里提交，否则报错时会留下一半已生效的修改。
    """
    msg = manual_progress_error(item)
    if msg:
        raise DRFValidationError(msg)
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise DRFValidationError("进度必须是 0 到 100 之间的整数")
    if not 0 <= value <= 100:
        raise DRFValidationError("进度必须是 0 到 100 之间的整数")
    return value


def set_manual_progress(item, value, user=None):
    """手工改进度（挂了工单 / 阶段 / 里程碑一律 400）。"""
    item.progress = check_manual_progress(item, value)
    save_item(item, user)
    return item


# ==================== 统计 ====================
def delay_days(plan_finish, finished=False):
    """延误天数（自然日）。

    为什么按自然日而不是工作日：车间周末也开机，而"工作日"要一张节假日表
    （本项目没有）。用不存在的日历算工期 = 用假设生成事实。
    """
    if finished or not plan_finish:
        return 0
    return max(0, (today() - plan_finish).days)


def project_stats(project, items=None):
    """项目列表要的聚合：任务数 / 完成数 / 进度 / 延误天数。

    · 任务数只数 ``kind=task``（阶段是容器，里程碑**不计入** —— 终裁第 4 条：
      一个未完成的里程碑会让项目进度永远卡在 99%，而里程碑本质是"某天要交付"，
      它不是工作量）；
    · 进度 = **顶层条目**（阶段 / 直接挂在项目下的任务）的进度平均，
      里程碑排除。按顶层平均而不是按全部任务平均：顶层是 PM 在页面上
      真正看到的那几行，口径要和他眼睛看到的对齐。
    """
    items = list(items if items is not None
                 else project.items.all().select_related("work_order"))
    pm = progress_map(items)

    tasks = [i for i in items if i.kind == K_TASK]
    done = [t for t in tasks if t.status == ItemStatus.DONE.value]
    top = [i for i in items
           if i.parent_id is None and i.kind != K_MILESTONE]
    values = [pm[i.pk].value for i in top if pm[i.pk].value is not None]

    progress = _round_half_up(Decimal(sum(values)) / Decimal(len(values))) \
        if values else None
    return {
        "task_count": len(tasks),
        "done_count": len(done),
        "progress": progress,
        "delay_days": delay_days(
            project.plan_finish,
            finished=project.status in FINAL_PROJECT_STATUS),
    }


def item_inconsistent(item, prog):
    """状态与进度互相矛盾？（界面要显形，**不许自动修正**）

    「已完成但进度 60%」是真实存在的状态（任务做完了但工单还没完工），
    自动把它改成 100 会把"人填错了"或"工单没报完工"这个事实抹掉。
    """
    if prog is None or prog.value is None:
        return False
    if item.status == ItemStatus.DONE.value and prog.value < 100:
        return True
    return item.status != ItemStatus.DONE.value and prog.value >= 100


# ==================== 保存（统一入口）====================
def save_project(project, user=None):
    """保存项目：补审计字段 + 把模型层的 ValidationError 翻成 400。"""
    if user is not None and getattr(user, "is_authenticated", False):
        if project._state.adding and not project.created_by_id:
            project.created_by = user
        project.updated_by = user
    try:
        project.save()
    except Exception as exc:            # noqa: BLE001 —— 只翻 ValidationError
        from django.core.exceptions import ValidationError as DjangoVE

        if isinstance(exc, DjangoVE):
            raise _as_drf_error(exc)
        raise
    return project


def save_item(item, user=None):
    """保存工作项（同上）。所有写路径都必须走这里，不许直接 ``item.save()``。"""
    if user is not None and getattr(user, "is_authenticated", False):
        if item._state.adding and not item.created_by_id:
            item.created_by = user
        item.updated_by = user
    try:
        item.save()
    except Exception as exc:            # noqa: BLE001
        from django.core.exceptions import ValidationError as DjangoVE

        if isinstance(exc, DjangoVE):
            raise _as_drf_error(exc)
        raise
    return item


# ==================== 树 ====================
def build_tree(rows):
    """把平表拼成树（输入/输出都是 dict，序列化只做一次）。

    为什么要"先序列化再拼"而不是"递归序列化子项"：
    递归写法每条记录都会重新跑一遍序列化器（含 N+1 查询），
    而且父子顺序会由递归顺序决定 —— 一旦与 ``sort`` 不一致，
    界面上"我拖好的顺序"就回来了。
    """
    nodes = {r["id"]: {**r, "children": []} for r in rows}
    roots = []
    for node in nodes.values():
        pid = node.get("parent")
        if pid and pid in nodes:
            nodes[pid]["children"].append(node)
        else:
            roots.append(node)
    return roots


# ==================== 交付里程碑（从订单交期生成）====================
def sync_milestones(project, user=None):
    """按项目关联的销售订单交期生成"交付里程碑"。**幂等**。

    幂等键是 ``(project, sales_order, kind=milestone)``：
    已经有就**更新**、没有才新建。为什么不用 "先删后建"：
    删了再建会换掉主键，而前端可能正拿着旧 id 在页面上，
    表现是"同步完之后点里程碑报 404"。

    返回 ``(created, updated, warnings)``：三个数都要回给用户 ——
    只说"同步成功"的话，"这次没更新" 和 "这次漏了一条" 长得一模一样。
    """
    created = updated = 0
    warnings = []
    for so in project.sales_orders.all().order_by("delivery_date", "id"):
        if not so.delivery_date:
            warnings.append(f"订单 {so.order_no} 没有交付日期，已跳过")
            continue
        title = f"订单 {so.order_no} 交付"
        item = PmWorkItem.objects.filter(
            project=project, sales_order=so, kind=K_MILESTONE).first()
        if item is None:
            item = PmWorkItem(project=project, kind=K_MILESTONE,
                              sales_order=so, title=title,
                              plan_start=so.delivery_date,
                              plan_finish=so.delivery_date,
                              sort=9999)
            save_item(item, user)
            created += 1
            continue
        if (item.title != title or item.plan_start != so.delivery_date
                or item.plan_finish != so.delivery_date):
            item.title = title
            item.plan_start = so.delivery_date
            item.plan_finish = so.delivery_date
            save_item(item, user)
            updated += 1
    return created, updated, warnings


# ==================== 甘特 ====================
def gantt_payload(user, date_from=None, date_to=None, group="project"):
    """PM 甘特数据（天粒度，两层泳道）。

    响应形状（与 ``sched_gantt.js`` 共用"行/条"契约，字段名一致、值域不同）::

        axis  : {unit: day, from, to, tz, today}
        lanes : [{id, label, kind: project|stage, parent_id?}]
        bars  : [{id, lane_id, start, end, label, status, kind,
                  overdue_days, progress}]

    时间域（domain）取**并集**
    ------------------------
    PM 意图日期 ∪ 关联工单的 plan_start/plan_end（换算成本地日期）∪ 项目计划起止。
    为什么要并集：只用 PM 的日期撑域，工单那一层的条会画到画布外 ——
    **裁掉且不报错**，用户只会觉得"这个任务怎么没画出来"。
    请求参数 ``from/to`` 只**扩大**时间域，不裁剪：裁剪正是上面那个坏法。
    """
    if group not in ("project", "stage"):
        raise DRFValidationError("group 只能是 project 或 stage")

    projects = list(visible_projects(user).order_by("code", "id"))
    project_ids = [p.pk for p in projects]
    items = list(PmWorkItem.objects
                 .filter(project_id__in=project_ids)
                 # 一次带出工单：工单号要展示、工单计划时间要撑 domain，
                 # 逐条查会让甘特页在 200 条任务时变成 200 次额外 SQL。
                 .select_related("work_order")
                 .order_by("project_id", "sort", "id"))

    by_project = {}
    for it in items:
        by_project.setdefault(it.project_id, []).append(it)

    lanes, bars = [], []
    lo = hi = None

    def stretch(start, end):
        nonlocal lo, hi
        if start and (lo is None or start < lo):
            lo = start
        if end and (hi is None or end > hi):
            hi = end

    t = today()
    for project in projects:
        lane_id = f"p{project.pk}"
        lanes.append({"id": lane_id, "label": f"{project.code} {project.name}",
                      "kind": "project"})
        stretch(project.plan_start, project.plan_finish)

        proj_items = by_project.get(project.pk, [])
        stage_lane = {}
        if group == "stage":
            for it in proj_items:
                if it.kind != K_STAGE:
                    continue
                sid = f"{lane_id}-s{it.pk}"
                stage_lane[it.pk] = sid
                lanes.append({"id": sid, "label": it.title, "kind": "stage",
                              "parent_id": lane_id})

        for it in proj_items:
            start = it.plan_start or it.plan_finish
            end = it.plan_finish or it.plan_start
            # 工单计划时间也撑 domain（即使这条 PM 任务自己没填日期）
            if it.work_order_id:
                stretch(local_date(it.work_order.plan_start),
                        local_date(it.work_order.plan_end))
            if not start and not end:
                continue
            stretch(start, end)
            target_lane = lane_id
            if group == "stage":
                if it.kind == K_STAGE:
                    target_lane = lane_id          # 阶段条画在项目行上（占满行）
                elif it.parent_id in stage_lane:
                    target_lane = stage_lane[it.parent_id]
            finished = it.status in FINAL_ITEM_STATUS
            bars.append({
                "id": f"i{it.pk}",
                "lane_id": target_lane,
                "start": start.isoformat() if start else None,
                "end": end.isoformat() if end else None,
                "label": it.title,
                "status": it.status,
                "kind": it.kind,
                "overdue_days": delay_days(end, finished),
                "item_id": it.pk,
                # 行版本号（拖拽的乐观锁要它）。**必须带**：
                # 不带的话前端只能为每个项目再拉一次平表去凑版本号，
                # 而那次请求失败时它就只能拒绝拖拽并提示"刷新" ——
                # 一个本可以就地完成的操作被网络抖动挡住。
                "expected_updated_at": fmt_ts(it.updated_at),
            })

    # 时间域兜底：一条带日期的都没有时，给"本月"这个窗口，
    # 而不是空轴（空轴在页面上是一片白，看起来像加载失败）。
    if lo is None:
        lo = t.replace(day=1)
    if hi is None:
        hi = lo
    if date_from and date_from < lo:
        lo = date_from
    if date_to and date_to > hi:
        hi = date_to

    bars.sort(key=lambda b: (b["start"] or "", b["lane_id"]))
    return {
        "axis": {"unit": "day", "from": lo.isoformat(), "to": hi.isoformat(),
                 "tz": timezone.get_current_timezone_name(),
                 "today": t.isoformat()},
        # domain 是 axis 的别名（契约 §3.4 用的是这个名字）。两个都发，
        # 免得前端按其中一份写完、另一份对不上时只能靠猜。
        "domain": {"start": lo.isoformat(), "end": hi.isoformat()},
        "lanes": lanes,
        "bars": bars,
    }


# ==================== 筛选（列表查询）====================
def parse_int_list(raw, label):
    """把 ``"3,7"`` 解析成 ``[3, 7]``；空串 → 空列表。

    为什么自己解析而不用 DRF 的 ``ListField``：这里的入参是**查询参数**
    （字符串），而 DRF 的 ListField 面向的是请求体（JSON 数组），
    两者形状不同。解析不了就报 400，不静默忽略。
    """
    if not raw:
        return []
    out = []
    for part in str(raw).split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            raise DRFValidationError(f"{label} id 必须是数字：{part}")
    return out


def parse_str_list(raw, label):
    """把 ``"urgent,high"`` 解析成 ``["urgent", "high"]``；空串 → 空列表。"""
    if not raw:
        return []
    return [p.strip() for p in str(raw).split(",") if p.strip()]


def filter_items(qs, params):
    """工作项列表的筛选（``priority`` / ``labels`` / ``assignee`` / ``status``）。

    · ``priority=urgent,high`` —— 优先级筛选（逗号分隔，**OR** 关系）；
    · ``labels=3,7``         —— 标签筛选（逗号分隔，**AND** 关系：
      必须同时含这些标签。AND 的实现是"连着 filter 多次"，
      每次 filter 是一次独立的 join —— 所以是"同时满足"而不是"任一满足"）；
    · ``assignee=5``        —— 负责人筛选；
    · ``status=todo,doing`` —— 状态筛选（逗号分隔，OR 关系）。

    筛选放在服务层而不是视图层：视图里出现第二个筛选实现时，
    "项目页筛出来的条数"和"列表页筛出来的条数"就会不一样 ——
    而这种差异在页面上看不出来。
    """
    priority = parse_str_list(params.get("priority"), "优先级")
    if priority:
        unknown = [p for p in priority if p not in PRIORITY_RANK]
        if unknown:
            raise DRFValidationError(
                "未知的优先级：{}（可选：{}）".format(
                    "、".join(unknown), "、".join(PRIORITY_RANK)))
        qs = qs.filter(priority__in=priority)

    label_ids = parse_int_list(params.get("labels"), "标签")
    for lid in label_ids:
        qs = qs.filter(labels__id=lid)

    assignee = parse_int_list(params.get("assignee"), "负责人")
    if assignee:
        qs = qs.filter(assignee_id__in=assignee)

    status = parse_str_list(params.get("status"), "状态")
    if status:
        unknown = [s for s in status if s not in ItemStatus.values]
        if unknown:
            raise DRFValidationError(
                "未知的状态：{}（可选：{}）".format(
                    "、".join(unknown), "、".join(ItemStatus.values)))
        qs = qs.filter(status__in=status)
    return qs


# ==================== 我的任务 ====================
def my_items(user, overdue_only=False, params=None):
    """跨项目列出"分配给我"的工作项（**只返回行**，进度交给序列化器算）。

    为什么这里不算进度：阶段行的进度要靠它的子项，而"我的任务"里
    子项通常不在列表内 —— 在这里算会得到 None（界面显示 "—"，
    看起来像数据丢了）。交给序列化器的 ``item_progress`` 按需取子项，
    单条一次查询，比"先猜一批再算错"划算。

    ``params`` 支持 ``priority`` / ``labels`` 筛选与 ``ordering=priority``
    （按优先级排：urgent → low，同优先级按 ``plan_finish`` 升序）。
    """
    params = params or {}
    projects = visible_projects(user)
    qs = (PmWorkItem.objects
          .filter(assignee=user, project__in=projects)
          .exclude(status=ItemStatus.CANCELLED.value)
          .select_related("project", "parent", "work_order"))
    qs = filter_items(qs, params)

    rows = list(qs)

    if overdue_only:
        rows = [r for r in rows if delay_days(
            r.plan_finish, finished=r.status in FINAL_ITEM_STATUS) > 0]

    if (params.get("ordering") or "") == "priority":
        # 优先级排序：紧急的排最前；同一优先级按计划完成升序，
        # 没填日期的排最后（"没有日期"不该抢占最上面那几行）。
        rows.sort(key=lambda r: (
            PRIORITY_RANK.get(r.priority, len(PRIORITY_RANK)),
            r.plan_finish is None, r.plan_finish or today(),
            r.project.code))
    else:
        # 排序：先按计划完成（没填的排最后），再按项目编码 ——
        # 没填日期的排在最后，是因为"没有日期"不该抢占最上面那几行。
        rows.sort(key=lambda r: (r.plan_finish is None,
                                 r.plan_finish or today(),
                                 r.project.code))
    return rows


# ==================== 工单选择器 ====================
def search_work_orders(kw="", limit=20):
    """给"挂工单"下拉用：只返回**当前用户可见**的工单。

    ⚠ 必须复用 ``mes.scoping.visible_work_orders()``，不许自己写
    ``filter(workshop=...)``：后者会让"能选到但打不开"的工单出现在下拉里，
    用户选完发现自己看不到这张单 —— 而界面只会显示空白，不报错。
    """
    from mes.scoping import visible_work_orders

    qs = visible_work_orders().select_related("product", "sales_order")
    kw = (kw or "").strip()
    if kw:
        qs = qs.filter(Q(wo_no__icontains=kw)
                       | Q(product__name__icontains=kw)
                       | Q(product__code__icontains=kw)
                       | Q(sales_order__order_no__icontains=kw))
    return list(qs.order_by("-created_at")[:limit])


def visible_work_order_ids(ids):
    """这批工单里，当前用户**看得见**的那些 id 集合。

    用途：序列化时决定"要不要把工单号/产品名发出去"。
    一次 ``__in`` 查询即可（id 数量 = 当前页的工作项数），不要逐条判。
    """
    from mes.scoping import visible_work_orders

    ids = {i for i in ids if i}
    if not ids:
        return set()
    return set(visible_work_orders().filter(pk__in=ids)
               .values_list("pk", flat=True))


# ==================== 拖拽改期（乐观锁）====================
def reschedule_item(item_id, start, end, expected_updated_at, user):
    """拖拽改期：整条覆盖两个日期，带乐观锁。

    为什么这里**是**并发校验，而普通 PATCH 不是
    ------------------------------------------
    普通 PATCH 只改用户眼前那一两个字段；而甘特拖拽是"整条覆盖"——
    两个人同时拖同一条任务，后保存者会**静默**覆盖前者，而覆盖后
    画面看起来完全正常（条还在那儿，只是位置变了）。所以这条路径必须比
    ``updated_at``，不一致回 **409**（不是 412：前端不处理预条件头）。

    ⚠ 踩过的坑：DRF 渲染 ``updated_at`` 用的是 ``DATETIME_FORMAT``
    ``'%Y-%m-%d %H:%M:%S'`` —— **不带微秒**。浏览器把它原样传回来，
    如果拿它和库里的值（带微秒）直接比，**永远不相等**，
    于是每次拖拽都 409，整个功能看起来"就是坏的"。
    所以两边都截到秒后再比。
    """
    with transaction.atomic():
        # 读-比-写必须在一个事务里并锁住这一行，否则"比完到写之前"
        # 别人还能把新值提交上去，锁等于没加。
        item = (PmWorkItem.objects.select_for_update()
                .select_related("project", "work_order")
                .filter(pk=item_id).first())
        if item is None:
            from django.http import Http404

            raise Http404("工作项不存在")
        require_item_write(user, item)

        expected = _parse_expected(expected_updated_at)
        current = item.updated_at
        if current is not None and timezone.is_aware(current):
            current = current.replace(microsecond=0)
        if expected is None or current is None or expected != current:
            raise StaleItem()

        if end < start:
            raise DRFValidationError("计划完成不能早于计划开始")
        if item.kind == K_MILESTONE and start != end:
            raise DRFValidationError("里程碑不能跨天")

        item.plan_start = start
        item.plan_finish = end
        save_item(item, user)
        # 只回最近一次写入的字段，让前端能更新它的 expected_updated_at
        item.refresh_from_db(fields=["updated_at"])
        return item


def _parse_expected(raw):
    """把前端传来的 ``expected_updated_at`` 解析成 aware datetime（截到秒）。"""
    if not raw:
        return None
    dt = dateparse.parse_datetime(str(raw))
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt.replace(microsecond=0)


# ==================== 协作层：评论 / RACI / 依赖 / 标签 ====================
# 这一组的规则同样只放服务层，理由同文件头：
# 前端可以绕过（改 URL、直接 curl），而"谁能改谁"与"什么状态合法"是业务规则。
#
# 与状态机那两组不同的是：这里的规则大多是**结构性**的
# （评论不能是空的、RACI 必须恰好一个 A、依赖不能成环），
# 而结构性规则一旦被绕过，后果是"页面上看起来对、库里是错的"。

# RACI 四个角色的展示顺序（R → A → C → I）。
# 为什么 A 排在 R 后面：界面上"责任人"是这一组的主角，
# 而 A 只有一条 —— 把它放在最后一位会让"这一栏只有一个名字"这件事更显眼。
RACI_ROLE_ORDER = (RaciRole.R.value, RaciRole.A.value,
                   RaciRole.C.value, RaciRole.I.value)

# 优先级的排序权重（urgent 排最前，none 排最后）。
# 为什么 none 在最后而不是最前："无优先级"是一条**没有信息**的默认值，
# 把它排在最前会让"我的任务"首页永远是未排序的那批 —— 而那正是用户不想看的。
PRIORITY_RANK = {
    Priority.URGENT.value: 0,
    Priority.HIGH.value: 1,
    Priority.MEDIUM.value: 2,
    Priority.LOW.value: 3,
    Priority.NONE.value: 4,
}


def _user_sort_name(user):
    """人的排序名（有全名用全名，否则用户名）。"""
    if user is None:
        return ""
    return (user.get_full_name() or user.get_username() or "")


def comment_rows(item):
    """某工作项的评论（**严格按 created_at 升序**）。

    为什么严格升序、而不是"新的在前"：讨论是**线性**的，
    "谁先说的、谁回的"要靠顺序才能读出来。倒序会让追问变成考古。
    """
    return list(PmComment.objects.filter(item=item)
                .select_related("author")
                .order_by("created_at", "id"))


def raci_rows(item):
    """某工作项的 RACI 记录（按角色顺序 R→A→C→I，同角色按人名）。

    为什么排序规则放在服务层而不是 Meta.ordering：
    ``Meta.ordering`` 只能按列排序，而角色顺序是 R→A→C→I（不是字典序），
    同角色还要按"人名"排（不是 user_id）—— 这两条都得在 Python 里排。
    """
    rows = list(PmRaci.objects.filter(item=item).select_related("user"))
    rows.sort(key=lambda r: (RACI_ROLE_ORDER.index(r.role)
                             if r.role in RACI_ROLE_ORDER else len(RACI_ROLE_ORDER),
                             _user_sort_name(r.user)))
    return rows


def raci_groups(item):
    """按角色分组，供 ``GET /raci/`` 返回 ``{r: [...], a: [...], c: [...], i: [...]}``。

    为什么响应里 ``a`` 恒为长度 0 或 1：前端在"责任人"那一栏画一个名字，
    多于一个就说明数据坏了（而界面不会告诉你）—— 所以这个形状本身就是一道校验。
    """
    groups = {role: [] for role in RACI_ROLE_ORDER}
    for row in raci_rows(item):
        groups.setdefault(row.role, []).append(row)
    return groups


def label_rows():
    """全部标签（按 name）。

    ⚠ **全局**列表，不按项目过滤：标签是跨项目共用的词汇表
    （理由见 ``pm/models.py::PmLabel``）。
    """
    return list(PmLabel.objects.all().order_by("name"))


def dependency_rows(item):
    """某工作项的依赖：**出向 + 入向**合并，每条带 ``direction``。

    · ``direction="out"`` —— 这条工作项是**前置**（我完成后它才能开始）；
    · ``direction="in"``  —— 这条工作项是**后置**（它完成后我才能开始）。

    为什么两个方向都要返回：详情页上"依赖"这一栏要同时显示
    "被我依赖的"和"依赖我的"，缺一边用户就会漏掉约束。
    """
    out = list(PmDependency.objects.filter(from_item=item)
               .select_related("from_item", "to_item"))
    inc = list(PmDependency.objects.filter(to_item=item)
               .select_related("from_item", "to_item"))
    return out + inc


def dependency_violation(dep):
    """这条依赖的日期约束当前**是否被违反**（返回中文说明或 ``None``）。

    规则（``docs/pm_p0_spec.md`` §2.5）::

        FS: to.plan_start  >= from.plan_finish
        SS: to.plan_start  >= from.plan_start
        FF: to.plan_finish >= from.plan_finish

    ⚠ **只提示，不自动改期**。PM 的日期是**意图**（见 ``pm/models.py`` 模块头
    「与 MES 的关系：只读，绝不回写」）。自动推日期的后果是
    "我拖了一下甘特，另一条任务被系统偷偷挪了"—— 这正是本项目反复要避免的
    **静默改数据**。要推就让人显式点"按依赖推演"，那是 P1 的事。

    缺日期时返回 ``None``（不报违规）：没有日期就无从比较，
    报一条"违反"是**假事实**，而假事实比不报更贵。
    """
    f, t = dep.from_item, dep.to_item
    if dep.dep_type == DependencyType.FS.value:
        if not (f.plan_finish and t.plan_start):
            return None
        if t.plan_start < f.plan_finish:
            return (f"开始日期（{t.plan_start}）早于前置完成日期"
                    f"（{f.plan_finish}）")
    elif dep.dep_type == DependencyType.SS.value:
        if not (f.plan_start and t.plan_start):
            return None
        if t.plan_start < f.plan_start:
            return (f"开始日期（{t.plan_start}）早于前置开始日期"
                    f"（{f.plan_start}）")
    else:  # FF
        if not (f.plan_finish and t.plan_finish):
            return None
        if t.plan_finish < f.plan_finish:
            return (f"完成日期（{t.plan_finish}）早于前置完成日期"
                    f"（{f.plan_finish}）")
    return None


# ---------- 评论规则 C1–C3 ----------
def require_item_scope(user, item):
    """这条工作项在不在你能碰的范围里（不在 → **404**）。

    为什么协作接口是 404 而不是 403：本模块的**项目详情**对非成员回 403
    （理由见 ``require_project_view``："项目 id 是从列表页点进来的"），
    但协作资源是按**工作项 id / 评论 id / 依赖 id**定位的 ——
    探测者手里只有一个数字，回 403 等于告诉他"这条 id 对应的东西存在，
    只是你不该看"。回 404 则与"不存在"无法区分，不泄露任何信息。

    ⚠ 这与"评论作者才能改"（403）是两件事：
    403 = "你知道它存在，但你没这个权限"；404 = "对你来说它不存在"。
    """
    from django.http import Http404

    if member_role(user, item.project) is None:
        raise Http404("工作项不存在")


def require_item_contribute(user, item):
    """改这条工作项的**协作信息**（评论 / RACI / 依赖）的权限。

    为什么不用 ``require_item_write``：那条规则管的是"改这条任务本身"
    （标题 / 日期 / 进度），而且 member 只能改**自己负责的**的任务。
    协作信息是另一回事 —— 讨论一条别人负责的任务正是协作本身；
    用 ``require_item_write`` 会让"评论"功能只在别人把任务派给我之后才可用，
    而讨论恰恰发生在**决策之前**（那时任务还没派给我）。

    为什么 viewer 不行：viewer 是"只读"，连评论都不该发 ——
    否则"只读"这两个字就不成立了。
    """
    from django.core.exceptions import PermissionDenied

    role = member_role(user, item.project)
    if role is None:
        # 与 require_item_scope 保持同一口径：不在范围内 = 不存在
        require_item_scope(user, item)
    if role == MemberRole.VIEWER.value:
        raise PermissionDenied("你在这个项目里是只读角色，不能修改")


def require_label_write(user):
    """能维护**全局**标签的权限。

    标签是**全局**的（跨项目共用，见 ``pm/models.py::PmLabel``），
    所以权限不能挂在某个项目上。判据是"在至少一个项目里是可写的成员"：

    · 什么都不是的人建标签 = 往全局词汇表里塞垃圾；
    · 只读角色建标签 = "只读"这两个字就不成立了；
    · 删除标签的影响是**全局**的（会从所有项目的工作项上摘掉），
      所以门槛与新建一致 —— 不因为"删得更狠"就抬高，
      否则会出现"能建不能删"的别扭状态（标签建错了却清不掉）。
    """
    from django.core.exceptions import PermissionDenied

    for project in visible_projects(user):
        if member_role(user, project) in (MemberRole.OWNER.value,
                                          MemberRole.MEMBER.value):
            return
    raise PermissionDenied("你还没有可写的项目，不能维护标签")


def create_comment(item, body, user):
    """发评论（C1 空正文 → 400；C3 超长 → 400）。

    C1/C3 的判据放在**模型层** ``clean()``（正文为空、正文超长），
    这里只负责把它翻成 DRF 的 400 —— 理由见 ``pm/models.py::PmComment``：
    admin / shell / seed 脚本都不经过序列化器，把不变式钉在 ``save()`` 上
    才能保证"任何入口都绕不过"。
    """
    comment = PmComment(item=item, author=user, body=body or "")
    try:
        comment.save()
    except Exception as exc:            # noqa: BLE001 —— 只翻 ValidationError
        from django.core.exceptions import ValidationError as DjangoVE

        if isinstance(exc, DjangoVE):
            raise _as_drf_error(exc)
        raise
    return comment


def save_comment(comment):
    """保存评论：把模型层的 ``ValidationError`` 翻成 DRF 的 400。

    为什么必须翻：``django.core.exceptions.ValidationError`` 不在
    ``common/api.py::exception_handler`` 的分支里，它会被当成"未处理异常"
    → **500 + "服务器内部错误"**。而用户真正需要看到的是那句中文原因。
    """
    try:
        comment.save()
    except Exception as exc:            # noqa: BLE001 —— 只翻 ValidationError
        from django.core.exceptions import ValidationError as DjangoVE

        if isinstance(exc, DjangoVE):
            raise _as_drf_error(exc)
        raise
    return comment


def require_comment_write(user, comment):
    """改/删评论的权限：**只有作者本人**（C2）。

    为什么作者离职后评论也删不了：内容不是审计对象，但"谁写的"是。
    删评论是**作者撤回自己说的话**，不是管理员清理现场。
    """
    from django.core.exceptions import PermissionDenied

    if comment.author_id != getattr(user, "pk", None):
        raise PermissionDenied("只有评论作者才能修改或删除这条评论")


# ---------- RACI 规则 R1–R3 ----------
def set_raci(item, entries, user):
    """**整体覆盖**该工作项的 RACI（先校验整组，通过后一次性替换）。

    为什么是"整体覆盖"而不是"加一条/删一条"：规则 R2 要求
    "只要有人填了，就必须恰好有一个 A"，而**半套 RACI**（有 R 没 A）
    在增量语义的中间态是非法的 —— 每次操作都可能被规则拒绝，界面做不出来。
    整体覆盖天然满足 R2（一次提交的就是最终状态）。

    校验顺序（有讲究，错误文案要能指对人）：
    1. R1 角色合法 → 先判单条，否则下面几条的文案会指错地方；
    2. 成员存在、且是**本项目**的成员（跨项目成员不能分工）；
    3. R3 同一用户只能有一个角色；
    4. R2 恰好一个 A（0 个 / 2 个的文案不一样，必须分开写）。
    """
    normalized = []
    seen_users = {}
    for entry in entries or []:
        role = (entry.get("role") or "").strip()
        # R1 角色合法
        if role not in RACI_ROLE_ORDER:
            raise DRFValidationError(
                "角色只能是 r（执行人）、a（责任人）、c（咨询）、i（知会）")
        raw_user = entry.get("user")
        try:
            user_id = int(raw_user)
        except (TypeError, ValueError):
            raise DRFValidationError("成员 id 必须是数字")
        member = _raci_member(user_id, item)
        # R3 同一用户只能有一个角色
        if user_id in seen_users:
            raise DRFValidationError(
                f"{_user_sort_name(member)} 在这条工作项里只能有一个角色"
                "（不能既是执行人又是咨询人）")
        seen_users[user_id] = role
        normalized.append((member, role))

    # R2 恰好一个 A（**当存在任意记录时**）
    # 全空允许：RACI 全空 = "这条任务还没分工"，
    # 强制会让"先建任务、后分工"这个常态流程做不下去。
    if normalized:
        a_count = sum(1 for _, role in normalized if role == RaciRole.A.value)
        if a_count == 0:
            raise DRFValidationError("这条任务还没有指定责任人（只能有 1 个 A）")
        if a_count > 1:
            raise DRFValidationError("一条工作项只能有 1 个责任人")

    with transaction.atomic():
        item.raci.all().delete()
        for member, role in normalized:
            item.raci.create(user=member, role=role)
    return raci_groups(item)


def _raci_member(user_id, item):
    """取这条工作项所属项目里的成员；取不到 → 400。

    为什么必须是**本项目**的成员：把责任分给一个看不到这条任务的人，
    等于"没人负责但看起来有负责人"—— 而这正是 RACI 要防的那种假象。
    """
    from django.contrib.auth import get_user_model

    member = get_user_model().objects.filter(pk=user_id).first()
    if member is None:
        raise DRFValidationError("成员不存在")
    if member_role(member, item.project) is None:
        raise DRFValidationError(f"{_user_sort_name(member)} 不是本项目的成员")
    return member


# ---------- 依赖规则 D1–D4 ----------
def add_dependency(from_item, to_item_id, dep_type, user=None):
    """加一条依赖（D1 不自依赖 / D2 不跨项目 / D3 不成环 / D4 不重复）。

    错误文案与 ``docs/pm_p0_spec.md`` §2.4 逐字一致 —— 前端要按它做提示。
    """
    # D1 不自依赖
    try:
        to_id = int(to_item_id)
    except (TypeError, ValueError):
        raise DRFValidationError("后置工作项 id 必须是数字")
    if to_id == from_item.pk:
        raise DRFValidationError("不能依赖自己")

    to_item = PmWorkItem.objects.filter(pk=to_id).first()
    if to_item is None:
        raise DRFValidationError("后置工作项不存在")

    # D2 不跨项目
    if to_item.project_id != from_item.project_id:
        raise DRFValidationError("依赖只能在同一个项目内")

    # 依赖类型合法
    dep_type = (dep_type or DependencyType.FS.value).strip()
    if dep_type not in DependencyType.values:
        raise DRFValidationError(
            "依赖类型只能是 fs（完成-开始）、ss（开始-开始）、ff（完成-完成）")

    # D4 重复（同类型重复依赖没有意义）
    if PmDependency.objects.filter(from_item=from_item, to_item=to_item,
                                   dep_type=dep_type).exists():
        raise DRFValidationError("这条依赖已经存在")

    # D3 不成环
    if _would_create_cycle(from_item, to_item):
        raise DRFValidationError("这条依赖会形成循环")

    dep = PmDependency(from_item=from_item, to_item=to_item,
                       dep_type=dep_type)
    dep.save()
    return dep


def _would_create_cycle(from_item, to_item):
    """加边 ``from → to`` 之后图里会不会有环（DFS + 三色标记）。

    判据（``docs/pm_p0_spec.md`` §2.4）：**新图里 ``to`` 能不能走回 ``from``**。
    等价于"旧图里 ``from`` 能不能走到 ``to``"（多走一步新边即回到 from），
    所以这里先把新边加上再跑 DFS。

    三色标记（白=没访问过，灰=在当前递归栈上，黑=访问完成）：
    遇到**灰色**节点 = 回到了还在栈上的祖先 = 有环。

    为什么必须做：环会让"甘特按依赖自动推日期"变成死循环，
    而且**不会报错** —— 表现是页面卡住或日期算出天文数字。
    这是最典型的"静默失败"。

    为什么只在**本项目**内找环：跨项目依赖被 D2 直接拒绝，
    所以环只可能在项目内部形成。
    """
    graph = {}
    rows = (PmDependency.objects
            .filter(from_item__project_id=from_item.project_id)
            .values_list("from_item_id", "to_item_id"))
    for f, t in rows:
        graph.setdefault(f, []).append(t)
    # 把"待加的这一条"也算进去 —— 判据是**加完之后**有没有环
    graph.setdefault(from_item.pk, []).append(to_item.pk)

    WHITE, GRAY, BLACK = 0, 1, 2
    color = {}
    # 显式栈（不递归）：依赖链可能很长，递归会撞上 Python 的栈上限，
    # 而撞栈的表现是 500 而不是"这条依赖会形成循环"。
    stack = [(from_item.pk, iter(graph.get(from_item.pk, ())))]
    color[from_item.pk] = GRAY
    while stack:
        node, it = stack[-1]
        for nxt in it:
            c = color.get(nxt, WHITE)
            if c == GRAY:
                return True
            if c == WHITE:
                color[nxt] = GRAY
                stack.append((nxt, iter(graph.get(nxt, ()))))
                break
        else:
            color[node] = BLACK
            stack.pop()
    return False


def delete_dependency(dep, user=None):
    """删依赖（连带删掉这条边的方向关系）。

    为什么删依赖不需要"有环检查"：删除只会**减少**边，不可能造出环。
    """
    dep.delete()


# ---------- 标签 ----------
def create_label(name, color, user=None):
    """建标签（name 唯一 + 颜色白名单）。

    颜色白名单在**模型层** ``clean()``（理由见 ``pm/models.py::PmLabel``）；
    名称唯一是数据库约束 —— 这里的检查只是为了把"重复"翻译成 400 而不是 409。
    """
    name = (name or "").strip()
    if not name:
        raise DRFValidationError("标签名不能为空")
    color = (color or "blue").strip() or "blue"
    if PmLabel.objects.filter(name=name).exists():
        raise DRFValidationError(f"标签「{name}」已经存在")
    label = PmLabel(name=name, color=color)
    try:
        label.save()
    except Exception as exc:            # noqa: BLE001
        from django.core.exceptions import ValidationError as DjangoVE

        if isinstance(exc, DjangoVE):
            raise _as_drf_error(exc)
        raise
    return label


def delete_label(label):
    """删标签（工作项上的该标签一并清掉 —— M2M 的默认行为）。

    这是对的：标签是**分类**，不是业务数据。
    """
    label.delete()

