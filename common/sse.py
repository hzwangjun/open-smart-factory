"""SSE 推送管道：进程内发布/订阅中心 + `/api/v1/events/stream/` 流式端点。

一句话：采集层/业务代码调 `publish(topic, event, {...})`，浏览器用 `EventSource`
连着一个 topic，新事件出现就**立刻**推下去，前端不用再每 30 秒轮询一次。

## 为什么不用 channels / redis

本项目是 `runserver` 跑起来的单体 Django（同步 WSGI），没有 ASGI 进程。
引入 channels 要连带换 daphne/uvicorn 启动服务、加 redis 作 channel layer、
再改一遍部署脚本和 nginx 配置 —— 为了"推几个状态"付出的是整套运行时替换。
标准库的 `queue.Queue` + 线程就够：**一条 SSE 连接 = 一个阻塞在
`Queue.get()` 上的线程**。这也是下面"单 worker 限制"的根源。

## 协议契约（前端按这个写；改这里必须同步改前端）

    GET /api/v1/events/stream/?topic=wcs.equipment
    Content-Type: text/event-stream

    event: status
    id: 42
    data: {"ts": "2026-10-24T23:59:00+08:00", "topic": "wcs.equipment", ...}

- `id` 是**全局单调递增**整数，在 `publish()` 那一刻分配 —— 所以同一个事件被
  多个订阅者收到时，id 是同一个（将来要做断线续传，靠的就是它）。
- 心跳是有意设计的**注释行** `: ping`：以冒号开头，按 SSE 规范浏览器会整行忽略，
  不会触发 `onmessage`；它存在的意义是"证明链路还活着"，顺便防止中间代理
  把长时间没数据的连接当成空闲连接掐掉（这是 SSE 在生产环境最常见的坑）。
- topic 只允许白名单里的 5 个。**不允许前端传任意字符串**：每个 topic 都是一条
  独立的内存广播通道，放开了就等于允许任何人让服务端为他新建通道，且订阅语义
  会随着前端随意命名而失控。

## ⚠ 已知限制（必须知道，本期不修）

1. **只在单 worker 下正确。** 订阅者注册表是**当前进程**内存里的一个字典。
   `runserver` 默认单进程，一切正常；一旦用 `gunicorn -w 4` 起多 worker，
   4 个 worker 各有一份注册表 —— A worker 里的采集线程 publish，
   只能推给**连在 A worker 上**的浏览器；连在 B worker 上的浏览器**永远收不到**，
   而且**不报任何错**。现场表现是"有时候页面不刷新，刷新一下又好了"，
   极难归因。上多 worker **之前**必须把 `publish` / `subscribe` 换成
   Redis pub/sub（或别的跨进程广播），端点与前端代码可以一行不改。
   之所以明知如此仍按进程内实现：本期部署就是单进程 runserver，
   先把契约和前端链路跑通；过早引入 redis 会让"演示环境跑不起来"的风险更高。

2. **没有历史回放。** 断线期间发生的事件不会补发（没有按 `Last-Event-ID`
   的缓冲）。浏览器 EventSource 会自动重连，但只收得到"重连之后"的事件。
   要补历史，由前端在重连成功后自己拉一次全量快照 —— 这是前端的责任，
   服务端不替它猜"断线期间漏了多少"。

3. **不要在流里现查 ORM 再指望"车间权限"自动过滤。** 视图一 return，请求生命周期
   就结束了，`WorkshopScopeMiddleware` 设置的车间上下文已经还原；
   生成器里此时再查询，`Repository` 的自动车间过滤拿不到当前用户。
   需要鉴权/过滤的数据应当在 `publish()` 之前算好，
   或者用建立连接时记下的 `request.user.id` 自己显式查。
"""

from __future__ import annotations

import json
import logging
import queue
import threading
from typing import Any, Iterator

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import close_old_connections
from django.http import HttpResponseBadRequest, HttpRequest, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 契约常量
# ---------------------------------------------------------------------------

#: topic 白名单。新增 topic = 改这里 + 通知前端，不允许调用方自造。
ALLOWED_TOPICS = frozenset(
    {
        "wcs.equipment",   # 设备状态变化（启停/故障/换型）
        "wcs.alarm",       # 报警产生/恢复
        "wcs.telemetry",   # 遥测采样（温度/压力/节拍）
        "mes.report",      # 报工/完工等生产事件
        "wms.task",        # 仓库任务（入库/出库/移库）状态变化
        # 数字孪生运行态（大屏的设备/库位实时刷新）。这是**预留**通道：
        # 数据源已经现成（openplatform 的 iot_worker + DataPoint 最新值表，
        # 以及 twin 的 screens/*/runtime/ 运行接口），大屏改成订阅推送时直接用它。
        # 现在就放进白名单，是为了避免那天还要回来改白名单、改测试、改前端。
        "twin.runtime",
    }
)

#: 默认心跳间隔（秒）。生产就 15 秒；测试用 settings.SSE_HEARTBEAT_SECONDS 覆盖，
#: 这样"能测心跳"和"不真等 15 秒"两个目标不用互相让步。
HEARTBEAT_SECONDS = 15

#: 心跳原文。格式是**契约**：`: ` 开头 + 一个空行结尾，多一个空格少一个空行
#: 都不算错，但会让"按行比对"的前端/测试对不上，所以钉死成常量。
HEARTBEAT_LINE = ": ping\n\n"

#: 连接建立后的第一帧。为什么要立刻吐一行（而不是等第一个事件）：
#: WSGI 服务器要等**第一个字节**写出才发响应头，不发的话浏览器要等到第一个
#: 心跳（15 秒）才认为连接建立、才触发 `onopen`。这 15 秒的"空白期"会让人以为
#: 后端挂了。注释行同样被浏览器忽略，不影响事件解析。
READY_LINE = ": connected\n\n"

#: 每个订阅者的队列上限。为什么必须有上限：它的读者是"一个可能已经断网但
#: 还没被 TCP 超时发现的浏览器"，如果队列无界，采集层持续 publish 就会把
#: 事件在一个没人读的队列里堆到 OOM。满了就丢**最新**的（见 publish），
#: 因为丢新数据只影响一帧展示，阻塞 publish 会拖死整条采集链路。
MAX_QUEUE_SIZE = 256


# ---------------------------------------------------------------------------
# 订阅者注册表（进程内）
# ---------------------------------------------------------------------------

#: {topic: {queue, queue, ...}}
#: 为什么用 set 而不是 list：断开时按对象身份摘除，set 是 O(1) 且天然去重。
#: `queue.Queue` 对象可哈希（默认按 id 哈希），正好满足。
_subscribers: dict[str, set[queue.Queue]] = {}

#: 保护 `_subscribers` 与 `_sequence` 的唯一锁。
#: **只用一把锁**：这把锁内只做"取列表 + put_nowait"这种微秒级操作，
#: 不会因为某个慢客户端而长时间持有（put_nowait 永不阻塞）。
_lock = threading.Lock()

#: 全局事件序号。为什么全局而不是每个 topic 一套：前端把 id 当"游标"用，
#: 全局单调能同时满足"流内递增"与"跨 topic 比较先后"两个需求，实现也更简单。
_sequence = 0


def _now_iso() -> str:
    """当前时间，ISO8601 带时区偏移。

    一定带时区：不带偏移的 `2026-10-24T23:59:00` 在浏览器里会被当成本地时间解析，
    服务器时区（Asia/Shanghai）与客户端时区（可能 UTC）不一致时，
    时间轴会整体错 8 小时 —— 而图表上"看起来只是有点偏"，很难发现是时区问题。
    """
    return timezone.localtime().isoformat(timespec="seconds")


def _build_frame(event: str, event_id: int, data: dict[str, Any]) -> str:
    """把一条消息拼成 SSE 帧。

    格式固定为 `event` / `id` / `data` 三段 + 一个空行结尾（空行是分帧符，
    少了它浏览器会一直等"这一帧还没结束"）。

    `ensure_ascii=False`：中文按原样输出，抓包/看日志时能直接读懂，
    体积也更小（\\uXXXX 是 6 字节）。

    `allow_nan=False`：NaN/Infinity 不是合法 JSON，浏览器 `JSON.parse` 会直接抛错，
    而 EventSource 对"data 解析失败"只是**静默跳过**（连 onerror 都不给），
    排查成本极高。宁可在这里 publish 时就炸掉，把问题留在数据源那一侧。
    """
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":"))
    return f"event: {event}\nid: {event_id}\ndata: {payload}\n\n"


def _check_event_name(event: str) -> None:
    """event 名只能是单行 token。

    不能带换行：SSE 是**按行**解析的文本协议，一个 `\\n` 就能让攻击者/手误
    把 `data:` 行插进帧里，构造出额外事件（协议注入）。同理不允许空串。
    """
    if not isinstance(event, str) or not event.strip():
        raise ValueError("event 必须是非空字符串")
    if any(ch in event for ch in "\r\n"):
        raise ValueError(f"event 名不能包含换行：{event!r}")


def subscribe(topic: str) -> queue.Queue:
    """登记一个订阅者，返回它的专属队列。调用方负责在断开时 `unsubscribe`。"""
    if topic not in ALLOWED_TOPICS:
        raise ValueError(f"未知 topic：{topic!r}")
    q: queue.Queue = queue.Queue(maxsize=MAX_QUEUE_SIZE)
    with _lock:
        _subscribers.setdefault(topic, set()).add(q)
    logger.debug("SSE 订阅 %s，当前 %d 个", topic, subscriber_count(topic))
    return q


def unsubscribe(topic: str, q: queue.Queue) -> None:
    """摘除订阅者。**幂等**：重复调用不报错（生成器的 finally 可能被执行两次路径覆盖）。"""
    with _lock:
        subs = _subscribers.get(topic)
        if not subs:
            return
        subs.discard(q)
        if not subs:
            # 空集合必须整条删掉：留着空 set 不占多少内存，但 `_subscribers`
            # 的 key 会随"用过的 topic"永久膨胀，而且 `in` 判断会失真。
            del _subscribers[topic]


def subscriber_count(topic: str) -> int:
    """当前 topic 的订阅者数量。给测试断言"断开后确实摘干净了"用。"""
    with _lock:
        return len(_subscribers.get(topic, ()))


def publish(topic: str, event: str, payload: dict[str, Any] | None = None) -> int:
    """向 topic 广播一条事件，返回**实际投递成功**的订阅者数量。

    调用形如：`publish("wcs.equipment", "status", {"machine": "M01", "state": "run"})`

    `ts` 与 `topic` 由本函数补写，且**覆盖** payload 里的同名键：
    契约规定这两个键描述"这条消息本身"，而业务字段是"消息的内容"。
    如果允许业务字段覆盖，就会出现"data 里有两个 ts、前端不知道信哪个"的分裂。
    设备自己的时间戳请用别的键名（如 `device_ts`）。

    没有订阅者时返回 0 且不报错 —— 采集层一直在跑，没人看大屏是常态，
    不能因为"没人在听"就抛异常。
    """
    if topic not in ALLOWED_TOPICS:
        raise ValueError(f"未知 topic：{topic!r}，可用值：{sorted(ALLOWED_TOPICS)}")
    _check_event_name(event)
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise TypeError(f"payload 必须是 dict，收到 {type(payload).__name__}")

    data: dict[str, Any] = {"ts": _now_iso(), "topic": topic}
    data.update({k: v for k, v in payload.items() if k not in ("ts", "topic")})

    delivered = 0
    dropped = 0
    # 序号分配、帧拼装、投递三件事在同一把锁里完成：
    # 这样"id 大小顺序"与"投递顺序"天然一致，不会出现 42 号事件比 41 号先到。
    with _lock:
        global _sequence
        _sequence += 1
        frame = _build_frame(event, _sequence, data)
        for q in _subscribers.get(topic, ()):
            try:
                q.put_nowait(frame)
            except queue.Full:
                # 队列满 = 这个订阅者已经跟不上（典型：浏览器断网但连接没断）。
                # 丢帧而不是阻塞/扩容：阻塞会拖死整条采集链路，扩容只是把
                # OOM 推迟几分钟。丢掉的帧无法补发（见模块头的"没有历史回放"）。
                dropped += 1
            else:
                delivered += 1

    if dropped:
        logger.warning("SSE topic=%s 队列已满，丢弃 %d 帧（订阅者太慢）", topic, dropped)
    return delivered


# ---------------------------------------------------------------------------
# 流式生成器
# ---------------------------------------------------------------------------


def iter_events(topic: str, heartbeat_seconds: float | None = None) -> Iterator[str]:
    """产出 SSE 帧的生成器：有事件就产出事件，没事件就每 N 秒产出心跳。

    为什么在 `finally` 里 `unsubscribe`：浏览器关标签页时，WSGI 服务器会 close
    生成器（GeneratorExit 抛在 yield 处），`finally` 一定会执行。没有它，
    注册表里会残留一个永远没人读的队列 —— 每刷新一次页面泄漏一个，
    长时间挂机会积累成百上千个，同时 publish 还要为它们做无用功。

    为什么每轮 yield 前都 `close_old_connections()`：这条连接的生命周期是
    "几小时"，而请求层的数据库连接是"用完即还"的。如果不主动归还，
    每条 SSE 连接都会在 `CONN_MAX_AGE` 之外**永久占住**一个数据库连接；
    Django 的连接池上限（以及 sqlite 的写锁）很快就被几十个大屏连接吃干净，
    现象是"别处的接口开始超时，而 SSE 自己一切正常"。
    `close_old_connections()` 只关"过期/不可用"的连接，是安全且幂等的。

    参数 `heartbeat_seconds` 只为测试留的口子（测试传 0.01 秒，不然要等 15 秒）。
    生产读 `settings.SSE_HEARTBEAT_SECONDS`（没配就用 15 秒）。
    """
    if heartbeat_seconds is None:
        heartbeat_seconds = getattr(settings, "SSE_HEARTBEAT_SECONDS", HEARTBEAT_SECONDS)

    q = subscribe(topic)
    try:
        # 第一帧立刻发，让响应头和 onopen 尽快在浏览器侧生效。
        close_old_connections()
        yield READY_LINE

        while True:
            # 上一轮 yield 之后，本线程可能被 WSGI 服务器挂起了几秒（客户端读得慢），
            # 挂起期间连接是"占着不用"的。进入阻塞等待**之前**先放掉它。
            close_old_connections()
            try:
                frame = q.get(timeout=heartbeat_seconds)
            except queue.Empty:
                frame = HEARTBEAT_LINE
            # 契约要求：每轮 yield 之前都要放连接（细节见函数 docstring）。
            close_old_connections()
            yield frame
    finally:
        unsubscribe(topic, q)
        # 兜底再放一次：生成器可能是在"刚查完数据库、还没 yield"的位置被关闭的。
        close_old_connections()


# ---------------------------------------------------------------------------
# HTTP 端点
# ---------------------------------------------------------------------------


@require_GET
@login_required
def event_stream(request: HttpRequest) -> StreamingHttpResponse | HttpResponseBadRequest:
    """`GET /api/v1/events/stream/?topic=<topic>` —— 一条长连接，服务端持续推。

    装饰器顺序说明：`login_required` 在内层，所以**先判登录、再判 topic**。
    未登录的人无论传什么 topic 都拿到 302，不泄露"哪些 topic 存在"这类信息。

    非法 topic 返回 400 而不是空流：让调用方**立刻**发现参数写错了。
    返回 200 再推空流的话，前端会安静地建一条永远没有数据的连接，
    排查时会误以为是"后端没数据"而不是"我 topic 拼错了"。
    """
    topic = (request.GET.get("topic") or "").strip()
    if topic not in ALLOWED_TOPICS:
        return HttpResponseBadRequest(
            f"topic 不合法：{topic!r}。可用值：{', '.join(sorted(ALLOWED_TOPICS))}",
            content_type="text/plain; charset=utf-8",
        )

    response = StreamingHttpResponse(iter_events(topic), content_type="text/event-stream")
    # no-cache：SSE 内容随事件变化，中间任何一层缓存都会把"实时"变成"卡住"。
    response["Cache-Control"] = "no-cache"
    # X-Accel-Buffering: no —— 少了这一行的经典故障：nginx 默认对上游响应做缓冲，
    # 它会攒够一个 buffer（通常 4KB）才转发给浏览器。结果是整条流**一直收不到数据**、
    # 而浏览器/服务器两侧日志都正常、HTTP 状态码 200、也没有报错。
    # 这是 SSE 上线时最容易被误判成"后端没推"的一个头。
    response["X-Accel-Buffering"] = "no"
    return response
