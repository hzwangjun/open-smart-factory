"""数据质量位（2026-10-26，借鉴 Open 物模型方案 · 四件事的第 1、2 条）。

## 为什么必须有这一层

第三方 API / 轮询采集有一个致命特性：**超时后属性不会变成 null，而是保持上次的值**。
于是大屏上"一切正常"，实际上是几小时前的假数据 —— 这就是"孪生在演戏"。

所以每个值必须能回答三件事：**值是多少、什么时候采的、这个值可信吗**。
本模块只做第三件（前两件 DataPoint 已经有了：`value` 与 `collected_at`）。

## 为什么"读时派生"而不是"写时落库"

quality 是**时间的函数**（同一个点，10 秒前是 GOOD、现在就是 STALE）。
写时落库就得有定时任务去翻旧账，而且"库里写 GOOD、读的时候早过期了"这种不一致
永远追不完。派生一行算出来的成本可以忽略，且**永不过期**。

## 分级（借鉴 OPC UA 的 Good / Uncertain / Bad，四档）

| quality | 判据 | 3D 侧该怎么显示（见 docs/twin_data_quality.md） |
|---|---|---|
| `GOOD` | 在 TTL 内 | 正常渲染、动画驱动 |
| `STALE` | 超过 TTL 但来源没报错 | 降饱和/半透明 + "数据延迟 Ns" |
| `BAD` | 所属网关离线（或来源未配/停用） | 灰框 + 问号，**不显示数值** |
| `UNCERTAIN` | 从来没有采到过、或没有时间基准 | 数值前加 `~`，不参与判断 |

## TTL 口径（用户 2026-10-26 拍板）

**TTL = 3 × 采集周期**（10 秒轮询 → 30 秒判 stale）。
为什么是 3 倍而不是 1 倍：网络抖动、对端 GC、一次重试都会让单次采集晚几秒，
1 倍会把正常波动判成"过期"，大屏天天闪；3 倍能吸收一次失败＋一次重试。
没有采集源可参考时回落到 120 秒（与历史上 `node_state` 的硬编码一致）。
"""

import logging

from django.utils import timezone

logger = logging.getLogger(__name__)

GOOD = "GOOD"
STALE = "STALE"
BAD = "BAD"
UNCERTAIN = "UNCERTAIN"

#: TTL 倍数（用户口径 3 倍）
TTL_FACTOR = 3
#: 找不到采集周期时的兜底（秒）—— 与改造前 node_state 里的 120s 保持一致
DEFAULT_TTL_SEC = 120
#: TTL 上限：采集周期配得很大（比如 1 小时巡检）时，别让"过期"判得毫无意义
MAX_TTL_SEC = 30 * 60

#: "参数没传"的哨兵。用 None 当哨兵是不行的 ——
#: "这台设备从没采到过数据"本身就是 None，"没配采集源"也是 None，
#: 两者与"调用方没传"必须能区分开。
_UNSET = object()


def _interval_of(device):
    """这台设备的采集周期（秒）。取它自己**启用中**的采集源里最小的那个。

    为什么取最小：一台设备可能同时被两条源采（一条 5 秒、一条 60 秒），
    只要有一条在正常跑，数据就是新鲜的 —— 按大的算会误判过期。

    `min_interval`：列表接口用 Subquery annotate 好最快周期再传进来，
    否则每台设备都要多查一次 `IotSource`（12 台设备 = 12 条多余 SQL）。
    """
    fast = getattr(device, "min_interval", _UNSET)
    if fast is not _UNSET:
        return fast or None

    from openplatform.connection_models import IotSource

    intervals = [s.interval_seconds for s in IotSource.objects.filter(
        device=device, enabled=True) if s.interval_seconds]
    if not intervals:
        return None
    return min(intervals)


def ttl_sec(device):
    """这台设备的"多久没更新算过期"（秒）。"""
    interval = _interval_of(device)
    if not interval:
        return DEFAULT_TTL_SEC
    return min(max(interval * TTL_FACTOR, interval + 5), MAX_TTL_SEC)


def gateway_ttl_sec(gateway):
    """网关"心跳停多久算离线"（秒）。

    ## 为什么不能沿用 `ttl_sec(None)`

    改之前这里传的是 `None`，于是永远走兜底的 120 秒、再乘 2 = 240 秒宽限。
    这对 10 秒轮询的设备够用（3×10×2=60 < 240），但对**慢周期**设备就是误杀：
    一台 5 分钟（300 秒）采一次的计量表，按自己的 TTL 应该是 900 秒才判过期，
    而网关心跳只要 241 秒没来就被判离线 → 整网关设备集体变红，现场其实一切正常。

    所以网关的宽限要**跟着它下面最快的采集周期走**：快设备对心跳最敏感，
    快设备都还没过期，网关就不该判离线。

    `min_interval`：列表接口在 queryset 上 annotate 好最快周期再传进来，
    否则每台网关都要多查一次 `IotSource`（3 台网关 = 3 条多余 SQL）。
    """
    if gateway is None:
        return DEFAULT_TTL_SEC * 2

    fast = getattr(gateway, "min_interval", _UNSET)
    if fast is _UNSET:
        from openplatform.connection_models import IotSource

        intervals = [s.interval_seconds for s in IotSource.objects.filter(
            enabled=True, device__gateway=gateway) if s.interval_seconds]
        fast = min(intervals) if intervals else None
    if not fast:
        # 网关下没有配采集源：没有依据，用兜底 TTL 的两倍（与改造前一致）
        return DEFAULT_TTL_SEC * 2

    # 再乘 2：一台网关带多台设备、一次心跳要驮多条采集，天然比单设备慢一拍
    return min(max(fast * TTL_FACTOR * 2, fast + 10), MAX_TTL_SEC)


def _human_age(seconds):
    """把秒数说成人话。

    不直接显示 "628478 秒"：运维看一眼知道自己该查什么，但项目经理
    要在周会上念出来 —— "7 天 6 小时" 比六位数的秒数有用。
    """
    seconds = int(seconds)
    if seconds < 120:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分钟"
    if seconds < 86400:
        return f"{seconds // 3600} 小时"
    return f"{seconds // 86400} 天 {seconds % 86400 // 3600} 小时"


def gateway_offline(gateway, now=None, grace=None):
    """网关是否离线。返回 (bool, 原因)。

    判据两条，任一成立即离线：
      1. `Gateway.status` 已经是 offline（由 `status_bridge` 维护）；
      2. 有 `last_seen_at` 且超过 `gateway_ttl_sec()` —— 心跳断了。
    **没有 last_seen_at 不判离线**：那是"从没连过/没埋点"，属于未知，
    判成离线会让演示库里的 3 台网关一夜之间全红，而现场什么问题都没有。

    `grace`：调用方已经算好的宽限秒数。设备列表里每台设备都会问一次
    "我那个网关离线没"，不预计算就是每台设备查一次 IotSource（12 台 = 12 条）。
    """
    from openplatform.models import ConnStatus

    if gateway is None:
        return False, ""
    if gateway.status == ConnStatus.OFFLINE:
        return True, f"网关「{gateway.name}」已标记离线"
    if gateway.last_seen_at:
        now = now or timezone.now()
        age = (now - gateway.last_seen_at).total_seconds()
        if grace is None:
            grace = gateway_ttl_sec(gateway)
        if age > grace:
            return True, f"网关「{gateway.name}」心跳已停 {_human_age(age)}"
    return False, ""


def gateway_payload(gateway, now=None, grace=None):
    """网关行的出参：是否级联离线 + 原因。

    注意 `offline` 与 `status` 是两个东西：`status` 是网关自己最后上报的状态，
    心跳停了它**不会自动翻**（没人去改它）。`offline` 才是"此刻是否不可达"。
    页面必须看 `offline`，否则就是前面设备列表那种"一片绿其实是死"的假象。
    """
    offline, reason = gateway_offline(gateway, now=now, grace=grace)
    return {"offline": offline, "offline_reason": reason}


def fastest_source_subquery(by_gateway=False):
    """`annotate(min_interval=...)` 用的子查询：取最快的**启用中**采集周期。

    ⚠ 必须用 Subquery，不能写成 `Min("connections__interval_seconds")`：
    同一个 `annotate()` 里对**两个不同的多值关联**做聚合会产生笛卡尔积
    （点位数会被乘上采集源条数），而且不报错，只是数字悄悄变大。

    :param by_gateway: True → 按网关（一个网关下所有设备的最快周期）；
                        False → 按设备（这台设备自己的最快周期）。
    """
    from django.db.models import OuterRef, Subquery

    from openplatform.connection_models import IotSource

    cond = ({"device__gateway": OuterRef("pk")} if by_gateway
            else {"device": OuterRef("pk")})
    return Subquery(IotSource.objects.filter(enabled=True, **cond)
                    .order_by("interval_seconds")
                    .values("interval_seconds")[:1])


def gateway_states(now=None):
    """一次算完**所有**网关的状态 → `{gateway_id: {offline, offline_reason, grace}}`。

    为什么要有这个批量版：总览页要同时知道"几个网关离线"和"每台设备的宽限"，
    逐台网关去问就是 1 + N 条 SQL（N 是设备数，因为设备行的 gateway 没有注解）。
    这里只用 **1 条** SQL 把宽限依据取出来。
    """
    from openplatform.models import Gateway

    out = {}
    for g in Gateway.objects.annotate(
            min_interval=fastest_source_subquery(by_gateway=True)):
        grace = gateway_ttl_sec(g)
        offline, reason = gateway_offline(g, now=now, grace=grace)
        out[g.pk] = {"offline": offline, "offline_reason": reason, "grace": grace}
    return out


#: `last_at` 的"没传"哨兵见文件顶部 `_UNSET`。
def quality_of(device, last_at=_UNSET, now=None, grace=None):
    """质量位核心判定。`last_at` / `grace` 可以直接传进来，避免逐台查库。

    为什么要有 `last_at` 参数：设备列表一次返回几十上百行，逐行
    `device.datapoints.order_by("-collected_at").first()` 就是 N+1 查询。
    列表接口在 queryset 上 `annotate(Max("datapoints__collected_at"))`
    一次查出来，再逐行交给这里判定 —— 零额外查询。

    :return: dict：{quality, reason, ttl_sec, age_sec}
    """
    now = now or timezone.now()
    offline, why = gateway_offline(getattr(device, "gateway", None),
                                   now=now, grace=grace)
    if offline:
        # 网关离线时**整网关子设备全 red**（用户 2026-10-26 确认：
        # "业务逻辑上也应该是这样，网关离线，所有设备都离线了"）。
        return {"quality": BAD, "reason": why, "ttl_sec": ttl_sec(device),
                "age_sec": None}

    if last_at is _UNSET:
        point = device.datapoints.order_by("-collected_at").first()
        last_at = point.collected_at if point else None

    if last_at is None:
        return {"quality": UNCERTAIN, "reason": "还没有采到过任何数据",
                "ttl_sec": ttl_sec(device), "age_sec": None}

    age = (now - last_at).total_seconds()
    ttl = ttl_sec(device)
    if age <= ttl:
        return {"quality": GOOD, "reason": "", "ttl_sec": ttl, "age_sec": int(age)}
    return {"quality": STALE,
            # 不写"采集周期 N 秒"：`ttl // TTL_FACTOR` 在没配采集源时是
            # 120//3=40 秒 —— 那不是任何人的采集周期，是个编出来的数。
            "reason": f"数据已 {_human_age(age)}未更新（超过 {ttl} 秒判定延迟）",
            "ttl_sec": ttl, "age_sec": int(age)}


def device_quality(device, now=None):
    """设备级质量位：网关离线 → BAD；否则看它最新的数据点。"""
    return quality_of(device, now=now)


def point_payload(device, point, now=None):
    """一个数据点的出参：值 + 时间 + 质量位 + 来源。

    保留 `stale` 布尔字段是为了**不破坏已有前端**（3D 端现在只认它）；
    新字段 `quality` 才是权威口径 —— 四档比布尔多出 BAD/UNCERTAIN 两种
    "根本不该显示数值"的情形。
    """
    now = now or timezone.now()
    dev_q = device_quality(device, now=now)
    age = (now - point.collected_at).total_seconds()
    # 设备级 BAD 会覆盖单点判断（网关都断了，点上的时间戳再新也是假的）
    quality = BAD if dev_q["quality"] == BAD else (
        GOOD if age <= dev_q["ttl_sec"] else STALE)
    return {
        "value": point.num_value if point.num_value is not None else point.value,
        "collected_at": point.collected_at.isoformat(),
        "quality": quality,
        "quality_reason": dev_q["reason"] if quality == BAD else "",
        "source": "api://" + point.source.code if point.source_id else "",
        "age_sec": int(age),
        "stale": quality != GOOD,      # 兼容旧前端
    }
