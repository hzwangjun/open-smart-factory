"""模型层测试：约束反例 + 注册幂等 + 默认值收口。

纪律：**每条约束都必须有"反例被拒"的用例**。
只测"正常数据能存进去"是证明不了任何事的 —— 没有约束的时候那也照样能存。
本文件里凡是 `assertRaises(IntegrityError)` 的地方，都是在证明"这条线真的通电"。

为什么每个反例都要包 `transaction.atomic()`
----------------------------------------
`TestCase` 把整个用例包在一个事务里。一旦某条 SQL 让事务进入"必须回滚"的状态
（SQLite/PostgreSQL 都是这样），后面的查询全部报
`TransactionManagementError`，真正想断言的 `IntegrityError` 会被这堆噪音盖住。
所以反例统一写成：

    with self.assertRaises(IntegrityError), transaction.atomic():
        ...写脏数据...

内层 atomic 当保存点用，异常退出来之后外层事务仍然可用。
"""

from django.db import IntegrityError, transaction
from django.core.exceptions import ValidationError
from django.test import TestCase

from twin.constants import DEVICE_NODE_VALUES
from twin.models import (TwinAssetComponent, TwinAssetNode, TwinAssetVersion,
                         TwinModelAsset, TwinSemanticType)
from twin.services import (apply_semantic_default, node_coverage,
                           rebuild_nodes)
from twin.tests_base import TwinWorldMixin


class NodeConstraintTests(TwinWorldMixin, TestCase):
    """`TwinAssetNode` 的约束反例 —— 逐条对应 team-lead 给的 5 条验收用例。"""

    def setUp(self):
        self.w = self.make_world()

    def _mk(self, **kwargs):
        return TwinAssetNode.objects.create(**kwargs)

    # ---------- 用例①：两个都填 ----------
    def test_both_device_fks_filled_is_rejected(self):
        """机台与 WCS 设备同时填 → 拒。

        为什么这条最重要：一台设备在图上只能有一个身份。两头都填之后，
        "点这台机看状态"要看哪张表？没人知道 —— 而数据是合法的，不报错。
        """
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="X1", node_type="machine",
                     machine=self.w.machine_a, wcs_equipment=self.w.equipment)

    # ---------- 用例②：machine 型但 machine 空（最容易漏的一条）----------
    def test_machine_type_without_machine_is_rejected(self):
        """`node_type=machine` 但没填机台 → 拒。

        ⚠ 这条是**最容易漏**的一条：只写"至多一个"（两个都填才拒）时，
          "一个都没有"是合法的 —— 于是 300 台设备的节点可以全是空壳，
          而列表页只会显示"300 条节点"，看不出里面一台设备都没有。
        """
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="X2", node_type="machine",
                     space_zone=self.w.zone_a)

    # ---------- 用例③：group 型却填了 machine ----------
    def test_group_type_with_machine_is_rejected(self):
        """区域轮廓节点填了机台 → 拒。

        ⚠ 这一条**只在把"每个类型各占一支"写进约束时才成立**。
          若按"~Q(node_type__in=[machine, equipment])"那种兜底写法，
          group 会被放行 —— 反例用例③一测就露。
        """
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="X3", node_type="group",
                     space_zone=self.w.zone_a, machine=self.w.machine_a)

    # ---------- 用例④：group 两个都空 ----------
    def test_group_with_no_device_passes(self):
        """区域轮廓节点两个都空 → 通过（它本来就该没有设备）。

        这条同时说明了为什么"约束一"只能是**至多一个**而不是"恰好一个"：
        group / asrs_slots 天然没有设备，P0-b 的 generate 会给每个区建一个这样的节点，
        若要求"恰好一个"，那 40 个区节点会全部被数据库拒绝。
        """
        node = self._mk(code="X4", node_type="group",
                        space_zone=self.w.zone_a)
        self.assertIsNone(node.machine_id)
        self.assertIsNone(node.wcs_equipment_id)

    # ---------- 用例⑤：machine 恰好一个 ----------
    def test_machine_with_exactly_one_device_passes(self):
        node = self._mk(code="X5", node_type="machine",
                        machine=self.w.machine_a, space_zone=self.w.zone_a)
        self.assertEqual(node.machine_id, self.w.machine_a.pk)

    def test_equipment_type_with_equipment_passes(self):
        node = self._mk(code="X6", node_type="equipment",
                        wcs_equipment=self.w.equipment)
        self.assertEqual(node.wcs_equipment_id, self.w.equipment.pk)

    def test_equipment_type_without_equipment_is_rejected(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="X7", node_type="equipment")

    # ---------- 部分唯一：一台设备只能有一个孪生身份 ----------
    def test_one_node_per_machine(self):
        self._mk(code="Y1", node_type="machine", machine=self.w.machine_a)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="Y2", node_type="machine", machine=self.w.machine_a)

    def test_one_node_per_equipment(self):
        self._mk(code="Y3", node_type="equipment", wcs_equipment=self.w.equipment)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="Y4", node_type="equipment", wcs_equipment=self.w.equipment)

    # ---------- 机台节点不许另存坐标 ----------
    def test_machine_node_must_not_store_pos(self):
        """机台节点存了 `pos_x` → 拒。

        坐标归 `mdm.Machine`。孪生侧再存一份 = 两个真相源，
        漂移时不报错，只是"图上位置和台账对不上"，而没人知道该信哪个。
        """
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="Z1", node_type="machine",
                     machine=self.w.machine_a, pos_x=100)

    # ---------- 绑定与状态源 ----------
    def test_static_binding_with_state_field_is_rejected(self):
        """静态对象配了状态源 → 拒（静态对象没有会变的状态）。"""
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="B1", node_type="group", space_zone=self.w.zone_a,
                     binding_kind="static", state_field="status")

    def test_dynamic_binding_without_any_source_is_rejected(self):
        """动态对象一个状态源都没有 → 拒（"会变"但没地方读，界面永远显示旧值）。"""
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._mk(code="B2", node_type="machine", machine=self.w.machine_a,
                     binding_kind="dynamic")

    def test_dynamic_binding_with_state_field_passes(self):
        node = self._mk(code="B3", node_type="machine", machine=self.w.machine_a,
                        binding_kind="dynamic", state_field="status")
        self.assertEqual(node.binding_kind, "dynamic")


class NodeCleanTests(TwinWorldMixin, TestCase):
    """`clean()` 里那几条**故意不进 DB** 的规则（理由见模型注释）。"""

    def setUp(self):
        self.w = self.make_world()

    def test_group_requires_zone_via_clean(self):
        """区域轮廓必须归属一个区 —— 走 `clean()`，不进 DB。

        为什么不进 DB：`space_zone` 是 `SET_NULL`（删区域不该被孪生表卡住）。
        若 DB 要求 group 非空，删区域时那条 `SET NULL` 的 UPDATE 会违反 CHECK，
        **删区域就被孪生表挡住了** —— 与"删区域不该被卡"的裁决直接冲突。
        """
        node = TwinAssetNode(code="C1", node_type="group")
        with self.assertRaises(ValidationError):
            node.full_clean()

    def test_group_with_asset_version_rejected_by_clean(self):
        asset = self.make_asset(self.w)
        version = asset.versions.first()
        node = TwinAssetNode(code="C2", node_type="group",
                             space_zone=self.w.zone_a, asset_version=version)
        with self.assertRaises(ValidationError):
            node.full_clean()

    def test_model_type_allows_null_asset_version(self):
        """⚠ 裁决④：`model` 型允许没有版本（P0-a 客户还没灌模型）。

        这条**不许收紧**：收紧之后 P0-a 建出来的节点全部非法。
        """
        node = TwinAssetNode(code="C3", node_type="model")
        node.full_clean()  # 不抛就算过
        self.assertFalse(node.renderable)

    def test_renderable_is_derived_not_stored(self):
        """`renderable` 必须是派生属性，不能是一列。

        断言方式：给它赋值应当抛 `AttributeError`（属性没有 setter）——
        如果哪天有人把它改成模型字段，赋值就成功了，这条立刻红。
        这正是"防第二真相源"的机器守卫。
        """
        node = TwinAssetNode(code="C4", node_type="machine",
                             machine=self.w.machine_a)
        self.assertFalse(node.renderable)
        with self.assertRaises(AttributeError):
            node.renderable = True

    def test_needs_model_only_for_device_types(self):
        zone_node = TwinAssetNode(code="C5", node_type="group",
                                  space_zone=self.w.zone_a)
        dev_node = TwinAssetNode(code="C6", node_type="machine",
                                 machine=self.w.machine_a)
        self.assertFalse(zone_node.needs_model)   # 区域节点不该有"缺模型"
        self.assertTrue(dev_node.needs_model)


class RebuildTests(TwinWorldMixin, TestCase):
    """注册命令的幂等性 —— P0-b 的 generate 会沿用它。"""

    def setUp(self):
        self.w = self.make_world()

    def test_first_run_creates_everything(self):
        report = rebuild_nodes()
        # 2 个区(group) + 2 台机台 + 1 台设备 = 5
        self.assertEqual(report["created"], 5)
        self.assertEqual(report["updated"], 0)
        self.assertEqual(TwinAssetNode.objects.count(), 5)
        self.assertEqual(TwinAssetNode.objects.filter(node_type="group").count(), 2)
        self.assertEqual(TwinAssetNode.objects.filter(node_type="machine").count(), 2)

    def test_second_run_creates_nothing_and_updates_all(self):
        """第二次：created=0 / updated=N —— 这就是"幂等"的可观测证据。"""
        first = rebuild_nodes()
        second = rebuild_nodes()
        self.assertEqual(first["created"], 5)
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["updated"], first["created"])
        self.assertEqual(TwinAssetNode.objects.count(), 5)  # 没有变多

    def test_manual_node_is_not_overwritten(self):
        """`is_manual=True` 的节点跑两次也不能被抹掉。

        为什么这条比"幂等"更要紧：人把手动调的坐标改回去，**不会报错** ——
        只会在某天发现"画面又歪了，我上次明明调过"。
        """
        rebuild_nodes()
        node = TwinAssetNode.objects.get(code="MC-A1")
        node.is_manual = True
        node.translate_x = 9876
        node.save(update_fields=["is_manual", "translate_x"])

        report = rebuild_nodes()

        node.refresh_from_db()
        self.assertEqual(node.translate_x, 9876, "人工改过的坐标被命令覆盖了")
        self.assertEqual(report["skipped_manual"], 1)
        self.assertEqual(report["updated"], 4)  # 剩下 4 条照常刷新

    def test_manual_zone_node_also_skipped(self):
        rebuild_nodes()
        zone_node = TwinAssetNode.objects.get(code="zone:ZA")
        zone_node.is_manual = True
        zone_node.save(update_fields=["is_manual"])

        report = rebuild_nodes()
        self.assertEqual(report["skipped_manual"], 1)
        self.assertTrue(TwinAssetNode.objects.get(code="zone:ZA").is_manual)

    def test_dry_run_writes_nothing(self):
        report = rebuild_nodes(dry_run=True)
        self.assertEqual(report["created"], 5)
        self.assertTrue(report["dry_run"])
        self.assertEqual(TwinAssetNode.objects.count(), 0)

    def test_code_collision_between_machine_and_equipment_fails_loudly(self):
        """机台与 WCS 设备同名 → 必须**报错**，不许静默只留一条。

        为什么会出现：机台与设备来自两张表、两套编码习惯，某天撞名完全可能。
        撞名时若静默跳过，图上就是"少了一台设备"，而没人知道少了。
        """
        from wcs.models import WcsEquipment

        WcsEquipment.objects.create(code="MC-A1", name="撞名设备",
                                    equipment_type="conveyor")
        with self.assertRaises(ValueError) as ctx:
            rebuild_nodes()
        self.assertIn("节点编码冲突", str(ctx.exception))


class CoverageTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.w = self.make_world()
        rebuild_nodes()

    def test_identity_holds(self):
        """`ready + missing == 设备型节点数` —— 覆盖率的恒等式。

        这条断了意味着分母混进了 group/asrs_slots/model（它们本来就不该有设备模型），
        表现是覆盖率永远显示"缺 N 个"，运维怎么补都补不满。
        """
        cov = node_coverage()
        devices = TwinAssetNode.objects.filter(
            node_type__in=DEVICE_NODE_VALUES).count()
        self.assertEqual(cov["node_total"], 5)
        self.assertEqual(cov["scene_bound_total"], 0)
        self.assertEqual(devices, 3)
        self.assertEqual(cov["model_ready_total"] + cov["model_missing_total"], devices)
        self.assertEqual(cov["model_missing_total"], 3)  # P0-a 一台模型都没有

    def test_model_ready_counts_after_attaching_version(self):
        asset = self.make_asset(self.w)
        node = TwinAssetNode.objects.get(code="MC-A1")
        node.asset_version = asset.versions.first()
        node.save(update_fields=["asset_version"])

        cov = node_coverage()
        self.assertEqual(cov["model_ready_total"], 1)
        self.assertEqual(cov["model_missing_total"], 2)


class SemanticDefaultTests(TwinWorldMixin, TestCase):
    """`is_bindable` 的两层默认值必须由 `apply_semantic_default` 收口。"""

    def setUp(self):
        self.w = self.make_world()
        self.asset = self.make_asset(self.w)
        self.version = self.asset.versions.first()

    def _component(self, semantic, **kwargs):
        return TwinAssetComponent.objects.create(
            asset_version=self.version,
            comp_id=kwargs.pop("comp_id", "c_000000000001"),
            path=kwargs.pop("path", "Body/Door_01"),
            path_hash=kwargs.pop("path_hash", "0123456789abcdef"),
            name=kwargs.pop("name", "Door_01"),
            semantic_type_id=semantic, **kwargs)

    def test_dict_false_is_respected_on_create(self):
        """字典里 `panel` 默认不可绑 → 建出来的组件必须 `is_bindable=False`。

        若这里返回 True，说明列默认值把字典抹平了 —— 表现是"护罩也能点"，
        而没有任何报错。
        """
        comp = self._component("panel")
        self.assertFalse(comp.is_bindable)

    def test_dict_true_is_respected_on_create(self):
        comp = self._component("equipment")
        self.assertTrue(comp.is_bindable)

    def test_manual_override_is_not_reset_on_update(self):
        """人工改成 True 之后，再 save 不许被字典改回去。"""
        comp = self._component("panel")
        comp.is_bindable = True
        comp.save()
        comp.refresh_from_db()
        self.assertTrue(comp.is_bindable)

    def test_slots_container_forces_unbindable(self):
        """立库货架的组件强制不可绑（跨两跳的判断，DB 写不出来）。"""
        slots_asset = self.make_asset(self.w, code="SC-01",
                                      asset_type="slots_container")
        comp = TwinAssetComponent.objects.create(
            asset_version=slots_asset.versions.first(),
            comp_id="c_000000000002", path="Rack/Bay_01",
            path_hash="fedcba9876543210", name="Bay_01",
            semantic_type_id="bay")
        self.assertFalse(comp.is_bindable)

    def test_unknown_semantic_code_raises(self):
        """字典里没有的语义 → 必须炸，不许静默当 True。"""
        comp = TwinAssetComponent(asset_version=self.version,
                                  comp_id="c_000000000003", path="X/Y",
                                  path_hash="1111111111111111", name="Y")
        comp.semantic_type_id = "does_not_exist"
        with self.assertRaises(ValueError):
            apply_semantic_default(comp, force=True)

    def test_bulk_create_path_must_call_helper(self):
        """`bulk_create` 绕过 `save()` —— 这正是必须有独立函数的原因。

        这条用例证明"绕过"是真的：不调 helper 时，列默认值 True 会覆盖字典的 False。
        """
        comp = TwinAssetComponent(
            asset_version=self.version, comp_id="c_000000000004",
            path="Body/Panel_01", path_hash="2222222222222222",
            name="Panel_01", semantic_type_id="panel")
        # 先看"忘记调"会怎样：列默认值 True
        self.assertTrue(comp.is_bindable)
        # 调了才对
        apply_semantic_default(comp, force=True)
        self.assertFalse(comp.is_bindable)


class AssetVersionConstraintTests(TwinWorldMixin, TestCase):
    def setUp(self):
        self.w = self.make_world()

    def test_version_no_unique_per_asset(self):
        asset = self.make_asset(self.w, versions=("v1",))
        with self.assertRaises(IntegrityError), transaction.atomic():
            TwinAssetVersion.objects.create(asset=asset, version_no="v1")

    def test_same_sha_twice_in_live_status_rejected(self):
        """同一资产下同一指纹只允许一个"活"版本（重复上传会被挡）。"""
        asset = self.make_asset(self.w, versions=("v1",))
        sha = asset.versions.first().file_sha256
        with self.assertRaises(IntegrityError), transaction.atomic():
            TwinAssetVersion.objects.create(asset=asset, version_no="v2",
                                            file_sha256=sha, status="draft")

    def test_deprecated_version_can_reuse_sha(self):
        """已弃用的版本不参与唯一性 —— 允许重新发布同一份文件。"""
        asset = self.make_asset(self.w, versions=("v1",))
        sha = asset.versions.first().file_sha256
        TwinAssetVersion.objects.filter(asset=asset).update(status="deprecated")
        v2 = TwinAssetVersion.objects.create(asset=asset, version_no="v2",
                                             file_sha256=sha, status="published")
        self.assertEqual(v2.status, "published")

    def test_same_sha_across_assets_allowed(self):
        """不同资产可以复用同一个 glb（规格 AS-02 异常②）。

        ⚠ 唯一约束是 `(asset, file_sha256)`，不是全表 `file_sha256` ——
          这条断言的就是"少写一列会怎样"：写成全表唯一时两个资产不能共用一个文件，
          而客户的两个楼栋用同一份"标准层"模型是非常正常的。
        """
        a1 = self.make_asset(self.w, code="AS-A", versions=("v1",))
        a2 = self.make_asset(self.w, code="AS-B", versions=())
        sha = a1.versions.first().file_sha256
        TwinAssetVersion.objects.create(asset=a2, version_no="v9", file_sha256=sha)
        self.assertEqual(TwinAssetVersion.objects.filter(file_sha256=sha).count(), 2)


class SemanticDictionarySeedTests(TestCase):
    def test_seed_rows_present_after_migrate(self):
        """迁移必须灌满 9 行 —— 空字典会让组件导入的第一行就失败。"""
        self.assertEqual(TwinSemanticType.objects.count(), 9)
        self.assertEqual(
            set(TwinSemanticType.objects.values_list("code", flat=True)),
            {"equipment", "conveyor", "bay", "door", "panel", "rack",
             "structural", "label_point", "other"})

    def test_other_exists_because_default_points_to_it(self):
        """`TwinAssetComponent.semantic_type` 的默认值是字符串 `"other"` ——
        字典里没有它，任何"不填语义"的组件都会存不进去。"""
        self.assertTrue(TwinSemanticType.objects.filter(code="other").exists())


class ModelAssetTests(TwinWorldMixin, TestCase):
    def test_asset_code_unique(self):
        w = self.make_world()
        self.make_asset(w, code="AS-DUP")
        with self.assertRaises(IntegrityError), transaction.atomic():
            TwinModelAsset.objects.create(code="AS-DUP", name="重复")

    def test_zone_delete_nulls_asset_zone_not_blocked(self):
        """删区域不该被资产卡住（SET_NULL），孤儿由自检报。"""
        w = self.make_world()
        asset = self.make_asset(w)
        w.zone_a.delete()
        asset.refresh_from_db()
        self.assertIsNone(asset.space_zone_id)

    def test_zone_delete_nulls_node_zone_not_blocked(self):
        """删区域也不该被**节点**卡住 —— 这条是"group 必须带区不能进 DB"的直接证据。

        如果哪天有人把"group 必须带 space_zone"写成 DB 约束，这条会红：
        SQLite 在执行 `SET NULL` 那条 UPDATE 时会校验 CHECK 并拒绝删除。
        """
        w = self.make_world()
        rebuild_nodes()
        w.zone_a.delete()
        node = TwinAssetNode.objects.get(code="zone:ZA") if TwinAssetNode.objects.filter(
            code="zone:ZA").exists() else None
        # 区域节点跟着区一起走了（space_zone 置空后它仍在，但已无归属）
        # 关键断言：删除动作本身没被数据库拒绝
        self.assertTrue(TwinAssetNode.objects.filter(code="MC-A1").exists())
        if node is not None:
            self.assertIsNone(node.space_zone_id)
