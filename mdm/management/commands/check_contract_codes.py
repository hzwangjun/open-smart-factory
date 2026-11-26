"""校验契约文档里的码表与代码里的 `SEVERITY` **码名集合**是否一致。

用法::

    python manage.py check_contract_codes --doc docs/bom_tree_contract.md

## 为什么这是一个独立命令，而不是一条测试

契约文件在**仓库之外**（`report/` 目录）。若把它做成 `manage.py test` 的一部分：

* 别人 clone 仓库 → 测试红，而代码一点没坏；
* 文档挪个位置或改个名 → 全量测试红。

**这就是"和代码无关的红"** —— 而本轮的规矩是"假警报比没警报更贵"。
所以这条检查做成**按需运行**：想核对的时候跑，红了也不影响基线。

## 它挡的是"漏一行"，不是"抄错字"

有导出命令（见 `CODE_MESSAGES` / `SEVERITY` 上方的注释）之后，"抄错内容"已经很难发生；
**最容易发生的漂移是"码表少一条/多一条"** —— 因为加码的人和改文档的人往往不是同一个人、
也不是同一天。所以这里**只比码名集合**：

* 代码里有、文档里没有 → 文档落后（下一个读文档的人会漏实现这个码）；
* 文档里有、代码里没有 → 文档超前（下一个读文档的人会实现一个不存在的码）。

**比对范围：码名集合 + `severity` 单元格。**

为什么 `severity` 可以比、而 `category` / `action` 不比：`severity` 是**封闭集**
（三个字面量），比对它是确定性的；而 `action` 是自然语言，一比对就要解析中文，
那种正则一定会误报 —— 误报的红比不检查更糟（本轮刚立的规矩：假警报比没警报更贵）。

## 格式约定（契约那边已按此排）

表的每一行形如::

    | `material_double_hang` | error | bom_defect | 删掉重复的那一行 |

**一行一码、码名在最前**。组标题行（`| **数据缺陷…** |`）没有反引号包着的码名，
不会被误匹配。
"""

import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from mdm.bom_tree import SEVERITY

# 码表的行签名（**切单元格判，不用一条大正则**）
#
# 两个坑，都是第一版踩过的：
#   ① 只认"反引号包住的码名"会把**字段表**也算进来（`| `kind` | string | …`），
#      一次报了 26 个"多出来的码"，全是字段名；
#   ② severity 在文档里写成 `**error**`（加粗），写死 `error` 又会漏掉 6 行。
#
# 所以规则是：单元格 0 是反引号包的码名，单元格 1 **去掉星号/空格后**
# 正好等于 error / warn / info —— 那一列是码表独有的（字段表是 string/int/bool）。
#
# 两个坑的共同根因只有一句，值得记住：
#   **排版是给人看的，解析是给机器看的，两者不能混用。**
# 反引号是不是"码名"、星号是不是"强调"，都是排版的约定；解析一旦跟着排版走，
# 别人改一次格式（换加粗、加列、改对齐）就会静默漏匹配 —— 而**漏匹配的表现是
# "一切正常"**（空集合也算通过），这是最坏的一种失效。
SEVERITIES = {"error", "warn", "info"}
CODE_NAME = re.compile(r"^`([a-z][a-z0-9_]*)`$")


def _parse_code_rows(text):
    """从契约 markdown 里取出 ``{码名: severity}``（只认码表行）。"""
    rows = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2:
            continue
        name = CODE_NAME.match(cells[0])
        severity = cells[1].strip("*").strip()
        if name and severity in SEVERITIES:
            rows[name.group(1)] = severity
    return rows


class Command(BaseCommand):
    help = "校验契约文档的码表与代码 SEVERITY 的码名集合是否一致（不进基线）"

    def add_arguments(self, parser):
        parser.add_argument(
            "--doc", required=True,
            help="契约 markdown 文件路径（本命令不提供默认值：路径随人不同，"
                 "写死默认值会让别人跑到一个不存在的文件、然后怀疑命令坏了）")

    def handle(self, *args, **opts):
        path = Path(opts["doc"])
        if not path.exists():
            raise CommandError(f"找不到契约文件：{path}")

        doc_rows = _parse_code_rows(path.read_text(encoding="utf-8"))
        doc_codes = set(doc_rows)
        code_codes = set(SEVERITY)

        missing_in_doc = sorted(code_codes - doc_codes)
        extra_in_doc = sorted(doc_codes - code_codes)
        # severity 是封闭集，可以安全比对（不像 action 是自然语言）
        severity_diff = sorted(
            (code, doc_rows[code], SEVERITY[code][0])
            for code in doc_codes & code_codes
            if doc_rows[code] != SEVERITY[code][0])

        if not (missing_in_doc or extra_in_doc or severity_diff):
            self.stdout.write(self.style.SUCCESS(
                f"码表一致：{len(code_codes)} 个码，文档与代码同源"
                f"（码名 + severity 都核对过）"))
            return

        # 分三类输出：只说"不一致"没法修，得说清哪边多/哪边少/哪格不一样
        if missing_in_doc:
            self.stdout.write(self.style.ERROR(
                f"文档缺 {len(missing_in_doc)} 个码（代码里有、契约没写）："
                f"{missing_in_doc}"))
        if extra_in_doc:
            self.stdout.write(self.style.ERROR(
                f"文档多 {len(extra_in_doc)} 个码（契约写了、代码里没有）："
                f"{extra_in_doc}"))
        for code, doc_sev, code_sev in severity_diff:
            self.stdout.write(self.style.ERROR(
                f"severity 不一致：{code} 文档={doc_sev} 代码={code_sev}"))
        # 非 0 退出码：CI/脚本能拦住"文档落后"
        raise SystemExit(1)
