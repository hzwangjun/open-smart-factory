# -*- coding: utf-8 -*-
"""IoT 采集 → 业务设备台账的状态反写（方案 A：只写可达性）

## 这个文件解决什么问题

系统里本来有两条互不相通的状态：

```
IoT 侧：Device.status / Device.last_seen_at / DataPoint（最新点位）
        ← openplatform/iot_worker 采集，四种协议实测可用
业务侧：WcsEquipment.status（仓库大屏、孪生、WCS 任务池读的是它）
        ← 原来**只能人工点**
```

两边早在 2026-10-21 就有关联字段（`Device.equipment` / `Device.machine`），
但**没有任何代码把采集结果写回去**（`grep equipment|Machine iot_service.py` = 0 处）。
本文件补的就是这一段，且只补这一段：不新建采集、不新建表、不新建驱动。

## 为什么只允许写 online / offline

用户 2026-10-24 拍板的方案 A：**只反写可达性**。

`EquipmentStatus` 五档里：
  · `online` / `offline` —— 是"连通性"，采集**有事实依据**（收到数据 / 收不到数据）
  · `fault` —— 是"设备坏了"，需要维修判断，采集分不清"坏了"和"断网了"
  · `manual` —— 是人把设备切到手动模式，采集不知道也不该猜
  · `estop` —— 急停是**人按的**（模型注释：人为动作，不是设备异常）

⇒ 只有前两档可被采集改写。后三档一律保留人工权限，
   采集最多更新 `last_seen_at`（它确实在报数），绝不动 `status`。

这条限制是**硬编码在 WRITABLE 里的**，不是靠调用方自觉。

## 与 wcs/heartbeat_state 的关系

`wcs/models.py` 原来有一条裁定：「心跳超时不自动改 status，因为无法追溯」。
本文件用 `status_source` 字段（manual / iot / timeout）把"谁改的"记下来了，
于是那条裁定的**理由**被满足、结论可以放开：

  · 采集收到数据 → ``online`` + ``source=iot``
  · 心跳超时回落 → ``offline`` + ``source=timeout``
  · 人工改动     → 任意     + ``source=manual``

`heartbeat_state()` 本身仍然只判断、不写库（保持原职责不变）。

## 为什么"离线回落"必须有独立的横扫

只在 `process_job` 里写 online 是不够的：**采集进程挂了、网络断了、数据源被人停用了，
都不会再有 `process_job` 调用**，设备就会永远停在 online。
所以 `sweep_stale_equipment()` 按 `last_seen_at` 超时把 online 打回 offline，
由 `iot_worker` 每 30 秒调用一次。

⚠ 只横扫**已经关联了 IoT 设备**的台账（`iot_devices__isnull=False`）：
  没有关联采集的业务设备，它的 online 是人工填的，横扫不能去动它。
"""

from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from wcs.models import EquipmentStatus, StatusSource, WcsEquipment

#: 多久没收到数据算"不可达"。120 秒与孪生运行接口的 stale 标记保持一致
#: （docs/iot-twin-integration.md：「超过 120 秒的数据在孪生运行接口中标记 stale」）。
DEFAULT_STALE_SECONDS = 120

#: **采集唯一有权写入的两档状态**。fault / manual / estop 不在里面 —— 这是硬约束。
WRITABLE = frozenset({EquipmentStatus.ONLINE, EquipmentStatus.OFFLINE})


def stale_seconds():
    """超时阈值。放 settings 里是为了现场调试时能临时调大，不必改代码。"""
    return int(getattr(settings, "IOT_EQUIPMENT_STALE_SECONDS", DEFAULT_STALE_SECONDS))


def _target_equipment(device):
    """取 IoT 设备关联的业务设备台账（可能没有）。

    用 `equipment_id` 显式查而不是 `device.equipment`：
    前者在没关联时零查询，后者会为了返回 None 也发一条 SQL。
    """
    if not device.equipment_id:
        return None
    return WcsEquipment.objects.filter(pk=device.equipment_id).first()


def publish_equipment_status(equipment):
    """状态变了就推一条 SSE，让大屏不必再等 30 秒轮询。

    这是"采集 → 反写 → 大屏"这条链的最后一跳：
    `iot_worker` 采集 → 本模块反写台账 → 推 `wcs.equipment` → 大屏 EventSource 收到。

    ⚠ 推送失败**绝不能**影响采集：采集是主链路，推送只是加速手段。
      所以这里两层 try —— 管道没装不报错，推的时候炸了也不报错。
      （对应契约见 common/sse.py 的 topic 白名单。）
    """
    try:
        from common.sse import publish
    except ImportError:
        return
    try:
        publish("wcs.equipment", "status", {
            "equipment_id": equipment.pk,
            "code": equipment.code,
            "status": equipment.status,
            "status_source": equipment.status_source,
            "status_changed_at": equipment.status_changed_at.isoformat(),
            "last_seen_at": (equipment.last_seen_at.isoformat()
                             if equipment.last_seen_at else None),
        })
    except Exception:
        pass


def bridge_reachability(device, reachable, now=None):
    """把一台 IoT 设备的可达性写到它关联的业务设备台账。

    参数
    ----
    device : openplatform.models.Device
    reachable : bool
        True = 本轮采集确实拿到了这台设备的数据（有事实依据）；
        False = 通信失败（**只有驱动层失败才该传 False**，
                权限/配置/校验失败不代表设备不可达，见 iot_service 的调用点）。
    now : 可注入时间，测试用。

    返回
    ----
    dict(handled, status_changed) —— 便于测试断言"到底动了没有"。
    """
    now = now or timezone.now()
    equipment = _target_equipment(device)
    if equipment is None:
        return {"handled": False, "status_changed": False}

    # ① 状态：只有 online/offline 这两档归采集管
    status_changed = False
    if equipment.status in WRITABLE:
        target = EquipmentStatus.ONLINE if reachable else EquipmentStatus.OFFLINE
        if equipment.status != target:
            equipment.status = target
            equipment.status_source = StatusSource.IOT
            status_changed = True

    # ② 心跳：收到数据就记时间。哪怕状态是 fault/manual/estop 也照记 ——
    #    它确实在报数，这是客观事实，不影响它坏了/被切手动这件事。
    if reachable:
        equipment.last_seen_at = now

    if not status_changed and not reachable:
        # 已经是 offline 又收不到数据：没有任何字段要改，不要白写一次库
        return {"handled": True, "status_changed": False}

    # ③ 必须走 save()：status_changed_at 在 save() 里自动刷新；
    #    而 status_source 显式放进 update_fields，声明"这次是采集写的"。
    #    （save() 的规则：状态变了却没声明来源 ⇒ 自动当人工）
    fields = ["last_seen_at", "updated_at"]
    if status_changed:
        fields += ["status", "status_source"]
    equipment.save(update_fields=fields)
    if status_changed:
        publish_equipment_status(equipment)
    return {"handled": True, "status_changed": status_changed}


def sweep_stale_equipment(now=None):
    """把"心跳超时"的在线设备回落成 offline（`source=timeout`）。

    只处理同时满足三个条件的台账：
      ① 状态是 online（offline 无需回落；fault/manual/estop 不归采集管）
      ② 关联了至少一个 IoT 设备（否则它的 online 是人工填的，不能动）
      ③ `last_seen_at` 为空或早于阈值

    返回本轮被改动的台数（给日志/测试看）。
    """
    now = now or timezone.now()
    deadline = now - timedelta(seconds=stale_seconds())
    stale = (WcsEquipment.objects
             .filter(iot_devices__isnull=False)
             .filter(status=EquipmentStatus.ONLINE)
             .filter(Q(last_seen_at__isnull=True) | Q(last_seen_at__lt=deadline))
             .distinct())

    changed = 0
    for equipment in stale:
        equipment.status = EquipmentStatus.OFFLINE
        equipment.status_source = StatusSource.TIMEOUT
        equipment.save(update_fields=["status", "status_source", "updated_at"])
        publish_equipment_status(equipment)
        changed += 1
    return changed
