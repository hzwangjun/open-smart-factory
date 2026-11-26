"""检查"未入库的迁移能不能单独提交"。

为什么这个文件存在（四版演进，每一层都是被一次真实假信号逼出来的）
================================================================
| 版本 | 错法 | 症状 |
|---|---|---|
| v1 | 只查"模型类在不在" | `AddField` 加的**字段**不管 → 假绿 |
| v2 | `git grep "class workorder"` **区分大小写** | 迁移里 `model_name` 全小写 → 全部假红 |
| v3 | 字段名**全文件搜** | `dispatch` 在 `ReportRecord` 里 → `mes/0009` 假绿（同名不同模型） |
| v4 | **AST 按类作用域**查字段 | 判定仍被"操作类型"先挡 → 字段逻辑**走不到**（死代码，声明比现实宽） |
| **v5** | **删掉字段逻辑**，判定收敛成一条 | 代码与判据一致 |

判据（一条）
============
**仅当这条迁移的操作全部是 `CreateModel`、且这些类名在目标 rev 里全部命中，
才允许"单提迁移"；含任何其它操作（`AddField` / `RemoveField` / `AlterField` /
`DeleteModel` / `RunPython` / …）一律必须与模型改动同批提交。**

为什么 `AddField` 一律同批（不查字段）
-------------------------------------
`makemigrations --check` 是**双向**比对：迁移有、模型没有 → 要求 `RemoveField`。
而"要证明 rev 里**没有**某字段"比"证明有"更难（同名不同类、继承、mixin 都会骗人），
所以默认从严：**含非 `CreateModel` 的操作 → 同批**。

真实事故（本判据的来源）
------------------------
- `mdm/0018` 已提交、其依赖 `mdm/0017` 未提交 → HEAD 直接 `NodeNotFoundError`；
- 只补 `0017` 也不行：`class ProcessStepChange` 在 HEAD 里 **0 次** →
  Django 会生成 `DeleteModel`（"迁移超前于模型"），`makemigrations --check` 照样红。

用法
----
    python tools/check_migration_ready.py            # 检查所有未入库迁移
    python tools/check_migration_ready.py --rev HEAD~1
    python tools/check_migration_ready.py --demo     # 自证（三分支各一条用例）

退出码：0 = 全部可单提（或没有未入库迁移）；1 = 存在"必须同批"的迁移。
"""
from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from pathlib import Path

#: 会被算作"操作"的类型（用于判定是否 CreateModel-only）
MODEL_OPS = {
    "CreateModel", "DeleteModel", "RenameModel",
    "AddField", "RemoveField", "AlterField",
    "AlterModelOptions", "AlterUniqueTogether", "AlterIndexTogether",
    "AlterModelTable", "AddIndex", "RemoveIndex", "AddConstraint",
    "RemoveConstraint", "RunPython", "RunSQL", "SeparateDatabaseAndState",
}


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8")


def repo_root() -> Path:
    return Path(git("rev-parse", "--show-toplevel").strip())


def untracked_migrations() -> list[str]:
    """磁盘上有、但不在 `HEAD` 里的迁移文件（相对仓库根的路径）。"""
    disk = {str(p.relative_to(repo_root())).replace("\\", "/")
            for p in repo_root().glob("*/migrations/0*.py")}
    in_head = {f for f in git("ls-tree", "-r", "--name-only", "HEAD").split()
               if "/migrations/0" in f}
    return sorted(disk - in_head)


def _operations(path: str) -> list[str]:
    """迁移文件里出现的 operation 类型名（解析 AST，不执行代码）。"""
    tree = ast.parse(Path(repo_root() / path).read_text(encoding="utf-8"))
    ops = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            op = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
            if op in MODEL_OPS:
                ops.append(op)
    return ops


def create_model_names(path: str) -> list[str]:
    """迁移里 `CreateModel(name=...)` 的模型名。"""
    tree = ast.parse(Path(repo_root() / path).read_text(encoding="utf-8"))
    names = []
    for node in ast.walk(tree):
        call_op = getattr(node.func, "id", None) or getattr(node.func, "attr", None) \
            if isinstance(node, ast.Call) else None
        if call_op == "CreateModel":
            for kw in node.keywords:
                if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                    names.append(kw.value.value)
    return names


def class_in(rev: str, model: str) -> bool:
    """`class <model>` 是否存在于该 rev 的任意 py 文件里。

    **大小写不敏感 + 词边界**：迁移里的 `CreateModel.name` 是驼峰，但 `model_name`
    是小写（`workorder`）；区分大小写会**假报缺失**（v2 的错法）。
    """
    try:
        out = git("grep", "-l", "-i", "-E", f"class[[:space:]]+{model}\\b",
                  rev, "--", "*.py")
        return bool(out.strip())
    except subprocess.CalledProcessError:
        return False


def foldable(path: str, rev: str) -> tuple[bool, str]:
    """这条迁移能否单提？返回 (能否, 原因)。**判据只有这一处。**"""
    ops = _operations(path)
    if not ops:
        return False, "没有可识别的操作（保守：必须同批）"
    others = sorted({op for op in ops if op != "CreateModel"})
    if others:
        return False, f"含非 CreateModel 操作（{', '.join(others)}）→ 必须同批"
    missing = sorted(n for n in create_model_names(path) if not class_in(rev, n))
    if missing:
        return False, f"{rev} 里没有 {', '.join(missing)} → 单提会让 Django 生成 DeleteModel"
    return True, "全部 CreateModel 且类名命中"


def check(rev: str, targets: list[str]) -> int:
    if not targets:
        print(f"没有未入库的迁移（对比 {rev}）—— 无可检查项")
        return 0

    bad = 0
    for path in targets:
        ok, why = foldable(path, rev)
        if not ok:
            bad += 1
        print(f"{'✅ 可单提' if ok else '❌ 必须与模型同批'}  {path}")
        print(f"      {why}")

    print(f"\n合计 {len(targets)} 个未入库迁移；其中 {bad} 个不可单提。")
    return 1 if bad else 0


def demo(rev: str) -> int:
    """自证：**三分支各一条用例**，任一断言失败即报错。

    自证必须有反例：只有正例的自证，测的是"我写了这个 if"，不是"这个 if 对不对"。
    """
    cases = [
        # (迁移, 期望可单提, 走的是哪条分支)
        ("common/migrations/0006_menu_layout.py", True,
         "CreateModel-only 且类名命中 → 放行"),
        ("common/migrations/0007_usertablepref.py", False,
         "CreateModel-only 但类名不在 rev → 拒（今天 8 个里最主流的形态）"),
        ("mdm/migrations/0018_machine_pos_src.py", False,
         "含 AddField → 操作类型先挡（类存在也不行）"),
        ("mes/migrations/0009_qualityrecord_dispatch.py", False,
         "含 AddField；注意 dispatch 在 ReportRecord 里有，但本判据不看字段"),
    ]
    failed = 0
    for path, expect, why in cases:
        ok, reason = foldable(path, rev)
        mark = "✅" if ok == expect else "❌ 自证失败"
        print(f"{mark}  {path}")
        print(f"      期望可单提={expect} 实际={ok}｜{why}")
        print(f"      判定依据：{reason}")
        if ok != expect:
            failed += 1
    print("\n自证" + ("通过" if not failed else f"失败 {failed} 项"))
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rev", default="HEAD", help="对比的修订（默认 HEAD）")
    ap.add_argument("--demo", action="store_true", help="自证：三分支各一条用例")
    args = ap.parse_args()

    if args.demo:
        return demo(args.rev)
    return check(args.rev, untracked_migrations())


if __name__ == "__main__":
    sys.exit(main())
