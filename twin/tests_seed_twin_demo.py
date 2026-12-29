"""`seed_twin_demo` 的可执行守卫（4 条）。

## 为什么要给它写测试
这条命令存在的理由，是"按 README 起完环境，孪生域是空的"—— 一个**只有
亲手走一遍才会发现**的缺陷。而命令本身又是"装库 + 编译 + 发布"三条链拼起来，
中间任何一环写错都不会报错，只会表现为"页面还是空的"。

验收标准就一句：**跑完，大屏指针上得有一版 published 的场景。**
其余三条守的是"别把本来有的东西弄坏"：重复跑不叠加、不覆盖别人发布的内容、
`--no-publish` 真的不发布。

## 为什么 mock 掉两个 install 命令
它们各自有自己的测试（`twin/tests_library.py` 等），这里再装一遍 49 个组件
只是让这条用例慢十秒。场景模板则**必须真装**——被测的正是"从模板草稿编译
出可发布版本"这一段。
"""

from unittest import mock

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase

from twin.models import (TwinAssetVersion, TwinScreenPublish, TwinScreenScene)


class SeedTwinDemoTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        # 模板必须先真装上：编译的对象就是它们
        call_command("twin_install_workshop_templates", verbosity=0)
        cls.admin = User.objects.create_superuser("qa_twin_seed", password="x")

    def _run(self, **kwargs):
        """跑命令，但把两个 install 命令挡掉（模板已在 setUpTestData 装好）。"""
        with mock.patch("twin.management.commands.seed_twin_demo.call_command"):
            call_command("seed_twin_demo", **kwargs)

    def test_rack_motion_is_repeatable_and_only_adds_preview(self):
        from wms.models import Location
        from twin.runtime_views import publishable_versions

        self._run()
        default = TwinScreenScene.objects.get(target="twin").version_id
        before = Location.objects.count()
        self._run(rack_motion=True)
        self._run(rack_motion=True)
        version = publishable_versions().get(asset__code="DEMO-TWIN-ASRS-MOTION")
        params = version.jobs.get(status="succeeded").params
        snapshots = params["asrs_snapshots"]
        self.assertEqual({s["kind"] for s in snapshots.values()}, {"stacker", "multi"})
        self.assertEqual(set(snapshots), {n["id"] for n in params["editor_document"]["nodes"]})
        self.assertEqual(Location.objects.count(), before)
        self.assertEqual(TwinScreenScene.objects.get(target="twin").version_id, default)
        self.assertEqual(TwinScreenPublish.objects.count(), 1)

    def test_publishes_a_playable_scene(self):
        """核心断言：跑完大屏有内容，且是 published 版本。

        为什么必须校验 status：`TwinScreenScene` 只是指针，指向一个
        `status != published` 的版本时，大屏照样空白 —— 而命令本身会报"完成"。
        """
        self._run()
        scene = TwinScreenScene.objects.filter(target="twin").first()
        self.assertIsNotNone(scene, "跑完命令，大屏指针仍为空 —— 页面会是空画布")
        self.assertEqual(scene.version.status, "published",
                         "指针指向的版本不是 published，大屏会当作没有内容")
        self.assertTrue(scene.version.object_key, "版本没有文件 key，前端无从加载")

    def test_screen_version_has_succeeded_job(self):
        """大屏的 `render_url` 依赖 job：没有 succeeded job 就没有渲染地址。"""
        self._run()
        version = TwinScreenScene.objects.get(target="twin").version
        self.assertTrue(
            version.jobs.filter(status="succeeded").exists(),
            "版本没有 succeeded 的转换任务 —— version_row() 里 render_url 会是空串")
        self.assertTrue(version.import_confirmed,
                        "未确认导入的版本在列表里显示「待导入」，看着像没准备好")

    def test_second_run_does_not_add_publish_records(self):
        """幂等：流水是 append-only 的证据，"跑两次两条"会让历史失真。

        版本数用**相对比较**而不是硬编码：模板数与组件库是否被 mock 都会影响它，
        写死一个数字会让这条用例在别人加模板时莫名其妙变红（那种红会被直接注释掉）。
        """
        self._run()
        versions_after_first = TwinAssetVersion.objects.count()
        self.assertEqual(TwinScreenPublish.objects.count(), 1)
        self._run()
        self.assertEqual(TwinScreenPublish.objects.count(), 1,
                         "第二次跑又写了一条发布流水（演示命令被重复执行是常态）")
        self.assertEqual(TwinAssetVersion.objects.count(), versions_after_first,
                         "第二次跑重复编译了同一个场景（应复用 sha256 相同的版本）")

    def test_existing_publish_is_not_overridden_without_force(self):
        """别人发布过的内容，不该被一条演示命令悄悄换掉。"""
        self._run()
        current = TwinScreenScene.objects.get(target="twin").version

        # 模拟"运营已经手动发布了另一版"：自己造一条，不依赖库里恰好有第二个版本
        from twin.models import TwinSceneDraft

        asset = TwinSceneDraft.objects.select_related("asset").first().asset
        other = TwinAssetVersion.objects.create(
            asset=asset, version_no="v99-manual", object_key="qa/other.glb",
            file_sha256="0" * 64, file_size_bytes=1,
            import_confirmed=True, status="published")
        TwinScreenScene.objects.filter(target="twin").update(version=other)

        self._run()
        self.assertEqual(TwinScreenScene.objects.get(target="twin").version_id, other.pk,
                         "没有 --force 却覆盖了已发布的场景")

    def test_no_publish_leaves_screen_untouched(self):
        self._run(no_publish=True)
        self.assertFalse(TwinScreenScene.objects.filter(target="twin").exists(),
                         "--no-publish 仍然写了发布指针")
        self.assertEqual(TwinScreenPublish.objects.count(), 0)
        # 但编译产物要有：否则 --no-publish 就成了"什么都不做"
        self.assertTrue(
            TwinAssetVersion.objects.filter(note__contains="seed_twin_demo").exists(),
            "只装模板不编译 —— --no-publish 仍然应当生成可发布的版本")
