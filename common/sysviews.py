"""系统管理 API：用户 / 角色权限 / 组织架构 / 下拉选项。

为什么单独一个文件而不是塞进 views.py
------------------------------------
views.py 现在只干一件事：数据字典。字典是"业务方自助维护的值集合"，
与"谁能登录、谁能看哪个车间"是完全不同的两类东西 ——
混在一个文件里，改权限逻辑时要先在几百行字典代码里找位置。

接口清单
--------
GET/POST/PATCH/DELETE  /api/v1/common/users/        用户维护
GET/PATCH              /api/v1/common/roles/        角色与权限
GET                    /api/v1/common/permissions/  权限清单（配置页勾选用）
GET                    /api/v1/common/role-options/ 角色可选项（菜单树 + 车间清单）
GET                    /api/v1/common/org/          组织架构总览（车间 + 授权）
GET                    /api/v1/common/choices/      下拉选项

几条写死在代码里的规则（比字段更重要）
------------------------------------
1. **用户名建后不可改**：它既是登录名，又是全库审计字段
   （`created_by` / `operator` 存的都是 username）。改一次，历史单据上的
   "谁干的"就指向一个不存在的人，而且**没有任何外键会报错**。
2. **不能删自己**：删完就把自己锁在系统外面，只能改数据库救回来。
3. **不能删最后一个超级管理员**：同理，救不回来。
4. **密码留空 = 不修改**：编辑用户时密码框是空的，如果按"空字符串"处理，
   每改一次姓名就会把那个人的密码清空。
"""

from django.contrib.auth.models import Group, Permission, User
from django.db.models import Count
from django.db import transaction
from django.core.exceptions import ObjectDoesNotExist

from rest_framework import serializers, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites, RequireAccountAdminWrites
from common.enums import WORKSHOP_LABELS, Workshop
from common.models import RoleProfile
from dashboard.roles import ROLES, permission_index, role_config
from common.search import apply_search

from .models import UserWorkshop


# 用户列表的可搜字段（输入内容时去哪几列找）。
# 形状：key（前端高级筛选可回传的 kw_field）→ (ORM 路径, 中文名)。
# 列表显示的是 用户名 / 姓名 / 邮箱 / 角色；前三个是文本列，角色在多对多关系上
# 且显示的是组名 —— 搜角色应该用筛选，不该让关键词去撞关系表（会带 JOIN）。
USER_SEARCH_FIELDS = {
    "username": ("username", "用户名"),
    "first_name": ("first_name", "姓名"),
    "email": ("email", "邮箱"),
}


def _permission_snapshot(obj, kind):
    if obj is None:
        return None
    if kind == "user":
        try:
            department = obj.employee.org_unit_id
        except ObjectDoesNotExist:
            department = None
        return {"is_active": obj.is_active, "is_superuser": obj.is_superuser,
                "roles": sorted(obj.groups.values_list("name", flat=True)),
                "workshops": sorted(UserWorkshop.objects.filter(user=obj).values_list("workshop", flat=True)),
                "department_id": department}
    cfg = role_config(obj.name) or {}
    return {"permissions": sorted(obj.permissions.values_list("content_type__app_label", "codename")),
            "menus": sorted(cfg.get("menus") or []),
            "workshops": sorted(cfg["workshops"]) if cfg.get("workshops") is not None else None,
            "readonly": bool(cfg.get("readonly", False))}


def _write_permission_audit(request, action, kind, target_id, name, before, after):
    if action == "update" and before == after:
        return
    from common.models import PermissionAuditEvent
    PermissionAuditEvent.objects.create(actor=request.user.get_username(), action=action,
        target_type=kind, target_id=str(target_id), target_name=str(name), before=before, after=after)


class PermissionAuditMixin:
    audit_kind = None

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        response = super().create(request, *args, **kwargs)
        obj = self.get_serializer_class().Meta.model._default_manager.get(pk=response.data["id"])
        _write_permission_audit(request, "create", self.audit_kind, obj.pk, str(obj), None, _permission_snapshot(obj, self.audit_kind))
        return response

    @transaction.atomic
    def update(self, request, *args, **kwargs):
        obj = self.get_object()
        # Lock the target while the mutation and audit snapshot are written.
        obj = obj.__class__._default_manager.select_for_update().get(pk=obj.pk)
        before = _permission_snapshot(obj, self.audit_kind)
        # Compare in memory only. Never store the credential or its hash in audit data.
        old_credential = obj.password if self.audit_kind == "user" else None
        response = super().update(request, *args, **kwargs)
        obj = obj.__class__._default_manager.get(pk=obj.pk)
        after = _permission_snapshot(obj, self.audit_kind)
        if self.audit_kind == "user" and obj.password != old_credential:
            after["credential_reset"] = True
        _write_permission_audit(request, "update", self.audit_kind, obj.pk, str(obj), before, after)
        return response

    @transaction.atomic
    def destroy(self, request, *args, **kwargs):
        obj = self.get_object()
        obj = obj.__class__._default_manager.select_for_update().get(pk=obj.pk)
        before, pk, name = _permission_snapshot(obj, self.audit_kind), obj.pk, str(obj)
        response = super().destroy(request, *args, **kwargs)
        _write_permission_audit(request, "delete", self.audit_kind, pk, name, before, None)
        return response


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def permission_audit_view(request):
    if not request.user.is_superuser:
        return Response({"detail": "仅超级管理员可以查看授权变更记录。"}, status=403)
    from common.models import PermissionAuditEvent
    fields = ("id", "actor", "action", "target_type", "target_id", "target_name", "before", "after", "created_at")
    return Response(list(PermissionAuditEvent.objects.values(*fields)))


# ==================== 用户 ====================
class SysUserSerializer(serializers.ModelSerializer):
    """用户维护序列化器。

    姓名存 `first_name`：Django 的 `get_full_name()` 就是 first_name + last_name，
    `dashboard/roles.py` 的 `display_name` 也取它 —— 全系统一个口径，
    不要另开一个 `display_name` 字段（那会变成两个姓名，迟早对不上）。
    """

    display_name = serializers.CharField(
        source="first_name", required=False, allow_blank=True)
    # write_only：密码永远不出现在响应里（连哈希都不给前端看）
    password = serializers.CharField(write_only=True, required=False,
                                     allow_blank=True, min_length=6)
    roles = serializers.SerializerMethodField()
    # 账号 ↔ 员工档案（2026-11-12）。实测 14 个账号里 9 个没有 Employee，
    # 而 31 个员工没有账号 —— 两边都对不上，审批按部门路由时这些人永远找不到。
    # 这里给出参 + 两个写入口，让管理员能把它们对上。
    department = serializers.SerializerMethodField()
    department_id = serializers.SerializerMethodField()
    # 三个都是"模型上没有的属性"，只能自己读写：
    # 读用 SerializerMethodField（走 employee 反向，可为空）；
    # 写从 initial_data 取 —— 与 perms 同一套做法（见 SysRoleSerializer 顶部注释）。
    employee_no = serializers.SerializerMethodField()
    # role_ids 既读又写（不加 write_only）：
    #   写 —— 前端提交 [组id] 设置角色；
    #   读 —— 回显当前的组 id 列表。
    # 之前只写了 write_only，响应里没有它，前端只能拿"角色名"去 /common/choices
    # 反查 id 来预填；choices 一挂，编辑用户的角色栏就会退化成手填 id。
    # 让后端直接回显，前端就不必依赖第二个接口。
    role_ids = serializers.PrimaryKeyRelatedField(
        source="groups", queryset=Group.objects.all(), many=True,
        required=False)
    workshops = serializers.SerializerMethodField()
    workshop_codes = serializers.ListField(
        child=serializers.CharField(), write_only=True, required=False)
    workshop_labels = serializers.SerializerMethodField()
    effective_scope_label = serializers.SerializerMethodField()
    scope_source_label = serializers.SerializerMethodField()
    readonly_role_label = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "display_name", "password", "email",
                  "is_active", "is_superuser", "roles", "role_ids",
                  "workshops", "workshop_codes", "workshop_labels",
                  "effective_scope_label", "scope_source_label", "readonly_role_label",
                  "department", "department_id", "employee_no",
                  "last_login", "date_joined"]
        read_only_fields = ["is_superuser", "last_login", "date_joined"]

    def _scope_preview(self, obj):
        from common.workshop_scope import _compute
        if not hasattr(self, "_scope_previews"):
            self._scope_previews = {}
        if obj.pk not in self._scope_previews:
            self._scope_previews[obj.pk] = _compute(obj)
        return self._scope_previews[obj.pk]

    def get_effective_scope_label(self, obj):
        from common.enums import Workshop
        codes, _ = self._scope_preview(obj)
        labels = dict(Workshop.choices)
        value = "不限车间" if codes is None else ("、".join(labels.get(c, "未识别车间") for c in sorted(codes)) or "无车间范围")
        return value if obj.is_active else "账号已停用；配置范围：" + value

    def get_scope_source_label(self, obj):
        _, source = self._scope_preview(obj)
        return {"superuser": "超级管理员", "role_unrestricted": "角色不限车间", "explicit": "个人显式授权", "org": "所属组织", "role_declared": "角色配置", "none": "未配置范围", "anonymous": "未登录"}.get(source, "来源未知")

    def get_readonly_role_label(self, obj):
        from dashboard.roles import role_config
        if obj.is_superuser:
            return "超级管理员不受只读角色限制"
        readonly = any((role_config(name) or {}).get("readonly", False) for name in obj.groups.values_list("name", flat=True))
        return "只读限制生效（适用接口）" if readonly else "未配置只读角色"

    def get_roles(self, obj):
        return [g.name for g in obj.groups.all()]

    def get_workshops(self, obj):
        return [w.workshop for w in obj.workshop_scopes.all()]

    def _employee(self, obj):
        try:
            return obj.employee
        except Exception:
            return None

    def get_department_id(self, obj):
        emp = self._employee(obj)
        return emp.org_unit_id if emp and emp.org_unit_id else None

    def get_employee_no(self, obj):
        emp = self._employee(obj)
        return emp.employee_no if emp else ""

    def get_department(self, obj):
        """所属部门名；没有员工档案返回空串。

        为什么用 SerializerMethodField 而不是 `source="employee.org_unit.name"`：
        `employee` 是可为空的 OneToOne，**反向为空时 DRF 会抛
        RelatedObjectDoesNotExist**，整个用户列表直接 500 —— 而"没档案"
        恰恰是当前 9/14 的常态。所以必须自己 try。
        """
        try:
            emp = obj.employee
        except Exception:
            return ""
        return emp.org_unit.name if emp and emp.org_unit_id else ""

    def _save_employee(self, user, department_id, employee_no):
        """把账号绑到员工档案上；department_id=None 表示解绑。

        ## 为什么允许"解绑"而不是删档案

        员工是**人事事实**（他在哪个部门、什么时候入职），账号是**登录凭证**。
        员工离职只是账号停用，档案要留着算工龄与历史单据归属。所以解绑只把
        `Employee.user` 置空，不删行。

        ## 工号从哪来

        建档案必须填工号（唯一且必填）。页面留空时自动生成 `A-<用户名>`：
        手工建 31 个档案时，"想一个不重复的工号"是纯粹的摩擦。
        冲突了就报错让人改，不偷偷加后缀 —— 加了后缀的工号对对账毫无用处。
        """
        from mdm.models import Employee, OrgUnit

        try:
            emp = user.employee
        except Exception:
            emp = None

        # 表单传空值时是 "" 而不是 None（<select> 的空选项），两者都要当"解绑"。
        # 只判 None 的话，用户清空下拉会走到下面 `OrgUnit.objects.filter(pk="")`
        # —— SQLite 上不报错但查不到，于是返回"部门不存在" 400，
        # 而用户以为自己在解绑。
        if department_id in (None, "", "null", "None"):
            department_id = None

        if department_id is None:
            if emp is not None and emp.user_id == user.pk:
                emp.user = None
                emp.save(update_fields=["user"])
            return

        unit = OrgUnit.objects.filter(pk=department_id).first()
        if unit is None:
            raise ValidationError({"department_id": "部门不存在"})
        name = user.get_full_name() or user.username
        if emp is not None:
            emp.org_unit = unit
            if not emp.name:
                emp.name = name
            emp.user = user
            if employee_no:
                emp.employee_no = employee_no
            emp.save()
            return
        no = (employee_no or "").strip() or f"A-{user.username}"[:32]
        if Employee.objects.filter(employee_no=no).exists():
            raise ValidationError({"employee_no": f"工号 {no} 已被占用，请换一个"})
        Employee.objects.create(employee_no=no, name=name, org_unit=unit, user=user)

    def get_workshop_labels(self, obj):
        return [WORKSHOP_LABELS.get(w.workshop, w.workshop)
                for w in obj.workshop_scopes.all()]

    def validate_username(self, v):
        v = (v or "").strip()
        if not v:
            raise ValidationError("用户名不能为空")
        return v

    def validate_workshop_codes(self, codes):
        bad = [c for c in codes if c not in WORKSHOP_LABELS]
        if bad:
            raise ValidationError(f"未知车间编码：{bad}")
        return codes

    def _save_workshops(self, user, codes):
        """车间授权是"全量覆盖"语义：页面提交的是"这个人最终应该看哪几个车间"。

        不用增量（add/remove）的原因：增量需要前端先读原值再算差集，
        两个人同时改同一个人就会互相覆盖，而全量覆盖至少结果确定。
        """
        UserWorkshop.objects.filter(user=user).delete()
        UserWorkshop.objects.bulk_create(
            [UserWorkshop(user=user, workshop=c) for c in codes])

    def create(self, validated_data):
        password = validated_data.pop("password", "") or ""
        groups = validated_data.pop("groups", [])
        codes = validated_data.pop("workshop_codes", [])
        data = self.initial_data or {}
        dept_id = data.get("department_id", None)
        emp_no = data.get("employee_no", "") or ""
        user = User(**validated_data)
        if not password:
            raise ValidationError({"password": "新建用户必须设置密码"})
        user.set_password(password)
        user.save()
        user.groups.set(groups)
        self._save_workshops(user, codes)
        self._save_employee(user, dept_id, emp_no)
        return user

    def update(self, instance, validated_data):
        # 用户名建后不可改：它既是登录名，又是全库审计字段的键
        # （created_by / operator 存的都是 username）。改一次，历史单据上的
        # "谁干的"就指向一个不存在的人，而且没有任何外键会报错。
        # 前端已把该字段置灰，这里是后端兜底 —— 前端置灰不是权限。
        validated_data.pop("username", None)

        password = validated_data.pop("password", "") or ""
        groups = validated_data.pop("groups", None)
        codes = validated_data.pop("workshop_codes", None)
        # 用 sentinel 区分"没传"与"传了 null"：没传=不动档案，
        # 传 null=解绑。两者混为一谈会让"改个姓名"顺手把部门清掉。
        data = self.initial_data or {}
        dept_id = data.get("department_id", "__keep__")
        emp_no = data.get("employee_no", "") or ""
        for k, v in validated_data.items():
            setattr(instance, k, v)
        # 密码留空 = 不修改（编辑用户时密码框是空的，按空串处理会清掉密码）
        if password:
            instance.set_password(password)
        instance.save()
        if groups is not None:
            instance.groups.set(groups)
        if codes is not None:
            self._save_workshops(instance, codes)
        if dept_id != "__keep__":
            self._save_employee(instance, dept_id, emp_no)
        elif emp_no:
            from mdm.models import Employee
            try:
                employee = instance.employee
            except Employee.DoesNotExist:
                raise ValidationError({"employee_no": "请先关联员工所属部门，再修改工号。"})
            self._save_employee(instance, employee.org_unit_id, emp_no)
        return instance


class RequireUserDirectoryRead(BasePermission):
    """账号资料属于管理数据，读取与菜单可见性分开判定。"""

    message = "没有查看账号资料的权限。"

    def has_permission(self, request, view):
        if request.method not in ("GET", "HEAD"):
            return True
        user = request.user
        return bool(user and user.is_authenticated and (
            user.is_superuser or user.has_perm("auth.view_user")
            or user.has_perm("auth.change_group")))


class SysUserViewSet(PermissionAuditMixin, viewsets.ModelViewSet):
    audit_kind = "user"
    serializer_class = SysUserSerializer
    # 写操作必须显式持有 auth.change_group（2026-11-12）：菜单可见性不是授权，
    # 只挂 IsAuthenticated 等于任何登录账号都能给自己建超管。见 common/api.py
    # 的 RequireAccountAdminWrites 注释。
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites,
                          RequireAccountAdminWrites, RequireUserDirectoryRead]

    def get_queryset(self):
        qs = User.objects.prefetch_related("groups", "workshop_scopes")
        # 搜索走 common.search（与全站其它列表页同一套规则）：
        # 不选字段 = 三个字段 OR 模糊搜 + 主键精确命中；选 ID 则只按主键搜。
        qs, _ = apply_search(qs, self.request, USER_SEARCH_FIELDS)
        active = self.request.query_params.get("is_active", "")
        if active in ("true", "false"):
            qs = qs.filter(is_active=(active == "true"))
        return qs.order_by("username")

    def perform_update(self, serializer):
        target = self.get_object()
        # 非超管不能修改超管（否则任何有写权限的人都能给超管改密码）
        if target.is_superuser and not self.request.user.is_superuser:
            raise ValidationError({"detail": "只有超级管理员可以修改超级管理员"})
        # 不能停用自己
        if target.pk == self.request.user.pk:
            if serializer.validated_data.get("is_active") is False:
                raise ValidationError({"detail": "不能停用自己的账号"})
        serializer.save()

    def perform_destroy(self, instance):
        if instance.pk == self.request.user.pk:
            raise ValidationError({"detail": "不能删除自己的账号"})
        if instance.is_superuser:
            left = User.objects.filter(is_superuser=True, is_active=True).count()
            if left <= 1:
                raise ValidationError({"detail": "这是最后一个超级管理员，不能删除"})
            if not self.request.user.is_superuser:
                raise ValidationError({"detail": "只有超级管理员可以删除超级管理员"})
        instance.delete()


# ==================== 角色 / 权限 ====================
class SysRoleSerializer(serializers.ModelSerializer):
    """角色 = Django 的 Group + 一行 RoleProfile（2026-11-12 起可在页面上新增）。

    ## 一个角色由两半组成

    | 一半 | 存哪 | 管什么 |
    |---|---|---|
    | `Group` + `permissions` | 数据库（Django 自带） | 名字、成员、**接口权限**（`view_product` 这类 codename） |
    | `RoleProfile` | 数据库（本项目新增） | **菜单可见性**、车间范围、是否只读 |

    原先第二半只存在于 `dashboard/roles.py` 的 `ROLES` 字典（代码），
    于是页面上的"新增角色"必然是个空壳：`ROLES.get("新角色")` 是 None，
    `user_profile()` 的菜单回落成 `["home"]` —— 能建、能授权、但只看得见一个菜单，
    而且不报错。所以那一年 `create` 是被直接挡掉的。现在第二半进了表，
    `create` 才能真的可用。

    ## perms 的读写为什么这么绕（这段是历史坑，别删）

    它既是**输出**（页面展示当前有哪些权限），又是**输入**（PATCH 设置权限），
    但模型上没有 `perms` 这个属性（权限在 ManyToMany 的 permissions 上）。
    所以不能声明成普通字段（读会 AttributeError），也不能用 SerializerMethodField
    （它是只读的，写在 initial_data 里的 perms 会被静默丢弃 ——
      上一版就是这么错的：页面提交了权限，接口返回 200，权限一个没变）。

    做法：Meta.fields 里不放 perms；读的时候在 to_representation 补上；
    写的时候从 initial_data 取、在 validate 里校验、在 create/update 里落库。
    """

    user_count = serializers.SerializerMethodField()
    perm_count = serializers.SerializerMethodField()
    # 以下四个不在 Group 上 → 必须显式声明，否则 ModelSerializer 会去模型里找。
    menus = serializers.ListField(child=serializers.CharField(), required=False,
                                  allow_empty=True)
    # allow_null=True 是语义的一部分：None = 不限车间（管理层），[] = 无车间。
    # 把 None 当"没传"处理，就会把管理层的"不限"退化成"一个车间都看不到"。
    workshops = serializers.JSONField(required=False, allow_null=True)
    readonly = serializers.BooleanField(required=False)
    note = serializers.CharField(required=False, allow_blank=True, max_length=200)
    source = serializers.SerializerMethodField()

    class Meta:
        model = Group
        # ⚠ `perms` **不能**出现在 fields 里：它不是 Group 的属性，
        # 而是 permissions 多对多的投影。写进 fields 会让 DRF 去模型里找
        # `Group.perms`，直接 500（ImproperlyConfigured）。读由
        # `to_representation` 补，写由 `validate` + `create/update` 落库。
        fields = ["id", "name", "user_count", "perm_count",
                  "menus", "workshops", "readonly", "note", "source"]
        # name 可写（新增需要），但"改已有角色的名字"在 validate 里挡死：
        # 名字是 ROLES 的键、UserWorkshop 授权的键、演示账号 role 参数的键。

    def get_user_count(self, obj):
        n = getattr(obj, "user_count", None)
        return n if n is not None else obj.user_set.count()

    def get_perm_count(self, obj):
        n = getattr(obj, "perm_count", None)
        return n if n is not None else obj.permissions.count()

    def get_source(self, obj):
        """这个角色的菜单/车间/只读来自哪：`db`（页面配的）或 `code`（ROLES 声明）。

        必须出参：排障时最常见的问题是"我改了菜单为什么不生效"，答案往往是
        "这个角色的行还没建，读的还是代码声明"—— 没有这个字段就只能靠猜。
        """
        cfg = role_config(obj.name)
        return cfg["source"] if cfg else "none"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["perms"] = list(
            instance.permissions.values_list("codename", flat=True))
        cfg = role_config(instance.name)
        # 有配置行时用行的值；没有就用回落值（ROLES 声明）。
        # 这样列表页显示的是"这个角色**实际**是什么样"，不是"行里存了什么" ——
        # 后者在没有行时全是默认值，看起来像"这个角色被清空了"。
        if cfg is not None:
            data["menus"] = cfg["menus"]
            data["workshops"] = cfg["workshops"]
            data["readonly"] = cfg["readonly"]
        row = RoleProfile.objects.filter(name=instance.name).first()
        data["note"] = row.note if row else ""
        return data

    # ---------------- 校验 ----------------
    def validate_name(self, value):
        name = (value or "").strip()
        if not name:
            raise ValidationError("角色名不能为空")
        if len(name) > 64:
            raise ValidationError("角色名最多 64 个字符")
        # 改名会静默摧毁三处按名字的引用（ROLES / UserWorkshop / 演示账号），
        # 所以已有角色一律只读 name；新增时才允许填。
        if self.instance is not None and name != self.instance.name:
            raise ValidationError(
                "角色名建后不可改：它是菜单白名单、车间授权、演示账号的引用键，"
                "改名会让相关账号突然看不到菜单，而且不会报错。"
                "要换名字请新建一个角色并把成员迁过去")
        if self.instance is None and Group.objects.filter(name=name).exists():
            raise ValidationError(f"角色「{name}」已存在")
        return name

    def validate_menus(self, value):
        from dashboard.roles import MENUS

        unknown = [m for m in value if m not in MENUS]
        if unknown:
            raise ValidationError(f"未知菜单：{sorted(set(unknown))}")
        # 去重保序：顺序不影响渲染（左侧栏按 MENUS 声明排序），
        # 但重复项会让"可见菜单数"这个读数虚高，排查时误导。
        out = []
        for m in value:
            if m not in out:
                out.append(m)
        return out

    def validate_workshops(self, value):
        if value is None:
            return None
        if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
            raise ValidationError("workshops 必须是车间 code 数组，或 null（不限）")
        known = {c for c, _ in Workshop.choices}
        unknown = [x for x in value if x not in known]
        if unknown:
            raise ValidationError(f"未知车间：{sorted(set(unknown))}")
        return list(dict.fromkeys(value))

    def validate(self, attrs):
        data = self.initial_data or {}

        # ---- perms：未知编码必须报错，不能忽略 ----
        # 忽略的话页面显示"保存成功"，但那个权限没生效，排查时会以为是自己点错了。
        if "perms" in data:
            perms = data.get("perms")
            if not isinstance(perms, list) or any(not isinstance(x, str) for x in perms):
                raise ValidationError({"perms": "perms 必须是权限编码数组"})
            known = set(Permission.objects.filter(codename__in=perms)
                        .values_list("codename", flat=True))
            missing = set(perms) - known
            if missing:
                raise ValidationError({"perms": f"未知权限：{sorted(missing)}"})
            self._perms = perms
        else:
            self._perms = None

        # ---- 新建：菜单与车间必须**显式**给 ----
        # 这两个字段的默认值都是"放权"方向（空菜单至少还能看 home，
        # 车间 null 就是全厂）。允许"不传就等于默认"，等于让一次漏传变成
        # 静默放权 —— 事后没人查得出来。
        if self.instance is None:
            if "menus" not in data:
                raise ValidationError({"menus": "新建角色必须选择可见菜单"})
            if "workshops" not in data:
                raise ValidationError(
                    {"workshops": "新建角色必须指定车间范围：null = 不限车间，[] = 不授权任何车间"})
        return attrs

    # ---------------- 落库 ----------------
    def _extras(self, validated_data):
        """把 RoleProfile 的四个字段从 validated_data 里摘出来。"""
        return {k: validated_data.pop(k) for k in
                ("menus", "workshops", "readonly", "note") if k in validated_data}

    def create(self, validated_data):
        extras = self._extras(validated_data)
        name = validated_data["name"]
        # 名字恰好是 ROLES 声明过的（管理员删了组又重建）：沿用声明里的默认权限。
        # 这不是"偷偷给权限"——`ROLES` 本来就是这套角色的默认声明，
        # 只是它原先只在 `sync_roles()` 里首次建组时被应用一次。
        # 显式传了 perms 时一定以显式为准（下面这行就是让它不覆盖）。
        declared = ROLES.get(name) or {}
        perms = self._perms if self._perms is not None else list(declared.get("perms") or [])
        group = Group.objects.create(**validated_data)
        if perms:
            group.permissions.set(Permission.objects.filter(codename__in=perms))
        # 配置行**必须**建：新角色不在 ROLES 里，没有这一行就查不到任何菜单，
        # 角色会静默退化成"只看得见生产总览"。
        RoleProfile.objects.update_or_create(
            name=name,
            defaults={"menus": extras.get("menus", []),
                      "workshops": extras.get("workshops"),
                      "readonly": extras.get("readonly", False),
                      "note": extras.get("note", "")},
        )
        return group

    def update(self, instance, validated_data):
        extras = self._extras(validated_data)
        instance = super().update(instance, validated_data)
        if self._perms is not None:
            # 全量覆盖：页面提交的是"这个角色最终应该有哪些权限"
            instance.permissions.set(
                Permission.objects.filter(codename__in=self._perms))
        if extras:
            # ⚠ 这里先算**回落值**再覆盖，不能直接 update_or_create(defaults=extras)。
            # 原因具体：仓管员这类角色原本只有 ROLES 声明、没有表行；管理员在页面上
            # 只改了菜单（extras = {"menus": [...]}），如果直接落库，workshops 会取
            # 模型默认值 None = **不限车间**。而它原来声明的是 None 也一样……但
            # 车间主任声明的是 []（一个车间都没有），被这么改一次就变成全厂可见 ——
            # 一次"改菜单"顺手放开了数据范围，且没有任何提示。
            base = role_config(instance.name) or {"menus": [], "workshops": [],
                                                  "readonly": False}
            payload = {
                "menus": extras.get("menus", base["menus"]),
                "workshops": extras.get("workshops", base["workshops"])
                if "workshops" in extras else base["workshops"],
                "readonly": extras.get("readonly", base["readonly"]),
                "note": extras.get("note", ""),
            }
            RoleProfile.objects.update_or_create(name=instance.name, defaults=payload)
        return instance


class SysRoleViewSet(PermissionAuditMixin, viewsets.ModelViewSet):
    audit_kind = "role"
    """角色的增改查。

    注意：**不需要新增/删除角色时改代码**，但 `dashboard/roles.py` 里的
    `ROLES` 仍是"角色的默认权限声明"。`sync_roles()` 只在角色**首次创建**时
    应用默认权限；已存在的角色不会被覆盖，否则这里改完、下次跑种子就白改。
    """

    serializer_class = SysRoleSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites,
                          RequireAccountAdminWrites]

    def create(self, request, *args, **kwargs):
        """新增角色（2026-11-12 起允许）。

        这一条以前是**直接 raise** 挡掉的，原因很实在：角色由
        `dashboard/roles.py` 的 `ROLES` 字典声明，菜单可见性只从那里读，
        页面上建一个名字，代码里没有任何地方认识它 —— 是个"能建、能授权、
        但只看得见生产总览"的空壳，而且不报错。

        现在挡住了病根而不是症状：菜单/车间/只读搬进了 `RoleProfile` 表
        （表优先、`ROLES` 兜底），所以新建的角色有地方存"能看到哪些菜单"。
        序列化器还会在新建时**强制要求** `menus` 与 `workshops` 显式给值 ——
        这两个字段的默认值都指向"放权"，漏传不能等于默认。

        另外：名字如果正好是 `ROLES` 里声明过的（管理员删了组又重建），
        会把声明里的默认权限带上，省得从零勾 49 个 codename。
        """
        return super().create(request, *args, **kwargs)

    def perform_destroy(self, instance):
        from common.models import DeptRoleTemplate

        if instance.user_set.exists():
            raise serializers.ValidationError({"detail": "该角色仍有账号使用，请先移除账号角色。"})
        # JSON containment differs across databases; compare complete role names.
        if any(instance.name in (roles or []) for roles in
               DeptRoleTemplate.objects.values_list("roles", flat=True)):
            raise serializers.ValidationError({"detail": "该角色仍被部门默认角色引用，请先调整部门模板。"})
        super().perform_destroy(instance)

    def get_queryset(self):
        return Group.objects.annotate(
            user_count=Count("user", distinct=True),
            perm_count=Count("permissions", distinct=True),
        ).order_by("name")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def permissions_view(request):
    """权限清单，按「模型」分组，给角色配置页勾选。

    分组用模型的 verbose_name（如"销售订单"）而不是 app_label：
    给业务人员看的是"销售订单的查看/新增/修改/删除"，
    而不是 "om.salesorder" 这种只有开发看得懂的标识。

    每条出参四个键：`codename`（写回用）、`label`（中文，给人看）、
    `raw`（Django 原始英文名，悬停可看）、`action`（add/change/delete/view/other，
    前端按它排序与做「只勾查看」这类批量操作）。
    """
    # 与角色抽屉的菜单树共用一次索引：两处的中文名必须**逐字相同**，
    # 否则同一个权限在"菜单下"叫「查看生产工单」、在"其他权限"里叫别的。
    _by_code, by_model, _known = permission_index()
    groups = [{"app": g["label"], "model": g["key"].partition(".")[2],
               "key": g["key"], "items": g["perms"]}
              for g in by_model.values()]
    groups.sort(key=lambda x: x["app"])
    return Response({"groups": groups})


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def role_options_view(request):
    """角色的**可选项**：菜单树 + 车间清单（角色配置抽屉用）。

    为什么和 `permissions_view` 分两个端点：两者的调用节奏与体量差一个量级。
    权限有 551 条、只在抽屉打开时取一次；菜单 54 条、车间 7 条，
    合在一起会让"只想画菜单树"的地方也拖上 551 条权限。

    菜单为什么给 `group`（原名）而不是改名后的 `group`：这里的用途是**配置**，
    要按组全选/反选。分组改名是「菜单配置」页的展示层覆盖（`MenuLayout.titles`），
    拿它来做配置分组，管理员改一次组名，这里的全选范围就会跟着变 —— 配置与展示
    互相污染。
    """
    from dashboard.roles import MENUS, MENUS_WITHOUT_MODEL, menu_requirements

    req = menu_requirements()
    menus = [{
        "id": mid, "title": title, "group": group, "icon": icon,
        # 这个菜单要读的模型权限（进页面至少要有的）+ 可能用到的写权限（仅提示）。
        # 前端据此展示"菜单 → 权限"的关联，并在勾菜单时自动补 view。
        "requires": req.get(mid, {}).get("view", []),
        "writes": req.get(mid, {}).get("write", []),
        # 两级树的第二级：按模型分组的查/改/删。前端直接渲染，不再自己反查中文名。
        "models": req.get(mid, {}).get("models", []),
        # 没有对应模型的页面（运维 / 数据分析）：前端显示"权限由专门判据管"，
        # 而不是显示"需 0 项"让人以为漏配了。
        "no_model": mid in MENUS_WITHOUT_MODEL,
    } for mid, (title, group, icon) in MENUS.items()]
    groups = []
    for m in menus:
        if m["group"] not in groups:
            groups.append(m["group"])
    return Response({
        "menus": menus,
        "menu_groups": groups,
        "workshops": [{"value": code, "label": label}
                      for code, label in Workshop.choices],
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def dept_templates_view(request):
    """部门 → 默认角色模板（2026-11-12，P2）。

    返回三段（口径见 `dashboard/roles.py::dept_template_overview`）：

      · `depts`        —— 各部的有效模板 + `source`（db / code / none）
      · `unused_roles` —— 没有任何部门默认引用的角色
      · `known_roles`  —— 勾选清单（Group ∪ ROLES）

    ## 为什么「反向清单」也在服务端算

    前端要显示"销售员没有部门模板"就得做一次集合运算，而"哪些角色存在"
    在服务端本来就是一次查询（Group 表）。放到前端算等于多一次请求，
    且两端的"角色存在"定义迟早分叉：前端只知道 Group，会漏掉
    `ROLES` 里声明过、但还没 `sync_roles()` 的角色。
    """
    from dashboard.roles import dept_template_overview

    return Response(dept_template_overview())


@api_view(["PUT", "DELETE"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites,
                     RequireAccountAdminWrites])
@transaction.atomic
def dept_template_detail_view(request, org_code):
    """设置某个部门的默认角色模板（全量覆盖）。

    ## 为什么只认部门层（kind=dept）

    模板是给"新建账号选部门"用的，而账号表单的「所属部门」下拉只列
    `kind=dept`（见 `app.js::loadChoices`）。给车间（team）或厂区（site）
    存一份模板，界面上永远用不到 —— 那是一条没人读、也没人删的死数据。

    ## 为什么校验角色名存在

    `roles` 存的是名字而不是外键，写错一个字不会报错，只会在新建账号时
    静默漏掉一个角色。这里按 `known_roles`（Group ∪ ROLES）逐项校验。

    ## 为什么 `[]` 是合法值

    清空模板是真实操作：某部门决定"新人一律手工授权"，就该能清。
    与 `DeptRoleTemplate` 模型注释里的"已知缺口"语义一致。
    """
    from django.contrib.auth.models import Group

    from dashboard.roles import DEPT_ROLE_TEMPLATES, ROLES
    from mdm.models import OrgUnit

    from common.models import DeptRoleTemplate

    unit = OrgUnit.objects.filter(code=org_code, kind="dept").first()
    if unit is None:
        return Response({"detail": f"部门 {org_code} 不存在（模板只支持部门层）"},
                        status=404)

    old_row = DeptRoleTemplate.objects.filter(org_code=org_code).values("roles").first()
    before = {"roles": old_row["roles"]} if old_row else None

    if request.method == "DELETE":
        """删掉库行 = 回落代码声明（「恢复默认」）。

        为什么需要这条而不是"PUT 回代码里那份值"：代码声明将来会改
        （加了个角色、去掉一个），而库里那份写死的值不会跟着变。
        界面说"恢复默认"，语义就该是"以后跟着代码走"，不是"复制一份快照"。
        """
        deleted, _ = DeptRoleTemplate.objects.filter(org_code=org_code).delete()
        # 回落后的来源取决于**代码里有没有声明这个部门**：有 → code，
        # 新增部门没声明 → none（界面给"去设置"引导）。不能一律写 code。
        source = "code" if org_code in DEPT_ROLE_TEMPLATES else "none"
        if deleted:
            _write_permission_audit(request, "delete", "department_template", org_code, unit.name, before, None)
        return Response({"org_code": org_code, "deleted": bool(deleted),
                         "source": source})

    roles = request.data.get("roles")
    if not isinstance(roles, list) or any(not isinstance(x, str) for x in roles):
        return Response({"detail": "roles 必须是角色名数组"}, status=400)
    roles = list(dict.fromkeys(roles))       # 去重且保序：界面上顺序是展示顺序
    if len(roles) > 8:
        return Response({"detail": "一个部门最多 8 个默认角色"}, status=400)

    known = set(ROLES.keys()) | set(Group.objects.values_list("name", flat=True))
    unknown = [r for r in roles if r not in known]
    if unknown:
        return Response({"detail": f"角色不存在：{unknown}。请先在角色权限页新建"},
                        status=400)
    note = str(request.data.get("note") or "")[:200]

    DeptRoleTemplate.objects.update_or_create(
        org_code=org_code, defaults={"roles": roles, "note": note})
    _write_permission_audit(request, "update" if before is not None else "create", "department_template", org_code, unit.name, before, {"roles": roles})
    return Response({"org_code": org_code, "name": unit.name,
                     "roles": roles, "note": note, "source": "db"})


# ==================== 组织架构 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def org_view(request):
    """组织架构总览：车间 + 谁被授权看它。

    **必须知道的事实**：车间现在是代码里的枚举（`common/enums.py:Workshop`），
    不是数据表。所以这一页只能"看"和"授权"，不能新增/改名车间。
    要做成可维护的组织架构（工厂→厂区→车间→产线），得先把 Workshop 表化，
    那是 V1.2 的主数据改造，不能在这一页里偷偷实现。
    """
    from dashboard.roles import ROLES

    users_by_ws = {}
    for uw in UserWorkshop.objects.select_related("user").all():
        users_by_ws.setdefault(uw.workshop, set()).add(uw.user_id)

    roles_by_ws = {}
    roles_all = []          # workshops is None = 不限车间（管理层）
    roles_none = []         # workshops == []   = 未授权任何车间
    for name, cfg in ROLES.items():
        ws = cfg.get("workshops", None)
        if ws is None:
            roles_all.append(name)
            continue
        if not ws:
            roles_none.append(name)
            continue
        for code in ws:
            roles_by_ws.setdefault(code, []).append(name)

    workshops = []
    for code, label in Workshop.choices:
        # 「不限车间」的角色对该车间同样有效，必须算进来。
        #
        # 上一版只按"显式列出的车间"聚合，而 ROLES 里绝大多数角色是
        # workshops=None（管理层），于是每一行的 role_count 都是 0 ——
        # 这一页看起来像坏了。口径要按"谁能看到这个车间"来算，
        # 而不是"谁被点名授权了这个车间"。
        names = sorted(set(roles_by_ws.get(code, ())) | set(roles_all))
        workshops.append({
            "code": code, "label": label,
            "user_count": len(users_by_ws.get(code, ())),
            "role_count": len(names),
            "roles": names,
        })

    return Response({
        "workshops": workshops,
        "roles": [{"name": name,
                   "workshops": list(cfg.get("workshops") or []),
                   "workshops_all": cfg.get("workshops", None) is None,
                   "workshops_none": cfg.get("workshops", None) == [],
                   "user_count": Group.objects.filter(name=name)
                   .aggregate(n=Count("user"))["n"] or 0}
                  for name, cfg in ROLES.items()],
        "roles_all_workshops": roles_all,
        "roles_no_workshop": roles_none,
        "note": "车间当前是代码枚举，不支持在本页新增或改名；"
                "工厂/厂区/产线需要先把组织模型表化（V1.2）。"
                "Workshops=None 的角色视为「不限车间」，会出现在每个车间行里。",
    })


# ==================== 下拉选项 ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def sys_choices(request):
    """系统管理页的下拉选项。与 mdm/om 的 choices 分开：不同模块的选项别混。"""
    return Response({
        "roles": [{"value": g.pk, "label": g.name}
                  for g in Group.objects.order_by("name")],
        "workshops": [{"value": c, "label": l} for c, l in Workshop.choices],
        "permissions": [{"value": p.codename, "label": p.name}
                        for p in Permission.objects.order_by("codename")],
        "user_status": [{"value": "true", "label": "启用"},
                        {"value": "false", "label": "停用"}],
    })
