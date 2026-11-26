"""主题变量文件的守卫测试（`static/css/daisy_themes.css`）。

## 守什么问题

这个文件自称"自动生成、勿手改"，但**生成器曾经不在仓库里**。真实的失败方式
不是"改不了"，而是 **daisyUI 改名后静默失效**：某套主题少了 `--dz-text-2`，
页面不报错、不白屏，只是那条颜色变成空值 —— 而 `app.js` 的 `cssVar()` 会把空值
喂给 ECharts，canvas 直接**静默不画**（本仓库踩过一次）。

所以这里跑的是 `tools/gen_daisy_themes.py --check` 的**真实退出码**，
不是"读一遍文件看起来没问题"。

## 为什么用 subprocess 而不是 import

`tools/` 不是 Python 包（没有 `__init__.py`，也不该为了测试给它加），
而 CI 里跑的正是这条命令。测"命令能跑、退出码对"，比测"函数返回对"更贴近实际用法。
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile

from django.test import SimpleTestCase

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "gen_daisy_themes.py"
THEMES = ROOT / "static" / "css" / "daisy_themes.css"


def _run(*args):
    return subprocess.run(
        [sys.executable, str(TOOL), *map(str, args)],
        capture_output=True, text=True, cwd=str(ROOT), timeout=60)


class ThemeVarsCheckTests(SimpleTestCase):
    def test_committed_file_passes_check(self):
        """现网的 daisy_themes.css 必须通过结构校验。"""
        r = _run("--check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("校验通过", r.stdout)

    def test_missing_variable_is_detected(self):
        """删掉某套主题的一个派生变量 → 必须红，并**点名是哪套主题**。

        这条是防"守卫恒真"：如果 check 只数总行数或只看第一套主题，
        少了 abyss 的 text-2 它照样会说"通过"。
        """
        tmp = pathlib.Path(tempfile.mkdtemp())
        try:
            broken = tmp / "daisy_themes.css"
            text = THEMES.read_text(encoding="utf-8")
            i = text.find('[data-theme="abyss"]')
            self.assertGreater(i, 0, "文件里应当有 abyss 主题")
            j = text.find("--dz-text-2", i)
            self.assertGreater(j, 0, "abyss 主题里应当有 --dz-text-2")
            k = text.find("\n", j)
            broken.write_text(text[:j] + text[k + 1:], encoding="utf-8")

            r = _run("--check", "--file", broken)
            self.assertEqual(r.returncode, 1, "少了变量却没报错：" + r.stdout)
            self.assertIn("abyss", r.stdout)
            self.assertIn("--dz-text-2", r.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_non_oklch_value_is_detected(self):
        """值被换成 color-mix() 之类的非 oklch → 必须红。

        为什么单独守：canvas 不认 color-mix，而这类改动在浏览器里
        **看起来是好的**（CSS 引擎会算出来），只有 ECharts 会静默不画。
        """
        tmp = pathlib.Path(tempfile.mkdtemp())
        try:
            broken = tmp / "daisy_themes.css"
            text = THEMES.read_text(encoding="utf-8")
            i = text.find('[data-theme="light"]')
            j = text.find("--dz-text-3:", i)
            k = text.find(";", j)
            mutated = (text[:j] + "--dz-text-3: color-mix(in oklch, black 40%, white)"
                       + text[k:])
            broken.write_text(mutated, encoding="utf-8")

            r = _run("--check", "--file", broken)
            self.assertEqual(r.returncode, 1, "非 oklch 值却没报错：" + r.stdout)
            self.assertIn("非 oklch", r.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_generator_is_committed_and_runs(self):
        """生成器必须真的在仓库里（这条防的是"脚本又丢了"）。"""
        self.assertTrue(TOOL.exists(), "tools/gen_daisy_themes.py 不在仓库里")
        r = _run("--check")
        self.assertIn("主题数：35", r.stdout, "主题套数变了（新增/丢失主题要显式确认）")
