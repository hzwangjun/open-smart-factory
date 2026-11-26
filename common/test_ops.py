"""系统运维（common/ops.py + opsviews.py）的回归测试。

## 这一层要守什么

不是"接口能通"，而是**三条会骗人的口径**：

  ① **缺依赖不许退化成 500**。psutil 只在 .venv 里有、用户那套
     `C:\\Python314` 没有（2026-10-26 排产事故的同款形状）。
     缺了必须回 503 + 安装命令，而不是"服务器内部错误，请联系管理员"。
  ② **第一次采样必须给 null，不许给 0**。磁盘/网络是"两次求差"，
     进程 CPU% 是"两次 cpu_times 求差"。第一次没有基准时显示 0，
     含义就变成"完全空闲" —— 那是在替值班的人下结论。
  ③ **权限必须真的挡住**。菜单看不见只是 UI 行为，接口层要自己拦；
     运维页看的是主机与数据库，泄露给生产主管属于越权。

另外两条是"数据有没有真的取到"的最低保障（CPU 核数、库文件大小非 0）——
它们的价值是抓"采集函数静默返回空字典"这类整体失效。
"""

import time
from types import SimpleNamespace
from unittest import mock

from django.test import TestCase

from common import ops
from common.deps import DependencyUnavailable
from common.tests import make_user

OVERVIEW = "/api/v1/common/ops/overview/"
PROCESSES = "/api/v1/common/ops/processes/"
DB_CHECK = "/api/v1/common/ops/db-check/"


class OpsPermissionTests(TestCase):
    """谁能看运维页：只有系统管理员与运维工程师。

    判据来自 `dashboard/roles.py::ROLES` 的 menus 里有没有 ops ——
    与"用户点不点得到这个菜单"完全一致，不会出现"菜单能点、接口 403"。
    """

    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user("qa_ops_admin", role="系统管理员")
        cls.ops_user = make_user("qa_ops_eng", role="运维工程师")
        cls.supervisor = make_user("qa_ops_sup", role="生产主管")
        cls.guest = make_user("qa_ops_guest", role="只读访客")

    def test_system_admin_can_view(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(OVERVIEW).status_code, 200)

    def test_ops_engineer_can_view(self):
        """运维工程师这个角色就是为这一页建的，它必须能进。"""
        self.client.force_login(self.ops_user)
        self.assertEqual(self.client.get(OVERVIEW).status_code, 200)

    def test_supervisor_is_denied(self):
        """生产主管不该看到主机与数据库细节（越权，不是"不方便"）。"""
        self.client.force_login(self.supervisor)
        self.assertEqual(self.client.get(OVERVIEW).status_code, 403)

    def test_readonly_guest_is_denied(self):
        self.client.force_login(self.guest)
        self.assertEqual(self.client.get(OVERVIEW).status_code, 403)

    def test_ops_engineer_cannot_write_business_data(self):
        """运维是只读角色：顺手挡住它对业务接口的写。

        这条不是顺手加的：`READONLY_ROLES` 把运维工程师算进去了，
        而"只读"这件事必须在**接口层**成立，不能只靠菜单里没有那个页面。
        """
        self.client.force_login(self.ops_user)
        r = self.client.post("/api/v1/mes/work-orders/", {}, format="json")
        self.assertIn(r.status_code, (403, 405), r.content[:200])

    def test_db_check_is_get_not_post(self):
        """完整性检查是 GET —— 否则被只读角色规则挡掉（403）。

        这个形状是**被迫**的：`DenyReadonlyRoleWrites` 拦所有 POST，
        而运维工程师正好是只读角色。所以这条断言同时守两件事：
        端点用 GET、且运维工程师真的能触发它。
        """
        self.client.force_login(self.ops_user)
        r = self.client.get(DB_CHECK)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertIn("ok", r.json())


class OpsOverviewShapeTests(TestCase):
    """四个面板的数据必须真的取到（非空、非 None）。"""

    @classmethod
    def setUpTestData(cls):
        cls.user = make_user("qa_ops_shape", role="系统管理员")

    def setUp(self):
        # 迁移缓存是**进程级**的，跨用例会串（测试库各建各的）。
        # 不清的话，第二条用例可能读到上一条用例那个库的结果而假绿。
        ops._mig_cache.update({"ts": 0.0, "value": None})
        self.client.force_login(self.user)

    def test_overview_payload_has_all_panels(self):
        r = self.client.get(OVERVIEW)
        self.assertEqual(r.status_code, 200, r.content[:400])
        d = r.json()
        for key in ("host", "self", "db", "checks", "external", "notes",
                    "generated_at", "elapsed_ms"):
            self.assertIn(key, d, f"overview 少了 {key}")

    def test_cpu_and_memory_are_real_numbers(self):
        d = self.client.get(OVERVIEW).json()
        self.assertGreaterEqual(d["host"]["cpu"]["cores_logical"], 1)
        self.assertGreater(d["host"]["memory"]["total_gb"], 0)
        self.assertIsInstance(d["host"]["disks"], list)

    def test_self_process_is_this_process(self):
        import os

        d = self.client.get(OVERVIEW).json()
        self.assertEqual(d["self"]["pid"], os.getpid(),
                         "本服务面板报的必须是跑测试的这个进程")

    def test_db_snapshot_is_sqlite_and_has_size(self):
        """⚠ 测试库是**内存库**（Django 测试默认），文件大小必然是 0。

        所以这里判的是"页数非 0"（内存库照样有页），只有跑在真实文件库上
        才追加判 size>0 —— 不然这条断言会把"环境差异"当成"代码 bug"，
        而它本来是想抓"path 口径变了导致整块取不到数"。
        """
        import os

        d = self.client.get(OVERVIEW).json()
        db = d["db"]
        self.assertTrue(db["supported"], db)
        self.assertGreater(db["page_count"], 0, "页数取不到（PRAGMA 口径变了？）")
        self.assertGreater(db["tables"], 0)
        if db["path"] and os.path.exists(db["path"]):
            self.assertGreater(db["size_mb"], 0, "库文件存在却量出 0 字节")
        # 测试库是刚迁移出来的，不该有待跑迁移
        self.assertEqual(db["pending_migrations"], 0, db["pending_migrations"])

    def test_checks_contain_the_three_fixed_items(self):
        d = self.client.get(OVERVIEW).json()
        keys = {c["key"] for c in d["checks"]}
        self.assertTrue({"self", "db", "disk"} <= keys, keys)

    def test_processes_endpoint_respects_limit(self):
        r = self.client.get(PROCESSES, {"limit": 3})
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertLessEqual(len(r.json()["items"]), 3)


class OpsDependencyMissingTests(TestCase):
    """缺 psutil 时必须是 **503 + 安装命令**，不是 500「请联系管理员」。

    这就是 2026-10-26 排产事故的守卫搬到运维页上：
    代码没错、只是解释器里没装，所以必须"说人话"。
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = make_user("qa_ops_dep", role="系统管理员")

    def setUp(self):
        self.client.force_login(self.user)

    def test_missing_psutil_returns_503_with_install_hint(self):
        def boom(*a, **kw):
            raise DependencyUnavailable(
                '系统运维页的硬件资源采集需要 psutil，但运行本服务的 Python 环境'
                '没有安装它。请在**运行本服务的那个 Python** 下执行：'
                'pip install "psutil==7.2.2"')

        with mock.patch("common.ops.require_module", side_effect=boom):
            r = self.client.get(OVERVIEW)

        self.assertEqual(r.status_code, 503, r.content[:400])
        msg = r.json()["message"]
        self.assertIn("psutil", msg)
        self.assertIn("pip install", msg)
        self.assertNotIn("服务器内部错误", msg,
                         "缺依赖被说成『联系管理员』—— 用户除了等没有动作可做")


class OpsHonestyTests(TestCase):
    """第一次采样必须给 null（界面显示 —），**不许**给 0。

    这条最容易在"优化体验"时被改坏：有人觉得"第一屏空着难看"，
    就把 None 改成 0 —— 而 0 的含义是"系统完全空闲"，是**编出来的结论**。
    """

    def setUp(self):
        # 两个模块级缓存是"上一次采样"，跨用例必须清，否则第二条用例拿到的是基准
        ops._io_cache.update({"ts": 0.0, "disk": None, "net": None})
        ops._proc_cache.update({"ts": 0.0, "cpu": {}})
        ops._probe_cache.update({"ts": 0.0, "items": []})
        ops._mig_cache.update({"ts": 0.0, "value": None})

    def _fake_psutil(self):
        class _IO:
            def __init__(self, r, w):
                self.read_bytes, self.write_bytes = r, w

        class _Net:
            def __init__(self, s, r):
                self.bytes_sent, self.bytes_recv = s, r

        class Fake:
            CONN_LISTEN = "LISTEN"
            OS_PLATFORM = "test"
            OS_RELEASE_PLATFORM = "test"

            def __init__(self):
                self.disk_total = 0
                self.net_total = 0

            def cpu_count(self, logical=True):
                return 4

            def cpu_percent(self, interval=None, percpu=False):
                return [10.0, 20.0, 0.0, 0.0] if percpu else 10.0

            def getloadavg(self):
                return (0.5, 0.4, 0.3)

            def virtual_memory(self):
                g = 1024 ** 3
                return SimpleNamespace(total=8 * g, used=4 * g,
                                       available=4 * g, percent=50.0)

            def swap_memory(self):
                return SimpleNamespace(total=0, used=0, percent=0.0)

            def disk_partitions(self, all=False):
                return [SimpleNamespace(mountpoint="/", fstype="ext4")]

            def disk_usage(self, m):
                g = 1024 ** 3
                return SimpleNamespace(total=100 * g, used=50 * g,
                                       free=50 * g, percent=50.0)

            def disk_io_counters(self):
                self.disk_total += 4096
                return _IO(self.disk_total, self.disk_total)

            def net_io_counters(self):
                self.net_total += 8192
                return _Net(self.net_total, self.net_total)

            def net_connections(self, kind="inet"):
                return []

            def boot_time(self):
                return time.time() - 3600

        return Fake()

    def test_first_sample_has_no_rate_second_has(self):
        fake = self._fake_psutil()
        first = ops.host_snapshot(ps=fake)
        self.assertIsNone(first["disk_io"]["write_bps"],
                          "第一次采样没有基准，速率必须是 None（界面显示 —），不是 0")
        self.assertIsNone(first["net_io"]["recv_bps"])

        time.sleep(0.05)                     # 制造一点时间差，才有非 0 速率
        second = ops.host_snapshot(ps=fake)
        self.assertIsNotNone(second["disk_io"]["write_bps"])
        self.assertGreater(second["disk_io"]["write_bps"], 0)

    def test_top_processes_cpu_is_none_on_first_sample(self):
        """进程 CPU% 同理：第一次没有基准。

        ⚠ 采集是**两段式**（2026-10-26 实测后改的）：第一段只读廉价字段排序，
        第二段才对前 N 个补 `num_threads` / `cpu_times`。
        所以假 psutil 必须同时实现 `process_iter` 与 `Process(pid)` 两个入口 ——
        只实现前者的桩会让第二段静默跳过（线程数与 CPU% 全是 None），
        而测试还以为"第一次采样本来就没有"。
        """

        class _NoSuchProcess(Exception):
            pass

        class _AccessDenied(Exception):
            pass

        class _ZombieProcess(Exception):
            pass

        class Proc:
            def __init__(self, pid, rss):
                self.pid = pid
                self.info = {"pid": pid, "name": "fakeproc", "username": "qa",
                             "memory_info": SimpleNamespace(rss=rss)}

            def num_threads(self):
                return 3

            def cpu_times(self):
                return SimpleNamespace(user=1.0, system=1.0)

        class FakePs:
            NoSuchProcess = _NoSuchProcess
            AccessDenied = _AccessDenied
            ZombieProcess = _ZombieProcess

            def cpu_count(self, logical=True):
                return 4

            def process_iter(self, attrs):
                return [Proc(424242, 10 * 1024 * 1024)]

            def Process(self, pid):
                return Proc(pid, 10 * 1024 * 1024)

        out = ops.top_processes(limit=5, ps=FakePs())
        self.assertEqual(out["total"], 1)
        row = out["items"][0]
        # 第二段必须真的跑到了：线程数有值（否则说明只实现了第一段）
        self.assertEqual(row["threads"], 3, "第二段没取线程数（两段式断了一半）")
        self.assertIsNone(row["cpu_percent"],
                          "第一次采样 CPU% 必须是 None，显示 0 会让人以为系统很闲")
        self.assertIn("elapsed_ms", out, "慢接口必须回传耗时，否则用户只会觉得页面卡")


class OpsExternalProbeTests(TestCase):
    """外部探测：地址取自开放平台配置，且结果有 TTL 缓存。"""

    def setUp(self):
        ops._probe_cache.update({"ts": 0.0, "items": []})

    def test_no_config_means_no_targets(self):
        """演示库没有网关/北向系统时不编靶子，items 为空。"""
        self.assertEqual(ops.external_targets(), [])
        out = ops.external_checks()
        self.assertEqual(out["items"], [])
        self.assertFalse(out["cached"])

    def test_second_call_is_served_from_cache(self):
        out1 = ops.external_checks()
        out2 = ops.external_checks()
        self.assertFalse(out1["cached"])
        self.assertTrue(out2["cached"],
                        "每 10 秒刷新都重新探测会拖住页面（TTL 就是为这个）")

    def test_gateway_and_northbound_become_targets(self):
        from openplatform.models import Gateway, NorthboundSystem

        Gateway.objects.create(code="QA-GW", name="QA 网关",
                               host="127.0.0.1", port=9)
        NorthboundSystem.objects.create(code="QA-NB", name="QA 北向",
                                        base_url="http://127.0.0.1:9/api",
                                        timeout_seconds=1)
        targets = ops.external_targets()
        kinds = {t["kind"] for t in targets}
        self.assertEqual(kinds, {"tcp", "http"})
        # 北向系统的超时要被**截断**：对端配 30 秒也不能让面板等 30 秒
        http = [t for t in targets if t["kind"] == "http"][0]
        self.assertLessEqual(http["timeout"], 3.0)
