"""Common Admin：用户车间授权（车间维度权限的维护入口）+ 数据字典配置。

数据字典为什么要在 Admin 里**拦删除**
------------------------------------
内置字典（seed_dicts 灌进来的那 8 类）是业务代码依赖的：
车间字典删掉，前端所有车间下拉框直接空白；
出库类型字典删掉，新增流水时没有类型可选。
而且这些是种子数据 —— 删了只能重新跑 seed_dicts 恢复，
中间这段时间系统是坏的。所以必须在删除入口就挡住。
"""

from django.contrib import admin
from django.contrib.auth.models import Group, Permission
# 2026-10-25 换回 unfold（此前 10-23 短暂用过 django-daisy）。
# 为什么基类要用 unfold 的而不是 Django 原生的：unfold 靠这个基类给 ModelAdmin
# 挂上它的筛选面板 / inline / 展开行等组件能力；用原生基类不报错，但后台会长成
# "带 unfold 外壳的 Django 原生后台"，细节上不统一。
from unfold.admin import ModelAdmin
from django import forms
from django.utils.html import format_html

from .models import (DictItem, DictType, SiteConfig, SystemSetting,
                     UserWorkshop)


@admin.register(UserWorkshop)
class UserWorkshopAdmin(ModelAdmin):
    """给用户**显式特批**可见车间（2026-11-13 起是例外入口，不是唯一入口）

    数据范围的唯一判据在 `common/workshop_scope.py`：
      · 这里有授权行 -> 特批例外优先，调岗不会把它抹掉；
      · 这里没行     -> 从 `Employee.org_unit` 派生（调岗即改范围）；
      · 管理层/超管  -> 不限车间，与本表无关。

    所以"没在这里授权"**不再等于**看不到任何数据：有档案的账号会跟着
    组织走。要给某人固定范围、不受组织调整影响，才来这里加一行。
    """
    list_display = ["user", "workshop", "workshop_display"]
    list_filter = ["workshop"]
    search_fields = ["user__username", "user__first_name"]
    autocomplete_fields = ["user"]

    @admin.display(description="车间", ordering="workshop")
    def workshop_display(self, obj):
        return obj.get_workshop_display()


# Group 默认已注册为 auth.GroupAdmin，先解绑再用 Unfold 皮肤接管
admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(ModelAdmin):
    """角色管理：roles.py 里的角色同步到 Group，成员在「用户管理」页分配"""
    list_display = ["name", "user_count", "perm_count"]
    search_fields = ["name"]
    # 正向 M2M（permissions）用 filter_horizontal 做勾选；
    # 角色成员（哪些用户属于这个角色）在「用户管理」页通过 User.groups 分配，
    # 这里不再重复编辑反向关系 —— 反向关系不是模型字段，塞进 raw_id_fields
    # 会 FieldDoesNotExist 让角色编辑页直接 500。
    filter_horizontal = ["permissions"]

    @admin.display(description="用户数")
    def user_count(self, obj):
        # Group → User 是「反向多对多」：正向是 User.groups 指向 Group，
        # 反向要通过 user_set 访问（user 只是 related_query_name，仅供
        # Group.objects.filter(user=xxx) 查询用，不能当属性访问）。
        # 历史上写成了 obj.user.count() → AttributeError，角色管理页整个 500。
        return obj.user_set.count()

    @admin.display(description="权限数")
    def perm_count(self, obj):
        return obj.permissions.count()


# ==================== 权限只读 ====================
# 注意：这里**不需要**先 unregister。
# 新版 Django 的 django/contrib/auth/admin.py 默认只注册了 Group 与 User，
# Permission 是未注册状态（老版本才默认注册）。对未注册的模型
# 调 admin.site.unregister 会抛 NotRegistered 让整个项目启动失败，
# 所以直接 @admin.register 即可（Group 那处需要 unregister，
# 因为它确实已被注册 —— 两者的处理方式不同，原因就在这里）。
@admin.register(Permission)
class PermissionAdmin(ModelAdmin):
    """权限项 —— **只读**。

    为什么必须做成只读（而不是简单"不给某些人看"）
    --------------------------------------------------
    Django 的权限是**代码定义**的：只有模型 `class Meta:` 里写了的
    `permissions = [...]` 才会在迁移时真正建出来，业务代码里的
    `user.has_perm("mes.change_workorder")` 也只认这一批。

    在这个页面手工新增一条权限，会产生"看起来有、后端不认"的假权限：
      - 页面里能看到、能勾给用户；
      - 但迁移记录里没有它，`has_perm()` 永远返回 False；
      - 用户被勾了这个权限后却依然什么也做不了，还查不出原因。
    这种假权限比没有权限更糟 —— 它会让排查陷进死胡同。

    所以这里：只允许查看，禁止新增 / 修改 / 删除。
    要新增权限，正规路径是改模型的 `Meta.permissions` 并生成迁移。
    """

    list_display = ["name", "codename", "content_type"]
    list_filter = ["content_type__app_label"]
    search_fields = ["name", "codename", "content_type__app_label"]

    # ---- 三个写操作全部关掉：按钮会直接消失，用户连点都点不到 ----
    # （而不是点了才报错 —— 报错会让人以为是系统故障）
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    # 只读 = 仍然可以看。这里**必须**保留 True，
    # 否则超管也看不到权限清单，排查"为什么这个按钮没出来"就没有依据了。
    def has_view_permission(self, request, obj=None):
        return True

    def get_actions(self, request):
        """把批量动作里的"删除所选"也去掉。

        批量删除是绕过 has_delete_permission 的另一条路径
        （同 DictTypeAdmin 的处理），两道门都要关。
        """
        actions = super().get_actions(request)
        if actions:
            actions.pop("delete_selected", None)
        return actions


# ==================== 数据字典 ====================
class DictItemInline(admin.TabularInline):
    """字典项直接内联在字典类型下编辑 —— 维护一个字典时不必来回切页面"""

    model = DictItem
    extra = 1
    fields = ["code", "label", "value", "sort_no", "is_active", "remark"]
    # 排序号给个默认值，内联新增时不用手填
    ordering = ["sort_no", "id"]


@admin.register(DictType)
class DictTypeAdmin(ModelAdmin):
    """字典类型维护"""

    list_display = ["code", "name", "item_count", "is_system", "remark"]
    list_filter = ["is_system"]
    search_fields = ["code", "name"]
    inlines = [DictItemInline]

    @admin.display(description="字典项数")
    def item_count(self, obj):
        return obj.items.count()

    @admin.display(boolean=True, description="系统内置")
    def is_system_flag(self, obj):
        return obj.is_system

    def has_delete_permission(self, request, obj=None):
        """内置字典不允许删除。

        注意这里返回 False 后，"删除"按钮会整个消失 ——
        这正是我们要的效果：用户连点都点不到，而不是点了才报错。
        列表页批量删除也走同一个方法，所以批量操作里的选中项同样删不掉。

        obj 为 None 表示"列表页的批量删除动作"，此时无法逐条判断 is_system，
        所以保守地**全部允许**，真正的拦截交给每行的确认页 ——
        对应下面的 get_actions 里去掉 delete。
        """
        if obj is not None and obj.is_system:
            return False
        return True

    def get_actions(self, request):
        """把内置字典的删除动作整个去掉。

        has_delete_permission 拦的是"删除按钮"，而批量 action 里的"删除所选"
        是另一条路径。这里直接把它从动作列表剔除。
        """
        actions = super().get_actions(request)
        if actions:
            actions.pop("delete_selected", None)
        return actions


@admin.register(DictItem)
class DictItemAdmin(ModelAdmin):
    """字典项维护（通常通过字典类型的内联编辑，这里用于跨字典检索）"""

    list_display = ["code", "label", "dict_type", "value", "sort_no",
                    "is_active", "remark"]
    list_filter = ["dict_type", "is_active"]
    search_fields = ["code", "label", "dict_type__name"]
    autocomplete_fields = ["dict_type"]

    def has_delete_permission(self, request, obj=None):
        # 同 DictTypeAdmin：内置字典下的项不可删除
        if obj is not None and obj.dict_type.is_system:
            return False
        return True


# ==================== 品牌配置 ====================
class SiteConfigForm(forms.ModelForm):
    """品牌配置的表单：给 logo 加扩展名白名单。

    为什么模型上用 FileField（而不是 ImageField）之后还得自己校验扩展名：
    FileField 什么文件都收。而 `/brand/logo/` 是**公开无鉴权**的端点，
    它按扩展名决定 Content-Type —— 有人上传一个 `logo.html`，
    这个端点就会以 `text/html` 返回它，等于在本站域下渲染任意页面（存储型 XSS）。
    模型层的那道白名单在 `common/branding.py::LOGO_TYPES`，
    视图层会拒绝服务；这里在**入口**就挡住，让管理员当场知道格式不行，
    而不是"保存成功了，但前台 logo 是坏的"（那正是最坏的失败方式）。
    """

    class Meta:
        model = SiteConfig
        fields = "__all__"

    def clean_logo(self):
        from common.branding import logo_content_type

        logo = self.cleaned_data.get("logo")
        # 已经是库里那份文件（没换图，只是改了别的字段）时不清洗 ——
        # logo 是 FileField，表单没重新上传时 cleaned_data 拿到的就是原文件对象，
        # 扩展名校验会重复跑一遍，白费功夫还可能因为文件被移走而误报。
        if not logo or not getattr(logo, "name", ""):
            return logo
        if not logo_content_type(logo.name):
            allowed = "svg / png / jpg / jpeg / webp / gif"
            raise forms.ValidationError(
                f"只支持图片格式：{allowed}（当前是 {logo.name}）")
        return logo


@admin.register(SiteConfig)
class SiteConfigAdmin(ModelAdmin):
    """站点配置（品牌 / 版权 / logo / 报表口径）—— 全系统只有一行。

    为什么要把"新增"和"删除"两个按钮关掉（而不是靠管理员自觉）：
    这张表是**单行表**，第二行的主键也会被强制成 1，保存时直接撞主键约束
    （IntegrityError 500）。与其让人点到一个必然报错的按钮，不如让它不存在。
    删除同理：删了之后每个页面的 `{{ site.brand_name }}` 会静默变成空字符串
    （标题变成 " · "），而页面不报错 —— 这种"看起来只是难看"的故障
    往往要等到用户投诉才会被发现。真删了也不算灾难：`SiteConfig.load()`
    会在下次访问时自动重建一条默认行。

    ## ⚠ `fieldsets` 是**白名单**，加字段必须来这里登记

    2026-10-30 加 `stale_days`（呆滞阈值）时踩到了这一点：模型上加完字段、
    迁移也跑了、接口读写都正常，但**后台编辑页里根本没有这个输入框**，
    而且不报任何错 —— 管理员只会觉得"这东西没法改"。
    所以现在有一条机器守卫把这条规则钉死：
    `common/tests.py::SiteConfigAdminFieldsetTests` 反向遍历模型字段，
    任何一个可编辑字段没出现在 fieldsets 里就红。
    （守卫写在测试里而不是注释里：注释挡不住下一次漏登记。）
    """

    form = SiteConfigForm
    # 单行表不需要列表页的"选中 N 项"操作，全在编辑页里改
    list_display = ["current_brand", "copyright_line", "logo_state", "updated_at"]
    readonly_fields = ["logo_preview", "created_at", "updated_at"]
    fieldsets = [
        ("品牌", {
            "fields": ["brand_name", "brand_subtitle"],
            "description": "品牌名会出现在浏览器标题、侧边栏品牌块、页脚版权行。",
        }),
        ("版权", {
            "fields": ["copyright_year", "copyright_suffix"],
            "description": "页脚版权行 = Copyright ©年份 + 品牌名 + 后缀。",
        }),
        ("Logo", {
            "fields": ["logo_preview", "logo", "logo_static"],
            "description": "上传留空则用内置静态图；建议用 svg（深浅主题下都清晰）。",
        }),
        # 报表口径单独一组，不和品牌混在一起：改品牌的人不一定该动报表口径，
        # 分组标题写清用途，管理员一屏就能看出"这一项影响的是报表页"。
        ("报表", {
            "fields": ["stale_days"],
            "description": "呆滞阈值是全厂默认口径；报表页 URL 上的 "
                           "?stale_days= 可临时覆盖，不改这里。",
        }),
        ("时间", {"fields": ["created_at", "updated_at"]}),
    ]

    @admin.display(description="当前品牌")
    def current_brand(self, obj):
        return str(obj)

    @admin.display(description="版权行")
    def copyright_line(self, obj):
        return obj.copyright_text

    @admin.display(description="Logo 来源")
    def logo_state(self, obj):
        return "已上传" if obj.logo else f"内置（{obj.logo_static}）"

    @admin.display(description="当前 Logo")
    def logo_preview(self, obj):
        """把当前生效的 logo 显示出来。

        为什么要有这个预览：管理员改了 logo 之后唯一的验证方式是"回到前台刷新看看"，
        而浏览器缓存会让旧图继续显示（本项目被这个坑过两次）。
        在后台就地显示一次"现在生效的是哪张图"，问题不用出后台就能发现。
        """
        from common.branding import logo_url

        if not obj or not obj.pk:
            return "保存后显示"
        url = logo_url(obj)
        return format_html(
            '<img src="{}" alt="当前 logo" '
            'style="height:34px;width:auto;background:#fff;border:1px solid #ddd;'
            'border-radius:6px;padding:4px">'
            '<div style="font-size:12px;color:#666;margin-top:4px">{}</div>',
            url, url)

    # ---- 单行表：只允许"改"，不允许"增/删" ----
    def has_add_permission(self, request):
        """已经有那一行时，"新增"按钮直接消失。

        为什么用 `exists()` 而不是 `load()`：
        `load()` 会**建**那一行 —— 于是打开后台看一眼配置，
        数据库里就凭空多出一条记录（在只读巡检时这属于意外的写操作）。
        """
        return not SiteConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def get_actions(self, request):
        """批量动作里的"删除所选"也要去掉 —— 它绕过 has_delete_permission。

        （同 DictTypeAdmin / PermissionAdmin 的处理，这是第三处了：
         Django 的删除有两条路径，只关一条等于没关。）
        """
        actions = super().get_actions(request)
        if actions:
            actions.pop("delete_selected", None)
        return actions



@admin.register(SystemSetting)
class SystemSettingAdmin(ModelAdmin):
    """键值配置（业务模块自己读的那种，见 `common/models.py::SystemSetting`）。

    为什么后台也给编辑入口：接口（如「质量管理 → 质检设置」）只暴露了
    少数几个 key；出错时运维需要能直接看到"这个 key 到底存了什么值"。
    只读 key/label/remark、可改 value，是为了避免手滑把 key 改掉 ——
    改掉 key 不报错，只是模块读不到、静默走默认值（最难查的一类）。
    """

    list_display = ("key", "value", "label", "updated_at", "updated_by")
    search_fields = ("key", "label", "value")
    ordering = ("key",)
    readonly_fields = ("key", "label", "remark", "created_at", "updated_at",
                       "created_by", "updated_by")

    def has_add_permission(self, request):
        # 新增必须带 key 且要有人写 label/remark；统一走接口或数据迁移更稳
        # （键是代码里的常量，后台临时造一个 key 没有任何模块会读它）。
        return False
