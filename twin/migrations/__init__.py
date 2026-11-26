"""这个文件必须存在，即使里面一行代码都没有。

Django 只认**带 `migrations` 包**的 app 能做迁移：`makemigrations twin` 第一步是
`import twin.migrations`，包不在就直接报错（而且错误信息不好懂）。
先把这个空包放好，等 DDL 定稿，`makemigrations twin` 才能正常产出 0001。

⚠ 现在这里**故意是空的**：本 app 还没有任何模型，产出空迁移是错的
   （空迁移会让"迁移到哪一步"这件事凭空多一级，回滚时多一个坑）。
   验收命令：`manage.py makemigrations twin --check --dry-run` → No changes detected
"""
