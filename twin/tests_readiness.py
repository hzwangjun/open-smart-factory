"""发布就绪诊断（`GET /api/v1/twin/publish-readiness/`）的测试。

这个文件里**最重要的一条**是 `CrossConsistencyTest`：
它把「诊断说能发」与「下拉里真有」逐版本对拍。没有它，两个接口可以各自
悄悄漂开，而且两边都返回 200 —— 表现只是"照着诊断修完还是空的"。
那正是这个接口要治的病，所以它自己的防复发测试必须在这里。

其余各条对着文件头那三条硬判据：
    1. blockers 为空 ⟺ 出现在 `screen_options` 里（CrossConsistencyTest）
    2. 一个资产只报一版，优先能发的（NewestVersionTest）
    3. 只有 staging 版本的资产仍要出现（StagingAssetTest）
外加：label 必须带实际 job 状态、非法 target → 400、只读角色能 GET、查询数上限。
"""

from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from twin.models import TwinAssetVersion, TwinLightweightJob, TwinModelAsset
from twin.readiness_views import _blockers
from twin.runtime_views import publishable_versions
from twin.tests_base import TwinWorldMixin

BASE = "/api/v1/twin"
URL = f"{BASE}/publish-readiness/"

#: 一条 item 对外的字段集合 —— 恰好这些。加字段必须先改契约（白名单纪律：
#: 少写一个字段会让前端 `undefined`，多写一个会把内部键漏到页面上）。
ITEM_KEYS = {"asset_id", "asset_code", "asset_name", "version_id", "version_no",
             "is_staging", "ready", "is_newest", "note", "job", "blockers"}
BLOCKER_KEYS = {"code", "label", "fix"}
#: item 里 `job` 的字段集合（给「重试 / 取消」按钮用）。
JOB_KEYS = {"id", "status", "status_label", "attempt_count", "error_code",
            "error_message", "stale", "can_retry"}


class ReadinessTestBase(TwinWorldMixin, TestCase):
    """造一整套"每种 blocker 各命中一个"的资产。

    每台资产自带说明（`code` 就是断言用的标签），这样失败信息能直接读出
    "哪一种情况不对"，不用回头数 id。
    """

    def setUp(self):
        self.world = self.make_world()
        self.user = User.objects.create_superuser("readiness-admin", password="x")
        self.client = APIClient()
        self.client.force_login(self.user)
        self.assets = {}
        self._build_fixtures()

    # ---- 造数小工具 ----
    def job(self, version, status, scope="scene", **extra):
        params = {"model_scope": scope} if scope else {}
        return TwinLightweightJob.objects.create(
            asset_version=version, status=status, params=params,
            output_object_key="models/x/out.glb" if status == "succeeded" else "", **extra)

    def asset(self, key, code, *, versions=("v1",), status="published",
              confirmed=True, staging=False, active=True, job_status="succeeded",
              scope="scene", draft=False):
        """一台资产 + 一版（要两版就直接写 `versions=('v1','v2')`）。"""
        asset = self.make_asset(self.world, code=code, versions=versions, status=status)
        asset.is_staging = staging
        asset.is_active = active
        asset.save(update_fields=["is_staging", "is_active"])
        for version in asset.versions.all():
            version.import_confirmed = confirmed
            version.save(update_fields=["import_confirmed"])
            if job_status:
                self.job(version, job_status, scope)
        if draft:
            from twin.models import TwinSceneDraft
            TwinSceneDraft.objects.create(asset=asset, document={"nodes": []})
        self.assets[key] = asset
        return asset

    def _build_fixtures(self):
        # ✅ 唯一一个"什么都对"的资产 —— 交叉一致性测试的对照物
        self.asset("ready", "READY-01")
        # 五条经典 blocker，各自单独命中
        self.asset("draft", "DRAFT-01", status="draft")
        self.asset("unconfirmed", "UNCONF-01", confirmed=False)
        self.asset("jobfailed", "JOBFAIL-01", job_status="failed",
                   status="published")          # 已发布已确认，只差转换
        self.asset("staging", "STAGING-01", staging=True)
        self.asset("kit", "LIB-KENNEY-kit-01")
        # 场景文档缺失（`screen_options` 的第三个 filter，最容易漏的一条）
        self.asset("nodoc", "NODOC-01", scope="device")
        # 资产被归档（实测库里 153 个资产全部命中这一条）
        self.asset("inactive", "INACTIVE-01", active=False)
        # 有编辑器草稿 → 场景文档这一条通过（证明 `asset__editor_draft` 那一支真的被镜像了）
        self.asset("draftdoc", "DRAFTDOC-01", scope="device", draft=True)
        # 一版都没有的资产
        empty = TwinModelAsset.objects.create(code="EMPTY-01", name="空壳资产",
                                             space_zone=self.world.zone_a)
        self.assets["empty"] = empty

    # ---- 断言用 ----
    def readiness(self, target=None):
        url = URL if target is None else f"{URL}?target={target}"
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()["data"]

    def options(self, target="warehouse"):
        r = self.client.get(f"{BASE}/screens/{target}/options/")
        self.assertEqual(r.status_code, 200)
        return r.json()["items"]

    def item_of(self, data, key):
        asset = self.assets[key]
        hit = [it for it in data["items"] if it["asset_id"] == asset.pk]
        self.assertEqual(len(hit), 1, f"{key} 应该恰好出现一次，实际 {len(hit)} 次")
        return hit[0]

    def codes(self, key, data=None):
        data = data if data is not None else self.readiness()
        return [b["code"] for b in self.item_of(data, key)["blockers"]]

    def codes_of_all(self, data=None):
        """整份响应里出现过的所有 blocker code（去重）。"""
        data = data if data is not None else self.readiness()
        return {b["code"] for it in data["items"] for b in it["blockers"]}


class CrossConsistencyTest(ReadinessTestBase):
    """判据 1：`blockers` 为空 ⟺ 这个版本会出现在 `screen_options` 里。

    两段断言，一段比一段严：
      · `test_ready_set_equals_options_set` —— 接口对外的 `ready=true` 集合
        与 `/screens/<target>/options/` 的 version_id 集合**逐个相等**
        （本套数据里每台资产最多一版能发，所以两个集合可以逐元素比）；
      · `test_blockers_empty_iff_in_options_per_version` —— **逐版本**比。
        这条是真正的同源证明：它不看"报了哪一版"（接口一个资产只报一版），
        而是把库里**每一个**版本都过一遍实例判据，再问 `publishable_versions`
        "它在下拉里吗"，两边必须一致。`ready` 集合相等只在"每资产一版能发"
        时成立；逐版本比才在任何数据上都成立。
    """

    def test_ready_set_equals_options_set(self):
        data = self.readiness()
        ready = {it["version_id"] for it in data["items"] if it["ready"]}
        opts = {it["id"] for it in self.options()}
        self.assertEqual(ready, opts,
                         f"诊断说能发的 {sorted(ready)} ≠ 下拉里的 {sorted(opts)}")
        # 本套数据里能发的恰好两台：一堆条件全对的 `ready`，
        # 以及"做过组态草稿"的 `draftdoc`（`asset__editor_draft` 那一支）。
        self.assertEqual(ready, {self.assets["ready"].versions.get().pk,
                                 self.assets["draftdoc"].versions.get().pk})
        self.assertEqual(data["ready_count"], 2)
        # `options_count` 是下拉里的条数：≥ ready_count，且与接口实际返回一致。
        self.assertEqual(data["options_count"], len(opts))
        self.assertLessEqual(data["ready_count"], data["options_count"])

    def test_blockers_empty_iff_in_options_per_version(self):
        current = None          # 本套数据没有 TwinScreenScene 指针
        options_ids = set(publishable_versions("warehouse").values_list("pk", flat=True))
        checked = 0
        for version in (TwinAssetVersion.objects
                        .select_related("asset").prefetch_related("jobs").all()):
            blockers = _blockers(version, asset=version.asset,
                                 current_version_id=current,
                                 has_editor_draft=hasattr(version.asset, "editor_draft"))
            self.assertEqual(not blockers, version.pk in options_ids,
                             f"version={version.pk}（{version.asset.code}）判据不一致："
                             f"blockers={[b['code'] for b in blockers]}，"
                             f"在下拉里={version.pk in options_ids}")
            checked += 1
        # 防止这条测试因为"库里没数据"而空跑变绿
        self.assertGreaterEqual(checked, len(self.assets) - 1,
                                "应该覆盖所有造出来的版本，实际只检查了 {} 个".format(checked))

    def test_target_twin_options_also_matches(self):
        """两个 target 的下拉是同一条 SQL，诊断也必须跟着走。"""
        data = self.readiness("twin")
        ready = {it["version_id"] for it in data["items"] if it["ready"]}
        self.assertEqual(ready, {it["id"] for it in self.options("twin")})
        self.assertEqual(data["target"], "twin")


class BlockerDetailTest(ReadinessTestBase):
    """每条 blocker 的文案 —— 这些字是直接给现场看的，改它们等于改产品。"""

    def test_ready_item_has_no_blockers(self):
        item = self.item_of(self.readiness(), "ready")
        self.assertTrue(item["ready"])
        self.assertEqual(item["blockers"], [])
        self.assertEqual(set(item), ITEM_KEYS)

    def test_not_published_carries_actual_status(self):
        item = self.item_of(self.readiness(), "draft")
        codes = [b["code"] for b in item["blockers"]]
        self.assertIn("not_published", codes)
        blocker = next(b for b in item["blockers"] if b["code"] == "not_published")
        self.assertEqual(set(blocker), BLOCKER_KEYS)
        self.assertIn("草稿", blocker["label"])        # `get_status_display()` 的实际值
        self.assertIn("审核发布", blocker["fix"])

    def test_not_confirmed(self):
        blocker = next(b for b in self.item_of(self.readiness(), "unconfirmed")["blockers"]
                       if b["code"] == "not_confirmed")
        self.assertEqual(blocker["label"], "未确认导入")
        self.assertIn("确认导入", blocker["fix"])

    def test_job_queued_label_says_queued_and_hints_worker(self):
        self.asset("queued", "QUEUED-01", job_status="queued")
        blocker = next(b for b in self.item_of(self.readiness(), "queued")["blockers"]
                       if b["code"] == "job_not_succeeded")
        self.assertIn("排队", blocker["label"])          # 实际状态，不是笼统的"未成功"
        self.assertIn("twin_worker", blocker["fix"])

    def test_job_queued_too_long_names_the_real_cause(self):
        """排队超过 `QUEUE_STALE_SECONDS` → 文案必须直指"转换服务没启动"。"""
        asset = self.asset("stale", "STALE-01", job_status=None)
        version = asset.versions.get()
        job = self.job(version, "queued")
        TwinLightweightJob.objects.filter(pk=job.pk).update(
            queued_at=timezone.now() - timezone.timedelta(hours=1))
        blocker = next(b for b in self.item_of(self.readiness(), "stale")["blockers"]
                       if b["code"] == "job_not_succeeded")
        self.assertIn("没人领", blocker["label"])
        self.assertIn("twin_worker", blocker["fix"])

    def test_job_running_label_says_running(self):
        self.asset("running", "RUNNING-01", job_status="running")
        blocker = next(b for b in self.item_of(self.readiness(), "running")["blockers"]
                       if b["code"] == "job_not_succeeded")
        self.assertIn("进行中", blocker["label"])
        self.assertIn("等", blocker["fix"])

    def test_job_failed_label_says_failed_and_fix_points_to_retry(self):
        blocker = next(b for b in self.item_of(self.readiness(), "jobfailed")["blockers"]
                       if b["code"] == "job_not_succeeded")
        self.assertIn("失败", blocker["label"])
        self.assertIn("重试", blocker["fix"])

    def test_job_missing_says_no_conversion_record(self):
        """没有 job ≠ 转换失败：两者要点的按钮不同（一个是重传，一个是重试）。"""
        self.asset("nojob", "NOJOB-01", job_status=None)
        blocker = next(b for b in self.item_of(self.readiness(), "nojob")["blockers"]
                       if b["code"] == "job_not_succeeded")
        self.assertIn("没有转换记录", blocker["label"])

    def test_failed_job_with_error_message_quotes_the_reason(self):
        asset = self.asset("errmsg", "ERRMSG-01", job_status=None)
        self.job(asset.versions.get(), "failed", error_message="几何解析失败：缺少 POSITION 属性")
        blocker = next(b for b in self.item_of(self.readiness(), "errmsg")["blockers"]
                       if b["code"] == "job_not_succeeded")
        self.assertIn("几何解析失败", blocker["fix"])

    def test_staging_kit_inactive_and_document_blockers(self):
        data = self.readiness()
        self.assertEqual(self.codes("staging", data), ["is_staging"])
        self.assertEqual(self.codes("kit", data), ["is_kit"])
        self.assertEqual(self.codes("inactive", data), ["asset_inactive"])
        self.assertEqual(self.codes("nodoc", data), ["no_scene_document"])
        self.assertEqual(self.codes("draftdoc", data), [])   # 有编辑器草稿 → 场景这一条通过

    def test_kit_prefix_is_the_same_constant_as_screen_options(self):
        """`LIB-KENNEY-` 的字面量只许出现在 `runtime_views` 里一处。"""
        from twin.runtime_views import KIT_CODE_PREFIX
        self.assertEqual(KIT_CODE_PREFIX, "LIB-KENNEY-")
        self.assertTrue(self.assets["kit"].code.startswith(KIT_CODE_PREFIX))

    def test_empty_asset_is_listed_with_no_version(self):
        item = self.item_of(self.readiness(), "empty")
        self.assertIsNone(item["version_id"])
        self.assertEqual(item["version_no"], "")
        self.assertFalse(item["ready"])
        self.assertEqual([b["code"] for b in item["blockers"]], ["no_version"])


class StagingAssetTest(ReadinessTestBase):
    """判据 3：staging 不刷屏，但"只有 staging 版本"的资产不许消失。"""

    def test_staging_only_asset_still_appears(self):
        data = self.readiness()
        item = self.item_of(data, "staging")
        self.assertTrue(item["is_staging"])
        self.assertIn("is_staging", [b["code"] for b in item["blockers"]])
        # 而且它确实**不在**下拉里（否则这条 blocker 就是假的）
        self.assertNotIn(item["version_id"], {o["id"] for o in self.options()})

    def test_staging_asset_with_a_formal_version_reports_the_formal_one(self):
        """同一台资产既有 staging 版又有正式版时，报正式的那一版（不然用户以为没救）。"""
        asset = self.assets["staging"]
        asset.is_staging = False
        asset.save(update_fields=["is_staging"])
        formal = TwinAssetVersion.objects.create(
            asset=asset, version_no="v2", status="published", import_confirmed=True,
            file_sha256="f" * 64, published_at=timezone.now())
        self.job(formal, "succeeded")
        item = self.item_of(self.readiness(), "staging")
        self.assertEqual(item["version_id"], formal.pk)
        self.assertTrue(item["ready"])


class JobPayloadTest(ReadinessTestBase):
    """item 里的 `job` —— 抽屉/资产页的「重试 / 取消」按钮就靠它。

    为什么值得一整类测试：没有它，**别人上传的失败任务**在页面上只能显示一句
    fix、点不了重试（用户得先去查上传者是谁）。而 `can_retry` 如果由前端自己按
    status 猜，迟早出现"按钮亮着、点下去 400"。
    """

    def make_jobbed(self, key, code, status, attempt_count=1, **extra):
        asset = self.asset(key, code, job_status=None)
        version = asset.versions.get()
        job = self.job(version, status, **extra)
        TwinLightweightJob.objects.filter(pk=job.pk).update(attempt_count=attempt_count)
        job.refresh_from_db()
        return job

    def test_job_shape_is_whitelisted(self):
        job = self.make_jobbed("jfail", "JFAIL-01", "failed", error_message="几何解析失败")
        payload = self.item_of(self.readiness(), "jfail")["job"]
        self.assertEqual(set(payload), JOB_KEYS)
        self.assertEqual(payload["id"], job.pk)
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["status_label"], "失败")
        self.assertIn("几何解析失败", payload["error_message"])

    def test_job_id_is_the_same_job_the_label_describes(self):
        """label 说"当前：失败"，`job.id` 就必须是那个失败的任务。

        两个字段各指一个任务 = 用户点「重试」重跑的不是他看到的那个。
        """
        asset = self.asset("jtwo", "JTWO-01", job_status=None)
        version = asset.versions.get()
        older = TwinLightweightJob.objects.create(asset_version=version, status="cancelled")
        newer = self.job(version, "failed", error_message="boom")
        self.assertLess(older.pk, newer.pk)          # older 是更早的那一条
        item = self.item_of(self.readiness(), "jtwo")
        blocker = next(b for b in item["blockers"] if b["code"] == "job_not_succeeded")
        self.assertIn("失败", blocker["label"])      # label 描述的是 newer
        self.assertEqual(item["job"]["id"], newer.pk)

    def test_no_version_and_no_job_give_null(self):
        self.assertIsNone(self.item_of(self.readiness(), "empty")["job"])
        self.asset("njob", "NJOBS-01", job_status=None)
        self.assertIsNone(self.item_of(self.readiness(), "njob")["job"])

    def test_stale_flag_matches_queue_age(self):
        asset = self.asset("qold", "QOLD-01", job_status=None)
        job = self.job(asset.versions.get(), "queued")
        self.assertFalse(self.item_of(self.readiness(), "qold")["job"]["stale"])
        TwinLightweightJob.objects.filter(pk=job.pk).update(
            queued_at=timezone.now() - timezone.timedelta(hours=1))
        self.assertTrue(self.item_of(self.readiness(), "qold")["job"]["stale"])

    def test_can_retry_agrees_with_the_real_retry_endpoint(self):
        """`can_retry` 与 `POST /jobs/<id>/retry/` 的实际结果逐条对拍。

        这是 `can_retry` 唯一的真源校验：判据在 `runtime_views.job_action`
        （`failed`/`cancelled` 且 `attempt_count < MAX_JOB_ATTEMPTS`），
        前端和后端各写一份必然漂，而漂了表现为"按钮亮着、点下去 400"。
        """
        cases = [("c-failed", "CRETRY-FAILED", "failed", 1, True),
                 ("c-maxed", "CRETRY-MAXED", "failed", 3, False),
                 ("c-cancel", "CRETRY-CANCEL", "cancelled", 1, True),
                 ("c-queued", "CRETRY-QUEUED", "queued", 1, False),
                 ("c-running", "CRETRY-RUNNING", "running", 1, False),
                 ("c-ok", "CRETRY-OK", "succeeded", 1, False)]
        jobs = {key: self.make_jobbed(key, code, status, attempt)
                for key, code, status, attempt, _ in cases}
        data = self.readiness()
        for key, _code, _status, _attempt, expected in cases:
            item = self.item_of(data, key)
            self.assertEqual(item["job"]["can_retry"], expected,
                             f"{key}: can_retry 应为 {expected}")
            r = self.client.post(f"{BASE}/jobs/{jobs[key].pk}/retry/")
            got = r.status_code == 200
            self.assertEqual(got, expected,
                             f"{key}: 接口实际 {'允许' if got else '拒绝'}重试"
                             f"（{r.status_code}），与 can_retry={expected} 不一致")


class BlockerCodeContractTest(ReadinessTestBase):
    """`blockers[].code` 是对外契约 —— 改名会让前端按钮**静默消失**。

    抽屉（`research-asset-drawer`）按 code 决定显示哪个按钮：
    `not_confirmed` → 确认导入 / `not_published` → 审核发布 /
    `job_not_succeeded` → 重试·取消，其余只显示 label+fix。
    改一个 code 的名字不报错，只是那行没有按钮了。所以这里钉死：
      · 实际发出的 code 必须全部在 `BLOCKER_CODES` 里（新增必须先登记）；
      · `BLOCKER_CODES` 里除内部兜底的 `judgement_mismatch` 外，每一种都要被
        本套 Fixture **真的触发过一次**（登记了却没人产生 = 前端写了死代码）。
    """

    def test_every_emitted_code_is_registered(self):
        from twin.readiness_views import BLOCKER_CODES
        emitted = self.codes_of_all()
        self.assertEqual(emitted - set(BLOCKER_CODES), set(),
                         "出现了没登记的 blocker code —— 前端不会有对应按钮")
        self.assertEqual(len(BLOCKER_CODES), len(set(BLOCKER_CODES)), "BLOCKER_CODES 有重复")

    def test_every_registered_code_is_actually_reachable(self):
        """登记了就要能被触发，否则前端那段映射是死代码（也不会有人发现）。"""
        from twin.readiness_views import BLOCKER_CODES
        unreachable = set(BLOCKER_CODES) - self.codes_of_all()
        self.assertEqual(unreachable, {"judgement_mismatch"},
                         f"这些 code 登记了但本套数据没触发：{sorted(unreachable)}"
                         "（judgement_mismatch 是内部矛盾兜底，正常情况下本来就发不出）")

    def test_frontend_used_codes_still_exist(self):
        """抽屉已经按这三个 code 接好了按钮 —— 改名必须先改前端，不能只改后端。"""
        from twin.readiness_views import BLOCKER_CODES
        for code in ("not_confirmed", "not_published", "job_not_succeeded"):
            self.assertIn(code, BLOCKER_CODES)
            self.assertIn(code, self.codes_of_all())


class NewestVersionTest(ReadinessTestBase):
    """判据 2：一个资产只报一版 —— 能发的优先，并说明"更新的那版差在哪"。"""

    def test_reports_older_publishable_version_and_explains_newer_one(self):
        asset = self.asset("multi", "MULTI-01", versions=("v1", "v2"),
                           status="published", confirmed=True)
        old, new = list(asset.versions.order_by("id"))
        # 新的那版被否掉：未确认导入。旧的仍能发。
        new.import_confirmed = False
        new.save(update_fields=["import_confirmed"])
        item = self.item_of(self.readiness(), "multi")
        self.assertEqual(item["version_id"], old.pk)
        self.assertTrue(item["ready"])
        self.assertFalse(item["is_newest"])
        self.assertIn("v2", item["note"])
        self.assertIn("v1", item["note"])

    def test_both_publishable_reports_only_the_newest(self):
        asset = self.asset("twoready", "TWOREADY-01", versions=("v1", "v2"))
        new = asset.versions.order_by("-id").first()
        data = self.readiness()
        item = self.item_of(data, "twoready")
        self.assertEqual(item["version_id"], new.pk)
        self.assertTrue(item["is_newest"])
        self.assertEqual(item["note"], "")
        # 下拉里两版都在，诊断只报一版 —— 这是**设计**（判据 2），不是漏报。
        self.assertIn(new.pk, {o["id"] for o in self.options()})
        # 所以 options_count 比 ready_count 多 1；把它下发出来就是为了让这件事**看得见**，
        # 不然前端只能看到"诊断 3 条、下拉 4 条"然后怀疑哪个数字错了。
        self.assertEqual(data["options_count"], data["ready_count"] + 1)

    def test_newest_blocked_and_older_also_blocked_reports_newest(self):
        asset = self.asset("allready-blocked", "ALLBAD-01", versions=("v1", "v2"),
                           confirmed=True)
        for version in asset.versions.all():
            version.import_confirmed = False
            version.save(update_fields=["import_confirmed"])
        item = self.item_of(self.readiness(), "allready-blocked")
        self.assertTrue(item["is_newest"])
        self.assertEqual(item["blockers"][0]["code"], "not_confirmed")


class ContractTest(ReadinessTestBase):
    """信封 / target 白名单 / 权限 / 字段集合。"""

    def test_envelope_and_shape(self):
        r = self.client.get(URL)
        body = r.json()
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["message"], "ok")
        data = body["data"]
        self.assertEqual(set(data), {"target", "ready_count", "options_count", "items", "note"})
        self.assertEqual(data["target"], "warehouse")     # 默认值
        self.assertTrue(data["note"])
        self.assertTrue(all(set(it) == ITEM_KEYS for it in data["items"]))

    def test_illegal_target_is_400_not_silently_warehouse(self):
        """静默改写参数 = 把 warehouse 的答案贴给 twin 的页面，两屏判据不同。"""
        for bad in ("screenn", "WAREHOUSE", "twin ", "1", "warehouse,twin"):
            r = self.client.get(f"{URL}?target={bad}")
            self.assertEqual(r.status_code, 400, f"target={bad!r} 应该 400，实际 {r.status_code}")
            self.assertIn("target", r.json()["detail"])

    def test_empty_target_means_default(self):
        """`?target=` 空串按"没传"处理（前端拼参数时空值很常见），不是 400。

        这条与上一条一起把边界钉死：**空**是"没指定"，**别的值**是"指定错了"。
        """
        r = self.client.get(f"{URL}?target=")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["data"]["target"], "warehouse")

    def test_readonly_role_can_get(self):
        """只读角色要能看诊断（它是**读**接口），否则现场最需要它的人打不开。"""
        from dashboard.roles import sync_roles
        sync_roles()
        reader = User.objects.create_user("readiness-guest", password="x", is_staff=True)
        reader.groups.add(Group.objects.get(name="只读访客"))
        client = APIClient()
        client.force_login(reader)
        cache.clear()
        r = client.get(URL)
        self.assertEqual(r.status_code, 200, r.content[:300])
        data = r.json()["data"]
        self.assertGreater(len(data["items"]), 0)
        self.assertTrue(all(set(it) == ITEM_KEYS for it in data["items"]))
        # 只读角色**不许**因为调这个接口就拿到写权限：它照旧不能发版。
        w = client.post(f"{BASE}/screens/warehouse/publish/",
                        {"version_id": data["items"][0]["version_id"]}, format="json")
        self.assertEqual(w.status_code, 403)

    def test_anonymous_is_401(self):
        r = APIClient().get(URL)
        self.assertIn(r.status_code, (401, 403))


class QueryBudgetTest(ReadinessTestBase):
    """不许 N+1：查询数与资产数/版本数无关。

    实测 7 条 = 本接口自己的 **5 条** + 测试用客户端的 2 条鉴权查询：
        1. django_session                      ← 鉴权（生产里同样存在）
        2. auth_user                           ← 鉴权
        3. twin_twinscreenscene（当前指针）      ┐
        4. twin_asset_version（可发布 pk 集合）  │ 本接口
        5. twin_model_asset（+ editor_draft）   │ 5 条，与数量无关
        6. twin_asset_version（全部版本+资产）   │
        7. twin_lightweight_job（prefetch）     ┘

    上限给 10 是留余量的**上限**，不是"目标"：一旦有人在循环里访问
    `asset.versions` / `version.jobs` / `asset.editor_draft`，153 个资产就会
    变成 153+ 条，这里会立刻红 —— 而 N+1 在开发库上只慢一点，**不会报错**。
    """

    #: 实测值。改这个数之前先回答"多出来的那条是干什么的"。
    EXPECTED_QUERIES = 7

    def test_query_count_is_flat_in_asset_count(self):
        # 先热一次（会话、权限缓存等一次性查询不算进稳态）
        self.client.get(URL)
        # `assertNumQueries` 断言的是**精确相等**（不是"不超过"）：
        # 少一条（有人把 prefetch 删了）和多一条（N+1）都要在这里停下。
        with self.assertNumQueries(self.EXPECTED_QUERIES):
            self.client.get(URL)

    def test_query_count_does_not_grow_with_more_assets(self):
        before = len(self.assets)
        for i in range(12):
            self.asset(f"bulk{i}", f"BULK-{i:03d}")
        self.assertGreater(len(self.assets), before)
        with self.assertNumQueries(self.EXPECTED_QUERIES):
            self.client.get(URL)
