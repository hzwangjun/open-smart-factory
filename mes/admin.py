"""Django Admin：TOC 绳 A1 的 PB 参数维护入口（先不做业务 UI）。

只登记 `TocPbParameter`（路线一条 / 全局默认至多一条）。
为什么先放 Admin：参数初值要等「近 3 个月实际放行→完工周期中位数」有数据后
才谈得上业务设定；在那之前给管理员一个可增改删的入口即可，不要先造表单页。
"""

from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import TocPbParameter


@admin.register(TocPbParameter)
class TocPbParameterAdmin(ModelAdmin):
    list_display = ("route", "is_global", "pb_hours", "source",
                    "set_at", "created_by", "remark")
    list_filter = ("is_global", "source")
    search_fields = ("route__code", "route__name", "remark")
    readonly_fields = ("set_at",)
    fields = ("route", "is_global", "pb_hours", "source",
              "set_at", "remark", "created_by")
