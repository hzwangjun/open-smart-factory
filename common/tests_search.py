"""通用搜索（common/search.py）的回归测试。

这一层的价值不在"能搜到"，而在**四种"看起来搜了、其实没搜"**的情形：

  ① 空 kw 把结果清空 —— 用户一进页面就是空列表，会以为数据丢了
  ② 纯数字 kw 只命中文本、不命中主键 —— 用户拿着 ID 搜不到那条记录
  ③ 指定字段时静默忽略未知字段 —— 用户以为"按工单号搜的"，
     实际搜的是所有字段，结果里混进不相干的行，且没有任何提示
  ④ 非数字的 ID 搜索变成 500 —— 错误码指向"服务端有 bug"，
     真相只是"这个字符串不是数字"

前四条对应 `apply_search` 的规则 1/4/5/2，第 5、6、7 条覆盖端到端与字段清单接口。

用 om 的销售订单做端到端：它有"文本字段 + 外键字段（客户）"两种路径，
最能代表真实列表页；其余 16 处的接线由各 app 自己的测试兜（本文件不重复造数）。
"""

from django.test import TestCase

from common.search import (MAX_FIELD_KEY, SEARCH_ID, apply_search,
                           apply_search_rows, search_fields_payload)
from common.tests import make_user
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

ORDERS = "/api/v1/om/orders/"
FIELDS_URL = "/api/v1/common/search-fields/"


def req(**params):
    """造一个带 query_params 的 DRF Request（纯函数级用例用）。

    为什么不直接 new 一个 dict：`apply_search` 读的是 `request.query_params`
    （DRF 的 QueryDict 包装），用一个假 dict 就测不到真实取值路径 ——
    比如空值 `?kw=` 在 QueryDict 里是空串而不是 None。
    """
    django_req = APIRequestFactory().get("/", params)
    return Request(django_req)


class ApplySearchUnitTests(TestCase):
    """纯函数级：不经过 HTTP，把 4 条规则逐条钉住。"""

    def setUp(self):
        from mdm.models import Product
        from om.models import Customer, SalesOrder

        # 夹具里的文字**刻意不含数字**（编码 QA-SEARCH-*，客户名 甲/乙）：
        # 这样 "kw=主键" 只可能是主键命中，不会顺带被某个文本字段模糊命中，
        # 用例才测得住"主键搜索真的生效了"。含数字的夹具会让这类断言
        # 即使规则写错也能通过（假绿）。
        self.product = Product.objects.create(
            code="QA-SEARCH-P", name="QA 搜索产品", workshop="", category="vest")
        self.customer_a = Customer.objects.create(
            code="QA-CUST-A", name="QA 客户甲")
        self.customer_b = Customer.objects.create(
            code="QA-CUST-B", name="QA 客户乙")
        self.order_a = SalesOrder.objects.create(
            order_no="QA-SO-SEARCH-A", customer=self.customer_a,
            product=self.product, total_qty=100, delivery_date="2030-01-01")
        self.order_b = SalesOrder.objects.create(
            order_no="QA-SO-SEARCH-B", customer=self.customer_b,
            product=self.product, total_qty=100, delivery_date="2030-01-01")

        self.fields = {
            "order_no": ("order_no", "订单号"),
            "customer": ("customer__name", "客户名称"),
            "customer_code": ("customer__code", "客户编码"),
        }

    def _apply(self, qs=None, **params):
        from om.models import SalesOrder
        return apply_search(qs if qs is not None else SalesOrder.objects.all(),
                            req(**params), self.fields)

    # ---------- 规则 1：空 kw ----------
    def test_empty_kw_keeps_everything(self):
        """空 kw 必须原样返回：**不许**变成"全不匹配"。

        这是最容易写错的一条 —— `if kw: qs.filter(...)` 与
        `qs.filter(q)` 的差别在正常页面上看不出来，
        但只要 kw 是空串，后者会让整页空掉。
        """
        total = self._apply()[0].count()
        self.assertEqual(total, 2)
        # 显式给一个空串（前端清空搜索框时会发 ?kw=）
        self.assertEqual(self._apply(kw="")[0].count(), 2)
        self.assertEqual(self._apply()[1], "")

    # ---------- 规则 4：不指定字段 → 白名单整组 + 主键 ----------
    def test_all_fields_matches_text_and_primary_key(self):
        """不指定字段时：文本命中**和**主键命中都要出现（OR，不是 AND）。"""
        # ① 纯文本照旧命中
        rows, _ = self._apply(kw="SEARCH-A")
        self.assertEqual([r.pk for r in rows], [self.order_a.pk])

        # ② 纯数字（只有主键可能是这个值）也要命中
        pk_only = str(self.order_b.pk)
        rows, applied = self._apply(kw=pk_only)
        self.assertEqual([r.pk for r in rows], [self.order_b.pk])
        # 规则 4 生效时 applied_field 是空串（含义：没有指定某一个字段）
        self.assertEqual(applied, "")

    # ---------- 规则 2：按主键搜 ----------
    def test_id_field_returns_exactly_one_row(self):
        rows, applied = self._apply(kw=str(self.order_b.pk), kw_field=SEARCH_ID)
        self.assertEqual([r.pk for r in rows], [self.order_b.pk])
        # applied_field 要让调用方知道"生效的是 ID 规则"（前端据此提示）
        self.assertEqual(applied, SEARCH_ID)

    def test_id_field_with_non_numeric_kw_returns_empty_not_error(self):
        """非数字 ID → 空结果，不是 500、也不是 400。

        用户在搜索框里敲到一半（"12a"）时弹红条是打断操作；
        "暂时没结果"才符合预期。
        """
        rows, applied = self._apply(kw="QA-SO", kw_field=SEARCH_ID)
        self.assertEqual(list(rows), [])
        self.assertEqual(applied, SEARCH_ID)

    def test_id_field_with_superscript_digit_is_not_500(self):
        """"²" 这类 isdigit 为 True 但 int() 会炸的字符，必须走空结果分支。

        这条钉的是 `_is_pk_text` 用 isdecimal 而不是 isdigit ——
        用 isdigit 时这里会抛 ValueError → 500。
        """
        rows, _ = self._apply(kw="²", kw_field=SEARCH_ID)
        self.assertEqual(list(rows), [])

    # ---------- 规则 3：指定字段 ----------
    def test_single_field_only_matches_that_field(self):
        """只在**其它**字段出现的词，指定字段后必须搜不到。

        "客户甲" 只出现在客户名里：
          · 不指定字段 → 命中（客户名属于全字段搜索）
          · 指定 order_no → **不命中**（订单号里没有这个词）
        第二条断言是这条规则的灵魂：不这么测，"指定字段"其实没生效也看不出来。
        """
        kw = "客户甲"
        self.assertEqual([r.pk for r in self._apply(kw=kw)[0]], [self.order_a.pk])
        self.assertEqual(list(self._apply(kw=kw, kw_field="order_no")[0]), [])

        # 指定到正确的字段则命中
        self.assertEqual([r.pk for r in self._apply(kw=kw, kw_field="customer")[0]],
                         [self.order_a.pk])

    # ---------- `=` 前缀：精确匹配 ----------
    def test_equals_prefix_is_exact_not_literal(self):
        """`=` 开头 = 整串相等；**`=` 本身不参与匹配**。

        两个都要钉：
          · 精确命中完全相同的那条；
          · 只给前半截（`=SEARCH`）时**0 条** —— 如果 `=` 被当成普通字符，
            或者精确退化成"包含"，这里都会返回 2 条。
        """
        rows, _ = self._apply(kw="=QA-SO-SEARCH-A")
        self.assertEqual([r.pk for r in rows], [self.order_a.pk])
        rows, _ = self._apply(kw="=SEARCH")          # 精确下不完整 = 不命中
        self.assertEqual(list(rows), [])
        rows, _ = self._apply(kw="=qa-so-search-b")  # 精确也是大小写不敏感
        self.assertEqual([r.pk for r in rows], [self.order_b.pk])

    def test_single_equals_is_treated_as_no_search(self):
        """只打一个 `=`：剥完是空串 → 等同于没搜（返回全部）。

        不能把它当成"精确匹配空串"——那会搜出所有字段为空的行，
        用户敲一个符号就把列表换成了另一批数据。
        """
        self.assertEqual(self._apply(kw="=")[0].count(), 2)

    # ---------- 规则 5：未知字段 ----------
    def test_unknown_field_raises_validation_error(self):
        """未知 kw_field 必须 400（ValidationError），**不许静默忽略**。

        静默忽略的后果：接口返回全字段搜索的结果，用户以为"按这个字段搜的"，
        看到一堆不相干的行却找不到原因。
        """
        with self.assertRaises(ValidationError) as ctx:
            self._apply(kw="A", kw_field="remark")
        self.assertIn("remark", str(ctx.exception.detail))

    def test_too_long_field_key_is_rejected(self):
        """超长 key 直接拒（不是拿去查白名单）：错误信息能说清"太长了"。"""
        with self.assertRaises(ValidationError):
            self._apply(kw="A", kw_field="x" * (MAX_FIELD_KEY + 1))


class ApplySearchRowsTests(TestCase):
    """"不是 queryset"的列表（/mdm/enums 那种内存行）同款规则。"""

    FIELDS = {"code": ("code", "编码"), "label": ("label", "名称")}
    ROWS = [{"code": "vest", "label": "背心袋"},
            {"code": "composite", "label": "复合袋"}]

    def test_all_fields_and_single_field(self):
        self.assertEqual(len(apply_search_rows(self.ROWS, req(kw="袋"), self.FIELDS)), 2)
        only = apply_search_rows(self.ROWS, req(kw="vest", kw_field="code"), self.FIELDS)
        self.assertEqual([r["code"] for r in only], ["vest"])
        # 只在 code 里出现的词，按 label 搜应该搜不到
        self.assertEqual(
            apply_search_rows(self.ROWS, req(kw="vest", kw_field="label"), self.FIELDS), [])

    def test_id_on_memory_rows_is_rejected(self):
        """内存行没有主键：选 ID 要明确报错，而不是假装搜了。"""
        with self.assertRaises(ValidationError):
            apply_search_rows(self.ROWS, req(kw="1", kw_field=SEARCH_ID), self.FIELDS)


class SalesOrderSearchApiTests(TestCase):
    """端到端：真实视图 + 真实路由 + 真实分页。

    不复用 WorldMixin：那套夹具的客户编码是 crc32 生成的**含数字**字符串，
    会用"kw=主键"的用例产生假命中（数字恰好出现在客户编码里），
    测不出"主键搜索到底有没有生效"。这里自建一套**纯字母**夹具，
    断言才有意义（少量重复造数，换来断言可信）。
    """

    @classmethod
    def setUpTestData(cls):
        from mdm.models import Product
        from om.models import Customer, SalesOrder

        cls.product = Product.objects.create(
            code="QA-SEARCH-P", name="QA 搜索产品", workshop="", category="vest")
        cls.cust_a = Customer.objects.create(code="QA-CUST-A", name="QA 客户甲")
        cls.cust_b = Customer.objects.create(code="QA-CUST-B", name="QA 客户乙")
        cls.order_a = SalesOrder.objects.create(
            order_no="QA-SO-AAA", customer=cls.cust_a, product=cls.product,
            total_qty=100, delivery_date="2030-01-01")
        cls.order_b = SalesOrder.objects.create(
            order_no="QA-SO-BBB", customer=cls.cust_b, product=cls.product,
            total_qty=100, delivery_date="2030-01-01")
        cls.user = make_user("qa_search_user", role="生产主管")

    def setUp(self):
        self.client.force_login(self.user)

    def _get(self, **params):
        r = self.client.get(ORDERS, params)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def test_empty_kw_returns_all_rows(self):
        """空 kw：条数 = 不带 kw 的条数（分页 count 也要一致）。"""
        base = self._get()["count"]
        self.assertEqual(base, 2)
        self.assertEqual(self._get(kw="")["count"], base)

    def test_default_search_hits_text(self):
        body = self._get(kw="QA-SO-AAA")
        self.assertEqual([r["order_no"] for r in body["results"]], ["QA-SO-AAA"])

    def test_default_search_hits_primary_key(self):
        """不指定字段时，纯数字 kw 能命中主键 —— 本次新增的能力。

        先证明这个数字**不在任何文本字段里**（三个字段各查一次都是 0），
        再证明不带 kw_field 能把它捞出来。少了前半段，
        这条用例在"主键没并进 Q"时也可能因为文本恰好命中而假绿。

        ⚠ 2026-10-26：`customer_code` 已从白名单移除（列表上没有这一列，
        见 HiddenColumnNotSearchableTests），所以这里只探剩下的三个字段。
        """
        target = self.order_b
        pk = str(target.pk)
        for f in ("order_no", "customer", "product"):
            self.assertEqual(self._get(kw=pk, kw_field=f)["count"], 0,
                             f"测试前提不成立：{pk} 出现在了 {f} 里")
        body = self._get(kw=pk)
        self.assertEqual([r["id"] for r in body["results"]], [target.pk])

    def test_kw_field_id_returns_one_row(self):
        target = self.order_a
        body = self._get(kw=str(target.pk), kw_field="id")
        self.assertEqual([r["id"] for r in body["results"]], [target.pk])

    def test_leading_zero_keyword_is_not_a_primary_key(self):
        """`006` 是编号写法，**不许**当成主键 6（2026-10-26 修）。

        这条以前是错的：`_is_pk_text("006")` 为 True → `int("006")`=6 →
        并上 `Q(pk=6)`，于是搜"006"会捞出一条编号毫无 006 的记录，
        而用户无法从结果里推断"系统拿它当 id 6 了"。
        判据：主键只认规范写法（`str(int(kw)) == kw`）。
        """
        target = self.order_b
        padded = "0" + str(target.pk)
        ids = [r["id"] for r in self._get(kw=padded)["results"]]
        self.assertNotIn(target.pk, ids,
                         f"搜 {padded} 时把主键 {target.pk} 也带出来了")
        # 反方向：规范写法仍然能按主键搜到（只砍前导零，不是砍掉主键搜索）
        ids_ok = [r["id"] for r in self._get(kw=str(target.pk))["results"]]
        self.assertIn(target.pk, ids_ok)

    def test_kw_field_id_non_numeric_is_empty_200(self):
        body = self._get(kw="QA-SO", kw_field="id")
        self.assertEqual(body["results"], [])
        self.assertEqual(body["count"], 0)

    def test_kw_field_single_field_scopes_the_search(self):
        """只搜订单号时，客户名里的词搜不到（全字段下能搜到）。"""
        # "客户甲" 只出现在客户名里
        self.assertEqual(self._get(kw="客户甲")["count"], 1)
        self.assertEqual(self._get(kw="客户甲", kw_field="order_no")["count"], 0)
        self.assertEqual(self._get(kw="客户甲", kw_field="customer")["count"], 1)

    def test_exact_prefix_returns_only_the_identical_row(self):
        """`=` 前缀走的是整串相等：端到端证明它没被当成普通字符。"""
        self.assertEqual(self._get(kw="QA-SO")["count"], 2)        # 模糊：两条
        self.assertEqual(self._get(kw="=QA-SO")["count"], 0)       # 精确：不完整
        body = self._get(kw="=QA-SO-AAA")
        self.assertEqual([r["order_no"] for r in body["results"]], ["QA-SO-AAA"])

    def test_exact_prefix_works_on_related_name_field(self):
        """精确匹配落在外键路径（客户名）上也要成立 —— 不是只对单号生效。"""
        body = self._get(kw="=QA 客户甲")
        self.assertEqual([r["id"] for r in body["results"]], [self.order_a.pk])

    def test_unknown_kw_field_is_400(self):
        r = self.client.get(ORDERS, {"kw": "QA", "kw_field": "remark"})
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_filters_still_work_with_search(self):
        """搜索不能把其它筛选参数挤掉（status 与 kw 并存）。"""
        body = self._get(kw="QA-SO", status="pending")
        self.assertEqual(body["count"], 2)
        self.assertTrue(all(r["status"] == "pending" for r in body["results"]))


class SearchFieldsApiTests(TestCase):
    """字段清单接口：下拉的选项来源。"""

    @classmethod
    def setUpTestData(cls):
        cls.user = make_user("qa_search_fields", role="生产主管")

    def setUp(self):
        self.client.force_login(self.user)

    def test_known_view_returns_id_first(self):
        r = self.client.get(FIELDS_URL, {"view": "orders"})
        self.assertEqual(r.status_code, 200, r.content[:300])
        body = r.json()
        self.assertEqual(body["view"], "orders")
        keys = [f["key"] for f in body["fields"]]
        # id 恒定第一：它是"按 ID 搜"的入口，混在业务字段中间会被当成普通字段
        self.assertEqual(keys[0], "id")
        # 白名单里的字段都要在，且都带中文名（前端直接拿去渲染，不再翻译）
        self.assertIn("order_no", keys)
        labels = {f["key"]: f["label"] for f in body["fields"]}
        self.assertEqual(labels["order_no"], "订单号")
        kinds = {f["key"]: f["kind"] for f in body["fields"]}
        self.assertEqual(kinds["id"], "id")
        self.assertEqual(kinds["order_no"], "text")

    def test_unknown_view_is_400(self):
        r = self.client.get(FIELDS_URL, {"view": "nope_not_a_page"})
        self.assertEqual(r.status_code, 400, r.content[:300])

    def test_missing_view_is_400(self):
        self.assertEqual(self.client.get(FIELDS_URL).status_code, 400)

    def test_registry_entries_are_consistent(self):
        """登记表里的每一项都能正常出清单（防"登记了但字段表是空的"）。"""
        from common.search import _load_registry

        for view in _load_registry():
            payload = search_fields_payload(view)
            self.assertEqual(payload["fields"][0]["key"], "id")
            # 至少有一个业务字段：只有 ID 的页面等于"没做指定字段搜索"
            self.assertGreater(len(payload["fields"]), 1, view)


class WorkOrderSearchScopeTests(TestCase):
    """白名单补齐后，"新加的字段确实能搜到"必须被钉住。

    为什么单独一组：白名单从 1 个字段扩到 5 个，是本轮**唯一**改变
    搜索结果范围的动作。如果只改字典不改测试，下次有人删掉某个字段，
    表现是"这单明明有，却搜不到"——这种 bug 在演示现场极难自证。
    所以这里用真实接口（/mes/work-orders/）证明：
      ① 原来能搜的（工单号）没变窄；
      ② 新增的（来源订单号 / 产品名称 / 班组）确实命中；
      ③ `=` 在工单页也是整串相等。
    """

    URL = "/api/v1/mes/work-orders/"

    @classmethod
    def setUpTestData(cls):
        from common.tests import make_customer, make_work_order
        from mdm.models import Product
        from om.models import SalesOrder

        cls.user = make_user("qa_search_wo", role="生产主管")
        cls.product = Product.objects.create(
            code="QA-WO-P", name="QA 无纺布袋", workshop="", category="vest")
        customer = make_customer("QA 工单客户", code="QA-CUST-W")
        order = SalesOrder.objects.create(
            order_no="QA-SO-WO-1", customer=customer, product=cls.product,
            total_qty=100, delivery_date="2030-01-01")
        # with_dispatch=False：这组用例只测搜索，不需要派工单（少了它，
        # 工单的"可见性"由角色决定而不是由派工单决定，本例用生产主管=不限车间）。
        cls.wo = make_work_order(order, "", plan_qty="100", team="QA乙班",
                                 wo_no="QA-WO-SEARCH-1", with_dispatch=False)

    def setUp(self):
        self.client.force_login(self.user)

    def _get(self, **params):
        r = self.client.get(self.URL, params)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def test_original_field_still_matches(self):
        """原来的字段（工单号）没有被换掉：改造不能是"加新的、丢旧的"。"""
        self.assertEqual(self._get(kw="QA-WO-SEARCH-1")["count"], 1)

    def test_new_field_product_name_hits(self):
        """新增"产品名称"后，用产品名能搜到这张工单（改造前搜不到）。"""
        body = self._get(kw="无纺布袋")
        self.assertIn(self.wo.wo_no, [r["wo_no"] for r in body["results"]])

    def test_new_field_source_order_no_hits(self):
        """新增"来源订单号"后，用销售订单号能搜到工单 —— 这是计划员最常用的路径。"""
        body = self._get(kw="QA-SO-WO-1")
        self.assertIn(self.wo.wo_no, [r["wo_no"] for r in body["results"]])

    def test_new_field_team_hits(self):
        body = self._get(kw="QA乙班")
        self.assertIn(self.wo.wo_no, [r["wo_no"] for r in body["results"]])

    def test_exact_prefix_on_work_order_no(self):
        self.assertEqual(self._get(kw="QA-WO-SEARCH")["count"], 1)   # 模糊命中
        self.assertEqual(self._get(kw="=QA-WO-SEARCH")["count"], 0)  # 精确：不完整
        self.assertEqual(self._get(kw="=QA-WO-SEARCH-1")["count"], 1)


class HiddenColumnNotSearchableTests(TestCase):
    """**看不见的列不许参与搜索**（2026-10-26 用户报的 bug 的守卫）。

    事故形状：工单页搜「006」，结果里混进 3 张工单号与 006 无关的单子。
    逐列核对后发现它们的**产品编码**是 `P-LJ-006` ---- 命中的是隐藏列
    （列表「产品」列只渲染产品名称，编码在界面上任何地方都看不见）。
    用户能得出的唯一结论是"搜索坏了"。

    判据（见 common/search.py 模块头）：**搜索范围 = 用户能看见的东西**。

    这里对三个踩过坑的页各钉一条：把关键字**只**放进"看不见的那一列"，
    断言一条都搜不到。这样以后谁再把 `product__code` / `customer__code`
    加回白名单，测试立刻红 —— 而不是等用户在演示现场发现。
    """

    @classmethod
    def setUpTestData(cls):
        from common.tests import make_customer
        from mdm.models import Product
        from om.models import SalesOrder

        cls.user = make_user("qa_hidden_col", role="系统管理员")
        # 关键字只放在 code 里；name / 单号 / 班组一律干净
        cls.product = Product.objects.create(
            code="QA-HID-006", name="QA 隐形列袋子", workshop="", category="vest")
        cls.customer = make_customer("QA 隐形客户", code="QA-CUST-006")
        cls.order = SalesOrder.objects.create(
            order_no="QA-SO-HID-1", customer=cls.customer, product=cls.product,
            total_qty=10, delivery_date="2030-01-01")

    def setUp(self):
        self.client.force_login(self.user)

    def _count(self, url, kw):
        r = self.client.get(url, {"kw": kw})
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()["count"]

    def test_workorder_matches_product_code_because_column_is_visible(self):
        """工单页**可以**按产品编码搜 —— 因为列表上已经加了「产品编码」列。

        这条与下面两条方向相反，是**同一个口径的另一半**：
        判断"某字段该不该参与搜索"不看它是不是编码，
        只看**它在列表上能不能被看见**。
          · 工单页：2026-10-26 加了「产品编码」列 → 该搜；
          · 订单页 / 路线页：没有这一列 → 不该搜。

        ⚠ 这两半必须成对存在：只留"不该搜"的那半，就会有人为了修搜索
        把能搜的字段也删掉（我上一轮干过，见 mes/views.py 的注释）；
        只留这一半，就会有人把编码偷偷塞回订单页。
        """
        from common.tests import make_work_order

        make_work_order(self.order, "", plan_qty="10", team="QA丙班",
                        wo_no="QA-WO-HID-1", with_dispatch=False)
        body = self.client.get("/api/v1/mes/work-orders/", {"kw": "006"}).json()
        self.assertEqual(body["count"], 1,
                         "工单页有「产品编码」列，按编码搜必须能命中")

    def test_sales_order_does_not_match_customer_or_product_code(self):
        """销售订单页：客户编码 / 产品编码都不该命中（列表只显示名称）。"""
        self.assertEqual(
            self._count(ORDERS, "006"), 0,
            "订单页搜 006 命中了客户/产品编码 —— 列表上没有这两列")

    def test_route_does_not_match_product_code(self):
        """工艺路线页：产品编码不该命中（列表只显示产品名称）。"""
        from mdm.models import ProcessRoute

        ProcessRoute.objects.create(code="QA-RT-HID", name="QA 隐形路线",
                                    product=self.product)
        self.assertEqual(
            self._count("/api/v1/mdm/routes/", "006"), 0,
            "路线页搜 006 命中了产品编码 —— 列表上没有产品编码列")

    def test_product_page_still_matches_its_own_code(self):
        """反方向：产品档案页**有**产品编码列，所以那一页必须还能按编码搜。

        只砍不补的"修复"是另一种坏：把口径统一成"谁都不搜编码"，
        产品页就再也搜不到 P-LJ-006 了 —— 而那一页编码是主展示列。
        这条断言保证"回收的是隐藏列，不是编码本身"。
        """
        self.assertEqual(self._count("/api/v1/mdm/products/", "006"), 1,
                         "产品档案页有编码列，必须仍能按编码搜到")


class DispatchWorkshopSearchTests(TestCase):
    """派工单的「车间」按**中文名**能搜到（库里存的是代码）。

    这是本轮唯一一个"值映射"字段：`DispatchList.workshop` 存 `flexo`，
    界面显示「柔印车间」。如果直接用 `workshop__icontains`，
    用户输入"柔印"永远 0 条 —— 白名单里有、搜不到，比没有更糟。
    所以 `mes/views.py` 用一个小函数把它翻成代码再 `__in`。
    这里钉三件事：中文能命中、代码也能命中、别的车间不会误命中。
    """

    URL = "/api/v1/mes/dispatches/"

    @classmethod
    def setUpTestData(cls):
        from common.enums import Workshop
        from common.tests import make_customer, make_work_order
        from mdm.models import Product
        from om.models import SalesOrder

        cls.user = make_user("qa_search_dp", role="生产主管")
        product = Product.objects.create(
            code="QA-DP-P", name="QA 派工产品", workshop="",
            category="vest")
        customer = make_customer("QA 派工客户", code="QA-CUST-D")
        order = SalesOrder.objects.create(
            order_no="QA-SO-DP-1", customer=customer, product=product,
            total_qty=100, delivery_date="2030-01-01")
        # 这张工单带一张 flexo 车间的派工单（make_work_order 顺手建机台+派工单）
        cls.wo = make_work_order(order, Workshop.FLEXO.value,
                                 wo_no="QA-WO-DP-1")
        from mes.models import DispatchList

        cls.dispatch = DispatchList.objects.get(work_order=cls.wo)

    def setUp(self):
        self.client.force_login(self.user)

    def _get(self, **params):
        r = self.client.get(self.URL, params)
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def test_workshop_by_chinese_label(self):
        body = self._get(kw="柔印")
        self.assertIn(self.dispatch.dispatch_no,
                      [r["dispatch_no"] for r in body["results"]])

    def test_workshop_by_code(self):
        body = self._get(kw="flexo")
        self.assertIn(self.dispatch.dispatch_no,
                      [r["dispatch_no"] for r in body["results"]])

    def test_other_workshop_does_not_match(self):
        """搜"制袋"不能命中柔印的派工单：映射必须**精确到车间**，
        否则一个恒真的 Q 会让所有行都出来（比搜不到更难发现）。"""
        body = self._get(kw="制袋")
        self.assertNotIn(self.dispatch.dispatch_no,
                         [r["dispatch_no"] for r in body["results"]])

    def test_dispatch_no_still_matches(self):
        """老字段（派工单号）没被换掉。"""
        body = self._get(kw=self.dispatch.dispatch_no)
        self.assertEqual([r["dispatch_no"] for r in body["results"]],
                         [self.dispatch.dispatch_no])
