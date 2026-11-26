"""A12 · `manage.py twin_audit` 的验收测试。

为什么不写进 `mdm/tests.py`：那个文件这一轮被三个人同时改过，谁都撞过车。
新文件零冲突，也让"体检"这件事的验收集中在一处。

这组测试守的是**尺子本身**，不是它量出来的数：
    · 八条判据各有正例/反例，缺一向就等于没测（`>=` 写成 `>` 只会错一边）；
    · 四条退出码的语义不能混（0/1/2/3 各表示不同的人要做不同的事）；
    · 分母为 0 不许算作"100% 通过"（`0/0` 是这套体检最容易出现的假绿）；
    · 非自检时必须只读（体检改数据，等于医生顺手改病历）；
    · 基线只管"下降"，且下降要说清"掉了多少 + 是哪些对象"。
"""

import json
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from mdm.models import Building, Machine, PosSource, SpaceZone


def _run(*args):
    """跑一次体检，返回 ``(stdout, stderr, 退出码)``。

    为什么捕获 ``SystemExit`` 而不是用 ``assertRaises``：0 是"正常返回"、
    非 0 才抛。要同时拿到两种情况的退出码，只能这样比。
    """
    out, err = StringIO(), StringIO()
    code = 0
    try:
        call_command("twin_audit", *args, stdout=out, stderr=err)
    except SystemExit as exc:
        code = exc.code
    return out.getvalue(), err.getvalue(), code


def _payload(*args):
    text, err, code = _run("--json", *args)
    return json.loads(text), code


class TwinAuditBase(TestCase):
    """造一个"四条硬指标全通过"的最小厂区，各测试在此基础上加脏数据。"""

    def site(self, floor_count=1, width=20000, depth=20000):
        b = Building.objects.create(code="1#", name="一号楼", batch="T",
                                    width=width, depth=depth, cx=0, cy=0,
                                    floor_count=floor_count)
        f = b.levels.create(level=0, name="1F")
        return b, f

    def zone(self, floor, code="bag-1", kind="machine", workshop="bag",
             ox=0, oy=0, w=5000, h=5000, props=None):
        return SpaceZone.objects.create(code=code, name=code, kind=kind,
                                        workshop=workshop, ox=ox, oy=oy, w=w, h=h,
                                        floor=floor, props=props or {})

    def machine(self, code="MC-1", zone=None, workshop="bag",
                pos=(0, 0), src=PosSource.GRID):
        x, y = pos if pos else (None, None)
        return Machine.objects.create(code=code, name=code, workshop=workshop,
                                      space_zone=zone, pos_x=x, pos_y=y,
                                      pos_w=2400 if pos else None,
                                      pos_h=2000 if pos else None,
                                      pos_src=src)

    def clean_world(self):
        """四硬指标 100%：1 栋楼 1 层、1 个机台区 1 台机（有坐标有来源）。"""
        _, f = self.site()
        z = self.zone(f)
        self.machine(zone=z)
        return z

    @staticmethod
    def codes(payload):
        return [i["code"] for i in payload["issues"]]


# ============================================================================
# ① 实测 0/130 时仍然退出 0 —— 钉住"不计入判定"
# ============================================================================
class MeasuredIsNotGatingTests(TwinAuditBase):
    def test_zero_measured_still_passes(self):
        """`其中实测 0/N` 是进度项，不许把命令判红。

        没有这条，输出里那个括号只是一句注释：谁都能在下一版把
        `field` 加进硬指标，然后命令每天红，红到没人看。
        """
        self.clean_world()
        payload, code = _payload()
        self.assertEqual(payload["measured"]["hit"], 0)
        self.assertGreater(payload["measured"]["total"], 0)
        self.assertEqual(code, 0, "实测 0 台不该导致失败")
        self.assertEqual(payload["verdict"], "ok")


# ============================================================================
# ② 退出码两向：只造 info → 0；再加一条 error → 1
# ============================================================================
class ExitCodeTwoWayTests(TwinAuditBase):
    def test_info_only_passes(self):
        z = self.clean_world()
        # 再补一个"声明了车间但没装机"的区 → info
        self.zone(z.floor, code="flexo-9", workshop="flexo")
        payload, code = _payload()
        self.assertIn("declared_without_equipment", self.codes(payload))
        self.assertEqual(payload["issue_counts"]["error"], 0)
        self.assertEqual(code, 0, "info 不计入失败")

    def test_incomplete_hard_metric_fails(self):
        """硬指标不满 → 退出码 1（不是 2）。

        2 是"测不了"，1 是"测出来不合格"。一台机没挂区，是后者。
        """
        self.clean_world()
        self.machine(code="MC-NOZONE", zone=None)
        payload, code = _payload()
        attribution = payload["hard_metrics"][0]
        self.assertEqual((attribution["hit"], attribution["total"]), (1, 2))
        self.assertEqual(code, 1, "硬指标不满必须退 1")
        self.assertEqual(payload["verdict"], "data_error")

    def test_one_error_fails(self):
        z = self.clean_world()
        self.zone(z.floor, code="flexo-9", workshop="flexo")          # info
        self.zone(z.floor, code="bad", ox=19000, w=5000)              # error：越界
        payload, code = _payload()
        self.assertIn("zone_overflow", self.codes(payload))
        self.assertEqual(payload["issue_counts"]["error"], 1)
        self.assertEqual(code, 1, "有 error 必须退 1")


# ============================================================================
# ②b 「来源标注」判的是**四值白名单**，不是 `!= none`
# ============================================================================
class SourceMetricTests(TwinAuditBase):
    """`estimated` 能绕过 `clean()` 写进库，所以判据必须是白名单。

    为什么非要有这条：`pos_src != none` 在"某台被 `.update(pos_src='estimated')`"
    时会给出一盏错误的绿灯 —— 硬指标 130/130 全绿，而其中一台的值根本不该存在。
    而这种写入只有 `.update()` / raw SQL 干得出来，所以测试也必须用 `.update()`
    造：走 `save()` 会被 `clean()` 拦住，那就测不到"绕过之后硬指标放不放行"。
    """

    def test_estimated_written_by_update_counts_as_unlabeled(self):
        self.clean_world()
        m = self.machine(code="MC-EST", zone=SpaceZone.objects.get())
        # 绕过 clean()：clean 只在 full_clean()/表单路径跑，update() 直接落到 SQL
        Machine.objects.filter(pk=m.pk).update(pos_src=PosSource.ESTIMATED)

        payload, code = _payload()
        sourced = next(x for x in payload["hard_metrics"] if x["key"] == "sourced")

        self.assertEqual((sourced["hit"], sourced["total"]), (1, 2),
                         "estimated 必须算未标注（否则假绿灯）")
        # 决定性证据：换个判据（!= none）就会数成 2 台 —— 断言两者不同，
        # 才能证明实现用的不是那个会放行的版本。
        self.assertEqual(Machine.objects.exclude(pos_src=PosSource.NONE).count(), 2,
                         "场景本身要成立：!= none 的口径确实会把它数进去")
        self.assertEqual(code, 1, "有一台来源不合法 → 硬指标不满 → 退 1")

    def test_field_choices_exclude_estimated(self):
        """`estimated` 不在字段 choices 里 —— 表单不许提供"选了必然报错"的选项。

        `choices` 是"这个字段能存什么"的**声明**。声明一个永远存不进去的值，
        声明本身就是假的；而它的表现是用户在后台下拉里选一次、报错一次。
        """
        field = Machine._meta.get_field("pos_src")
        values = [v for v, _label in field.choices]
        self.assertEqual(values, ["none", "grid", "sim", "cad", "field"],
                         "choices 必须恰好是可落库的 5 档（且顺序稳定）")
        self.assertNotIn(PosSource.ESTIMATED.value, values,
                         "estimated 是渲染派生值，不许出现在下拉里")

    def test_clean_still_rejects_estimated_after_narrowing(self):
        """choices 收窄之后，`clean()` 仍是**唯一**的拦截点，不能跟着被删。

        choices 只在 `full_clean()` 的表单路径生效，而 DB 层没有任何约束
        （CharField 的 choices 不生成 CHECK）。所以 `save()` / `.update()`
        这条路上，`clean()` 是最后一道——它被"收窄之后多余了"这种理由删掉，
        就再也没有东西拦 `estimated` 了。
        """
        from django.core.exceptions import ValidationError

        self.clean_world()
        m = Machine.objects.get()
        m.pos_src = PosSource.ESTIMATED
        with self.assertRaises(ValidationError) as ctx:
            m.clean()          # 直接调模型校验，绕开 choices 那层
        self.assertIn("pos_src", ctx.exception.message_dict)

    def test_storable_sources_stays_in_sync_with_choices(self):
        """白名单必须与字段 choices 对得上：新增枚举值时要有人做一次决定。

        只断言"四值 ⊆ choices"不够 —— choices 可以多出值而白名单不动，
        那时新值既写不进判定也不会报错。所以断言"两边相加正好等于全集"。
        """
        import mdm.management.commands.twin_audit as ta

        self.assertEqual(
            set(ta.STORABLE_SOURCES) | {PosSource.NONE, PosSource.ESTIMATED},
            set(PosSource),
            "字段 choices 变了而 STORABLE_SOURCES 没跟着决定：新值是允许落库的吗？")


# ============================================================================
# ③ 分母为 0 → 退出码 2（0/0 不许当成 100%）
# ============================================================================
class UnusableTests(TwinAuditBase):
    def test_empty_database_exits_2_with_fixed_message(self):
        text, err, code = _run()
        self.assertEqual(code, 2, "库空时不许报通过（0/0 == 100% 是假绿）")
        self.assertIn("无数据，无法体检", text + err)

    def test_zero_zones_exits_2(self):
        """有楼没区：`区 props 合规` 的分母为 0，同样测不了。"""
        b = Building.objects.create(code="1#", name="楼", batch="T", width=1,
                                    depth=1, cx=0, cy=0, floor_count=1)
        b.levels.create(level=0, name="1F")
        text, err, code = _run()
        self.assertEqual(code, 2)
        self.assertIn("区 props 合规", text + err)


# ============================================================================
# ④ 八条判据，每条各自正例/反例（不许断言总数：一条写错会被别的凑够）
# ============================================================================
class ProbeTests(TwinAuditBase):
    def test_zone_overflow(self):
        z = self.clean_world()
        b = z.floor.building
        # 正例：区右下角压出楼栋
        self.zone(z.floor, code="out", ox=b.width - 1000, w=2000)
        self.assertIn("zone_overflow", self.codes(_payload()[0]))

    def test_zone_overflow_boundary_is_legal(self):
        z = self.clean_world()
        b = z.floor.building
        # 反例：**恰好等于边界**不算越界（`>` 写成 `>=` 只有这条能抓）
        self.zone(z.floor, code="edge", ox=b.width - 5000, w=5000, oy=0, h=5000)
        self.assertNotIn("zone_overflow", self.codes(_payload()[0]))

    def test_declared_without_equipment(self):
        z = self.clean_world()
        self.zone(z.floor, code="decl", workshop="flexo")
        self.assertIn("declared_without_equipment", self.codes(_payload()[0]))

    def test_declared_without_equipment_needs_workshop(self):
        z = self.clean_world()
        # 反例：没声明车间 + 0 台 → 这不是"已规划未装机"（是"未配车间"那一类）
        self.zone(z.floor, code="nows", kind="receiving", workshop="")
        self.assertNotIn("declared_without_equipment", self.codes(_payload()[0]))

    def test_machine_zone_without_machine(self):
        z = self.clean_world()
        self.zone(z.floor, code="empty", kind="machine", workshop="")
        self.assertIn("machine_zone_without_machine", self.codes(_payload()[0]))

    def test_machine_zone_with_workshop_is_not_that_code(self):
        z = self.clean_world()
        # 反例：有 workshop 的 0 台区归 `declared_without_equipment`，
        # 两条边界互斥 —— 否则同一个区被报两次，墙上"问题 N 条"有一半是重影
        self.zone(z.floor, code="ws0", kind="machine", workshop="bag")
        codes = self.codes(_payload()[0])
        self.assertNotIn("machine_zone_without_machine", codes)

    def test_storage_zone_with_machine(self):
        z = self.clean_world()
        st = self.zone(z.floor, code="st", kind="storage", workshop="")
        self.machine(code="MC-ST", zone=st)
        self.assertIn("storage_zone_with_machine", self.codes(_payload()[0]))

    def test_storage_zone_empty_is_fine(self):
        z = self.clean_world()
        self.zone(z.floor, code="st0", kind="storage", workshop="")
        self.assertNotIn("storage_zone_with_machine", self.codes(_payload()[0]))

    def test_floor_count_mismatch(self):
        # 正例：声明 2 层，只建 1 层
        _, f = self.site(floor_count=2)
        z = self.zone(f)
        self.machine(zone=z)
        self.assertIn("floor_count_mismatch", self.codes(_payload()[0]))

    def test_floor_count_consistent(self):
        self.clean_world()      # 1 层且声明 1 层
        self.assertNotIn("floor_count_mismatch", self.codes(_payload()[0]))

    def test_workshop_split(self):
        """同车间的**机台**分布在 2 个区 → error。"""
        z = self.clean_world()
        z2 = self.zone(z.floor, code="bag-2", workshop="bag")
        self.machine(code="MC-2", zone=z2)
        self.assertIn("workshop_split", self.codes(_payload()[0]))

    def test_two_zones_declaring_same_workshop_without_machines(self):
        """反例：两个区都**声明** bag，但只有 1 个区有机台 → 不算拆分。

        这条专门防"按区声明分组"的写法：那种写法在这里会误报，
        而真正该报的场景（机台分散）它反而看不见。
        """
        z = self.clean_world()
        self.zone(z.floor, code="bag-declared", workshop="bag")   # 声明但没有机台
        self.assertNotIn("workshop_split", self.codes(_payload()[0]))

    def test_zone_workshop_mismatch(self):
        z = self.clean_world()
        z2 = self.zone(z.floor, code="bag-2", workshop="bag")
        self.machine(code="MC-CO", zone=z2, workshop="coating")
        self.assertIn("zone_workshop_mismatch", self.codes(_payload()[0]))

    def test_zone_without_workshop_never_mismatches(self):
        z = self.clean_world()
        st = self.zone(z.floor, code="st", kind="storage", workshop="")
        self.machine(code="MC-ST", zone=st)       # 库区里的机台
        self.assertNotIn("zone_workshop_mismatch", self.codes(_payload()[0]))

    def test_asrs_zone_without_params(self):
        z = self.clean_world()
        self.zone(z.floor, code="asrs1", kind="asrs", workshop="",
                  props={"wcs_library": "stacker"})
        self.assertIn("asrs_zone_without_params", self.codes(_payload()[0]))

    def test_zone_without_wcs_library_is_not_that_code(self):
        z = self.clean_world()
        # 反例：没设 wcs_library —— 它连"库类型"都没声明，谈不上缺参数
        self.zone(z.floor, code="asrs2", kind="asrs", workshop="")
        self.assertNotIn("asrs_zone_without_params", self.codes(_payload()[0]))


# ============================================================================
# ⑤ 只读：非 --self-test 时不许改任何一行
# ============================================================================
class ReadOnlyTests(TwinAuditBase):
    def test_audit_does_not_write(self):
        self.clean_world()
        before_m = list(Machine.objects.order_by("code")
                        .values_list("code", "pos_x", "pos_src", "updated_at"))
        before_z = list(SpaceZone.objects.order_by("code")
                        .values_list("code", "props"))
        self.assertEqual(Machine.objects.count(), 1)

        _run()          # 文字版
        _run("--json")  # JSON 版

        after_m = list(Machine.objects.order_by("code")
                       .values_list("code", "pos_x", "pos_src", "updated_at"))
        after_z = list(SpaceZone.objects.order_by("code")
                       .values_list("code", "props"))
        self.assertEqual(before_m, after_m, "体检改动了机台表")
        self.assertEqual(before_z, after_z, "体检改动了区域表")
        self.assertEqual(Machine.objects.count(), 1)


# ============================================================================
# ⑥ --self-test：造脏数据 → 必须非 0 → 已回滚
# ============================================================================
class SelfTestTests(TwinAuditBase):
    def test_self_test_success_exits_0_and_rolls_back(self):
        """自证**成功**必须退 0（不是内层那个 1）。

        1 在本命令的语义里是"体检发现数据错"。若自证成功也返 1：
          · CI 会把"自检通过"记成失败，然后有人把它从流水线里摘掉；
          · "自证失败"与"自证成功但内层发现 error"变得无法区分 ——
            而这两件事的第一处理人完全不同（改工具 vs 改数据）。
        """
        self.clean_world()
        before = (Machine.objects.count(), SpaceZone.objects.count(),
                  Building.objects.count())

        text, err, code = _run("--self-test")

        self.assertEqual(code, 0, "自证通过必须退 0，否则 CI 会把它当失败")
        self.assertIn("自证通过", text + err)
        self.assertIn("已回滚", text + err)
        after = (Machine.objects.count(), SpaceZone.objects.count(),
                 Building.objects.count())
        self.assertEqual(before, after, "self-test 没有回滚干净，脏数据落库了")

        # 自检必须能证明"8 条判据都还能量出来"。少一条就说明有判据死了，
        # 而它在正常库上是 0 命中 —— 静默的死，没人会发现。
        for code_name in ("zone_overflow", "declared_without_equipment",
                          "machine_zone_without_machine", "storage_zone_with_machine",
                          "floor_count_mismatch", "workshop_split",
                          "zone_workshop_mismatch", "asrs_zone_without_params"):
            self.assertIn(code_name, text + err, f"self-test 没命中 {code_name}")


    def test_self_test_passes_on_empty_database(self):
        """**空库**上跑自证也必须退 0。

        这条路径永远不会被真实数据走到（今天库里有 130 台 / 40 区），
        但它最容易和"分母为 0 → 退 2"那条硬约束打架：
        体检在空库上无法判定（2），而自证恰恰**就是要证明"体检在造完脏数据后
        能判出问题"** —— 两者不是一个口径。若不测，将来有人为了"统一退出码"
        把自证的 0 改成 2，CI 立刻就红，而没人知道是为什么。
        """
        # 什么都不建：库是空的
        self.assertEqual(Machine.objects.count(), 0)

        text, err, code = _run("--self-test")

        self.assertEqual(code, 0, "空库上自证通过也必须是 0（不是 2）")
        self.assertIn("自证通过", text + err)
        # 回滚后依然是空库
        self.assertEqual(Machine.objects.count(), 0)
        self.assertEqual(SpaceZone.objects.count(), 0)
        self.assertEqual(Building.objects.count(), 0)

    def test_broken_guard_makes_self_test_exit_3(self):
        """守卫失效（造了脏数据却仍然"通过"）→ 必须退 3，不许退 0 也不许退 1。

        为什么非要这条：只测"成功退 0"的话，一个**永远退 0** 的实现也能过 ——
        那时自证就退化成一句"跑过了"，而它存在的意义正是"尺子还活着"。
        """
        import mdm.management.commands.twin_audit as ta

        self.clean_world()
        ok_payload = {"verdict": "ok", "exit_code": 0, "issues": []}
        # 让体检永远返回"通过"，模拟判据被写坏
        with patch.object(ta.Command, "_audit",
                          return_value=(ok_payload, ta.EXIT_OK)):
            text, err, code = _run("--self-test")
        self.assertEqual(code, 3, "守卫没响却退 0/1，等于自证可以被绕过")
        self.assertIn("判据本身出错", text + err)

    def test_dirty_rollback_failure_exits_3(self):
        """回滚不干净 → 必须退 3（脏数据落库比"没验"更严重）。"""
        import mdm.management.commands.twin_audit as ta

        self.clean_world()
        before = Machine.objects.count()
        # 让事务不回滚：脏数据留在库里 → 行数变化必须被自检抓住
        with patch.object(ta.transaction, "set_rollback", lambda *a, **k: None):
            text, err, code = _run("--self-test")

        self.assertEqual(code, 3, "回滚失败必须退 3")
        self.assertIn("没有回滚干净", text + err)
        self.assertNotEqual(Machine.objects.count(), before,
                            "场景本身要成立：这条测试必须真的把脏数据留了下来")


# ============================================================================
# ⑦ 基线：只管下降；且必须说清"掉了多少 + 是哪些对象"；不许有刷基线的开关
# ============================================================================
class BaselineTests(TwinAuditBase):
    def test_baseline_drop_fails_and_names_objects(self):
        import mdm.management.commands.twin_audit as ta

        self.clean_world()
        with patch.dict(ta.BASELINE["progress"], {"field_measured": 3}):
            payload, code = _payload()
        self.assertEqual(code, 1, "低于基线必须失败")
        drops = payload["baseline_drops"]
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0]["lost"], 3)
        text, _, _ = _run()
        with patch.dict(ta.BASELINE["progress"], {"field_measured": 3}):
            text, _, _ = _run()
        self.assertIn("掉了 3", text, "只给一个数，人会去改基线而不是查原因")
        self.assertIn("涉及对象", text, "要说清是哪些对象")

    def test_above_baseline_is_not_a_failure(self):
        """变高是进步，不许红 —— 否则"补了数据反而失败"这种反直觉会把命令废掉。"""
        import mdm.management.commands.twin_audit as ta

        z = self.clean_world()
        m = Machine.objects.get()
        m.pos_src = PosSource.FIELD
        m.save(update_fields=["pos_src"])
        with patch.dict(ta.BASELINE["progress"], {"field_measured": 0}):
            payload, code = _payload()
        self.assertEqual(payload["measured"]["hit"], 1)
        self.assertEqual(code, 0)

    def test_no_baseline_write_switches(self):
        """`--update-baseline` / `--force-pass` 必须不存在。

        一存在，命令红了就刷一下变绿，而刷不需要理解原因 —— 那正是基线失效的开始。
        """
        for flag in ("--update-baseline", "--force-pass"):
            with self.assertRaises(CommandError):
                call_command("twin_audit", flag, stdout=StringIO(), stderr=StringIO())


# ============================================================================
# ⑧ --json 与文字版一一对应；--json + --self-test 互斥 → 3
# ============================================================================
class OutputContractTests(TwinAuditBase):
    def test_json_and_text_agree(self):
        z = self.clean_world()
        self.zone(z.floor, code="flexo-9", workshop="flexo")     # info
        text, _, code_text = _run()
        payload, code_json = _payload()
        self.assertEqual(code_text, code_json)

        # 硬指标每一行都要能在文字版里找到同样的两个数
        for m in payload["hard_metrics"]:
            self.assertIn(f"{m['hit']}/{m['total']}", text,
                          f"{m['label']} 的数字在文字版里对不上")
            self.assertIn(m["label"], text)
        self.assertEqual(payload["issue_counts"]["info"], 1)
        self.assertIn("info 1 条", text)
        # 三段标题固定
        for head in ("[1] 硬指标", "[2] 判据命中", "[3] 进度指标"):
            self.assertIn(head, text)

    def test_json_conflicts_with_self_test(self):
        self.clean_world()
        text, err, code = _run("--json", "--self-test")
        self.assertEqual(code, 3, "参数冲突是 3（判据/工具本身的问题），不是 1")
        self.assertIn("互斥", text + err)


# ============================================================================
# 附：进度指标"测不了"时不许写成 0
# ============================================================================
class ProgressMetricHonestyTests(TwinAuditBase):
    def test_unlinked_metric_is_not_reported_as_zero(self):
        """字段不存在时输出 `—` 并注明原因，不写 0。

        写成 0 会让人去催"库位怎么还没挂区"，而真正缺的是一列外键。
        """
        self.clean_world()
        payload, code = _payload()
        self.assertEqual(code, 0)
        loc = next(p for p in payload["progress"] if p["key"] == "location_linked")
        self.assertIsNone(loc["hit"], "未接入必须是 null，不能是 0")
        self.assertFalse(loc["linked"])
        self.assertTrue(loc["why"], "必须写清为什么测不了（缺哪个字段、归哪张卡）")
        text, _, _ = _run()
        self.assertIn("未接入", text)
