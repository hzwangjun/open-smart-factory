"""约束总表自身的守卫（2026-11-12）。

为什么约束表也要守卫：一份"写着谁在抓、但抓人的那条测试早就被删了"的索引，
比没有索引更危险 —— 人会照着它以为有保护。这类腐化不会报错，
只会让下一次评审时发现"原来这条一直没人守"。

四条断言：
1. 每条约束的「违反判据」不为空 —— 空判据等于没有约束；
2. 表格里点名的守卫文件真实存在 —— 防"测试删了、索引还指着"；
3. 编号不重复 —— 复制粘贴加新条目时最容易撞号；
4. AGENTS.md 里链到本表 —— 不链过去，别的会话根本不知道有这张表。

⚠ 不做的事：不校验"守卫里真的有那条 test 函数"。函数名会随重构改，
按名字比对会天天误报，而误报三次之后人就会把这条守卫注释掉。
文件级存在性已经能挡住"整条测试被删"这类真事故。
"""

import re

from django.conf import settings
from django.test import TestCase

CONSTRAINTS = settings.BASE_DIR / "docs" / "constraints.md"
AGENTS = settings.BASE_DIR / "AGENTS.md"

#: 表格里反引号包起来的整段，可能是 `a.py` 也可能是 `a.py::test_x`。
#: ⚠ 第一版写成 `` `([^`]+?\.(?:py|md|js|sh))` `` —— 它要求闭合反引号**紧跟**在
#: 后缀之后，于是所有带 `::函数名` 的写法（本表里恰恰是最具体的那几条）全被跳过，
#: 守卫静默失效。是做变异自证时才发现的：把路径改成一个不存在的文件，测试照样绿。
#: 所以这里先取整段，再剥掉 `::`，最后用后缀判是不是路径。
_TOKEN_RE = re.compile(r"`([^`]+)`")
_PATH_SUFFIX_RE = re.compile(r"\.(?:py|md|js|sh)$")


def _guard_paths(guard_cell):
    paths = []
    for token in _TOKEN_RE.findall(guard_cell):
        path = token.split("::")[0].strip()
        if _PATH_SUFFIX_RE.search(path):
            paths.append(path)
    return paths


def _rows(text):
    """把 `| C-xxx | 约束 | 判据 | 守卫 |` 这类行拆成四列。"""
    rows = []
    for line in text.splitlines():
        if not line.startswith("| C-"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 4:
            rows.append(cells[:4])
    return rows


class ConstraintsIndexTests(TestCase):
    def setUp(self):
        self.assertTrue(CONSTRAINTS.exists(), "约束总表不存在：docs/constraints.md")
        self.text = CONSTRAINTS.read_text(encoding="utf-8")
        self.rows = _rows(self.text)
        self.assertTrue(self.rows, "约束总表里一条约束都解析不出来")

    def test_every_constraint_has_a_criterion(self):
        """判据为空或写「—」的条目，等于一条没有约束力的建议。"""
        empty = [code for code, _rule, criterion, _guard in self.rows
                 if not criterion or criterion in ("—", "-", "无")]
        self.assertFalse(empty, f"这些约束没有「违反判据」：{empty}")

    def test_referenced_guard_files_exist(self):
        """索引里点名的守卫文件必须还在。

        这条守的是"约束表腐化"：测试被删/改名后，索引还指着它，
        评审时看表会以为有保护，实际没有 —— 而这种错不会报错。
        """
        missing = []
        for code, _rule, _criterion, guard in self.rows:
            for path in _guard_paths(guard):
                if not (settings.BASE_DIR / path).exists():
                    missing.append(f"{code} → {path}")
        self.assertFalse(missing, f"约束表指向了不存在的守卫文件：{missing}")

    def test_codes_are_unique(self):
        codes = [row[0] for row in self.rows]
        dupes = sorted({c for c in codes if codes.count(c) > 1})
        self.assertFalse(dupes, f"约束编号重复：{dupes}")

    def test_agents_file_points_to_the_index(self):
        """AGENTS.md 是唯一会被自动注入给每个会话的文件 ——
        不从这里链过去，别的会话不会知道有这张表。"""
        text = AGENTS.read_text(encoding="utf-8")
        self.assertIn("docs/constraints.md", text,
                      "AGENTS.md 没有指向 docs/constraints.md，其他会话读不到约束表")
