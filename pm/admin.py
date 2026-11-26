"""PM 的 admin 注册（排障 / 数据订正的后路）。

为什么不做成一个"好看的后台管理页"：本模块的业务页面在 SPA 里，
admin 只承担两件事 —— 出事时能查到行、能改一格数据。
把它做成第二套业务界面，就会出现"两个地方都能改状态、规则却只有一处"
的老问题（状态机只在服务层，admin 是绕过它的）。

备注：admin 的编辑**不经过**服务层的状态机校验，但**会经过**模型层的
``clean()`` / ``save()``（四条保存不变式与数据库约束）。这是刻意的分工：
"数据不能自相矛盾"是模型的事，"状态怎么流转"是业务流程的事。
"""

from django.contrib import admin

from pm.models import (PmComment, PmDependency, PmLabel, PmProject,
                       PmProjectMember, PmRaci, PmWorkItem)


class PmProjectMemberInline(admin.TabularInline):
    model = PmProjectMember
    extra = 0
    autocomplete_fields = ["user"]


@admin.register(PmProject)
class PmProjectAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "customer", "status", "owner",
                    "plan_start", "plan_finish")
    list_filter = ("status",)
    search_fields = ("code", "name")
    autocomplete_fields = ["customer", "owner"]
    filter_horizontal = ("sales_orders",)
    inlines = [PmProjectMemberInline]


@admin.register(PmWorkItem)
class PmWorkItemAdmin(admin.ModelAdmin):
    list_display = ("title", "project", "kind", "status", "priority",
                    "assignee", "plan_start", "plan_finish", "progress")
    list_filter = ("kind", "status", "priority")
    search_fields = ("title",)
    # 关联工单 / 销售订单是**单据**：在 admin 里手输 id 一定会输错，
    # 用 autocomplete 至少能按单号搜到（对应 admin 都配了 search_fields）。
    autocomplete_fields = ["project", "parent", "assignee", "work_order",
                           "sales_order"]
    # 标签是多选：横向框一次能点多个，比逐个下拉快
    filter_horizontal = ("labels",)


@admin.register(PmProjectMember)
class PmProjectMemberAdmin(admin.ModelAdmin):
    list_display = ("project", "user", "role")
    list_filter = ("role",)
    autocomplete_fields = ["project", "user"]


# ==================== 协作层 ====================
# 这四张表的 admin 是**排障的后路**（不是业务界面）：
# 业务路径在 SPA 里，admin 只用来"出事后查一行、改一格"。
@admin.register(PmComment)
class PmCommentAdmin(admin.ModelAdmin):
    list_display = ("item", "author", "short_body", "created_at")
    list_filter = ("created_at",)
    search_fields = ("body",)
    autocomplete_fields = ["item", "author"]

    @admin.display(description="正文")
    def short_body(self, obj):
        """截断后的正文（列表里显示全文会把表格撑爆）。"""
        body = (obj.body or "").replace("\n", " ")
        return body[:40] + "…" if len(body) > 40 else body


@admin.register(PmRaci)
class PmRaciAdmin(admin.ModelAdmin):
    list_display = ("item", "user", "role")
    list_filter = ("role",)
    autocomplete_fields = ["item", "user"]


@admin.register(PmDependency)
class PmDependencyAdmin(admin.ModelAdmin):
    list_display = ("from_item", "to_item", "dep_type")
    list_filter = ("dep_type",)
    autocomplete_fields = ["from_item", "to_item"]


@admin.register(PmLabel)
class PmLabelAdmin(admin.ModelAdmin):
    list_display = ("name", "color", "created_at")
    list_filter = ("color",)
    search_fields = ("name",)
