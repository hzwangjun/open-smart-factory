"""图层契约（``twin/layers.py``）与组态图 ``rank``（列号）的回归测试。

本文件守两件**跨模块**的事，所以它放在 ``twin/`` 下而不是各自模块的 tests_*.py：

1. **GIS 与组态图对同一份 ``layers`` 数组必须给出同一个结论**。
   这两套校验曾经各写一份，并且已经分叉过一次（``process`` 收 ``audience``、
   ``gis`` 不收），后果是同一份图层数组过两个校验器一个过、一个 400。
   所以这里最要紧的一条不是"某个字段被拒了"，而是
   ``test_gis_and_process_agree_on_the_same_layers`` —— 它把"两边一致"这件事
   直接钉住。将来有人"恢复"旧白名单（把 ``audience`` 从 gis 那边删掉），
   这条会立刻变红，而不是等到用户保存时才发现。

   反过来，**两边本来就不该一致的**那部分也要钉住：图层 id 的**形状**与
   **空列表补哪一层**是分开的（GIS 的 id 要当底图校准的键用、还要与前端的兜底
   常量对齐；组态图的 id 只是分组名）。所以这里既有"必须相同"的断言，
   也有"必须不同"的断言（``test_default_layer_id_differs_by_document_type``）——
   只钉一半的话，将来"顺手统一一下"仍然能把契约改坏。

2. **``rank``（工序在整条路线上的 0-based 列号）与 x 坐标的关系**。
   ``x == rank * (W + GAP)`` 是前端对齐与"箭头不许朝左回退"的依据，
   而且它同时是"生成接口 → 前端拖动 → 存回 ``document['process']``"这条链上
   的一环：生成的节点必须能原样过 ``validate_process`` 的白名单
   （``rank`` 漏在 ``NODE_KEYS`` 外的话，第一次保存就 400）。

⚠ 断言里的 200 / 58 / 152 是**接口契约的一部分**（与前端 ``NODE_W=200`` 一致），
   所以直接写死数字，不从 ``mdm.views`` 里 import —— 常量被改了而前端没改时，
   从常量 import 的测试会跟着一起变绿，等于什么都没测（与
   ``mdm/tests_config_graph.py`` 同一个理由）。
"""

import copy
import json

from django.test import TestCase
from rest_framework.exceptions import ValidationError

from mdm.tests_config_graph import ConfigGraphMixin

from .gis import validate_gis
from .layers import DEFAULT_LAYER, MAX_LAYERS, validate_layers
from .process import validate_process

W, GAP = 200, 58
PITCH = W + GAP          # 一个列宽（列与列之间的水平距离）= 258


def layer(**overrides):
    """一个最小的合法图层（合法到"只缺缺省值"的程度）。"""
    base = {"id": "a" * 32, "name": "生产区"}
    base.update(overrides)
    return base


def failure_message(call, *args, **kwargs):
    """跑一次校验并返回**渲染后的错误文本**（断言文案用）。

    为什么不用 ``assertRaises``：这是个模块级函数（没有 ``self``），
    而它要被很多个测试共用。用 try/except 反而更直白 ——
    "没抛异常"本身就是最值得说清楚的失败（校验放过了不该放过的东西）。
    ``json.dumps`` 之后断言 ``assertIn``，就是在断"用户真能看到那句话"：
    ``ValidationError.detail`` 里是 ``ErrorDetail``（``str`` 的子类），
    直接 ``str()`` 会丢掉"哪个键 + 哪几条"的结构。
    """
    try:
        call(*args, **kwargs)
    except ValidationError as error:
        return json.dumps(error.detail, ensure_ascii=False)
    raise AssertionError(f"{getattr(call, '__name__', call)} 应该拒绝这份输入，"
                         f"但它通过了 —— 校验漏了这条规则")


class LayersContractTests(TestCase):
    """``validate_layers`` 的逐条规则（正向 + 异常 + 边界）。"""

    # ---------- 规则 e：audience 缺省**跟随 visible** ----------
    def test_audience_defaults_to_visible_false(self):
        """``visible=False`` 且没写 audience → ``audience=False``。

        这是本轮最容易写错的一条：原来的 process 实现里 audience 缺省恒 True。
        恒 True 的后果是"升级后老场景凭空多出一层给观众看，而没人改过它"——
        用户看到的是"我在编辑端明明关掉了，大屏上还在"。
        """
        layers = validate_layers([layer(visible=False)], where="process")
        self.assertIs(layers[0]["visible"], False)
        self.assertIs(layers[0]["audience"], False)

    def test_audience_defaults_to_visible_true(self):
        layers = validate_layers([layer(visible=True)], where="process")
        self.assertIs(layers[0]["audience"], True)
        # 连 visible 都没写（缺省 True）时同样跟随 → True
        layers = validate_layers([layer()], where="process")
        self.assertIs(layers[0]["visible"], True)
        self.assertIs(layers[0]["audience"], True)

    def test_explicit_audience_is_not_overridden_by_visible(self):
        """显式给了 audience 就照它 —— 那是用户的明确选择。

        典型场景：给调试用的标注层"我能看见、观众别看见"（visible=True + audience=False）。
        如果实现成"一律跟随 visible"，这种层在大屏上会暴露出来。
        """
        layers = validate_layers([layer(visible=True, audience=False)],
                                 where="process")
        self.assertIs(layers[0]["visible"], True)
        self.assertIs(layers[0]["audience"], False)
        # 反向也要成立（编辑端藏起来、但给观众看）
        layers = validate_layers([layer(visible=False, audience=True)],
                                 where="process")
        self.assertIs(layers[0]["visible"], False)
        self.assertIs(layers[0]["audience"], True)

    # ---------- 规则 d / e：布尔必须是真 bool ----------
    def test_non_bool_flags_are_rejected_and_name_the_field(self):
        """``1`` / ``"true"`` / ``None`` 都不算布尔，且错误里必须点名是哪个字段。

        为什么 ``1`` 也不行：``True`` 是 ``int`` 的子类，反过来说"整数 1 就是真"
        在很多语言里都成立，允许它就会让前端传 ``"false"``（非空字符串，为真）
        时图层**照样显示** —— 表现是"开关点了没反应"，最难排查的一类。
        """
        for field in ("visible", "locked", "audience"):
            for bad in (1, 0, "true", None):
                with self.subTest(field=field, bad=bad):
                    message = failure_message(
                        validate_layers, [layer(**{field: bad})], where="process")
                    self.assertIn(field, message,
                                  f"错误文案没点名是哪个字段：{message}")

    # ---------- 规则 b：白名单 ----------
    def test_unknown_layer_key_is_named_in_the_error(self):
        """多一个键就报，而且**报出那个键名**（否则用户得自己数 JSON 的键）。"""
        message = failure_message(
            validate_layers, [layer(blend_mode="multiply")], where="process")
        self.assertIn("blend_mode", message)

    # ---------- 规则 a：类型与上限 ----------
    def test_non_list_and_over_limit_are_rejected_with_numbers(self):
        self.assertIn("图层配置须为数组",
                      failure_message(validate_layers, {"a": 1}, where="process"))
        # 上限文案必须带**实际数**与**上限**：只说"图层太多"等于没说该删几层
        too_many = [layer(id=f"l{i}") for i in range(MAX_LAYERS + 1)]
        message = failure_message(validate_layers, too_many, where="process")
        self.assertIn(str(MAX_LAYERS + 1), message)
        self.assertIn(str(MAX_LAYERS), message)
        # 正好 32 层要能过（边界值不能被"上限 32"误伤）
        just_enough = [layer(id=f"l{i}") for i in range(MAX_LAYERS)]
        self.assertEqual(len(validate_layers(just_enough, where="process")),
                         MAX_LAYERS)

    # ---------- 规则 g：空 → 默认层 ----------
    def test_empty_or_missing_layers_become_the_default_layer(self):
        expected = [{"id": "default", "name": "默认", "visible": True,
                     "locked": False, "audience": True, "opacity": 1}]
        self.assertEqual(validate_layers([], where="process"), expected)
        self.assertEqual(validate_layers(None, where="process"), expected)
        # 默认层不能被"就地改返回值"污染：两次调用必须各自独立
        first = validate_layers([], where="process")
        first[0]["name"] = "被改了"
        self.assertEqual(validate_layers([], where="process"), expected)
        self.assertEqual(DEFAULT_LAYER["name"], "默认")

    # ---------- 规则 h：至少一层未锁定 ----------
    def test_all_layers_locked_is_rejected(self):
        """全部 locked=True → 整张图谁都改不了，必须在保存时拦下。

        为什么这是硬错误而不是"让用户自己解开"：元素全都还在、界面看起来完全正常，
        只是点不动。用户没有任何提示可循，只能怀疑权限或浏览器。
        """
        message = failure_message(
            validate_layers,
            [layer(id="a" * 32, locked=True), layer(id="b" * 32, locked=True)],
            where="process")
        self.assertIn("locked", message)
        self.assertIn("未锁定", message)
        # 留一层未锁定就能过
        self.assertEqual(len(validate_layers(
            [layer(id="a" * 32, locked=True), layer(id="b" * 32)],
            where="process")), 2)

    # ---------- 规则 c / f：id 与 opacity ----------
    def test_bad_ids_and_opacity_are_rejected(self):
        cases = (
            ({"id": ""}, "id"),
            ({"id": "x" * 65}, "id"),
            ({"id": "有 空格"}, "id"),
            ({"id": "引号\"在"}, "id"),
            ({"opacity": 2}, "opacity"),
            ({"opacity": -0.1}, "opacity"),
            ({"opacity": "0.5"}, "opacity"),
            ({"name": ""}, "name"),
        )
        for overrides, expected in cases:
            with self.subTest(overrides=overrides):
                self.assertIn(expected, failure_message(
                    validate_layers, [layer(**overrides)], where="process"))
        # id 层内唯一
        message = failure_message(validate_layers,
                                  [layer(id="dup"), layer(id="dup")],
                                  where="process")
        self.assertIn("重复", message)

    def test_normalised_output_has_fixed_key_order(self):
        """规范化后的键顺序固定（前端按序列化结果做 diff 时不会因键序抖动）。"""
        layers = validate_layers([{"name": "生产区", "id": "a" * 32}],
                                 where="process")
        self.assertEqual(list(layers[0]), ["id", "name", "visible", "locked",
                                           "audience", "opacity"])
        self.assertEqual(layers[0]["opacity"], 1)


class SharedContractBetweenGisAndProcessTests(TestCase):
    """**本次合并的目的**：两个校验器对同一份 ``layers`` 必须给出同一个结论。"""

    LAYERS = [
        # 一条"真实前端会发出来"的图层：显式的 audience + 隐藏层 + 半透明
        {"id": "1" * 32, "name": "生产区域", "visible": True, "locked": False,
         "audience": True, "opacity": 0.6},
        # 没写 audience 的隐藏层：两边都必须补成 audience=False（跟随 visible）
        {"id": "2" * 32, "name": "标注", "visible": False},
        # 我能看见、观众别看见
        {"id": "3" * 32, "name": "调试", "visible": True, "audience": False},
    ]

    def test_gis_and_process_agree_on_the_same_layers(self):
        process_layers = validate_process(
            {"layers": copy.deepcopy(self.LAYERS), "elements": {}})["layers"]
        gis_layers = validate_gis({"layers": copy.deepcopy(self.LAYERS)}, [])["layers"]

        self.assertEqual(process_layers, gis_layers,
                         "同一份 layers 过两个校验器结果不同 —— 图层契约又分叉了")
        # 两边都必须补出 audience，且跟随 visible
        self.assertEqual([row["audience"] for row in gis_layers],
                         [True, False, False])

    def test_gis_accepts_audience(self):
        """**行为变更守卫**：GIS 从此也接受 ``audience``。

        这条是给"将来有人恢复旧白名单"准备的：把 ``audience`` 从 GIS 侧再删掉，
        上面那条结果比较会因为"gis 400 了"而报错，但报错信息是异常而不是差异，
        读起来不像契约问题。所以再单独断一次"GIS 收下它、并原样保留"。
        """
        gis_layers = validate_gis(
            {"layers": [layer(audience=False, visible=True)]}, [])["layers"]
        self.assertIn("audience", gis_layers[0])
        self.assertIs(gis_layers[0]["audience"], False)

    def test_gis_document_is_stable_across_repeated_saves(self):
        """GIS 文档**存第二次也必须过** —— 这条钉住"默认层自己必须合规"。

        ``layers=[]`` 会被补一层。补谁，是**按文档类型**决定的（GIS 与组态图的
        默认层 id 不同，理由见 ``twin/layers.py`` 模块头）。补进来的那一层会走
        与用户数据完全相同的校验，所以"第一次存成功、第二次 400"这种 bug
        在这里就会被抓住 —— 用"把上次的返回值再喂给校验器"来模拟第二次保存。
        """
        first = validate_gis({"layers": []}, [])
        self.assertEqual(first["layers"][0]["id"],
                         "00000000000000000000000000000001")
        second = validate_gis(first, [])           # 第二次保存
        self.assertEqual(first["layers"], second["layers"])

    def test_gis_empty_layers_gets_the_frontend_default_layer(self):
        """空 ``layers`` → 补的那一层必须与**前端兜底常量**同一个 id。

        ``static/js/scene_gis_shared.js`` 里写死了
        ``defaultLayer = '00000000000000000000000000000001'``，
        ``layerFor(doc, id)`` 对空 ``layer_id`` 就用它兜底。
        如果后端补的是组态图那层 ``default``，前端会把空 ``layer_id`` 的节点
        解析到 ``0000…0001``，而图层列表里根本没有这个 id ——
        **后端说的默认层和前端说的默认层是两个 id，两边各自都对、合起来对不上**，
        表现是"节点明明在，按图层查却查不到它"。
        """
        layers = validate_gis({"layers": []}, [])["layers"]
        self.assertEqual([layer["id"] for layer in layers],
                         ["00000000000000000000000000000001"])
        self.assertEqual(layers[0]["name"], "模型")

    def test_gis_rejects_non_uuid_layer_id_and_names_the_id(self):
        """GIS 的图层 id 仍是 32 位十六进制串（它的 id 还要当底图校准的键用）。

        错误必须**指着 id 说**：旧实现把"多了个键"与"id 不合法"压成同一句
        ``图层标识须为唯一UUID``，用户照着提示永远改不对。
        所以这里既断"提 id"，也断"不把锅甩给字段"。
        """
        message = failure_message(
            validate_gis, {"layers": [layer(id="layer-1", name="生产区")]}, [])
        self.assertIn("layer-1", message)
        self.assertIn("id", message)
        self.assertNotIn("未知字段", message,
                         f"id 不合法却报成了字段问题：{message}")

    def test_default_layer_id_differs_by_document_type(self):
        """默认层 id **两边不同是契约**，不是没统一干净。

        组态图补 ``default``（它的 id 只是分组名，可读优先）；
        GIS 补 ``0000…0001``（必须与前端的兜底常量一致）。
        这条测试的作用是：将来有人"顺手统一一下"时，会立刻看到两种文档各自的期望值。
        """
        self.assertEqual(
            validate_process({"elements": {}})["layers"][0]["id"], "default")
        self.assertEqual(
            validate_gis({"layers": []}, [])["layers"][0]["id"],
            "00000000000000000000000000000001")

    def test_gis_inherits_the_shared_rules(self):
        """共用之后，GIS 侧自动获得同样的严格度（不是"只放宽、不收紧"）。"""
        # 未知字段
        self.assertIn("blend_mode", failure_message(
            validate_gis, {"layers": [layer(blend_mode="multiply")]}, []))
        # 非法布尔
        self.assertIn("visible", failure_message(
            validate_gis, {"layers": [layer(visible=1)]}, []))
        # 全部锁定
        self.assertIn("未锁定", failure_message(
            validate_gis, {"layers": [layer(locked=True)]}, []))
        # 空数组补默认层（"补了之后还能不能存第二次"，见上一条测试）
        self.assertEqual(
            validate_gis({"layers": []}, [])["layers"][0]["name"], "模型")


class ConfigGraphRankTests(ConfigGraphMixin, TestCase):
    """``route_config_graph`` 的 ``rank``（列号）与 x 坐标。

    直接复用 ``mdm/tests_config_graph.py`` 的造数装置（两条跨车间路线 +
    机台池 + 未分车间泳道）：造数只有一份，"同一份数据跑不同断言"才成立。
    """

    def test_rank_is_contiguous_and_x_is_rank_times_pitch(self):
        """工序的 rank 必须是**连续的 0..n-1**，且 ``x == rank * (200+58)``。

        为什么强调"连续"：rank 是**列号**，不是 ``seq`` 的原值。
        ``seq`` 允许跳号（历史数据里有 10/20/30），直接拿 seq 当列号会在图上
        留出成片的空白列 —— 一条 5 道工序的路线排出 30 列宽。
        """
        payload = self.graph(self.route_a).json()
        steps = [node for node in payload["nodes"] if node["type"] == "step"]
        self.assertEqual(sorted(node["rank"] for node in steps),
                         list(range(len(steps))))
        for node in steps:
            self.assertEqual(node["x"], node["rank"] * PITCH,
                             f"节点 {node['id']} 的 x 不等于 rank*{PITCH}")

    def test_pool_rank_is_its_lane_min_rank(self):
        """池节点的 rank = 它所属泳道里**最小**的 rank。"""
        payload = self.graph(self.route_a).json()
        nodes = {node["id"]: node for node in payload["nodes"]}
        for lane in payload["lanes"]:
            ranks = [nodes[sid]["rank"] for sid in lane["step_ids"]]
            self.assertEqual(lane["rank"], min(ranks),
                             f"泳道 {lane['workshop']!r} 的 rank 不是道内最小 rank")
            pool = nodes.get(f"pool:{lane['workshop']}")
            if pool is not None:
                self.assertEqual(pool["rank"], min(ranks))

    def test_pool_x_follows_its_lane_first_column(self):
        """池节点的 x = **本泳道最小的 rank** × 列宽（不再固定 0 号位）。

        为什么这条是硬契约：前端的泳道底色按"本道元素的 x 范围"画。
        池固定在 0 时，工序在后面的泳道（print 在 x=516..716）带子会被从 0 拉到 716，
        左半截是**空白** —— 读图的人看到的是"这一段漏了工序"，
        而组态图唯一的职责就是"顺序 + 归属"，空白会被读成缺失。
        实测演示库 39 条路线 / 56 条泳道里，有 **17 条泳道**属于
        "有池 + 本道首列 rank>0"，最大空白 574px（3*258-200）。

        同时断"带内无空洞列"：本道元素占用的列号必须是连续的一段。
        （工序之间天然隔一个 GAP=58px，那是节距不是空洞；这里查的是"整列缺失"。）
        """
        for route in (self.route_a, self.route_b):
            with self.subTest(route=route.code):
                payload = self.graph(route).json()
                nodes = {node["id"]: node for node in payload["nodes"]}
                for lane in payload["lanes"]:
                    members = [nodes[sid] for sid in lane["step_ids"]]
                    pool = nodes.get(f"pool:{lane['workshop']}")
                    if pool is not None:
                        members.append(pool)
                        self.assertEqual(
                            pool["x"], lane["rank"] * PITCH,
                            f"泳道 {lane['workshop']!r} 的池节点没跟本道首列走")
                        # 池的 x 必须 ≥ 本道首列 —— 它是带子的左边界，不能凸出去
                        self.assertGreaterEqual(pool["x"], min(
                            nodes[sid]["x"] for sid in lane["step_ids"]))
                    columns = sorted({node["x"] // PITCH for node in members})
                    self.assertEqual(
                        columns, list(range(columns[0], columns[-1] + 1)),
                        f"泳道 {lane['workshop']!r} 的列号不连续（带内出现空洞列）："
                        f"{columns}")

    def test_material_edges_never_go_leftwards(self):
        """物料边的 ``target.x`` 必须 **>  ``source.x``** —— 这条是 rank 换来的。

        旧实现（泳道内下标）在 route 9 上产生了 ``seq2(x=258) → seq3(x=0)`` 这种
        **向左回退**的箭头，读起来像"倒序做了两步"。改成全局列号后，
        rank 沿工序链严格 +1，Δx 恒为一个列宽（258）、Δy 恒为一个泳道节距（152），
        全图所有物料边同一个斜率，永远不会回头。

        用坐标断言代替肉眼：这类"图在说假话"的毛病，界面上不会有任何报错。
        """
        for route in (self.route_a, self.route_b, self.route_one):
            with self.subTest(route=route.code):
                payload = self.graph(route).json()
                nodes = {node["id"]: node for node in payload["nodes"]}
                for edge in payload["edges"]:
                    if edge["type"] != "material":
                        continue
                    source = nodes[edge["source"]]
                    target = nodes[edge["target"]]
                    self.assertGreater(
                        target["x"], source["x"],
                        f"边 {edge['id']} 向左回退：{edge['source']}"
                        f"(x={source['x']}) → {edge['target']}(x={target['x']})")

    def test_assign_edges_never_go_leftwards(self):
        """``assign`` 边（工序 → 它绑的机台）也必须一律**朝右**。

        这条覆盖两种最容易出错的排法：
          · **同一台机被两道工序绑定**（只画一个节点，两道工序列号不同）；
          · **一道工序绑了一台列号很小的机台**（工序在很右边）。
        如果机台按"本泳道第几号位"或"它所属工序的 rank"定位，
        上面两种情况都会画出**朝左**的箭头 —— 读起来像"这道工序用的是右边那台"。
        现在的排法是"所有工序列**右侧**的独立列带"
        （``x = (最大工序列号 + 1 + 槽位) * 列宽``），天然只朝右。
        """
        # 两道工序绑同一台机（bag 泳道），另一道最靠左的工序绑 fabric 的机台
        self.a_bag.default_machine = self.m_b1
        self.a_qc.default_machine = self.m_b1
        self.a_weave.default_machine = self.m_f1
        for step in (self.a_bag, self.a_qc, self.a_weave):
            step.save(update_fields=["default_machine"])

        payload = self.graph(self.route_a).json()
        nodes = {node["id"]: node for node in payload["nodes"]}
        assign = [edge for edge in payload["edges"] if edge["type"] == "assign"]
        self.assertEqual(len(assign), 3, "三道工序各一条 assign 边")
        for edge in assign:
            source = nodes[edge["source"]]
            target = nodes[edge["target"]]
            self.assertGreater(
                target["x"], source["x"],
                f"assign 边 {edge['id']} 向左回退：{edge['source']}"
                f"(x={source['x']}) → {edge['target']}(x={target['x']})")
            # 机台列在所有工序列右侧：x 必须大于任何一道工序的 x
            self.assertGreater(target["x"], max(
                node["x"] for node in payload["nodes"]
                if node["type"] == "step"))

    def test_every_node_rank_equals_its_column(self):
        """**每个**节点（工序 / 池 / 机台）的 `rank` 都等于它所在的列号 `x / 258`。

        为什么机台也必须带 rank（这一条是本轮补的）：同一个字段在一类节点上有、
        另一类上没有，读的人只能靠猜。将来谁写 `node.rank ?? 0`，
        机台就会被画到 0 号列 —— 正好和最左边那道工序**重叠**，而且**不报错**。
        这与"`type:"machine"` 没有渲染分支、静默落进工序分支被画成工序卡"
        是同一类缺陷：缺省值填出来的位置看起来"正常"，错的地方没有任何信号。
        所以这里断的是**穷尽性**（每个节点都必须有），不只是"机台的值对不对"。
        """
        self.a_bag.default_machine = self.m_b1
        self.a_bag.save(update_fields=["default_machine"])

        payload = self.graph(self.route_a).json()
        self.assertTrue(any(node["type"] == "machine" for node in payload["nodes"]),
                        "这条测试需要至少一个机台节点")
        for node in payload["nodes"]:
            self.assertIn("rank", node,
                          f"节点 {node['id']}（type={node['type']}）没有 rank")
            self.assertEqual(
                node["x"], node["rank"] * PITCH,
                f"节点 {node['id']} 的 rank={node['rank']} 与 x={node['x']} 不一致"
                f"（rank 就是列号，两者必须永远相等）")

    def test_generated_nodes_survive_process_validation(self):
        """生成 → 拖动 → 保存：生成的节点原样存回去**必须过** process 白名单。

        这条是为 ``rank`` 专门加的：生成接口新增了 ``rank``，
        而 ``twin/process.py::NODE_KEYS`` 是节点字段的白名单 ——
        漏加 ``rank`` 的话，用户第一次"生成 + 保存"就 400
        （报"未知字段 ['rank']"），而前端什么都没做错。
        """
        payload = self.graph(self.route_a).json()
        result = validate_process({
            "layers": [],
            "elements": {"nodes": payload["nodes"], "edges": payload["edges"]},
        })
        self.assertEqual(len(result["elements"]["nodes"]), len(payload["nodes"]))
        # rank 被原样保留（不是被静默丢弃 —— 静默丢弃是最坏的失败方式）
        self.assertEqual([node["rank"] for node in result["elements"]["nodes"]
                          if node["type"] == "step"], [0, 1, 2, 3])

    def test_rank_must_be_a_non_negative_integer(self):
        """``rank`` 有就必须是非负整数；没有也能存（手画节点 / 老图）。"""
        from .tests_process import sample_process

        for bad in (-1, 1.5, "3", True):
            with self.subTest(bad=bad):
                process = sample_process()
                process["elements"]["nodes"][0]["rank"] = bad
                self.assertIn("rank", failure_message(validate_process, process))
        # 不带 rank 的老节点照旧能过（老图不能被新字段卡住）
        process = sample_process()
        self.assertNotIn("rank", process["elements"]["nodes"][0])
        self.assertEqual(len(validate_process(process)["elements"]["nodes"]), 3)
