"""架构方向守卫：**业务层不许 import twin**。

方向铁律
========

    mdm / wcs / wms / mes  ──✗──>  twin        （本轮要守住的那条）
    twin  ──>  mdm / wcs                        （允许：孪生体要读机台、读设备状态）

为什么这不是"代码洁癖"
======================
twin 是**装配层**：它把主数据（mdm 的机台/车间）、设备状态（wcs）拼成一颗
可渲染的资产树和一个三维场景。它天生依赖业务层，这是正常的。

一旦反过来让 mdm/wcs 去 import twin，问题不是"不好看"，而是：

1. **成环**。Django 的 app 之间存在 import 环时，最典型的表现是
   `Apps aren't loaded yet`，而且**时红时绿**（取决于哪个包先被 import）。
   更隐蔽的表现是：模型层拿到的是一个"半初始化模块"，报 AttributeError
   而不是报循环导入，排查方向会被带偏。
2. **迁移依赖变得不确定**。`makemigrations` 靠模型间外键推导迁移依赖顺序，
   环会让它生成的依赖图出现互相依赖，某个版本的 Django 会直接拒绝生成。
3. **地基被可视化需求牵着走**。主数据是全系统的基础，孪生是"给系统做视图"。
   让主数据依赖视图，意味着每次改画面都可能要动主数据 —— 谁都能预见到那会失控。

为什么用 AST 扫，不用 grep
==========================
    | 用 grep 找 `import twin`        | 结果 |
    |---|---|
    | `# 别在这里 import twin`        | 误报（注释）|
    | `msg = "import twin"`           | 误报（字符串）|
    | `importlib.import_module("twin")` | 漏报 |

用 AST 只看 `ast.Import` / `ast.ImportFrom` 节点，注释和字符串天然不算数。

局限（写在这里，免得以后有人以为这条守卫是万能的）
    · 动态导入绕过：`importlib.import_module("t" + "win")` 静态扫不出来。
      → 这种写法必须靠 code review 拦（它本身就是反模式）。
    · 只扫源码目录，不扫运行时的 import 关系。

守卫自己也要有反例
==================
只跑"正向扫描 → 命中 0 条"是**证明不了任何事**的：
扫描函数如果永远返回空列表（比如路径写错、判据写错），正向测试照样绿。
所以下面 `DetectorSelfTests` 用临时目录造样本，证明这个函数**确实能命中**
`import twin` / `from twin.models import X`，也确实会忽略注释与字符串。
正向 + 反例一起跑，"绿灯"才等于"没违规"，而不是"检查器坏了"。
"""

import ast
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

# 被守卫的目标包名
FORBIDDEN = "twin"

# 本轮的守卫范围：主数据与设备控制。
# 为什么是这两个：twin 将来引用的正是 mdm.Machine（机台）与 wcs.Equipment（设备）。
# 它们是最容易被"顺手加一个 twin 外键"污染的两个 app。
GUARDED_PACKAGES = ("mdm", "wcs")


def scan_forbidden_imports(root: Path, forbidden: str = FORBIDDEN) -> list[str]:
    """扫描 root 下所有 .py，返回形如 `相对路径:行号: 说明` 的命中列表。

    参数是**目录 Path**（而不是硬编码项目根），这样测试能拿临时目录喂它 ——
    守卫函数本身可被反例验证，是这套检查能立住的前提。

    判据：
        `import twin`              → 命中
        `import twin.models`       → 命中
        `import twinx`             → **不命中**（不是同一个包，别误报）
        `from twin import models`  → 命中
        `from twin.models import AssetNode` → 命中
        `from twinx import y`      → 不命中
        `from . import twin`       → 不命中（相对导入，指不到别的 app）

    语法错误的文件会被**记成命中**而不是跳过：
        一个解析不了的文件，等于"这一行代码没人守卫过"。
        静默跳过它，守卫就出现了盲区，而且盲区不报警。
    """
    hits: list[str] = []
    root = Path(root)
    for path in sorted(root.rglob("*.py")):
        # __pycache__ 里是 .pyc，rglob("*.py") 本来也扫不到，这里显式挡一下
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8", errors="ignore")
        try:
            tree = ast.parse(source, filename=rel)
        except SyntaxError as exc:  # pragma: no cover - 正常工程里不该发生
            hits.append(f"{rel}:{exc.lineno or 0}: [无法解析，守卫失效] {exc.msg}")
            continue

        for node in ast.walk(tree):
            # 一条 import 语句只记 1 条命中。
            # 为什么不在 `_imported_modules` 里逐个名字判断：
            #   `from twin.models import AssetNode` 展开后既是 "twin.models"
            #   又是 "twin.models.AssetNode"，逐名判断会把**同一行代码**记成 2 条。
            #   命中数一旦虚高，报告就不可信了 —— 而"报告里说 3 处违规、
            #   实际只有 2 处"会让人怀疑整个守卫，最后干脆把它关掉。
            #   所以按"语句"计数，取第一个命中的模块名作为说明。
            matched = [
                name
                for name in _imported_modules(node)
                if name == forbidden or name.startswith(forbidden + ".")
            ]
            if matched:
                hits.append(f"{rel}:{node.lineno}: {matched[0]}")
    return hits


def _imported_modules(node: ast.AST) -> list[str]:
    """从一个 AST 节点里取出"它导入了哪些模块"（不含相对导入）。"""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]

    if isinstance(node, ast.ImportFrom):
        # level > 0 表示相对导入（from . / from ..），只可能指向本包内的模块，
        # 不可能指向另一个 app，直接跳过 —— 否则 `from . import twin`（本包内的
        # 一个同名子模块）会被误报。
        if node.level:
            return []
        module = node.module or ""
        names = [module] if module else []
        # `from twin import models` 里，ast 只给出 module="twin"、names=["models"]，
        # 所以要把 module.name 也拼出来判断一次（拼出来是 twin.models，同样命中）。
        names.extend(f"{module}.{alias.name}" if module else alias.name for alias in node.names)
        return names

    return []


class DirectionGuardTests(SimpleTestCase):
    """① 正向：真实代码里，mdm/ 与 wcs/ 不许出现任何 import twin。"""

    def test_mdm_and_wcs_do_not_import_twin(self):
        project_root = Path(settings.BASE_DIR)

        hits: list[str] = []
        scanned: list[str] = []
        for package in GUARDED_PACKAGES:
            package_root = project_root / package
            # 守卫自身的自检：目录不存在 / 扫不到文件时，必须**报错**而不是"0 命中通过"。
            # 这一条是整套检查里最重要的：否则有人把 app 改了名，
            # 扫描会安静地扫了一个空目录，然后告诉你"架构很干净"。
            self.assertTrue(
                package_root.is_dir(), f"守卫包不存在：{package_root}（扫描范围失效）"
            )
            files = [p for p in package_root.rglob("*.py") if "__pycache__" not in p.parts]
            self.assertGreater(len(files), 0, f"{package}/ 下没扫到任何 .py，守卫形同虚设")

            scanned.extend(p.relative_to(project_root).as_posix() for p in files)
            hits.extend(scan_forbidden_imports(package_root, FORBIDDEN))

        # 再钉一遍"覆盖到了真实文件"，防止 rglob 因为权限之类的原因少扫
        self.assertIn("mdm/models.py", scanned)
        self.assertIn("wcs/models.py", scanned)

        self.assertEqual(
            hits,
            [],
            "业务层反向依赖了 twin（方向只能是 twin → 业务）：\n  " + "\n  ".join(hits),
        )

    def test_guard_scope_is_not_empty(self):
        """扫描规模留个下限：app 长大了、被删瘦了，这里会提醒重新看一眼守卫范围。"""
        project_root = Path(settings.BASE_DIR)
        total = sum(
            len([p for p in (project_root / pkg).rglob("*.py") if "__pycache__" not in p.parts])
            for pkg in GUARDED_PACKAGES
        )
        self.assertGreaterEqual(total, 2)


class DetectorSelfTests(SimpleTestCase):
    """② 反例自证：同一个 `scan_forbidden_imports`，喂违规样本必须命中。

    没有这一组，上面那条"命中 0 条"就只是"函数返回了空列表"的同义反复。
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="twin-guard-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def write(self, rel: str, code: str) -> Path:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
        return path

    def test_catches_plain_import(self):
        self.write("models.py", "import twin\n")
        hits = scan_forbidden_imports(self.tmp, FORBIDDEN)
        self.assertEqual(len(hits), 1, hits)
        self.assertIn("models.py:1", hits[0])
        self.assertIn("twin", hits[0])

    def test_catches_submodule_import(self):
        self.write("a.py", "import twin.models\n")
        self.assertEqual(len(scan_forbidden_imports(self.tmp, FORBIDDEN)), 1)

    def test_catches_from_import_of_submodule(self):
        """`from twin.models import AssetNode` 是最常见的写法，必须命中。"""
        self.write("b.py", "from twin.models import AssetNode\n")
        self.assertEqual(len(scan_forbidden_imports(self.tmp, FORBIDDEN)), 1)

    def test_catches_from_package_import(self):
        self.write("c.py", "from twin import models\n")
        self.assertEqual(len(scan_forbidden_imports(self.tmp, FORBIDDEN)), 1)

    def test_catches_import_inside_function(self):
        """函数内的延迟 import 也是依赖，不能因为"不在文件顶部"就放过。"""
        code = "def f():\n    import twin\n    return 1\n"
        self.write("d.py", code)
        hits = scan_forbidden_imports(self.tmp, FORBIDDEN)
        self.assertEqual(len(hits), 1)
        self.assertIn("d.py:2", hits[0])

    def test_ignores_comment_and_string(self):
        """注释、字符串、标识符里的 "import twin" 不算依赖 —— 这是不用 grep 的理由。"""
        code = (
            "# 以前这里 import twin，已经删掉\n"
            "MSG = '不要在这里 import twin'\n"
            "twin_flag = True\n"
            'DOC = """\nfrom twin.models import X\n"""\n'
        )
        self.write("e.py", code)
        self.assertEqual(scan_forbidden_imports(self.tmp, FORBIDDEN), [])

    def test_ignores_similar_package_name(self):
        """`twinx` / `twin_tools` 不是 `twin`，误报会让守卫失去信任后被人关掉。"""
        code = "import twinx\nfrom twin_helpers import thing\nimport os\n"
        self.write("f.py", code)
        self.assertEqual(scan_forbidden_imports(self.tmp, FORBIDDEN), [])

    def test_ignores_relative_import(self):
        self.write("g.py", "from . import twin\n")
        self.assertEqual(scan_forbidden_imports(self.tmp, FORBIDDEN), [])

    def test_reports_every_occurrence(self):
        """命中数要如实反映"有几处"，方便一次改完，而不是改一处跑一次。"""
        self.write("h.py", "import twin\nfrom twin.models import A\n")
        self.write("sub/i.py", "import twin\n")
        hits = scan_forbidden_imports(self.tmp, FORBIDDEN)
        self.assertEqual(len(hits), 3, hits)

    def test_syntax_error_is_reported_not_skipped(self):
        """解析不了的文件必须暴露出来 —— 静默跳过等于给守卫开一个盲区。"""
        self.write("j.py", "def broken(:\n")
        hits = scan_forbidden_imports(self.tmp, FORBIDDEN)
        self.assertEqual(len(hits), 1)
        self.assertIn("无法解析", hits[0])

    def test_empty_dir_returns_empty(self):
        """空目录返回空 —— 这条同时说明：**命中 0 条本身不能证明干净**，
        所以正向用例里才有 `assertGreater(len(files), 0)` 那道自检。"""
        self.assertEqual(scan_forbidden_imports(self.tmp, FORBIDDEN), [])
