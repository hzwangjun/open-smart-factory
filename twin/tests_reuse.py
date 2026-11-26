"""跨资产内容复用 + 产物可加载性校验的测试（2026-10-28）。

两个被测点，各有一句话的判据：
  ① **跨资产内容复用**：同一份源文件 + 同一套转换参数 + 同一版转换器 ⇒
     第二个资产上传时**不允许再排队转一遍**，直接复用已有产物；任一判据不同就不许复用。
  ② **产物可加载性校验**：`inspect_glb` 说 ok 的文件，`trimesh` 还得真的能解出三角形 ——
     BIN 被截断的文件前一道过、后一道必须失败，且失败信息要能看懂。

写法约定（照 `tests_deletion.py`）：
  · 造数用 `TwinWorldMixin`；
  · 每个用例自己建 `MEDIA_ROOT` 临时目录 —— 复用的判据里有一条是"产物文件在不在盘上"，
    所以测试必须能自己控制磁盘，绝不能读真实 `media/`；
  · 断言只断"用户/下游看得见的东西"（job 状态、版本状态、render key、组件数），
    不断实现细节（不断 `find_reusable` 里的 SQL 形状）。

关于"哪些用例用真实转换"：
  用例 1、2 走**真的** `process_job`（真的起子进程跑 conversion.py）——
  复用最关键的那条断言是"第二次不再转换"，它只有在第一次真的转过的前提下才有意义。
  用例 3、5 要覆盖的情况（转换器版本不同 / 产物文件被清掉）**无法用真转换复现**
  （真转换永远写当前版本号、永远把文件写到盘上），所以那两条用"数据库行 + 磁盘文件"
  分开造的手法，见 `fabricate` 的注释。
"""
import hashlib
import json
import struct
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

import trimesh
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.exceptions import ValidationError

from . import conversion, storage
from .glb_inspect import inspect_glb
from .import_service import (
    REUSE_CONVERTER_VERSION,
    assert_glb_loads,
    find_reusable,
    fingerprint_params,
    process_job,
    report_converter_version,
    upload_model,
)
from .models import TwinAssetVersion, TwinLightweightJob, TwinModelAsset
from .tests_base import TwinWorldMixin


# ==================== 造数小工具 ====================

def box_stl():
    """一份**真的能被转换**的源文件：12 个三角形的盒子，导出成 STL（约几 KB）。"""
    return trimesh.creation.box().export(file_type='stl')


def sphere_stl():
    """另一份内容（用来当"不同的文件"）：sha 必然与 `box_stl()` 不同。"""
    return trimesh.creation.icosphere().export(file_type='stl')


def render_key(version):
    """这个版本**实际会被前端加载**的那个存储键。

    ⚠ `TwinAssetVersion` 上**没有** `render_key` 这个字段或属性 ——
      它只是 `twin/models.py` 里写明的派生口径："取该版本最新 succeeded 任务的
      `output_object_key`，没有就回退 `object_key`"。
      这里照 `runtime_views.version_file()` 用的**同一句查询**取，
      测试才是在验真实契约，而不是验我另发明的一个字段。
    """
    job = version.jobs.filter(status='succeeded').order_by('-id').first()
    return job.output_object_key if job else version.object_key


def truncated_glb():
    """造一个"JSON 头完全合法、BIN 块被截断"的 GLB。

    这正是现实里最容易发生的一种坏产物：转换进程写完头与 JSON 之后被 kill /
    磁盘满 / 网络盘掉了，BIN 只落了一半。它的特点是：
      · `inspect_glb`（只读头 + JSON）认为**一切正常**：面数 1、体积很小、头对得上；
      · 真的去解码 BIN 时炸掉。
    所以它同时也是"两道校验分工"的证据：前一道过、后一道必须拦下。

    ⚠ 头里的 `length` 必须等于文件实际长度 —— 否则 `inspect_glb` 会先以
      "不是完整 GLB 2.0" 拒掉，这条用例就测不到 BIN 那一层了。
    """
    document = {
        'asset': {'version': '2.0'},
        'scene': 0,
        'scenes': [{'nodes': [0]}],
        'nodes': [{'mesh': 0, 'name': '盒体'}],
        'meshes': [{'primitives': [{'attributes': {'POSITION': 0}, 'indices': 1}]}],
        'accessors': [
            # 声明"3 个顶点"：inspect_glb 按 count 数，会算出 1 个三角形
            {'bufferView': 0, 'componentType': 5126, 'count': 3, 'type': 'VEC3',
             'min': [0, 0, 0], 'max': [1, 1, 1]},
            {'bufferView': 1, 'componentType': 5123, 'count': 3, 'type': 'SCALAR'},
        ],
        # 声明"顶点 36 字节 + 索引 6 字节 = 42 字节"，实际只给 8 字节
        'bufferViews': [
            {'buffer': 0, 'byteOffset': 0, 'byteLength': 36},
            {'buffer': 0, 'byteOffset': 36, 'byteLength': 6},
        ],
        'buffers': [{'byteLength': 42}],
    }
    chunk = json.dumps(document).encode('utf-8')
    chunk += b' ' * ((4 - len(chunk) % 4) % 4)      # JSON 块要按 4 字节对齐
    binary = b'\x00' * 8                             # ← 截断的 BIN（声明 42，实际 8）
    total = 12 + 8 + len(chunk) + 8 + len(binary)
    return b''.join([
        struct.pack('<III', 0x46546C67, 2, total),   # magic 'glTF' + version 2 + 总长
        struct.pack('<II', len(chunk), 0x4E4F534A), chunk,   # JSON 块
        struct.pack('<II', len(binary), 0x004E4942), binary,  # BIN 块（被截断）
    ])


class ReuseTestBase(TwinWorldMixin, TestCase):
    """共用的夹具：临时 MEDIA_ROOT + 两个空资产（来源 / 目标）+ 一个管理员。"""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        override = override_settings(MEDIA_ROOT=self.folder.name)
        override.enable()
        self.addCleanup(override.disable)
        self.world = self.make_world()
        self.user = get_user_model().objects.create_superuser('reuse-admin', password='test')
        # 两个资产刻意都是"空的新资产"：复用的场景就是"同一个通用件挂到第二台设备上"。
        self.source = TwinModelAsset.objects.create(code='SRC-01', name='来源资产')
        self.target = TwinModelAsset.objects.create(code='DST-01', name='目标资产')

    # ---------- 走真实的 upload_model（不是走 HTTP，避免把权限/序列化混进来）----------
    def upload(self, asset, content, version_no='v1', **params):
        uploaded = SimpleUploadedFile('part.stl', content)
        return upload_model(asset, uploaded, version_no, self.user, params)

    # ---------- 造一条"看起来刚转换成功"的版本 + job（不跑转换器）----------
    def fabricate(self, asset, content, *, converter_version=REUSE_CONVERTER_VERSION,
                  keep_file=True, version_no='v1'):
        """造一个"账面已转换成功"的版本，用于覆盖真转换复现不了的情况。

        为什么必须造假数据：`converter_version` 不同、产物文件已被清理这两件事，
        真的跑一遍 `process_job` 是永远造不出来的（它永远写当前版本号、
        永远把文件写到盘上）。而这两件事恰恰是复用最危险的两种误命中来源。

        造法与 `twin_install_library.py` 一致：直接写一条 `status='succeeded'` 的 job 行。
        """
        sha = hashlib.sha256(content).hexdigest()
        source_key = storage.object_key_for(sha, '.glb')
        scratch = Path(self.folder.name) / 'fabricated-source.bin'
        scratch.write_bytes(content)
        storage.save_file(scratch, source_key)      # 源文件先落盘（upload_model 会幂等命中）

        report = {
            'in_triangles': 12, 'out_triangles': 12, 'vertices': 8, 'meshes': 1,
            'bbox_mm': [100, 200, 300], 'source_format': 'stl',
            'components': [{'name': '盒体', 'path': '/盒体', 'node_index': 0,
                            'parent_index': None, 'is_mesh': True, 'mesh_index': 0}],
            'converter_version': converter_version,
        }
        # 产物另存一份（内容用固定前缀算 hash，保证它和源文件的 key 不同）
        out_key = storage.object_key_for(hashlib.sha256(b'out/' + content).hexdigest(), '.glb')
        if keep_file:
            out = Path(self.folder.name) / 'fabricated-output.glb'
            out.write_bytes(trimesh.creation.box().export(file_type='glb'))
            storage.save_file(out, out_key)

        version = TwinAssetVersion.objects.create(
            asset=asset, version_no=version_no, object_key=source_key,
            file_sha256=sha, file_size_bytes=len(content), import_confirmed=True,
            status='pending_review', triangle_count=12, vertex_count=8, mesh_count=1,
            bbox_x=100, bbox_y=200, bbox_z=300)
        TwinLightweightJob.objects.create(
            asset_version=version, status='succeeded', triggered_by='upload',
            output_object_key=out_key, in_triangles=12, out_triangles=12,
            started_at=version.created_at, finished_at=version.created_at,
            params={**fingerprint_params(), 'source_ext': 'stl', 'report': report})
        return version


# ==================== ① 跨资产内容复用 ====================

class CrossAssetReuseTests(ReuseTestBase):
    def test_same_content_on_another_asset_reuses_without_queuing(self):
        """核心用例：第二个资产上传同一份文件 → 不排队、直接拿到同一份产物。"""
        # ---- 第一步：来源资产上真的转一次（整个文件里唯一一次真转换）----
        version_a, job_a = self.upload(self.source, box_stl())
        self.assertEqual(job_a.status, 'queued')
        self.assertTrue(process_job(job_a.id),
                        TwinLightweightJob.objects.get(pk=job_a.id).error_message)
        version_a.refresh_from_db()
        key_a = render_key(version_a)
        self.assertEqual(version_a.status, 'pending_review')

        queued_before = TwinLightweightJob.objects.filter(status='queued').count()

        # ---- 第二步：同一份字节挂到另一个资产 ----
        version_b, job_b = self.upload(self.target, box_stl())

        # 判据一：**没有再产生排队任务**（否则 worker 会把它领走再转一遍，
        # 而且两个 queued 会撞同一个 output_object_key）。
        self.assertEqual(TwinLightweightJob.objects.filter(status='queued').count(), queued_before)
        self.assertFalse(TwinLightweightJob.objects.filter(asset_version=version_b,
                                                           status='queued').exists())
        self.assertEqual(job_b.status, 'succeeded')
        # `triggered_by` 必须是**单独一档** 'reuse'，不能混进 'upload'：
        # 这一列是"客户自助 ≤5 分钟"这条验收的唯一证据来源，复用几乎不耗时，
        # 混进 upload 会让耗时分母里混进一堆 0.02 秒的记录，P95 就失真了。
        # 下面第二句顺带证明枚举值真的落成字符串（不是把枚举成员塞进库里），
        # 第三句证明界面上显示的是中文 —— 复用这件事要能被现场看懂。
        stored = TwinLightweightJob.objects.get(pk=job_b.id)
        self.assertEqual(stored.triggered_by, 'reuse')
        self.assertEqual(stored.get_triggered_by_display(), '复用已有产物')

        # 判据二：版本状态与"转换成功"一致（待审，不是转码中）。
        version_b.refresh_from_db()
        self.assertEqual(version_b.status, 'pending_review')

        # 判据三：几何指标与来源完全一致（不是靠默认值 0 混过去的）。
        self.assertEqual(version_b.triangle_count, version_a.triangle_count)
        self.assertGreater(version_b.triangle_count, 0)
        self.assertEqual((version_b.bbox_x, version_b.bbox_y, version_b.bbox_z),
                         (version_a.bbox_x, version_a.bbox_y, version_a.bbox_z))
        self.assertEqual(version_b.vertex_count, version_a.vertex_count)
        self.assertEqual(version_b.mesh_count, version_a.mesh_count)

        # 判据四：前端实际加载的文件就是来源那份产物。
        self.assertEqual(render_key(version_b), key_a)
        self.assertTrue(storage.exists(key_a))

        # 判据五：组件按**这一版**重建（数量一致），但 comp_id 必须是这一版自己的锚点
        #        —— 锚点里带 asset_id，照抄来源行会把绑定指到别的资产上。
        self.assertEqual(version_b.components.count(), version_a.components.count())
        self.assertGreater(version_b.components.count(), 0)
        self.assertFalse(set(version_b.components.values_list('comp_id', flat=True))
                         & set(version_a.components.values_list('comp_id', flat=True)))

        # 判据六：复用来源留了痕（发生争议时能查到"这份产物是从哪一版来的"）。
        self.assertEqual(job_b.params['reused_from_version'], version_a.id)
        self.assertEqual(job_b.params['report']['converter_version'], REUSE_CONVERTER_VERSION)
        self.assertTrue(job_b.reuse_info['reused'])
        self.assertGreaterEqual(job_b.reuse_info['saved_seconds'], 0)

        # 判据七：这次上传仍然占用了**自己的**源文件 key（源文件按 sha 存，不是引用别人的行）。
        self.assertTrue(storage.exists(version_b.object_key))

    def test_different_face_budget_is_not_reused(self):
        """只改 `target_triangles` 一项 → 产物精度不同，必须重转。"""
        version_a, job_a = self.upload(self.source, box_stl(), target_triangles=20000)
        self.assertTrue(process_job(job_a.id),
                        TwinLightweightJob.objects.get(pk=job_a.id).error_message)
        sha = version_a.file_sha256

        # 正向对照：参数填**一致**时命中（否则下面的"未命中"可能只是别处没满足，
        # 这条负向用例就白测了）。
        self.assertIsNotNone(find_reusable(sha, fingerprint_params(target_triangles=20000)))
        # 本次要证明的：面数预算不同 ⇒ 不命中。
        self.assertIsNone(find_reusable(sha, fingerprint_params(target_triangles=30000)))

        queued_before = TwinLightweightJob.objects.filter(status='queued').count()
        version_b, job_b = self.upload(self.target, box_stl())      # 默认 30000
        self.assertEqual(job_b.status, 'queued')
        self.assertEqual(TwinLightweightJob.objects.filter(status='queued').count(),
                         queued_before + 1)
        version_b.refresh_from_db()
        self.assertEqual(version_b.status, 'transcoding')

    def test_converter_version_mismatch_is_not_reused(self):
        """来源产物的转换器版本不是当前版本 → 几何口径可能不同，必须重转。"""
        content = box_stl()
        stale = self.fabricate(self.source, content, converter_version=0)
        sha = stale.file_sha256
        self.assertIsNone(find_reusable(sha, fingerprint_params()))

        version, job = self.upload(self.target, content)
        self.assertEqual(job.status, 'queued')
        self.assertFalse(job.reuse_info['reused'])

    def test_matching_converter_version_is_reused(self):
        """对照用例：同一个假来源，版本号对得上就必须命中。

        没有这一条，上面那条"版本号不符就不复用"可能是别的原因导致的假绿。
        """
        source = self.fabricate(self.source, box_stl())
        hit = find_reusable(source.file_sha256, fingerprint_params())
        self.assertIsNotNone(hit)
        self.assertEqual(hit.asset_version_id, source.id)

    # ---------- 转换器口径闸门（2026-10-28 原点归一 1 → 2 之后加的）----------

    def test_reported_converter_version_is_stored_as_reported(self):
        """落库的版本号必须**等于转换器报的**，不许被复用口径的常量覆盖成别的值。

        为什么这条要单独测：`REUSE_CONVERTER_VERSION` 与 `conversion.CONVERTER_VERSION`
        是**两个独立的数**（刻意不互相赋值，好让漂移能被断言抓住）。
        一旦哪天代码写成 `'report': {**report, 'converter_version': REUSE_CONVERTER_VERSION}`，
        转换器报 2、落库记 1（或反过来），复用判断就永远错位 —— 而且不报错。
        """
        version, job = self.upload(self.source, box_stl())
        self.assertTrue(process_job(job.id),
                        TwinLightweightJob.objects.get(pk=job.id).error_message)
        job.refresh_from_db()
        stored = job.params['report']['converter_version']
        # ① 等于转换器自己报的那个数（产出方是权威）
        self.assertEqual(stored, conversion.CONVERTER_VERSION)
        # ② 也等于复用口径（否则下一次复用会全部失效）
        self.assertEqual(stored, REUSE_CONVERTER_VERSION)

    def test_reuse_gate_helper_three_branches(self):
        """辅助函数的三个分支逐条验：等值 / 缺失兜底 / 不一致抛错。"""
        # ① 相等：原样返回转换器报的值
        self.assertEqual(report_converter_version(
            {'converter_version': REUSE_CONVERTER_VERSION}), REUSE_CONVERTER_VERSION)
        # ② 缺失（旧产物那种）：用当前口径兜底，并且**必须留一条 warning**，
        #    不能让"转换器没报口径"这件事静默发生。
        with self.assertLogs('twin.import_service', level='WARNING'):
            self.assertEqual(report_converter_version({}), REUSE_CONVERTER_VERSION)
        # ③ 不相等：fail-closed
        with self.assertRaisesMessage(ValueError, '不一致'):
            report_converter_version({'converter_version': REUSE_CONVERTER_VERSION + 1})

    def test_converter_version_mismatch_fails_the_conversion(self):
        """端到端：转换器报 3、复用口径是 2 → 这次转换必须 failed，且话说清楚。

        做法：把转换**子进程**桩掉，直接写一份"转换器报 3"的报告 + 一个占位产物，
        然后走真实的 `process_job`（真实的读报告 / 判口径 / 失败落库）。

        为什么桩掉而不用"真转一次再改报告"：真转是一次几分钟到几秒的重活，
        并发跑测试时会受机器负载影响 —— 实测同事那边就撞到过一次偶发失败
        （真转失败 → 报错信息不是"不一致"，用例假红）。而这条用例要证明的只是
        "报告口径 ≠ 复用口径 ⇒ 转换判 failed"，跟减面跑不跑得动无关；
        "真转换报告上来的确实是 2"由 `test_reported_converter_version_is_stored_as_reported`
        覆盖。职责分开，两边都不再受对方影响。
        """
        def run_with_foreign_report(command, **kwargs):
            # argv 顺序见 `process_job` 里拼命令那一段：
            # [python, conversion.py, 源文件, 产物 glb, report.json, ...]
            Path(command[3]).write_bytes(b'GLB stub')       # 产物：只要"存在"就行
            Path(command[4]).write_text(json.dumps({
                'converter_version': REUSE_CONVERTER_VERSION + 1,
                'components': [], 'in_triangles': 0, 'out_triangles': 0,
                'vertices': 0, 'meshes': 0, 'bbox_mm': [0, 0, 0]}), encoding='utf-8')
            return subprocess.CompletedProcess(command, 0)

        version, job = self.upload(self.source, box_stl())
        with patch('twin.import_service.subprocess.run', side_effect=run_with_foreign_report):
            self.assertFalse(process_job(job.id))
        job.refresh_from_db()
        self.assertEqual(job.status, 'failed')
        self.assertIn('不一致', job.error_message)
        self.assertIn(str(REUSE_CONVERTER_VERSION + 1), job.error_message)
        # 什么都没写进去：版本仍转码中，也没有组件行、没有产物键。
        version.refresh_from_db()
        self.assertEqual(version.status, 'transcoding')
        self.assertFalse(version.components.exists())
        self.assertEqual(job.output_object_key, '')

    def test_missing_output_file_is_not_reused(self):
        """产物文件被人工清掉（库里还留着行）→ 当没命中，正常排队。"""
        content = box_stl()
        orphan = self.fabricate(self.source, content, keep_file=False)
        out_key = orphan.jobs.get().output_object_key
        self.assertFalse(storage.exists(out_key))
        self.assertIsNone(find_reusable(orphan.file_sha256, fingerprint_params()))

        version, job = self.upload(self.target, content)
        self.assertEqual(job.status, 'queued')
        self.assertTrue(TwinLightweightJob.objects.filter(asset_version=version,
                                                          status='queued').exists())

    def test_reuse_falling_over_degrades_to_normal_queue(self):
        """复用登记失败（文件在检查之后被清掉）→ 退回正常排队，不变成 500。

        为什么这条重要：复用是"顺路省时间"的优化，**不能让上传比不加复用更脆弱**。
        登记阶段任何存储侧失败都必须退回原来那条路（排队转换），
        用户最终仍拿到模型，只是慢一些。
        """
        content = box_stl()
        self.fabricate(self.source, content)
        with patch('twin.import_service.apply_report', side_effect=ValueError('产物文件消失了')):
            version, job = self.upload(self.target, content)
        self.assertEqual(job.status, 'queued')
        self.assertFalse(job.reuse_info['reused'])
        self.assertTrue(TwinLightweightJob.objects.filter(asset_version=version,
                                                          status='queued').exists())

    def test_same_asset_duplicate_is_still_rejected(self):
        """回归保护：**同一资产**重复上传同内容仍然是错，不许被"复用"洗白。

        为什么这条必须留着：同一资产下两个 sha 相同的活版本，会让绑定与发布快照
        各挂一半，而界面上完全正常（两个版本看起来一模一样）。
        """
        content = box_stl()
        self.upload(self.source, content)
        with self.assertRaisesMessage(ValidationError, '相同内容已上传'):
            self.upload(self.source, content, version_no='v2')
        self.assertEqual(self.source.versions.count(), 1)
        self.assertFalse(TwinLightweightJob.objects.filter(asset_version__asset=self.source,
                                                           status='succeeded').exists())


# ==================== ③ 产物可加载性校验 ====================

class GlbLoadabilityTests(ReuseTestBase):
    def test_truncated_bin_passes_inspect_but_fails_real_load(self):
        """`inspect_glb` 说 ok 的文件，真加载必须失败 —— 这就是这条校验存在的理由。"""
        raw = truncated_glb()
        inspected = inspect_glb(raw)
        self.assertTrue(inspected['ok'], inspected['issues'])   # 账面数字全对
        self.assertEqual(inspected['triangles'], 1)

        with self.assertRaises(ValueError) as caught:
            assert_glb_loads(raw)
        # 错误信息必须是**人话**：会直接显示给用户，也会写进 job.error_message。
        self.assertIn('无法加载', str(caught.exception))
        self.assertIn('BIN 块被截断', str(caught.exception))

    def test_a_real_converted_glb_loads(self):
        """正向对照：真的产物必须能过（否则这道校验会把所有上传都拦下来）。"""
        raw = trimesh.creation.box().export(file_type='glb')
        assert_glb_loads(raw)      # 不抛异常即通过

    def test_unloadable_output_fails_the_job_with_a_readable_reason(self):
        """校验失败必须让 job 走 failed 分支，并把原因写进 error_message。

        这里用桩替换 `assert_glb_loads`（真加载的行为已由上面两条用例覆盖）：
        本用例要证明的是**接线**——异常被 `process_job` 接住、job 变 failed、
        `error_message` 非空且可读，而不是冒成 500。
        """
        version, job = self.upload(self.source, box_stl())
        reason = '产物结构校验通过但无法加载：AssertionError。这通常是转换器输出的 BIN 块被截断'
        with patch('twin.import_service.assert_glb_loads', side_effect=ValueError(reason)):
            self.assertFalse(process_job(job.id))
        job.refresh_from_db()
        self.assertEqual(job.status, 'failed')
        self.assertEqual(job.error_code, 'conversion_failed')
        self.assertIn('无法加载', job.error_message)
        self.assertEqual(job.output_object_key, '')
        version.refresh_from_db()
        self.assertEqual(version.status, 'transcoding')      # 没有被推成待审
