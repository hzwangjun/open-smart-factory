"""搬运任务服务层（MHS）—— 状态机 + WMS/RCS 派发（2026-11-18）。

## 状态机（唯一合法路径）

    draft ──release──> released ──dispatch──> assigned ──start──> moving
                                              └────arrive────> arrived ──confirm──> confirmed
    任意非终态 ──cancel──> cancelled
    派发失败 ──> failed（可重试回 released）

**不提供"直接跳到 confirmed"的入口**：arrived 与 confirmed 分开是刻意的
（人到了但没签字就结案，账实会差）。这是本模块最容易被"图省事"绕开的一条。

## 派发链路（用户 2026-11-18 明确的层级，不可越级）

    MOM（本服务） →  WMS（当前 = 内置 wms app；将来多套按 wms_system_code 分流）
                  →  WCS/RCS（由 WMS 下发，MOM 不直接调）

自动执行时，本服务调 `rcs_client.submit_task()`。现在是**模拟客户端**
（appKey/appSecret 未购买），接口结构与真实一致，将来只换 transport。
"""

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from common.models import next_no
from mds.models import (ConfirmMode, ExecutorType, MaterialMoveTask,
                        MaterialMoveTaskLine, MoveStatus)
from mds.services import MoveRouteError, resolve_move_target

#: 允许被取消的状态（终态不可取消）
CANCELLABLE = {MoveStatus.DRAFT, MoveStatus.RELEASED, MoveStatus.ASSIGNED,
               MoveStatus.MOVING, MoveStatus.ARRIVED}


class MoveTaskError(ValueError):
    """状态机拒绝：非法流转或缺少前置条件。"""


# ==================== 创建 ====================

@transaction.atomic
def create_move_task(*, direction, from_location, executor_type, lines,
                     material_code=None, to_location=None,
                     from_ref_type="", from_ref_no="", carrier_code="",
                     promised_at=None, actor=""):
    """建搬运任务（草稿）。

    :param lines: [{material_code, batch_no, qty, unit, label_no}, ...]
                  至少一行；多行 = 一托盘多料。
    :param material_code: 决定目的仓库的物料（多料混装时取主料；
                          单料任务可省略，默认取第一行）
    """
    if not lines:
        raise MoveTaskError("搬运任务至少要一行物料")
    move_mat = (material_code or lines[0].get("material_code") or "").strip()
    # 路由：物料 → 默认仓库 → 该仓归属的 WMS
    # 未配置就报错（料搬错仓是现场事故，不能猜）
    try:
        wh, wms_code = resolve_move_target(move_mat)
    except MoveRouteError as e:
        raise MoveTaskError(str(e)) from e

    task = MaterialMoveTask.objects.create(
        task_no=next_no("MOVE"),
        direction=direction,
        executor_type=executor_type,
        status=MoveStatus.DRAFT,
        from_location=from_location,
        to_location=to_location,
        to_warehouse_code=wh.code,
        carrier_code=carrier_code or "",
        wms_system_code=wms_code,
        from_ref_type=from_ref_type,
        from_ref_no=from_ref_no,
        promised_at=promised_at,
        remark="",
        created_by=_user(actor),
    )
    for i, row in enumerate(lines, 1):
        MaterialMoveTaskLine.objects.create(
            task=task, seq=i,
            material_code=(row.get("material_code") or "").strip(),
            material_name=row.get("material_name", ""),
            batch_no=(row.get("batch_no") or "").strip(),
            qty=Decimal(str(row.get("qty") or 0)),
            unit=row.get("unit", ""),
            label_no=row.get("label_no", ""),
        )
    return task


# ==================== 状态流转 ====================

def _need(task, allowed, action):
    if task.status not in allowed:
        raise MoveTaskError(
            f"任务 {task.task_no} 当前状态为「{task.get_status_display()}」，"
            f"不能{action}。允许的状态：{', '.join(sorted(allowed))}")


@transaction.atomic
def release_task(task):
    """草稿 → 已释放（进入待派单队列）。"""
    _need(task, {MoveStatus.DRAFT}, "释放")
    task.status = MoveStatus.RELEASED
    task.save(update_fields=["status", "updated_at"])
    return task


@transaction.atomic
def dispatch_task(task, actor=""):
    """已释放 → 已派单。

    人工执行：直接置 assigned，等扫码确认。
    自动执行：调 RCS（当前模拟）；失败置 failed 并保留原因，可重试。
    """
    _need(task, {MoveStatus.RELEASED, MoveStatus.FAILED}, "派单")
    task.dispatched_at = timezone.now()
    if task.is_auto:
        from mds.rcs_client import submit_task, RcsError
        try:
            res = submit_task(task)
        except RcsError as e:
            task.status = MoveStatus.FAILED
            task.remark = f"派发失败：{e}"[:256]
            task.save(update_fields=["status", "remark", "dispatched_at", "updated_at"])
            return task
        task.robot_task_code = res.get("robotTaskCode", "")
        task.wcs_system_code = res.get("wcsSystemCode", "")
    task.status = MoveStatus.ASSIGNED
    task.save(update_fields=["status", "robot_task_code", "wcs_system_code",
                             "dispatched_at", "updated_at"])
    return task


@transaction.atomic
def start_task(task):
    """已派单 → 搬运中（设备/人已取货）。"""
    _need(task, {MoveStatus.ASSIGNED}, "开始搬运")
    task.status = MoveStatus.MOVING
    task.save(update_fields=["status", "updated_at"])
    return task


@transaction.atomic
def arrive_task(task, *, actual_warehouse_code=""):
    """搬运中 → 已送达。

    `actual_warehouse_code` 由 WMS 回执带出。与 `to_warehouse_code` 不一致时
    **不报错但记下来** —— WMS 有权因满仓/停用改道（文档 §8.5 B2），
    硬拦会把正常的改道当成故障。
    """
    _need(task, {MoveStatus.MOVING, MoveStatus.ASSIGNED}, "登记送达")
    task.status = MoveStatus.ARRIVED
    task.arrived_at = timezone.now()
    fields = ["status", "arrived_at", "updated_at"]
    if actual_warehouse_code:
        task.actual_warehouse_code = actual_warehouse_code
        fields.append("actual_warehouse_code")
    task.save(update_fields=fields)
    return task


@transaction.atomic
def confirm_task(task, *, mode=ConfirmMode.PDA_SCAN, by="", actual_warehouse_code=""):
    """已送达 → 已确认（目的方收货，账才算清）。

    纸质补录（`paper_fallback`）只用于系统崩溃期间保生产。
    它和控制台刷数据长得一样，所以必须落在 `confirm_mode` 上，
    指标统计时能单列出来 —— 否则应急通道会变成日常偷懒的路。
    """
    _need(task, {MoveStatus.ARRIVED}, "确认收货")
    now = timezone.now()
    task.status = MoveStatus.CONFIRMED
    task.confirmed_at = now
    task.confirm_mode = mode
    task.confirm_by = by or ""
    fields = ["status", "confirmed_at", "confirm_mode", "confirm_by", "updated_at"]
    if actual_warehouse_code:
        task.actual_warehouse_code = actual_warehouse_code
        fields.append("actual_warehouse_code")
    task.save(update_fields=fields)
    return task


@transaction.atomic
def cancel_task(task, reason=""):
    """任意非终态 → 已取消。"""
    _need(task, CANCELLABLE, "取消")
    task.status = MoveStatus.CANCELLED
    task.remark = (f"{task.remark} " if task.remark else "") + f"取消：{reason}"[:200]
    task.save(update_fields=["status", "remark", "updated_at"])
    return task


# ==================== 指标口径 ====================

def task_metrics(task):
    """单任务的三个考核量（用户 2026-11-18：时长/准时率/效率纳入考核）。

    为什么在服务层算而不是看板算：同一条任务被两个看板各算一次，
    迟早出现两个数（C-004：结论只算一遍）。
    """
    if not task.dispatched_at or not task.arrived_at:
        return {"duration_min": None, "on_time": None}
    dur = (task.arrived_at - task.dispatched_at).total_seconds() / 60.0
    on_time = None
    if task.promised_at:
        on_time = task.arrived_at <= task.promised_at
    return {"duration_min": round(dur, 1), "on_time": on_time}


def _user(actor):
    if not actor:
        return None
    from django.contrib.auth.models import User
    return User.objects.filter(username=actor).first()
