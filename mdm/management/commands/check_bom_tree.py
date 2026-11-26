"""BOM 树结构审计：I1–I4 不变式 + B1/B2 规则 + 环。可以放进 CI / 上线前跑。

契约：``report/bom_tree_contract.md`` §2.1 / §9

    python manage.py check_bom_tree          # 只看结果，有问题退出码 1
    python manage.py check_bom_tree -v 2     # 连"警告"也逐条列出来

## 为什么需要这个命令

树结构的坏法**全都是不报错的**：

* 有人手改了库里的 ``path`` → 那棵子树从所有 ``path LIKE`` 查询里消失，
  数据还在，界面表现是"这个成品下的料没了"而总数没变；
* 有人用 ``bulk_create`` 绕过 ``save()`` → ``path`` 是空串，前端 key 全撞；
* 有人给半成品只写了 ``material_code`` 没建 FK → 树在那一层**静默停止展开**，
  用户以为"布就是最底层"（契约 §9 R1，最危险的一种）；
* 有人把 A 的 BOM 写成用 B、B 的 BOM 写成用 A → 展开时无限递归。

这四种都没有任何页面会报警。所以需要一条能对着**整个库**跑的检查，
而不是等用户说"我的分类下的东西没了"。

## 错误 vs 警告

``错误`` = 数据自相矛盾，必须修（退出码 1）。
``警告`` = 现在不影响渲染，但已经有"两个名字来源"或"多条根行"这类隐患 ——
它们不会自己变好，只是还没到发作的时候。
"""

from django.core.management.base import BaseCommand

from mdm.bom_tree import audit


class Command(BaseCommand):
    help = "审计 BOM 树结构（I1–I4 不变式 + B1/B2 + 环）"

    def handle(self, *args, **opts):
        report = audit()
        errors = report["errors"]
        warns = report["warnings"]
        verbose = int(opts.get("verbosity", 1)) >= 2

        for item in warns:
            detail = {k: v for k, v in item.items() if k != "code"}
            self.stdout.write(f"  ⚠ 警告 {item['code']}: {detail}")
        for item in errors:
            detail = {k: v for k, v in item.items() if k != "code"}
            self.stdout.write(self.style.ERROR(
                f"  ✗ 错误 {item['code']}: {detail}"))

        if errors:
            self.stdout.write(self.style.ERROR(
                f"BOM 树审计失败：{len(errors)} 个错误 / {len(warns)} 个警告"))
            # 非 0 退出码：CI 与部署脚本靠它拦住"树是坏的但没人知道"
            raise SystemExit(1)

        self.stdout.write(self.style.SUCCESS(
            f"BOM 树审计通过：I1/I2/I3/I4 与 B1/B2 全部成立，无环；"
            f"警告 {len(warns)} 条"))
        if not verbose and warns:
            self.stdout.write("（警告详情用 -v 2 查看）")
