"""SketchUp `.skp` 直读转换（2026-10-27）。

用户有一个立库 `.skp`，要求"在系统上直接转换"，不要人工导来导去。
实现依赖 `openskp`（MIT、纯 Python、无 SketchUp 客户端、无 Trimble SDK）。

本文件守三件事，每件都对应一种"不报错但结果错"的坏法：
  ① 能力表要如实反映"这台机器能不能转 skp" —— 能力表说能、实际缺件，
     用户会看到"格式暂不可用"，然后去猜是不是文件坏了；
  ② 转换出来的模型**单位必须是米**（与其它格式同口径）——
     错了的表现是"模型在场景里大 1000 倍/小 1000 倍"，但不会报错；
  ③ 坏文件要给**人话**报错，不能把 openskp 的内部异常原样抛给用户。

fixture 用 openskp 自己写的 `.skp`（SkpBuilder），不依赖外部样本文件 ——
这样 CI 里也能跑，而不是"我这有文件才能验"。
"""
import struct
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from twin import conversion


def _has_openskp():
    import importlib.util
    return importlib.util.find_spec("openskp") is not None


def _make_skp(path):
    """写一个 1m × 2m 的竖直四边形。

    ⚠ **SketchUp 文件内部长度单位是英寸**（用户在界面里看的是 mm，但存的不是）。
    `SkpBuilder` 按文件单位写入，所以这里给的是英寸：39.37in = 1m、78.74in = 2m。
    实测踩过：直接写 (1000, 2000) 会被当成英寸，导出后量出来是 25.4m × 50.8m。
    """
    from openskp import SkpBuilder
    inch = 1 / 25.4          # mm → inch
    builder = SkpBuilder()
    builder.add_face([(0, 0, 0), (1000 * inch, 0, 0),
                      (1000 * inch, 0, 2000 * inch), (0, 0, 2000 * inch)],
                     auto_triangulate=True)
    builder.save(str(path))


class SkpCapabilityTests(SimpleTestCase):
    def test_capabilities_reflects_whether_openskp_is_installed(self):
        caps = conversion.capabilities()
        self.assertIn("skp_ready", caps, "能力表必须显式给出 skp 可用性")
        if _has_openskp():
            self.assertIn("skp", caps["formats"], caps)
            self.assertTrue(caps["skp_ready"])
            self.assertIn("服务器直接转换", caps["skp_note"])
        else:
            self.assertNotIn("skp", caps["formats"],
                             "缺件时不许把 skp 列成可用格式（会变成点了才发现失败）")
            self.assertIn("pip install openskp", caps["skp_note"])

    def test_glb_is_never_reported_as_unsupported(self):
        caps = conversion.capabilities()
        self.assertNotIn("glb", caps["unsupported"])
        self.assertNotIn("skp", caps["unsupported"])


class SkpConvertTests(SimpleTestCase):
    def setUp(self):
        if not _has_openskp():
            self.skipTest("未安装 openskp（pip install openskp）")

    def test_skp_converts_to_glb_with_metre_units(self):
        """1m×2m 的竖直面 → GLB 的包围盒必须是 1m×2m（不是 1000×2000）。"""
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "wall.skp"
            out = Path(folder) / "wall.glb"
            _make_skp(src)
            report = conversion.convert(src, out, target=30000)

            self.assertTrue(out.exists(), "没有产出 GLB")
            raw = out.read_bytes()
            self.assertEqual(raw[:4], b"glTF", "产物不是 GLB")
            # GLB 头里记录的总长必须等于实际长度（截断文件的经典表现）
            self.assertEqual(struct.unpack_from("<I", raw, 8)[0], len(raw),
                             "GLB 长度字段与实际字节数不一致")
            self.assertEqual(report["source_format"], "skp")
            self.assertGreaterEqual(report["out_triangles"], 2, report)
            bbox = report["bbox_mm"]
            # 允许减面/合并带来的轻微误差，但量级必须是"毫米"而不是"微米"
            self.assertAlmostEqual(max(bbox) / 2000.0, 1.0, places=1,
                                   msg=f"包围盒不是 2m 量级：{bbox}")
            self.assertLessEqual(max(bbox), 4000, f"单位换算错（看起来是 mm→m 漏了）：{bbox}")

    def test_too_many_components_are_merged_not_rejected(self):
        """组件数超上限 → 合并成一个网格继续，而不是报错让人回 SketchUp 手工拆。

        实测背景：一份 15MB 的立库 .skp 组件上万（每根栏杆一个 group），
        原来直接失败，而用户在系统里没有任何手段"拆分模型"。
        代价是组件级绑定失效，所以必须报 merged_components。
        """
        from unittest import mock

        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "many.skp"
            out = Path(folder) / "many.glb"
            _make_skp(src)
            # 把上限压到 0，强制走合并分支（不然要造上万个组件）
            with mock.patch.object(conversion, "MAX_COMPONENTS", 0):
                report = conversion.convert(src, out, target=30000)
            self.assertTrue(out.exists(), "合并后仍要产出 GLB")
            self.assertGreater(report["merged_components"], 0,
                               f"没有报告合并：{report}")
            self.assertEqual(report["meshes"], 1, "合并后应只剩一个网格")
            self.assertGreater(report["out_triangles"], 0)

    def test_broken_skp_gives_readable_error(self):
        """坏文件必须给一句人话，且**不要**把 openskp 的异常类型抛给用户。"""
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "broken.skp"
            src.write_bytes(b"not a sketchup file at all")   # 明确不是 skp
            out = Path(folder) / "broken.glb"
            with self.assertRaises(ValueError) as ctx:
                conversion.convert(src, out, target=30000)
            msg = str(ctx.exception)
            self.assertIn("SketchUp", msg, msg)
            self.assertFalse(out.exists(), "失败时不许留下半成品 GLB")
