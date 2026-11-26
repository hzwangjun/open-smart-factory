"""SSE 管道守卫测试（`common/sse.py`）。

## 钉的是哪几条

1. `publish()` 之后订阅者确实收到，且 `event` / `id` / `data` 三段格式**逐字**正确
   —— 前端 `EventSource` 只认这个格式，多一个空格、少一个空行都会让"事件"变成
   "永远等不到的数据"。这类 bug 在浏览器里**没有任何报错**，所以必须在这里钉死。
2. 未登录 → 302。SSE 是长连接，一旦漏了鉴权，就是一条**永不关闭**的匿名数据通道，
   而且不占页面、不会被肉眼发现。
3. 非法 topic → 400。放开了就等于允许任意人让服务端为他建通道。
4. 心跳 `: ping` 真会出现。心跳是**唯一**能区分"链路活着但没事件"和
   "链路悄悄死了"的信号；测它的时候用 0.02 秒的短间隔，
   绝不真等 15 秒（那会让整套测试从 1 秒变 16 秒，最后没人愿意跑）。
5. 流结束后数据库连接已归还。SSE 的连接活几小时，如果每轮不
   `close_old_connections()`，几十个大屏就能把连接数吃干净，
   现象是"别的接口开始超时，SSE 自己一切正常"—— 极难归因。

## 为什么用 TestCase 而不是 TransactionTestCase

`close_old_connections()` 在普通事务测试里是危险的（它会关掉测试正在用的连接，
把事务里的数据一起丢掉）。但本项目的测试库是 sqlite 共享内存库，
Django 的 sqlite 后端对**内存库**的 `close()` 是**空操作**（源码里写明了
"closing the connection destroys the database"），所以这里不会真的关连接、
也不会丢数据。换成 postgres 跑测试时，第 5 组要改成 TransactionTestCase。
"""

import json
from datetime import datetime
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import SimpleTestCase, TestCase, override_settings

from common import sse

STREAM_URL = "/api/v1/events/stream/"
TOPIC = "wcs.equipment"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def _purge_subscribers():
    """清空进程内注册表。

    测试之间不允许残留订阅者：注册表是**模块级全局**的，上一个测试泄漏一个队列，
    下一个测试的 `subscriber_count` 断言就会莫名其妙多 1，而且顺序一变就复现不了。
    这里直接摸私有变量是有意的 —— 它只是测试夹具，不该为它给生产代码开后门。
    """
    with sse._lock:
        sse._subscribers.clear()


def _parse_frame(raw):
    """把一帧拆成 (event, id, data)，顺便校验格式。"""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    if not text.endswith("\n\n"):
        raise AssertionError(f"SSE 帧必须以空行结尾（分帧符），实际：{text!r}")

    lines = text[:-2].split("\n")
    if len(lines) != 3:
        raise AssertionError(f"一帧应恰好 3 行（event/id/data），实际：{lines!r}")

    for line, prefix in zip(lines, ("event: ", "id: ", "data: ")):
        if not line.startswith(prefix):
            raise AssertionError(f"行必须以 {prefix!r} 开头，实际：{line!r}")

    event = lines[0][len("event: "):]
    event_id = int(lines[1][len("id: "):])          # 非整数会在这里直接抛，正是我们要的
    data = json.loads(lines[2][len("data: "):])     # 必须是合法 JSON
    if not isinstance(data, dict):
        raise AssertionError(f"data 必须是 JSON 对象，实际：{type(data).__name__}")
    return event, event_id, data


# ---------------------------------------------------------------------------
# 纯函数层：publish / subscribe 的契约
# ---------------------------------------------------------------------------


class SsePublishUnitTests(SimpleTestCase):
    """不经过 HTTP，直接钉 `publish()` 的规则（这些规则前端同样依赖）。"""

    def setUp(self):
        _purge_subscribers()

    def tearDown(self):
        _purge_subscribers()

    def test_publish_returns_zero_when_nobody_listens(self):
        # 采集层 7×24 在跑，没人看大屏是常态：不能抛异常。
        self.assertEqual(sse.publish(TOPIC, "status", {"state": "run"}), 0)

    def test_publish_rejects_topic_outside_whitelist(self):
        with self.assertRaises(ValueError):
            sse.publish("wcs.not-allowed", "status", {})

    def test_publish_rejects_non_dict_payload(self):
        with self.assertRaises(TypeError):
            sse.publish(TOPIC, "status", ["state", "run"])

    def test_publish_rejects_event_name_with_newline(self):
        # 换行能伪造出额外的 data: 行 —— 协议注入，必须挡住。
        with self.assertRaises(ValueError):
            sse.publish(TOPIC, "status\ndata: {\"hacked\":1}", {})

    def test_payload_cannot_override_ts_and_topic(self):
        q = sse.subscribe(TOPIC)
        sse.publish(TOPIC, "status", {"ts": "1999-01-01T00:00:00", "topic": "fake"})
        _, _, data = _parse_frame(q.get_nowait())
        self.assertEqual(data["topic"], TOPIC)
        self.assertNotEqual(data["ts"], "1999-01-01T00:00:00")

    def test_unsubscribe_is_idempotent_and_only_removes_itself(self):
        a = sse.subscribe(TOPIC)
        b = sse.subscribe(TOPIC)
        self.assertEqual(sse.subscriber_count(TOPIC), 2)

        sse.unsubscribe(TOPIC, a)
        sse.unsubscribe(TOPIC, a)          # 重复摘除不能报错（finally 可能走两遍）
        self.assertEqual(sse.subscriber_count(TOPIC), 1)

        sse.unsubscribe(TOPIC, b)
        self.assertEqual(sse.subscriber_count(TOPIC), 0)

    def test_twin_runtime_topic_is_reserved(self):
        # 大屏运行态（twin runtime）预留的通道：先占位，免得以后改白名单还要动测试。
        self.assertIn("twin.runtime", sse.ALLOWED_TOPICS)
        self.assertEqual(len(sse.ALLOWED_TOPICS), 6)


# ---------------------------------------------------------------------------
# HTTP 层：端点行为
# ---------------------------------------------------------------------------


class SseStreamEndpointTests(TestCase):
    """走真实 URL + 真实中间件栈，钉端点的对外行为。"""

    def setUp(self):
        _purge_subscribers()
        # 故意不设密码：force_login 不校验密码，而 create_user 传密码会走一遍
        # PBKDF2（每次约 0.3 秒 × 6 个用例），白白把测试拖慢一倍。
        self.user = User.objects.create_user(username="sse_viewer")
        self.client.force_login(self.user)

    def tearDown(self):
        _purge_subscribers()

    def _open(self, topic=TOPIC):
        response = self.client.get(STREAM_URL, {"topic": topic})
        self.assertEqual(response.status_code, 200,
                         getattr(response, "content", b"")[:300])
        self.assertTrue(response.streaming)
        # 兜底关闭：断言失败时生成器还在订阅表里，会污染后面的用例。
        self.addCleanup(response.close)
        return response

    # -- ① publish → 订阅者收到，且三段格式正确 ------------------------------
    def test_publish_delivers_frame_with_contract_format(self):
        response = self._open()
        stream = response.streaming_content
        self.assertEqual(next(stream), b": connected\n\n")

        delivered = sse.publish(TOPIC, "status",
                                {"machine": "M01", "state": "run"})
        self.assertEqual(delivered, 1, "有一个订阅者，应当投递成功 1 次")

        event, event_id, data = _parse_frame(next(stream))
        self.assertEqual(event, "status")
        self.assertGreaterEqual(event_id, 1)
        self.assertEqual(data["topic"], TOPIC)
        self.assertEqual(data["machine"], "M01")
        self.assertEqual(data["state"], "run")
        # ts 必须带时区偏移，否则浏览器按本地时区解析，整体错 8 小时。
        self.assertIsNotNone(datetime.fromisoformat(data["ts"]).tzinfo)

    def test_event_id_increases_monotonically(self):
        stream = self._open().streaming_content
        next(stream)

        sse.publish(TOPIC, "status", {"seq": 1})
        _, first_id, _ = _parse_frame(next(stream))
        sse.publish(TOPIC, "status", {"seq": 2})
        _, second_id, _ = _parse_frame(next(stream))

        self.assertGreater(second_id, first_id)

    def test_same_event_gets_same_id_for_every_subscriber(self):
        # id 在 publish 时分配：将来做断线续传（Last-Event-ID）时，
        # "同一个事件在不同连接上 id 不同"会让续传直接错位。
        first = self._open()
        second = self._open()
        for r in (first, second):
            next(r.streaming_content)

        sse.publish(TOPIC, "status", {})
        _, id1, _ = _parse_frame(next(first.streaming_content))
        _, id2, _ = _parse_frame(next(second.streaming_content))
        self.assertEqual(id1, id2)

    # -- ② 未登录 → 302 -----------------------------------------------------
    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(STREAM_URL, {"topic": TOPIC})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(settings.LOGIN_URL),
                        response["Location"])

    # -- ③ 非法 topic → 400 -------------------------------------------------
    def test_topic_outside_whitelist_returns_400(self):
        for bad in ("wcs.unknown", "equipment", "", "wcs.equipment/../wms.task"):
            with self.subTest(topic=bad):
                response = self.client.get(STREAM_URL, {"topic": bad})
                self.assertEqual(response.status_code, 400)

    def test_missing_topic_returns_400(self):
        response = self.client.get(STREAM_URL)
        self.assertEqual(response.status_code, 400)

    # -- ④ 心跳 -------------------------------------------------------------
    @override_settings(SSE_HEARTBEAT_SECONDS=0.02)
    def test_heartbeat_comment_is_emitted_when_idle(self):
        stream = self._open().streaming_content
        self.assertEqual(next(stream), b": connected\n\n")
        # 0.02 秒后没事件 → 心跳。用 override_settings 走真实的配置读取路径，
        # 而不是直接给生成器传参，这样"生产读的是哪个配置项"也被测到了。
        self.assertEqual(next(stream), b": ping\n\n")

    def test_response_headers_keep_stream_unbuffered(self):
        response = self._open()
        self.assertTrue(response["Content-Type"].startswith("text/event-stream"),
                        response["Content-Type"])
        self.assertEqual(response["Cache-Control"], "no-cache")
        # 少了这个头，nginx 会攒满一个 buffer 才转发，现象是"一直收不到数据、
        # 也不报错"。它不报错，所以只能靠测试守着。
        self.assertEqual(response["X-Accel-Buffering"], "no")

    # -- 断开清理 -----------------------------------------------------------
    def test_disconnect_unregisters_subscriber(self):
        response = self._open()
        next(response.streaming_content)
        self.assertEqual(sse.subscriber_count(TOPIC), 1)

        response.close()          # 等价于用户关掉标签页
        self.assertEqual(sse.subscriber_count(TOPIC), 0, "断开的订阅者必须摘掉，否则内存泄漏")


# ---------------------------------------------------------------------------
# 连接卫生
# ---------------------------------------------------------------------------


class SseConnectionHygieneTests(TestCase):
    """第 ⑤ 条：流结束后数据库连接已释放。"""

    def setUp(self):
        _purge_subscribers()

    def tearDown(self):
        _purge_subscribers()

    def test_closing_stream_leaves_connections_usable(self):
        gen = sse.iter_events(TOPIC, heartbeat_seconds=0.01)
        try:
            self.assertEqual(next(gen), sse.READY_LINE)
            # 模拟"流里查过一次库"：连接被真的打开过，才有东西需要归还。
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        finally:
            gen.close()          # GeneratorExit → finally → close_old_connections

        for conn in connections.all():
            self.assertTrue(conn.is_usable() or conn.connection is None,
                            f"连接 {conn.alias} 在流结束后既不可用也没关掉")

    def test_close_old_connections_runs_before_every_yield(self):
        """白盒：证明"每轮 yield 前都归还连接"这句注释是真的。

        为什么敢测私有实现：这条约束漏掉时**不会报错**，只会在一两周后
        表现为"接口偶发超时"。没有测试守着，重构时一定会被删。
        """
        gen = sse.iter_events(TOPIC, heartbeat_seconds=0.01)
        with mock.patch.object(sse, "close_old_connections") as closer:
            self.assertEqual(next(gen), sse.READY_LINE)
            self.assertEqual(next(gen), sse.HEARTBEAT_LINE)
            gen.close()

        # 首帧 1 次 + 心跳帧 1 次 + finally 兜底 1 次（进入阻塞等待前的那次算在内）
        self.assertGreaterEqual(closer.call_count, 3,
                                f"close_old_connections 只被调用了 {closer.call_count} 次")
