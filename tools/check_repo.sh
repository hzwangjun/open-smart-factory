#!/usr/bin/env bash
# 仓库交付自检：有没有"只存在于我这台机器上"的东西。
#
# 为什么单独一个脚本，不并进 tools/check.sh：
#   check.sh 是"前端静态断言"，test.sh 是"跑测试"。这一条查的是**仓库状态**，
#   三类问题的原因、动作、能怪的人都不一样，混在一起只会让人分不清该找谁。
#
# 挡的是哪一类事故：
#   迁移文件 0018 被 commit 了，但它的依赖 0017 没被 add ——
#   **在作者机器上一切正常**（文件就在磁盘上），**别人 clone 下来 migrate 直接炸**
#   （NodeNotFoundError: nonexistent parent node）。
#   这是最典型的"交付物缺失且作者无感"：测试全绿、服务能跑、提交记录干净。
#
# 用法：tools/check_repo.sh
# 退出码：0 = 干净；1 = 有未跟踪的交付物；2 = 不在 git 仓库里

set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

if ! git rev-parse --git-dir >/dev/null 2>&1; then
    echo "⛔ 不在 git 仓库里，无法自检。"
    exit 2
fi

PY_BIN=""
for cand in ".venv/Scripts/python.exe" ".venv/bin/python" "python3" "python"; do
    if [ -x "$cand" ] || command -v "$cand" >/dev/null 2>&1; then PY_BIN="$cand"; break; fi
done

echo "==== 未跟踪的迁移文件 ===="
# 只查 migrations：其它文件漏 add 顶多功能没进去（会立刻被发现），
# 迁移漏 add 会让别人 migrate 失败，而且报的是"找不到父节点"这种对不上号的话。
untracked_migrations="$(git ls-files --others --exclude-standard | grep -E '(^|/)migrations/.*\.py$' || true)"

if [ -n "$untracked_migrations" ]; then
    echo "$untracked_migrations" | sed 's/^/  ?? /'
    count="$(echo "$untracked_migrations" | wc -l | tr -d ' ')"
    echo ""
    echo "⛔ 有 $count 个迁移文件没进版本库。"

    # ------------------------------------------------------------------
    # 「这个迁移能不能单独提交」—— 用 git grep 问 HEAD，不问人。
    #
    # 为什么要这一步：迁移和模型是成对的。若某个迁移操作的模型**已经在 HEAD 里**，
    # 那么单独提交这个迁移是安全的（它只是把已存在的模型落成表）；
    # 若模型不在 HEAD 里，单独提交迁移会让 HEAD 变成"迁移超前于模型"，
    # makemigrations --check 反过来要求 DeleteModel / RemoveField —— 照样红，只是换了个报错。
    #
    # 这一轮的真实教训：有人看 `grep -c ProcessStepChange mdm/models.py`（工作区，=1）
    # 就断言"模型已在 HEAD"，而 `git show HEAD:mdm/models.py` 是 0。
    # **工作区回答的是"文件在不在磁盘上"，不是"在不在版本库里"。**
    # 所以这条判据必须由脚本去问 HEAD —— 人记不住，脚本不会记错。
    # ------------------------------------------------------------------
    if [ -n "$PY_BIN" ]; then
        echo "---- 能不能单独提交（问 HEAD 要答案，不问人）----"
        # 列表走环境变量：`python - <<'PY'` 的 stdin 已经被脚本本身占用，
        # 再用管道喂数据会被 heredoc 顶掉（第一版就是这么静默输出空的）。
        MIGLIST="$untracked_migrations" "$PY_BIN" - <<'PY'
import ast, os, re, subprocess, sys

def ops_of(path):
    """取出迁移里每个操作 (operation, 模型名)。

    两种写法都要认：
      · CreateModel(name="ProcessStepChange", ...)  → 类名（首字母大写）
      · AddField(name="priority", model_name="workorder", ...) → **小写**（_meta.model_name）
    第一版只认 `^[A-Z]`，于是 6 个 AddField 类迁移全被判成"没识别出模型" ——
    工具对大多数输入说"需人工判断"，就等于没做检查。
    """
    src = open(path, encoding="utf-8").read()
    out = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        op = getattr(fn, "attr", None) or getattr(fn, "id", None)
        if op is None:
            continue
        key = "name" if op == "CreateModel" else "model_name"
        if op not in ("CreateModel", "AddField", "RemoveField", "AlterField", "DeleteModel",
                      "RenameModel", "AlterModelOptions", "AddIndex", "RemoveIndex",
                      "AddConstraint", "RemoveConstraint"):
            continue
        for kw in node.keywords:
            if kw.arg == key and isinstance(kw.value, ast.Constant) \
               and isinstance(kw.value.value, str):
                out.append((op, kw.value.value))
    return out

# HEAD 里的模型类名索引（一次建好，比逐个 git grep 快且不会因大小写误判）
def head_model_index():
    files = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD"],
                           capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    idx = set()
    for f in files:
        if not f.endswith(".py") or "migrations" in f:
            continue
        src = subprocess.run(["git", "show", f"HEAD:{f}"],
                             capture_output=True, text=True, encoding="utf-8").stdout
        try:
            for node in ast.parse(src).body:
                if isinstance(node, ast.ClassDef):
                    idx.add(node.name.lower())
        except SyntaxError:
            continue
    return idx

index = head_model_index()

# 「能不能单提」的判据：**默认从严**。
#
# 只有"全部操作都是 CreateModel 且类名在 HEAD 全命中"才允许单提；
# 其它一律要求同批。理由（产品给的反例）：
#     AddField(model_name='workorder', name='priority')
#   模型 workorder 本来就在 HEAD → 只查"类在不在"会**放行**，
#   但 priority 字段在 HEAD 里没有 → 单提后 makemigrations 要求 RemoveField → 还是红。
#   **字段名不是类名**，所以 AddField 类迁移不能靠"类名命中"判断。
SAFE_OPS = {"CreateModel"}

bad = 0
for path in [l.strip() for l in os.environ.get("MIGLIST", "").splitlines() if l.strip()]:
    ops = ops_of(path)
    if not ops:
        print(f"  ? {path}")
        print("      迁移里没识别出模型操作（纯数据迁移 / RunPython）→ 需人工判断")
        continue

    unsafe = sorted({op for op, _ in ops} - SAFE_OPS)
    names = sorted({m for _, m in ops})
    missing = [n for n in names if n.lower() not in index]

    if unsafe:
        bad += 1
        print(f"  ✗ {path}")
        print(f"      操作：{', '.join(sorted({op for op, _ in ops}))}")
        print(f"      涉及模型：{', '.join(names)}")
        print(f"      结论：**必须与 models.py 同批提交**（含 {', '.join(unsafe)}，"
              f"改的是已存在模型的结构，类名在不在 HEAD 判不出来）")
    elif missing:
        bad += 1
        print(f"  ✗ {path}")
        print(f"      涉及模型：{', '.join(names)}")
        print(f"      HEAD 里缺：{', '.join(missing)}")
        print("      结论：**必须与 models.py 同批提交**（单独提会让 HEAD 要求删表）")
    else:
        print(f"  ✓ {path}")
        print(f"      全部是 CreateModel，且 {', '.join(names)} 已在 HEAD → **可单独提交**")

sys.exit(1 if bad else 0)
PY
        echo ""
        echo "   注意：一条迁移常同时涉及多个模型 —— 要全部命中才可单提，"
        echo "   只看一眼印象最深的那一项会误判（本轮踩过）。"
    else
        echo "   （找不到 python，跳过\"能否单独提交\"分析 —— 这一项宁可缺也不能瞎猜）"
    fi

    echo ""
    echo "   后果：别人 clone 后 migrate 会报 'nonexistent parent node'，而你这台机器一切正常。"
    echo "   修法：git add $(echo "$untracked_migrations" | tr '\n' ' ')"
    echo ""
    echo "   注意：只 add 不够 —— 依赖链上的每个迁移都必须一起进同一个提交，"
    echo "   否则 author 与 CI 都绿，只有新环境会炸。"
    exit 1
fi

echo "  （无）"

echo ""
echo "==== HEAD 快照的迁移图完整性 ===="
# 为什么要在**快照**上验，而不是在当前工作区跑 makemigrations：
#   工作区里"文件都在磁盘上"，所以永远看不出"某个迁移没提交"。
#   2026-10-21 的真实事故：mdm/0018 已提交、它依赖的 0017 未提交 →
#   HEAD 上 makemigrations 直接 NodeNotFoundError，而工作区一切正常。
#   这类问题**只有导出一份干净 HEAD 才看得见**。
if [ -z "$PY_BIN" ]; then
    echo "⛔ 找不到 python —— 迁移图无法验证。不许静默跳过：跳过等于把这道守卫关掉。"
    exit 1
fi

SNAP="$(mktemp -d 2>/dev/null || echo /tmp/headchk_$$)"
mkdir -p "$SNAP"
git archive HEAD | tar -x -C "$SNAP" || { echo "⛔ 导出 HEAD 快照失败"; exit 1; }

snap_log="$(cd "$SNAP" && "$PY_BIN" manage.py makemigrations --check --dry-run 2>&1)"
snap_rc=$?

if [ $snap_rc -ne 0 ]; then
    echo "⛔ HEAD 快照上迁移图不完整 / 模型与迁移不一致："
    echo "$snap_log" | tail -12 | sed 's/^/  /'
    echo ""
    echo "   含义：谁 clone 到这个提交，migrate / makemigrations 都会失败。"
    echo "   常见原因：迁移文件没提交；或只提交了迁移而模型改动没提交（反之亦然）。"
    echo "   注意：只补\"被依赖的那个迁移\"往往不够 —— 还要确认对应模型也在同一个提交里。"
    echo ""
    echo "   ⚠ 如果补了迁移后，这里反而要求 DeleteModel / RemoveField："
    echo "     那不是迁移写错了，而是【模型没跟着提交】—— 迁移里有这张表/字段，"
    echo "     而 HEAD 的 models.py 里没有它，Django 于是要求删掉。"
    echo "     一条迁移可能同时包含好几个模型的改动，所以要按操作逐条对，别只看一个字段。"
    rm -rf "$SNAP"
    exit 1
fi

if echo "$snap_log" | grep -q "No changes detected"; then
    echo "  ✅ HEAD 快照：迁移图完整、模型与迁移一致"
else
    echo "  ✅ HEAD 快照：makemigrations --check 通过"
fi
rm -rf "$SNAP"

echo ""
echo "✅ 仓库状态自检通过"
exit 0
