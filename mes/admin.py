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


# ---- TOC M1 约束档案（只做排障/数据订正入口；业务切换走 /api/v1/mes/toc-constraints/）----
from django import forms  # noqa: E402
from django.utils import timezone  # noqa: E402

from .models import TocConstraint, TocConstraintStatus  # noqa: E402


class TocConstraintAdminForm(forms.ModelForm):
    class Meta:
        model = TocConstraint
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        status_value = cleaned.get("status")
        if status_value == TocConstraintStatus.ACTIVE and not cleaned.get("confirmed_at"):
            # Admin 里直接标生效 = 本次保存由登录管理员人工确认，补确认时间戳。
            cleaned["confirmed_at"] = timezone.now()
        if status_value == TocConstraintStatus.CLOSED:
            if self.instance.is_primary:
                self.add_error(
                    "status",
                    "该档案当前是主约束，请通过接口 /close/ 关闭（会同时清掉主约束标记）")
            if not (cleaned.get("close_reason") or "").strip():
                self.add_error("close_reason", "关闭约束档案必须填写关闭原因")
            if not cleaned.get("closed_at"):
                cleaned["closed_at"] = timezone.now()
        return cleaned


@admin.register(TocConstraint)
class TocConstraintAdmin(ModelAdmin):
    form = TocConstraintAdminForm
    list_display = ("id", "workshop", "object_type", "object_ref",
                    "constraint_type", "status", "is_primary",
                    "buffer_hours", "review_on", "created_by", "created_at")
    list_filter = ("status", "constraint_type", "object_type", "workshop",
                   "is_primary")
    search_fields = ("object_ref", "rationale", "remark")
    readonly_fields = ("is_primary", "created_by", "created_at")
    fields = ("workshop", "object_type", "object_ref", "constraint_type",
              "status", "rationale", "review_on", "buffer_hours", "remark",
              "confirmed_by", "confirmed_at", "activated_on",
              "closed_by", "closed_at", "close_reason",
              "is_primary", "created_by", "created_at")

    def save_model(self, request, obj, form, change):
        now = timezone.now()
        if obj.created_by_id is None:
            obj.created_by = request.user
        if obj.status == TocConstraintStatus.ACTIVE:
            if obj.confirmed_at is None:
                obj.confirmed_at = now
            if obj.confirmed_by_id is None:
                obj.confirmed_by = request.user
            if obj.activated_on is None:
                obj.activated_on = timezone.localdate(obj.confirmed_at)
        if obj.status == TocConstraintStatus.CLOSED:
            if obj.closed_at is None:
                obj.closed_at = now
            if obj.closed_by_id is None:
                obj.closed_by = request.user
        super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        # 约束档案只能关闭、不能删除（关闭原因才是留痕；删掉等于没发生过）。
        return False
