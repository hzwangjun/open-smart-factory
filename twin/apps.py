"""数字孪生 app 的应用配置。

`verbose_name` 会出现在 Django 后台（unfold）的左侧导航和面包屑上。
写成中文而不是 "twin"，是因为**用后台的人是车间管理员，不是程序员** ——
"数字孪生"他一眼知道点进去是什么，"Twin"他不知道。
"""

from django.apps import AppConfig


class TwinConfig(AppConfig):
    # 为什么不写 `name = "twin"` 就够、还要写 default_auto_field：
    # settings 里已经配了 DEFAULT_AUTO_FIELD，但那是"新模型的默认值"；
    # 显式写在 AppConfig 上，等于给这个 app 的每张表钉死 BigAutoField ——
    # 以后有人改全局设置，孪生表的类型不会跟着变（改主键类型的迁移代价极高）。
    default_auto_field = "django.db.models.BigAutoField"
    name = "twin"
    verbose_name = "数字孪生"

    def ready(self):
        from . import signals  # Register scene reference checks.
