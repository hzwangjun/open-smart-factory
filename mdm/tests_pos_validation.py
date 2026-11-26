"""A05 · 机台坐标保存校验的验收测试。

这份测试要证明**两件相反的事**，缺一件就说明实现走偏了：

1. **四条阻断真的能拦住** —— 而且必须靠**构造数据**证明。
   当前 130 台机台的坐标是 `seed_layout`/`sim_machine_layout` 摆的，四条阻断
   在真实数据上命中 0 条。如果只写"跑一遍现网数据没有阻断 → 通过"，
   那这个断言**永远为真**（空集断言），删掉整个校验模块它照样绿。
   本项目反复在治的就是这种"看起来测了、其实是空集"的绿。

2. **五条警告必须仍然存得进去** —— 只测"拦住了"会逼着实现者把所有规则都写成
   阻断，而现场一旦被挡住，唯一的出路是**把坐标改成图上好看的假值**。
   假值比越界值难发现一百倍：越界还能在图上看出来，假值看起来完全正常。
   所以每条警告都要断言"表单通过 + 数据库里的新值确实生效"。

另外三条专门守"消息不会互相吞掉"：
  · 规则 3 与规则 4 同时命中 → **两条警告都在**（不许只显示最后一条）；
  · 规则 4 必须**点名**冲突机台编码（只说"有重叠"没法让人去挪设备）；
  · 规则 8 警告之后 `pos_src` **不许被自动降级**（那是程序替人做数据决策）。

跑法：`python manage.py test mdm.tests_pos_validation`
"""

from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from mdm.models import (Building, Machine, PosSource, SpaceZone)
from mdm.pos_validation import (ALLOWED_ROTATIONS, BLOCKING, TRUSTED_SOURCES,
                                WARNING, format_problem, show_value,
                                split_by_severity, validate_pos)

# ==================== 纯对象工厂（不建库） ====================
def fake_zone(w=5000, h=4000, code="bag-1"):
    """一个"尺寸正常"的区域。故意用假对象：区域尺寸规则是一条纯算术，不需要数据库。"""
    return SimpleNamespace(code=code, w=w, h=h)


def fake_machine(**over):
    """造一台**完全合法**的机台，再由调用方覆盖个别字段。

    为什么先造全合法、再改一格
    ------------------------
    这样每条规则的"红"都能归因到**被改的那一格**。
    若每个测试各写一坨散装字段，很容易出现"这条规则红了，但其实是因为别处漏填"，
    那种测试无论实现对错都会红，等于没测。
    """
    base = dict(pk=None, code="M-01", name="一号机",
                pos_x=100, pos_y=200, pos_w=800, pos_h=600, pos_rot=0,
                pos_src=PosSource.GRID,
                space_zone=None, space_zone_id=None)
    base.update(over)
    return SimpleNamespace(**base)


def fields_of(problems):
    """问题列表 → 字段名列表（断言"是哪一格出的问题"时比看全文好读）。"""
    return [p.field for p in problems]


def reasons_of(problems):
    """问题列表 → 原因全文拼起来（用来断言"点名了哪台机台"之类的关键信息）。"""
    return " / ".join(p.reason for p in problems)


# ==================== 第一部分：判据本体（不需要数据库） ====================
class ValidatePosUnitTests(SimpleTestCase):
    """`validate_pos` 的纯函数测试。

    用 `SimpleTestCase` 而不是 `TestCase` 是刻意的：它在框架层就禁止访问数据库，
    一旦哪天有人在 `validate_pos` 里偷偷加一句查询，这里会直接报错而不是变慢。
    （规则 4 不传 `others` 时会查库 —— 所以本类的用例一律显式传 `others=[...]`。）
    """

    def test_合法机台没有任何问题(self):
        zone = fake_zone()
        m = fake_machine(space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(m, zone, others=[]), [])

    # ---------- 规则 1：缺归属 ----------
    def test_规则1_有X没区域_阻断(self):
        """构造数据证明能红：这条规则在现网数据上命中 0 条，不能靠跑现网证明。"""
        m = fake_machine(space_zone=None, space_zone_id=None)
        problems = validate_pos(m, None, others=[])
        self.assertEqual(fields_of(problems), ["space_zone"])
        self.assertEqual(problems[0].severity, BLOCKING)

    def test_规则1_既没坐标也没区域_不阻断(self):
        """新增机台的第一屏：还没布点、还没归属，是合法状态，不许误报。

        这条反例很重要：如果规则 1 写成"没区域就阻断"，
        新建一台机台连名字都填不完，人就学会"先随便选个区"——
        而错归属比没归属更难发现（图上会真的出现在错误的车间里）。
        """
        m = fake_machine(pos_x=None, pos_y=None, pos_w=None, pos_h=None,
                         space_zone=None, space_zone_id=None)
        self.assertEqual(validate_pos(m, None, others=[]), [])

    # ---------- 规则 2：半个坐标 ----------
    def test_规则2_只有X_阻断且归到缺的那个字段(self):
        """field 必须是**缺的那个**：红框要正好落在空格子上。"""
        zone = fake_zone()
        m = fake_machine(pos_y=None, space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("pos_y", BLOCKING)])

    def test_规则2_只有Y_阻断且归到X(self):
        zone = fake_zone()
        m = fake_machine(pos_x=None, pos_w=None, space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertIn(("pos_x", BLOCKING), [(p.field, p.severity) for p in problems])

    # ---------- 规则 5：负坐标 ----------
    def test_规则5_负X负Y都阻断且各归字段(self):
        zone = fake_zone()
        m = fake_machine(pos_x=-10, pos_y=-20, space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("pos_x", BLOCKING), ("pos_y", BLOCKING)])

    # ---------- 规则 6：区域尺寸 ----------
    def test_规则6_区域宽为0_阻断且不刷越界噪音(self):
        """区域宽 0 时 `x + w > 0` 恒真。

        如果越界判断没有先确认"区域尺寸正常"，这里会一次性冒出 1 条阻断 +
        2 条越界警告，真正的问题（区域尺寸坏了）被噪音淹掉。
        """
        zone = fake_zone(w=0)
        m = fake_machine(space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("space_zone", BLOCKING)])

    def test_规则6_区域深为负_阻断(self):
        zone = fake_zone(h=-1)
        m = fake_machine(space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("space_zone", BLOCKING)])

    # ---------- 规则 9：朝向 ----------
    def test_规则9_朝向不在四向里_阻断(self):
        zone = fake_zone()
        m = fake_machine(pos_rot=45, space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("pos_rot", BLOCKING)])

    def test_规则9_四个合法朝向都放过(self):
        """`0/90/180/270` 逐个测：只测 0 度和 45 度的话，
        实现里把 `90` 写漏（比如写成 `9O`）不会被发现。"""
        zone = fake_zone()
        for rot in ALLOWED_ROTATIONS:
            m = fake_machine(pos_rot=rot, space_zone=zone, space_zone_id=1)
            self.assertEqual(validate_pos(m, zone, others=[]), [],
                             f"朝向 {rot}° 是合法的，不该报问题")

    # ---------- 规则 3：越界（警告） ----------
    def test_规则3_越界只是警告不是阻断(self):
        zone = fake_zone(w=500)     # X 100 + 宽 800 = 900 > 500
        m = fake_machine(space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("pos_x", WARNING)])
        blocking, _ = split_by_severity(problems)
        self.assertEqual(blocking, [], "越界必须是警告 —— 阻断会逼现场填假坐标")

    def test_规则3_右边界正好贴着区域边_不警告(self):
        """`>` 与 `>=` 的区别：机台紧贴区域右边界是**正常布点**，
        写成 `>=` 会让每一间排满的车间天天报警，警告就没人看了。"""
        zone = fake_zone(w=900)     # 100 + 800 = 900，正好贴边
        m = fake_machine(space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(m, zone, others=[]), [])

    # ---------- 规则 4：重叠（警告，必须点名） ----------
    def test_规则4_重叠警告并点名冲突机台编码(self):
        zone = fake_zone()
        other = fake_machine(pk=2, code="M-OTHER", name="邻机",
                             pos_x=150, pos_y=250, space_zone=zone, space_zone_id=1)
        m = fake_machine(space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[other])
        overlaps = [p for p in problems if "重叠" in p.reason]
        self.assertEqual(len(overlaps), 1)
        self.assertEqual(overlaps[0].severity, WARNING)
        self.assertIn("M-OTHER", overlaps[0].reason,
                      "重叠警告必须点名冲突机台编码，否则人不知道该去挪哪一台")

    def test_规则4_贴边不算重叠(self):
        """共用一条边是常态（机台挨着摆），算重叠会一口气刷出几百条警告。"""
        zone = fake_zone()
        # 对方左边界 = 本台右边界(100+800=900)
        other = fake_machine(pk=2, code="M-02", pos_x=900, pos_y=200,
                             space_zone=zone, space_zone_id=1)
        m = fake_machine(space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(m, zone, others=[other]), [])

    def test_规则4_自己不算跟自己重叠(self):
        """`others` 里混进自己时也不许报重叠（查库路径靠 `exclude(pk=...)` 保证，
        这里把兜底行为钉死）。"""
        zone = fake_zone()
        m = fake_machine(pk=9, space_zone=zone, space_zone_id=1)
        twin = fake_machine(pk=9, space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(m, zone, others=[twin]), [],
                         "同一台机台自己跟自己不该算重叠（否则每台都报一条）")

    # ---------- 规则 7：占地为 0 / 空（警告） ----------
    def test_规则7_占地宽为0或空_警告且分别归字段(self):
        zone = fake_zone()
        m = fake_machine(pos_w=0, pos_h=None, space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("pos_w", WARNING), ("pos_h", WARNING)])

    def test_规则7_还没布点的机台不报占地为空(self):
        """新建机台没坐标也没占地 —— 那叫"还没量"，不叫"退化成一个点"。
        报它等于每建一台机就弹两条无意义的警告。"""
        m = fake_machine(pos_x=None, pos_y=None, pos_w=None, pos_h=None,
                         space_zone=None, space_zone_id=None)
        self.assertEqual(validate_pos(m, None, others=[]), [])

    # ---------- 规则 8：坐标改了但来源没改（警告） ----------
    def test_规则8_只改坐标不改来源_警告(self):
        zone = fake_zone()
        old = fake_machine(pos_src=PosSource.FIELD)
        new = fake_machine(pos_x=300, pos_src=PosSource.FIELD,
                           space_zone=zone, space_zone_id=1)
        problems = validate_pos(new, zone, old=old, others=[])
        self.assertEqual([(p.field, p.severity) for p in problems],
                         [("pos_src", WARNING)])
        self.assertIn("300", problems[0].reason, "警告里要写清改成了什么值")

    def test_规则8_同时改了来源_不警告(self):
        """人是**主动**改来源的，就不该再提醒他改来源。"""
        zone = fake_zone()
        old = fake_machine(pos_src=PosSource.FIELD)
        new = fake_machine(pos_x=300, pos_src=PosSource.GRID,
                           space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(new, zone, old=old, others=[]), [])

    def test_规则8_来源是grid或sim时改坐标不警告(self):
        """只有"图纸/实测"这两种权威来源才提醒；grid/sim 本来就是命令摆的，
        重排是常规操作，提醒它只会训练人无视警告。"""
        zone = fake_zone()
        for src in (PosSource.GRID, PosSource.SIM, PosSource.NONE):
            old = fake_machine(pos_src=src)
            new = fake_machine(pos_x=300, pos_src=src,
                               space_zone=zone, space_zone_id=1)
            self.assertEqual(validate_pos(new, zone, old=old, others=[]), [],
                             f"来源 {src} 改坐标不该报规则 8")

    def test_规则8_没改坐标不警告(self):
        zone = fake_zone()
        old = fake_machine(pos_src=PosSource.CAD)
        new = fake_machine(pos_src=PosSource.CAD, space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(new, zone, old=old, others=[]), [])

    def test_规则8_新增时没有旧值_不警告(self):
        """`old=None` = 新增。"改了坐标"这件事不存在。"""
        zone = fake_zone()
        new = fake_machine(pos_src=PosSource.FIELD, space_zone=zone, space_zone_id=1)
        self.assertEqual(validate_pos(new, zone, old=None, others=[]), [])

    # ---------- 输出契约 ----------
    def test_阻断排在警告前面(self):
        """两类混排时，操作员会以为"红框那格改完就没事了"，警告被吞掉。"""
        zone = fake_zone(w=500)
        m = fake_machine(pos_rot=45, space_zone=zone, space_zone_id=1)
        problems = validate_pos(m, zone, others=[])
        self.assertEqual([p.severity for p in problems], [BLOCKING, WARNING])

    def test_问题可以按三元组解包(self):
        """调用方（表单/命令/将来的接口）用 `for field, reason, sev in problems`
        也必须能跑；同时 `.field/.reason/.severity` 可读 —— 顺序记错了不会报错，
        只会把级别和原因对调，所以两种读法都要能用。"""
        zone = fake_zone()
        m = fake_machine(pos_rot=45, space_zone=zone, space_zone_id=1)
        for field, reason, severity in validate_pos(m, zone, others=[]):
            self.assertEqual((field, severity), ("pos_rot", BLOCKING))
            self.assertIsInstance(reason, str)

    def test_格式化成一行中文(self):
        zone = fake_zone()
        m = fake_machine(pos_rot=45, space_zone=zone, space_zone_id=1)
        text = format_problem(validate_pos(m, zone, others=[])[0])
        self.assertTrue(text.startswith("朝向："), text)
        self.assertNotIn("None", text)

    def test_空值显示成空字而不是None(self):
        self.assertEqual(show_value(None), "空")
        self.assertEqual(show_value(0), 0)

    # ---------- 与模型枚举的一致性 ----------
    def test_可信来源与模型枚举不许分叉(self):
        """`TRUSTED_SOURCES` 是 `PosSource.trusted()` 的字面量副本（为了不 import 模型）。

        两份字面量必然有一天会分叉 —— 而分叉不会报错，只会让"实测坐标被自动覆盖"。
        这条断言就是那根绳：谁改了 `trusted()`，这里立刻红。
        """
        model_trusted = {PosSource.CAD.value, PosSource.FIELD.value}
        self.assertEqual(set(TRUSTED_SOURCES), model_trusted,
                         "pos_validation.TRUSTED_SOURCES 与 PosSource.trusted() 不一致")


# ==================== 第二部分：后台表单/保存（需要数据库） ====================
class MachineAdminPosTests(TestCase):
    """从后台真实提交一遍表单 —— 判据是纯函数，但"拦住 / 仍然保存"只能端到端证明。

    只测 `validate_pos` 的返回值是不够的：它可能返回了阻断，
    而表单压根没调用它、或者调用了却把错误吞掉（`errors` 建了但没 raise）。
    那类错误在纯函数测试里**永远是绿的**。
    """

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(
            "pos_admin", password="x", email="a@b.c")
        cls.building = Building.objects.create(
            code="1#", name="一号楼", batch="T", width=20000, depth=20000,
            cx=0, cy=0, floor_count=1)
        cls.floor = cls.building.levels.create(level=0, name="1F")
        cls.zone = cls._make_zone("bag-1", w=5000, h=4000)

    @classmethod
    def _make_zone(cls, code, w, h, workshop="bag"):
        return SpaceZone.objects.create(
            code=code, name=code, kind="machine", workshop=workshop,
            ox=0, oy=0, w=w, h=h, floor=cls.floor, props={})

    def setUp(self):
        self.client.force_login(self.user)

    # ---------- 表单提交工具 ----------
    def _payload(self, machine, **over):
        """把一台机台的现有值摊成一份"整表提交"的 POST 数据，再用 `over` 覆盖。

        为什么要整表而不是只提交改动的格子：`ModelForm` 是**全量**校验的，
        少提交一个必填格会连带冒出一条"这个字段是必填的"，
        那条错误会把真正要看的坐标错误淹掉，测试就断言不到点子上。
        """
        data = {}
        for f in Machine._meta.fields:
            if f.primary_key or not f.editable:
                continue
            if f.is_relation:
                data[f.name] = getattr(machine, f.attname) or ""
                continue
            value = getattr(machine, f.name)
            data[f.name] = "" if value is None else value
        data.update(over)
        return data

    def _post_change(self, machine, **over):
        url = reverse("admin:mdm_machine_change", args=[machine.pk])
        return self.client.post(url, self._payload(machine, **over))

    def _form_errors(self, response):
        """`{字段名: [错误文本]}`。非字段错误的键是 `__all__`。

        先挡一下"没有表单"的情况：被拦住的请求会重新渲染 200（带表单上下文），
        而**保存成功**是 302、`response.context` 为 None。
        不挡的话这里会冒一个 `AttributeError: 'NoneType'`，
        看上去像测试写错了，其实是"本该拦住的数据存进去了"——
        错误信息必须说人话，否则下一个排障的人会先怀疑自己。
        """
        if response.context is None:
            self.fail(f"表单没有报错（响应 {response.status_code}，看起来直接保存成功了）—— "
                      f"这条本该被拦住的数据进库了")
        form = response.context["adminform"].form
        return {k: [str(m) for m in v] for k, v in form.errors.items()}

    def _all_messages(self, response):
        """本次 POST 产生的**全部**消息文本（含 Django admin 自己那条"成功修改了…"）。

        用 `get_messages(response.wsgi_request)` 而不是跟随后读模板：
        302 重定向会把消息渲染在下一页，跟随后存储已被标记"已读"，
        再取就只能是空列表 —— 而"空列表"会让"3 条警告都在"的断言假绿。
        """
        return [str(m) for m in get_messages(response.wsgi_request)]

    def _pos_messages(self, response):
        """只取**坐标校验**发出的那几条（按统一前缀 `坐标校验｜` 筛）。

        为什么要筛：Django admin 每次保存都会自己追加一条"成功修改了 机台…"。
        不筛的话 `len(msgs) == 1` 永远不成立，而把它改成 `>= 1` 又会变成
        "有没有警告都能过"——那这条断言就废了。
        """
        return [m for m in self._all_messages(response) if "坐标校验｜" in m]

    def _reload(self, machine):
        return Machine.objects.get(pk=machine.pk)

    def _new_machine(self, **over):
        base = dict(code="M-01", name="一号机", workshop="bag",
                    pos_x=100, pos_y=200, pos_w=800, pos_h=600, pos_rot=0,
                    pos_src=PosSource.GRID, space_zone=self.zone)
        base.update(over)
        return Machine.objects.create(**base)

    # ---------- 四条阻断：构造数据证明能红 ----------
    def test_阻断_缺归属_表单拒绝且库里没变(self):
        """现网数据里"有坐标但没归属"命中 0 条 —— 所以只能构造一台来证明拦得住。"""
        m = self._new_machine(space_zone=None)
        response = self._post_change(m, pos_x=300)
        self.assertEqual(response.status_code, 200,
                         "阻断必须是「回到表单」而不是 302 保存成功")
        errors = self._form_errors(response)
        self.assertIn("space_zone", errors, f"错误必须归到「所属区域」那一格，实际: {errors}")
        self.assertEqual(self._reload(m).pos_x, 100, "阻断时库里不许被改动")

    def test_阻断_半个坐标_表单拒绝且归到缺的字段(self):
        m = self._new_machine()
        response = self._post_change(m, pos_y="")
        errors = self._form_errors(response)
        self.assertIn("pos_y", errors, f"错误必须归到「平面Y」，实际: {errors}")
        self.assertEqual(self._reload(m).pos_y, 200)

    def test_阻断_负坐标_表单拒绝(self):
        m = self._new_machine()
        response = self._post_change(m, pos_x="-5")
        errors = self._form_errors(response)
        self.assertIn("pos_x", errors, f"错误必须归到「平面X」，实际: {errors}")
        self.assertEqual(self._reload(m).pos_x, 100)

    def test_阻断_区域尺寸异常_表单拒绝且归到区域(self):
        bad_zone = self._make_zone("bad-zone", w=0, h=4000)
        m = self._new_machine(space_zone=bad_zone)
        response = self._post_change(m)
        errors = self._form_errors(response)
        self.assertIn("space_zone", errors, f"错误必须归到「所属区域」，实际: {errors}")

    def test_阻断_朝向非法_表单拒绝(self):
        """45° 存不进去 —— 但**拦住它的不是本模块**，这一点必须写清楚。

        `Machine.pos_rot` 自己有 `choices=[0,90,180,270]`：Django 的表单字段
        在 A05 的判据之前就拒掉 45，而被拒之后 `cleaned_data` 里没有 `pos_rot`，
        `validate_pos` 拿到的是旧值（0）—— 规则 9 在**表单**这条路上不可达。
        它的可达路径是 A07 导入命令 / 将来的接口（那里拿到的是原始值），
        由 `ValidatePosUnitTests.test_规则9_*` 覆盖。

        所以这条测试断言的是"最终结果：非法朝向进不了库"，
        **不是**"本模块拦住了它"。写这句废话是为了防止下一个人看到绿灯
        就以为规则 9 的后台接线已经被测过了 —— 它没有。
        （反证：临时把规则 9 删掉，这条测试**依然绿**；见交付说明里的自证记录。）
        """
        m = self._new_machine()
        response = self._post_change(m, pos_rot=45)
        self.assertEqual(response.status_code, 200)
        errors = self._form_errors(response)
        self.assertIn("pos_rot", errors, f"错误必须归到「朝向」，实际: {errors}")
        self.assertEqual(self._reload(m).pos_rot, 0)

    # ---------- 五条警告：必须仍然保存 ----------
    def test_警告_越界_仍然保存且提示一条(self):
        m = self._new_machine(pos_w=4900)          # 100 + 4900 = 5000... 正好贴边
        response = self._post_change(m, pos_x=300, pos_w=4800)   # 300+4800 = 5100 > 5000
        self.assertEqual(response.status_code, 302, "越界必须是警告 —— 保存要成功")
        self.assertEqual(self._reload(m).pos_x, 300, "越界时新坐标必须真的写进库")
        msgs = self._pos_messages(response)
        self.assertEqual(len(msgs), 1, f"应只提示 1 条越界，实际: {msgs}")
        self.assertIn("越出区域", msgs[0])

    def test_警告_占地为0_仍然保存(self):
        m = self._new_machine()
        response = self._post_change(m, pos_w=0)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._reload(m).pos_w, 0)
        msgs = self._pos_messages(response)
        self.assertEqual(len(msgs), 1, f"应只提示 1 条占地退化，实际: {msgs}")
        self.assertIn("退化成一个点", msgs[0])

    def test_警告_同区重叠_仍然保存且点名冲突机台编码(self):
        m = self._new_machine(code="M-01", pos_x=100, pos_y=200)
        self._new_machine(code="M-OTHER", name="邻机", pos_x=300, pos_y=300)
        response = self._post_change(m, pos_x=250)          # 移到与 M-OTHER 重叠
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._reload(m).pos_x, 250)
        msgs = self._pos_messages(response)
        self.assertEqual(len(msgs), 1, f"应只提示 1 条重叠，实际: {msgs}")
        self.assertIn("M-OTHER", msgs[0],
                      "重叠提示必须点名冲突机台编码，否则人不知道该去挪哪一台")

    def test_警告_规则3和4同时命中_两条警告都要出现(self):
        """最容易被写错的一条：`messages.warning` 只发最后一条，或把列表拼成一句。

        两条必须都能读出来 —— "越界"和"重叠"是两件要去现场看两次的事，
        只显示其中一条，另一条等于没发生。
        """
        m = self._new_machine(code="M-01", pos_x=100, pos_y=200)
        self._new_machine(code="M-OTHER", name="邻机", pos_x=4600, pos_y=200)
        # 4600 + 800 = 5400 > 5000（越界），同时与 M-OTHER(4600..5400) 重叠
        response = self._post_change(m, pos_x=4700, pos_y=200)
        self.assertEqual(response.status_code, 302, "两条都是警告，保存必须成功")
        msgs = self._pos_messages(response)
        self.assertEqual(len(msgs), 2, f"两条警告必须都在，实际: {msgs}")
        joined = " | ".join(msgs)
        self.assertIn("越出区域", joined)
        self.assertIn("M-OTHER", joined)

    # ---------- 规则 8 两个方向 ----------
    def test_规则8_只改坐标_警告但来源不变且保存成功(self):
        m = self._new_machine(pos_src=PosSource.FIELD)
        response = self._post_change(m, pos_x=500)
        self.assertEqual(response.status_code, 302, "规则 8 只是警告，必须能保存")
        fresh = self._reload(m)
        self.assertEqual(fresh.pos_x, 500)
        self.assertEqual(fresh.pos_src, PosSource.FIELD,
                         "程序**不许**自动把「现场实测」降级 —— 那是替人做数据决策，"
                         "而且降级之后再也没有痕迹能证明它曾经是实测值")
        msgs = self._pos_messages(response)
        self.assertEqual(len(msgs), 1, f"应提示 1 条来源未更新，实际: {msgs}")
        self.assertIn("现场实测", msgs[0])

    def test_规则8_同时改来源_保存成功且不提示来源(self):
        m = self._new_machine(pos_src=PosSource.FIELD)
        response = self._post_change(m, pos_x=500, pos_src=PosSource.GRID)
        self.assertEqual(response.status_code, 302)
        fresh = self._reload(m)
        self.assertEqual(fresh.pos_x, 500)
        self.assertEqual(fresh.pos_src, PosSource.GRID)
        self.assertEqual(self._pos_messages(response), [],
                         "人已经自己更新了来源，不该再提醒他更新来源")

    # ---------- 留痕 ----------
    def test_坐标变更写日志_带旧值与操作人(self):
        m = self._new_machine(pos_src=PosSource.GRID)
        with self.assertLogs("dashboard.admin", level="INFO") as logs:
            self._post_change(m, pos_x=640, pos_src=PosSource.CAD)
        joined = "\n".join(logs.output)
        self.assertIn("机台坐标变更", joined)
        self.assertIn("M-01", joined)
        self.assertIn("100 → 640", joined, f"日志必须带旧值→新值，实际: {joined}")
        self.assertIn("pos_admin", joined, "日志必须带操作人 —— 它是事后唯一能追到人的信息")

    # ---------- 不许误报 ----------
    def test_新建机台且没有任何坐标_能保存(self):
        """新增第一屏（还没布点）必须能过：否则人会学会"先随便填一个坐标"，
        而假坐标比空坐标难发现得多。"""
        url = reverse("admin:mdm_machine_add")
        data = {
            "code": "M-NEW", "name": "新机台", "workshop": "bag",
            "machine_type": "", "status": "standby", "rated_speed": "0",
            "utilization_rate": "0", "bought_at": "", "remark": "",
            "pos_x": "", "pos_y": "", "pos_w": "", "pos_h": "",
            "pos_rot": "0", "pos_src": PosSource.NONE, "space_zone": "",
            "_save": "保存",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302,
                         f"新建无坐标机台必须能保存，表单错误: "
                         f"{self._form_errors(response) if response.status_code == 200 else ''}")
        self.assertTrue(Machine.objects.filter(code="M-NEW").exists())
        self.assertEqual(self._pos_messages(response), [], "空坐标不该产生任何警告")

    # ---------- 交叉约束：PosSource 收紧（另一路在做） ----------
    def test_pos_src_choices_只剩五个可落库值(self):
        """A06 的枚举收紧由另一路同事做。

        两边先后落地都不该互相红：
          · 他还没落地 → 本测试 skip 并说明"待另一路收紧"，我这边的绿灯不作数；
          · 他落地了 → 本测试变成真断言（`estimated` 只要还出现在下拉里就红）。
        "先 skip 后变真" 比 "现在直接断言、两边都红" 好：红绿灯不表达"谁还没做完"。
        """
        field = Machine._meta.get_field("pos_src")
        values = [str(v) for v, _ in field.choices]
        # 用字面量 `"estimated"` 而不是 `PosSource.ESTIMATED`：另一路同事可能
        # 把这个枚举成员直接**删掉**（不只是从 choices 里拿掉），
        # 那时 `PosSource.ESTIMATED` 会 AttributeError，把"待收紧"误报成"我的功能坏了"。
        if "estimated" in values:
            self.skipTest("pos_src 的 choices 里仍有 estimated —— 待另一路收紧（A06）")
        self.assertEqual(set(values),
                         {"none", "grid", "sim", "cad", "field"})


# ==================== 第三部分：判据与数据库的一致性 ====================
class ZoneOverlapQueryTests(TestCase):
    """规则 4 不传 `others` 时走**查库**那条路 —— 这条路径上最容易犯的错是
    "忘了排除自己"，结果每台机台都跟自己重叠、天天报警。"""

    @classmethod
    def setUpTestData(cls):
        cls.b = Building.objects.create(code="2#", name="二号楼", batch="T",
                                        width=20000, depth=20000, cx=0, cy=0,
                                        floor_count=1)
        cls.f = cls.b.levels.create(level=0, name="1F")
        cls.zone = SpaceZone.objects.create(
            code="bag-9", name="袋车间", kind="machine", workshop="bag",
            ox=0, oy=0, w=5000, h=4000, floor=cls.f, props={})

    def test_查库时不把自己算成重叠(self):
        m = Machine.objects.create(code="Q-1", name="机一", workshop="bag",
                                   pos_x=100, pos_y=100, pos_w=500, pos_h=500,
                                   space_zone=self.zone)
        # others 不传 → 走查库分支
        self.assertEqual(validate_pos(m, self.zone), [],
                         "查库分支必须 exclude 自己，否则每台机台都会报一条'跟自己重叠'")

    def test_查库时能发现同区另一台(self):
        Machine.objects.create(code="Q-1", name="机一", workshop="bag",
                               pos_x=100, pos_y=100, pos_w=500, pos_h=500,
                               space_zone=self.zone)
        other = Machine.objects.create(code="Q-2", name="机二", workshop="bag",
                                       pos_x=200, pos_y=200, pos_w=500, pos_h=500,
                                       space_zone=self.zone)
        problems = validate_pos(other, self.zone)
        self.assertTrue(any("Q-1" in p.reason for p in problems),
                        f"必须点名冲突机台 Q-1，实际: {reasons_of(problems)}")

    def test_别区的机台不参与重叠判定(self):
        """别的区域坐标各自有原点，跨区比较毫无意义（还会互相误报）。"""
        other_zone = SpaceZone.objects.create(
            code="bag-10", name="另一间", kind="machine", workshop="bag",
            ox=0, oy=0, w=5000, h=4000, floor=self.f, props={})
        Machine.objects.create(code="Q-1", name="机一", workshop="bag",
                               pos_x=100, pos_y=100, pos_w=500, pos_h=500,
                               space_zone=other_zone)
        m = Machine.objects.create(code="Q-2", name="机二", workshop="bag",
                                   pos_x=100, pos_y=100, pos_w=500, pos_h=500,
                                   space_zone=self.zone)
        self.assertEqual(validate_pos(m, self.zone), [],
                         "跨区域的坐标没有可比性，不许报重叠")
