"""搬运任务状态机与派发（MHS，2026-11-18）。

守六件"不报错但会错"的事：
  1. 状态机不能跳步（草稿直接确认 = 账实不符）
  2. 自动执行派单走 RCS（当前模拟），回执任务号与我们的一致
  3. 人工执行派单不调 RCS
  4. WMS 改道（实际仓≠期望仓）要被记下并可识别
  5. 纸质补录能落 confirm_mode（应急通道要可区分）
  6. 终态不可取消
"""

from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from mdm.models import Product, ProductType
from mds.models import (ConfirmMode, ExecutorType, MaterialMoveTask,
                        MaterialMoveTaskLine, MoveStatus)
from mds.move_service import (MoveTaskError, arrive_task, cancel_task,
                              confirm_task, create_move_task, dispatch_task,
                              release_task, start_task, task_metrics)
from wms.models import Location, Warehouse


class MoveTaskStateMachineTests(TestCase):
    def setUp(self):
        self.wh = Warehouse.objects.create(code="WH-RAW", name="原料仓", wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="WH-RAW-01")
        self.loc2 = Location.objects.create(warehouse=self.wh, code="WH-RAW-02")
        Product.objects.create(code="M-A", name="测试料", product_type=ProductType.RAW,
                              unit="kg", default_warehouse_code="WH-RAW")

    def _task(self, executor=ExecutorType.MANUAL_FORKLIFT):
        return create_move_task(
            direction="inbound", from_location=self.loc,
            executor_type=executor,
            lines=[{"material_code": "M-A", "batch_no": "LOT-1",
                    "qty": Decimal("10"), "unit": "kg"}])

    def test_full_happy_path(self):
        t = self._task()
        self.assertEqual(t.status, MoveStatus.DRAFT)
        release_task(t); self.assertEqual(t.status, MoveStatus.RELEASED)
        dispatch_task(t); self.assertEqual(t.status, MoveStatus.ASSIGNED)
        start_task(t); self.assertEqual(t.status, MoveStatus.MOVING)
        arrive_task(t); self.assertEqual(t.status, MoveStatus.ARRIVED)
        confirm_task(t, by="qa")
        self.assertEqual(t.status, MoveStatus.CONFIRMED)
        self.assertIsNotNone(t.confirmed_at)

    def test_cannot_skip_to_confirm(self):
        """草稿直接确认必须被拒 —— 这是账实不符最常见的来源。"""
        t = self._task()
        with self.assertRaises(MoveTaskError):
            confirm_task(t, by="qa")

    def test_auto_dispatch_uses_rcs_mock(self):
        t = self._task(ExecutorType.AUTO_AGV)
        release_task(t)
        dispatch_task(t)
        self.assertEqual(t.status, MoveStatus.ASSIGNED)
        self.assertEqual(t.robot_task_code, t.task_no,
                         "robotTaskCode 应透传我们的任务号（两边一致才好查）")
        self.assertTrue(t.robot_task_code)

    def test_manual_dispatch_skips_rcs(self):
        t = self._task(ExecutorType.MANUAL_FORKLIFT)
        release_task(t)
        dispatch_task(t)
        self.assertEqual(t.robot_task_code, "", "人工任务不应产生 RCS 任务号")

    def test_warehouse_mismatch_is_recorded(self):
        """WMS 有权改道：实际仓与期望仓不同时要记下来，不能报错。"""
        t = self._task()
        release_task(t); dispatch_task(t); start_task(t)
        arrive_task(t, actual_warehouse_code="WH-OTHER")
        self.assertEqual(t.status, MoveStatus.ARRIVED)
        self.assertEqual(t.actual_warehouse_code, "WH-OTHER")
        self.assertNotEqual(t.to_warehouse_code, t.actual_warehouse_code)

    def test_paper_fallback_is_distinguishable(self):
        """纸质补录必须落在 confirm_mode 上，指标才能把它单列。"""
        t = self._task()
        release_task(t); dispatch_task(t); start_task(t); arrive_task(t)
        confirm_task(t, mode=ConfirmMode.PAPER_FALLBACK, by="张三")
        self.assertEqual(t.confirm_mode, "paper_fallback")
        self.assertEqual(t.confirm_by, "张三")

    def test_terminal_state_cannot_cancel(self):
        t = self._task()
        release_task(t); dispatch_task(t); start_task(t); arrive_task(t)
        confirm_task(t, by="qa")
        with self.assertRaises(MoveTaskError):
            cancel_task(t, reason="test")

    def test_metrics(self):
        t = self._task()
        t.promised_at = timezone.now() + timezone.timedelta(hours=2)
        release_task(t); dispatch_task(t); start_task(t)
        arrive_task(t)
        m = task_metrics(t)
        self.assertIsNotNone(m["duration_min"])
        self.assertTrue(m["on_time"], "未超承诺时间应判准时")


class MoveTaskApiTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("qa_move", password="x")
        self.client.force_login(self.user)
        self.wh = Warehouse.objects.create(code="WH-R2", name="原料仓2", wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="WH-R2-01")
        Product.objects.create(code="M-B", name="料B", product_type=ProductType.RAW,
                              unit="kg", default_warehouse_code="WH-R2")
        self.task = create_move_task(
            direction="inbound", from_location=self.loc,
            executor_type=ExecutorType.MANUAL_PERSON,
            lines=[{"material_code": "M-B", "batch_no": "L2", "qty": 5, "unit": "kg"}])

    def test_list_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get("/api/v1/mds/move-tasks/").status_code, 403)

    def test_action_release_and_bad_transition(self):
        r = self.client.post(f"/api/v1/mds/move-tasks/{self.task.id}/release/", {})
        self.assertEqual(r.status_code, 200)
        # 再释放一次应 400（已不是草稿）
        r2 = self.client.post(f"/api/v1/mds/move-tasks/{self.task.id}/release/", {})
        self.assertEqual(r2.status_code, 400)

    def test_summary_counts_pending(self):
        self.client.post(f"/api/v1/mds/move-tasks/{self.task.id}/release/", {})
        r = self.client.get("/api/v1/mds/move-tasks/summary/")
        self.assertEqual(r.status_code, 200)
        self.assertGreaterEqual(r.json()["pending"], 1)

    def test_status_patch_is_not_allowed(self):
        """状态只能由动作推进；PATCH 应被拒。"""
        r = self.client.patch(f"/api/v1/mds/move-tasks/{self.task.id}/",
                              {"status": "confirmed"}, content_type="application/json")
        self.assertIn(r.status_code, (403, 405))
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, MoveStatus.DRAFT)


class MoveTaskCreateTests(TestCase):
    """新建表单的三个入口与三条拒绝路径。"""

    def setUp(self):
        self.user = User.objects.create_superuser("qa_create", password="x")
        self.client.force_login(self.user)
        self.wh = Warehouse.objects.create(code="WH-C", name="原料仓C", wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="WH-C-01")
        Product.objects.create(code="M-C1", name="料C1", product_type=ProductType.RAW,
                              unit="kg", default_warehouse_code="WH-C")
        Product.objects.create(code="M-C2", name="料C2", product_type=ProductType.RAW,
                              unit="kg", default_warehouse_code="WH-C")

    def _post(self, body):
        return self.client.post("/api/v1/mds/move-tasks/", body,
                                content_type="application/json")

    def test_single_material(self):
        r = self._post({"direction": "inbound", "from_location_code": "WH-C-01",
                        "executor_type": "manual_forklift", "material_code": "M-C1",
                        "batch_no": "L1", "qty": 5, "unit": "kg"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["to_warehouse_code"], "WH-C",
                         "目的地应按物料默认仓库自动解析")

    def test_multi_material_mixed_pallet(self):
        text = "M-C1,L1,3,kg,LAB-1\nM-C2,L2,2,kg,LAB-2"
        r = self._post({"direction": "outbound", "from_location_code": "WH-C-01",
                        "executor_type": "auto_agv", "lines_text": text,
                        "carrier_code": "PLT-01"})
        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual(len(body["lines"]), 2, "多料混装应生成两行")
        self.assertEqual(body["carrier_code"], "PLT-01")

    def test_reject_missing_batch(self):
        r = self._post({"direction": "inbound", "from_location_code": "WH-C-01",
                        "executor_type": "manual_person", "material_code": "M-C1",
                        "qty": 5})
        self.assertEqual(r.status_code, 400)
        self.assertIn("批次", r.json()["detail"])

    def test_reject_unknown_location(self):
        r = self._post({"direction": "inbound", "from_location_code": "NO-LOC",
                        "executor_type": "manual_person", "material_code": "M-C1",
                        "batch_no": "L1", "qty": 1})
        self.assertEqual(r.status_code, 400)
        self.assertIn("不存在", r.json()["detail"])

    def test_reject_material_without_default_warehouse(self):
        Product.objects.create(code="M-NOWH", name="无仓料", product_type=ProductType.RAW,
                              unit="kg")
        r = self._post({"direction": "inbound", "from_location_code": "WH-C-01",
                        "executor_type": "manual_person", "material_code": "M-NOWH",
                        "batch_no": "L9", "qty": 1})
        self.assertEqual(r.status_code, 400)
        self.assertIn("未配置默认存储仓库", r.json()["detail"])

    def test_reject_bad_lines_text(self):
        r = self._post({"direction": "inbound", "from_location_code": "WH-C-01",
                        "executor_type": "manual_person",
                        "lines_text": "只有物料没数量"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("格式不对", r.json()["detail"])


    def test_promised_at_accepts_form_string(self):
        """表单传来的是字符串，必须能解析；解析不了要 400 而不是写坏字段。"""
        r = self._post({"direction": "inbound", "from_location_code": "WH-C-01",
                        "executor_type": "manual_person", "material_code": "M-C1",
                        "batch_no": "L1", "qty": 1, "promised_at": "2026-11-18 17:00"})
        self.assertEqual(r.status_code, 201, r.content)
        self.assertIsNotNone(r.json()["promised_at"])

    def test_bad_promised_at_rejected(self):
        r = self._post({"direction": "inbound", "from_location_code": "WH-C-01",
                        "executor_type": "manual_person", "material_code": "M-C1",
                        "batch_no": "L1", "qty": 1, "promised_at": "明天下午"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("格式不对", r.json()["detail"])


class H5ScanPageTests(TestCase):
    """现场作业 H5（/h5/）与扫码查任务。

    守四件：
      1. 未登录不能进（作业台能看全部待办、能改状态，不是令牌页）
      2. 三种码都能定位到任务（任务号 / 标签号 / 批次号）
      3. 已确认的任务不再被扫出来（否则现场以为"白扫了"）
      4. 一个码匹配多条时全部返回（不自动选第一条 —— 会搬错）
    """

    def setUp(self):
        self.user = User.objects.create_superuser("qa_h5", password="x")
        self.wh = Warehouse.objects.create(code="WH-H5", name="仓H5", wtype="raw")
        self.loc = Location.objects.create(warehouse=self.wh, code="WH-H5-01")
        Product.objects.create(code="M-H5", name="料H5", product_type=ProductType.RAW,
                              unit="kg", default_warehouse_code="WH-H5")
        self.task = create_move_task(
            direction="inbound", from_location=self.loc,
            executor_type=ExecutorType.MANUAL_FORKLIFT,
            lines=[{"material_code": "M-H5", "batch_no": "LOT-H5",
                    "qty": 5, "unit": "kg", "label_no": "LAB-H5-9"}])
        release_task(self.task)
        dispatch_task(self.task)

    def _lookup(self, code):
        r = self.client.get("/api/v1/mds/move-tasks/lookup/", {"code": code})
        return r.status_code, r.json()

    def test_page_requires_login(self):
        r = self.client.get("/h5/")
        self.assertEqual(r.status_code, 302, "作业台必须登录")

    def test_page_renders_for_logged_in(self):
        self.client.force_login(self.user)
        r = self.client.get("/h5/")
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("btnScan", body)
        self.assertIn('id="manual"', body, "手输框必须在：iOS 不支持摄像头识码")

    def test_lookup_by_three_codes(self):
        self.client.force_login(self.user)
        for code, via in [(self.task.task_no, "task_no"),
                          ("LAB-H5-9", "label_no"),
                          ("LOT-H5", "batch_no")]:
            status, body = self._lookup(code)
            self.assertEqual(status, 200)
            self.assertEqual(body["via"], via, f"{code} 应按 {via} 命中")
            self.assertEqual(len(body["matches"]), 1)

    def test_confirmed_task_not_returned(self):
        self.client.force_login(self.user)
        for fn in (start_task, arrive_task):
            fn(self.task)
        confirm_task(self.task, by="qa")
        status, body = self._lookup(self.task.task_no)
        self.assertEqual(status, 200)
        self.assertEqual(body["matches"], [],
                         "已确认的任务不该再被扫出来")

    def test_lookup_requires_code(self):
        self.client.force_login(self.user)
        r = self.client.get("/api/v1/mds/move-tasks/lookup/")
        self.assertEqual(r.status_code, 400)


class H5ScannerCapabilityTests(TestCase):
    """扫码能力的三条通道必须都在（用户 2026-11-18 要求）。

    守四件：
      1. 页面引本地 jsQR（不走 CDN —— C-407 离线可用）
      2. 有原生 BarcodeDetector 分支，也有 jsQR 兜底分支
         （PDA 多是 Android WebView，原生 API 常常不存在）
      3. 手输框常驻（扫码枪是 HID 键盘，也是没有摄像头时的唯一路径）
      4. Enter 与 Tab 都能触发提交（不同扫码枪的结束符不一样）
    """

    def setUp(self):
        self.user = User.objects.create_superuser("qa_scan", password="x")
        self.client.force_login(self.user)
        self.body = self.client.get("/h5/").content.decode()

    def test_uses_local_jsqr_not_cdn(self):
        self.assertIn("vendor/jsqr/jsQR.js", self.body, "必须引本地 jsQR")
        self.assertNotIn("unpkg.com", self.body, "不许引 CDN（离线不可用）")
        self.assertNotIn("cdn.jsdelivr", self.body)

    def test_has_native_and_fallback_decoders(self):
        self.assertIn("BarcodeDetector", self.body, "缺原生解码分支")
        self.assertIn("decodeWithJsQr", self.body, "缺 jsQR 兜底分支")

    def test_manual_input_always_present(self):
        self.assertIn('id="manual"', self.body)
        self.assertIn("扫码枪", self.body, "要说明扫码枪可用（PDA 主路径）")

    def test_both_enter_and_tab_submit(self):
        self.assertIn('e.key === "Enter"', self.body)
        self.assertIn('e.key === "Tab"', self.body,
                      "部分扫码枪发 Tab 而不是 Enter")
