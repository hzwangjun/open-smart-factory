"""M5 发布流水（`TwinScreenPublish`）的接口测试。

契约：`docs/twin_m5_publish.md`。这里逐条对应它的 §4 验收：
    1. 发布成功 → 201 + 流水 +1 + 指针改；
    2. 重复发布同一版 → unchanged + **流水条数不变**；
    3. 非法版本 → 400/404，且流水与指针都不变；
    4. GET 返回 current 与倒序 history。

额外钉住的几件事（都是"看起来正常、其实错了"的那一类）：
    · 与 `screen_scene` 的**判据完全一致**（同一份校验函数，逐条对拍状态码）——
      否则两个入口会一个能发一个不能发，而两边都返回 200/404，没人发现；
    · 白名单字段集合（加字段必须先改契约，不许自动泄露）；
    · 权限：写=管理员、读=登录即可，未登录一律拒绝；
    · 内容真的变了（重新转换出不同产物）时**必须**写新流水，
      否则"改了内容但历史里看不出"。
"""

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from twin.models import TwinAssetVersion, TwinLightweightJob, TwinScreenPublish, TwinScreenScene
from twin.tests_base import TwinWorldMixin

BASE = "/api/v1/twin"

#: 单条发布记录对外的字段集合 —— 恰好这些，多一个少一个都要改契约。
ROW_KEYS = {"publish_no", "seq", "target", "version_id", "version_no", "asset_code",
            "asset_name", "note", "checksum", "published_at", "published_by", "unchanged"}

#: 403（权限点门）的**完整**文案，硬编码在这里。
#: 为什么不去 import `runtime_views.PUBLISH_DENIED`：从实现里 import 常量来断言常量，
#: 等于"实现把文案改错了，测试跟着一起绿"——那条测试就白写了。契约文案就该写死在测试里。
PUBLISH_DENIED_TEXT = "发布到大屏需要「发布场景」权限，请联系系统管理员开通"


class PublishTestBase(TwinWorldMixin, TestCase):
    def setUp(self):
        self.world = self.make_world()
        self.asset = self.make_asset(self.world)          # AS-01，一版 v1，已发布
        self.version = self.asset.versions.get()
        TwinLightweightJob.objects.create(
            asset_version=self.version, status="succeeded",
            output_object_key="models/equipment/AS-01/v1/out.glb")
        self.user = User.objects.create_superuser("publish-admin", password="x")
        # ⚠ 必须用 DRF 的 APIClient：Django 自带的 `self.client.post(..., format="json")`
        # 不认识 `format` 参数（它会被当成 extra header 丢掉），于是 JSON 变成 multipart，
        # 所有值都成了字符串 —— 那时 `note=123` 会被读成 "123"，
        # 「非文本必须 400」这条测试就变成了假的绿。
        self.client = APIClient()
        self.client.force_login(self.user)

    # ---- 小工具：统一走 URL，避免每条测试各拼一次路径 ----
    def publish(self, version_id, target="twin", note=None, **extra):
        body = {"version_id": version_id, **extra}
        if note is not None:
            body["note"] = note
        return self.client.post(f"{BASE}/screens/{target}/publish/", body, format="json")

    def listing(self, target="twin"):
        return self.client.get(f"{BASE}/screens/{target}/publish/")

    def records(self, target="twin"):
        return TwinScreenPublish.objects.filter(target=target).order_by("seq")

    def pointer_of(self, target="warehouse"):
        """该 target 的指针版本 id（没有指针行时为 None）。"""
        return (TwinScreenScene.objects.filter(target=target)
                .values_list("version_id", flat=True).first())

    def assert_no_side_effect(self, target="warehouse", pointer_before=None):
        """被拒的写操作不许有副作用：流水不增、指针不动。两条都断言，不只是状态码。"""
        self.assertEqual(TwinScreenPublish.objects.count(), 0, "被拒的发布不许留下流水")
        self.assertEqual(self.pointer_of(target), pointer_before,
                         "被拒的写操作不许改大屏指针")

    def version_at(self, version_no="v2", status="published", code="AS-02",
                   with_job=True, output_key=None):
        """再造一版（默认带一条成功任务），用于"换了内容"的分支。"""
        asset = self.make_asset(self.world, code=code, versions=(version_no,), status=status)
        version = asset.versions.get()
        if with_job:
            TwinLightweightJob.objects.create(
                asset_version=version, status="succeeded",
                output_object_key=output_key or f"models/equipment/{code}/{version_no}/out.glb")
        return version


class PublishSuccessTests(PublishTestBase):
    """>>> 契约 §4.1：发布成功。"""

    def test_canvas_publish_root_changes_and_clear_are_atomic_and_idempotent(self):
        from twin.models import TwinAssetComponent
        component = TwinAssetComponent.objects.create(asset_version=self.version, name='入口', path='/entry', path_hash='1234567890abcdef', comp_id='entry', node_index=1)
        url = f'{BASE}/screens/warehouse/publish/'
        def submit(root):
            return self.client.post(url, {'version_id': self.version.pk, 'set_root': True, 'root_component_id': root}, format='json')
        self.assertEqual(submit(component.pk).status_code, 201)
        self.assertEqual(submit(component.pk).status_code, 200)
        self.assertEqual(TwinScreenPublish.objects.count(), 1)
        other = TwinAssetComponent.objects.create(asset_version=self.version, name='入口二', path='/other', path_hash='abcdef1234567890', comp_id='other', node_index=2)
        self.assertEqual(submit(other.pk).status_code, 201)
        self.assertEqual(TwinScreenScene.objects.get(target='warehouse').root_component_id, other.pk)
        self.assertEqual(submit(None).status_code, 201)
        self.assertIsNone(TwinScreenScene.objects.get(target='warehouse').root_component_id)
        self.assertEqual(submit(None).status_code, 200)
        self.assertEqual(TwinScreenPublish.objects.count(), 3)
        self.assertEqual(self.client.post(url, {'version_id': self.version.pk, 'set_root': 'true'}, format='json').status_code, 400)
        self.assertEqual(self.client.post(url, {'version_id': self.version.pk, 'set_root': True}, format='json').status_code, 400)

    def test_first_publish_writes_one_record_and_moves_pointer(self):
        before = TwinScreenPublish.objects.count()
        r = self.publish(self.version.pk, note="  10-31 上架四向库右侧  ")

        self.assertEqual(r.status_code, 201, r.content)
        body = r.json()
        self.assertEqual(body["publish_no"], "twin-R0001")
        self.assertEqual(body["seq"], 1)
        self.assertEqual(body["version_id"], self.version.pk)
        self.assertEqual(body["version_no"], "v1")
        self.assertEqual(body["asset_code"], "AS-01")
        self.assertEqual(body["asset_name"], self.asset.name)
        self.assertEqual(body["published_by"], "publish-admin")
        self.assertFalse(body["unchanged"])
        # 备注两端空白要去掉：留着会让人以为"名字前面真的有个空格"
        self.assertEqual(body["note"], "10-31 上架四向库右侧")

        self.assertEqual(TwinScreenPublish.objects.count(), before + 1)
        record = TwinScreenPublish.objects.get()
        self.assertTrue(record.checksum, "指纹不能为空，否则幂等判断永远不成立")
        self.assertEqual(len(record.checksum), 64, "sha256 十六进制必须是 64 位")
        self.assertIsNotNone(record.published_at)
        self.assertEqual(record.created_by_id, self.user.pk)

        pointer = TwinScreenScene.objects.get(target="twin")
        self.assertEqual(pointer.version_id, self.version.pk,
                         "流水写了但指针没改 = 历史上有这次发布，屏幕上却没有")

    def test_seq_and_publish_no_are_per_target(self):
        """两个 target 各自从 R0001 起 —— 编号是"这块屏的第几次"，不是全局序号。"""
        self.assertEqual(self.publish(self.version.pk, target="warehouse").json()["publish_no"],
                         "warehouse-R0001")
        self.assertEqual(self.publish(self.version.pk, target="twin").json()["publish_no"],
                         "twin-R0001")
        self.assertEqual(self.records("warehouse").count(), 1)
        self.assertEqual(self.records("twin").count(), 1)

    def test_publish_keeps_existing_root_component(self):
        """发布只换版本，不许悄悄清掉大屏入口组件（`root_component`）。"""
        from twin.models import TwinAssetComponent

        component = TwinAssetComponent.objects.create(
            asset_version=self.version, name="CNC", path="/site/line/CNC",
            path_hash="c" * 16, comp_id="CNC", node_index=1)
        r = self.client.post(f"{BASE}/screens/twin/",
                            {"version_id": self.version.pk, "root_component_id": component.pk},
                            format="json")
        self.assertEqual(r.status_code, 200, r.content)

        self.assertEqual(self.publish(self.version.pk).status_code, 201)
        pointer = TwinScreenScene.objects.get(target="twin")
        self.assertEqual(pointer.version_id, self.version.pk)
        self.assertEqual(pointer.root_component_id, component.pk,
                         "发布不该动 root_component —— 那是「入口选哪个组件」，不是「发哪一版」")


class PublishIdempotencyTests(PublishTestBase):
    """>>> 契约 §4.2：同一版重复发布不许重复写流水。"""

    def test_repeat_same_version_is_unchanged_and_writes_no_record(self):
        first = self.publish(self.version.pk)
        self.assertEqual(first.status_code, 201)
        count_after_first = TwinScreenPublish.objects.count()

        second = self.publish(self.version.pk)
        self.assertEqual(second.status_code, 200, "重复发布不是「新建」，状态码要能区分开")
        body = second.json()
        self.assertTrue(body["unchanged"])
        self.assertEqual(body["publish_no"], first.json()["publish_no"],
                         "unchanged 时要回那条已经在生效的记录，而不是编一条新的")
        self.assertEqual(TwinScreenPublish.objects.count(), count_after_first,
                         "点了两次就多两条「发布」 —— 历史立刻失真，而界面看起来完全正常")

        third = self.publish(self.version.pk)
        self.assertTrue(third.json()["unchanged"])
        self.assertEqual(TwinScreenPublish.objects.count(), count_after_first)

    def test_reconverted_version_with_new_output_writes_new_record(self):
        """内容真的变了（重新转换出不同 GLB）就必须记一条 —— 否则新文件发不上去。"""
        self.assertEqual(self.publish(self.version.pk).status_code, 201)
        old = TwinScreenPublish.objects.get().checksum

        TwinLightweightJob.objects.create(
            asset_version=self.version, status="succeeded",
            output_object_key="models/equipment/AS-01/v1/out-reencoded.glb")

        r = self.publish(self.version.pk)
        self.assertEqual(r.status_code, 201, "产物换了还判 unchanged 等于把新文件锁在门外")
        self.assertNotEqual(TwinScreenPublish.objects.order_by("-id").first().checksum, old)
        self.assertEqual(self.records().count(), 2)
        self.assertEqual(self.records()[1].publish_no, "twin-R0002")

    def test_republish_older_version_records_a_rollback(self):
        """回滚 = 发一版旧的；流水自然记两条（契约 §3：不做回滚接口）。"""
        newer = self.version_at("v2", code="AS-02")
        self.assertEqual(self.publish(newer.pk).status_code, 201)
        self.assertEqual(self.publish(self.version.pk).status_code, 201)

        self.assertEqual([r.version_id for r in self.records()], [newer.pk, self.version.pk])
        self.assertEqual(TwinScreenScene.objects.get(target="twin").version_id, self.version.pk)


class PublishRejectionTests(PublishTestBase):
    """>>> 契约 §4.3：非法版本必须拒绝，且**流水与指针都不变**。"""

    def assert_nothing_changed(self, pointer_version_id=None):
        self.assertEqual(TwinScreenPublish.objects.count(), 0, "被拒绝的发布不许留下流水")
        pointer = TwinScreenScene.objects.filter(target="twin").first()
        self.assertEqual(pointer.version_id if pointer else None, pointer_version_id)

    def test_draft_version_is_rejected(self):
        draft = self.version_at("v1", status="draft", code="AS-DRAFT")
        r = self.publish(draft.pk)
        self.assertEqual(r.status_code, 404, r.content)
        self.assert_nothing_changed()

    def test_unconfirmed_import_is_rejected(self):
        unconfirmed = self.version_at("v1", code="AS-UNCONF")
        unconfirmed.import_confirmed = False
        unconfirmed.save(update_fields=["import_confirmed"])
        self.assertEqual(self.publish(unconfirmed.pk).status_code, 404)
        self.assert_nothing_changed()

    def test_staging_asset_is_rejected(self):
        staging_asset = self.make_asset(self.world, code="AS-STAGING")
        staging_asset.is_staging = True
        staging_asset.save(update_fields=["is_staging"])
        version = staging_asset.versions.get()
        TwinLightweightJob.objects.create(asset_version=version, status="succeeded",
                                          output_object_key="x.glb")
        self.assertEqual(self.publish(version.pk).status_code, 404)
        self.assert_nothing_changed()

    def test_inactive_asset_is_rejected(self):
        inactive = self.make_asset(self.world, code="AS-OFF")
        inactive.is_active = False
        inactive.save(update_fields=["is_active"])
        version = inactive.versions.get()
        TwinLightweightJob.objects.create(asset_version=version, status="succeeded",
                                          output_object_key="x.glb")
        self.assertEqual(self.publish(version.pk).status_code, 404)
        self.assert_nothing_changed()

    def test_version_without_succeeded_job_is_400_with_readable_detail(self):
        unconverted = self.version_at("v1", code="AS-NOJOB", with_job=False)
        r = self.publish(unconverted.pk)
        self.assertEqual(r.status_code, 400, "未转换是「再等等」，不是「没这个版本」：404 会让人去查 id")
        self.assertEqual(r.json()["detail"], "该版本尚未完成模型转换")
        self.assert_nothing_changed()

    def test_missing_and_garbage_version_id_is_404_like_screen_scene(self):
        self.assertEqual(self.client.post(f"{BASE}/screens/twin/publish/", {},
                                          format="json").status_code, 404)
        self.assertEqual(self.publish(999999).status_code, 404)
        self.assert_nothing_changed()

    def test_invalid_version_detail_is_chinese_not_django_default(self):
        """非法 version_id 的 detail 必须是中文人话，且不含 Django/DRF 英文原文。

        为什么钉这条（team-lead 2026-10-31 要求）：`get_object_or_404` 抛的是
        `No TwinAssetVersion matches the given query.`，它会**原样显示**在孪生配置页的
        提示行上，而看这句话的是仓管和车间主任。以后谁把显式查询改回 `get_object_or_404`，
        这条会立刻红。

        顺带覆盖 `'abc'` / `{}` / `[]` 这类手搓值：以前它们在 filter 阶段抛 ValueError
        → 500，现在统一落到"版本不存在"（异常映射：业务错误不许冒成 500）。
        """
        for bad in (999999, None, "abc", {}, []):
            for url in (f"{BASE}/screens/twin/publish/", f"{BASE}/screens/twin/"):
                with self.subTest(version_id=bad, url=url):
                    r = self.client.post(url, {"version_id": bad}, format="json")
                    self.assertEqual(r.status_code, 404, f"version_id={bad!r} {url}")
                    detail = r.json()["detail"]
                    self.assertIn("版本不存在或不可发布", detail)
                    self.assertNotIn("matches the given query", detail)
                    self.assertNotIn("No TwinAssetVersion", detail)
        self.assert_nothing_changed()

    def test_rejected_publish_does_not_disturb_existing_state(self):
        """先发一版成功的，再拿一个非法版本去发：指针必须还停在成功那一版上。"""
        self.assertEqual(self.publish(self.version.pk).status_code, 201)
        record_before = list(self.records().values_list("publish_no", flat=True))

        draft = self.version_at("v1", status="draft", code="AS-DRAFT")
        self.assertEqual(self.publish(draft.pk).status_code, 404)

        self.assertEqual(list(self.records().values_list("publish_no", flat=True)), record_before)
        self.assertEqual(TwinScreenScene.objects.get(target="twin").version_id, self.version.pk)

    def test_note_longer_than_model_field_is_rejected_not_truncated(self):
        r = self.publish(self.version.pk, note="备" * 129)
        self.assertEqual(r.status_code, 400, "超长备注必须报错：静默截断 = 用户以为存上了")
        self.assertEqual(TwinScreenPublish.objects.count(), 0)

    def test_non_text_note_is_rejected(self):
        self.assertEqual(self.publish(self.version.pk, note=123).status_code, 400)
        self.assertEqual(TwinScreenPublish.objects.count(), 0)


class PublishParityTests(PublishTestBase):
    """发布与 `screen_scene` 必须是**同一份判据**（契约 §2.2「不要复制这段判断」）。

    对拍思路：同一批版本分别打两个入口，状态码必须逐条相等。
    如果哪天有人在其中一个入口里改了条件（比如只放了 `import_confirmed`），
    这里立刻红 —— 而不是等现场发现"配置页能选、发布按钮报错"。
    """

    def test_both_endpoints_agree_on_every_version_state(self):
        cases = []

        draft = self.version_at("v1", status="draft", code="AS-DRAFT")
        cases.append(("draft", draft.pk, 404))

        nojob = self.version_at("v1", code="AS-NOJOB", with_job=False)
        cases.append(("no succeeded job", nojob.pk, 400))

        unconfirmed = self.version_at("v1", code="AS-UNCONF")
        unconfirmed.import_confirmed = False
        unconfirmed.save(update_fields=["import_confirmed"])
        cases.append(("import unconfirmed", unconfirmed.pk, 404))

        cases.append(("unknown id", 999999, 404))
        cases.append(("missing id", None, 404))

        staging = self.make_asset(self.world, code="AS-STAGING")
        staging.is_staging = True
        staging.save(update_fields=["is_staging"])
        sv = staging.versions.get()
        TwinLightweightJob.objects.create(asset_version=sv, status="succeeded",
                                          output_object_key="s.glb")
        cases.append(("staging asset", sv.pk, 404))

        for label, version_id, expected in cases:
            with self.subTest(case=label):
                body = {"version_id": version_id} if version_id is not None else {}
                scene = self.client.post(f"{BASE}/screens/twin/", body, format="json")
                publish = self.client.post(f"{BASE}/screens/twin/publish/", body, format="json")
                self.assertEqual(scene.status_code, expected, f"screen_scene: {label}")
                self.assertEqual(publish.status_code, scene.status_code,
                                 f"两个入口判据不一致：{label}")
        self.assertEqual(TwinScreenPublish.objects.count(), 0)


class PublishListingTests(PublishTestBase):
    """>>> 契约 §4.4：GET 返回 current 与按时间倒序的 history。"""

    def test_empty_state_is_explicit_nulls_not_missing_keys(self):
        body = self.listing().json()
        self.assertEqual(body["current"], None)
        self.assertEqual(body["history"], [])
        self.assertIsNone(body["screen_version_id"])

    def test_current_is_the_record_in_effect_and_history_is_desc(self):
        self.assertEqual(self.publish(self.version.pk, note="第一次").status_code, 201)
        newer = self.version_at("v2", code="AS-02")
        self.assertEqual(self.publish(newer.pk, note="第二次").status_code, 201)

        body = self.listing().json()
        self.assertEqual(body["current"]["version_id"], newer.pk)
        self.assertEqual(body["current"]["publish_no"], "twin-R0002")
        self.assertEqual([h["publish_no"] for h in body["history"]],
                         ["twin-R0002", "twin-R0001"], "history 必须新的在前")
        self.assertEqual(body["screen_version_id"], newer.pk)

    def test_row_shape_is_whitelisted(self):
        self.publish(self.version.pk)
        row = self.listing().json()["current"]
        self.assertEqual(set(row), ROW_KEYS,
                         "发布记录字段是白名单：加字段必须先改契约，不能自动泄露")
        self.assertEqual(self.listing().json()["history"][0], row)

    def test_history_is_capped_at_20(self):
        asset = self.make_asset(self.world, code="AS-MANY",
                                versions=tuple(f"v{i}" for i in range(1, 22)))
        versions = list(asset.versions.order_by("id"))
        for i, version in enumerate(versions):
            TwinLightweightJob.objects.create(
                asset_version=version, status="succeeded",
                output_object_key=f"many/{i}.glb")
        for version in versions:
            self.assertEqual(self.publish(version.pk).status_code, 201)

        body = self.listing().json()
        self.assertEqual(len(body["history"]), 20)
        self.assertEqual(body["history"][0]["publish_no"], "twin-R0021")
        self.assertEqual(body["history"][-1]["publish_no"], "twin-R0002")

    def test_current_is_null_when_pointer_has_no_publish_record(self):
        """指针是旧入口（`screen_scene`）写的、没有流水：不许假装"已发布过"。

        这时 `current` 为 null 但 `screen_version_id` 有值 ——
        界面应该说"当前版本无发布记录"，而不是"未发布"（那会让人以为屏幕上没东西）。
        """
        self.assertEqual(self.client.post(f"{BASE}/screens/twin/",
                                          {"version_id": self.version.pk},
                                          format="json").status_code, 200)
        body = self.listing().json()
        self.assertIsNone(body["current"])
        self.assertEqual(body["history"], [])
        self.assertEqual(body["screen_version_id"], self.version.pk)

    def test_targets_do_not_leak_into_each_other(self):
        self.assertEqual(self.publish(self.version.pk, target="warehouse").status_code, 201)
        body = self.listing("twin").json()
        self.assertIsNone(body["current"])
        self.assertEqual(body["history"], [])


class PublishPermissionTests(PublishTestBase):
    """写=「发布场景」权限点（超管天然通过），读=登录即可。

    ⚠ 这里的口径是 team-lead 2026-10-31 的裁决，不是历史行为，必须写在测试里：
      原来是 `IsAdminUser`，而它只判 **is_staff** —— 演示库 8 个演示账号里 7 个是
      staff（销售、访客、计划员全算），等于谁都能把大屏上在放的场景换掉。
      前端实测 zhuguan（生产主管）点一次发布就 201，把 warehouse 指针从 4 改成 78。
      现在改成 `is_superuser or has_perm("twin.publish_screen")`：
        · 不用 is_staff：它在本项目里只等于"能进后台"，与"能不能对外发布"无关；
        · 不硬判 is_superuser：以后要把发布权交给"仓管主管"，后台勾一下就行，不用发版。
    """

    def perm(self):
        from django.contrib.auth.models import Permission

        return Permission.objects.get(codename="publish_screen")

    def test_anonymous_is_rejected(self):
        self.client.logout()
        self.assertIn(self.listing().status_code, (401, 403))
        self.assertIn(self.publish(self.version.pk).status_code, (401, 403))
        self.assertEqual(TwinScreenPublish.objects.count(), 0)

    def test_staff_without_permission_is_403_and_changes_nothing(self):
        """>>> 裁决验收 1：is_staff=True、is_superuser=False、无权限点 → 403，状态不变。"""
        staff = User.objects.create_user("publish-staff", password="x", is_staff=True)
        self.client.force_login(staff)

        before = self.pointer_of()
        r = self.publish(self.version.pk)

        self.assertEqual(r.status_code, 403, r.content)
        # ⚠ 精确相等，不用 assertIn：子串会穿过 `detail: ` 前缀这类脏东西（917a138 就这么绿过）。
        self.assertEqual(r.json()["detail"], PUBLISH_DENIED_TEXT)
        self.assertEqual(r.json()["message"], PUBLISH_DENIED_TEXT,
                         "message 与 detail 必须是同一句（前端读哪个都该看到人话）")
        self.assert_no_side_effect("warehouse", before)

    def test_same_staff_cannot_bypass_via_screen_scene(self):
        """>>> 裁决验收 2：换个入口（选场景 / 清空）也 403 —— 否则绕过流水改大屏且不留记录。"""
        staff = User.objects.create_user("publish-staff2", password="x", is_staff=True)
        self.client.force_login(staff)

        before = self.pointer_of()
        post = self.client.post(f"{BASE}/screens/warehouse/",
                                {"version_id": self.version.pk}, format="json")
        delete = self.client.delete(f"{BASE}/screens/warehouse/")

        self.assertEqual(post.status_code, 403, post.content)
        self.assertEqual(delete.status_code, 403, delete.content)
        self.assertEqual(post.json()["detail"], PUBLISH_DENIED_TEXT)
        self.assert_no_side_effect("warehouse", before)

    def test_superuser_can_publish(self):
        """>>> 裁决验收 3：超管天然通过（`PublishTestBase` 的 self.user 就是超管）。"""
        r = self.publish(self.version.pk)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(TwinScreenPublish.objects.count(), 1)

    def test_staff_with_explicit_permission_can_publish(self):
        """>>> 裁决验收 4：普通 staff + 显式授权 → 201（证明权限点真的生效，不是只有超管）。"""
        from common.models import UserWorkshop

        staff = User.objects.create_user("publish-granted", password="x", is_staff=True)
        staff.user_permissions.add(self.perm())
        UserWorkshop.objects.create(user=staff, workshop="fabric")
        self.client.force_login(staff)

        r = self.publish(self.version.pk)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(TwinScreenPublish.objects.count(), 1)
        self.assertEqual(self.pointer_of("twin"), self.version.pk)

    def test_granted_staff_can_also_use_screen_scene(self):
        """权限点对两个入口同时生效 —— 不能出现"能发布但不能选场景"。"""
        from common.models import UserWorkshop

        staff = User.objects.create_user("publish-granted2", password="x", is_staff=True)
        staff.user_permissions.add(self.perm())
        UserWorkshop.objects.create(user=staff, workshop="fabric")
        self.client.force_login(staff)

        r = self.client.post(f"{BASE}/screens/warehouse/",
                             {"version_id": self.version.pk}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.client.delete(f"{BASE}/screens/warehouse/").status_code, 204)

    def test_permission_point_exists_and_is_declared_on_the_model(self):
        """>>> 裁决验收 5：权限点在模型 Meta 里声明，且迁移后真的落到了 auth_permission。

        为什么两条都要断言：只断言 Meta 是"声明了但没迁移"，只断言 Permission 行是
        "迁移建了但模型里没人知道"。两者缺一时后台勾不到、代码也判不到。
        """
        from twin.models import TwinScreenPublish

        self.assertIn(("publish_screen", "发布场景到大屏"),
                      TwinScreenPublish._meta.permissions)
        perm = self.perm()          # 这行由迁移的 post_migrate 建，不存在会抛
        self.assertEqual(perm.content_type.app_label, "twin")

    def test_readonly_role_is_blocked_before_permission_check(self):
        """只读角色被 `DenyReadonlyRoleWrites` 挡在权限点之前（文案不同，这是对的）。"""
        from django.contrib.auth.models import Group

        from dashboard.roles import sync_roles

        sync_roles()
        user = User.objects.create_user("publish-guest", password="x", is_staff=True)
        user.user_permissions.add(self.perm())          # 就算给了权限点也不许写
        user.groups.add(Group.objects.get(name="只读访客"))
        self.client.force_login(user)

        r = self.publish(self.version.pk)
        self.assertEqual(r.status_code, 403)
        self.assertIn("只读角色不能执行写操作", r.json()["detail"])
        self.assert_no_side_effect("warehouse", None)

    def test_staff_with_permission_but_no_workshop_scope_gets_404(self):
        """没数据范围 ≠ 没权限：404（看不见这个版本）而不是 403（不许发）。"""
        staff = User.objects.create_user("publish-outsider", password="x", is_staff=True)
        staff.user_permissions.add(self.perm())
        self.client.force_login(staff)

        r = self.publish(self.version.pk)
        self.assertEqual(r.status_code, 404, r.content)
        self.assertIn("版本不存在或不可发布", r.json()["detail"])
        self.assertEqual(TwinScreenPublish.objects.count(), 0)

    def test_403_detail_is_identical_for_both_entries(self):
        """两个入口的 403 文案必须一字不差：同一个问题不能有两个答案。"""
        staff = User.objects.create_user("publish-staff3", password="x", is_staff=True)
        self.client.force_login(staff)
        publish = self.publish(self.version.pk)
        scene = self.client.post(f"{BASE}/screens/warehouse/",
                                 {"version_id": self.version.pk}, format="json")
        self.assertEqual(publish.status_code, 403)
        self.assertEqual(scene.status_code, 403)

        # ⚠ 不做任何 strip/replace：剥前缀再比会把"某天信封又开始加前缀"洗成绿的。
        # 这里要的就是**原样**相等 —— 两个入口给用户的字必须一模一样。
        self.assertEqual(publish.json()["detail"], scene.json()["detail"])
        self.assertEqual(publish.json()["detail"], PUBLISH_DENIED_TEXT)


class OptionsCanManageTests(PublishTestBase):
    """`screen_options.can_manage` 必须与写权限同源（team-lead 要求）。

    为什么：前端 `warehouse_scene.js` 用 `can_manage` 决定「应用」按钮的显隐。
    两套判据迟早出现"按钮亮着、点下去 403"，而那种不一致最难查（两边各自都"对"）。
    """

    URL = f"{BASE}/screens/warehouse/options/"

    def test_can_manage_is_false_for_staff_without_permission(self):
        staff = User.objects.create_user("options-staff", password="x", is_staff=True)
        self.client.force_login(staff)
        self.assertFalse(self.client.get(self.URL).json()["can_manage"])

    def test_can_manage_is_true_for_superuser(self):
        self.assertTrue(self.client.get(self.URL).json()["can_manage"])

    def test_can_manage_is_true_for_granted_staff(self):
        from django.contrib.auth.models import Permission

        staff = User.objects.create_user("options-granted", password="x", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="publish_screen"))
        self.client.force_login(staff)
        self.assertTrue(self.client.get(self.URL).json()["can_manage"])

    def test_can_manage_matches_actual_write_permission(self):
        """对拍：can_manage=True 的账号真能发，False 的真被拒。

        两个账号都给车间数据范围 —— 否则拿到的是 404（看不见这版），
        那测的就不是权限对齐而是数据范围了（`can_manage` 只回答"有没有这项能力"，
        数据范围由 `items` 是否为空体现，前端两者都会看）。
        """
        from django.contrib.auth.models import Permission
        from common.models import UserWorkshop

        perm = Permission.objects.get(codename="publish_screen")
        for name, granted in (("options-a", False), ("options-b", True)):
            user = User.objects.create_user(name, password="x", is_staff=True)
            UserWorkshop.objects.create(user=user, workshop="fabric")
            if granted:
                user.user_permissions.add(perm)
            self.client.force_login(user)
            can = self.client.get(self.URL).json()["can_manage"]
            code = self.publish(self.version.pk, target="warehouse").status_code
            self.assertEqual(can, code == 201,
                             f"{name}: can_manage={can} 但实际写操作返回 {code}")
            TwinScreenPublish.objects.all().delete()


class PermissionDetailTests(PublishTestBase):
    """403 的 `detail` 必须能直接贴给现场 —— 不许带机器前缀。

    背景（2026-10-31 前端实测截图）：`common/api.py` 的全局信封对 DRF 的 `APIException`
    分支会把单键 `{"detail": ...}` 当"字段错误"拼成 `f"{k}: {v}"`，于是用户被拦下时
    看到的第一句是 `detail: 发布到大屏需要…`。twin 侧改成抛 **Django 的** `PermissionDenied`
    （信封对它走专门分支，直接 `str(exc)`）绕开；全站通用分支不在本轮范围（技术债）。
    """

    def test_permission_403_detail_has_no_machine_prefix(self):
        staff = User.objects.create_user("prefix-staff", password="x", is_staff=True)
        self.client.force_login(staff)
        detail = self.publish(self.version.pk, target="warehouse").json()["detail"]
        self.assertFalse(detail.startswith("detail:"),
                         f"用户会先看到机器 key：{detail!r}")
        self.assertEqual(detail, "发布到大屏需要「发布场景」权限，请联系系统管理员开通")

    def test_screen_scene_403_detail_is_also_clean(self):
        staff = User.objects.create_user("prefix-staff2", password="x", is_staff=True)
        self.client.force_login(staff)
        for response in (self.client.post(f"{BASE}/screens/warehouse/",
                                          {"version_id": self.version.pk}, format="json"),
                         self.client.delete(f"{BASE}/screens/warehouse/")):
            self.assertEqual(response.status_code, 403)
            self.assertFalse(response.json()["detail"].startswith("detail:"))

    def test_readonly_role_403_is_a_different_message(self):
        """`guest` 类账号是被**角色门**拦的，文案与权限点那句不同。

        ⚠ 不要逐字钉死角色门那句：它住在 `common/api.py`（`DenyReadonlyRoleWrites.message`），
        措辞会随别人的改动变；钉死了就会在一个**正确**的实现上报红。
        但也**必须**断言两者不同 —— 否则"到底是没权限还是只读角色"永远分不清。
        """
        from django.contrib.auth.models import Group, Permission

        from dashboard.roles import sync_roles

        sync_roles()
        user = User.objects.create_user("prefix-guest", password="x", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="publish_screen"))
        user.groups.add(Group.objects.get(name="只读访客"))
        self.client.force_login(user)

        r = self.publish(self.version.pk, target="warehouse")
        self.assertEqual(r.status_code, 403)
        detail = r.json()["detail"]
        self.assertTrue(detail.strip(), "403 必须给人一句话，不能是空 detail")
        # 就算给了权限点也不许写：角色门更早。而且文案也不该是权限点那句。
        self.assertNotIn("发布到大屏需要「发布场景」权限", detail,
                         "这条应是被角色门拦的，不该是权限点那句")
        self.assertIn("只读角色", detail)
        # `common/api.py` b015170 之后单键 detail 不再拼成 `detail: xxx`，两种 403 都干净。
        self.assertFalse(detail.startswith("detail:"),
                         f"机器 key 漏到人眼前了：{detail!r}")
        self.assertEqual(TwinScreenPublish.objects.count(), 0)


class PermissionCommandTests(PublishTestBase):
    """`grant_publish_perm` 授/撤闭环 + `grant_twin_perms` 的两个坑。"""

    def staff_with_scope(self, username):
        from common.models import UserWorkshop

        user = User.objects.create_user(username, password="x", is_staff=True)
        UserWorkshop.objects.create(user=user, workshop="fabric")
        return user

    def test_grant_then_publish_then_revoke_then_403(self):
        """授 → 201；幂等再授 → 无需变更；撤 → 403 且不再写流水。"""
        from io import StringIO

        from django.core.management import call_command

        self.staff_with_scope("cmd-zhuguan")
        self.client.force_login(User.objects.get(username="cmd-zhuguan"))

        self.assertEqual(self.publish(self.version.pk, target="warehouse").status_code, 403)

        out = StringIO()
        call_command("grant_publish_perm", "cmd-zhuguan", stdout=out)
        self.assertIn("已授予", out.getvalue())
        self.assertIn("后=True", out.getvalue(), "必须打印授予后的有效状态")

        again = StringIO()
        call_command("grant_publish_perm", "cmd-zhuguan", stdout=again)
        self.assertIn("无需变更", again.getvalue(), "重复授权必须是幂等的")

        self.assertEqual(self.publish(self.version.pk, target="warehouse").status_code, 201)
        rows = TwinScreenPublish.objects.count()
        self.assertEqual(rows, 1)

        revoke_out = StringIO()
        call_command("grant_publish_perm", "cmd-zhuguan", "--revoke", stdout=revoke_out)
        self.assertIn("已撤销", revoke_out.getvalue())

        before = self.pointer_of("warehouse")
        self.assertEqual(self.publish(self.version.pk, target="warehouse").status_code, 403,
                         "撤权之后必须立刻发不出去（不能靠缓存/重启生效）")
        self.assertEqual(TwinScreenPublish.objects.count(), rows, "撤权后的 403 不许写流水")
        self.assertEqual(self.pointer_of("warehouse"), before, "也不许动指针")

    def test_unknown_user_is_command_error(self):
        from io import StringIO

        from django.core.management import CommandError, call_command

        with self.assertRaises(CommandError):
            call_command("grant_publish_perm", "no-such-user", stdout=StringIO())

    def test_grant_twin_perms_includes_the_publish_point(self):
        """ACTIONS 前缀陷阱：`publish_screen` 的前缀是 `publish`，不在 CRUD 四选里。

        不改 ACTIONS 的话，`grant_twin_perms --group 生产主管` 会把 76 项都补上、
        唯独漏掉发布权，而现场会以为"权限已经给过了"——比没给更糟。
        """
        from twin.management.commands.grant_twin_perms import ACTIONS, Command

        self.assertIn("publish", ACTIONS)
        codes = {p.codename for p in Command()._wanted_permissions()}
        self.assertIn("publish_screen", codes)
        self.assertIn("view_twinassetnode", codes)

    def test_grant_twin_perms_refuses_bulk_without_group(self):
        """不带 --group 的写模式必须拒绝：它会连「只读访客」一起补写权限。"""
        from io import StringIO

        from django.core.management import call_command

        err = StringIO()
        with self.assertRaises(SystemExit) as ctx:
            call_command("grant_twin_perms", stdout=StringIO(), stderr=err)
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("--all-groups", err.getvalue())

    def test_grant_twin_perms_all_groups_skips_readonly_roles(self):
        from io import StringIO

        from django.contrib.auth.models import Group
        from django.core.management import call_command

        from dashboard.roles import sync_roles

        sync_roles()
        out = StringIO()
        call_command("grant_twin_perms", "--all-groups", stdout=out)

        self.assertIn("跳过只读角色", out.getvalue())
        readonly = Group.objects.get(name="只读访客")
        self.assertFalse(readonly.permissions.filter(
            codename="view_twinassetnode").exists(),
            "只读访客不许因为一条『补权限』命令拿到写权限")
        self.assertFalse(readonly.permissions.filter(codename="publish_screen").exists())
        # 非只读角色要真的补到（含发布权），否则这条"跳过"等于把大家都跳过了
        supervisor = Group.objects.get(name="生产主管")
        self.assertTrue(supervisor.permissions.filter(codename="publish_screen").exists())


class RootComponentOnPublishTests(PublishTestBase):
    """`root_component`（大屏入口组件）在发布时的三条规则。

    背景（2026-10-31 前端发现）：`/screens/<target>/` 的 POST 会写这个字段，
    而 `/publish/` 原本完全不碰它。于是出现一种**不报错**的坏状态：
    指针指着新版 GLB、入口却还是**上一版**的组件 id —— 大屏加载时缺组件或错位，
    只是"画出来不对"，没有任何异常。

    规则（本类逐条钉住）：
      ① 显式传 `root_component_id` → 用它，且必须属于**本次发布的这一版**；
      ② 没传 + 旧入口属于同一版 → **保留**（"只想换内容"时不该丢入口选择）；
      ③ 没传 + 旧入口属于别的版 → **置空**，并在响应里 `root_component_reset: true`。
    """

    def _component(self, version, comp_id="CNC"):
        from twin.models import TwinAssetComponent
        return TwinAssetComponent.objects.create(
            asset_version=version, name=comp_id, path=f"/site/line/{comp_id}",
            path_hash=(comp_id * 6)[:16], comp_id=comp_id, node_index=1)

    def _point_with_root(self, version, component, target="warehouse"):
        from twin.models import TwinScreenScene
        TwinScreenScene.objects.update_or_create(
            target=target, defaults={"version": version, "root_component": component})

    def test_explicit_root_must_belong_to_the_published_version(self):
        """拿**别的版本**的组件当入口 → 400，且不许落库。"""
        other = self.version_at("v9", code="AS-09")
        foreign = self._component(other, "FOREIGN")

        r = self.publish(self.version.pk, target="warehouse",
                         root_component_id=foreign.pk)
        self.assertEqual(r.status_code, 400, r.content)
        self.assertIn("入口组件不属于该版本", r.json()["detail"])
        self.assert_no_side_effect(target="warehouse", pointer_before=None)

    def test_explicit_root_is_written(self):
        """显式传本版组件 → 指针带上它。"""
        comp = self._component(self.version)
        r = self.publish(self.version.pk, target="warehouse",
                         root_component_id=comp.pk)
        self.assertEqual(r.status_code, 201, r.content)
        pointer = TwinScreenScene.objects.get(target="warehouse")
        self.assertEqual(pointer.root_component_id, comp.pk)

    def test_cross_version_root_is_cleared_and_reported(self):
        """旧入口属于上一版 → 发新版时置空，**并且在响应里说出来**。

        为什么必须报告而不是静默置空：静默的话，用户会以为入口还在，
        直到某天大屏点不进去才发现 —— 而那时没人会怀疑是几个月前一次发布干的。
        """
        old_comp = self._component(self.version, "OLD")
        self._point_with_root(self.version, old_comp)

        new_version = self.version_at("v2", code="AS-02")
        r = self.publish(new_version.pk, target="warehouse")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(r.json().get("root_component_reset"),
                        "跨版本清空入口组件必须在响应里报告")

        pointer = TwinScreenScene.objects.get(target="warehouse")
        self.assertEqual(pointer.version_id, new_version.pk)
        self.assertIsNone(pointer.root_component_id,
                          "旧版的入口组件不能留在新版的指针上")

    def test_same_version_root_is_not_reported_as_reset(self):
        """同一版再发一次（内容没变）→ unchanged，且**不报告**清空。"""
        comp = self._component(self.version)
        self._point_with_root(self.version, comp)

        r = self.publish(self.version.pk, target="warehouse")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertNotIn("root_component_reset", r.json())
        self.assertEqual(TwinScreenScene.objects.get(target="warehouse").root_component_id,
                         comp.pk)


class UnchangedMustNotSwallowRootChangeTests(PublishTestBase):
    """幂等分支不许吞掉"换入口"的意图（2026-10-31 后端实测发现）。

    场景：同一版本已经发布过、指针也在这一版上，但调用方这次**显式传了一个不同的
    `root_component_id`**——它要的是"改入口"。
    若幂等分支直接返回 `unchanged`，结果是：HTTP 200 成功、屏幕没变、
    不写流水、界面没有任何提示。**这正是最难查的一类静默失效**（看着成功，实际没做）。

    处置：发布口只管"发哪一版"；改入口走配置页的选场景接口。
    这里明确 400 + 指路，不假装成功。
    """

    def _component(self, version, comp_id):
        from twin.models import TwinAssetComponent
        return TwinAssetComponent.objects.create(
            asset_version=version, name=comp_id, path=f"/site/{comp_id}",
            path_hash=(comp_id * 6)[:16], comp_id=comp_id, node_index=1)

    def test_same_version_with_different_root_is_rejected_not_silently_ignored(self):
        a = self._component(self.version, "AAAA")
        b = self._component(self.version, "BBBB")

        # 首次发布：带上入口 A（正常 201）
        r1 = self.publish(self.version.pk, target="warehouse", root_component_id=a.pk)
        self.assertEqual(r1.status_code, 201, r1.content)
        self.assertEqual(
            TwinScreenScene.objects.get(target="warehouse").root_component_id, a.pk)

        # 同版本、换成 B → 必须 400 指路，且**指针不许变**
        r2 = self.publish(self.version.pk, target="warehouse", root_component_id=b.pk)
        self.assertEqual(r2.status_code, 400, r2.content)
        self.assertIn("设为该屏场景", r2.json()["detail"])
        self.assertEqual(
            TwinScreenScene.objects.get(target="warehouse").root_component_id, a.pk,
            "被拒的请求不许改动入口组件")
        self.assertEqual(TwinScreenPublish.objects.count(), 1, "被拒的请求不许写流水")

    def test_same_version_same_root_still_unchanged(self):
        """同版本、同入口 → 仍然走 unchanged（别把正常幂等也拦掉）。"""
        a = self._component(self.version, "CCCC")
        self.assertEqual(
            self.publish(self.version.pk, target="warehouse",
                         root_component_id=a.pk).status_code, 201)
        r = self.publish(self.version.pk, target="warehouse", root_component_id=a.pk)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json().get("unchanged"))


class RootComponentResetFlagShapeTests(PublishTestBase):
    """`root_component_reset` 的**形状**契约：只在真置空时出现，其余情况 key 完全缺席。

    口径（team-lead 2026-10-31 定，`89e3b78`/`b397eb6`）：**真值判** ——
    `if (body.root_component_reset)`，`false` 与"key 缺席"都表示"这次没重置"。
    所以这里断言的是**不为真**，不钉"key 必须缺席"：后者会把"显式发 false"
    这个合法形状判死，属于测试比契约更严。
    """

    def component(self, comp_id):
        from twin.models import TwinAssetComponent

        return TwinAssetComponent.objects.create(
            asset_version=self.version, name=comp_id, path=f"/site/{comp_id}",
            path_hash=(comp_id * 4)[:16], comp_id=comp_id, node_index=1)

    def test_plain_first_publish_does_not_report_reset(self):
        r = self.publish(self.version.pk, target="warehouse")
        self.assertEqual(r.status_code, 201)
        # ⚠ 断言"不为真"而不是"key 缺席"：判定口径由 team-lead 2026-10-31 定为**真值判**
        # （`89e3b78` / `b397eb6`），显式发 `false` 是合法形状（"这次没重置"）。
        # 钉"key 必须缺席"会把一个合法的实现选择判死，那是我比契约更严。
        self.assertFalse(r.json().get("root_component_reset"),
                         "没发生置空，就不许报重置")

    def test_unchanged_response_does_not_report_reset(self):
        comp = self.component("FLAG")
        self.assertEqual(self.publish(self.version.pk, target="warehouse",
                                      root_component_id=comp.pk).status_code, 201)
        r = self.publish(self.version.pk, target="warehouse", root_component_id=comp.pk)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["unchanged"])
        self.assertFalse(r.json().get("root_component_reset"),
                         "200 unchanged 不能报重置（前端会提示一次没发生的事）")


class RootComponentJudgementParityTests(PublishTestBase):
    """入口组件判据**只有一份**：两个写入口对同一个非法 id 必须给出同样的状态码与文案。

    为什么这条测试是"抽函数"的验收标准而不是附属品（team-lead 2026-10-31）：
    抽了函数不等于判据只有一份 —— 只要有一处还在自己拼 `get_object_or_404`，
    同一个错误就会又变成两个答案。这里逐条对拍，谁改一边都会红。

    历史：这条分叉曾经真实存在 —— `/screens/` 回 404 `No TwinAssetComponent matches
    the given query.`（Django 英文原文），`/publish/` 回 400 `入口组件不属于该版本`。
    而带 `root_component_id` 的真实调用方是孪生工作台（`twin_workbench.js:393/394`），
    用户真能看到那句英文。
    """

    def foreign_component(self):
        other = self.version_at("v9", code="AS-09")
        from twin.models import TwinAssetComponent

        return TwinAssetComponent.objects.create(
            asset_version=other, name="FOREIGN", path="/site/foreign",
            path_hash="f" * 16, comp_id="FOREIGN", node_index=1)

    def entries(self):
        return (("publish", f"{BASE}/screens/warehouse/publish/"),
                ("screens", f"{BASE}/screens/warehouse/"))

    def test_foreign_root_component_is_400_with_the_same_text_on_both_entries(self):
        foreign = self.foreign_component()
        bodies = {}
        for name, url in self.entries():
            r = self.client.post(url, {"version_id": self.version.pk,
                                       "root_component_id": foreign.pk}, format="json")
            self.assertEqual(r.status_code, 400, f"{name}: {r.content}")
            bodies[name] = r.json()["detail"]
        # 逐字相等，不是"都含某词"：那才叫同一份判据
        self.assertEqual(bodies["publish"], bodies["screens"])
        self.assertEqual(bodies["publish"], "入口组件不属于该版本")
        self.assertEqual(TwinScreenPublish.objects.count(), 0, "被拒的请求不许写流水")

    def test_non_integer_root_component_is_400_with_the_same_text_on_both_entries(self):
        for bad in ("7", True, 1.5, [1]):
            details = {}
            for name, url in self.entries():
                r = self.client.post(url, {"version_id": self.version.pk,
                                           "root_component_id": bad}, format="json")
                self.assertEqual(r.status_code, 400, f"{name} bad={bad!r}: {r.content}")
                details[name] = r.json()["detail"]
            with self.subTest(root_component_id=bad):
                self.assertEqual(details["publish"], details["screens"])
                self.assertEqual(details["publish"], "入口组件ID应为整数")


class PointerOperatorTests(PublishTestBase):
    """`created_by` 只在首次创建时写；后续操作只动 `updated_by`。

    为什么必须钉（team-lead 2026-10-31）：`update_or_create(defaults={'created_by': …})`
    在**更新分支也会写** `created_by`，而 `created_at`（auto_now_add）不会跟着变 ——
    于是出现"3 月建的行、created_by 是 10 月的人"。审计时这种"时间与人不对应"
    最难解释，而且不会报错，只会在某次追责时被当成"有人在改数据"。
    修法：`created_by` 放 `create_defaults`（Django 6.1 支持），更新分支只动 `updated_by`。
    """

    def second_operator(self, username="operator-two"):
        return User.objects.create_superuser(username, email="o2@b.c", password="x")

    def test_created_by_survives_a_second_publish_by_another_user(self):
        first = self.user
        second = self.second_operator()

        self.assertEqual(self.publish(self.version.pk, target="warehouse").status_code, 201)
        pointer = TwinScreenScene.objects.get(target="warehouse")
        self.assertEqual(pointer.created_by_id, first.pk)
        self.assertEqual(pointer.updated_by_id, first.pk)

        newer = self.version_at("v2", code="AS-02")
        self.client.force_login(second)
        self.assertEqual(self.publish(newer.pk, target="warehouse").status_code, 201)

        pointer.refresh_from_db()
        self.assertEqual(pointer.version_id, newer.pk)
        self.assertEqual(pointer.created_by_id, first.pk,
                         "建行人被后来的发布者覆盖了 —— created_at 还是第一次的时间，两者对不上")
        self.assertEqual(pointer.updated_by_id, second.pk, "最后操作人要更新")

    def test_screen_scene_entry_also_keeps_created_by(self):
        """同一个坑两个入口都有，必须一起修（否则从配置页走一趟又覆盖回去）。"""
        first = self.user
        second = self.second_operator("operator-three")

        self.assertEqual(self.client.post(f"{BASE}/screens/warehouse/",
                                          {"version_id": self.version.pk},
                                          format="json").status_code, 200)
        self.client.force_login(second)
        newer = self.version_at("v2", code="AS-03")
        self.assertEqual(self.client.post(f"{BASE}/screens/warehouse/",
                                          {"version_id": newer.pk},
                                          format="json").status_code, 200)

        pointer = TwinScreenScene.objects.get(target="warehouse")
        self.assertEqual(pointer.created_by_id, first.pk)
        self.assertEqual(pointer.updated_by_id, second.pk)
