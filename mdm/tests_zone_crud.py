"""区域增删改 + 设备分配（`mdm/zone_views.py`）的接口测试。

判据（与实现里的注释一一对应）：
- **能看见 ≠ 能改**：`scoped()` 让全厂共用区（`workshop=''`）对所有人可见，
  但只有超管能改它 —— 改一刀影响所有大屏。
- **阻断 vs 警告**：编码重复/宽深<=0 → 400；同层相交 → 只警告、仍然保存。
- **有一台设备就不许删区**（409），且**设备归属一个字都不许动**。
- **跨车间搬设备**必须被拦住（借分配接口偷别的车间的设备是一条真实越权路径）。

每条测试都断言"状态码 + 库里实际状态"，因为只看状态码抓不到
"返回 400 但已经写了一半"这类事故。
"""

from django.test import TestCase

from common.tests import make_user
from mdm.models import Building, FloorLevel, Machine, SpaceZone


class ZoneTestBase(TestCase):
    def setUp(self):
        self.building = Building.objects.create(code="QA-B1", name="QA 一号楼")
        self.floor = FloorLevel.objects.create(building=self.building, level=1, name="1F")
        self.floor2 = FloorLevel.objects.create(building=self.building, level=2, name="2F")
        self.su = make_user("qa_zone_su", superuser=True)
        self.bag_user = make_user("qa_zone_bag", workshops=("bag",))
        self.cang_user = make_user("qa_zone_cang", workshops=("cang",))
        self.guest = make_user("qa_zone_guest")
        # 只读角色但**有车间范围**：这样能过 scoped，正好验到只读守卫那一道
        self.readonly = make_user("qa_zone_ro", role="只读访客", workshops=("bag",))
        self.zone = SpaceZone.objects.create(
            floor=self.floor, code="QA-Z1", name="QA 区一",
            workshop="bag", ox=0, oy=0, w=10000, h=10000)

    def as_user(self, user):
        self.client.force_login(user)


class ZoneCreateTests(ZoneTestBase):
    URL = "/api/v1/mdm/zones/"

    def test_create_zone_persists(self):
        self.as_user(self.su)
        r = self.client.post(self.URL, {
            "code": "QA-Z2", "name": "QA 区二", "floor": self.floor.pk,
            "kind": "machine", "w": 5000, "h": 4000, "ox": 20000, "oy": 0,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        z = SpaceZone.objects.get(code="QA-Z2")
        self.assertEqual((z.w, z.h, z.ox, z.oy), (5000, 4000, 20000, 0))
        self.assertEqual(z.floor_id, self.floor.pk)

    def test_duplicate_code_is_rejected_and_nothing_written(self):
        self.as_user(self.su)
        before = SpaceZone.objects.count()
        # 大小写不同也算重复：编码是外部引用的锚点，不能有"看起来一样"的两个
        r = self.client.post(self.URL, {
            "code": "qa-z1", "name": "撞码的区", "floor": self.floor.pk,
            "w": 1000, "h": 1000,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("已被占用", r.json()["detail"])
        self.assertEqual(SpaceZone.objects.count(), before)

    def test_non_positive_size_is_rejected(self):
        self.as_user(self.su)
        r = self.client.post(self.URL, {
            "code": "QA-Z3", "name": "零宽区", "floor": self.floor.pk,
            "w": 0, "h": 1000,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertFalse(SpaceZone.objects.filter(code="QA-Z3").exists())

    def test_overlap_only_warns_and_still_saves(self):
        """同层相交是**警告**不是错误：现场有历史数据画得压了一点，
        拦下来等于让人先去改一个他看不出来的坐标。"""
        self.as_user(self.su)
        r = self.client.post(self.URL, {
            "code": "QA-Z4", "name": "压住区一", "floor": self.floor.pk,
            "w": 5000, "h": 5000, "ox": 1000, "oy": 1000,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.json().get("warnings"), "相交必须带 warnings 回来")
        self.assertTrue(SpaceZone.objects.filter(code="QA-Z4").exists())


class ZoneDetailTests(ZoneTestBase):
    def url(self, pk=None):
        return f"/api/v1/mdm/zones/{pk or self.zone.pk}/"

    def test_patch_updates_size_but_not_code(self):
        self.as_user(self.su)
        r = self.client.patch(self.url(), {
            "name": "改名了", "w": 12345, "code": "HACKED",
        }, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.zone.refresh_from_db()
        self.assertEqual(self.zone.name, "改名了")
        self.assertEqual(self.zone.w, 12345)
        self.assertEqual(self.zone.code, "QA-Z1", "code 是外部引用锚点，不许经 PATCH 改")

    def test_delete_with_machines_is_rejected_and_ownership_intact(self):
        m = Machine.objects.create(code="QA-ZM-1", name="区里的机台",
                                   workshop="bag", space_zone=self.zone)
        self.as_user(self.su)
        r = self.client.delete(self.url())
        self.assertEqual(r.status_code, 409, r.content)
        self.assertIn("设备", r.json()["detail"])
        self.assertTrue(SpaceZone.objects.filter(pk=self.zone.pk).exists())
        m.refresh_from_db()
        self.assertEqual(m.space_zone_id, self.zone.pk, "被拒的删除不许动设备归属")

    def test_delete_empty_zone(self):
        self.as_user(self.su)
        r = self.client.delete(self.url())
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(SpaceZone.objects.filter(pk=self.zone.pk).exists())

    def test_other_workshop_zone_cannot_be_patched(self):
        """cang 车间的账号看不到、也改不了 bag 的区。"""
        self.as_user(self.cang_user)
        r = self.client.patch(self.url(), {"name": "偷改"}, content_type="application/json")
        self.assertIn(r.status_code, (403, 404), r.content)
        self.zone.refresh_from_db()
        self.assertEqual(self.zone.name, "QA 区一")

    def test_readonly_role_cannot_write(self):
        """只读角色（**有**车间范围）→ 403，且库不变。"""
        self.as_user(self.readonly)
        r = self.client.patch(self.url(), {"name": "访客乱改"}, content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content)
        self.zone.refresh_from_db()
        self.assertEqual(self.zone.name, "QA 区一")

    def test_no_workshop_scope_sees_nothing(self):
        """没有车间范围的账号连"区存在"都不该知道 → 404（不泄露存在性）。"""
        self.as_user(self.guest)
        r = self.client.patch(self.url(), {"name": "乱改"}, content_type="application/json")
        self.assertEqual(r.status_code, 404, r.content)


class ZoneWorkshopScopeTests(ZoneTestBase):
    """车间归属的两道门：**新建时校验 + 改归属时也要校验**。

    这一组是回归测试，两个被修的缺陷都只在特定账号组合下触发，
    靠人肉点测试点不出来：

    1. `visible_workshops()` 返回 `None`（= 不限车间）时被直接丢进 `set()`
       → `TypeError` → **500**。触发条件：**非超管 + 角色声明 `workshops: None`**
       （「系统管理员」正是），去建一个带 `workshop` 的区。超管早在 `_can_edit`
       就放行了、车间主任拿到的是集合，所以这条路径平时测不到。
    2. `PATCH` 完全不校验 `workshop` 范围 → 车间主任可以先在自己车间建区、
       再改成别的车间（绕过新建时那道校验）。改动**不报错**，对方只会某天
       发现自己的空间树多一个区少一个区。
    """

    def url(self, pk=None):
        return f"/api/v1/mdm/zones/{pk or self.zone.pk}/"

    def patched(self):
        self.zone.refresh_from_db()
        return self.zone.workshop

    def test_scope_all_user_can_create_zone_with_workshop(self):
        """非超管但「不限车间」的账号（系统管理员）建带车间的区 → 201，不是 500。"""
        admin = make_user("qa_zone_scopeall", role="系统管理员")
        self.as_user(admin)
        r = self.client.post("/api/v1/mdm/zones/", {
            "code": "QA-ZS1", "name": "系统管理员建的区", "floor": self.floor.pk,
            "workshop": "print", "w": 1000, "h": 1000,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        z = SpaceZone.objects.get(code="QA-ZS1")
        # 断言"值真的写进去了"，不是只看状态码 —— 500 修成 200 但字段被静默丢掉的
        # 情况同样会让人以为好了
        self.assertEqual(z.workshop, "print")

    def test_scope_all_user_can_patch_workshop(self):
        """同上账号，把区的车间改掉 → 200（它本就有全厂权限）。"""
        admin = make_user("qa_zone_scopeall2", role="系统管理员")
        self.as_user(admin)
        r = self.client.patch(self.url(), {"workshop": "print"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.patched(), "print")

    def test_foreman_cannot_create_zone_in_other_workshop(self):
        """bag 车间主任建 print 的区 → 403，且一行都没写进去。"""
        before = SpaceZone.objects.count()
        self.as_user(self.bag_user)
        r = self.client.post("/api/v1/mdm/zones/", {
            "code": "QA-ZS2", "name": "越界的区", "floor": self.floor.pk,
            "workshop": "print", "w": 1000, "h": 1000,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(SpaceZone.objects.count(), before)

    def test_foreman_cannot_move_zone_to_other_workshop(self):
        """**先建后改**这条后门：bag 主任把本车间的区 PATCH 到 print → 403，库不变。"""
        self.as_user(self.bag_user)
        r = self.client.patch(self.url(), {"workshop": "print"}, content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content)
        # 关键断言：不只是被拒，库里那一位必须一动没动
        self.assertEqual(self.patched(), "bag")

    def test_foreman_can_keep_own_workshop(self):
        """反面对照：改回自己的车间不能被误拦（别把闸焊死）。"""
        self.as_user(self.bag_user)
        r = self.client.patch(
            self.url(), {"workshop": "bag", "name": "改名顺带带原车间"},
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.patched(), "bag")
        self.zone.refresh_from_db()
        self.assertEqual(self.zone.name, "改名顺带带原车间")

    def test_foreman_cannot_clear_workshop_to_shared(self):
        """把区改成「全厂共用」（`workshop=''`）是**管理员专属**，车间主任 403。

        判据链：共用区对所有车间可见 → 建一个就改了所有人的树；且 `_can_edit`
        规定共用区只有超管能改 → 车间主任造出来后自己改不回去。所以必须拦，
        否则是一次**不可逆**的误操作，且界面不会提示。
        """
        self.as_user(self.bag_user)
        r = self.client.patch(self.url(), {"workshop": ""}, content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(self.patched(), "bag")   # 库里仍是原车间，没被清空

    def test_superuser_can_clear_workshop_to_shared(self):
        """反面对照：超管清空车间 → 200（它本来就是最外层的权限）。"""
        self.as_user(self.su)
        r = self.client.patch(self.url(), {"workshop": ""}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.patched(), "")


    def test_scope_all_non_superuser_can_create_shared_zone(self):
        """「生产主管」这类 scope=all 的**非超管**能建共用区（201）—— 把真实口径钉住。

        这条不是在说"应该允许"，是在说"现在就是这样，别在下次重构时无意改掉"。
        它与 `_can_edit` 同源：`visible_workshops() is None` 的账号能改任何区，
        所以也就能建共用区。`dashboard/roles.py` 里声明 `workshops: None` 的角色
        有 7 个（系统管理员 / 生产主管 / 计划员 / 销售员 / 仓管员 / 设备维护 /
        只读访客），全部命中这条路径。

        真要收紧成"只有 is_superuser"必须**两处一起改**（`_can_edit` 与这里），
        否则会出现"能改已有的共用区、却建不了新的"这种同一件事两扇门。
        那是产品口径变更，不是权限 bug 的顺手修。
        """
        sup = make_user("qa_zone_prodsup", role="生产主管")
        self.as_user(sup)
        r = self.client.post("/api/v1/mdm/zones/", {
            "code": "QA-ZS3", "name": "生产主管建的共用区", "floor": self.floor.pk,
            "w": 1000, "h": 1000,      # 故意不传 workshop
        }, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(SpaceZone.objects.get(code="QA-ZS3").workshop, "")

    def test_whole_object_patch_with_own_workshop_is_not_blocked(self):
        """整对象提交（带上自己的 workshop 原值）**不会**被误拦 —— 前端不必为避 403 改 diff。

        这条是回归钉：`fv-cfg-right` 实测过"生产主管整对象 PATCH → 200"，
        与一个想当然的判断相反（原以为会 403）。原因在 `_check_workshop`：
        有车间范围的账号能编辑的区，其 `workshop` 必然在自己集合里，重发原值也过；
        而共用区（`workshop=''`）在 `_get_zone` 就被 `_can_edit` 挡了，走不到这里。

        为什么值得钉：前端改成 diff 提交是**语义更好**（只写改过的字段、
        warnings 噪声更少），但若有人以为"整对象提交会 403"而据此加防御代码，
        那段代码永远不会被触发，还会掩盖真正的 403 原因。
        """
        self.as_user(self.bag_user)
        r = self.client.patch(self.url(), {
            "name": "整对象改名", "kind": "machine", "workshop": "bag",
            "ox": 0, "oy": 0, "w": 10000, "h": 10000,
        }, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.zone.refresh_from_db()
        self.assertEqual(self.zone.name, "整对象改名")
        self.assertEqual(self.zone.workshop, "bag")


    def test_shared_zone_create_edit_delete_is_one_gate(self):
        """谁能造就能维护：scope=all 非超管建共用区 → 改 → 删，三步全通。

        ## 为什么这条必须存在（缺口由 `be-site-ids` 独立验证后提出）

        `_check_workshop`（管"能不能建/改车间归属"）与 `_can_edit`（管"能不能改
        这个区"）必须**同源** —— 都是 `visible_workshops() is None`。只收紧其中一处
        就会出现"能改任何区，却不许建共用区"（或反过来"造得出、改不动"）。
        两种都不报错，只表现为某个按钮 403、另一个还能点。

        现有 22 条里只钉了"建带车间的区 201"和"PATCH 改车间 200/403"，
        **没有钉共用区这条链**：若有人把 `_check_workshop` 单独收紧成
        `is_superuser`，那 22 条会全绿而行为已经分叉。这条补的就是那个缺口。

        三步必须一起断言，缺一步就漏一种分叉：
          · 只钉"建" → 漏掉"造得出、改不动"
          · 只钉"改" → 漏掉"建不了"（前提不成立时改什么都是空对空）
        """
        u = make_user("qa_zone_shared", role="生产主管")   # workshops: None，非超管
        self.as_user(u)

        r = self.client.post("/api/v1/mdm/zones/", {
            "code": "QA-ZS-SHARED", "name": "共用区", "floor": self.floor.pk,
            "kind": "storage", "w": 1000, "h": 1000,      # 不传 workshop = 共用区
        }, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        z = SpaceZone.objects.get(code="QA-ZS-SHARED")
        self.assertEqual(z.workshop, "")      # 断言值真落库，不只看状态码

        r = self.client.patch(f"/api/v1/mdm/zones/{z.pk}/", {"name": "共用区（改）"},
                              content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        z.refresh_from_db()
        self.assertEqual(z.name, "共用区（改）")

        r = self.client.delete(f"/api/v1/mdm/zones/{z.pk}/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(SpaceZone.objects.filter(pk=z.pk).exists())


class ZoneAssignTests(ZoneTestBase):
    def url(self, pk=None):
        return f"/api/v1/mdm/zones/{pk or self.zone.pk}/machines/"

    def test_assign_moves_machine(self):
        m = Machine.objects.create(code="QA-ZM-2", name="待分配机台", workshop="bag")
        self.as_user(self.su)
        r = self.client.post(self.url(), {"machine_ids": [m.pk]},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["data"]["moved"], 1)
        m.refresh_from_db()
        self.assertEqual(m.space_zone_id, self.zone.pk)

    def test_nonexistent_and_cross_workshop_are_skipped(self):
        """操作者是 **bag 车间的人**：超管没有车间边界，用它验这条验不到东西。"""
        other = Machine.objects.create(code="QA-ZM-3", name="柔印机台", workshop="flexo")
        self.as_user(self.bag_user)
        r = self.client.post(self.url(), {"machine_ids": [999999, other.pk]},
                             content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()["data"]
        self.assertEqual(body["moved"], 0)
        self.assertEqual(len(body["skipped"]), 2)
        other.refresh_from_db()
        self.assertIsNone(other.space_zone_id, "跳过的设备绝不能被改归属")

    def test_remove_machine_clears_zone_only(self):
        m = Machine.objects.create(code="QA-ZM-4", name="要移出的机台",
                                   workshop="bag", space_zone=self.zone)
        self.as_user(self.su)
        r = self.client.delete(
            f"/api/v1/mdm/zones/{self.zone.pk}/machines/{m.pk}/")
        self.assertEqual(r.status_code, 200, r.content)
        m.refresh_from_db()
        self.assertIsNone(m.space_zone_id)
        self.assertTrue(Machine.objects.filter(pk=m.pk).exists(), "只清归属，不删设备")
