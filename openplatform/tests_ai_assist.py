"""AI 助手 P0 场景守卫（2026-11-21）

守三件会出事的东西：
  1. 车间数据范围不能被 AI 查询捅穿；
  2. 模型输出必须过白名单 / 主键校验，错了也不能污染数据；
  3. AI 失败时接口降级（返回数据，不返回 502）。
"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from common.models import UserWorkshop, current_workshops
from mdm.models import Product
from mes.models import DispatchList, QualityRecord, WorkOrder
from om.models import Customer, SalesOrder
from openplatform.adapters import IntegrationError
from openplatform.models import AiProvider

User = get_user_model()


def make_wo(wo_no, workshop):
    """建一张工单 + 它在指定车间的派工单。

    为什么要两行：工单没有 workshop 字段了（见 mes/scoping.py），
    车间归属只来自派工单 —— 这正是 AI 查数必须走 visible_work_orders() 的原因。
    """
    # 成品必须有袋型 category（CHECK product_finished_has_category）
    product = Product.objects.create(code="P-" + wo_no, name="测试产品-" + wo_no,
                                     category="roll")
    customer = Customer.objects.create(code="C-" + wo_no, name="测试客户-" + wo_no)
    order = SalesOrder.objects.create(
        order_no="SO-" + wo_no, customer=customer, product=product,
        total_qty=10, delivery_date="2026-12-31")
    wo = WorkOrder.objects.create(wo_no=wo_no, sales_order=order,
                                  product=product, plan_qty=10)
    DispatchList.objects.create(dispatch_no="D-" + wo_no, work_order=wo,
                                workshop=workshop, plan_qty=10)
    return wo


class AiAssistUnitTests(TestCase):
    """纯函数层：意图、白名单、主键校验。不需要请求上下文。"""

    def test_intent_detection_priority(self):
        from openplatform.ai_assist import detect_intent
        # "查库存" 里同时有"查"和"库存"，必须命中 inventory
        self.assertEqual(detect_intent("查库存物料编码")[0], "inventory")
        self.assertEqual(detect_intent("机台状态怎么样")[0], "machine")
        self.assertEqual(detect_intent("今天天气如何"), (None, None))

    def test_defect_whitelist_blocks_hallucinated_code(self):
        from openplatform.ai_assist import parse_defect_answer
        codes = ["STITCH_SKIP", "LEAK"]
        # 模型编了一个不存在的代码 -> 必须挡掉
        self.assertEqual(parse_defect_answer("WRONG_CODE", codes)[0], "")
        # 模型给正确代码（可能带引号/解释）-> 取出来
        self.assertEqual(parse_defect_answer('"STITCH_SKIP"', codes)[0], "STITCH_SKIP")
        self.assertEqual(parse_defect_answer("none", codes)[0], "")
        self.assertEqual(parse_defect_answer("", codes)[0], "")

    def test_key_present_guard(self):
        from openplatform.ai_assist import assert_key_present
        rows = [{"wo_no": "WO-123"}, {"wo_no": "WO-456"}]
        self.assertTrue(assert_key_present("WO-123 延期了", rows, "wo_no"))
        # 模型说了一句话但没带任何单号 -> 不许展示
        self.assertFalse(assert_key_present("有几张工单延期了", rows, "wo_no"))


@override_settings(ROOT_URLCONF="config.urls")
class AiQueryScopeTests(TestCase):
    """车间范围：A1 查数必须只返回当前用户可见车间的数据。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="ai_scope", password="pw")
        self.client.force_authenticate(self.user)
        make_wo("WO-BAG", "bag")
        make_wo("WO-PRINT", "print")

    def test_query_respects_workshop_scope(self):
        """显式授权 bag 的用户查工单，不能看到 print 车间的单。"""
        UserWorkshop.objects.create(user=self.user, workshop="bag")
        # middleware 每个请求都会 set/reset ContextVar，且 force_authenticate
        # 在其中途才生效 —— 直接 set 会被 middleware 覆盖。
        # 所以 patch middleware 的解析函数（测的是"经过 middleware 的完整链路"）。
        with patch("common.middleware.resolve_workshops", return_value={"bag"}):
            resp = self.client.post("/api/v1/open/ai-assist/query/",
                                    {"question": "查工单", "request_id": "scope-1"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.data
        self.assertEqual(data["intent"], "work_order")
        nos = [r["wo_no"] for r in data["rows"]]
        self.assertIn("WO-BAG", nos)
        self.assertNotIn("WO-PRINT", nos)

    def test_unknown_intent_does_not_call_model(self):
        """听不懂的问题不调用模型：不花钱，也不自由发挥。"""
        with patch("openplatform.ai_assist.ask") as ask:
            resp = self.client.post("/api/v1/open/ai-assist/query/",
                                    {"question": "今天天气", "request_id": "scope-2"},
                                    format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["degraded"])
        self.assertEqual(resp.data["rows"], [])
        ask.assert_not_called()

    def test_no_provider_hint_names_real_cause(self):
        """没配模型时提示要说"没配服务"，不许误报"模型答错"。"""
        with patch("common.middleware.resolve_workshops", return_value={"bag"}), \
             patch("openplatform.ai_assist.default_provider", return_value=None), \
             patch("openplatform.ai_assist.ask") as ask:
            resp = self.client.post("/api/v1/open/ai-assist/query/",
                                    {"question": "查工单", "request_id": "scope-3"},
                                    format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["degraded"])
        self.assertIn("尚未配置 AI 服务", resp.data["hint"])
        self.assertNotIn("没有可核对", resp.data["hint"])
        ask.assert_not_called()


@override_settings(ROOT_URLCONF="config.urls")
class AiDegradeTests(TestCase):
    """失败降级：模型/服务出问题时，数据段必须在，接口不能 502。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="ai_degrade", password="pw",
                                             is_superuser=True, is_staff=True)
        self.client.force_authenticate(self.user)
        self.provider = AiProvider.objects.create(
            name="test-llm", is_default=True, enabled=True,
            base_url="http://127.0.0.1:1/v1", model_name="m", api_key="k")
        make_wo("WO-OK", "bag")

    @patch("common.middleware.resolve_workshops", return_value=None)  # 超管不限
    @patch("openplatform.ai_assist.ask",
           side_effect=IntegrationError("连接失败"))
    def test_model_error_degrades_with_rows(self, ask, _scope):
        resp = self.client.post("/api/v1/open/ai-assist/query/",
                                {"question": "查工单", "request_id": "deg-1"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["degraded"])
        self.assertEqual(resp.data["answer"], "")
        self.assertEqual(len(resp.data["rows"]), 1)  # 数据仍在

    @patch("common.middleware.resolve_workshops", return_value=None)
    @patch("openplatform.ai_assist.ask",
           return_value=(200, {"text": "WO-OK 一切正常"}))
    def test_good_answer_kept(self, ask, _scope):
        resp = self.client.post("/api/v1/open/ai-assist/query/",
                                {"question": "查工单", "request_id": "deg-2"}, format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.data["degraded"])
        self.assertIn("WO-OK", resp.data["answer"])


@override_settings(ROOT_URLCONF="config.urls")
class AiQcDefectTests(TestCase):
    """A2：无历史代码 / 无默认模型时必须明确降级，不调用模型。"""

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="ai_qc", password="pw")
        self.client.force_authenticate(self.user)

    def test_no_history_codes_degrades(self):
        with patch("openplatform.ai_assist.ask") as ask:
            resp = self.client.post("/api/v1/open/ai-assist/qc-defect/",
                                    {"description": "跳针", "request_id": "qc-1"},
                                    format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.data["degraded"])
        self.assertEqual(resp.data["code"], "")
        ask.assert_not_called()

    def test_ai_suggestion_does_not_write_record(self):
        """AI 只给建议，绝不写 QualityRecord。"""
        wo = make_wo("WO-QC", "bag")
        QualityRecord.objects.create(work_order=wo, defect_code="STITCH_SKIP",
                                     qc_type="ipqc", result="fail")
        AiProvider.objects.create(name="llm", is_default=True, enabled=True,
                                  base_url="http://x/v1", model_name="m", api_key="k")
        before = QualityRecord.objects.count()
        with patch("openplatform.ai_assist.ask",
                   return_value=(200, {"text": "STITCH_SKIP"})):
            resp = self.client.post("/api/v1/open/ai-assist/qc-defect/",
                                    {"description": "袋口跳针", "request_id": "qc-2"},
                                    format="json")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["code"], "STITCH_SKIP")
        self.assertEqual(QualityRecord.objects.count(), before)
