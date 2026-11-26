"""组态图生成接口 `GET /api/v1/mdm/routes/<pk>/config-graph/` 的回归测试。

这个接口的全部价值在两条不变量上，本文件就是来钉住它们的：

1. **确定性**：同一条路线、同一份主数据 → 两次调用**逐字节**相同。
   前端按节点 id 把用户拖动后的位置对回节点；只要位置/顺序有一点不确定，
   用户就会看到"图在自己动"，而那种 bug 没有任何报错，只有"感觉不对"。
2. **不猜**：未填车间的工序进「未分车间」泳道并 warn；车间用户看不到别车间的泳道；
   机台只给数量与 code 列表（不铺逐台）。

⚠ 断言里出现的 200 / 64 / 58 / 152 这些数字是**接口契约的一部分**
（与前端 `app.js:665` 的 NODE_W=200 必须一致），所以这里直接写死数字，
而不是从 `mdm.views` 里 import 常量 —— 常量被改了而前端没改时，
从常量 import 的测试会跟着一起变绿，等于什么都没测。
"""

import json

from django.test import TestCase
from rest_framework.test import APIClient

from common.models import UserWorkshop
from common.tests import make_user
from mdm.models import (Machine, Operation, ProcessRoute, ProcessStep, Product)

W, H, GAP, LANE_H, POOL_DY, POOL_H = 200, 64, 58, 152, 96, 48


class ConfigGraphMixin:
    """造两条完整路线 + 一条单工序路线 + 三种状态的机台。

    机台刻意做成"有停用的、有故障的"：
      · bag 车间 3 台里 1 台 `retired` → 可用 2 台，池节点必须写 2（不是 3）；
      · print 车间唯一一台 `fault` → 可用 0 台，该泳道**不生成池节点**
        （画一个"0 台可用"的池子，等于在图上宣布这个车间排不了产，
        但事实是这台机在修，明天就能用）。
    """

    @classmethod
    def setUpTestData(cls):
        from dashboard.roles import sync_roles

        sync_roles()

        # 全厂共用的产品（workshop=""）：按 common/scope.py 规则 R0，
        # 所有车间都能看到它挂的路线 —— 这正是"整条路线可见、只过滤泳道"那条路径。
        cls.product = Product.objects.create(
            code="QA-CG-P1", name="QA 组态图产品", workshop="", category="vest")
        cls.product_fabric = Product.objects.create(
            code="QA-CG-P2", name="QA 制布产品", workshop="fabric", category="vest")

        # 工序主数据由数据迁移 0024 种过一批（QC 等），所以用 get_or_create：
        # 直接 create 会在测试库建库阶段撞唯一约束，而那不是被测代码的问题。
        cls.op_weave = Operation.objects.get_or_create(
            code="WEAVE", defaults={"name": "制布"})[0]
        cls.op_qc = Operation.objects.get_or_create(
            code="QC", defaults={"name": "质检入库"})[0]

        # ---------- 路线 A：4 道工序，跨 fabric / print / bag ----------
        cls.route_a = ProcessRoute.objects.create(
            code="RT-BAG-01", name="无纺布袋标准链", product=cls.product,
            version="V1.0")
        cls.a_weave = ProcessStep.objects.create(
            route=cls.route_a, seq=1, name="制布", workshop="fabric",
            operation=cls.op_weave)                       # 有工序类型 → incomplete=False
        cls.a_print = ProcessStep.objects.create(
            route=cls.route_a, seq=2, name="凹印", workshop="print")
        cls.a_bag = ProcessStep.objects.create(
            route=cls.route_a, seq=3, name="制袋", workshop="bag")
        cls.a_qc = ProcessStep.objects.create(
            route=cls.route_a, seq=4, name="质检入库", workshop="bag",
            operation=cls.op_qc, qc_required=True)

        # ---------- 路线 B：5 道工序，其中一道**没填车间** ----------
        cls.route_b = ProcessRoute.objects.create(
            code="RT-WS-02", name="带未分车间的链", product=cls.product,
            version="v1.0")
        cls.b_weave = ProcessStep.objects.create(
            route=cls.route_b, seq=1, name="制布", workshop="fabric",
            operation=cls.op_weave)
        cls.b_handle = ProcessStep.objects.create(
            route=cls.route_b, seq=2, name="提手", workshop="")   # 未分车间
        cls.b_coating = ProcessStep.objects.create(
            route=cls.route_b, seq=3, name="淋膜", workshop="coating")
        cls.b_bag = ProcessStep.objects.create(
            route=cls.route_b, seq=4, name="制袋", workshop="bag")
        cls.b_qc = ProcessStep.objects.create(
            route=cls.route_b, seq=5, name="质检入库", workshop="bag",
            operation=cls.op_qc)

        # ---------- 路线 C：只有 1 道工序（chain_ok=False，但必须照样生成）----------
        cls.route_one = ProcessRoute.objects.create(
            code="RT-ONE-03", name="单工序占位", product=cls.product,
            version="v1.0")
        cls.c_qc = ProcessStep.objects.create(
            route=cls.route_one, seq=1, name="质检入库", workshop="bag",
            operation=cls.op_qc)

        # ---------- 机台 ----------
        cls.m_f1 = Machine.objects.create(code="QA-CG-F1", name="制布机1#",
                                         workshop="fabric", status="running")
        cls.m_f2 = Machine.objects.create(code="QA-CG-F2", name="制布机2#",
                                         workshop="fabric", status="standby")
        cls.m_b1 = Machine.objects.create(code="QA-CG-B1", name="制袋机1#",
                                         workshop="bag", status="standby")
        cls.m_b2 = Machine.objects.create(code="QA-CG-B2", name="制袋机2#",
                                         workshop="bag", status="running")
        # 停用：不计入可用台数，但仍然是一条可查的历史（见 MachineStatus.RETIRED）
        cls.m_b3 = Machine.objects.create(code="QA-CG-B3", name="制袋机3#(停用)",
                                         workshop="bag", status="retired")
        # 故障：同样不计入；print 车间因此是"0 台可用"→ 不生成池节点
        cls.m_p1 = Machine.objects.create(code="QA-CG-P1", name="凹印机1#(故障)",
                                         workshop="print", status="fault")

    def setUp(self):
        self.client = APIClient()
        self.user = make_user("qa_cg_manager", role="生产主管")   # 不限车间
        self.client.force_login(self.user)

    def graph(self, route):
        response = self.client.get(f"/api/v1/mdm/routes/{route.pk}/config-graph/")
        self.assertEqual(response.status_code, 200, response.content[:500])
        return response

    @staticmethod
    def by_id(payload):
        return {node["id"]: node for node in payload["nodes"]}


class ConfigGraphShapeTests(ConfigGraphMixin, TestCase):
    """结构：泳道顺序 / 节点与边的 id / 位置 / 数量。"""

    def test_route_a_shape_counts_identity_and_positions(self):
        payload = self.graph(self.route_a).json()

        self.assertEqual(payload["diagram_id"], "RT-BAG-01")
        self.assertEqual(payload["unit"], "px")
        self.assertEqual(payload["route"], {
            "id": self.route_a.pk, "code": "RT-BAG-01", "name": "无纺布袋标准链",
            "version": "V1.0", "chain_ok": True})

        # 泳道顺序 = 该泳道内**最小的 seq**（工艺走向），不是 Workshop 枚举顺序
        # 也不是工序出现顺序。路线 A 的 seq 是 1 制布(fabric) / 2 凹印(print) /
        # 3 制袋(bag) / 4 质检(bag) → fabric → print → bag。
        #
        # ⚠ 这里刻意**不写成枚举顺序**：[fabric, bag, print] 曾经是旧行为，
        # 它让第 2 条泳道里放着 seq 3，物料流得横穿整条泳道再折回来（实测 route 9
        # 上就是这样），图读起来变成 1→2→4→5 再倒回去做 3。枚举顺序看着整齐，
        # 但"整齐"换不来"顺序是对的"。
        self.assertEqual([lane["workshop"] for lane in payload["lanes"]],
                         ["fabric", "print", "bag"])
        self.assertEqual([lane["label"] for lane in payload["lanes"]],
                         ["制布车间", "凹印车间", "制袋车间"])
        # 每道内的工序仍是 seq 升序（泳道内 x 递增，不许错位）
        self.assertEqual([[int(sid[1:]) for sid in lane["step_ids"]]
                          for lane in payload["lanes"]],
                         [[self.a_weave.pk], [self.a_print.pk],
                          [self.a_bag.pk, self.a_qc.pk]])
        lanes = {lane["workshop"]: lane for lane in payload["lanes"]}
        self.assertEqual(lanes["fabric"]["step_ids"], [f"s{self.a_weave.pk}"])
        self.assertEqual(lanes["bag"]["step_ids"],
                         [f"s{self.a_bag.pk}", f"s{self.a_qc.pk}"])
        # 池节点台数 = 可用机台数（retired / fault 不算）
        self.assertEqual(lanes["fabric"]["machine_count"], 2)
        self.assertEqual(lanes["bag"]["machine_count"], 2)
        self.assertEqual(lanes["print"]["machine_count"], 0)
        self.assertNotIn("warn", lanes["fabric"], "已分车间的泳道不该带 warn")

        # 节点：4 道工序 + 2 个池（print 0 台可用 → 不画池）；
        # 边：4 道工序串成 3 条物料边。
        self.assertEqual(payload["meta"]["step_count"], 4)
        self.assertEqual(payload["meta"]["node_count"], 6)
        self.assertEqual(payload["meta"]["edge_count"], 3)
        self.assertEqual(payload["meta"]["max_nodes"], 200)
        self.assertEqual(payload["meta"]["warnings"], [])
        self.assertEqual(len(payload["nodes"]), 6)
        self.assertEqual(len(payload["edges"]), 3)

        nodes = self.by_id(payload)
        weave = nodes[f"s{self.a_weave.pk}"]
        self.assertEqual(weave["type"], "step")
        self.assertEqual(weave["label"], "制布")
        self.assertEqual((weave["x"], weave["y"], weave["w"], weave["h"]),
                         (0, 0, W, H))
        self.assertEqual(weave["src"], "from_route")
        self.assertEqual(weave["diagram_id"], "RT-BAG-01")
        self.assertEqual(weave["binding"], {"kind": "step", "id": self.a_weave.pk})
        self.assertEqual(weave["workshop"], "fabric")
        self.assertEqual(weave["seq"], 1)
        self.assertFalse(weave["incomplete"], "挂了工序主数据的工序不算残缺")
        # bag 泳道按 min(seq) 排到第 3 条（index=2）→ y = 2*LANE_H；
        # 横向按**全局列号 rank**（不是泳道内下标）：质检是整条路线的第 4 道
        # → rank=3 → x = 3*(200+58)。
        #
        # ⚠ 这里曾经是 `x = 1*(200+58)`（泳道内第 2 个）。改成全局列号的理由：
        # 泳道内下标会让每条泳道都从 x=0 重新数，跨泳道时出现**向左回退**的箭头
        # （实测 route 9：seq 2 在 fabric 的 x=258，seq 3 在 print 的 x=0，箭头倒着画）。
        # 详见 `mdm/views.py::route_config_graph` 里「为什么节点的 x 改成 rank*(W+GAP)」。
        self.assertEqual((nodes[f"s{self.a_qc.pk}"]["x"],
                          nodes[f"s{self.a_qc.pk}"]["y"]),
                         (3 * (W + GAP), 2 * LANE_H))
        self.assertEqual(nodes[f"s{self.a_qc.pk}"]["rank"], 3)
        # 4 道工序的 rank 必须是**连续的 0,1,2,3**：跳号会在图上留出空白列
        # （seq 允许跳号，rank 不允许 —— 它是列号，不是序号原值）
        self.assertEqual(
            [nodes[f"s{pk}"]["rank"] for pk in (self.a_weave.pk, self.a_print.pk,
                                                self.a_bag.pk, self.a_qc.pk)],
            [0, 1, 2, 3])
        self.assertEqual([lane["rank"] for lane in payload["lanes"]], [0, 1, 2])
        # 中间那条（print，seq 2）夹在中间：箭头单调向下，不需要跨道回折
        self.assertEqual(nodes[f"s{self.a_print.pk}"]["y"], LANE_H)
        self.assertTrue(nodes[f"s{self.a_qc.pk}"]["qc_required"])
        # 没挂工序类型的工序要能被界面看出来（incomplete=True）
        self.assertTrue(nodes[f"s{self.a_print.pk}"]["incomplete"])

        pool = nodes["pool:fabric"]
        self.assertEqual(pool["type"], "machine_pool")
        self.assertEqual(pool["label"], "制布车间 2 台可用")
        self.assertEqual((pool["x"], pool["y"], pool["w"], pool["h"]),
                         (0, POOL_DY, W, POOL_H))
        self.assertEqual(pool["src"], "derived")
        self.assertEqual(pool["machine_count"], 2)
        # 池节点的 rank = **本泳道最小的 rank**（fabric 的第 1 道是整条路线的第 1 道 → 0）。
        # 池子不属于任何一道工序，它的 rank 只用来"对齐到本泳道最左的那一列"。
        self.assertEqual(pool["rank"], 0)
        # bag 泳道最左是制袋（rank 2）→ pool:bag 的 rank 是 2、x 跟着**本道首列**走
        # （= 2*(200+58)），不再固定 0 号位。
        # 为什么改：前端泳道底色按"本道元素的 x 范围"画，池固定在 0 会把带子从 0 拉过来，
        # 左半截是空白 —— 读图的人会看成"这一段漏了工序"。
        # 跨泳道的池子因此不再竖着对齐，这是**对的**：列号表达的是"第几道工序"，
        # 各车间本来就从不同列开始介入，带子呈阶梯状正好把这件事画出来。
        self.assertEqual(nodes["pool:bag"]["rank"], 2)
        self.assertEqual(nodes["pool:bag"]["x"], 2 * (W + GAP))
        # code 字典序：前端要显示"哪几台"，顺序必须稳定，否则每次刷新都在跳
        self.assertEqual(pool["machines"], ["QA-CG-F1", "QA-CG-F2"])
        self.assertNotIn("pool:print", nodes,
                         "0 台可用的车间不该画池节点（那会被读成'这个车间排不了产'）")

        self.assertEqual([edge["id"] for edge in payload["edges"]],
                         [f"e-s{self.a_weave.pk}-s{self.a_print.pk}",
                          f"e-s{self.a_print.pk}-s{self.a_bag.pk}",
                          f"e-s{self.a_bag.pk}-s{self.a_qc.pk}"])
        for edge in payload["edges"]:
            self.assertEqual(edge["type"], "material")
            self.assertEqual(edge["src"], "from_route")
            self.assertEqual(edge["diagram_id"], "RT-BAG-01")

    def test_route_b_shape_and_unassigned_lane(self):
        payload = self.graph(self.route_b).json()

        # 「未分车间」按 min(seq) 参与排序 —— **不强行垫底**。
        #
        # 这条曾经写成"兜底桶恒排最后"，被下面
        # `test_no_edge_ever_points_upwards` 当场证伪：提手 seq=2 却在中间，
        # 强行垫底会让 制布(y=0) → 提手(y=3×节距) → 淋膜(y=1×节距) 出现一条**朝上**的箭头。
        # 纵向位置只能编码工艺先后；"没填车间"由 warn + warnings 表达。
        self.assertEqual([lane["workshop"] for lane in payload["lanes"]],
                         ["fabric", "", "coating", "bag"])
        self.assertEqual([[int(sid[1:]) for sid in lane["step_ids"]]
                          for lane in payload["lanes"]],
                         [[self.b_weave.pk], [self.b_handle.pk],
                          [self.b_coating.pk], [self.b_bag.pk, self.b_qc.pk]])
        unassigned = payload["lanes"][1]
        # 标签必须**带"第几道"**：这条泳道可能出现在中间（按 min(seq) 就位），
        # 只写「未分车间」会被读成"这里漏了一道车间"。
        # 长度**刻意**定在 12 个字，但它**不是竖排能否显示的依据**：
        # 12 字服务的是悬停（`title`）、导出、横向布局与告警文案这些**不依赖竖排高度**
        # 的出口；竖排放不放得下由前端"写上去再量单列自然长度"决定（详见 views.py）。
        # 别用"字数 × 平均字距"推：那条路已算出过两个假数（余量 10px / 余量 0），
        # 根因是元素被 flex 拉高后 scrollHeight 恒等于 clientHeight（量不出内容长度）。
        self.assertEqual(unassigned["label"], "未分车间 · 第 2 道")
        self.assertLessEqual(len(unassigned["label"]), 12)
        # ⚠ 这条断言是**契约不变量守卫**，不是外观检查：
        # 不变量链 =「未分车间」不画池 → 带高恒 74px → 12 字竖排放不下。
        # 前端是**量当前带高**再决定显示全句还是车间名，所以真有人给这条道补了池，
        # 它会自动升级成显示全句（含"第 2 道"）—— 那是正确的自适应，不是失效。
        # 钉住它是因为：这条链一旦被改，"12 字装不下 74px"这个前提就变了，
        # 而接口没有任何字段会体现出这个变化；前提变了却不留痕，最难查。
        self.assertNotIn("pool:", {node["id"] for node in payload["nodes"]})
        self.assertEqual(unassigned["step_ids"], [f"s{self.b_handle.pk}"])
        self.assertEqual(unassigned["machine_count"], 0)
        self.assertTrue(unassigned["warn"], "未分车间泳道必须带 warn")

        # 不猜车间：警告里点名是哪几道工序 + 说清"按工艺顺序摆放，请补全车间归属"
        warnings = payload["meta"]["warnings"]
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("未指定车间", warnings[0])
        self.assertIn("提手", warnings[0])
        self.assertIn("图中第 2 道", warnings[0])
        self.assertIn("该工序未填车间，图中按工艺顺序摆放，请补全车间归属",
                      warnings[0])

        self.assertEqual(payload["meta"]["step_count"], 5)
        # 5 道工序 + 2 个池（coating 车间没有机台 → 0 台可用 → 不画池）
        self.assertEqual(payload["meta"]["node_count"], 7)
        self.assertEqual(payload["meta"]["edge_count"], 4)
        nodes = self.by_id(payload)
        self.assertNotIn("pool:coating", nodes)
        # 跨泳道的边照常连（制布 → 提手），泳道只决定纵坐标
        self.assertIn(f"e-s{self.b_weave.pk}-s{self.b_handle.pk}",
                      {edge["id"] for edge in payload["edges"]})

    def test_no_edge_ever_points_upwards(self):
        """**所有边的 `target.y` 必须 ≥ `source.y`** —— 这条最硬。

        为什么这一条能直接判"泳道顺序对不对"：
        泳道是横带、工序沿 seq 向右走，所以物料流的方向是"往右 + 向下"。
        一旦某条边的 target 比 source 更靠上，图上就是**箭头往回走** ——
        看的人会读成"1→2→4→5，然后倒回去做 3"，而这道工序的真实位置是第 3 道。
        旧实现（按 Workshop 枚举顺序竖排）在 route 9 上就产生了
        `s151(y=2×节距) → s144(y=1×节距)` 这种朝上的箭头，图上没有任何提示，
        只有"读起来怪"。用坐标断言代替肉眼，这类错才拦得住。
        （`assign` 边是"工序 → 同一道的机台"，y 相等，天然满足 ≥。）
        """
        for route in (self.route_a, self.route_b, self.route_one):
            with self.subTest(route=route.code):
                payload = self.graph(route).json()
                nodes = self.by_id(payload)
                for edge in payload["edges"]:
                    source, target = nodes[edge["source"]], nodes[edge["target"]]
                    self.assertGreaterEqual(
                        target["y"], source["y"],
                        f"边 {edge['id']} 朝上回退：{edge['source']}(y={source['y']})"
                        f" → {edge['target']}(y={target['y']})，泳道顺序把工艺先后排错了")

    def test_no_lane_content_overflows_into_the_next_lane(self):
        """**泳道节距必须盖得住泳道内容** —— 任何一条泳道的内容都不许越界。

        这条是 `LANE_H` 140→152 那次修复的守卫。原来的账：
        池节点 `y = lane_y + 96`、高 `48` → 内容底边到 `lane_y + 144`，
        而节距只有 140 → **每条带池的泳道都向下溢 4px**，压在下一条带子上。
        为什么必须改常量、而不是让消费方兜底：编辑器写了一段"中缝切分"吸收这 4px，
        大屏拓扑没有那段、于是常驻报警"车间分带重叠" —— 同一个缺陷，两个消费者
        各写一份补偿，第三个只能报警。**布局常量不该让每个消费者去补偿它。**

        断言两条（都对**每一条**泳道、每种图形状）：
        1. `底边 - 本道 y <= 节距`：节距盖得住内容（这条直接抓住 140 那个 bug）；
        2. `底边 <= 下一条泳道的 y`：不越界到下一道（消费者不用再兜底）。
        成员按 y 归道（工序行 = lane_y，池/机台行 = lane_y + POOL_DY），
        不按 `workshop` 字段归道 —— 机台节点的 `workshop` 是**机台自己的车间**，
        数据不一致时它会和所在泳道不同（那种情况有单独测试播报）。
        """

        def check(route):
            payload = self.graph(route).json()
            nodes = self.by_id(payload)
            lanes = payload["lanes"]
            for index, lane in enumerate(lanes):
                lane_y = min(nodes[sid]["y"] for sid in lane["step_ids"])
                members = [node for node in payload["nodes"]
                           if node["y"] in (lane_y, lane_y + POOL_DY)]
                bottom = max(node["y"] + node["h"] for node in members)
                self.assertLessEqual(
                    bottom - lane_y, LANE_H,
                    f"{route.code} 泳道 {lane['workshop']!r} 的内容高 {bottom - lane_y}"
                    f"px 超过节距 {LANE_H}px —— 会压到下一条带子上")
                if index + 1 < len(lanes):
                    next_y = min(nodes[sid]["y"]
                                 for sid in lanes[index + 1]["step_ids"])
                    self.assertLessEqual(
                        bottom, next_y,
                        f"{route.code} 泳道 {lane['workshop']!r} 的底边 y={bottom}"
                        f" 越界到下一道（y={next_y}）")

        # 三种形态：多道+多池（A）、跨车间+未分车间+池在首列之后（B）、单工序（ONE）
        for route in (self.route_a, self.route_b, self.route_one):
            with self.subTest(route=route.code):
                check(route)

        # 第四种形态：有**已绑机台**（机台行也在同一带子里，底边同为 144）
        self.a_bag.default_machine = self.m_b1
        self.a_bag.save(update_fields=["default_machine"])
        with self.subTest(route="A + 绑定机台"):
            check(self.route_a)

    def test_two_complete_routes_are_deterministic(self):
        """同一份数据调两次 → 响应**逐字节**相同。

        比的是 `response.content`（渲染后的字节），不是解析后的 dict：
        dict 比较不管 key 顺序，而前端拿到的是字节流。
        """
        for route in (self.route_a, self.route_b):
            with self.subTest(route=route.code):
                first = self.graph(route)
                second = self.graph(route)
                self.assertEqual(first.content, second.content)
                # 再显式比一次 JSON 文本，防止某天 content 被压缩/换编码
                self.assertEqual(json.dumps(first.json(), ensure_ascii=False),
                                 json.dumps(second.json(), ensure_ascii=False))

    def test_single_step_route_returns_200_with_warning(self):
        """仅有质检的路线提醒核对，不能断言必然不能发布。"""
        payload = self.graph(self.route_one).json()

        self.assertTrue(payload["route"]["chain_ok"])
        self.assertEqual(payload["meta"]["step_count"], 1)
        self.assertEqual(payload["meta"]["edge_count"], 0)
        self.assertIn("该路线仅登记质检工序，请结合实际生产流程核对。",
                      payload["meta"]["warnings"])

    def test_single_production_step_is_accepted(self):
        self.c_qc.name = "制布"
        self.c_qc.operation = self.op_weave
        self.c_qc.save(update_fields=["name", "operation"])
        payload = self.graph(self.route_one).json()
        self.assertTrue(payload["route"]["chain_ok"])
        self.assertFalse(any("质检工序" in warning for warning in payload["meta"]["warnings"]))


class ConfigGraphBindingTests(ConfigGraphMixin, TestCase):
    """工序绑定默认机台 → 多一个机台节点 + 一条 assign 边。"""

    def test_bound_machine_adds_node_and_assign_edge(self):
        self.a_bag.default_machine = self.m_b1
        self.a_bag.save(update_fields=["default_machine"])

        payload = self.graph(self.route_a).json()
        nodes = self.by_id(payload)

        machine_node = nodes[f"m{self.m_b1.pk}"]
        self.assertEqual(machine_node["type"], "machine")
        self.assertEqual(machine_node["src"], "derived")
        self.assertEqual(machine_node["binding"],
                         {"kind": "machine", "id": self.m_b1.pk})
        self.assertEqual(machine_node["label"], "QA-CG-B1 制袋机1#")
        # 与**本泳道的**池节点同一行（0 号位是池，机台从 1 号位起）。
        # bag 泳道按 min(seq) 是第 3 条（index=2）→ y = 2*LANE_H + 96。
        # 这条断言专门钉住"池/机台的 y 必须跟泳道走"：泳道顺序一改而池 y 没跟着改，
        # 机台就会飘到上一条泳道里去，而图上看起来只是"有点高"，不会报错。
        #
        # ⚠ 横向已改成「所有工序列**右侧**的独立列带」：x = (最大工序列号 + 1 + 槽位)
        #   × 列宽。路线 A 有 4 道工序（列号 0..3），这台机是本泳道的 0 号槽
        #   → (3 + 1 + 0) * 258 = 1032（与节距无关，只跟列宽有关）。
        #   为什么不再按「本泳道第几号位」排：工序的 x 现在按全局列号走，
        #   机台若还排在 1、2 号列，任何 rank ≥ 2 的工序画 assign 边都会**朝左回退**；
        #   而"同一台机被两道工序绑定"时按 rank 定位也一样会朝左 ——
        #   只有统一放右侧能保证所有 assign 边一律朝右。
        self.assertEqual((machine_node["x"], machine_node["y"]),
                         ((3 + 1 + 0) * (W + GAP), 2 * LANE_H + POOL_DY))
        # 机台也必须带 rank，且 **rank 就是列号**（x / 列宽）。
        # 为什么这条重要：工序/池/泳道都有 rank，机台要是没有，
        # 将来谁写 `node.rank ?? 0` 就会把机台画到 0 号列，正好和最左的工序**重叠**，
        # 而且不报错 —— 缺省值填出来的位置看起来"正常"。
        self.assertEqual(machine_node["rank"], 3 + 1 + 0)
        self.assertEqual(machine_node["x"], machine_node["rank"] * (W + GAP))
        self.assertEqual(self.by_id(payload)["pool:bag"]["y"],
                         2 * LANE_H + POOL_DY)

        self.assertIn({
            "id": f"a-s{self.a_bag.pk}-m{self.m_b1.pk}",
            "type": "assign",
            "source": f"s{self.a_bag.pk}",
            "target": f"m{self.m_b1.pk}",
            "src": "derived",
            "diagram_id": "RT-BAG-01",
        }, payload["edges"])
        self.assertEqual(payload["meta"]["node_count"], 7)   # 6 + 1 台机
        self.assertEqual(payload["meta"]["edge_count"], 4)   # 3 物料 + 1 分派

    def test_unbound_step_has_no_machine_node(self):
        payload = self.graph(self.route_a).json()
        self.assertEqual([node["type"] for node in payload["nodes"]].count("machine"), 0)
        self.assertEqual([edge["type"] for edge in payload["edges"]].count("assign"), 0)

    def test_same_machine_bound_by_two_steps_draws_one_node_two_edges(self):
        """两条工序绑同一台机 → 节点只画一次，但两条 assign 边都在。

        节点 id 是 `m+机台主键`：两次都生成就是**重复 id**，
        前端按 id 建索引时会后者覆盖前者，其中一条工序的分派线直接消失。
        """
        self.a_bag.default_machine = self.m_b1
        self.a_bag.save(update_fields=["default_machine"])
        self.a_qc.default_machine = self.m_b1
        self.a_qc.save(update_fields=["default_machine"])

        payload = self.graph(self.route_a).json()
        ids = [node["id"] for node in payload["nodes"]]
        self.assertEqual(ids.count(f"m{self.m_b1.pk}"), 1)
        assign = [edge for edge in payload["edges"] if edge["type"] == "assign"]
        self.assertEqual({edge["id"] for edge in assign},
                         {f"a-s{self.a_bag.pk}-m{self.m_b1.pk}",
                          f"a-s{self.a_qc.pk}-m{self.m_b1.pk}"})

    def test_machine_in_another_workshop_is_reported_not_silently_moved(self):
        self.a_weave.default_machine = self.m_b1      # 制布工序绑了制袋车间的机台
        self.a_weave.save(update_fields=["default_machine"])

        payload = self.graph(self.route_a).json()
        warnings = payload["meta"]["warnings"]
        self.assertTrue(any("不一致" in text for text in warnings), warnings)
        # 不替人纠正：节点照画（它确实被绑了），位置跟工序走
        self.assertIn(f"m{self.m_b1.pk}", self.by_id(payload))


class ConfigGraphScopeTests(ConfigGraphMixin, TestCase):
    """车间隔离：整条路线可见时，只能看到本车间的泳道。"""

    def bag_user_client(self):
        user = make_user("qa_cg_bag", role="车间主任")
        UserWorkshop.objects.create(user=user, workshop="bag")
        client = APIClient()
        client.force_login(user)
        return client

    def test_bag_user_only_sees_own_lane(self):
        client = self.bag_user_client()
        response = client.get(f"/api/v1/mdm/routes/{self.route_a.pk}/config-graph/")
        self.assertEqual(response.status_code, 200, response.content[:500])
        payload = response.json()

        self.assertEqual([lane["workshop"] for lane in payload["lanes"]], ["bag"])
        nodes = self.by_id(payload)
        self.assertEqual(set(nodes), {f"s{self.a_bag.pk}", f"s{self.a_qc.pk}",
                                      "pool:bag"})
        # 只剩一条泳道时它必须是 index 0（y=0）—— 纵向位置按**过滤后**重新排，
        # 不是沿用过滤前的道号：否则车间用户会看到图从屏幕中间开始，上面空一块。
        self.assertEqual(nodes[f"s{self.a_bag.pk}"]["y"], 0)
        self.assertEqual(nodes["pool:bag"]["y"], POOL_DY)
        # 被挡掉的工序/机台不能以任何形式出现在响应里（包括 code 字符串）。
        # 注意**只查"节点形式的制布"**：警告文案里会点出"制布车间"这个**车间名**，
        # 那是有意为之 —— 车间主任知道自己厂里有制布车间，不算泄露；
        # 泄露的是"这条路线里制布是第 1 道、绑了哪台机"这类工序级事实。
        body = response.content.decode()
        self.assertNotIn("QA-CG-F1", body)
        self.assertNotIn(f'"id":"s{self.a_weave.pk}"', body)
        self.assertNotIn('"label":"制布"', body)
        self.assertNotIn("MC-FA", body)
        # 剩下的两道工序仍然相邻 → 一条边；不指向被删掉的节点
        self.assertEqual([edge["id"] for edge in payload["edges"]],
                         [f"e-s{self.a_bag.pk}-s{self.a_qc.pk}"])
        # 说清楚"图是断的"，别让人以为这条路线只有两道工序
        self.assertTrue(any("隐藏" in text for text in payload["meta"]["warnings"]),
                        payload["meta"]["warnings"])

    def test_unassigned_lane_stays_visible_for_workshop_user(self):
        """`workshop=""` 是全厂共用（规则 R0），不属于任何车间 → 车间用户照旧可见。"""
        client = self.bag_user_client()
        payload = client.get(
            f"/api/v1/mdm/routes/{self.route_b.pk}/config-graph/").json()
        self.assertIn("", [lane["workshop"] for lane in payload["lanes"]])

    def test_route_of_another_workshop_returns_404(self):
        foreign = ProcessRoute.objects.create(
            code="RT-FAB-04", name="制布专属", product=self.product_fabric,
            version="v1.0")
        ProcessStep.objects.create(route=foreign, seq=1, name="制布",
                                   workshop="fabric")
        client = self.bag_user_client()
        self.client = client
        response = client.get(f"/api/v1/mdm/routes/{foreign.pk}/config-graph/")
        self.assertEqual(response.status_code, 404, response.content[:300])

    def test_requires_login(self):
        client = APIClient()
        response = client.get(f"/api/v1/mdm/routes/{self.route_a.pk}/config-graph/")
        self.assertIn(response.status_code, (401, 403))
