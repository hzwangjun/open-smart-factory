"""BOM 展开树（``mdm/bom_tree.py`` + ``GET /mdm/boms/tree/``）的回归测试。

契约：``report/bom_tree_contract.md``（任务 #7 重做版）

本文件钉的是**树结构的坏法**，不是字段快照 —— 因为这些坏法全都不报错：

1. **用量只对它的父生效**（硬规则 1）。跨层相加 / 跨单位汇总出来的"总用量"
   是假数（个 + m + kg），所以 ``counts`` 里一个数量字段都不许有（T10）。
2. **同一个 ``product_id`` 可能出现多次**，``repeat_of`` 指向首次出现的 path，
   且**必须继续展开**（T4）。折叠掉的话"这个成品用了几种料"就数不出来。
3. **环与深度**：DB 只能拦自环，``A→B→A`` 拦不住。坏法不是报错，
   是无限递归把进程打死 —— 墙屏上表现为整块屏白了（T7）。
4. **半成品只写了 material_code 没建 FK** 时，树在那一层**静默停止展开**，
   用户以为"布就是最底层"（T6，契约 §9 R1）。
5. **默认视图只给成品**：产品表里混进半成品后，产品档案页与
   ``/mdm/choices`` 的下拉都会被挤（T13，契约 §9 R4）。
6. **``category`` 只对成品必填**（T14）：半成品填一个袋型枚举是语义污染，
   会让"按袋型统计产量"把布也算进去。
"""

import tempfile
from decimal import Decimal
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from common.tests import make_user
from mdm.bom_tree import (CODE_MESSAGES, MAX_DEPTH, OUT_OF_SCOPE_CODES,
                          SEVERITY as SEVERITY_MAP, audit, build_payload)
from mdm.models import (Bom, Machine, ProcessRoute, ProcessStep, Product,
                        ProductType)

TREE_URL = "/api/v1/mdm/boms/tree/"


class BomTreeBase(TestCase):
    """造一棵最小的三层树：成品 → 半成品（布/淋膜）→ 原料（粒子）。

    刻意**不用** ``WorldMixin``：那个夹具的产品是"只有一层的档案数据"，
    而这里要的是一棵**多层**树。混用会让"树为什么是这样"变得难以推导。
    """

    @classmethod
    def setUpTestData(cls):
        from dashboard.roles import sync_roles

        sync_roles()
        # 成品
        cls.fin = Product.objects.create(
            code="QA-BT-FIN", name="测试立体袋", category="sterilization",
            workshop="bag")
        # 另一个成品（另一车间），用来验证权限剪枝
        cls.fin_other = Product.objects.create(
            code="QA-BT-FIN2", name="别车间成品", category="vest",
            workshop="fabric")
        # 半成品
        cls.semi_bu = Product.objects.create(
            code="QA-BT-SBU", name="测试布", product_type=ProductType.SEMI,
            workshop="fabric")
        cls.semi_co = Product.objects.create(
            code="QA-BT-SCO", name="测试单淋膜", product_type=ProductType.SEMI,
            workshop="coating")
        # 没有 BOM 的成品（T2）
        cls.fin_nobom = Product.objects.create(
            code="QA-BT-NOBOM", name="没建BOM的成品", category="roll",
            workshop="bag")

        # 立体袋（4 层）：袋 → 单淋膜布 1140kg
        cls.row_co = cls._mk(cls.fin, material=cls.semi_co, qty="1140.000",
                             loss="6.00", unit="kg")
        # 半成品的 BOM 用**每 1 吨产出**做基准（规格 §3.5）：
        # 单淋膜布 1 吨 = 布 833.333 + PE 淋膜料 166.667（**不是"膜 + 胶"**）
        cls.row_bu = cls._mk(cls.semi_co, material=cls.semi_bu, qty="833.333",
                             loss="2.00", unit="kg")
        cls.row_pe = cls._mk(cls.semi_co, material_code="QA-M-PE",
                             material_name="PE 淋膜料", qty="166.667",
                             loss="3.00", unit="kg")
        # 布 1 吨 = PP 粒子 995 + 助剂 5（叶子：只有 material_code）
        cls.row_gr = cls._mk(cls.semi_bu, material_code="QA-M-PP",
                             material_name="PP 粒子", qty="995.000",
                             loss="2.00", unit="kg")
        cls.row_aid = cls._mk(cls.semi_bu, material_code="QA-M-AID",
                              material_name="抗静电母粒", qty="5.000",
                              loss="2.00", unit="kg")
        # 第二个成品（背心袋，3 层）**直接**吃布 140.4kg。
        # 这才是 `repeat_of` 的合法场景：同一条物料出现在**两个不同产品**下，
        # 用量不同（950 vs 140.4）。同一产品内出现两次是「父子双挂」，见 T15。
        cls.row_bu2 = cls._mk(cls.fin_other, material=cls.semi_bu,
                              qty="140.400", loss="6.00", unit="kg")

    @classmethod
    def _mk(cls, product, material=None, material_code="", material_name="",
            qty="1.000", loss="0.00", unit="个", parent=None):
        """建一条 BOM 行；``parent=None`` 时自动挂在该产品的根行下。

        测试只关心"谁用谁、用多少"，不该每行都要先建根行 ——
        这层封装也让"根行缺失"这种脚手架错误不会混进断言里。
        """
        if parent is None:
            parent = cls._root(product)
        return Bom.objects.create(
            product=product, parent=parent, material=material,
            material_code=material_code, material_name=material_name,
            quantity=Decimal(qty), loss_rate=Decimal(loss), unit=unit)

    @classmethod
    def _root(cls, product):
        """根行。**基准就是根行的 unit**：成品按"万个"、半成品按"吨"。

        这不是格式问题：半成品若写成 `万个`，"1 万个布 = 995 kg 布"是循环定义
        （布不按"个"计量），A4 会直接报错（规格 §3.5）。
        """
        root = Bom.objects.filter(product=product, parent__isnull=True).first()
        if root is None:
            unit = "万个" if product.product_type == ProductType.FINISHED else "吨"
            root = Bom.objects.create(product=product, quantity=1, unit=unit)
        return root

    # ---------- 取树的小工具 ----------
    def tree(self):
        return build_payload()

    @staticmethod
    def find(node_list, predicate):
        """深度优先找第一个满足条件的节点。"""
        for node in node_list:
            if predicate(node):
                return node
            hit = BomTreeBase.find(node["children"], predicate)
            if hit is not None:
                return hit
        return None

    @staticmethod
    def all_nodes(node_list):
        for node in node_list:
            yield node
            yield from BomTreeBase.all_nodes(node["children"])


# ============================================================
# T1 / T2：三类节点与 bom_id
# ============================================================
class NodeShapeTests(BomTreeBase):
    def test_T1_root_is_group_and_each_finished_is_product_node(self):
        """T1：树根是 ``group``（"成品袋"），其下每个成品一个 ``product`` 节点。

        为什么必须是 group 而不是把成品直接当根：根节点是**唯一**能表达
        "这些成品属于同一类东西"的位置。少这一层，前端要自己在渲染时
        造一个假根 —— 那是把数据形状的责任挪到了渲染层。
        """
        payload = self.tree()
        self.assertEqual(len(payload["nodes"]), 1)
        root = payload["nodes"][0]
        self.assertEqual(root["kind"], "group")
        self.assertEqual(root["label"], "成品袋")
        self.assertIsNone(root["id"], "group 不是数据库行，id 必须是 null")
        self.assertIsNone(root["product_id"])

        kinds = {c["kind"] for c in root["children"]}
        self.assertEqual(kinds, {"product"})
        labels = {c["label"] for c in root["children"]}
        self.assertIn("QA-BT-FIN 测试立体袋", labels)
        # 没有 BOM 的成品也要出现在树上（否则用户以为产品不在系统里）
        self.assertIn("QA-BT-NOBOM 没建BOM的成品", labels)

    def test_T2_product_node_bom_id_and_empty_children(self):
        """T2：``product`` 节点的 ``bom_id`` = 该产品 BOM 根行；无 BOM → null + []。

        ⚠ ``children`` 必须是 ``[]`` 而不是 ``null``：前端直接 ``map``，
        拿到 null 会当场炸（这是空数组与"没有这个字段"的区别）。
        """
        root = self.tree()["nodes"][0]
        node = self.find(root["children"], lambda n: n["label"].startswith("QA-BT-FIN "))
        self.assertIsNotNone(node)
        self.assertEqual(node["bom_id"], self._root(self.fin).pk)

        nobom = self.find(root["children"],
                          lambda n: n["label"].startswith("QA-BT-NOBOM"))
        self.assertIsNone(nobom["bom_id"], "没建 BOM 的产品 bom_id 必须是 null")
        self.assertEqual(nobom["children"], [])

    def test_I3_move_rewrites_whole_subtree(self):
        """I3：改 ``parent`` 后整棵子树的 path/level 必须跟着改。

        这是**唯一**会破坏整棵树的操作，而且坏法不报错：后代 path 没跟着改，
        子树就从所有 ``path LIKE`` 查询里消失（数据还在库里）。
        所以这条不是"测一下 save()"，是测"树的自愈能力"。

        ⚠ 2026-10-27 修：原来这里把 `row_gr`（属于半成品 semi_bu）挂到了
        `self._root(self.fin)`（成品 fin 的根）下 —— 那是**跨产品**移动，
        和本条注释写的"仍在同一产品内"正好相反。
        加了 BOM 单头之后 `Bom.save()` 会拒绝跨单/跨产品的 parent（那会画出
        跨版本的枝条），这条就红了 —— 红得对：它测的东西和它说的不是一回事。
        现在改成在**同一产品内**移动（临时建一个中间节点，测完删掉，
        不动 `setUpTestData` 的共享夹具，否则别的用例的计数断言会跟着变）。
        """
        # 在 semi_bu 自己的树里造一个中间节点当新父
        stub = Bom.objects.create(
            product=self.semi_bu, parent=self._root(self.semi_bu),
            material_code="QA-M-STUB", material_name="临时中间件",
            quantity=1, unit="kg")
        try:
            before = self.row_gr.path
            self.row_gr.parent = stub
            self.row_gr.save()

            self.assertNotEqual(before, self.row_gr.path)
            # ⚠ `path` 本身**以 "/" 结尾**（形如 `000006/000011/`），
            # 所以这里不能再拼一个 "/" —— 拼了就变成 `...//` 永远不匹配。
            # 第一版就是这么写错的，红在断言上而不是代码上。
            self.assertTrue(self.row_gr.path.startswith(stub.path),
                            f"{self.row_gr.path} 应位于 {stub.path} 之下")
            self.assertGreater(len(self.row_gr.path), len(stub.path))
            self.assertEqual(self.row_gr.level, stub.level + 1)
        finally:
            # 删中间节点前先把子行挪回根，否则 CASCADE 会连 row_gr 一起删
            self.row_gr.parent = self._root(self.semi_bu)
            self.row_gr.save()
            stub.delete()

    def test_subtree_helpers_are_path_based(self):
        """``subtree_ids()`` 一条 LIKE 前缀扫描，必须含自己。"""
        ids = set(self._root(self.semi_bu).subtree_ids())
        self.assertIn(self._root(self.semi_bu).pk, ids)
        self.assertIn(self.row_gr.pk, ids)
        self.assertNotIn(self.row_co.pk, ids, "别的产品的行不该落进来")


# ============================================================
# T3 / T4：用量与重复出现
# ============================================================
class QuantityTests(BomTreeBase):
    def test_T3_net_quantity_matches_model(self):
        """T3：``net_quantity == quantity × (1+loss_rate/100)``，且是字符串。

        为什么必须和模型方法**同一个值**：树上的"实际需求"若自己算一遍，
        两处迟早就分叉，而分叉出来的数字没人会对账（一个说 0.824、一个说 0.82）。
        """
        root = self.tree()["nodes"][0]
        node = self.find(root["children"],
                         lambda n: n["kind"] == "bom" and n["id"] == self.row_bu.pk)
        self.assertIsNotNone(node)
        self.assertEqual(node["quantity"], "833.333")
        self.assertEqual(node["loss_rate"], "2.00")
        self.assertEqual(node["net_quantity"],
                         f"{Decimal('833.333') * Decimal('1.02'):.3f}")
        # 与模型方法逐位对齐
        self.assertEqual(node["net_quantity"],
                         f"{self.row_bu.net_quantity():.3f}")
        self.assertIsInstance(node["quantity"], str,
                              "Decimal 必须用字符串下发，避免浮点误差")

    def test_T4_repeat_marks_first_path_and_keeps_expanding(self):
        """T4：同一 product_id 第二次出现 → ``repeat_of`` 指向首次 path，且用量可不同。

        场景取自业务规格：布既是"立体袋（经单淋膜布）"的投入，也是
        "背心袋（直接吃布）"的投入 —— 同一条物料、两个父、两个用量
        （950 kg vs 140.4 kg）。这正是"用量不能挂在 Product 上"的直接证据。

        关键的后半句：**仍然继续展开**。折叠掉的话，第二个父下看不到子件，
        "这个成品用了几种料"就数不出来了（而用户恰恰要这个）。

        ⚠ 合法重复**只发生在跨产品**。同一产品内的重复是「父子双挂」，
        会让 MRP 需求翻倍 —— 那是 T15 要报的错，不是这条要放过的情形。
        """
        root = self.tree()["nodes"][0]
        first = self.find(root["children"], lambda n: n["id"] == self.row_bu.pk)
        second = self.find(root["children"], lambda n: n["id"] == self.row_bu2.pk)

        self.assertIsNone(first["repeat_of"], "首次出现必须是 null")
        self.assertEqual(second["repeat_of"], first["path"],
                         "第二次出现的 repeat_of 必须指向首次的 path")
        # 两次是同一条物料（product_id 相同），但用量不同
        self.assertEqual(first["product_id"], second["product_id"])
        self.assertNotEqual(first["quantity"], second["quantity"])
        # 第二次出现仍然要展开出"PP 粒子 / 抗静电母粒"
        self.assertTrue(second["children"], "重复出现的节点也必须展开")


# ============================================================
# T5：上限（truncated 与"这就是全部"是两种可见状态）
# ============================================================
class TruncateTests(BomTreeBase):
    def test_T5_depth_limit_sets_truncated(self):
        """T5：深度超限 → ``axis.truncated=True`` + ``depth_limit`` 警告。

        为什么不能"悄悄截断"：截断后的树看起来和"这就是全部"一模一样，
        用户会据此认定"我的 BOM 只有 4 层"。所以必须有一个可见标志。
        """
        # 造一条比上限更深的半成品链：成品 → s0 → s1 → ... → s8
        parent = self.fin
        prev_material = None
        for i in range(MAX_DEPTH + 2):
            semi = Product.objects.create(
                code=f"QA-BT-CHAIN-{i}", name=f"链路{i}",
                product_type=ProductType.SEMI, workshop="fabric")
            self._mk(parent, material=semi, qty="1.000", unit="个")
            parent = semi

        payload = self.tree()
        self.assertTrue(payload["axis"]["truncated"],
                        "深度超过上限时 axis.truncated 必须为 true")
        codes = {w["code"] for w in payload["warnings"]}
        self.assertIn("depth_limit", codes)
        self.assertEqual(payload["axis"]["max_depth"], MAX_DEPTH)


# ============================================================
# T6：B2 审计（"该建 FK 却没建"）
# ============================================================
class LeafAuditTests(BomTreeBase):
    def test_T6_leaf_code_matching_product_is_flagged(self):
        """T6：叶子行的 ``material_code`` 命中某个 ``Product.code`` → 必须报出来。

        这是本轮最危险的静默失败：那行**不会**展开（因为 material 为空），
        界面上布就是一个叶子，用户以为"布就是最底层"，
        而"布的原材料是粒子"这条数据永远画不出来 —— 没有任何页面会报警。
        """
        # 故意写成"有 Product 但没建 FK"的形态
        bad = self._mk(self.fin, material=None,
                       material_code=self.semi_bu.code,
                       material_name="本该是 FK 的布", qty="1.000", unit="m")

        report = audit()
        codes = {e["code"] for e in report["errors"]}
        self.assertIn("leaf_code_is_product", codes,
                      "审计必须报出'叶子编码命中 Product.code'")
        self.assertTrue(any(e.get("bom_id") == bad.pk for e in report["errors"]),
                        "错误里必须带上是哪一行")

        # 树接口也要在 warnings 里露头（用户能看见的那一侧）
        payload = self.tree()
        warn_codes = {w["code"] for w in payload["warnings"]}
        self.assertIn("leaf_code_matches_product", warn_codes)

    def test_clean_data_has_no_audit_errors(self):
        """反向断言：本文件造的正常数据必须零错误 —— 否则上面那条测试无意义。"""
        report = audit()
        self.assertEqual(report["errors"], [],
                         f"夹具数据本身就有结构错误：{report['errors']}")

    def test_check_command_exits_nonzero_on_error(self):
        """``check_bom_tree`` 有错误时必须以非 0 退出码结束。

        为什么这条单独测：CI 与上线脚本靠**退出码**拦住"树是坏的"。
        一个只会打印错误、退出码却是 0 的检查命令，看起来在工作，
        实际上从来没有拦住过任何一次部署 —— 这比没有检查更糟。
        """
        self._mk(self.fin, material=None, material_code=self.semi_bu.code,
                 material_name="本该是 FK", qty="1.000", unit="m")
        with self.assertRaises(SystemExit) as ctx:
            call_command("check_bom_tree", stdout=StringIO())
        self.assertEqual(ctx.exception.code, 1)

    def test_material_code_with_two_names_is_an_error(self):
        """同一个 ``material_code`` 出现两个 ``material_name`` → 错误。

        规格 §6 规则 11：`M-PE-01` 曾被同时当"淋膜级"和"吹膜级"用，
        而采购按 code 下单 —— 同一个码两个含义，采购单就分不清买哪种，
        而两行各自看起来都对，界面不会报任何矛盾。
        """
        Bom.objects.create(product=self.fin, parent=self._root(self.fin),
                           material_code="QA-M-DUP", material_name="名字甲",
                           quantity=1, unit="kg")
        Bom.objects.create(product=self.fin_other,
                           parent=self._root(self.fin_other),
                           material_code="QA-M-DUP", material_name="名字乙",
                           quantity=1, unit="kg")
        codes = {e["code"] for e in audit()["errors"]}
        self.assertIn("material_name_inconsistent", codes)


# ============================================================
# revision：ETag 稳定性（"什么都没改，哈希不许变"）
# ============================================================
class RevisionTests(BomTreeBase):
    def test_revision_is_stable_when_nothing_changes(self):
        """同一份数据两次构建必须得到同一个 ``revision``。

        不稳定的坏法：ETag 天天变 → 304 永远打不中（浏览器每次都重下 10 KB），
        而**功能看起来完全正常**，没人会发现缓存白做了。
        这类抖动通常来自 dict 键序、时间戳混进哈希、或查询没排序。
        """
        self.assertEqual(self.tree()["revision"], self.tree()["revision"])

    def test_revision_changes_when_quantity_changes(self):
        """改了用量 → 哈希必须变（否则 304 会命中旧树，屏幕上永远是旧数字）。"""
        before = self.tree()["revision"]
        self.row_bu.quantity = Decimal("0.900")
        self.row_bu.save(update_fields=["quantity"])
        self.assertNotEqual(before, self.tree()["revision"])


# ============================================================
# T7：环 —— 自环由 DB 拦，深环由展开时拦
# ============================================================
class CycleTests(BomTreeBase):
    def test_T7a_self_reference_rejected_by_database(self):
        """T7a：A 的 BOM 里出现 A → 数据库 CheckConstraint 直接拒绝。

        为什么一定要 DB 拦：admin / shell / 导入脚本都不经过序列化器，
        应用层校验在这些入口是**不存在**的。
        """
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Bom.objects.create(product=self.fin,
                                   parent=self._root(self.fin),
                                   material=self.fin, quantity=1)

    def test_T7b_deep_cycle_stops_and_warns(self):
        """T7b：A→B→A 展开时停住、标 ``cycle``、``warnings`` 出 ``bom_cycle``。

        深环 DB 拦不住（两行各自都合法）。若不挡，递归会一直转 ——
        不是抛异常，是把 worker 卡死，在墙屏上表现为整块屏白了。
        """
        cyc_a = Product.objects.create(
            code="QA-BT-CYC-A", name="环A",
            product_type=ProductType.SEMI, workshop="fabric")
        cyc_b = Product.objects.create(
            code="QA-BT-CYC-B", name="环B",
            product_type=ProductType.SEMI, workshop="fabric")
        self._mk(self.fin, material=cyc_a, qty="1.000", unit="个")
        self._mk(cyc_a, material=cyc_b, qty="1.000", unit="个")
        self._mk(cyc_b, material=cyc_a, qty="1.000", unit="个")

        payload = self.tree()
        node = self.find(payload["nodes"], lambda n: n.get("cycle") is True)
        self.assertIsNotNone(node, "环上的节点必须标 cycle=true")
        self.assertEqual(node["children"], [], "标了 cycle 的节点不再展开子件")
        codes = {w["code"] for w in payload["warnings"]}
        self.assertIn("bom_cycle", codes)

        # 审计侧也要扫得出来
        errs = {e["code"] for e in audit()["errors"]}
        self.assertIn("bom_cycle", errs)


# ============================================================
# T8 / T9：权限与缓存
# ============================================================
class ScopeAndCacheTests(BomTreeBase):
    def _login_workshop_director(self, workshops, name):
        from common.models import UserWorkshop

        user = make_user(name, role="车间主任")
        for ws in workshops:
            UserWorkshop.objects.create(user=user, workshop=ws)
        self.client.force_login(user)
        return user

    def test_T8_workshop_user_sees_only_own_branch_and_hidden_count(self):
        """T8：车间主任只看到自己车间的产品枝，且 ``hidden_products > 0``。

        "只有 1 个成品"和"有 3 个成品你只能看 1 个"是**两种现实**，
        不许压成同一个（空间树的 hidden_zone_count 是同一条）。
        另外：结构**不剪枝** —— 根节点永远在，用户永远知道自己看到的是一棵树。
        """
        self._login_workshop_director(["fabric"], "qa_bt_dir_fabric")
        r = self.client.get(TREE_URL)
        self.assertEqual(r.status_code, 200, r.content[:300])
        payload = r.json()

        labels = [n["label"] for n in payload["nodes"][0]["children"]]
        self.assertTrue(any("QA-BT-FIN2" in x for x in labels),
                        "本车间(fabric)的成品必须出现")
        self.assertFalse(any("QA-BT-FIN " in x for x in labels),
                         "别车间(bag)的成品不该出现")
        self.assertEqual(payload["nodes"][0]["kind"], "group",
                         "根节点不因权限消失（结构不剪枝）")

        hidden = [w for w in payload["warnings"]
                  if w["code"] == "scope_filtered"]
        self.assertTrue(hidden, "被藏起来的成品数必须显式给出")
        self.assertGreater(hidden[0]["hidden_products"], 0)

    def test_T8b_counts_follow_visible_scope(self):
        """``counts`` 与 ``nodes`` 同口径（可见），不是全厂数。

        否则会出现"counts 说 3 个成品、树上只有 1 个节点"这种
        没法向用户解释的差 —— 差值在 ``hidden_products`` 里，是**另一个数**。
        """
        self._login_workshop_director(["fabric"], "qa_bt_dir_fabric2")
        payload = self.client.get(TREE_URL).json()
        node_count = len(payload["nodes"][0]["children"])
        self.assertEqual(payload["counts"]["products"], node_count)

    def test_product_query_param_is_rejected_not_ignored(self):
        """``?product=`` 不支持 → 必须 **400**，不能静默忽略。

        契约 §3.1 只有"一棵总树"。静默忽略的后果：调用方以为按产品过滤了、
        省了流量，实际每次都拉全量 —— 今天 16KB 看不出，产品多了就是 N 倍。
        这是"200 但没生效"的同一类失败。
        """
        self.client.force_login(make_user("qa_bt_admin_pp", role="系统管理员"))
        r = self.client.get(TREE_URL + "?product=1")
        self.assertEqual(r.status_code, 400, r.content[:200])
        self.assertIn("不支持", r.json()["detail"])

    def test_optional_semi_roots_are_independent_scoped_and_cache_distinct(self):
        self.client.force_login(make_user("qa_bt_semi_admin", role="系统管理员"))
        normal = self.client.get(TREE_URL)
        extended = self.client.get(TREE_URL, {"include_semi": "1"})
        self.assertEqual(extended.status_code, 200, extended.content[:300])
        self.assertNotEqual(normal.headers['ETag'], extended.headers['ETag'])
        normal_ids = {n['product_id'] for n in normal.json()['nodes'][0]['children']}
        roots = {n['product_id']: n for n in extended.json()['nodes'][0]['children']}
        self.assertNotIn(self.semi_bu.pk, normal_ids)
        self.assertIn(self.semi_bu.pk, roots)
        self.assertIn(self.semi_co.pk, roots)
        self.assertIsNone(roots[self.semi_co.pk]['repeat_of'])
        child = next(n for n in roots[self.semi_co.pk]['children'] if n['product_id'] == self.semi_bu.pk)
        self.assertIsNone(child['repeat_of'])
        self.assertTrue(child['children'])
        self.assertEqual(self.client.get(TREE_URL, {"include_semi": "bad"}).status_code, 400)
        self._login_workshop_director(["fabric"], "qa_bt_semi_fabric")
        scoped_roots = {n['product_id'] for n in self.client.get(TREE_URL, {"include_semi": "1"}).json()['nodes'][0]['children']}
        self.assertIn(self.semi_bu.pk, scoped_roots)
        self.assertNotIn(self.semi_co.pk, scoped_roots)

    def test_T9_etag_differs_by_scope_and_304_on_repeat(self):
        """T9：不同权限域 ETag 不同；同 scope 二次请求 304 且 body 为空。

        这棵树按人不同（车间用户只看到自己的枝），缓存必须按人分离。
        少了权限域哈希，车间主任会拿到管理层的树 —— 那不是"多看了点数据"，
        而是他认定"全厂只有 1 个成品"。
        """
        admin = make_user("qa_bt_admin2", role="系统管理员")
        self.client.force_login(admin)
        r1 = self.client.get(TREE_URL)
        self.assertEqual(r1.status_code, 200)
        etag_admin = r1.headers.get("ETag")
        self.assertTrue(etag_admin)
        self.assertEqual(r1.headers.get("Cache-Control"), "private, no-cache")
        # Vary 里必须**含** Cookie：DRF 的内容协商与 CORS 中间件会各自追加
        # （实测是 "Cookie, Accept, origin"），所以这里只断言包含关系 ——
        # 断言全等会在加一个中间件时莫名其妙变红，而被测的行为（按 Cookie 分离）
        # 其实一直是对的。
        self.assertIn("Cookie", r1.headers.get("Vary", ""))

        self._login_workshop_director(["fabric"], "qa_bt_dir_etag")
        r2 = self.client.get(TREE_URL)
        etag_scope = r2.headers.get("ETag")
        self.assertNotEqual(etag_admin, etag_scope,
                            "两个权限域的 ETag 必须不同，否则会互相命中缓存")

        r3 = self.client.get(TREE_URL, HTTP_IF_NONE_MATCH=etag_scope)
        self.assertEqual(r3.status_code, 304, r3.content[:200])
        self.assertEqual(r3.content, b"", "304 必须 body 为空（省的就是这部分）")


# ============================================================
# T10 / T11：口径与 SQL 条数
# ============================================================
class CountAndSqlTests(BomTreeBase):
    def test_T10_counts_has_no_quantity_field(self):
        """T10：``counts`` 里只许有条数，**一个数量字段都不许有**。

        一旦树上出现"总用量"，就一定会有人把 m + kg + 个 加起来
        （和三级下钻里"跨 4 种计量单位算达成率 = 1.7%"是同一个错）。
        真正的用量展开是 MRP，需要独立口径与文档。

        键集是**封闭**的：加键必须改这里，等于每加一个数都要过一遍
        "它是不是数量字段"这一问。
        """
        counts = self.tree()["counts"]
        self.assertEqual(set(counts), {"products", "semi", "bom_rows",
                                       "root_rows", "unique_shown_rows",
                                       "shown_rows", "raw_codes"})
        for bad in ("quantity", "total_quantity", "qty", "total_qty",
                    "net_quantity", "amount"):
            self.assertNotIn(bad, counts,
                             f"counts 里出现了数量字段 {bad}，跨单位相加是假数")


class CountsReconcileTests(BomTreeBase):
    """``counts`` 的三个数必须能**对上账**（对账比对断言更容易发现问题）。

    夹具（见 BomTreeBase）：4 条产品根行 + 6 条料行；
    其中 `QA-BT-SBU`（布）被两个成品各引用一次 → 它下面 2 行被展开两遍。

    所以期望值是算得出来的，不是从接口读回来再回填：
        bom_rows = 10, root_rows = 4, unique_shown_rows = 6, shown_rows = 8
    """

    def test_T18_three_numbers_reconcile(self):
        """`bom_rows - root_rows == unique_shown_rows`，差额 = 二次渲染。"""
        c = self.tree()["counts"]

        self.assertEqual(c["bom_rows"], 10, "夹具改了？先把期望值重算一遍")
        self.assertEqual(c["root_rows"], 4)
        self.assertEqual(c["unique_shown_rows"], 6)
        self.assertEqual(c["shown_rows"], 8)

        self.assertEqual(
            c["bom_rows"] - c["root_rows"], c["unique_shown_rows"],
            "有料行没上树（非根行数与树上唯一行数不等）—— "
            "这正是「用户数到 26、页面印 32」那个 bug 的形状")
        self.assertEqual(
            c["shown_rows"] - c["unique_shown_rows"], 2,
            "二次渲染次数变了：布被两个成品引用，它下面 2 行应各展开两遍")

    def test_T18b_root_rows_are_not_counted_as_shown(self):
        """根行渲染成 product 节点，**不是**"树上的料行"。

        它必须同时出现在两个数里才叫说清楚：算进 `bom_rows`（库里真有这行）、
        不算进 `shown_rows`（树上没有这行料）。只报一个数就会出现
        "页面上少了 6 行"或"库里有 32 行去哪了"这类假冲突。
        """
        payload = self.tree()
        c = payload["counts"]
        root_rows = Bom.objects.filter(parent__isnull=True).count()
        self.assertEqual(c["root_rows"], root_rows)

        # 树上 bom 节点里，不该有任何一条是根行
        root_ids = set(Bom.objects.filter(parent__isnull=True)
                       .values_list("pk", flat=True))
        shown = {n["bom_id"] for n in self.all_nodes(payload["nodes"])
                 if n["kind"] == "bom"}
        self.assertEqual(shown & root_ids, set(),
                         "根行被当成料行画在树上了（它该是 product 节点的 bom_id）")

    def test_T18c_data_notes_uses_real_ratio(self):
        """`data_notes` 的比例必须现算，不许写死"部分行"。

        为什么：这句是**数据性质声明**。写死之后，等标注全改成 false，
        它就变成假话 —— 而没有任何断言盯着一段自然语言，假话能一直挂着。
        所以这里把两类极端都跑一遍：全示意 → 比例是 n/n；全实测 → 不发这句。
        """
        Bom.objects.update(is_illustrative=True)
        notes = self.tree()["data_notes"]
        shown = self.tree()["counts"]["unique_shown_rows"]
        self.assertTrue(notes, "全部示意行时反而没有提示")
        self.assertIn(f"{shown}/{shown}", notes[0],
                      f"比例没按实际算：{notes[0]}")
        self.assertNotIn("部分行", notes[0],
                         "还在用写死的「部分行」——全部示意时这句话是错的")

        Bom.objects.update(is_illustrative=False)
        self.assertEqual(self.tree()["data_notes"], [],
                         "没有示意行时不该再声明「含示意数据」"
                         "（也**不许**改发「全部为实测值」：标成实测 ≠ 真的测过）")

    def test_T11_sql_count_does_not_grow_with_nodes(self):
        """T11：SQL 条数不随节点数增长（固定 6 条，全部与节点数无关）。

        防的是"N 个节点 N 条 count 查询" —— 空间树里踩过
        （dashboard_summary 的"每车间一条 aggregate"）。

        为什么是 6 而不是契约写的 3：三条全局检查各要一次**集合**查询
        （有路线的产品 / 有设备的车间 / 工序里的车间），给 ``route_missing``、
        ``workshop_no_machine`` 与 A2（料单与工艺是否匹配）用。它们查的是"全厂有哪些"，不是"每个节点有什么"，
        所以条数恒定 —— T11 要保护的性质（不随节点数增长）没变。
        """
        with CaptureQueriesContext(connection) as ctx:
            before = build_payload()
        base = len(ctx.captured_queries)
        self.assertLessEqual(base, 6, f"基线 SQL 条数 {base} 超过 6 条")
        nodes_before = len(list(self.all_nodes(before["nodes"])))

        for i in range(20):
            p = Product.objects.create(
                code=f"QA-BT-SQL-{i}", name=f"量{i}", category="vest",
                workshop="bag")
            self._mk(p, material_code=f"QA-M-SQL-{i}", qty="1.000")
        with CaptureQueriesContext(connection) as ctx2:
            after = build_payload()
        self.assertEqual(len(ctx2.captured_queries), base,
                         "节点变多后 SQL 条数变了 —— 说明有按节点循环查库")
        # 先证明"树真的变大了"，否则上面那条断言可能只是因为压根没读到数据
        self.assertGreater(len(list(self.all_nodes(after["nodes"]))),
                           nodes_before, "加了 20 个成品节点，树的节点数应该增加")


# ============================================================
# 路径不变式：I3 前缀 + 全局唯一（0009 那个 bug 的防线）
# ============================================================
class PathInvariantTests(BomTreeBase):
    """``path`` 必须承住父子关系，且全局唯一。

    为什么这两条必须单独测：``0009`` 的回填曾经写成"只 ``update()`` 不回写
    内存对象"，于是子节点读到父的空 ``path``，落库成 ``000010/`` 而不是
    ``000009/000010/``。**迁移输出 OK 不代表数据对** —— 它只代表 SQL 执行成功。

    后果不是报错，是"子树从所有前缀查询里消失"（数据还在库里），
    界面表现是"这个成品下的料没了，而列表总数没变"。
    """

    def test_every_path_starts_with_parent_path(self):
        for row in Bom.objects.exclude(parent=None):
            self.assertTrue(
                row.path.startswith(row.parent.path),
                f"pk={row.pk} path={row.path!r} 不以父 path="
                f"{row.parent.path!r} 开头（I3 断裂，子树会从查询里消失）")

    def test_paths_are_globally_unique(self):
        """``path`` 是前端渲染的 key：重复会让"展开一个、另一个跟着变"。"""
        paths = list(Bom.objects.values_list("path", flat=True))
        self.assertEqual(len(paths), len(set(paths)),
                         "path 有重复 —— 前端拿它当 key，重复会让节点串位")

    def test_level_matches_parent_depth(self):
        """I2：``level`` 必须由 parent 推出（根 1，子 = 父 + 1）。"""
        for row in Bom.objects.all():
            expect = (row.parent.level + 1) if row.parent_id else 1
            self.assertEqual(row.level, expect,
                             f"pk={row.pk} level={row.level} 期望 {expect}")


# ============================================================
# 两种"跨模块"警告：树没问题，别处缺数据
# ============================================================
class CrossModuleWarningTests(BomTreeBase):
    def test_route_missing_when_product_has_no_process_route(self):
        """树有、但产品没有工艺路线 → ``route_missing``。

        实测全厂覆盖率只有 7/35。这在界面上和"BOM 没录"长得一样，
        而修法完全不同（一个补路线、一个补 BOM）。
        """
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertIn("route_missing", codes)

    def test_route_missing_disappears_when_all_finished_have_routes(self):
        """假警报比没警报更贵：全部成品都有路线时，这条警告必须消失。"""
        for p in (self.fin, self.fin_other, self.fin_nobom):
            ProcessRoute.objects.create(code=f"QA-PR-{p.code}", name="测试路线",
                                        product=p)
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertNotIn("route_missing", codes)

    def test_workshop_no_machine_when_semi_workshop_has_no_equipment(self):
        """树里出现的车间一台设备都没有 → ``workshop_no_machine``。

        实测 ``composite`` 车间 0 台机（bag 80 / blown 2 / coating 20 /
        fabric 10 / flexo 3 / print 15）。复合工艺因此排不了产 ——
        这是设备台账的缺口，但不说清就会有人去改 BOM 来"修"排产。
        """
        warnings = {w["code"]: w for w in self.tree()["warnings"]}
        self.assertIn("workshop_no_machine", warnings)
        self.assertIn("fabric", warnings["workshop_no_machine"]["workshops"])

    def test_workshop_no_machine_disappears_when_machine_exists(self):
        Machine.objects.create(code="QA-BT-M-FA", name="测试制布机",
                               workshop="fabric")
        Machine.objects.create(code="QA-BT-M-CO", name="测试淋膜机",
                               workshop="coating")
        warnings = {w["code"]: w for w in self.tree()["warnings"]}
        if "workshop_no_machine" in warnings:
            self.assertNotIn("fabric",
                             warnings["workshop_no_machine"]["workshops"])


# ============================================================
# 半成品的结构纪律：A3 孤儿 / A4 基准 / A6 闭合（容差 0.001）
# ============================================================
class SemiDisciplineTests(BomTreeBase):
    """这三条拦的都是"数字看起来正常、但没有业务含义/少一行"的错。

    为什么单独成类：它们和 I1–I4（路径/层级）是**不同的失效面** ——
    路径错会让子树消失（能被发现），而基准错、漏挂子件都不会报错，
    只是让 BOM 说一种没人能解释的话。
    """

    def test_A3_orphan_semi_is_reported(self):
        """半成品没人引用 → 孤儿（`S-LM-202` 双淋膜就是这样被发现的）。

        孤儿半成品的坏法是"占着一个编码、看起来像个正经物料"，
        而任何树上都看不到它 —— 于是有人会再造一个同名的。
        """
        Product.objects.create(code="QA-BT-ORPHAN", name="孤儿半成品",
                               product_type=ProductType.SEMI)
        errs = [e for e in audit()["errors"] if e["code"] == "orphan_semi"]
        self.assertTrue(errs)
        self.assertEqual(errs[0]["product"], "QA-BT-ORPHAN")

    def test_A4_semi_root_unit_must_not_be_piece_unit(self):
        """半成品根行用 `万个` → 循环定义（不存在"1 万个布"）。

        这条拦的是**基准错**而不是数字错：把 1000 写成 950 是数字错（能被算出来），
        而把 `吨` 写成 `万个` 之后，下面每个数字看起来都很正常。
        """
        root = self._root(self.semi_bu)
        root.unit = "万个"
        root.save(update_fields=["unit"])
        codes = {e["code"] for e in audit()["errors"]}
        self.assertIn("semi_root_unit_invalid", codes)
        # 基准错了就不做闭合校验，但必须**显式记录跳过**（静默跳过会让断言假绿）
        self.assertIn("v1_skipped",
                      {w["code"] for w in audit()["warnings"]})

    def test_A6_semi_bom_must_close_within_0001(self):
        """漏挂一个子件 → 父行 != Σ子行，必须报错（容差 0.001，不是百分比）。

        为什么不能用 ±0.5%：1 吨布里的助剂正好 5 kg = 0.5%，
        用百分比容差的话"漏挂助剂"照样通过 —— 而漏挂子件正是这两轮
        所有错误的共性。
        """
        self.row_aid.quantity = Decimal("4.000")     # 少 1 kg
        self.row_aid.save(update_fields=["quantity"])
        errs = [e for e in audit()["errors"] if e["code"] == "semi_bom_not_closed"]
        self.assertTrue(errs)
        self.assertEqual(errs[0]["product"], self.semi_bu.code)
        self.assertEqual(errs[0]["children_sum"], "999.000")

    def test_A6_tolerates_only_rounding(self):
        """0.0005 的舍入差要放过（否则 3 位小数的正常数据会被判红）。"""
        self.row_aid.quantity = Decimal("4.9995")
        self.row_aid.save(update_fields=["quantity"])
        codes = {e["code"] for e in audit()["errors"]}
        self.assertNotIn("semi_bom_not_closed", codes)


# ============================================================
# 三个"看起来都像空树"的桶必须分开报
# ============================================================
class EmptyTreeBucketsTests(BomTreeBase):
    def test_bom_missing_when_route_exists_but_bom_does_not(self):
        """有路线、没 BOM → ``bom_missing``（缺陷：去补 BOM）。"""
        ProcessRoute.objects.create(code="QA-PR-NOBOM", name="只配了路线",
                                    product=self.fin_nobom)
        warnings = {w["code"]: w for w in self.tree()["warnings"]}
        self.assertIn("bom_missing", warnings)
        self.assertIn(self.fin_nobom.code, warnings["bom_missing"]["products"])

    def test_out_of_scope_is_not_counted_as_a_defect(self):
        """设计上不做的产品 → ``product_out_of_scope``，且**不许**混进缺路线桶。

        混在一起的后果：将来清缺陷的人会去清一个不该清的东西
        （吨袋的基材是 PP 编织布，系统里没有拉丝/圆织工序）。
        """
        Product.objects.create(code="P-DD-005", name="吊带吨袋（本期不做）",
                               category="hanging", workshop="bag")
        warnings = {w["code"]: w for w in self.tree()["warnings"]}
        self.assertIn("product_out_of_scope", warnings)
        self.assertIn("P-DD-005", warnings["product_out_of_scope"]["products"])
        self.assertNotIn("P-DD-005",
                         warnings.get("route_missing", {}).get("products", []))

    def test_buckets_partition_all_finished_products(self):
        """每个成品只能落进一个桶：out_of_scope / 缺路线 / 缺 BOM / 正常。

        这是"每一个数只有一个去处"的又一次应用：四个桶加起来必须等于成品总数，
        否则有产品悄悄消失了（既不算缺陷也不算正常），而"总数对不上"这种症状
        会被归因成"数据丢了"。

        桶从库里**独立算一遍**，再与接口给的计数比对 —— 不拿接口的输出
        自证接口（那样只能证明它自洽，证明不了它全）。
        """
        Product.objects.create(code="P-DD-005", name="吊带吨袋", category="hanging",
                               workshop="bag")
        ProcessRoute.objects.create(code="QA-PR-X", name="路线",
                                    product=self.fin_nobom)
        finished = list(Product.objects.filter(product_type=ProductType.FINISHED))
        routed = {row.product_id for row in ProcessRoute.objects.all()}
        has_root = {row.product_id for row in Bom.objects.filter(parent=None)}

        buckets = {"out": [], "route": [], "bom": [], "ok": []}
        for p in finished:
            if p.code in OUT_OF_SCOPE_CODES:
                buckets["out"].append(p.code)
            elif p.pk not in routed:
                buckets["route"].append(p.code)
            elif p.pk not in has_root:
                buckets["bom"].append(p.code)
            else:
                buckets["ok"].append(p.code)

        self.assertEqual(sum(len(v) for v in buckets.values()), len(finished),
                         "各桶之和 != 成品总数：有产品没被分进任何桶")

        w = {x["code"]: x for x in self.tree()["warnings"]}
        self.assertEqual(len(buckets["out"]),
                         len(w["product_out_of_scope"]["products"]))
        self.assertEqual(len(buckets["route"]), w["route_missing"]["count"])
        self.assertEqual(len(buckets["bom"]), w["bom_missing"]["count"])


# ============================================================
# warnings 的**统一信封**：形状不一致会让前端在第一次遇到时崩
# ============================================================
class WarningEnvelopeTests(BomTreeBase):
    """每个 warning 必须同形：`code` / `severity` / `count`（+ 产品归属时
    `products` / `products_truncated`）。

    为什么单独测形状：前端按 code 建映射表，只要一种码形状不同，它要么崩、
    要么落到"未知告警"默认分支 —— 而落到默认分支的那个，可能正是最该被
    看见的缺陷（`route_bom_mismatch` 这种）。而"形状不同"在只有部分码
    出现时**是看不出来的**（今天缺陷码一个都没出现）。
    """

    SEVERITIES = {"error", "warn", "info"}
    # 6 个，每个都**必须有成员**（空分类 = 死词汇，和死码同类）
    CATEGORIES = {"bom_defect", "missing_data", "master_data",
                  "not_applicable", "out_of_scope", "diagnostic"}

    def _check(self, warnings):
        for w in warnings:
            self.assertIn("code", w)
            self.assertIn("severity", w, f"{w.get('code')} 缺 severity")
            self.assertIn(w["severity"], self.SEVERITIES,
                          f"{w['code']} 的 severity={w['severity']} 不在封闭集里")
            self.assertIn("category", w, f"{w['code']} 缺 category")
            self.assertIn(w["category"], self.CATEGORIES,
                          f"{w['code']} 的 category={w['category']} 不在封闭集里")
            self.assertTrue(w.get("action", "").strip(),
                            f"{w['code']} 缺 action（没有它，看到告警的人不知道动哪儿）")
            self.assertNotIn("**", w["action"], "action 是纯文本")
            self.assertNotIn("**", w.get("message", ""), "message 是纯文本")
            self.assertIn("count", w, f"{w['code']} 缺 count")
            self.assertGreater(w["count"], 0,
                               f"{w['code']} 的 count<=0 就不该发出来")
            if "products" in w:
                self.assertLessEqual(len(w["products"]), 5,
                                     f"{w['code']} 的 products 超过 5 个示例")
                self.assertIn("products_truncated", w,
                              f"{w['code']} 有 products 却没说是否截断")
                if w["products_truncated"]:
                    self.assertEqual(len(w["products"]), 5,
                                     f"{w['code']} 说截断了但没给满 5 个示例")

    # 契约承诺的码清单（**唯一副本，只允许在这里出现**）。
    # 代码 `SEVERITY` 的键必须与它完全一致：多一个、少一个、改名，测试都红。
    #
    # 这条是"码名漂移"的机制防线：`route_bom_mismatch` 与 `route_bom_violation`
    # 这种"代码一个名、契约另一个名"的分歧，靠人记得是挡不住的。
    CONTRACT_CODES = {
        "material_double_hang", "route_bom_mismatch", "bom_cycle",
        "multiple_bom_roots", "leaf_code_matches_product", "bom_cross_product",
        # 有凹印工序但 BOM 里没有油墨：完工倒扣时扣 0，且不报错
        "print_without_ink",
        "bom_missing", "route_missing",
        "workshop_no_machine", "route_template_mismatch", "material_shortage",
        "route_process_not_applicable", "route_process_unreadable",
        "product_out_of_scope", "scope_filtered", "depth_limit", "node_limit",
    }

    def test_code_names_match_the_contract_list(self):
        """码名清单必须与契约逐字一致（改一处名字 = 前端挂一个分支）。"""
        self.assertEqual(set(SEVERITY_MAP), self.CONTRACT_CODES,
                         "码名与契约清单不一致（多/少/改名都会到这里）")

    def test_severity_and_category_domains_are_closed(self):
        """代码里的取值域必须**恰好等于**契约承诺的封闭集。

        这一条是"唯一事实源"的机器化：取值域在契约里定义一次、在 `SEVERITY`
        里实现一次，本断言把它们钉在一起 —— 谁私自加一个值，这里就红。

        为什么必须有这条：`severity` 是**机器字段**（CI 判红、UI 选颜色）。
        允许自由取值 = 没有这个字段 —— 每加一个值，所有消费方都要改，
        而没人会通知他们。本轮已经因为"一个字段两种用途"改过 8 次。
        """
        self.assertEqual({v[0] for v in SEVERITY_MAP.values()}, self.SEVERITIES,
                         "severity 出现了约定外的取值（机器字段必须封闭）")
        # 这个等号同时保证两件事：① 没有约定外的 category；
        # ② **每个 category 都至少有一个成员** —— 空分类就是死词汇
        # （和"定义了没人用的码"同类），它的坏法是让人以为"这一类问题存在、
        # 只是今天没发生"，去查一个不存在的机制。
        self.assertEqual({v[1] for v in SEVERITY_MAP.values()}, self.CATEGORIES,
                         "category 取值域与约定不一致（多出未定义的、或有空分类）")
        # 每个码都必须同时有 severity/category/action 与一段人话文案，
        # 缺一个就是"前端要么崩、要么显示未知告警"
        for code, (sev, cat, action) in SEVERITY_MAP.items():
            self.assertIn(sev, self.SEVERITIES, code)
            self.assertIn(cat, self.CATEGORIES, code)
            self.assertTrue(action.strip(), f"{code} 的 action 是空的")
            self.assertIn(code, CODE_MESSAGES, f"{code} 没有 message 文案")

    def test_all_warnings_share_envelope_on_clean_data(self):
        self._check(self.tree()["warnings"])

    def test_defect_warnings_also_carry_products_and_count(self):
        """缺陷码（前端最需要定位"是哪个产品哪一行"）也必须带 products。

        今天这三条在真数据里都不出现，所以它们的形状**从未被实测过** ——
        而第一次出现很可能就是评审现场。
        """
        # 造一条"走淋膜却挂了胶水"+ 一条双挂，把两个缺陷码都点亮
        route = ProcessRoute.objects.create(code="QA-PR-ENV", name="淋膜路线",
                                            product=self.fin)
        ProcessStep.objects.create(route=route, seq=1, name="淋膜", workshop="coating")
        self._mk(self.fin, material_code="M-GLUE-03", material_name="复合胶水",
                 qty="1.000", unit="kg")
        self._mk(self.fin, material=self.semi_bu, qty="1.000", unit="kg")  # 双挂

        warnings = {w["code"]: w for w in self.tree()["warnings"]}
        self._check(self.tree()["warnings"])
        for code in ("route_bom_mismatch", "material_double_hang"):
            self.assertIn(code, warnings, f"{code} 没被点亮，这条测试无意义")
            self.assertEqual(warnings[code]["severity"], "error")
            self.assertEqual(warnings[code]["category"], "bom_defect")
            self.assertIn(self.fin.code, warnings[code]["products"])
            self.assertGreaterEqual(warnings[code]["count"], 1)

    def test_every_warning_carries_a_human_message(self):
        """每个 warning 都带 ``message`` —— 前端不必维护 14 条 code→文案映射。

        否则"后端加一个新 code"就等于"前端必须发一版"，那正是 `severity`
        想解开的耦合（布局解开了、文案还没）。
        """
        for w in self.tree()["warnings"]:
            self.assertIn("message", w, f"{w['code']} 缺 message")
            self.assertTrue(w["message"].strip(), f"{w['code']} 的 message 是空的")
            self.assertNotIn("**", w["message"],
                             "message 是纯文本，不要带 markdown 标记")

    def test_route_template_mismatch_is_one_aggregated_line(self):
        """系统性错配只发**一行汇总**，不逐产品发 7 条。

        "缺口"是"个别产品少了数据"（逐条提示，能一条条补）；
        "模板错配"是"整批路线抄错了来源"（一个结论覆盖全部）。
        7/7 全红恰恰是证据，逐条发会被噪声稀释掉。
        """
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertNotIn("route_template_mismatch", codes,
                         "没有路线时不该报模板错配")
        for i, p in enumerate((self.fin, self.fin_other, self.fin_nobom)):
            route = ProcessRoute.objects.create(code=f"QA-PR-T{i}", name="路线",
                                                product=p)
            ProcessStep.objects.create(route=route, seq=1, name="吹膜",
                                       workshop="blown")
        w = {x["code"]: x for x in self.tree()["warnings"]}["route_template_mismatch"]
        # 「3/3」显示用 count + total；`affected` 已删（它和 count 是同一个数，
        # 三个字段各说一遍会让前端猜哪个权威）
        self.assertEqual(w["count"], 3)
        self.assertEqual(w["total"], 3)
        self.assertNotIn("affected", w)
        self.assertEqual(w["severity"], "warn")
        self.assertEqual(w["category"], "master_data")
        self.assertIn("不要改 BOM", w["action"])

    def test_template_mismatch_disappears_when_one_route_has_fabric(self):
        """只要有一条路线含制布工序，就不再是"系统性错配"，汇总行必须消失。"""
        for i, p in enumerate((self.fin, self.fin_other)):
            route = ProcessRoute.objects.create(code=f"QA-PR-F{i}", name="路线",
                                                product=p)
            ProcessStep.objects.create(route=route, seq=1, name="吹膜",
                                       workshop="blown")
        ok_route = ProcessRoute.objects.create(code="QA-PR-FOK", name="含制布",
                                               product=self.fin_nobom)
        ProcessStep.objects.create(route=ok_route, seq=1, name="制布",
                                   workshop="fabric")
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertNotIn("route_template_mismatch", codes)

    def test_material_shortage_code_registered_but_never_emitted_yet(self):
        """`material_shortage` 已登记码与级别，**但默认不产生**（开关关）。

        为什么要登记一个"暂时不发"的码：前端/契约的码表要能提前对齐，
        等真正做"领料/排产算缺料"时不用再改一次码表。

        为什么现在不能发：缺料 = 计划量 − 可用库存，**计划量在订单/工单上，
        不在树里**；树上的用量是"每万个/每吨"的基准量，硬算出来的是
        "按 1 万个袋算缺多少料" —— 看着像缺料，实际没人用的数。
        """
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertNotIn("material_shortage", codes,
                         "默认关闭时不该产生缺料预警（开关在 settings）")

    def test_zero_count_warnings_are_never_emitted(self):
        """``count == 0`` 的告警一律不发。

        一条"0 个产品尚未维护工艺路线"的提示会让人去找一个不存在的问题，
        还会长期占着提示区、稀释别的告警 —— 空告警会把报警通道的信用花光。
        这条保证放在出口（`_finalize_warnings`），不依赖每个调用点记得判空。
        """
        for w in self.tree()["warnings"]:
            self.assertGreater(w["count"], 0, f"{w['code']} 的 count 是 0 却发了")

    def test_payload_has_exactly_one_group_node(self):
        """``nodes`` 恒为 1 个 group —— 所以 group 的 ``path:""`` 不会撞 key。

        如果有人将来做出"多棵树"（多个 group），`path=""` 就会重复，
        而重复 key 会让前端"展开一个、另一个跟着变"。这条断言就是那个前提。
        """
        payload = self.tree()
        self.assertEqual(len(payload["nodes"]), 1)
        self.assertEqual(payload["nodes"][0]["kind"], "group")
        self.assertEqual(payload["nodes"][0]["path"], "")

    def test_products_truncated_is_true_only_when_sampled(self):
        """抽样必须显式标记 —— 前端不许"数数组长度猜语义"。"""
        for i in range(8):
            Product.objects.create(code=f"QA-BT-MISS-{i}", name=f"缺路线{i}",
                                   category="vest", workshop="bag")
        w = {x["code"]: x for x in self.tree()["warnings"]}["route_missing"]
        self.assertEqual(len(w["products"]), 5)
        self.assertTrue(w["products_truncated"])
        self.assertGreater(w["count"], 5)

    def test_out_of_scope_marks_pending_confirmation_with_a_flag(self):
        """「待甲方确认」是**行动项**，必须用布尔字段表达，不能藏在散文的方括号里。

        否则前端为了做"待确认"徽标就得正则解析 note —— 措辞一改，
        标记静默消失，而没有任何东西会报错。
        """
        Product.objects.create(code="P-DD-005", name="吊带吨袋", category="hanging",
                               workshop="bag")
        w = {x["code"]: x for x in self.tree()["warnings"]}["product_out_of_scope"]
        self.assertTrue(w["needs_confirmation"])
        self.assertEqual(w["severity"], "info")
        self.assertEqual(w["category"], "out_of_scope")
        self.assertEqual(w["count"], 1)


# ============================================================
# T15：父子双挂（契约 §2.3）—— 不报错、树上很整齐、MRP 需求翻倍
# ============================================================
class DoubleHangTests(BomTreeBase):
    def test_fixture_tree_has_no_double_hang(self):
        """反向断言：夹具本身是合规的（否则 T15 的正例无意义）。"""
        errs = [e for e in audit()["errors"]
                if e["code"] == "material_double_hang"]
        self.assertEqual(errs, [])

    def test_T15_same_material_twice_in_one_tree_is_reported(self):
        """T15：袋 → 布 且 袋 → 淋膜布 → 布，必须被审计与树接口同时报出来。

        为什么这条比"环"更值得单独测：双挂**不构成环**，任何环检测都抓不到；
        它的后果是采购量永远多一倍，而演示阶段（不跑 MRP）完全看不出来 ——
        树很整齐，只是多了一条枝。

        ⚠ 判据必须沿树走：布那一行的 `product` 是半成品（淋膜布），
        所以"同一 product 的行去重"这种写法会恰好漏掉最典型的双挂。
        """
        # 在立体袋的根下**再直接挂一次布**（布已经在单淋膜布下面了）
        self._mk(self.fin, material=self.semi_bu, qty="1.000", loss="0.00",
                 unit="kg")

        errs = [e for e in audit()["errors"]
                if e["code"] == "material_double_hang"]
        self.assertTrue(errs, "审计必须报出父子双挂")
        self.assertEqual(errs[0]["product"], self.fin.code)

        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertIn("material_double_hang", codes,
                      "树接口的 warnings 也必须露头（用户能看见的那一侧）")


# ============================================================
# R6：工艺混挂（淋膜 vs 胶复合）—— 如实展示，但要报
# ============================================================
class ProcessMixTests(BomTreeBase):
    """A2：料单与工艺路线是否匹配 —— **判错了是 error，判不了才是 warn**。

    ⚠ 为什么必须 error：这条断言存在的唯一理由就是抓"立体袋下挂着复合胶水"
    这类错。它一 warn，那类错回到库里时 CI 依然全绿 —— 等于这条防线不存在。
    """

    def _give_fin_a_coating_route(self):
        """给立体袋配一条"含淋膜工序"的路线（A2 的判据来自己工序的 workshop）"""
        route = ProcessRoute.objects.create(code="QA-PR-MIX", name="柔印淋膜路线",
                                            product=self.fin)
        ProcessStep.objects.create(route=route, seq=1, name="制布", workshop="fabric")
        ProcessStep.objects.create(route=route, seq=2, name="淋膜", workshop="coating")
        return route

    def test_route_bom_mismatch_is_an_error(self):
        """走淋膜的产品下挂了胶复合的料（膜/胶）→ **error**（不是 warn）。"""
        self._give_fin_a_coating_route()
        bad = self._mk(self.fin, material_code="M-GLUE-03",
                       material_name="复合胶水", qty="18.000", unit="kg")

        errs = [e for e in audit()["errors"] if e["code"] == "route_bom_mismatch"]
        self.assertTrue(errs, "A2 必须是 error：判错了不能让 CI 绿")
        self.assertEqual(errs[0]["product"], self.fin.code)
        self.assertEqual(errs[0]["bom_id"], bad.pk)
        # 树上也要露头（前端要在节点上标出来）
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertIn("route_bom_mismatch", codes)

    def test_no_mismatch_when_process_is_consistent(self):
        """料单与工艺一致时不许误报（假红会被大家学会忽略）。"""
        self._give_fin_a_coating_route()
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertNotIn("route_bom_mismatch", codes)
        self.assertNotIn("route_bom_mismatch",
                         {e["code"] for e in audit()["errors"]})

    def test_S2_does_not_cover_upstream_fabric_layer(self):
        """**T15（契约 §11）**：S2 的作用域**只有膜工艺**，不含上游（制布/吹膜）。

        做法：给立体袋（走淋膜）**直接**挂一行 PP 粒子 —— 这在业务上是错的
        （粒子该挂在布下面，不该直接进袋），但 S2 必须**不报红**。

        为什么专门测"不该红的地方不红"：
          * 这条断言看起来"什么也没验证"，最容易被后人删掉；
          * 而真正的危害不是它不红，是**别人把 S2 全绿读成"BOM 与工艺完全一致"**。
        实测依据：7 条路线全部以吹膜起步、0 条含制布，所以"该走制布却挂了粒子"
        这类错**判不出来** —— 判不出来就必须在文档和测试里说清，不能靠沉默。
        """
        self._give_fin_a_coating_route()
        self._mk(self.fin, material_code="M-PP-01",
                 material_name="PP 粒子（纺粘级）", qty="945.250", unit="kg")
        codes = {e["code"] for e in audit()["errors"]}
        self.assertNotIn("route_bom_mismatch", codes,
                         "S2 只覆盖膜工艺：上游（制布/吹膜）的错它判不出来，"
                         "所以这里必须不红 —— 这正是它的作用域边界")

    def test_not_applicable_process_is_info_only(self):
        """路线里**确实没有**淋膜/复合工序（纯柔印）→ ``not_applicable`` → info。

        这是"不适用"，不是"判不了"：产品本来就不过这道工序，无需判断。
        """
        route = ProcessRoute.objects.create(code="QA-PR-FLEXO", name="纯柔印路线",
                                            product=self.fin_nobom)
        ProcessStep.objects.create(route=route, seq=1, name="柔印", workshop="flexo")
        self._mk(self.fin_nobom, material_code="QA-M-INK",
                 material_name="柔印油墨", qty="1.000", unit="kg")
        w = {x["code"]: x for x in self.tree()["warnings"]}
        self.assertIn("route_process_not_applicable", w)
        self.assertEqual(w["route_process_not_applicable"]["severity"], "info")
        self.assertNotIn("route_bom_mismatch",
                         {e["code"] for e in audit()["errors"]})
        # 审计只报"要改数据"的事，"本来不适用"不该占审计通道
        self.assertNotIn("route_process_not_applicable",
                         {x["code"] for x in audit()["warnings"]})

    def test_unreadable_process_is_a_warning_not_silent(self):
        """路线里写了「淋膜」，但该工序的车间字段填错/为空 → ``unreadable`` → warn。

        ⚠ 这是本模块最后一处会静默的地方：只读 `workshop` 的判据会把
        "淋膜工序漏填车间"解释成"该产品不走淋膜"，于是 A2 静默通过，
        还显示"无需处理"——**而漏填车间是录路线时最常见的一种错**。

        业务判据："工序叫什么"和"这道工序在哪干"是两个字段，
        任何一个缺失，都不能被解释成"这道工序不存在"。
        """
        route = ProcessRoute.objects.create(code="QA-PR-TYPO", name="车间填错的路线",
                                            product=self.fin_nobom)
        # 名字写了"淋膜"，但车间填成柔印（录错）—— 系统不知道淋膜在哪做
        ProcessStep.objects.create(route=route, seq=1, name="淋膜", workshop="flexo")
        self._mk(self.fin_nobom, material_code="QA-M-GLUE",
                 material_name="复合胶水", qty="1.000", unit="kg")

        w = {x["code"]: x for x in self.tree()["warnings"]}
        self.assertIn("route_process_unreadable", w, "判不了必须露出，不能静默")
        self.assertEqual(w["route_process_unreadable"]["severity"], "warn")
        self.assertEqual(w["route_process_unreadable"]["category"], "missing_data")
        # 同时不能误报成"判错了"（那是 error 级，责任不同）
        self.assertNotIn("route_bom_mismatch",
                         {e["code"] for e in audit()["errors"]})
        # 审计里也要有（warn 级）：这是数据缺陷，需要有人补字段
        self.assertIn("route_process_unreadable",
                      {x["code"] for x in audit()["warnings"]})


# ============================================================
# S7：结构必须"从根走得到每一行"（S6 抓不到的那类错）
# ============================================================
class TreeCompletenessTests(BomTreeBase):
    """S7-③：节点数只能由 parent 图递归得出，且必须等于库内该产品的行数。

    为什么必须有这一条：**S6（父=Σ子）只能证明"内部一致"，不能证明"结构正确"**。
    业务把 32 行报成 45 行那次，45 行也是闭合的 —— 每棵树各自闭合到一个
    错误的结构上。只有"从根能不能走到每一行"能发现结构错位。
    """

    def test_tree_incomplete_when_a_row_is_unreachable(self):
        """把子行的 parent 改到它的后代上 → 该行从根走不到 → error。"""
        child = self._mk(self.semi_bu, material_code="QA-M-X",
                         material_name="X", qty="1.000", unit="kg")
        grand = self._mk(self.semi_bu, material_code="QA-M-Y",
                         material_name="Y", qty="1.000", unit="kg",
                         parent=child)
        # 直接改库绕过 save()（save() 会重写子树、把这个环"修"掉，那正是它的职责）
        Bom.objects.filter(pk=child.pk).update(parent=grand)

        errs = [e for e in audit()["errors"] if e["code"] == "tree_incomplete"]
        self.assertTrue(errs, "走不到的行必须报出来")
        self.assertEqual(errs[0]["product"], self.semi_bu.code)

    def test_multiple_roots_is_an_error(self):
        """同一产品两个根行 → "树"变"林"，树接口只画得出第一棵（另一棵静默消失）。"""
        Bom.objects.create(product=self.semi_bu, quantity=1, unit="吨")
        codes = {e["code"] for e in audit()["errors"]}
        self.assertIn("multiple_bom_roots", codes)

    def test_clean_fixture_has_complete_trees(self):
        """反向断言：夹具本身每棵树的节点都能走全（否则上面两条无意义）。"""
        codes = {e["code"] for e in audit()["errors"]}
        self.assertNotIn("tree_incomplete", codes)
        self.assertNotIn("multiple_bom_roots", codes)


# ============================================================
# T12：# ============================================================
# T12：seed 幂等 + 数据来自业务规格而不是编的
# ============================================================
class SeedIdempotentTests(TestCase):
    def test_T12_seed_twice_creates_nothing_new(self):
        """T12：``seed_bom_demo`` 二次执行 ``created 0``，且三棵树行数对得上规格。

        为什么必须幂等：迁移/演示/运维会重跑它。不幂等的后果是同一个
        半成品被建两遍，两棵 BOM 混在一起 —— 树只画得出其中一棵（I4）。

        行数（物料行，不含根行）必须等于规格 §3 三张表的行数 **8 / 7 / 11**：
        对不上说明有节点漏建、或者某条料挂到了两处（双挂）。
        """
        for code, name, cat in [("P-LT-001", "立体阀口袋", "sterilization"),
                                ("P-BX-002", "背心购物袋", "vest"),
                                ("P-RH-004", "复合手提袋", "composite")]:
            Product.objects.create(code=code, name=name, category=cat,
                                   workshop="bag")

        out1, out2 = StringIO(), StringIO()
        call_command("seed_bom_demo", stdout=out1)
        bom_after_first = Bom.objects.count()
        semi_after_first = Product.objects.filter(
            product_type=ProductType.SEMI).count()
        call_command("seed_bom_demo", stdout=out2)

        self.assertIn("已创建 半成品 0 个 / BOM 行 0 行", out2.getvalue())
        self.assertEqual(Bom.objects.count(), bom_after_first,
                         "二次执行不得新增 BOM 行")
        self.assertEqual(
            Product.objects.filter(product_type=ProductType.SEMI).count(),
            semi_after_first)
        # 三棵树的物料行数 == 规格 §3 三张表的行数
        self.assertIn("P-LT-001 8 行", out2.getvalue())
        self.assertIn("P-BX-002 7 行", out2.getvalue())
        self.assertIn("P-RH-004 11 行", out2.getvalue())

    def test_T12b_seed_moves_legacy_rows_to_the_right_process(self):
        """旧 4 行：删空根行，把胶复合的料挪到走胶复合的产品下。

        为什么不能留着：`PE薄膜 + 复合胶水` 是**胶复合**的料，挂在立体袋
        （挤出淋膜，用 LDPE 粒子）下，等于告诉用户"淋膜要用胶水" ——
        这个错误认知会一路传到报价单。而界面上它看起来完全正常。
        """
        lt = Product.objects.create(code="P-LT-001", name="立体阀口袋",
                                    category="sterilization", workshop="bag")
        Product.objects.create(code="P-BX-002", name="背心购物袋",
                               category="vest", workshop="bag")
        rh = Product.objects.create(code="P-RH-004", name="复合手提袋",
                                   category="composite", workshop="bag")
        # 还原"旧 4 行"：一个基准不明(`个`)的根行 + 3 个胶复合料
        old_root = Bom.objects.create(product=lt, quantity=1, unit="个")
        for code, name, qty in [("M-FILM-01", "PE薄膜", "3.200"),
                                ("M-INK-02", "凹版油墨", "0.050"),
                                ("M-GLUE-03", "复合胶水", "0.120")]:
            Bom.objects.create(product=lt, parent=old_root, material_code=code,
                               material_name=name, quantity=Decimal(qty),
                               unit="kg")

        out = StringIO()
        call_command("seed_bom_demo", stdout=out)
        text = out.getvalue()

        # ① 删前留痕：原值必须打印出来（将来解释归属变化只有这份证据）
        self.assertIn("M-FILM-01", text)
        self.assertIn("删除", text)
        # ② 立体袋的根行基准变成 万个，且不再有胶复合料
        new_root = Bom.objects.get(product=lt, parent__isnull=True)
        self.assertEqual(new_root.unit, "万个")
        self.assertNotEqual(new_root.pk, old_root.pk)
        lt_codes = set(Bom.objects.filter(product=lt)
                       .values_list("material_code", flat=True))
        self.assertNotIn("M-GLUE-03", lt_codes)
        self.assertNotIn("M-FILM-01", lt_codes)
        # ③ 胶水在复合布下、凹版油墨在复合手提袋下（都是新位置）
        self.assertTrue(Bom.objects.filter(
            product__code="S-CP-301", material_code="M-GLUE-03").exists())
        self.assertTrue(Bom.objects.filter(
            product=rh, material_code="M-INK-02").exists())
        # ④ 结构必须干净（I1–I4 + B1/B2 + 无环 + 无双挂 + path 前缀）
        self.assertEqual(audit()["errors"], [])
        for row in Bom.objects.exclude(parent=None):
            self.assertTrue(row.path.startswith(row.parent.path))

    def test_T12c_two_bases_are_consistent(self):
        """成品树用"每万个"、半成品 BOM 用"每吨" —— 两套基准必须互相印证。

        这是最容易被改坏的地方，因为两处不在同一个屏幕里：
        把淋膜布从 1140 改成 1200 而忘了改 `S-LM-201` 的 833.333，
        两个数各自都"看起来正常"，但 BOM 展开到第二层就开始说两种话。
        """
        for code, name, cat in [("P-LT-001", "立体阀口袋", "sterilization"),
                                ("P-BX-002", "背心购物袋", "vest"),
                                ("P-RH-004", "复合手提袋", "composite")]:
            Product.objects.create(code=code, name=name, category=cat,
                                   workshop="bag")
        call_command("seed_bom_demo", stdout=StringIO())

        roots = {r.product.code: r.unit for r in Bom.objects.filter(
            parent__isnull=True)}
        self.assertEqual(roots["P-LT-001"], "万个")
        self.assertEqual(roots["P-BX-002"], "万个")
        self.assertEqual(roots["P-RH-004"], "万个")
        for code in ("S-BU-101", "S-BU-102", "S-LM-201", "S-CP-301",
                     "S-PE-401"):
            self.assertEqual(roots[code], "吨",
                             f"{code} 的根行基准必须是 1 吨产出")

        # 每个半成品每吨的子件净用量之和 == 1000 kg
        for code in ("S-BU-101", "S-BU-102", "S-LM-201", "S-CP-301",
                     "S-PE-401"):
            root = Bom.objects.get(product__code=code, parent__isnull=True)
            total = sum((r.quantity for r in root.children.all()),
                        Decimal("0"))
            self.assertEqual(total, Decimal("1000.000"),
                             f"{code} 每吨子件之和 {total} != 1000 kg")

        # 两套基准的比值必须一致：950/1140 == 833.333/1000（淋膜布里的布占比）
        lt = Product.objects.get(code="P-LT-001")
        lm = Product.objects.get(code="S-LM-201")
        per_wan = Bom.objects.get(product=lt, material=lm).quantity
        per_ton_bu = Bom.objects.get(product=lm, material__code="S-BU-101").quantity
        ratio_wan = Decimal("950.000") / per_wan
        ratio_ton = per_ton_bu / Decimal("1000")
        self.assertLess(abs(ratio_wan - ratio_ton), Decimal("0.0005"),
                        f"两套基准不一致：{ratio_wan} vs {ratio_ton}")

# ============================================================
# T13：默认视图只给成品（R4）
# ============================================================
class ProductTypeVisibilityTests(BomTreeBase):
    def setUp(self):
        super().setUp()
        self.admin = make_user("qa_bt_admin3", role="系统管理员")
        self.client.force_login(self.admin)

    def test_T13a_product_list_defaults_to_finished(self):
        """T13a：``GET /mdm/products/`` 默认不含 semi。

        不做这条过滤的后果不是"多几行"：产品档案页从 35 行变成上百行，
        用户第一反应是"数据乱了"，然后开始删数据。
        """
        r = self.client.get("/api/v1/mdm/products/")
        self.assertEqual(r.status_code, 200, r.content[:300])
        codes = {row["code"] for row in r.json()["results"]}
        self.assertNotIn(self.semi_bu.code, codes, "默认列表里出现了半成品")
        self.assertIn(self.fin.code, codes)

    def test_T13b_type_semi_and_all(self):
        """T13b：``?type=semi`` 只有半成品；``?type=all`` 两者都有。"""
        r = self.client.get("/api/v1/mdm/products/?type=semi")
        types = {row["product_type"] for row in r.json()["results"]}
        self.assertEqual(types, {"semi"})

        r2 = self.client.get("/api/v1/mdm/products/?type=all")
        types2 = {row["product_type"] for row in r2.json()["results"]}
        self.assertEqual(types2, {"semi", "finished"})

    def test_T13c_choices_defaults_to_finished(self):
        """T13c：``/mdm/choices`` 的产品下拉默认不含半成品，``?include=semi`` 才加。

        为什么这条最要命：那个下拉有 **500 条护栏**。半成品混进去之后，
        成品会被挤出前 500 条 —— 前端下拉里突然没有立体袋了，
        而所有人都会去查"下拉框"，真因在数据量。
        """
        r = self.client.get("/api/v1/mdm/choices")
        codes = {p["code"] for p in r.json()["products"]}
        self.assertNotIn(self.semi_bu.code, codes)

        r2 = self.client.get("/api/v1/mdm/choices?include=semi")
        codes2 = {p["code"] for p in r2.json()["products"]}
        self.assertIn(self.semi_bu.code, codes2)


# ============================================================
# T14：category 只对成品必填
# ============================================================
class CategoryConstraintTests(BomTreeBase):
    def test_T14a_finished_without_category_rejected_by_db(self):
        """T14a：``product_type=finished`` 且 ``category=""`` → 数据库拒绝。

        为什么由 DB 拦而不是只靠序列化器：序列化器只管 API，
        admin / shell / seed / 导入脚本都不经过它。而"成品没袋型"的坏法
        是不报错的 —— 它只是从所有按袋型的统计里静默消失。
        """
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Product.objects.create(code="QA-BT-NOCAT", name="没袋型的成品",
                                       workshop="bag")

    def test_T14b_semi_with_bag_category_is_allowed(self):
        """T14b：半成品带袋型值域**允许**（T14 的原文），只是不推荐。

        约束只保证"成品必须有"，不去管"半成品不该有" ——
        后者不是数据错误（历史数据可能就是这么来的），
        用 seed 与注释约束，不用 DB 约束（DB 拒绝历史数据会让迁移卡死）。
        """
        p = Product.objects.create(
            code="QA-BT-SEMICAT", name="带袋型的半成品",
            product_type=ProductType.SEMI, category="sterilization")
        self.assertEqual(p.category, "sterilization")

    def test_T14c_api_returns_readable_400_when_category_missing(self):
        """T14c：API 上漏填袋型 → 400 且文案说得清，不是 409「数据已存在」。

        这是"异常映射"那条：撞 DB 约束只能回一句用户看不懂的话，
        责任方写错了提示，用户会去查重复数据 —— 一个不存在的问题。
        """
        admin = make_user("qa_bt_admin4", role="系统管理员")
        self.client.force_login(admin)
        r = self.client.post("/api/v1/mdm/products/",
                             {"code": "QA-BT-NOCAT2", "name": "漏袋型",
                              "workshop": "bag"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertIn("袋型", r.json()["message"])


# ============================================================
# check_contract_codes：契约文档 ↔ 码表的一致性（**不进基线**，这里是它自身的测试）
# ============================================================
class ContractCodeCheckTests(TestCase):
    """这条命令按需运行（文档在仓库之外），但它自己必须有测试。

    "不进基线"不等于"不用测"：一个从来没人跑过的检查命令，坏了也没人知道 ——
    而它坏掉时的表现是**报"一切正常"**（比如把字段表也解析成码表时的误报，
    或者正则写松了什么都匹配不到 → 空集合 → 也算"通过"）。
    """

    def _run(self, body):
        """在临时目录里造一份契约，跑命令。

        ⚠ 不用 `mkstemp()`：它返回一个**没关闭的 fd**，Windows 上随后的
        `unlink` 会 PermissionError（"另一个程序正在使用此文件"）。
        `TemporaryDirectory` 由 with 负责关闭与清理，跨平台安全。
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contract.md"
            path.write_text(body, encoding="utf-8")
            out = StringIO()
            call_command("check_contract_codes", "--doc", str(path), stdout=out)
            return out.getvalue()

    def _doc_with(self, rows):
        head = "| code | severity | category | action |\n|---|---|---|---|\n"
        return head + "".join(
            f"| `{c}` | **{s}** | `x` | 说明 |\n" for c, s in rows)

    def test_matching_table_passes(self):
        rows = [(c, v[0]) for c, v in SEVERITY_MAP.items()]
        self.assertIn("码表一致", self._run(self._doc_with(rows)))

    def test_missing_code_in_doc_is_reported(self):
        rows = [(c, v[0]) for c, v in SEVERITY_MAP.items()][1:]   # 少一个
        with self.assertRaises(SystemExit) as ctx:
            self._run(self._doc_with(rows))
        self.assertEqual(ctx.exception.code, 1)

    def test_extra_code_in_doc_is_reported(self):
        rows = [(c, v[0]) for c, v in SEVERITY_MAP.items()]
        rows.append(("ghost_code", "warn"))
        with self.assertRaises(SystemExit):
            self._run(self._doc_with(rows))

    def test_severity_mismatch_is_reported(self):
        rows = [(c, v[0]) for c, v in SEVERITY_MAP.items()]
        code, sev = rows[0]
        rows[0] = (code, "info" if sev != "info" else "error")
        with self.assertRaises(SystemExit):
            self._run(self._doc_with(rows))

    def test_field_table_rows_are_not_mistaken_for_codes(self):
        """**契约里还有字段表**（`| `kind` | string | …`），不能被当成码表。

        第一版就是只认"反引号包住的标识符"，结果把 26 个字段名报成
        "文档多出来的码"。这条测试守的就是那个坑。
        """
        rows = [(c, v[0]) for c, v in SEVERITY_MAP.items()]
        doc = self._doc_with(rows) + """
| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | string | 节点类型 |
| `quantity` | string | 用量 |
| `children` | array | 子节点 |
"""
        self.assertIn("码表一致", self._run(doc))


# ============================================================
# T16 / T17：示意值标记 + 叶子身份键（契约 §3.3 硬规则 4/5）
# ============================================================
class IllustrativeAndLeafKeyTests(BomTreeBase):
    """两条都是"缺了不会报错、只会让人读到错的信息"的字段。

    T16：树上每一行的损耗率都可能是**行业区间中值**，被当成实测讲出去最难纠正
    T17：原料叶子的 product_id 是 null，再不给 material_code 就彻底没有身份 ——
         "这种料还出现在哪些产品下"永远算不出来，而叶子占树上一半的行
    """

    def test_T16_every_bom_node_has_is_illustrative_bool(self):
        payload = self.tree()
        boms = [n for n in self.all_nodes(payload["nodes"]) if n["kind"] == "bom"]
        self.assertTrue(boms, "没有 bom 节点，这条测试没意义")
        for n in boms:
            self.assertIsInstance(n.get("is_illustrative"), bool,
                                  f"节点 {n['label']} 缺 is_illustrative 布尔")

    def test_T16_data_notes_present_and_only_when_needed(self):
        """有示意行 → 顶层给一句说明；全部标成实测 → 不给（不给套话）。"""
        payload = self.tree()
        self.assertIn("data_notes", payload, "顶层必须有 data_notes")
        self.assertTrue(payload["data_notes"], "夹具里全是示意值，应有说明")

        Bom.objects.update(is_illustrative=False)
        self.assertEqual(self.tree()["data_notes"], [],
                         "全部行都标成实测时，不该再挂那句说明")

    def test_T16_model_default_is_true_and_flipping_it_goes_red(self):
        """**默认值本身就是断言**：把默认值从 True 改成 False，这条必红。

        为什么单独揪着默认值：写错的地方有代码、有人 review、有断言；
        **默认值 → 错在"没有被写的那一行"里**，review 只看"写了什么"。
        所以默认值类错误只能靠"故意弄错它"来发现 —— 这条测试就是那个动作。
        """
        field = Bom._meta.get_field("is_illustrative")
        self.assertIs(field.default, True,
                      "is_illustrative 默认值必须 True（保守：没证据=示意）；"
                      "改成 False 就等于让「忘了标」变成「声称实测」")

    def test_seed_leaves_both_true_and_false_for_stratified_sampling(self):
        """seed 必须同时造出 True 与 False 两类行（值少数派）。

        为什么：**全是 True 的字段，验收时分不出"确实都是估算"还是"根本没人标过"**
        —— 两种现实压成一个值。而分层抽样正是为了抽到少数派：
        随机抽很容易永远抽不到它。

        但也不能为了凑数把估算行标成实测（那正是这条字段要防的错），
        所以只有"纯单位换算"那一行是 False（1 吨 = 1000 kg，没有"估"的成分）。
        """
        for code, name, cat in [("P-LT-001", "立体阀口袋", "sterilization"),
                                ("P-BX-002", "背心购物袋", "vest"),
                                ("P-RH-004", "复合手提袋", "composite")]:
            Product.objects.create(code=code, name=name, category=cat,
                                   workshop="bag")
        call_command("seed_bom_demo", stdout=StringIO())
        values = set(Bom.objects.values_list("is_illustrative", flat=True))
        self.assertEqual(values, {True, False},
                         "seed 必须两类都有，否则分层抽样退化为一层")

    def test_T16_default_is_true(self):
        """新建的 BOM 行默认就是"示意值" —— 保守方向。

        默认 False 会让"忘了标"变成"声称实测"，而演示时那个 4%
        会被自然当成实测讲出去。
        """
        row = self._mk(self.fin, material_code="QA-M-NEW", qty="1.000")
        self.assertTrue(row.is_illustrative)

    def test_T17_every_bom_node_has_an_identity(self):
        """bom 节点必须 product_id 或 material_code 至少一个非空。"""
        for n in self.all_nodes(self.tree()["nodes"]):
            if n["kind"] != "bom":
                continue
            self.assertTrue(n["product_id"] or n["material_code"],
                            f"节点 {n['label']} 既没有 product_id 也没有 material_code")

    def test_T17_fk_wins_material_code_is_null(self):
        """有产品外键的行，material_code 必须为 null（B1：FK 为准）。"""
        for n in self.all_nodes(self.tree()["nodes"]):
            if n["kind"] != "bom":
                continue
            if n["product_id"]:
                self.assertIsNone(n["material_code"],
                                  f"{n['label']} 有 product_id 却还带 material_code")


# ============================================================
# T19：物料档案（raw/packaging）与 B2 的分界
# ============================================================
class MaterialArchiveB2Tests(BomTreeBase):
    """B2 只对**可生产物**报错：叶子编码命中 `raw`/`packaging` 档案是**正常**。

    为什么这条必须单独钉：2026-10-18 给 12 个原料/包材建了 `Product` 档案，
    而这些编码**一直**以字符串身份出现在叶子行上（`Bom.material_code`）。
    若 B2 仍按"编码命中任何 Product.code 就报错"判，第二天就会冒出 11 条
    `leaf_code_matches_product` 错误 —— 全是假警报。

    假警报的代价不是"看着烦"：它会训练人忽略这条 code，于是**真的**
    "该建 FK 却只写了字符串"（B2 存在的理由）也没人看了。
    """

    def test_T19a_leaf_code_matching_material_archive_is_fine(self):
        Product.objects.create(code="QA-T19-RAW", name="原料档案",
                               product_type=ProductType.RAW, unit="kg")
        self._mk(self.fin, material_code="QA-T19-RAW", qty="1.000")
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertNotIn("leaf_code_matches_product", codes,
                         "叶子编码命中了**物料档案**却被当成 B2 错误")

    def test_T19b_leaf_code_matching_tradable_product_still_errors(self):
        Product.objects.create(code="QA-T19-SEMI", name="半成品",
                               product_type=ProductType.SEMI, workshop="fabric")
        self._mk(self.fin, material_code="QA-T19-SEMI", qty="1.000")
        codes = {w["code"] for w in self.tree()["warnings"]}
        self.assertIn("leaf_code_matches_product", codes,
                      "叶子编码命中了**半成品**却不报 B2 —— 树会在这里静默停止展开")


# ============================================================
# T20：node_key 树内唯一（path 不唯一，不能当 key）
# ============================================================
class NodeKeyTests(BomTreeBase):
    """`node_key` 在同一响应里必须唯一；`path` 允许重复但**不能**当 key。

    夹具里 `QA-BT-SBU`（布）被两个成品各引用一次 → 它下面 2 行会被展开两遍，
    这正是"同一行两个渲染位置"的真实场景（dev 库上就出现过 2 组同 path 节点）。
    所以这个夹具天然能验证"重复渲染时 node_key 仍然唯一"。
    """

    def _collect(self):
        payload = self.tree()
        nodes = list(self.all_nodes(payload["nodes"]))
        self.assertGreater(len(nodes), 1)
        return nodes

    def test_T20a_node_key_is_unique_in_one_response(self):
        nodes = self._collect()
        keys = [n["node_key"] for n in nodes]
        dup = {k for k in keys if keys.count(k) > 1}
        self.assertEqual(dup, set(),
                         f"同一响应里 node_key 重复：{sorted(dup)} —— "
                         f"前端拿它做 key 会静默丢节点")

    def test_T20b_path_may_repeat_but_node_key_differs(self):
        """同一行渲染两遍：path 相同、node_key 必须不同（这就是要两个字段的理由）。"""
        nodes = self._collect()
        by_path = {}
        for n in nodes:
            by_path.setdefault(n["path"], []).append(n)
        repeated = {p: ns for p, ns in by_path.items() if len(ns) > 1}
        self.assertTrue(repeated, "夹具没能造出'同一行渲染两遍'（这条测试就白跑了）")
        for path, ns in repeated.items():
            keys = {n["node_key"] for n in ns}
            self.assertEqual(len(keys), len(ns),
                             f"path {path} 下 {len(ns)} 个节点的 node_key 撞了")

    def test_T20c_node_key_is_not_persisted(self):
        """node_key 是渲染期算的，不进库 —— 进库就成了第三份事实源。"""
        field_names = {f.name for f in Bom._meta.get_fields()}
        self.assertNotIn("node_key", field_names,
                         "node_key 被存进库了：它会和 path/parent 三者分叉，而分叉不报错")
