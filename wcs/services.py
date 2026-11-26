"""WCS 服务层：设备查询 + 任务事件上报。

**依赖方向：wcs → wms，单向。** 这里可以 import `wms.services`（完成任务的
写库逻辑只有一份，不能复制），但 `wms` 那边不许反过来认识本模块的任何东西。
"""

from django.db import transaction

from wcs.models import EquipmentStatus, WcsEquipment


# 每个设备状态**显式列出**它能不能接派工任务，以及不能时给用户的下一步。
#
# 为什么写成表而不是 if 链：`fault` 就是这样漏掉的 —— 想到一个加一个，
# 而漏掉的那个不报错，只是"任务派给一台修不了的设备，卡在已分配"。
# 表写完还有一个好处：**新增状态时会立刻面对"它能不能接任务"这个问题**，
# 而不是默认落到"能"。
DISPATCH_BLOCKED = {
    EquipmentStatus.ESTOP: "急停中，需人工复位后再派工",
    EquipmentStatus.FAULT: "故障中，需维修后再派工",
    EquipmentStatus.MANUAL: "当前为手动模式，请切回自动后再派工",
}

# 明确**允许**派工的状态。写出来是为了让"未列出的状态"能被判为未知并拒绝
# （fail closed）：将来加一个新状态却忘了想"能不能接任务"，会红，而不是默认放行。
DISPATCH_ALLOWED = {
    EquipmentStatus.ONLINE: "",
    # offline **不拦**：它只表示"心跳没上来"（网络抖动、正在重启），
    # 设备物理上可能完好；拦了会导致"网线抖一下今天就派不出工"。
    # 它与 estop/fault/manual 性质不同 —— 那三个是"设备或模式上不能执行自动调度"，
    # offline 只是"我们还不知道它现在怎么样"。派下去等它恢复，比堵住调度更合理。
    EquipmentStatus.OFFLINE: "",
}


def get_active_equipment(code):
    """按设备编号取一台**能接派工**的设备，取不到就抛（消息可直接给用户看）。

    三条判据，都对应一种"不报错但会出事"的情形：
      · 设备不存在 / 已停用 → 任务永远没人执行，状态却显示"已派工"
      · 状态不允许（急停/故障/手动）→ 设备不会响应自动调度，同样卡在中间态
      · 未知状态 → **拒绝**（fail closed），不默认放行
    """
    code = (code or "").strip()
    if not code:
        raise ValueError("设备编号不能为空")
    eq = WcsEquipment.objects.filter(code=code).first()
    if eq is None:
        raise ValueError(f"设备 {code} 不存在")
    if not eq.is_active:
        raise ValueError(f"设备 {code} 已停用，不能接任务")

    reason = DISPATCH_BLOCKED.get(eq.status)
    if reason:
        raise ValueError(f"设备 {code} {reason}")
    if eq.status not in DISPATCH_ALLOWED:
        # 走到这里说明有人加了新状态却没想"能不能接任务" —— 拒绝，不默认放行。
        raise ValueError(
            f"设备 {code} 的状态「{eq.get_status_display()}」尚未定义能否派工，"
            f"暂不允许派工")
    return eq


def report_task_event(task, event, fault_code="", operator="", new_location=None):
    """WCS 上报任务事件。**这是设备层唯一的写入口。**

    :param event: ``accept`` / ``done`` / ``failed``
    :param new_location: **只用于拒绝**。WCS 不许改货位 —— 传了就报错。
                         参数留着是为了给出明确报错，而不是让调用方以为"传了会生效"。

    三种事件的语义：
      * ``accept`` —— 设备接单：assigned → running，记开始时间
      * ``done``   —— 设备报告完成：调 WMS 的完成逻辑（写库存 + 流水 + 回写单据）
      * ``failed`` —— 设备报故障：置 failed + 故障码。**货位一个字都不改。**

    为什么 `done` 要回调 WMS 而不是自己写库存：写库存只有一份实现
    （`wms.services.complete_*`），复制到 WCS 就变成两份，而两份之间的分叉
    不会报错 —— 只会出现"库存动了、流水没记"。
    """
    from wms.models import TaskStatus, TaskType, WarehouseTask
    from wms.services import (complete_move_task, complete_outbound_task,
                              complete_warehouse_task, fail_warehouse_task)

    # **一律按 pk 重新取一次**，不用调用方传来的对象快照。
    #
    # 为什么：事件来自设备，设备手里那个对象可能已经过期（WMS 刚改过状态/改派过）。
    # 用快照判断状态，会出现"设备以为还在 running，实际已经被改了"——
    # 而判断错了不会报错，只会让事件作用在错误的前提上（例如重复完成、库存加两次）。
    # 真正的并发保护在下面的 complete_*/fail_* 里（select_for_update）。
    task = WarehouseTask.objects.get(
        pk=getattr(task, "pk", task))

    if event == "failed":
        # ⚠ **WCS 越界的唯一入口就在这里**：只要允许它改 to_location，
        # 就等于把"任务分配"的策略权偷偷交给了设备层 —— 而它不知道哪些货位有空、
        # 哪些批次不许混放、哪些货位属于别的巷道。它换的位置 WMS 只能无条件接受。
        if new_location is not None:
            raise ValueError(
                "WCS 不得修改目标货位，请由 WMS 重派"
                f"（任务 {task.task_no}）")
        return fail_warehouse_task(task, reason="设备上报故障",
                                   fault_code=fault_code, actor=operator)

    if event == "accept":
        if task.status != TaskStatus.ASSIGNED:
            raise ValueError(
                f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                f"只有已派工的任务可以被设备接单")
        task.executor = task.executor or f"wcs:{operator or 'unknown'}"
        task.move_to(TaskStatus.RUNNING, operator, save=False)
        task.save(update_fields=["status", "executor", "started_at", "updated_at"])
        return task

    if event == "done":
        if task.source_type == "production_request" and task.status == TaskStatus.DONE:
            return task
        if task.status not in (TaskStatus.ASSIGNED, TaskStatus.RUNNING):
            raise ValueError(
                f"任务 {task.task_no} 当前「{task.get_status_display()}」，"
                f"不能报完成（需先派工/接单）")
        # 按任务类型走对应的完成逻辑：写库存/流水/回写单据都在 wms 那一份实现里
        if task.task_type == TaskType.PUTAWAY:
            return complete_warehouse_task(task, executor=task.executor,
                                           actor=operator)
        if task.task_type == TaskType.PICK:
            return complete_outbound_task(task, executor=task.executor,
                                          actor=operator)
        if task.task_type == TaskType.MOVE:
            return complete_move_task(task, executor=task.executor,
                                      actor=operator)
        raise ValueError(
            f"任务 {task.task_no} 的类型 {task.task_type} 还没有完成逻辑")

    raise ValueError(f"不认识的任务事件 {event!r}（只支持 accept/done/failed）")


# ==================== 设备报警 ====================
def report_alarm(equipment_code, alarm_code, message, level="warning",
                 occurred_at=None, actor=""):
    """设备/网关上报报警（与心跳同一风格：按设备编号定位，不传内部 id）。

    **upsert 规则**（为什么不是"报一次建一条"）：
    网关周期性上报同一条报警（每分钟一次）。每次都建新行会让列表被同一件事刷满，
    而"这件事从什么时候开始的"反而看不出来。所以：
      · 该设备 + 该 alarm_code 存在**未清除**的报警 → 更新它的等级/内容/时间；
      · 否则新建（包括"已清除后再报"= 新一次故障，必须能和上一次分开）。
    """
    from common.models import next_no
    from django.utils import timezone

    from wcs.models import (AlarmLevel, AlarmStatus, EquipmentAlarm,
                            WcsEquipment)

    if level not in AlarmLevel.values:
        raise ValueError(
            f"报警等级只能是 {list(AlarmLevel.values)}，收到的是 {level}")
    equipment = WcsEquipment.objects.filter(code=equipment_code).first()
    if equipment is None:
        raise ValueError(
            f"设备 {equipment_code} 不在台账里。请先在「设备」里登记该设备，"
            f"否则报警无处归属")

    with transaction.atomic():
        alarm = (EquipmentAlarm.objects.select_for_update()
                 .filter(equipment=equipment, alarm_code=alarm_code)
                 .exclude(status=AlarmStatus.CLEARED)
                 .order_by("-id").first())
        if alarm is None:
            alarm = EquipmentAlarm(
                alarm_no=next_no("AL"), equipment=equipment,
                alarm_code=alarm_code, level=level, message=message,
                occurred_at=occurred_at or timezone.now(),
                created_by=_user(actor))
            alarm.save()
        else:
            alarm.level = level
            alarm.message = message
            alarm.updated_by = _user(actor)
            if occurred_at:
                alarm.occurred_at = occurred_at
            alarm.save(update_fields=["level", "message", "occurred_at",
                                      "updated_by", "updated_at"])
    return alarm


def ack_alarm(alarm, by=""):
    alarm.ack(by=by)
    alarm.save()
    return alarm


def clear_alarm(alarm, by=""):
    alarm.clear(by=by)
    alarm.save()
    return alarm


def _user(username):
    from django.contrib.auth.models import User

    if not username:
        return None
    return User.objects.filter(username=username).first()


# ==================== 任务下发到设备（2026-11-12） ====================

#: 下发用的物模型属性。
#:
#: 用 `wcs_task` 而不是 `task_no`：task_no 是设备自己报的"我在干哪张"，
#: wcs_task 是我们写进去的"派给你的是哪张"。合成一个点位会变成读写同一地址，
#: 设备刚写完状态、我们又把指令写进去，两边互相覆盖且不报错。
DISPATCH_IDENTIFIER = "wcs_task"


def push_task_to_device(task, equipment):
    """把已派工的任务推到设备（物理下发）。

    为什么单独一步、且**失败不回滚派工**：记账与下发是两件事。
    数据库里"已派给 CONV-01"是事实，设备有没有收到是另一回事。
    下发失败就回滚，会把"派了但设备没动"变成"根本没派" ——
    而现场的东西可能已经动了，这比留一条待核对的记录危险得多。

    返回的 status 直接透给前端，四种含义不能合并成"成功/失败"：
      confirmed  设备回执已确认（配了 ack 的 MQTT / Modbus 回读）
      accepted   已发布、未配回执 —— 执行结果必须人工看设备状态
      skipped    设备没接采集 / 没配控制 —— 这是"还没接"，不是错误
      failed / uncertain  下发报错或没拿到可靠回执，需要人处理

    幂等：request_id 用任务号派生。同一张任务重复派工只会命中上一条命令，
    不会再发一次 —— 重发一条可能已生效的指令是这类系统最典型的事故。
    """
    # 函数内 import：openplatform 侧反向引用了 wcs（status_bridge 反写台账），
    # 模块级互相 import 会成环。项目里已有同样做法（wcs/views.py 引 wms.services）。
    from openplatform.device_control import execute
    from openplatform.models import DeviceControlPolicy

    device = equipment.iot_devices.first()
    if device is None:
        return {"status": "skipped",
                "message": "设备未接入采集（南向没有对应设备），只完成了台账派工"}
    policy = DeviceControlPolicy.objects.filter(device=device,
                                                enabled=True).first()
    if policy is None:
        return {"status": "skipped",
                "message": "该设备尚未启用控制通道（开放平台 → 控制策略）"}
    if DISPATCH_IDENTIFIER not in (policy.identifiers or []):
        return {"status": "skipped",
                "message": f"控制策略未授权下发「{DISPATCH_IDENTIFIER}」属性"}
    if not device.is_active:
        return {"status": "skipped", "message": "南向设备已停用"}

    request_id = f"wcs-{task.task_no}"
    try:
        command = execute(device, None, {
            "request_id": request_id,
            "identifier": DISPATCH_IDENTIFIER,
            # 下发的是**任务序号**而不是任务号：Modbus 寄存器只有 16/32 位整型，
            # 写不进 "WT-20261112-0001" 这种字符串。单号记在 ref 里，
            # 现场拿到数字，系统能反查到单。
            "value": task.pk,
            "purpose": "wcs_dispatch",
            "ref": task.task_no,
        })
    except Exception as exc:                       # noqa: BLE001
        # execute 内部已经把网络/设备错误落成 failed/uncertain，能走到这里的
        # 基本是本地校验错误。仍然兜一层：派工不能因为下发崩掉。
        return {"status": "failed", "message": f"下发异常：{exc}"}
    return {"status": command.status,
            "message": (command.result or {}).get("message", ""),
            "request_id": command.request_id,
            "command_id": command.pk}
