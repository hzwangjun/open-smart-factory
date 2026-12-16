"""公共层回归测试：scoped() 三态 / 车间授权链路 / 单号生成 / 超交率三层继承。

为什么第一个测 common
--------------------
规则 R0（``workshop=''`` 视为全厂共用，对任何车间可见）是**整个数据隔离的地基**：
mdm / om / mes / wms / dashboard 五个模块的车间过滤全部收敛到 ``common.scope.scoped()``。
一旦这里退化，所有模块同时失守，而且症状是"车间主任在列表页看到 0 条"这种不报错的问题，
最难在演示现场发现。所以先把它钉死。

同时本文件提供 ``WorldMixin`` 测试夹具，被 om / mes / wms / dashboard 的 tests.py 复用
（避免每个 app 各写一套造数逻辑导致口径不一致）。
每个 TestCase 都在自己的事务里跑（Django TestCase 默认回滚），
因此测试之间互不影响、不依赖执行顺序，也不依赖 seed_demo 种子数据。

车间授权链路（本文件同时覆盖，作为夹具可信的前提）：
    resolve_workshops(user)  ->  current_workshops (ContextVar)
        -> common.scope.scoped()
    上游授权来源有两处：dashboard.roles.ROLES 与 common.models.UserWorkshop，
    由 common.middleware.WorkshopScopeMiddleware 在每个请求开始时写入。
"""

import contextlib
import os
import time
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.test import Client, SimpleTestCase, TestCase, override_settings

from common.enums import Workshop
from common.middleware import resolve_workshops
from common.models import (UserWorkshop, current_workshops,
                            effective_over_delivery_rate, gen_no)
from common.repository import Repository
from common.scope import scoped, visible_workshop_choices, visible_workshops

# 车间目录语义：
#   flexo   —— 车间主任 / 机台长的授权车间
#   bag     —— "别人的车间"，用来验证越权防护
#   print   —— 第二个"别人的车间"，防"只挡住一个车间"的假过滤
FLEXO = Workshop.FLEXO.value
BAG = Workshop.BAG.value


def make_customer(name, code=None):
    """按名字取或建一个客户（测试夹具用）。

    为什么要有这个函数：客户从 V1.1 起是**外键**，各 app 的 tests.py 里原来
    直接写 `customer="QA 客户甲"` 的地方全都要换成客户对象。集中一个 helper，
    以后客户加必填字段时只改这一处。

    get_or_create 用 name 做键：测试里同一个客户名出现多次是常态
    （om / mes / dashboard 各自造单），重复建会撞 code 唯一约束。
    """
    from om.models import Customer

    if code is None:
        # 用 crc32 而不是内置 hash()：内置 hash 对字符串是**每个进程随机加盐**的
        # （PYTHONHASHSEED），同一个名字两次测试会得到不同编码，
        # 排查时对不上。crc32 是确定性的。
        import zlib

        code = f"QA-C{zlib.crc32(name.encode('utf-8')) % 100000:05d}"
    obj, _ = Customer.objects.get_or_create(
        code=code, defaults={"name": name, "contact": "测试联系人",
                             "phone": "TEST-PHONE-00", "address": "测试地址"})
    return obj
PRINT = Workshop.PRINT.value


# ============================================================
# 测试夹具
# ============================================================
def make_user(username, role=None, workshops=(), *, password="demo1234",
              superuser=False, staff=True):
    """建演示账号。role 传中文角色名（dashboard.roles.ROLES 的 key）。"""
    user = User.objects.create_user(username=username, password=password,
                                    is_staff=staff, is_superuser=superuser)
    if role:
        group, _ = Group.objects.get_or_create(name=role)
        user.groups.add(group)
    for ws in workshops:
        UserWorkshop.objects.create(user=user, workshop=ws)
    return user


@contextlib.contextmanager
def as_workshops(shops):
    """临时设定"当前可见车间"，测完自动还原。

    直接操作 ContextVar 而不走 HTTP，是为了把被测点收敛到 scoped() 本身；
    经过 HTTP 的端到端过滤在 om / mes / dashboard 的 tests.py 里覆盖。
    """
    token = current_workshops.set(shops)
    try:
        yield
    finally:
        current_workshops.reset(token)


class WorldMixin:
    """造一套最小可用的业务数据：flexo / bag / print 三个车间的产品 + 成品仓。"""

    @classmethod
    def setUpTestData(cls):
        from mdm.models import Machine, ProcessRoute, Product
        from om.models import SalesOrder
        from wms.models import Location, Warehouse

        # 夹具产品必须带 category：2026-10-18 起 mdm.Product 上有
        # CheckConstraint `product_finished_has_category`（成品必须有袋型）。
        # 那是**数据库级**约束，admin / shell / 夹具都绕不过去 ——
        # 这里补一个值，是为了让夹具造出来的数据符合真实模型语义，
        # 而不是把约束放宽（放宽会让"成品没袋型"在生产库上悄悄发生，
        # 表现是它在所有按袋型的统计里消失）。
        cls.p_flexo = Product.objects.create(
            code="QA-FLEXO-01", name="QA 柔印测试品", workshop=FLEXO,
            category="composite")
        cls.p_bag = Product.objects.create(
            code="QA-BAG-01", name="QA 制袋测试品", workshop=BAG,
            category="vest")
        cls.p_shared = Product.objects.create(
            code="QA-SHARED-01", name="QA 共用测试品", workshop="",
            category="freshness")

        cls.m_flexo = Machine.objects.create(
            code="QA-M-F1", name="QA 柔印机", workshop=FLEXO)
        cls.m_bag = Machine.objects.create(
            code="QA-M-B1", name="QA 制袋机", workshop=BAG)

        cls.route = ProcessRoute.objects.create(
            code="QA-R-01", name="QA 路线", product=cls.p_flexo)

        # 成品仓：workshop='' = 全厂共用（规则 R0 的典型代表）
        cls.wh_finished = Warehouse.objects.create(
            code="QA-WH-FG", name="QA 全厂成品仓", wtype="finished", workshop="")
        cls.loc_finished = Location.objects.create(
            warehouse=cls.wh_finished, code="FG-01")
        # flexo 专属成品仓
        cls.wh_flexo = Warehouse.objects.create(
            code="QA-WH-FG-FLEXO", name="QA 柔印成品仓", wtype="finished",
            workshop=FLEXO)
        cls.loc_flexo = Location.objects.create(
            warehouse=cls.wh_flexo, code="FG-FLEXO-01")
        # bag 专属成品仓（构造"跨车间出库"越权场景用）
        cls.wh_bag = Warehouse.objects.create(
            code="QA-WH-FG-BAG", name="QA 制袋成品仓", wtype="finished",
            workshop=BAG)
        cls.loc_bag = Location.objects.create(
            warehouse=cls.wh_bag, code="FG-BAG-01")
        # 原料仓：用于"非成品仓不能发货"校验
        cls.wh_raw = Warehouse.objects.create(
            code="QA-WH-RAW", name="QA 原料仓", wtype="raw", workshop="")
        cls.loc_raw = Location.objects.create(warehouse=cls.wh_raw, code="RAW-01")

        cls.order_flexo = SalesOrder.objects.create(
            order_no="QA-SO-FLEXO-0001", customer=make_customer("QA 客户甲"),
            product=cls.p_flexo, total_qty=Decimal("100"),
            delivery_date="2030-01-01")
        cls.order_bag = SalesOrder.objects.create(
            order_no="QA-SO-BAG-0001", customer=make_customer("QA 客户乙"),
            product=cls.p_bag, total_qty=Decimal("100"),
            delivery_date="2030-01-01")
        cls.order_shared = SalesOrder.objects.create(
            order_no="QA-SO-SHARED-0001", customer=make_customer("QA 客户丙"),
            product=cls.p_shared, total_qty=Decimal("100"),
            delivery_date="2030-01-01")


def make_work_order(order, workshop, plan_qty="50", status="not_started",
                    wo_no=None, **extra):
    """建一张生产工单 **+ 一张对应车间的派工单**。

    为什么工厂函数要替测试补一张派工单
    ----------------------------------
    工单本身已经没有 `workshop` 字段（单据层级：派工才指定车间与机台），
    但测试里 `make_work_order(order, FLEXO)` 想表达的仍然是
    "**这张工单是 flexo 车间的活**"。这个语义没有消失，只是挪到了派工单上。

    所以这里保持**签名不变**（100 多处调用点不用改），内部建一张派工单：
    测试的意图（车间归属）继续成立，而实现符合新的层级。

    ⚠ 若某个测试断言的是"派工单数量"，它会因为这张自动派工单而 +1 ——
    那种测试必须显式传 `with_dispatch=False`，然后自己建派工单。
    """
    from mes.models import DispatchList, WorkOrder

    if wo_no is None:
        wo_no = f"QA-WO-{workshop or 'SHARED'}-{WorkOrder.objects.count() + 1:04d}"
    with_dispatch = extra.pop("with_dispatch", True)
    wo = WorkOrder.objects.create(
        wo_no=wo_no, sales_order=order, product=order.product,
        plan_qty=Decimal(str(plan_qty)), status=status, **extra)
    if with_dispatch and workshop:
        # ⚠ plan_qty 记 0，不占工单的计划量。
        # 这张派工单的存在只为表达"这张工单属于该车间"（可见性/入库仓位要用），
        # 如果按 plan_qty 全额派出去，后面任何"再派一次"的用例都会撞
        # "超出工单计划数量"——那是夹具自己把额度用光了，不是业务规则错。
        # ⚠ 必须同时给一张**本车间的机台**（2026-10-19 起 claim() 要求机台）：
        # 报工时服务层会自动 claim 派工单（"报工即开工"），没有机台会直接抛。
        # 用 get_or_create 按车间复用，避免每个用例都造一堆机台。
        from mdm.models import Machine

        machine, _ = Machine.objects.get_or_create(
            code=f"QA-M-{workshop}", defaults={"name": f"QA {workshop} 机台",
                                               "workshop": workshop})
        DispatchList.objects.create(
            dispatch_no=f"QA-DP-{wo.wo_no}",
            work_order=wo, workshop=workshop, machine=machine,
            plan_qty=Decimal("0"), status="assigned")
    return wo


# ============================================================
# 1. scoped() 的三态 —— 规则 R0 回归网
# ============================================================
class ScopedTriStateTests(WorldMixin, TestCase):
    """scoped() 必须严格区分三种输入，返回三种**不同**的结果。

    历史缺陷：曾经用 ``workshop__in=list(shops) or ["__none__"]`` 表达"未授权任何车间"
    （om/views.py 的注释记录了这次修复），以及只按 __in 过滤、漏掉 workshop=''
    的全厂共用数据。后者表现为车间主任打开"库存查询 / 出库流水"永远 0 条。
    """

    def test_state1_none_returns_everything(self):
        """None = 不限车间（管理层/超管）→ 返回全量。"""
        from wms.models import Inventory

        with as_workshops(None):
            self.assertIsNone(visible_workshops())
            self.assertEqual(scoped(self.p_flexo.__class__).count(), 3)
            self.assertEqual(scoped(Inventory, "workshop").count(), 0)

    def test_state2_empty_set_returns_empty_not_all(self):
        """空集合 = 未授权任何车间 → 必须返回空集，绝不能"空 __in 退化成全量"。"""
        from wms.models import Inventory

        with as_workshops(set()):
            self.assertEqual(scoped(self.p_flexo.__class__).count(), 0)
            self.assertEqual(scoped(Inventory, "workshop").count(), 0)

    def test_state3_nonempty_returns_own_plus_shared(self):
        """非空集合 = 本车间 **+** workshop='' 的全厂共用数据（R0）。"""
        from wms.models import Inventory
        from wms.services import wms_service

        wms_service.inbound("QA-MAT-1", self.loc_flexo, 10, workshop=FLEXO)
        wms_service.inbound("QA-MAT-1", self.loc_bag, 10, workshop=BAG)
        wms_service.inbound("QA-MAT-1", self.loc_finished, 7, workshop="")

        with as_workshops({FLEXO}):
            rows = scoped(Inventory, "workshop").filter(material_code="QA-MAT-1")
            got = {(r.workshop, float(r.quantity)) for r in rows}
            # 本车间 flexo + 全厂共用 ''，**不含** bag
            self.assertEqual(got, {(FLEXO, 10.0), ("", 7.0)})

    def test_state3_workshop_path_traversal(self):
        """通过关联路径过滤（SalesOrder 自身没有 workshop 字段）同样适用 R0。

        flexo 车间主任应当看到：本车间产品(flexo)的订单 + 全厂共用产品('')的订单，
        但**看不到** bag 产品的订单。
        """
        from om.models import SalesOrder

        with as_workshops({FLEXO}):
            nos = set(scoped(SalesOrder, "product__workshop")
                      .values_list("order_no", flat=True))
        self.assertEqual(nos, {"QA-SO-FLEXO-0001", "QA-SO-SHARED-0001"})
        self.assertNotIn("QA-SO-BAG-0001", nos)

    def test_state3_empty_set_does_not_leak_shared_data(self):
        """空集合时**不能**加 R0 —— 连公共数据也不该给"未授权任何车间"的人。"""
        from wms.models import Inventory
        from wms.services import wms_service

        wms_service.inbound("QA-MAT-2", self.loc_finished, 5, workshop="")
        with as_workshops(set()):
            self.assertEqual(
                scoped(Inventory, "workshop")
                .filter(material_code="QA-MAT-2").count(), 0)

    def test_visible_workshop_choices(self):
        with as_workshops({FLEXO}):
            self.assertEqual(visible_workshop_choices(Workshop),
                             [(FLEXO, "柔印车间")])
        with as_workshops(None):
            self.assertEqual(len(visible_workshop_choices(Workshop)),
                             len(Workshop.choices))

    def test_scoped_is_idempotent_chaining(self):
        """scoped() 返回的 queryset 可以继续 .filter()，且不丢过滤条件。"""
        from mdm.models import Machine

        with as_workshops({FLEXO}):
            qs = scoped(Machine).filter(status="standby")
            self.assertEqual([m.code for m in qs], ["QA-M-F1"])


# ============================================================
# 2. 车间授权链路：resolve_workshops 三态
# ============================================================
class ResolveWorkshopsTests(TestCase):
    """resolve_workshops() 是 scoped() 的上游，授权算错则过滤全错。"""

    def test_superuser_gets_none(self):
        u = make_user("qa_admin", superuser=True)
        self.assertIsNone(resolve_workshops(u))

    def test_anonymous_gets_empty_set(self):
        self.assertEqual(resolve_workshops(None), set())

    def test_unrestricted_role_gets_none(self):
        u = make_user("qa_mgr", role="生产主管")
        self.assertIsNone(resolve_workshops(u))

    def test_restricted_role_reads_userworkshop_table(self):
        u = make_user("qa_dir", role="车间主任", workshops=[FLEXO])
        self.assertEqual(resolve_workshops(u), {FLEXO})

    def test_restricted_role_without_grant_gets_empty_set(self):
        """角色声明 workshops=[] 且授权表为空 → 空集合（看到 0 条，不是全量）。"""
        u = make_user("qa_dir2", role="车间主任")
        self.assertEqual(resolve_workshops(u), set())

    def test_two_workshops_authorization(self):
        """现实中一人管 2 个车间：授权表必须支持多行。"""
        u = make_user("qa_dir3", role="车间主任", workshops=[FLEXO, BAG])
        self.assertEqual(resolve_workshops(u), {FLEXO, BAG})


# ============================================================
# 2.5 测试写法陷阱：force_authenticate 会让车间隔离"假 404 / 假绿"
# ============================================================
class AuthMethodScopeTests(WorldMixin, TestCase):
    """**测车间数据隔离必须用 force_login，不能用 force_authenticate。**

    这是本项目最容易被误判的一个测试坑，机制如下：

        force_authenticate() 绕过 Django 的 session 认证，
        而 ``WorkshopScopeMiddleware`` 跑在 DRF 认证**之前**，
        它看 ``request.user`` 拿到的是 ``AnonymousUser`` ->
        ``resolve_workshops()`` 返回 ``set()``（= 未授权任何车间）
        -> ``scoped()`` 判定为"未授权" -> ``qs.none()``。

    危害有两面，且**假绿比假红危险**：

    1. 假红：明明有权看的对象返回 404 / 列表 count=0，
       看起来像"后端车间口径打架"，会去改本来正确的业务代码；
    2. 假绿：用它测"越权应被拒"时，会看到一堆 404/空列表，
       **误判成"拦截生效"**，其实根本没进到权限判断 ——
       等于越权测试根本没测到东西，还以为自己测过了。

    实测（同一用户、同一接口）：
        force_login        GET /api/v1/mdm/routes/1/ -> 200
        force_authenticate GET /api/v1/mdm/routes/1/ -> 404   <-- 假 404
        force_login        列表 count=1
        force_authenticate 列表 count=0                    <-- 假空
        超管 + force_authenticate 列表 count=0（超管本应看全部）<-- 假绿

    所以本类用 force_login 正面钉死"该看到的必须看到"，
    防止中间件顺序被改坏后没人察觉 —— 因为改坏了只会让数据变少，
    所有"应被拒"的用例照样是绿的。
    """

    def _login(self, username, role=None, workshops=(), superuser=False):
        user = make_user(username, role=role, workshops=workshops,
                         superuser=superuser)
        self.client.force_login(user)
        return user

    def test_superuser_sees_non_empty_on_every_scoped_endpoint(self):
        """超管（workshops=None）在每个 scoped 接口都必须拿到非空数据。

        这是"过滤过头"的防线：中间件一旦坏掉，超管也会变 0 条，
        而所有"越权被拒"的用例仍然是绿的 —— 只有这条能发现。
        """
        make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        self._login("qa_auth_su", superuser=True)
        for url in ("/api/v1/mdm/routes/",
                    "/api/v1/mdm/products/",
                    "/api/v1/mes/work-orders/",
                    "/api/v1/wms/warehouses/",
                    "/api/v1/wms/locations/"):
            with self.subTest(url=url):
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200, r.content[:200])
                self.assertGreater(r.json()["count"], 0,
                                   f"超管在 {url} 看到 0 条 —— 车间过滤过头了")

    def test_authorized_user_sees_own_workshop_not_empty(self):
        """已授权车间的用户必须能看到本车间数据（不是被中间件误判成空）。"""
        make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        self._login("qa_auth_dir", role="车间主任", workshops=[FLEXO])
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(r.json()["count"], 1,
                         "已授权 flexo 的车间主任却看到 0 条工单")

    def test_unauthorized_user_gets_none_not_all(self):
        """未授权任何车间的用户 -> 0 条（不是全量）。反向确认中间件在工作。"""
        make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        self._login("qa_auth_none", role="车间主任")   # 不给车间授权
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(r.json()["count"], 0)

    def test_anonymous_request_is_rejected_not_silently_empty(self):
        """未登录必须被 401/403 拒，而不是"因为空车间而返回 0 条"。

        这条同时区分了两种 0：一种是没权限（该 401/403），
        一种是有权限但数据为空（该 200 + count=0）。
        混在一起会让"未登录"看起来像"这个车间没数据"。
        """
        self.client.logout()
        r = self.client.get("/api/v1/mes/work-orders/")
        self.assertIn(r.status_code, (401, 403),
                      f"未登录访问返回 {r.status_code}，应是 401/403")

    def test_force_authenticate_would_give_false_404(self):
        """把 force_authenticate 的失效显式钉成一条测试结论。

        这条**故意断言 force_authenticate 拿不到数据**，作用是：
        任何人以后想用 force_authenticate 测车间隔离时，
        看到这条会立刻明白它不可用，而不是重新踩一遍坑。
        """
        from rest_framework.test import APIClient

        make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        user = make_user("qa_auth_probe", role="车间主任", workshops=[FLEXO])

        good = Client()
        good.force_login(user)
        self.assertEqual(good.get("/api/v1/mes/work-orders/").json()["count"], 1)

        bad = APIClient()
        bad.force_authenticate(user=user)
        self.assertEqual(
            bad.get("/api/v1/mes/work-orders/").json()["count"], 0,
            "force_authenticate 竟然拿到了数据 —— 若本用例失败，"
            "说明中间件顺序变了，force_authenticate 可能不再是陷阱，"
            "但车间隔离的测试前提也需要重新确认")


# ============================================================
# 3. 单号生成 gen_no
# ============================================================
class GenNoTests(TestCase):
    """单号形如 WO-20261017-0001：prefix + '-' + YYYYMMDD + '-' + 4 位流水。"""

    def test_sequence_increments(self):
        base = gen_no("WO", None)
        date = base[3:11]                      # 去掉 "WO-" 前缀，取 8 位日期
        self.assertEqual(base, f"WO-{date}-0001")
        self.assertEqual(gen_no("WO", base), f"WO-{date}-0002")
        self.assertEqual(gen_no("WO", gen_no("WO", base)), f"WO-{date}-0003")

    def test_garbage_last_no_falls_back_to_1(self):
        date = gen_no("SO", None)[3:11]
        self.assertEqual(gen_no("SO", "SO-xxx-junk"), f"SO-{date}-0001")

    def test_non_numeric_sequence_falls_back_to_1(self):
        """末段不是数字时不能让 int() 抛异常（否则下一个单号生成整体崩）。"""
        date = gen_no("MV", None)[3:11]
        self.assertEqual(gen_no("MV", "MV-20260101-abc"), f"MV-{date}-0001")

    def test_numeric_only_last_no_does_not_crash(self):
        """末段是纯数字（历史脏数据没有 4 位流水）时不能抛异常。

        已知口径：会得到 6 位流水 "MV-<今天>-20260102"。
        序号不补零到 4 位是既有行为，这里只钉住"不崩 + 前缀与日期正确"，
        真要补齐属于 gen_no 的格式整改，不在本次回归范围。
        """
        out = gen_no("MV", "MV-20260101")
        self.assertTrue(out.startswith("MV-"))
        self.assertIn(out[3:11], out)
        self.assertEqual(out.rsplit("-", 1)[-1], "20260102")

    def test_zero_padding_kept_at_4_digits(self):
        base = gen_no("WO", None)
        self.assertTrue(base.endswith("-0001"))
        tenth = base[:-4] + "0010"
        self.assertEqual(gen_no("WO", tenth), base[:-4] + "0011")


# ============================================================
# 4. 超交允收率三层继承（工单 → 订单 → 产品）
# ============================================================
class OverDeliveryRateTests(WorldMixin, TestCase):
    def test_order_level_wins(self):
        self.order_flexo.over_delivery_rate = Decimal("8")
        self.assertEqual(effective_over_delivery_rate(self.order_flexo),
                         Decimal("8"))

    def test_falls_back_to_product(self):
        self.assertEqual(effective_over_delivery_rate(self.order_flexo),
                         Decimal("0"))
        self.p_flexo.over_delivery_rate = Decimal("5")
        self.p_flexo.save()
        self.order_flexo.refresh_from_db()
        self.assertEqual(effective_over_delivery_rate(self.order_flexo),
                         Decimal("5"))

    def test_zero_all_the_way_down(self):
        self.assertEqual(effective_over_delivery_rate(self.order_bag),
                         Decimal("0"))

    def test_rejects_none(self):
        with self.assertRaises(ValueError):
            effective_over_delivery_rate(None)

    def test_rejects_object_without_field(self):
        class X:
            pass

        with self.assertRaises(ValueError):
            effective_over_delivery_rate(X())

    def test_work_order_inherits_order_then_product(self):
        from mes.models import WorkOrder

        # 工单不再有 workshop 字段（该用例只验证超交率继承，与车间无关）
        wo = WorkOrder.objects.create(
            wo_no="QA-WO-RATE-0001", sales_order=self.order_flexo,
            product=self.p_flexo, plan_qty=Decimal("100"))
        self.assertEqual(wo.effective_over_delivery_rate, Decimal("0"))
        self.p_flexo.over_delivery_rate = Decimal("5")
        self.p_flexo.save()
        wo.refresh_from_db()
        self.assertEqual(wo.effective_over_delivery_rate, Decimal("5"))
        wo.over_delivery_rate = Decimal("12")
        wo.save()
        self.assertEqual(wo.effective_over_delivery_rate, Decimal("12"))


# ============================================================
# 5. Repository.qs() 与 scoped() 的差异（历史兼容路径）
# ============================================================
class RepositoryUnifiedWithScopeTests(WorldMixin, TestCase):
    """Repository.qs() 已统一委托给 common.scope.scoped()（缺陷 QA-06 闭环）。

    过去这里手写 ``workshop__in=shops``（不含规则 R0），与 scoped() 分叉成
    两套口径：同一个 ``workshop=''`` 的产品，在 ProductRepo 里车间用户看不到、
    在走 scoped() 的地方却看得到 —— 这种"同一份数据两种口径"最难排查。
    现在口径只在 common/scope.py 一处定义，**两套实现必须给出相同结果**。
    """

    def test_repository_and_scoped_agree(self):
        """两条路径对同一组车间授权必须返回完全一致的数据集。"""
        from mdm.models import Product
        from mdm.views import ProductRepo

        with as_workshops({FLEXO}):
            repo = set(ProductRepo().qs().values_list("code", flat=True))
            scope = set(scoped(Product).values_list("code", flat=True))
        self.assertEqual(repo, scope,
                         "Repository 与 scoped 口径分叉了 —— 不要各自手写过滤")

    def test_repository_empty_shops_returns_empty(self):
        """Repository 对空集合的处理（__in=[] → 0 条）比 scoped() 脆。"""
        from mdm.views import ProductRepo

        with as_workshops(set()):
            self.assertEqual(ProductRepo().qs().count(), 0)


# ============================================================
# 6. RequestContext 快照/回放（Celery 场景）
# ============================================================
class RequestContextTests(WorldMixin, TestCase):
    def test_capture_and_apply_roundtrip(self):
        from common.models import RequestContext

        with as_workshops({FLEXO}):
            snap = RequestContext.capture()
        with as_workshops(None):
            snap.apply()
            self.assertEqual(current_workshops.get(), {FLEXO})


# ============================================================
# 7. 安全抽查：只读角色能否写、workshop 参数能否伪造
# ============================================================
class ReadonlyRoleWriteTests(WorldMixin, TestCase):
    """READONLY_ROLES（只读访客）不得执行任何写操作。

    机台长已于 2026-10-17 移出只读（要认领/报工派工单），
    不再属于只读角色，下面只对「只读访客」做拒绝断言。

    背景：dashboard/roles.py 把这两个角色放进 READONLY_ROLES，
    前端据此隐藏新增/编辑按钮。但**前端隐藏不等于后端拒绝** ——
    只要接口只挂 IsAuthenticated、不校验角色，任何人绕过 UI 直接打接口就能写。
    下面这些用例断言后端必须拒绝。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.wo = make_work_order(self.order_flexo, FLEXO, plan_qty="100")

    def _login(self, username, role, workshops=(FLEXO,)):
        user = make_user(username, role=role)
        for ws in workshops:
            UserWorkshop.objects.create(user=user, workshop=ws)
        self.client.force_login(user)
        return user

    def test_guest_cannot_start_workorder(self):
        self._login("qa_sec_guest_start", "只读访客", ())
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo.pk}/start/")
        self.assertIn(r.status_code, (401, 403),
                      f"只读访客能开工单，HTTP {r.status_code}")

    def test_guest_cannot_report_work(self):
        self._login("qa_sec_guest_report", "只读访客", ())
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
                             {"qty": 10})
        self.assertIn(r.status_code, (401, 403),
                      f"只读访客能报工，HTTP {r.status_code}")
        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.finished_qty), 0.0)

    def test_machine_leader_can_report_work(self):
        """机台长已移出只读（2026-10-17 决策）：执行层必须能报本车间工单。"""
        self._login("qa_sec_jitai_report", "机台长")
        # 报工必须落到具体派工单（本轮新增的守卫）：这张工单有派工单，
        # 不传 dispatch_id 会被 400 拒绝。与 mes/tests.py 的同名用例同一处理。
        r = self.client.post(f"/api/v1/mes/work-orders/{self.wo.pk}/report/",
                             {"qty": 10,
                              "dispatch_id": self.wo.dispatches.first().pk})
        self.assertEqual(r.status_code, 200,
                         f"机台长应能报本车间工单，HTTP {r.status_code}")
        self.wo.refresh_from_db()
        self.assertEqual(float(self.wo.finished_qty), 10.0,
                         "机台长报工后工单完工数量应为 10")

    def test_guest_cannot_wms_inbound(self):
        """只读访客不得出入库 —— 这是最危险的一条（可凭空造库存/毁库存）。"""
        self._login("qa_sec_guest_wms", "只读访客", ())
        r = self.client.post(
            "/api/v1/wms/inbound-orders/",
            {"biz_type": "purchase", "warehouse": self.wh_raw.pk,
             "lines": [{"material_code": "QA-SEC", "plan_qty": 100}]},
            content_type="application/json")
        self.assertIn(r.status_code, (400, 401, 403),
                      f"只读访客竟然能入库，HTTP {r.status_code}")

    def test_guest_cannot_convert_order(self):
        self._login("qa_sec_guest_convert", "只读访客", ())
        r = self.client.post(
            f"/api/v1/om/orders/{self.order_flexo.pk}/convert/",
            {"plan_qty": 10, "workshop": FLEXO},
            content_type="application/json")
        self.assertIn(r.status_code, (400, 401, 403),
                      f"只读访客能转工单，HTTP {r.status_code}")

    def test_guest_can_still_read(self):
        """只读 ≠ 不能读：读接口必须放行，否则产品不可用。"""
        self._login("qa_sec_guest_read", "只读访客", ())
        for url in ("/api/v1/mes/work-orders/", "/api/v1/om/orders/",
                    "/api/v1/mdm/products/", "/api/v1/wms/inventories/",
                    "/api/v1/dashboard/summary"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"{url} -> {r.status_code}")


class WorkshopForgeryTests(WorldMixin, TestCase):
    """出入库接口的 workshop 参数能否伪造跨车间账目。

    workshop 是数据隔离的钥匙。一旦由请求体决定，车间用户就能
    把本车间的流水记成别车间（污染别车间报表），或给自己虚增库存。
    服务端必须从**库位所属仓库**推导，忽略客户端传值。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_sec_forge", role="车间主任")
        UserWorkshop.objects.create(user=self.user, workshop=FLEXO)
        self.client.force_login(self.user)

    def test_inbound_workshop_derived_from_warehouse(self):
        """落库的 workshop 必须由**目标仓**推导，请求体里的 workshop 无效。

        旧端点退役后这条不变量没变，只是守它的地方从"视图推导"变成
        "任务完成时按目标货位所属仓推导"。
        """
        from wms.services import (complete_warehouse_task,
                                  confirm_inbound_order, create_inbound_order,
                                  receive_inbound_line)

        order = create_inbound_order(
            self.wh_flexo,
            [{"material_code": "QA-FORGE-1", "unit": "个", "plan_qty": 10,
              "target_location": self.loc_flexo}], actor="qa")
        confirm_inbound_order(order, actor="qa")
        _, task = receive_inbound_line(order.lines.first(), 10, actor="qa")
        complete_warehouse_task(task, actor="qa")

        from wms.models import Inventory

        inv = Inventory.objects.get(material_code="QA-FORGE-1")
        self.assertEqual(inv.workshop, FLEXO)
        self.assertNotEqual(inv.workshop, BAG, "workshop 被请求体伪造成了别车间")

    def test_outbound_movement_workshop_from_location(self):
        from wms.services import (complete_outbound_task,
                                  confirm_outbound_order, create_outbound_order,
                                  create_pick_tasks, wms_service)

        wms_service.inbound("QA-FORGE-2", self.loc_flexo, 50, batch_no="B1")
        order = create_outbound_order(
            self.wh_flexo,
            [{"material_code": "QA-FORGE-2", "unit": "个", "plan_qty": 10,
              "batch_no": "B1", "from_location": self.loc_flexo}], actor="qa")
        confirm_outbound_order(order, actor="qa")
        task = create_pick_tasks(order, actor="qa")[0]
        complete_outbound_task(task, actor="qa")

        from wms.models import StockMovement

        mv = StockMovement.objects.filter(material_code="QA-FORGE-2",
                                          mtype="outbound").first()
        self.assertIsNotNone(mv)
        self.assertEqual(mv.workshop, FLEXO, "出库流水 workshop 被伪造")

    def test_cannot_create_order_in_other_workshop_warehouse(self):
        """flexo 用户不得在 bag 车间的仓建入库单（越权应 400/403/404）。"""
        r = self.client.post(
            "/api/v1/wms/inbound-orders/",
            {"biz_type": "purchase", "warehouse": self.wh_bag.pk,
             "lines": [{"material_code": "QA-FORGE-3", "plan_qty": 10}]},
            content_type="application/json")
        self.assertIn(r.status_code, (400, 403, 404),
                      f"跨车间建单应被拒，实际 {r.status_code}")
        from wms.models import InboundOrder

        self.assertFalse(InboundOrder.objects.filter(
            warehouse=self.wh_bag).exists(), "越权建单竟然进去了")

    def test_cannot_read_other_workshop_inventory(self):
        from wms.services import wms_service

        wms_service.inbound("QA-FORGE-4", self.loc_bag, 77, batch_no="B1")
        r = self.client.get("/api/v1/wms/inventories/?material_code=QA-FORGE-4")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["count"], 0,
                         "flexo 用户看到了 bag 车间的库存")

    def test_on_hand_does_not_leak_other_workshop(self):
        from wms.services import wms_service

        wms_service.inbound("QA-FORGE-5", self.loc_bag, 88, batch_no="B1")
        r = self.client.get("/api/v1/wms/on-hand?material_code=QA-FORGE-5")
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["total"], 0.0,
                         "on-hand 泄露了别车间库存量")


class TraceExistenceLeakTests(WorldMixin, TestCase):
    """trace 接口不得通过响应差异泄露"不可见单据是否存在"。

    这是信息泄露的经典形态：403 与 404 的差别本身就是信息。
    项目约定统一 404（见 dashboard/trace.py 注释）。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.user = make_user("qa_sec_trace", role="车间主任")
        UserWorkshop.objects.create(user=self.user, workshop=FLEXO)
        self.client.force_login(self.user)

    def test_outscope_and_missing_both_404(self):
        wo_bag = make_work_order(self.order_bag, BAG, plan_qty="10")
        for doc_type, no in (("sales_order", self.order_bag.order_no),
                             ("work_order", wo_bag.wo_no),
                             ("product", self.p_bag.code)):
            r_real = self.client.get(f"/api/v1/trace/{doc_type}/{no}/")
            r_fake = self.client.get(
                f"/api/v1/trace/{doc_type}/ZZZ-NOT-EXIST-0001/")
            self.assertEqual(r_real.status_code, 404, doc_type)
            self.assertEqual(r_fake.status_code, 404, doc_type)
            # 状态码一致；响应体只应回显用户自己输入的单号
            self.assertEqual(
                r_real.json()["detail"].replace(no, "<NO>"),
                r_fake.json()["detail"].replace("ZZZ-NOT-EXIST-0001", "<NO>"),
                f"{doc_type} 的越权与不存在响应不一致 -> 泄露存在性")


class PermissionMatrixTests(WorldMixin, TestCase):
    """7 角色 × 关键接口的越权矩阵。

    这张表是本项目的安全基线：任何一个格子从"拒绝"变成"放行"，
    都意味着数据隔离被打破。
    """

    # 角色 -> (是否只读, 可见车间)
    ROLES = {
        "系统管理员": ("write", None),
        "生产主管": ("write", None),
        "计划员": ("write", None),
        "销售员": ("write", None),
        "仓管员": ("write", None),
        "车间主任": ("write", FLEXO),
        "机台长": ("write", FLEXO),
        "只读访客": ("read", None),
    }

    READ_URLS = (
        "/api/v1/auth/me",
        "/api/v1/dashboard/summary",
        "/api/v1/om/orders/",
        "/api/v1/mes/work-orders/",
        "/api/v1/mdm/products/",
        "/api/v1/wms/inventories/",
    )

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        make_work_order(self.order_flexo, FLEXO, plan_qty="100")
        make_work_order(self.order_bag, BAG, plan_qty="100")

    def test_all_roles_can_read_core_apis(self):
        """所有已登录角色都必须能读核心接口（否则功能不可用）。"""
        for i, (role, (_, shops)) in enumerate(self.ROLES.items()):
            with self.subTest(role=role):
                user = make_user(f"qa_matrix_{i}", role=role)
                if shops:
                    UserWorkshop.objects.create(user=user, workshop=shops)
                self.client.force_login(user)
                for url in self.READ_URLS:
                    r = self.client.get(url)
                    self.assertEqual(r.status_code, 200,
                                     f"{role} 读 {url} -> {r.status_code}")

    def test_readonly_roles_cannot_write(self):
        """只读角色不得写（见 ReadonlyRoleWriteTests 的逐条断言）。"""
        for i, (role, (mode, shops)) in enumerate(self.ROLES.items()):
            if mode != "read":
                continue
            with self.subTest(role=role):
                user = make_user(f"qa_matrix_w_{i}", role=role)
                if shops:
                    UserWorkshop.objects.create(user=user, workshop=shops)
                self.client.force_login(user)
                wo = make_work_order(self.order_flexo, FLEXO, plan_qty="10")
                r = self.client.post(
                    f"/api/v1/mes/work-orders/{wo.pk}/report/", {"qty": 1})
                self.assertIn(r.status_code, (400, 401, 403),
                              f"{role} 能报工，HTTP {r.status_code}")

    def test_workshop_roles_never_see_other_workshop(self):
        """车间角色在任何列表接口都不得看到别车间数据。"""
        for i, role in enumerate(("车间主任", "机台长")):
            with self.subTest(role=role):
                user = make_user(f"qa_matrix_s_{i}", role=role)
                UserWorkshop.objects.create(user=user, workshop=FLEXO)
                self.client.force_login(user)

                r = self.client.get("/api/v1/mes/work-orders/")
                nos = {row["wo_no"] for row in r.json()["results"]}
                self.assertTrue(all(not n.endswith("bag") for n in nos))

                r2 = self.client.get("/api/v1/om/orders/")
                self.assertNotIn(self.order_bag.order_no,
                                 {row["order_no"] for row in r2.json()["results"]})

                stats = self.client.get("/api/v1/dashboard/summary").json()
                self.assertEqual(stats["stats"]["total_workorders"], 1,
                                 f"{role} 首页工单数与列表页不一致")

    def test_anonymous_cannot_reach_any_api(self):
        """未登录对所有业务接口都应 401/403。"""
        self.client.logout()
        for url in self.READ_URLS + (
                "/api/v1/wms/movements/", "/api/v1/mdm/choices",
                "/api/v1/om/orders-stats"):
            r = self.client.get(url)
            self.assertIn(r.status_code, (401, 403), f"{url} -> {r.status_code}")


class AdminSmokeTests(WorldMixin, TestCase):
    """后台管理关键页面冒烟：防止 list_display 用错属性导致整个页面 500。

    历史缺陷：GroupAdmin.user_count 写成 obj.user（Group 没有 user 属性，
    反向关系名是 user_set），导致角色管理页 /admin/auth/group/ 整个 500。
    这里钉住几个系统管理页必须能正常渲染。
    """

    def setUp(self):
        from dashboard.roles import sync_roles

        sync_roles()
        self.client.force_login(make_user("qa_admin_smoke", superuser=True))

    def test_group_changelist_renders(self):
        r = self.client.get("/admin/auth/group/")
        self.assertEqual(r.status_code, 200, r.content[:300])

    def test_system_admin_pages_render(self):
        for url in ("/admin/auth/user/", "/admin/auth/permission/",
                    "/admin/common/userworkshop/", "/admin/common/dicttype/",
                    "/admin/common/dictitem/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_workorder_status_is_readonly_in_admin(self):
        """后台不能直接改工单状态 —— 必须走状态机。

        历史缺陷：readonly_fields 里漏了 status，管理员可以
        ① 把 DONE 改回 RUNNING（"终态不可逆"在后台成了假的）；
        ② 把 NOT_STARTED 直接改 DONE，而 actual_start/actual_end 是 readonly
           不跟着写 → "已完工但实际完工时间为空"。
        """
        from django.contrib import admin as dj_admin

        from dashboard.admin import WorkOrderAdmin
        from mes.models import WorkOrder

        ma = WorkOrderAdmin(WorkOrder, dj_admin.site)
        self.assertIn("status", ma.readonly_fields,
                      "status 必须在 readonly_fields，否则后台能绕过状态机")

    def test_admin_force_finish_skips_not_started(self):
        """「强制完工」勾选里含未开工工单时不能 500。

        原实现 `exclude(status="done")` 把 not_started 也纳入了，
        走 `_move(DONE)` 抛 IllegalTransition 且无 try/except → 整个批量操作 500。
        """
        from django.contrib import admin as dj_admin
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from dashboard.admin import WorkOrderAdmin
        from mes.models import WorkOrder

        ma = WorkOrderAdmin(WorkOrder, dj_admin.site)
        wo_run = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                                 status="running", wo_no="QA-AF-RUN")
        wo_new = make_work_order(self.order_flexo, FLEXO, plan_qty="10",
                                 status="not_started", wo_no="QA-AF-NEW")

        req = RequestFactory().get("/admin/mes/workorder/")
        req.session = {"_messages": None}
        req._messages = FallbackStorage(req)

        # 关键：不抛异常（原实现这里会 500）
        ma.action_finish(req, WorkOrder.objects.filter(
            pk__in=[wo_run.pk, wo_new.pk]))

        wo_run.refresh_from_db()
        wo_new.refresh_from_db()
        self.assertEqual(wo_run.status, "done", "已开工工单应被完工")
        self.assertEqual(wo_new.status, "not_started",
                         "未开工工单应被跳过，不能标成完工")


class SerializerWhitelistTests(TestCase):
    """A15 完成定义：所有 ModelViewSet 的 serializer 必须是"默认只读"白名单。

    为什么在 common 里统一测（而不是每个 app 各测自己的）
    --------------------------------------------------
    A14 的教训是"逐个 serializer 改必然漏，而漏的那个不报错"。所以这条
    门禁必须**集中在唯一登记处**看全员，而不是分散在 5 个 app 的 tests.py
    里各看各的 —— 分散就等于没有总账。

    三层防线
    --------
    ① 注册表：EXPECTED_WRITABLE 是唯一登记处；实际可写字段必须与登记一致。
       多一个（该锁没锁）或少一个（登记过时）都红。
    ② A 档：NEVER_WRITABLE 里的字段**永不出现**在任何白名单里 ——
       独立于注册表，防止"有人顺手把登记表也改了"。
    ③ 空集合法：BomSerializer 是 frozenset()，不能因为 falsy 就被判成"没声明"。
    """

    EXPECTED_WRITABLE = {
        # 2026-10-29 补登 CRM 两个字段（之前只改了序列化的 WRITABLE_FIELDS，
        # 忘了登记这里，于是这条闸门红了 —— 它红得对，只是登记过时）。
        # 判定"该登记、不该锁"的依据：两个都是**表单上让人填的字段**
        # （static/js/app.js 订单表单里就有这两格，且没标 createOnly，
        # 说明建单/改单都要能填），而且 SalesOrderSerializer 里写了
        # `validate_sales_owner` —— 校验器只在字段可写时才会被调用，
        # 若把字段锁成只读，那段校验就是死代码。
        #   · 销售负责人（sales_owner）：CRM 模块新增，用于归属与考核。
        #     改单可写 = 主管把订单转给别人跟进；"只能分配给自己"这条
        #     规则由 validate_sales_owner 守（非主管越权分配 → 400），
        #     不靠"锁字段"来实现。
        #   · 业务日期（business_date）：与下单日期（created_at）区分，
        #     用于账期。补录历史单、按实际发生日记账都靠它。
        # 2026-11-26 多单位：entry_unit（下单单位）——客户按"卷/桶"下单时记下来，
        # 只影响显示；数量仍折成产品基本单位存储（见 SalesOrderSerializer.validate）。
        "SalesOrderSerializer": {"total_qty", "delivery_date", "priority",
                                 "salesperson", "remark", "price",
                                 "sales_owner", "business_date",
                                 "ship_to_address", "ship_to_contact",
                                 "ship_to_phone", "entry_unit"},
        "CustomerSerializer": {"name", "short_name", "contact", "phone",
                               "address", "tax_no", "payment_days",
                               "credit_limit", "is_active", "remark"},
        "SupplierSerializer": {"name", "short_name", "contact", "phone",
                               "address", "tax_no", "payment_days",
                               "supply_type", "is_active", "remark"},
        # BOM 从 2026-10-19 起放开**四个叶子属性**（PATCH 行内改）：
        # 只改"这一行用多少料"，不改树结构。结构字段仍只读（见下 NEVER_WRITABLE）。
        # 2026-10-27 再加 operation（改"这一行的料在哪道工序被消耗"）——
        # 它也不改结构：换的是归属，不是层级。
        # 2026-11-24 P0/P1：行级选择条件、替代组、有效期都是"叶子属性"
        # （只影响这一行/这张单，不改树结构），与 quantity 同一档。
        "BomSerializer": {"quantity", "loss_rate", "unit", "remark", "operation",
                          "selection_condition", "alt_group", "alt_priority"},
        # BOM 单头（多版本 BOM 的那张单）：只有名字与备注可改。
        # 审核 / 默认 / 版本各有专用动作端点（audit / revoke / set-default），
        # 直接 PATCH 会绕过"同产品只能一个默认"和"默认必须已审核"两条规则。
        # 2026-11-24 P0：有效期区间可写（"从哪天起用新版"的唯一维护入口）
        "BomHeaderSerializer": {"name", "remark", "effective_from", "effective_to"},
        # 2026-10-27 加 unit_price（标准单价）：BOM 明细的「材料单价/材料成本」
        # 全靠它，而**物料档案是它唯一的维护入口**（BOM 行上不存第二份）——
        # 不开放写入，现场调价就只能跑命令。
        # 2026-10-27 加 price_mode（单价来源：人工 / 按 BOM 卷积）。
        # 它是**口径开关**而不是业务规则：选错只会让成本算错，不会越过任何审批。
        "ProductSerializer": {"name", "category", "spec", "unit",
                              "workshop", "remark", "unit_price",
                              "price_mode", "attributes"},
        "MachineSerializer": {"name", "machine_type", "rated_speed",
                              "utilization_rate", "remark"},
        # 2026-10-27 加 category（路线分类）：成品路线 / 半成品路线 / 通用路线。
        "ProcessRouteSerializer": {"name", "version", "remark", "category"},
        # 2026-10-27 补登 operation（工序类型）：倒扣按它找"这道工序吃哪些料"，
        # 所以现场必须能在工艺路线页把"未指定"补上 —— 漏登记会让它被静默置只读，
        # 表现是"改了没生效、也不报错"。
        "ProcessStepSerializer": {"name", "workshop", "work_center",
                                  "std_hours", "std_rate", "qc_required",
                                  "remark", "operation",
                                  # 2026-11-20 P0-2：工序产出四列开写入口。
                                  # 不给就会退回"只能靠命令改生产事实"。
                                  "output_mode", "output_product",
                                  "output_warehouse", "default_machine"},
        # machine 已从 WorkOrder 删除（派工才指定机台）
        # 2026-10-19 补登检验方式三字段（A8 质检方案）：建单/改单都能设。
        # 这条登记是"加字段必须显式登记"的闸门 —— 我当时只改了
        # WorkOrderSerializer.WRITABLE_FIELDS，忘了登记，于是这条断言红了。
        # **它红得对**：不登记的话，以后有人偷偷给白名单加字段（比如 total_cost）
        # 就没人发现。修法是补登记，不是放宽断言。
        "WorkOrderSerializer": {"plan_qty", "plan_start", "plan_end",
                                "priority", "team", "remark",
                                "inspection_mode", "sample_ratio",
                                "patrol_interval_min"},
                                # 排产方式**不在白名单里**（2026-10-19 语义修正）：
                                # 它现在由事实派生（有带 schedule_run 的派工单 →
                                # 自动排产；只有手工派工 → 人工排产；没派工 → 未排产），
                                # 写它没有任何业务含义 —— 想改成人工排产，
                                # 去做手工派工，而不是改一个下拉框。
                                # 这条断言因此是"移除"而不是"放宽"：
        # 2026-12-16 TOC M2a：开放 toc_priority 人工手调/清空（null）—— 写回值
        # 由 POST /api/v1/dashboard/toc-buffer/apply/ 批量写入，手调只改这一列
        # （序列化器同时清零 toc_priority_applied_at）。登记表同步，不是放宽断言。
        "DispatchListSerializer": {"team", "machine", "operator_name",
                                   "plan_start", "plan_end", "remark",
                                   "toc_priority"},
        # 调度单整表只读：写入只走 service（issue/submit/receipt 三个动作），
        # 开放 PATCH 就能把没执行的单标成完成而库存一分没动
        "MaterialDispatchSerializer": set(),
        "StockSnapshotSerializer": set(),
    }

    # 仅创建可写（POST 建单时填，改单时只读）
    EXPECTED_CREATE_ONLY = {
        "SalesOrderSerializer": {"customer", "product", "supplier"},
        "CustomerSerializer": {"code"},
        "SupplierSerializer": {"code"},
        "BomSerializer": {"header"},
        # 2026-10-27：BOM 行新建时必须挂到某张单上（模型上非空）。
        # 改单时**不许**搬 —— 把行从 V1.0 搬到 V2.0 等于换一整套口径，
        # 旧单悄悄少一行、新单悄悄多一行，两边都不报错。
        # 2026-11-20 补登 version：BomHeaderSerializer.CREATE_ONLY_FIELDS 里有它
        # （建单必须填版本，改单不许改），登记表漏了 → 白名单测试红。
        # 这是"登记过时"不是"放宽断言"：字段一直都在，补的是台账。
        # 2026-11-24 P1/G5b：usage 也在 CREATE_ONLY 里 —— 用途进了唯一键
        # （product+version+usage），建后改用途等于把单从"生产"挪到"成本"。
        "BomHeaderSerializer": {"product", "code", "version", "usage"},
        "ProductSerializer": {"code", "product_type"},
        "MachineSerializer": {"code", "workshop"},
        "ProcessRouteSerializer": {"code", "product"},
        "ProcessStepSerializer": {"seq", "route"},
        # workshop 已从 WorkOrder 删除（派工才指定车间），这里同步去掉。
        # route 是 CREATE_ONLY（2026-11-12 补登记）：建单必须选工艺路线，
        # 改单不能换（已报的工、已领的料都按旧路线走）。
        # serializer 的 CREATE_ONLY_FIELDS 里早就有它，是这张**登记表**
        # 漏抄了 —— 断言红得对，补登记而不是放宽断言。
        # 2026-11-20 补登 production_plan：建单可选已确认生产方案（CREATE_ONLY），
        # 建后不可换（方案冻结了 BOM/路线/版本快照）。登记表漏抄 → 白名单测试红。
        "WorkOrderSerializer": {"product", "sales_order", "route", "production_plan"},
        "DispatchListSerializer": set(),
        "MaterialDispatchSerializer": set(),
        "StockSnapshotSerializer": set(),
    }

    # A 档：绝对不该由客户端写的字段（改了就能绕过业务规则）
    # 注意两点：
    #  ① plan_qty / total_qty 属于 B 档（建单时合法），不能进这里，
    #    否则这条门禁第一天就红；
    #  ② workshop **不进** A 档 —— 同一个字段名在两类模型里性质不同：
    #    主数据（Product 主产车间 / ProcessStep 执行车间）可写是正当的，
    #    单据（WorkOrder / DispatchList）必须只读。这种差异交给 ① 注册表管。
    NEVER_WRITABLE = {
        "status", "code", "over_delivery_rate",
        "quantity", "material_code", "work_order", "route", "seq", "parent",
        "delivered_qty", "finished_qty", "done_qty",
        "order_no", "dispatch_no", "wo_no",
    }

    # 同名不同义的例外（按"序列化器 → 字段"登记，作用域最小）。
    #
    # `Bom.quantity` 是**BOM 用量**（这一行配多少料），属于叶子属性，行内改它是
    # 业务日常；而 NEVER_WRITABLE 里的 `quantity` 指的是**单据数量**
    # （工单/派工单/订单的产出量），改它等于绕过产出台账。
    # 同一个字段名在两类模型里性质不同 —— 与 `workshop` 那条注释同理，
    # 所以用最窄的作用域登记例外，而不是把 `quantity` 从 A 档整体拿掉。
    NEVER_WRITABLE_EXCEPTIONS = {
        "BomSerializer": {"quantity"},
    }

    def _all_serializers(self):
        from mdm.serializers import (BomHeaderSerializer, BomSerializer,
                                     MachineSerializer, ProcessRouteSerializer,
                                     ProcessStepSerializer,
                                     ProductSerializer)
        from mes.serializers import (DispatchListSerializer,
                                     WorkOrderSerializer)
        from mds.serializers import (MaterialDispatchSerializer,
                                     StockSnapshotSerializer)
        from om.serializers import (CustomerSerializer, SalesOrderSerializer,
                                    SupplierSerializer)

        return [SalesOrderSerializer, CustomerSerializer, SupplierSerializer,
                BomSerializer, BomHeaderSerializer, ProductSerializer,
                MachineSerializer, ProcessRouteSerializer,
                ProcessStepSerializer, WorkOrderSerializer,
                DispatchListSerializer,
                MaterialDispatchSerializer, StockSnapshotSerializer]

    def test_whitelist_registry_matches(self):
        """两种状态都要对上登记表：创建态可写 = W + C，改单态可写 = W。

        为什么要分两态：编码类字段（Product.code / SalesOrder.order_no）
        创建时必须让用户填，改单时绝不能改（改了等于静默断链）。
        DRF 的 read_only 是全局的，靠 instance 是否存在来区分 ——
        所以测试也必须分两态验，否则会漏掉"改单时居然还能改编码"。
        """
        for cls in self._all_serializers():
            name = cls.__name__
            # 创建态：instance=None
            s_new = cls()
            actual_new = {n for n, f in s_new.fields.items() if not f.read_only}
            expected_new = (self.EXPECTED_WRITABLE[name]
                            | self.EXPECTED_CREATE_ONLY[name])
            self.assertEqual(
                actual_new, expected_new,
                f"{name} 创建态不一致：\n"
                f"  多出来（该锁没锁）: {sorted(actual_new - expected_new)}\n"
                f"  少了（登记过时）: {sorted(expected_new - actual_new)}")
            # 改单态：instance 非 None（只需要不是 None，用占位对象即可）
            s_upd = cls(instance=object())
            actual_upd = {n for n, f in s_upd.fields.items() if not f.read_only}
            self.assertEqual(
                actual_upd, self.EXPECTED_WRITABLE[name],
                f"{name} 改单态不一致（改单时能写什么）：\n"
                f"  多出来: {sorted(actual_upd - self.EXPECTED_WRITABLE[name])}\n"
                f"  少了: {sorted(self.EXPECTED_WRITABLE[name] - actual_upd)}")

    def test_never_writable_fields(self):
        """A 档字段在**改单态**永不可写 —— 独立于登记表，防"顺手改登记表"。"""
        for cls in self._all_serializers():
            # 只看改单态：创建时可写不违反（编码类本来就该在创建时填）
            s = cls(instance=object())
            exception = self.NEVER_WRITABLE_EXCEPTIONS.get(cls.__name__, set())
            bad = ({n for n, f in s.fields.items() if not f.read_only}
                   & (self.NEVER_WRITABLE - exception))
            self.assertFalse(
                bad, f"{cls.__name__} 改单时开放了绝对不该写的字段: {sorted(bad)}")

    def test_bom_serializer_only_opens_leaf_fields(self):
        """BOM 只开放叶子属性；**结构字段必须仍然只读**。

        2026-10-19 之前这里是"整表只读"，那条断言对应的写法（`frozenset()`）
        仍由 `test_whitelist_registry_matches` 里的其它序列化器覆盖 ——
        所以把这条改成守**真正重要的事**：哪些字段被放开了。

        为什么结构字段不能放开：`parent` / `material` 一改就是换父/换物料，
        而 `level` / `path` 是由 parent 派生的（editable=False），换父之后立刻失效，
        整棵树的层级会错乱而**不会报任何错**。结构调整只能"删一行 + 加一行"。

        ⚠ 2026-10-27 口径变更：新放开了两个字段，各自守一条规则 ——
          · `operation` 改的是"这一行的料在哪道工序被消耗"，**不改结构**。
            改单时也允许（现场补工序归属是日常动作）。
          · `header` 只在**新建**时可写：一行必须挂在某张单上；
            改单时不许搬（搬行 = 换一整套口径，旧单少一行/新单多一行，都不报错）。

        ⚠ 2026-11-24 再放开三个（P0/P1）：`selection_condition`（150% BOM 行条件）、
        `alt_group` / `alt_priority`（替代组）。三者都只决定"这一行在什么条件下
        被选中、同组用哪个"——**不改树结构**，与 quantity 同一档。
        判据：改它们之后 parent/level/path 没有任何一格会失效。
        """
        from mdm.serializers import BomSerializer

        s = BomSerializer()
        writable = {n for n, f in s.fields.items() if not f.read_only}
        self.assertEqual(
            writable,
            {"quantity", "loss_rate", "unit", "remark", "operation", "header",
             "selection_condition", "alt_group", "alt_priority"},
            f"BomSerializer 的可写字段被改动了：{sorted(writable)}")
        for field in ("product", "parent", "material", "level", "path"):
            self.assertTrue(s.fields[field].read_only,
                            f"BOM 的结构字段 {field} 不许可写")

        # 改单态：header 必须锁上（否则就是"把行搬到另一张单"）。
        s_upd = BomSerializer(instance=object())
        self.assertTrue(s_upd.fields["header"].read_only,
                        "改单时 header 不该可写 —— 搬行等于换一整套口径")
        self.assertFalse(s_upd.fields["operation"].read_only,
                         "改单时 operation 应可写（现场补工序归属）")


class CreateReachabilityTests(TestCase):
    """**创建态可达性**总闸：必填字段必须能通过接口写进去。

    为什么要有这个测试
    ------------------
    项目用的是"白名单序列化器"：不在 WRITABLE_FIELDS / CREATE_ONLY_FIELDS
    里的字段一律置 read_only。这个默认拒绝是对的，但有一个致命失误模式：

        模型上 NOT NULL 的字段，忘了登记进白名单
        → 字段被 DRF **静默丢弃**
        → 插入撞 NOT NULL constraint
        → 中间件把 IntegrityError 统一映射成 409「数据已存在或正在被使用」
        → 用户看到的是"单号重复"，实际是"必填字段根本没写进去"

    这个失误在本项目已经发生过**两次**，而且都活过了全部单元测试：
      · WorkOrder.product / sales_order —— 工单新建恒 409
      · ProcessStep.route        —— 全站「新增工序」恒 409
    原因都是：单元测试直接 `Model.objects.create(...)` 建对象，
    **根本不经过序列化器**。所以必须专门有一个测试盯着"接口能不能建"。

    这条测试扫描所有白名单序列化器，断言"模型上必填（NOT NULL 且无默认值）
    的可编辑字段，在创建态必须不是 read_only"。

    两类合法例外，显式登记在 ALLOWED 里，并且**必须写清理由**：
      1. 服务端生成（单号类）
      2. 由专用 service 接口创建（不走 ModelViewSet 的 POST）
    """

    # (模型名, 字段名) -> 理由
    ALLOWED = {
        ("SalesOrder", "order_no"): "perform_create 里用 next_no() 生成",
        ("WorkOrder", "wo_no"): "perform_create 里用 next_no() 生成",
        ("DispatchList", "dispatch_no"): "dispatch_from_work_order 发号",
        ("DispatchList", "work_order"): "派工唯一入口是 service（防超派）",
        ("DispatchList", "workshop"): "派工唯一入口是 service（车间校验）",
        # 物模型属性只能经 ThingModelSerializer 的嵌套写创建，
        # /api/v1/open/ 下**没有** properties 独立端点，所以它不该单独可写。
        ("ThingProperty", "thing_model"): "只经物模型嵌套写，无独立端点",
        # BOM 行**不提供 POST**（BomViewSet.create 直接 405）：一行 BOM 必须
        # product/parent/level/path 成套成立，而 level/path 是派生值，
        # 让客户端逐个字段拼，等于把"整棵树的层级"交给前端算。
        # 结构调整走"删一行 + 加一行"（service/admin 侧），API 只开放叶子字段 PATCH。
        ("Bom", "product"): "BOM 行不提供 POST（create 返回 405），结构由 service/admin 建",
        ("Bom", "material_code"): "同上：BOM 行不提供 POST",
        ("Bom", "material_name"): "同上：BOM 行不提供 POST",
        # 盘点：单据由 `POST /wms/stock-counts/` 的**服务层**建（单号自己发、
        # 明细按账面库存自动生成）。明细行**没有对外 POST 入口** ——
        # 让客户端 POST 明细等于让它自己填"账面数"，而账面数是审计基准。
        ("StockCount", "count_no"): "建单时 next_no('CK') 生成",
        ("StockCount", "warehouse"): "建单服务参数（表头不开放 POST 字段）",
        ("StockCountLine", "count"): "明细只由建单服务 bulk_create，无对外 POST",
        ("StockCountLine", "location"): "同上：明细由服务从账面库存生成",
        ("StockCountLine", "material_code"): "同上：明细由服务从账面库存生成",
        ("StockCountLine", "material_name"): "同上：明细由服务从账面库存生成",
        ("StockCountLine", "batch_no"): "同上：明细由服务从账面库存生成",
        ("StockCountLine", "counted_by"): "盘点人由服务按当前用户写入",
        # ---- 以下 3 个是 IoT 接入侧的"服务端生成"字段 ----
        # 它们都是 CharField(blank=True) 且没给 default，所以在 Django 眼里
        # 是"NOT NULL 无默认"，但这**不代表**用户该在 POST 里填：
        #   · external_id 是外部目录同步时由采集服务回写的业务键
        #     （iot_service.process_job 里按 code='EXT-'+sha256(...) 生成），
        #     它的作用是和 external_source 一起构成唯一约束
        #     unique_external_iot_device —— 让客户端自己填，等于把
        #     "外部系统里那条记录叫什么"这个事实交给前端编造。
        #   · ingest_token_hash / inbound_token_hash 是令牌的**摘要**，
        #     服务端拿到明文令牌后自己算 sha256 存库；明文永远不回显。
        #     如果允许写摘要，客户端就能自己指定一个"我已知明文"的摘要，
        #     鉴权等于失效。
        # 这三条都不是"漏登记白名单"，而是设计上就不该出现在 POST body 里，
        # 因此按本测试 docstring 的第 1 类例外登记（而不是去改模型加 default）。
        ("Device", "external_id"): "目录同步时由采集服务生成（EXT-+sha256），与 external_source 组成唯一约束",
        ("Device", "ingest_token_hash"): "服务端对上报令牌算摘要后写入，明文不回显",
        ("NorthboundSystem", "inbound_token_hash"): "服务端对入向令牌算摘要后写入，明文不回显",
        # ---- 2026-10-27 补两条（此前的失败是既有缺陷，被这道闸门抓到）----
        # BomHeader 的 product / code 是**真必填**，已经补进
        # BomHeaderSerializer.CREATE_ONLY_FIELDS（那条是真 bug，不是例外）。
        # 剩 audited_by 这一条属于第 1 类例外：
        ("BomHeader", "audited_by"): "审核时才由 audit() 写入审核人；建单时不该由客户端填",
        # ThingProperty 与上面的 thing_model 同类：**没有独立的 POST 端点**，
        # 属性只经物模型嵌套写创建（thing_model_io 按 struct 里的 level 写入）。
        # 它是 CharField(blank=True) 且无 default，所以被这道闸门当成"必填"扫到。
        ("ThingProperty", "level"): "只经物模型嵌套写（thing_model_io 写 level），无独立端点",
        # ---- 2026-10-30 PM P0 协作层：评论（第 2 类例外，专用 service 接口）----
        # 评论**没有** POST /api/pm/comments/ 这种集合端点，只有
        # `POST /api/pm/items/<id>/comments/`：工作项来自 URL、作者是当前登录人。
        # 这两样**故意**不可写 —— 允许客户端传 author 等于允许它"替别人发言"，
        # 而那种请求会 201 成功、评论挂在别人名下，页面上看起来只是"他说了句话"。
        # 服务层为此专门有 test_comment_author_cannot_be_forged 盯着。
        ("PmComment", "item"): "工作项来自 URL（/items/<id>/comments/），无集合端点",
        ("PmComment", "author"): "作者恒为当前登录人，允许客户端指定等于允许冒名发言",
    }

    # 空集合：**所有 app 都受这条闸门保护**。
    # （openplatform 落地前这里曾临时排除它，已随其交付撤销。）
    SKIP_APPS = set()

    # 例外上限（棘轮）。加例外必须同时抬高这个数字并说明理由 ——
    # 否则闸门会被"顺手加一条 ALLOWED"悄悄放宽，最后形同虚设。
    # 当前 20 条 = 3 个服务端发号 + 2 个走专用 service + 1 个只经嵌套写
    #            + 3 个「Bom 不提供 POST」+ 8 个「盘点明细/表头不提供 POST」
    #            + 3 个「IoT 令牌摘要/外部ID 由服务端生成」。
    # 2026-10-19 从 6 → 9（BOM 开放叶子 PATCH 后首次被扫到）
    #            再从 9 → 17（盘点落地：表头与明细都由服务层建，没有对外 POST）。
    # 2026-10-25 从 17 → 20（openplatform 的 3 个服务端生成字段：external_id
    #            由目录同步写入、两个 *_token_hash 是服务端算的摘要。
    #            列入白名单是因为"创建态不可写"对它们**本来就是对的**，
    #            不是掩盖 bug）。
    # 2026-10-27 从 20 → 22：BomHeader.audited_by（审核时才写）、
    #            ThingProperty.level（只经嵌套写）。
    #            同批发现的 **BomHeader.product / code 是真 bug**，已补进
    #            CREATE_ONLY_FIELDS —— 加例外还是改代码，这里选了改代码。
    # 每次抬高都是一次**明确的、有理由的**放宽（闸门要求的正是这个），不是顺手加。
    # 2026-10-30 从 22 → 24：PmComment.item / PmComment.author。
    #            评论只有"挂在工作项下"这一种创建方式（POST /items/<id>/comments/），
    #            工作项来自 URL、作者是当前登录人 —— 两条都**不该**由客户端填。
    #            这不是漏登记，而是防冒名发言（见 ALLOWED 里那两条的注释）。
    MAX_ALLOWED = 24

    def test_allowed_list_does_not_grow_silently(self):
        """例外白名单是棘轮：要么不变，要么明确抬高上限。

        为什么要这条
        -----------
        上面那条闸门的价值全靠 ALLOWED 保持"少而都有理由"。
        一旦有人为了方便把报错字段加进 ALLOWED，闸门就永久失效，
        而且**不会有任何测试变红**——这正是本项目反复踩的"约束写在注释里、
        没人真的执行"的同一个坑。把它变成会红的断言。

        做法：先断言每条例外都写了理由（空理由一律拒绝），
        再断言条数不超过 MAX_ALLOWED。真需要加例外时，
        改 ALLOWED 的同时必须改 MAX_ALLOWED 并写清为什么 ——
        一次明确的、可见的决定，而不是静默放宽。
        """
        no_reason = [k for k, v in self.ALLOWED.items()
                     if not (isinstance(v, str) and v.strip())]
        self.assertEqual(
            no_reason, [],
            "ALLOWED 里的例外必须写明理由，以下没有：" + str(no_reason))
        self.assertLessEqual(
            len(self.ALLOWED), self.MAX_ALLOWED,
            f"例外白名单从 {self.MAX_ALLOWED} 条涨到 {len(self.ALLOWED)} 条。"
            f"加例外等于让创建态可达性闸门放行一类字段 —— "
            f"请确认这不是在掩盖真 bug，然后同步提高 MAX_ALLOWED 并写明理由。")

    def test_required_fields_are_reachable_on_create(self):
        import inspect

        from django.apps import apps

        from common.serializers import WhitelistModelSerializer

        subs = []
        for app in apps.get_app_configs():
            if app.name in self.SKIP_APPS:
                continue
            try:
                mod = __import__(f"{app.name}.serializers", fromlist=["x"])
            except Exception:  # noqa: BLE001 - 没有 serializers 的 app 正常跳过
                continue
            for obj in vars(mod).values():
                if (inspect.isclass(obj)
                        and issubclass(obj, WhitelistModelSerializer)
                        and obj is not WhitelistModelSerializer
                        and obj not in subs):
                    subs.append(obj)

        self.assertGreater(len(subs), 5, "扫描到的序列化器太少，闸门本身可能失效")

        problems = []
        for ser_cls in subs:
            writable = getattr(ser_cls, "WRITABLE_FIELDS", None)
            # 全字段只读 = 有专用写入入口（如 BOM 走 PUT /products/{id}/bom/），
            # 这类序列化器本来就不该支持 POST，跳过。
            if writable is not None and len(writable) == 0:
                continue
            model = ser_cls.Meta.model
            allowed = set(getattr(ser_cls, "WRITABLE_FIELDS", set())) | \
                set(getattr(ser_cls, "CREATE_ONLY_FIELDS", set()))
            create_state = ser_cls()
            for f in model._meta.fields:
                if f.primary_key or not f.editable or f.auto_created:
                    continue
                if f.null or f.has_default():
                    continue
                key = (model.__name__, f.name)
                if f.name in allowed or key in self.ALLOWED:
                    continue
                rd = create_state.fields.get(f.name)
                if rd is not None and not rd.read_only:
                    continue
                problems.append(
                    f"{model.__name__}.{f.name}：模型上必填，但创建态不可写，"
                    f"POST 时会被静默丢弃 → 409")

        msg = (
            "以下字段会导致「新建」恒失败（不报错，只返回 409「数据已存在」）。"
            "修法：加进对应序列化器的 CREATE_ONLY_FIELDS；"
            "如果它是服务端生成或走专用 service 接口，加进本测试的 ALLOWED 并写明理由。"
        )
        self.assertEqual(problems, [], msg + " " + "；".join(problems))


def _multiline_inline_comments(text):
    r"""返回模板源码里所有**跨行**行内注释（``{# … #}``）的起始下标。

    为什么提成模块级函数而不是写进测试里：闸门（扫全量模板）和"自证"
    （拿已知答案的样本喂它）必须用**同一份**判据。各写一份的话两边会各自漂移，
    自证就变成了自欺 —— 本项目在"判据正则必须模块级共用一份"上已经吃过亏。

    判定要点：
      · ``{#`` 后到 ``#}`` 之间出现换行 → 命中（Django 的行内注释正则不带 DOTALL）
      · 未闭合的 ``{#`` 不在这里报，交给模板编译去报（这里只负责"跨行"这一件事）
    """
    hits = []
    i = text.find("{#")
    while i != -1:
        end = text.find("#}", i + 2)
        if end == -1:
            break
        if "\n" in text[i:end]:
            hits.append(i)
        i = text.find("{#", end + 2)
    return hits


class AllTemplatesCompileTests(TestCase):
    """**所有**模板都必须能编译。

    为什么需要这条（而不是靠视图测试）
    ----------------------------------
    视图测试只覆盖"被点到的页面"。`templates/app/twin.html` 是独立页面
    （不 extends base.html），**没有任何视图测试命中它** —— 它写坏了
    `manage.py test` 会全绿，只有真打开 `/app/twin/` 才会 500。

    这不是假想：本项目真的发生过一次 —— 为了解释"每个 static 资源都要带版本戳"，
    在 **HTML 注释**里写出了模板标签的字面量。Django **在 HTML 注释里照样解析
    模板标签**，于是整个模板编译失败、所有页面 500。而当时前端 1410 条断言全绿
    （smoke 只把模板当文本读，从不经过模板引擎），`manage.py check` 也不编译模板。
    唯一拦住它的是视图测试真渲染了一次那个页面 —— 而那个页面恰好有测试。

    也就是说：**那次是运气好**（坏在 base.html 上）。坏在 twin.html 上就没人拦。
    """

    def test_all_templates_compile(self):
        import glob
        import os

        from django.conf import settings
        from django.template.loader import get_template

        base = os.path.join(str(settings.BASE_DIR), "templates")
        rels = sorted(
            p.replace(os.sep, "/").split("templates/", 1)[1]
            for p in glob.glob(os.path.join(base, "**", "*.html"),
                               recursive=True))

        # 先防空转：路径写错时 glob 返回空列表，循环一次都不跑 = 永远绿的假断言。
        # 这正是本项目反复踩的"判据比失败模式窄"的同类错误。
        self.assertGreater(len(rels), 3,
                           f"只扫到 {len(rels)} 个模板，判据可能写废了（路径：{base}）")

        broken = []
        for rel in rels:
            try:
                get_template(rel)   # 编译不过会抛 TemplateSyntaxError
            except Exception as e:  # noqa: BLE001 - 要的是"哪个坏了"，不是类型
                broken.append(f"{rel}: {type(e).__name__}: {e}")

        # 用 subTest 而不是第一个就 fail：一次报出所有坏模板，省一轮往返
        for item in broken:
            with self.subTest(broken=item):
                self.fail(f"模板编译失败 —— {item}")

        self.assertEqual(broken, [], f"{len(broken)}/{len(rels)} 个模板编译失败")

    def test_no_multiline_inline_comment(self):
        r"""模板里**不许出现跨行的行内注释**（``{# … #}``）。

        为什么单独一条：Django 的行内注释正则不带 DOTALL，**换行就不算注释**了 ——
        它既不报错、也不 500、模板照样编译通过，只是那段原文会被**渲染到页面上**。
        也就是说：所有"编译 / 断言 / 冒烟"三条防线全绿，页面上多一坨字，
        只有真去看那一屏才会发现。

        本项目已经踩过两次：
          · base.html  —— 顶栏上方出现过一段裸露的源码
          · templates/admin/index.html —— 达成率卡片里印出一大段说明文字（2026-10-21）
        两次都是"想写清楚为什么"的时候顺手用了 {# … #}。所以这里加机械闸门：
        要写多行说明，一律用 ``{% comment %} … {% endcomment %}``。
        """
        import glob
        import os

        from django.conf import settings

        base = os.path.join(str(settings.BASE_DIR), "templates")
        paths = sorted(glob.glob(os.path.join(base, "**", "*.html"),
                                 recursive=True))
        # 防路径写错变成 0 个文件全过（同 test_all_templates_compile 的教训）
        self.assertGreater(len(paths), 3,
                           f"只扫到 {len(paths)} 个模板，判据可能写废了（路径：{base}）")

        bad = []
        for path in paths:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            rel = path.replace(os.sep, "/").split("templates/", 1)[1]
            for hit in _multiline_inline_comments(text):
                line = text.count("\n", 0, hit) + 1
                bad.append(f"{rel}:{line}")
        self.assertEqual(bad, [],
                         "以下位置的行内注释跨行了，会被当正文渲染到页面上："
                         + "、".join(bad))

    def test_multiline_comment_detector_self_check(self):
        """自证：上面那条闸门真的能变红。

        只写"扫描器 + 断言全绿"是不够的 —— 扫描器自己写错（正则匹配不到）
        也会全绿，而且绿得毫无区别。所以拿两段**已知答案**的文本喂它：
        多行必须命中，单行必须不命中。
        """
        bad_sample = "<p>a</p>\n{# 第一行\n   第二行 #}\n<p>b</p>"
        good_single = "<p>a</p>{# 只有一行 #}<p>b</p>"
        good_comment_block = ("<p>a</p>\n{% comment %}\n第一行\n第二行\n"
                              "{% endcomment %}\n<p>b</p>")

        self.assertEqual(len(_multiline_inline_comments(bad_sample)), 1,
                         "跨行的 {# … #} 必须被检出（否则闸门是假绿）")
        self.assertEqual(_multiline_inline_comments(good_single), [],
                         "单行行内注释是合法的，不许误报")
        self.assertEqual(_multiline_inline_comments(good_comment_block), [],
                         "comment 块本来就是多行的，不许误报")


class StaticVersionTests(SimpleTestCase):
    """静态资源版本戳必须"改了就变"，否则开发时改 JS 看不到效果。

    ## 为什么值得钉

    `settings.STATIC_VERSION` 是**模块级常量**：进程启动时算一次，之后冻住。
    于是改了 `static/js/*.js` 而不重启后端 → 页面吐出的 `?v=` 还是旧的 →
    浏览器继续用缓存里的旧脚本。症状是"我明明改了，页面上没变化"，而排查方向
    通常先往模板缓存、浏览器强刷、构建链上找。

    实测代价：这一轮因为同一个坑重启过 3 次开发服务器（每次都要先排除一遍
    别的原因）。而 `static/` 只有 232 个文件，`os.walk` 一遍 1~2ms ——
    根本没有必要为此重启。

    改成每次渲染现算（`common/static_version.py`，1 秒 TTL）之后，
    这条测试保证它不会退回去。
    """

    @override_settings(DEBUG=True)
    def test_version_follows_mtime_under_debug(self):
        """DEBUG 下把某个静态文件的 mtime 往后挪，版本戳必须跟着变。

        ⚠ 必须 `@override_settings(DEBUG=True)`：`manage.py test` 默认 DEBUG=False，
          不加这个装饰器的话 `current_static_version()` 会走"返回 settings 常量"
          那条路，测试**永远绿**而什么都没测 —— 又是一个假守卫。
          下面那句 assertTrue 就是为了钉死这一点：override 若失效，这条会红，
          而不是变成静默 skip。
        """
        self.assertTrue(settings.DEBUG,
                        "override_settings(DEBUG=True) 没生效 —— 这条测试就会变成假绿")
        # ⚠ **必须经由 context processor 取值**，不能直接调 `current_static_version()`。
        #   直接调底层函数的话，就算把 `asset_version` 改回 `settings.STATIC_VERSION`
        #   （冻结常量，也就是这次要修的那个 bug），这条测试照样绿 —— 因为被测的是
        #   "底层函数会不会变"，而真实使用路径是"模板里 `{{ STATIC_VERSION }}` 取到什么"。
        #   这个差别在第一次写这条测试时被我漏了，变异自证才发现（改回旧实现仍然 OK）。
        from common.context_processors import asset_version
        from common.static_version import reset_cache

        def current():
            return asset_version(None)["STATIC_VERSION"]

        path = str(settings.BASE_DIR / "static" / "js" / "twin_zone.js")
        st = os.stat(path)
        try:
            reset_cache()
            before = current()

            # ⚠ 目标 mtime 必须用 **time.time() + 3600**，不能用 `st.st_mtime + 3600`。
            #   原因：`_derive_from_mtime()` 取的是整个 static 目录的**最大** mtime。
            #   如果别的文件比"本文件 +1h"还新，版本戳就不会变，测试红在一个与被测
            #   逻辑无关的原因上 —— 而这项目里随时有别的 worker 在写 `static/`。
            #   实测踩到（2026-11-01）：twin_zone.js +1h = 20:52:49，而
            #   twin_asset_drawer.js 被写到 21:03:55 → 红，且报错文案
            #   「静态文件 mtime 变了而版本戳没变」把人指向错误根因。
            #   取"当前时刻 +1h"则一定晚于任何"此刻正在写"的文件。
            target = time.time() + 3600
            os.utime(path, (target, target))

            # 前提守卫：确认它现在**真的是**全目录最新。
            # 为什么需要：前提不成立时，下面那条 assertNotEqual 的失败**没有信息量**
            # —— 它会指向"版本戳不跟随 mtime"，而真实原因是"有别的文件更新"。
            # 这条断言把"前提"和"结论"分开，让人一眼看出是环境抢跑还是实现坏了。
            newest_other = 0.0
            for dirpath, _dirs, files in os.walk(str(settings.BASE_DIR / "static")):
                for name in files:
                    fp = os.path.join(dirpath, name)
                    if fp == path:
                        continue
                    try:
                        newest_other = max(newest_other, os.path.getmtime(fp))
                    except OSError:
                        continue        # 文件正好被删/无权限：跳过，不让它拖垮测试
            self.assertGreater(
                target, newest_other,
                "前提不成立：目标文件的 mtime 不是全目录最新 —— "
                "此时版本戳不变与「是否跟随 mtime」无关，本条断言没有信息量")

            reset_cache()          # 越过 1 秒 TTL，否则会命中缓存
            after = current()

            self.assertNotEqual(
                before, after,
                "静态文件 mtime 变了而版本戳没变 —— 浏览器会继续用旧 JS，"
                "表现为「改了代码看不到变化」")
        finally:
            # 必须还原：这个文件是真实工作区文件，弄脏了会污染别的测试
            # （`twin_zone.test.js` 会读它）以及别人正在看的页面。
            os.utime(path, (st.st_atime, st.st_mtime))

    @override_settings(DEBUG=True)
    def test_ttl_merges_repeated_calls(self):
        """1 秒内重复调用共用一次结果 —— 一个页面里几十个 {% static %} 不该 walk 几十次。"""
        from common.static_version import current_static_version, reset_cache

        reset_cache()
        first = current_static_version()
        self.assertEqual(first, current_static_version())
        self.assertRegex(first, r"^\d{8}-\d{6}$", "版本戳格式应为 YYYYMMDD-HHMMSS")
