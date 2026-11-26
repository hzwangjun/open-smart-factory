"""列表列顺序（服务端存储，跟着账号走）的回归测试。

用户原话："顺序是个人操作系统，应该存在服务端，跟着账号走。"
这个需求里有四条**写错了也不报错**的地方，各有对应用例钉住：

  ① 没存过 → 必须 200 + `col_order: []`，**不是 404**
     （404 会让浏览器控制台一片红，前端 catch 分支被当成异常路径，
       而它实际只是"用代码默认顺序"这一件正常事）
  ② 同一页面保存第二次 → **更新**而不是新增
     （新增会变成两行，谁生效取决于排序 = "我改的顺序随机生效"，几乎无法排查）
  ③ 两个人各存各的 → 互不影响
     （只读自己那一行；一旦串了，用户会看到别人的列顺序，属于数据泄露）
  ④ PUT 空数组 → **删行**，而不是存一个空数组
     （空数组与"没存过"语义相同，留着只是攒垃圾行）

另外三条"输入校验"用例：缺 view / 非法 view / 未登录。

## 列宽（2026-10-19 追加）

用户后来又提了一句"列宽也跟账号走"，于是 `col_width` 也进了这张表。
列宽这一组用例（`TableWidthPrefTests`）的重心是 **PUT 的部分更新语义**：
前端拖顺序时只发 col_order、调宽度时只发 col_width，
接口绝不能把"没提的字段"当成"清空"—— 那是返回 200 的静默数据丢失。
"""

from django.contrib.auth.models import User
from django.test import TestCase

from common.models import UserTablePref
from common.tests import make_user

URL = "/api/v1/common/table-pref/"

# 用一个真实存在的页面 key（dashboard/roles.py 的 MENUS 里有它）。
# 不硬编码成 "test_view" 那种假 key，是因为这类假 key 会让测试
# 在"view 校验规则变化"时依然通过，测不到真实链路。
VIEW = "workorders"
COLS = ["wo_no", "product", "plan_qty", "status"]


class TablePrefApiTests(TestCase):
    def setUp(self):
        # 用 make_user 而不是裸 User.objects.create_user：它顺带把角色组建好。
        # 这里角色不是必需的（任何登录用户都能改自己的），但保持与其他
        # common 测试一致的造数方式，避免"某天加了角色限制"时测试假通过。
        self.alice = make_user("qa_pref_alice", role="生产主管")
        self.bob = make_user("qa_pref_bob", role="车间主任")
        self.client.force_login(self.alice)

    # ---------- 小工具 ----------
    def _get(self, view=VIEW, status=200):
        url = URL if view is None else f"{URL}?view={view}"
        r = self.client.get(url)
        self.assertEqual(r.status_code, status, r.content[:300])
        return r.json()

    def _put(self, **body):
        return self.client.put(URL, body, content_type="application/json")

    # ==================== ① 没存过 ====================
    def test_get_without_saved_pref_returns_200_and_empty_list(self):
        """没存过不是错误：返回 200 + 空数组，前端据此用代码里的默认顺序。

        特意断言 **不是 404** —— 这是本接口最容易被"顺手改成 404"的地方。
        """
        body = self._get()
        self.assertEqual(body["view"], VIEW)
        self.assertEqual(body["col_order"], [])
        # 库里也确实没有行：GET 必须是无副作用的
        self.assertFalse(UserTablePref.objects.filter(view=VIEW).exists())

    # ==================== ② PUT 后能读回 ====================
    def test_put_then_get_returns_same_order(self):
        r = self._put(view=VIEW, col_order=COLS)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["col_order"], COLS,
                         "PUT 应返回写入后的最终状态，前端可直接用来覆盖本地缓存")
        self.assertEqual(self._get()["col_order"], COLS, "顺序必须逐位一致")

    # ==================== ③ 第二次 PUT 是更新 ====================
    def test_second_put_updates_instead_of_inserting(self):
        """同一页面保存两次，表里只能有 1 行。

        两行的症状：谁生效取决于默认排序，表现为"我拖的顺序时好时坏"。
        """
        self._put(view=VIEW, col_order=COLS)
        new_order = ["status", "wo_no", "product", "plan_qty"]
        r = self._put(view=VIEW, col_order=new_order)
        self.assertEqual(r.status_code, 200, r.content[:300])

        rows = UserTablePref.objects.filter(user=self.alice, view=VIEW)
        self.assertEqual(rows.count(), 1,
                         "同一用户同一页面出现多行 —— 顺序会随机生效")
        self.assertEqual(rows.first().col_order, new_order)
        self.assertEqual(self._get()["col_order"], new_order)

    def test_different_views_are_independent(self):
        """同一用户的 A 页面和 B 页面互不覆盖（一页一行的粒度就是为了这个）。"""
        self._put(view=VIEW, col_order=COLS)
        self._put(view="products", col_order=["code", "name"])
        self.assertEqual(self._get()["col_order"], COLS)
        self.assertEqual(self._get("products")["col_order"], ["code", "name"])

    # ==================== ④ 用户之间隔离 ====================
    def test_two_users_do_not_affect_each_other(self):
        """A 的 PUT 不能改变 B 的 GET —— 个人偏好必须按账号隔离。"""
        mine = ["wo_no", "product"]
        theirs = ["product", "wo_no"]

        self._put(view=VIEW, col_order=mine)
        self.client.force_login(self.bob)
        self._put(view=VIEW, col_order=theirs)
        self.assertEqual(self._get()["col_order"], theirs, "B 读到的应是自己的")

        self.client.force_login(self.alice)
        self.assertEqual(self._get()["col_order"], mine,
                         "B 的保存把 A 的顺序改掉了（越权写入）")
        self.assertEqual(UserTablePref.objects.count(), 2)

    def test_put_cannot_target_another_user(self):
        """请求体里塞 user/user_id 也没用：写死的 user=request.user 不读它。"""
        r = self._put(view=VIEW, col_order=COLS, user=self.bob.id,
                      user_id=self.bob.id)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(
            list(UserTablePref.objects.values_list("user__username", flat=True)),
            ["qa_pref_alice"],
            "请求体里的 user 被采信了 —— 这是水平越权")

    # ==================== ⑤ 去重 ====================
    def test_duplicate_props_are_deduplicated(self):
        """重复 prop 会让表格渲染重复列，所以入库前去重（保留首次出现的位置）。"""
        r = self._put(view=VIEW, col_order=["wo_no", "product", "wo_no"])
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["col_order"], ["wo_no", "product"])
        self.assertEqual(self._get()["col_order"], ["wo_no", "product"])
        self.assertEqual(UserTablePref.objects.get().col_order,
                         ["wo_no", "product"])

    # ==================== ⑥ 空数组 = 删行 ====================
    def test_empty_col_order_deletes_the_row(self):
        """空数组与"没存过"语义相同 → 删行，不存空数组。"""
        self._put(view=VIEW, col_order=COLS)
        self.assertTrue(UserTablePref.objects.filter(view=VIEW).exists())

        r = self._put(view=VIEW, col_order=[])
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(r.json()["col_order"], [])
        self.assertFalse(UserTablePref.objects.filter(view=VIEW).exists(),
                         "空数组被存成了空行，表里会攒一堆无意义的记录")
        self.assertEqual(self._get()["col_order"], [])

    # ==================== ⑦ 缺 view ====================
    def test_get_without_view_is_400(self):
        body = self._get(view=None, status=400)
        self.assertEqual(body["detail"], "view 必填")

    def test_get_with_blank_view_is_400(self):
        body = self._get(view="%20", status=400)
        self.assertEqual(body["detail"], "view 必填")

    def test_put_without_view_is_400(self):
        r = self._put(col_order=COLS)
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertEqual(r.json()["detail"], "view 必填")
        self.assertFalse(UserTablePref.objects.exists())

    # ==================== ⑧ 非法 view ====================
    def test_illegal_view_is_rejected(self):
        """空格 / 斜杠 / 中文等字符进库后，前端 PAGES[view] 查不到 → 静默失效。"""
        for bad in ("work orders", "products/1", "工单", "wo.json", "a" * 33):
            with self.subTest(view=bad):
                r = self._put(view=bad, col_order=COLS)
                self.assertEqual(r.status_code, 400, r.content[:300])
                self.assertIn("view", r.json()["detail"])
        self.assertFalse(UserTablePref.objects.exists(),
                         "非法 view 被写进库了")

    def test_illegal_view_rejected_on_get_too(self):
        body = self._get(view="work%20orders", status=400)
        self.assertIn("非法字符", body["detail"])

    def test_view_length_boundary(self):
        """32 字符刚好合法，33 不合法（与模型 max_length 保持一致）。"""
        ok = "v" * 32
        self.assertEqual(self._put(view=ok, col_order=COLS).status_code, 200)
        self.assertEqual(self._put(view="v" * 33, col_order=COLS).status_code, 400)

    # ==================== ⑨ col_order 形状 ====================
    def test_col_order_must_be_a_list(self):
        """传字符串 "abc" 时 Python 会按字符遍历 —— 那会得到 ['a','b','c']，
        库里"有值"且不报错，是最坏的一种假成功。"""
        for bad in ("abc", {"a": 1}, 123, None):
            with self.subTest(col_order=bad):
                r = self._put(view=VIEW, col_order=bad)
                self.assertEqual(r.status_code, 400, r.content[:400])
                self.assertIn("col_order", r.json()["detail"])
        self.assertFalse(UserTablePref.objects.exists())

    def test_col_order_items_must_be_non_empty_strings(self):
        for bad in ([1, 2], ["a", None], ["a", ""], ["a", "   "], ["x" * 65]):
            with self.subTest(col_order=bad):
                r = self._put(view=VIEW, col_order=bad)
                self.assertEqual(r.status_code, 400, r.content[:400])
                self.assertIn("col_order", r.json()["detail"])

    def test_prop_length_boundary(self):
        """单个 prop：64 字符合法，65 不合法。"""
        self.assertEqual(
            self._put(view=VIEW, col_order=["p" * 64]).status_code, 200)
        self.assertEqual(
            self._put(view=VIEW, col_order=["p" * 65]).status_code, 400)

    # ==================== ⑩ 未登录 ====================
    def test_anonymous_is_rejected(self):
        self.client.logout()
        # SessionAuthentication 下 DRF 可能回 401 也可能回 403，两者都表示"没进去"；
        # 关键是**不能是 200**，否则匿名用户可以读写别人的偏好。
        self.assertIn(self.client.get(f"{URL}?view={VIEW}").status_code, (401, 403))
        r = self.client.put(URL, {"view": VIEW, "col_order": COLS},
                            content_type="application/json")
        self.assertIn(r.status_code, (401, 403))
        self.assertFalse(UserTablePref.objects.exists())

    def test_readonly_role_may_save_own_preference(self):
        """「只读访客」也能保存自己的列顺序 —— **刻意不加** DenyReadonlyRoleWrites。

        理由：只读角色被禁的是"改业务数据"（报工、库存、工单）。
        列顺序是他自己界面上的东西，不影响任何业务记录，
        禁止他保存只会让他每次都重新拖一遍，属于"为了整齐而制造不便"。
        这条用例的作用是**把这个决定钉住**：以后有人顺手给它加上
        DenyReadonlyRoleWrites，测试会立刻红，并在这里看到为什么不该加。
        """
        from django.contrib.auth.models import Group

        from dashboard.roles import sync_roles

        sync_roles()
        guest = make_user("qa_pref_guest")
        guest.groups.add(Group.objects.get(name="只读访客"))
        self.client.force_login(guest)

        r = self._put(view=VIEW, col_order=COLS)
        self.assertEqual(r.status_code, 200, r.content[:300])
        self.assertEqual(self._get()["col_order"], COLS)

    # ==================== 附带：模型层的唯一约束 ====================
    def test_unique_constraint_is_the_last_line_of_defence(self):
        """应用层判重挡不住并发，唯一约束才是兜底。

        这里直接绕过接口往库里写第二行，验证数据库自己会拒绝 ——
        这条用例保证"以后有人删掉 unique_together"时立刻红。
        """
        from django.db import IntegrityError, transaction

        self._put(view=VIEW, col_order=COLS)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                UserTablePref.objects.create(
                    user=self.alice, view=VIEW, col_order=["x"])
        self.assertEqual(
            UserTablePref.objects.filter(user=self.alice, view=VIEW).count(), 1)

    def test_deleting_user_removes_prefs(self):
        """用户被删时偏好跟着走（CASCADE）—— 偏好是附属数据，不是事实记录。"""
        self._put(view=VIEW, col_order=COLS)
        self.alice.delete()
        self.assertFalse(UserTablePref.objects.exists())
        # bob 不受影响（本来就该独立）
        self.assertTrue(User.objects.filter(username="qa_pref_bob").exists())


class TableWidthPrefTests(TestCase):
    """列宽也跟着账号走（用户原话："列宽也跟账号走。"）。

    这一组用例的重心是 **PUT 的部分更新语义**。它属于"写错了也不会报错"的类别：
    如果沿用"没给这个字段就当空值"的全量覆盖，前端改列顺序时会把列宽清空，
    接口照样返回 200，用户在几天后才发现宽度"时好时坏"——
    排查成本极高，所以每条分支都得有用例钉住。

    这里没有把用例塞进 TablePrefApiTests，是因为 setUp 造数是同一套（两个人、
    同一页面），但关注点完全不同：那边测**顺序**，这边测**两个字段的独立性**。
    混在一起时间一长就没人敢删任何一条了。
    """

    # 一份"用户辛苦调好的"列宽，反复用作基准值。
    WIDTHS = {"wo_no": 212, "product": 126}

    def setUp(self):
        self.alice = make_user("qa_width_alice", role="生产主管")
        self.bob = make_user("qa_width_bob", role="车间主任")
        self.client.force_login(self.alice)

    # ---------- 小工具 ----------
    def _get(self, view=VIEW):
        r = self.client.get(f"{URL}?view={view}")
        self.assertEqual(r.status_code, 200, r.content[:300])
        return r.json()

    def _put(self, **body):
        return self.client.put(URL, body, content_type="application/json")

    def _put_ok(self, **body):
        r = self._put(**body)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def _put_400(self, **body):
        r = self._put(**body)
        self.assertEqual(r.status_code, 400, r.content[:400])
        return r.json()

    def _row(self, user=None):
        return UserTablePref.objects.filter(
            user=user or self.alice, view=VIEW).first()

    # ==================== ① 没存过 ====================
    def test_get_without_saved_pref_returns_empty_width(self):
        """没存过 → col_width 是 {}，不是 null、不是 404。

        返回 null 的话前端 `Object.assign({}, null)` 虽然不报错，
        但 `for (k in null)` 在某些写法下会抛异常（取决于有没有先判空），
        而空对象是可以无条件放心用的。接口契约上也不该出现 null 和 {}
        两种"空"的表示。
        """
        body = self._get()
        self.assertEqual(body["view"], VIEW)
        self.assertEqual(body["col_order"], [])
        self.assertEqual(body["col_width"], {})
        self.assertFalse(UserTablePref.objects.exists(), "GET 不该有副作用")

    # ==================== ② 只给 col_order：宽度不能被清空 ====================
    def test_put_col_order_only_keeps_col_width(self):
        """先存列宽，再只提交顺序 → 顺序变了、宽度**一字未动**。

        这是本任务的核心用例。写错的话接口照样 200，
        用户过几天才发现"调好的宽度又变回去了"。
        """
        self._put_ok(view=VIEW, col_width=self.WIDTHS)

        new_order = ["status", "wo_no", "product"]
        body = self._put_ok(view=VIEW, col_order=new_order)
        self.assertEqual(body["col_order"], new_order)
        self.assertEqual(body["col_width"], self.WIDTHS,
                         "只提交 col_order 却把 col_width 清空了")

        row = self._row()
        self.assertEqual(row.col_order, new_order)
        self.assertEqual(row.col_width, self.WIDTHS, "库里的列宽被覆盖了")
        self.assertEqual(self._get()["col_width"], self.WIDTHS)

    # ==================== ③ 只给 col_width：顺序不能被清空 ====================
    def test_put_col_width_only_keeps_col_order(self):
        """反向同理：先存顺序，再只提交宽度 → 顺序保持原样。"""
        self._put_ok(view=VIEW, col_order=COLS)

        body = self._put_ok(view=VIEW, col_width=self.WIDTHS)
        self.assertEqual(body["col_width"], self.WIDTHS)
        self.assertEqual(body["col_order"], COLS,
                         "只提交 col_width 却把 col_order 清空了")

        row = self._row()
        self.assertEqual(row.col_order, COLS, "库里的列顺序被覆盖了")
        self.assertEqual(row.col_width, self.WIDTHS)
        self.assertEqual(self._get()["col_order"], COLS)

    # ==================== ④ 两个都给 ====================
    def test_put_both_fields_updates_both(self):
        body = self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        self.assertEqual(body["col_order"], COLS)
        self.assertEqual(body["col_width"], self.WIDTHS)
        row = self._row()
        self.assertEqual((row.col_order, row.col_width), (COLS, self.WIDTHS))

    def test_second_put_still_updates_instead_of_inserting(self):
        """加了列宽之后，"同一页面只有一行"这条依旧成立（唯一约束没被绕开）。"""
        self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        self._put_ok(view=VIEW, col_width={"wo_no": 300})
        self.assertEqual(
            UserTablePref.objects.filter(user=self.alice, view=VIEW).count(), 1)
        self.assertEqual(self._row().col_width, {"wo_no": 300})

    # ==================== ⑤ 什么都没给 = 400 ====================
    def test_put_without_any_field_is_400(self):
        """只给 view → 400，且提示里点明"至少给一个"。

        这里不能"默认清空"也不能"默认不动"：
        · 清空 = 用户手滑发了个空 body，配置全丢；
        · 不动 = 前端 bug（该发的字段没发）永远不会被发现，
          用户以为存上了，其实什么都没发生 —— 静默失败最坏。
        所以明确报错。
        """
        body = self._put_400(view=VIEW)
        self.assertEqual(body["detail"], "col_order 或 col_width 至少给一个")
        self.assertFalse(UserTablePref.objects.exists())

    def test_put_without_any_field_does_not_touch_existing_row(self):
        """已有配置时也不能被"空请求"清掉。"""
        self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        self._put_400(view=VIEW)
        row = self._row()
        self.assertEqual((row.col_order, row.col_width), (COLS, self.WIDTHS))

    # ==================== ⑥ 宽度值非法 ====================
    def test_illegal_col_width_values_are_rejected(self):
        """负数 / 0 / 超上限 / 非数字 / bool 一律 400。

        bool 单独说一句：Python 里 `isinstance(True, int)` 是 True，
        少一行 `isinstance(value, bool)` 判断，`{"wo_no": true}` 就会被
        存成 1px —— 界面上一列窄成一条线，用户完全不知道发生了什么。
        """
        for bad in (-5, 0, 3000, "abc", "", "212px", None, [], {}, True, False):
            with self.subTest(value=bad):
                body = self._put_400(view=VIEW, col_width={"wo_no": bad})
                self.assertIn("col_width", body["detail"])
        self.assertFalse(UserTablePref.objects.exists(), "非法宽度被写进库了")

    def test_col_width_accepts_numeric_strings_and_floats(self):
        """"212" / 212.4 都收（前端可能从 localStorage 读到字符串、
        或从 getBoundingClientRect 拿到浮点），并**规范化成 int** 入库。

        这条刻意写成"接受"：用户的意图就是"212 像素"，转换无损。
        但如果库里存成 "212"（字符串），前端拿去 `col.style.width = w + 'px'`
        还能凑合，别的计算（求和、比较大小）就会变成字符串拼接 —— 所以统一成 int。
        """
        body = self._put_ok(view=VIEW, col_width={"a": "212", "b": 212.4,
                                                  "c": " 126 "})
        self.assertEqual(body["col_width"], {"a": 212, "b": 212, "c": 126})
        self.assertEqual(self._row().col_width, {"a": 212, "b": 212, "c": 126})

    def test_col_width_boundaries(self):
        """1 和 2000 合法，0 和 2001 不合法（边界两侧各测一次）。"""
        self.assertEqual(
            self._put_ok(view=VIEW, col_width={"a": 1, "b": 2000})["col_width"],
            {"a": 1, "b": 2000})
        self._put_400(view=VIEW, col_width={"a": 0})
        self._put_400(view=VIEW, col_width={"a": 2001})

    def test_col_width_must_be_an_object(self):
        """传数组 [212, 126] 必须拒：数组靠下标对齐列，代码增删一列就整体错位。"""
        for bad in ([212, 126], "212", 212, None):
            with self.subTest(value=bad):
                body = self._put_400(view=VIEW, col_width=bad)
                self.assertIn("col_width", body["detail"])

    # ==================== ⑦ 宽度 key 非法 ====================
    def test_illegal_col_width_keys_are_rejected(self):
        """空串 / 纯空格 / 超 64 字符 key 都要拒。"""
        cases = [
            {"": 212},
            {"   ": 212},
            {"p" * 65: 212},
        ]
        for bad in cases:
            with self.subTest(keys=list(bad)):
                body = self._put_400(view=VIEW, col_width=bad)
                self.assertIn("col_width", body["detail"])
        self.assertFalse(UserTablePref.objects.exists())

    def test_non_string_width_key_becomes_string_over_http(self):
        """走 HTTP 时，**JSON 的键永远只能是字符串** —— `{1: 212}` 到后端已经是
        `{"1": 212}`，所以它会被正常收下。

        这条不是"测了个寂寞"：它钉住了一个容易误解的事实。
        真实接口上不存在"非字符串 key"，所以 `_clean_col_width` 里那条
        `isinstance(key, str)` 判断只能防住**内部直接调用**（见下一条用例）——
        留着它是防御性代码，不是死代码，但要清楚它挡的不是 HTTP 请求。
        """
        body = self._put_ok(view=VIEW, col_width={1: 212})
        self.assertEqual(body["col_width"], {"1": 212})

    def test_clean_col_width_rejects_non_string_key_directly(self):
        """直接调校验函数（不经过 JSON）：非 str 的 key 必须报错。

        为什么要有这条"绕过接口"的单测：JSON 序列化会把 int key 转成字符串，
        所以接口层永远测不到这个分支。以后有人把 `_clean_col_width`
        复用到别的地方（比如读配置文件、解析表单）时，
        这条用例能保证那个分支确实是对的。
        """
        from common.views import _clean_col_width

        width, err = _clean_col_width({1: 212})
        self.assertIsNone(width)
        self.assertIn("字符串", err)


    def test_col_width_key_length_boundary(self):
        """64 字符合法，65 不合法（与 col_order 的 prop 规则保持一致）。"""
        self.assertEqual(
            self._put_ok(view=VIEW, col_width={"p" * 64: 200})["col_width"],
            {"p" * 64: 200})
        self._put_400(view=VIEW, col_width={"p" * 65: 200})

    # ==================== ⑧ 只清一项：不能顺手删掉另一项 ====================
    def test_empty_col_order_keeps_col_width(self):
        """`col_order: []` 单独发 = 恢复默认顺序，**列宽必须留着**。

        这是最容易被"图省事"写坏的一条：原来 PUT 空数组就 del 整行，
        照抄过来用户点一次"恢复默认顺序"，辛苦调的列宽也一起没了。
        """
        self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        body = self._put_ok(view=VIEW, col_order=[])
        self.assertEqual(body["col_order"], [])
        self.assertEqual(body["col_width"], self.WIDTHS,
                         "清空列顺序时把列宽也丢了")

        row = self._row()
        self.assertIsNotNone(row, "只清了顺序，这行还有列宽，不该被删掉")
        self.assertEqual(row.col_order, [])
        self.assertEqual(row.col_width, self.WIDTHS)
        self.assertEqual(self._get()["col_width"], self.WIDTHS)

    def test_empty_col_width_keeps_col_order(self):
        """`col_width: {}` 单独发 = 恢复默认宽度，列顺序必须留着。"""
        self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        body = self._put_ok(view=VIEW, col_width={})
        self.assertEqual(body["col_width"], {})
        self.assertEqual(body["col_order"], COLS,
                         "清空列宽时把列顺序也丢了")

        row = self._row()
        self.assertIsNotNone(row, "只清了宽度，这行还有列顺序，不该被删掉")
        self.assertEqual((row.col_order, row.col_width), (COLS, {}))
        self.assertEqual(self._get()["col_order"], COLS)

    # ==================== ⑨ 两个都清空 = 删行 ====================
    def test_clearing_both_fields_deletes_the_row(self):
        """两项都空 = 这行没有任何信息量 → 删行（与原来的"空数组=删行"一致）。"""
        self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        body = self._put_ok(view=VIEW, col_order=[], col_width={})
        self.assertEqual((body["col_order"], body["col_width"]), ([], {}))
        self.assertFalse(UserTablePref.objects.filter(view=VIEW).exists(),
                         "两项都空了却还留着空行（会攒垃圾、updated_at 还一直刷）")

    def test_clearing_second_field_deletes_the_row_too(self):
        """先只清顺序（行还在，因为有列宽），再清宽度 → 整行该消失。"""
        self._put_ok(view=VIEW, col_order=COLS, col_width=self.WIDTHS)
        self._put_ok(view=VIEW, col_order=[])
        self.assertIsNotNone(self._row())
        self._put_ok(view=VIEW, col_width={})
        self.assertIsNone(self._row(), "两项都清了，空行应该被删掉")

    # ==================== ⑩ 用户之间隔离 ====================
    def test_two_users_have_independent_widths(self):
        """A 的列宽不能影响 B 的 —— 个人偏好必须按账号隔离。"""
        mine = {"wo_no": 212}
        theirs = {"wo_no": 80, "product": 300}

        self._put_ok(view=VIEW, col_width=mine)
        self.client.force_login(self.bob)
        self._put_ok(view=VIEW, col_width=theirs)
        self.assertEqual(self._get()["col_width"], theirs, "B 读到的应是自己的")

        self.client.force_login(self.alice)
        self.assertEqual(self._get()["col_width"], mine,
                         "B 的保存把 A 的列宽改掉了（越权写入）")
        self.assertEqual(UserTablePref.objects.count(), 2)

    # ==================== ⑪ 返回体形状（前端契约） ====================
    def test_put_and_get_return_the_same_three_fields(self):
        """PUT 和 GET 的返回体字段必须**完全一致**。

        不一致时的症状：前端 PUT 后拿返回值覆盖本地缓存，
        缺失的那个字段被抹成 undefined，表现为"存完列宽，列顺序丢了"。
        """
        put_body = self._put_ok(view=VIEW, col_order=COLS)
        get_body = self._get()
        self.assertEqual(set(put_body), {"view", "col_order", "col_width"})
        self.assertEqual(set(get_body), set(put_body))
        self.assertEqual(put_body, get_body)

    # ==================== ⑫ 请求体形状错 = 400 而不是 500 ====================
    def test_non_object_body_is_400_not_500(self):
        """body 是 JSON 数组时 → 400「请求体必须是 JSON 对象」。

        不挡的话 `request.data.get(...)` 会 AttributeError → 500。
        500 是在说"服务端有 bug"，而这里其实是客户端发错了格式，
        错误码必须指向真正的问题，否则排查方向从一开始就是错的。
        """
        r = self.client.put(URL, [{"view": VIEW}],
                            content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content[:300])
        self.assertEqual(r.json()["detail"], "请求体必须是 JSON 对象")


