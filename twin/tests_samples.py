"""样本许可清单的常驻守卫（2026-10-22）

为什么要有这个测试，而不是"人工跑一次审计脚本"：
    手工跑只能证明「我跑的那一次是对的」。清单里的许可字段一旦漂移
    （比如把 SCEA 的 Duck 写成可商用），下次没人跑脚本就没人知道。
    所以这里做两件事：
      ① 正常清单必须零问题（`audit()` 返回 0）；
      ② **常驻自证**：每次跑都自动构造一份"把违规写回去"的清单，
         确认它确实会报红。缺了②，①全绿也可能只是脚本什么都没查。

    这条规矩来自本项目的教训：只做正向断言 = 永远绿的假守卫，比没有更糟。
"""
import json
import os
import shutil
import tempfile

from django.test import SimpleTestCase

from tools.audit_sample_licenses import audit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "docs", "sample_models_manifest.json")
CLEAN = os.path.join(ROOT, "twin_samples", "clean")


class SampleLicenseAuditTests(SimpleTestCase):
    def setUp(self):
        # 前置锚点：没有样本目录 / 清单，下面的断言就是空转，必须当场点名。
        # 否则 os.listdir 抛错会被误读成"脚本坏了"，而其实是环境没准备好。
        self.assertTrue(os.path.isdir(CLEAN), f"缺样本目录 {CLEAN}")
        self.assertTrue(os.path.exists(MANIFEST), f"缺清单 {MANIFEST}")

    def test_manifest_licenses_match_readme(self):
        """清单里每个样本的许可，都要在随模型落盘的 README 原文里找得到。"""
        files = os.listdir(CLEAN)
        self.assertGreater(len(files), 10,
                           f"样本目录只有 {len(files)} 个文件，像是没抓过 —— 先跑 fetch_sample_models.py")
        self.assertEqual(audit(MANIFEST), 0, "清单许可与 README 原文不一致，见上方输出")

    def test_audit_catches_injected_violation(self):
        """常驻自证：故意把限制性许可的样本标成可商用，审计必须报红。

        选 Duck 当"违规样本"是因为它的 README 里是 SCEA Shared Source ——
        一个明确不能商用的许可。如果哪天真换了样本，这条会失败并提醒换目标，
        而不是悄悄变成一个永远绿的检查。
        """
        man = json.load(open(MANIFEST, encoding="utf-8"))
        target = None
        for s in man["干净样本"]:
            if s["name"] == "Duck":
                target = s
                break
        self.assertIsNotNone(target, "清单里找不到 Duck —— 自证目标失效，请换一个限制性许可样本")
        # 前置锚点：Duck 本身必须是 commercial_ok=false，否则这条自证没造出违规
        self.assertFalse(target.get("commercial_ok"),
                         "Duck 的 commercial_ok 不是 false，自证无法构造违规")

        target["commercial_ok"] = True

        tmpdir = tempfile.mkdtemp(prefix="lic_")
        try:
            mutated = os.path.join(tmpdir, "manifest.json")
            with open(mutated, "w", encoding="utf-8") as f:
                json.dump(man, f, ensure_ascii=False)
            self.assertEqual(audit(mutated), 1,
                             "把 SCEA 样本标成可商用，审计却没报错 —— 守卫是假的")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
