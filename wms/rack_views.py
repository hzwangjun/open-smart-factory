"""立库几何参数的**写入口**（画布配置 → 库里的配置 → 重建库位）。

## 为什么要有这组接口

立库参数此前只有两份**只读**来源：`static/js/asrs_params.js`（前端常量数组）
与 `wms/asrs_spec.py::ASRS_SPEC`（后端常量）。用户要"在画布上配置和选择、
生成/编辑/发布立库模型"——卡住的不是画布，是**参数没有地方存、没有人能写**：
落不了地就只能改代码再重启，现场没人做得到。

所以这组接口做三件事：
  1. **写**参数（新增/改，带乐观锁防互相覆盖）；
  2. **看**参数（并把"几何格口数 vs 已建库位数"的差值直接摆出来）；
  3. **重建**库位（改完参数后，把库位主数据对齐到新几何）。

## 三条判据（与 `mdm/zone_views.py` 同一套，别在这里发明第四种写法）

1. **能看见 ≠ 能改**：`PERMS` 里带 `DenyReadonlyRoleWrites`（挡只读角色），
   四个写端点再各自过 `_can_write()`（要求 `wms.change_asrsrackconfig`）。
   前端把按钮藏起来只是 UI 行为，只读角色拿 curl 打这个接口照样能写。
   两道门都要有：前者挡"角色级的只读"，后者挡"能改仓库不等于能改立库结构"。
   `can_edit` 出参与第二道门**同源**（同一个函数），否则界面与接口会各说一套。
2. **写操作要么真写、要么明确报错**：出参里每个字段都能在库里查到（`_rack_row`
   是唯一出参格式）；不认识/不允许的字段一律 **400**，绝不静默丢弃。
   静默丢弃是这里最坏的失败方式 —— 返回 200 但值没变，用户以为存上了。
3. **删除要看下游引用**：还有库位就 **409**，绝不 CASCADE。
   而且这里是**软删**（`is_active=False`）：物理删掉配置之后，
   "当时参数是多少"这个问题就永远查不回来了。

## 最危险的一步是 `apply`，不是删

改 `cols` 13→14 之后，库里那 520 行库位不会自己变成 560 行。
对不上新几何的格子会变成"图上看不见、库里还有、可能压着货"的幽灵格口。
所以 `apply` 分两段：`?dry_run=1` 只算三类清单（新增/删除/保持）不写库；
真执行时**有货的格口一律不删**并返回 409（详见 `wms/services.py::sync_asrs_locations`
的文件头铁律）。彻底重建的前提是"货先清掉"，不是"点一下就当没货"。
"""

import re

from django.db import transaction
from django.conf import settings
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from common.api import (CODE_CONFLICT, DenyReadonlyRoleWrites, fail, ok)
from common.models import DictItem
from wms.asrs_spec import mm_to_m, rack_from_config
from wms.models import (ASRS_LIBRARY_CHOICES, ASRS_RACK_KIND_CHOICES,
                        AsrsRackConfig, Location)
from wms.services import AsrsLocationsInUse, sync_asrs_locations

# 写操作要"登录 + 非只读角色"。只读角色（访客/运维）连自己的库参数也不许改。
PERMS = [IsAuthenticated, DenyReadonlyRoleWrites]

#: 改立库参数需要的模型权限（Django 自动生成的 `wms.change_asrsrackconfig`）。
#:
#: ## 为什么在 `DenyReadonlyRoleWrites` 之外还要这一道（2026-11 team-lead 裁决）
#:
#: `DenyReadonlyRoleWrites` 只挡**只读角色**，等价于"任何 staff 都能写"。
#: 而下架一张订单与"改立库参数"不是同一级别的动作：后者一按 apply 就会
#: **增删库位主数据行**（那是事实记录的锚点，可能压着库存、被任务单引用）。
#: 结构性变更应当有专门的授权，否则给某人开了"改仓库"就等于顺带开了这个。
#:
#: ## 为什么 `can_edit` 出参与这里的闸必须是同一个函数
#:
#: 前端要根据 `can_edit` 决定是否显示编辑按钮。若两处各写一份判据，
#: 会出现"前端显示你不能改、但接口其实能改"（漏洞）或反过来（UI 白挡人）——
#: 两种都不会报错，只会让人不再相信界面。所以只有 `_can_write()` 这一份。
#: ⚠ 改判据时**只改它**，不要在视图里另写 `is_superuser or ...`。
CHANGE_PERM = "wms.change_asrsrackconfig"
#: 「新增一座库」单独一项权限（2026-11-12 用户要求）。
#:
#: ## 为什么不能复用 change
#: 两者后果不同级别：改参数可能重建已建库位的几何（压着货的行会被拦，但确实在动事实）；
#: 新增只是往配置表插一行、不碰任何已有库位。混成一个权限的后果是
#: "只想让现场能开新库" 必须连带把 `change` 也交出去 —— 那是顺带给了改几何的能力。
#: 反过来只给 `change` 不给 `add` 是合理的（老库维护员不该随手开新库）。
#:
#: ## 默认谁有
#: 代码里**不预设**任何角色：`dashboard/roles.py` 只给"系统管理员"这一档
#: （其余角色连菜单都看不见，见两页按钮的 `hidden` 而不是 `disabled`）。
#: 现场要放开，由管理员在角色权限里勾 —— 这正是用户原话"需要管理员配置"。
ADD_PERM = "wms.add_asrsrackconfig"


def _can_add(user):
    """能不能新增一座库。只看 `ADD_PERM`，与「改」分开（理由见 `ADD_PERM`）。"""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    return user.has_perm(ADD_PERM)


def _can_write(user):
    """能不能改立库参数。**唯一判据**：`can_edit` 出参与所有改类端点都调它。"""
    if user is None or not getattr(user, "is_authenticated", False):
        return False
    if user.is_superuser:
        return True
    return user.has_perm(CHANGE_PERM)


def _write_denied():
    """403 的文案：要说清"需要什么权限、怎么拿"，不能只说"没权限"。"""
    return fail(
        "改立库参数会增删库位（Location）行，属于结构性变更，"
        "需要「修改立库参数」权限（wms.change_asrsrackconfig）。"
        "请让系统管理员在角色权限里授予它 —— 只读角色与普通账号默认都没有",
        status=403)


def _add_denied():
    """新增库的 403：与 `_write_denied` 分开写，因为要的是**另一个**权限名。

    复用同一句话的后果很具体：用户拿着"要 change_asrsrackconfig"去申请，
    管理员给了他 change，他仍然点不出新增 —— 而两边都不会报错。
    """
    return fail(
        "新增立库是一项独立权限（wms.add_asrsrackconfig）。"
        "请让系统管理员在角色权限里单独授予它 —— 有「修改立库参数」不等于能新增",
        status=403)


#: 允许由客户端写的字段（**白名单**）。
#:
#: 为什么是白名单而不是"排除几个敏感字段"：黑名单是"默认开放、逐个封堵"，
#: 每加一个模型字段就自动多开一个洞，而且**不会报错** —— 表现为"提交成功但值没变"
#: 或更糟："提交成功、某个不该能被改的字段被改了"。白名单的默认值是拒绝。
#:
#: `library` **不在**这里：它关联着已经建好的库位行（`Location.library`），
#: 改它等于让一批库位变成孤儿，所以单独在 `_validate_rack` 里明确报 400。
WRITABLE = frozenset({
    "zone", "short", "name", "kind", "type_code",
    "cols", "rows", "depths", "levels", "aisles",
    "aisle_width_mm", "rack_depth_mm",
    "w_mm", "d_mm", "h_mm", "x_mm", "y_mm",
    # 米制别名：前端拿到的是米（`w: 17.6`），原样改完原样提交回来很自然。
    # 只给一个别名却不认它，就会变成"提交成功但值没变"——恰好是本文件要消灭的那种失败。
    "w", "d", "h", "x", "y",
    "slots_nameplate", "note", "space_zone", "is_active",
})

#: 整数型字段 → 中文名（报错时要说人话，不能让 `cols` 三个字母漏到用户眼前）
INT_LABELS = {
    "cols": "列数", "rows": "排数", "depths": "深数", "levels": "层数",
    "aisles": "巷道数",
    "aisle_width_mm": "巷道净宽(mm)", "rack_depth_mm": "单排进深(mm)",
    "w_mm": "库房宽(mm)", "d_mm": "库房深(mm)", "h_mm": "库房高(mm)",
    "x_mm": "原点X(mm)", "y_mm": "原点Y(mm)",
    "slots_nameplate": "标称货位数",
}

#: 米制别名 → 毫米字段。**只有这一张表**说"哪个米对应哪个毫米"。
METRE_ALIAS = {"w": "w_mm", "d": "d_mm", "h": "h_mm", "x": "x_mm", "y": "y_mm"}

#: 货架实际取值：排数与深数只能是这几种（与 asrs_params.js 三座库的实际数据一致）。
#: 为什么不是"任意正整数"：单深 1 / 双深 2 是货架结构事实，
#: 深数写 3 在物理上不存在（三层深要专用堆垛机，本厂没有），
#: 而**允许它不会报错**——只会在图上画出一排点不出货的格子。
ROW_DEPTH_ALLOWED = (1, 2, 4)

#: 新建时**必须给**的字段（模型上 NOT NULL 且没有默认值）。
#:
#: 为什么要在视图层逐个点名：漏一个的后果不是一句"缺少参数"，而是
#: 插入撞 NOT NULL → 全局异常处理器把它压成 **409「数据已存在或正在被使用」**。
#: 用户看到"重复"去改库名，改到崩溃也建不出来。本项目已经踩过两次
#: （`common/tests.py::CreateReachabilityTests` 的注释记着），所以这里显式列。
REQUIRED_ON_CREATE = {
    "cols": "列数", "rows": "排数", "depths": "深数", "levels": "层数",
    "w_mm": "库房宽(mm)", "d_mm": "库房深(mm)", "h_mm": "库房高(mm)",
}


# ==================== 出参（唯一一处定义） ====================
def _location_counts(libraries):
    """各座库**已建**的库位行数：``{library: n}``。

    为什么按 `library` 而不是按 `zone` 数：`library` 才是"哪座库"的区分器
    （三座库坐标空间完全重叠，`zone` 只是编码前缀）。按 zone 数会在
    有人把两个库的 zone 都写成 A 的那天给出一个看似合理的错数。

    为什么不用 `for cfg in rows: cfg.locations.count()`：那是 3 次查询起步，
    而且以后加库就线性涨。一条 group by 全解决。
    """
    from django.db.models import Count

    out = {lib: 0 for lib in libraries}
    for row in (Location.objects.filter(library__in=list(libraries))
                .values("library").annotate(n=Count("id"))):
        out[row["library"]] = row["n"]
    return out


def _rack_row(cfg, counts=None, can_edit=False, can_add=False):
    """一座库在接口里的形状。**只在这里定义一次**，五个端点共用。

    为什么毫米和米**同时**给：
      · 库里的真值是毫米整数（`mdm` 的口径，也是设备标注的最小单位）；
      · 前端 `asrs_params.js` / `asrs_scene.js` 全用米（`w: 17.6`）。
    只给一种，另一边就要自己除/乘 1000 —— 那就是第二处换算，迟早与这一处
    漂移（`21.949999999999999` 这种尾巴就是这么来的）。换算只走 `mm_to_m()`。

    `can_edit` 由调用方传进来（而不是这里再算一遍）：判据只有 `_can_write()`
    一个来源，两处各算一次就会出现"界面说不能改、接口却能改"这种不报错的错位。
    """
    if counts is None:
        counts = _location_counts([cfg.library])
    built = counts.get(cfg.library, 0)
    absent_count = 0
    if getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False):
        from wms.models import AsrsRackSlotLayout
        from wms.asrs_slot_exclusions import validate_exclusions
        excluded = AsrsRackSlotLayout.objects.filter(rack=cfg).values_list('excluded_slots', flat=True).first() or []
        absent_count = len(validate_exclusions(excluded, cfg.rows, cfg.cols, cfg.levels, cfg.depths))
    actual_slots = cfg.slot_count - absent_count
    return {
        "id": cfg.pk,
        "library": cfg.library,
        "zone": cfg.zone,
        "short": cfg.short,
        "name": cfg.name,
        "kind": cfg.kind,
        "type_code": cfg.type_code,
        # ---- 几何（决定格口数）----
        "cols": cfg.cols, "rows": cfg.rows,
        "depths": cfg.depths, "levels": cfg.levels,
        "aisles": cfg.aisles,
        # `slot_count` 由模型属性算（**只那一处**），这里只负责放进出参。
        "slot_count": actual_slots,
        "grid_slot_count": cfg.slot_count,
        "absent_count": absent_count,
        # ---- 与库里现状的对照：这三个数是这个接口存在的主要理由 ----
        # 用户改完参数最想知道的就是"还剩多少格子没建"，
        # 而 `diff` 表示"几何说该有这么多、库里实际建了这么多"，
        # 不是 0 就说明这个库的库位没跟上参数（改完参数没点重建）。
        "location_count": built,
        "diff": actual_slots - built,
        # ---- 物理尺寸：毫米（真值）----
        "aisle_width_mm": cfg.aisle_width_mm,
        "rack_depth_mm": cfg.rack_depth_mm,
        "w_mm": cfg.w_mm, "d_mm": cfg.d_mm, "h_mm": cfg.h_mm,
        "x_mm": cfg.x_mm, "y_mm": cfg.y_mm,
        # ---- 物理尺寸：米（前端直接可用）----
        "w": mm_to_m(cfg.w_mm), "d": mm_to_m(cfg.d_mm),
        "h": mm_to_m(cfg.h_mm),
        "x": mm_to_m(cfg.x_mm), "y": mm_to_m(cfg.y_mm),
        # ---- 标称货位（**不是** slot_count，两者的差是有据的，不许"对齐"）----
        "slots_nameplate": cfg.slots_nameplate,
        "note": cfg.note,
        "space_zone": cfg.space_zone_id,
        "is_active": cfg.is_active,
        # 前端据此决定显不显示编辑按钮。**与写端点的闸同源**（_can_write），
        # 否则界面与接口会各说一套（两者都不会报错，只会让人不信界面）。
        "can_edit": bool(can_edit),
        # 新增与编辑**分开出参**：前端据此决定「新增仓库」显不显示。
        # 用一个 can_edit 兼表两件事，就会出现"能改不能加"的角色看到按钮、
        # 点下去吃 403 —— 按钮不该出现在点不动的地方。
        "can_add": bool(can_add),
        "revision": cfg.revision,
        "updated_at": cfg.updated_at.isoformat() if cfg.updated_at else None,
    }


# ==================== 校验（唯一一份） ====================
def _as_int(value):
    """能转 integer 就转，否则 ``None``。

    ⚠ `bool` 必须挡掉：`True` 是 `int` 的子类，`int(True) == 1`，
    于是 `{"cols": true}` 会被当成"1 列"存进去 —— 一个明显的误传，
    却变成了一条看起来合法（但荒诞）的配置。
    """
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _validate_rack(data, instance=None):
    """结构校验。返回 ``(errors, clean)``：``errors`` 非空 → 400；否则按 ``clean`` 落库。

    **唯一一份**：`rack_list(POST)` 与 `rack_detail(PATCH)` 都调它，
    不许各写一套（两套校验 = 两套口径，改一处忘一处，而口径不一致不报错）。
    """
    errors, clean = [], {}
    creating = instance is None

    # ---------- 库身份（新建必填、改时禁止） ----------
    if "library" in data:
        raw = (data.get("library") or "").strip()
        if creating:
            if not re.fullmatch(r'[a-z][a-z0-9_]{0,15}', raw):
                errors.append('库身份须为 1～16 位小写字母、数字或下划线，且以字母开头')
            elif AsrsRackConfig.objects.filter(library__iexact=raw).exists():
                errors.append(
                    f"库身份「{raw}」已有一座库在用（一个库身份 = 一座库，不能重复）")
            else:
                clean["library"] = raw
        elif raw != instance.library:
            # 改 library = 把这一行从"库 A 的参数"变成"库 B 的参数"，
            # 而 B 已经有一批库位按 B 的几何建好了 —— 两套几何同时说自己是 B，
            # 谁对谁错无法判定，而且**不会报错**。所以直接拒。
            errors.append(
                f"库身份不能修改（当前 {instance.library}，请求改成 {raw}）。"
                f"它关联着已建的库位行，改了等于让那批库位失去归属。"
                f"真要换库，请新建一座库，再把旧库停用")

    # ---------- 文本 ----------
    for field, label, limit, required in (
            ("zone", "库位编码前缀", 8, creating),
            ("short", "短名", 8, creating),
            ("name", "库名称", 64, creating)):
        if field in data or creating:
            value = (data.get(field) or ("" if creating else getattr(instance, field)))
            value = str(value).strip()
            if required and not value:
                errors.append(f"{label}（{field}）不能为空")
            elif len(value) > limit:
                errors.append(f"{label}（{field}）不得超过 {limit} 个字符")
            else:
                clean[field] = value

    if creating or "kind" in data or "type_code" in data:
        allowed = {c[0] for c in ASRS_RACK_KIND_CHOICES}
        supplied_kind = data.get("kind")
        if "type_code" in data:
            code = data.get("type_code")
        elif instance is not None and supplied_kind == instance.kind:
            code = instance.type_code
        else:
            code = supplied_kind
        if not isinstance(code, str) or not code.strip() or len(code.strip()) > 64:
            errors.append("请选择有效的立库类型")
        else:
            code = code.strip()
            unchanged = instance is not None and code == instance.type_code
            if unchanged:
                base_kind = instance.kind
            else:
                item = DictItem.objects.filter(dict_type__code="asrs_rack_type", code=code, is_active=True).first()
                base_kind = item.value.strip() if item else None
                if base_kind not in allowed:
                    if "type_code" not in data:
                        errors.append("库类型（kind）无效，请选择堆垛机库或四向车库")
                    else:
                        errors.append("立库类型不存在、已停用或未配置有效的基础工作方式")
            if base_kind in allowed:
                if supplied_kind is not None and supplied_kind != base_kind:
                    errors.append("立库类型与基础工作方式不一致")
                elif instance is not None and base_kind != instance.kind and Location.objects.filter(library=instance.library).exists():
                    errors.append("该立库已有库位，不能更换基础工作方式")
                else:
                    clean["kind"] = base_kind
                    clean["type_code"] = code

    # ---------- 整数几何/尺寸 ----------
    for field, label in INT_LABELS.items():
        if field not in data:
            continue
        if field == "slots_nameplate" and data[field] in (None, ""):
            # 铭牌值**允许清空**（= 这条库没有可靠标称值）。
            # 清空与"填 0"是两件事：0 会被下游读成"一个货位都没有"。
            clean[field] = None
            continue
        value = _as_int(data[field])
        if value is None:
            errors.append(f"{label}（{field}）必须是整数")
            continue
        if field == "slots_nameplate":
            # 标称货位数可以为空（= 没有可靠铭牌），但不许 0 或负：
            # 0 会被下游当成"这座库一个货位都没有"，与"没填"混在一起。
            if value <= 0:
                errors.append(f"{label}必须大于 0（当前 {value}）；不填请传 null")
            else:
                clean[field] = value
            continue
        # x/y 可以是负数（库房在场区坐标里的位置），其余必须 > 0
        if field in ("x_mm", "y_mm"):
            clean[field] = value
            continue
        if value <= 0:
            errors.append(f"{label}必须大于 0（当前 {value}）")
        else:
            clean[field] = value

    # ---------- 排数/深数：只能是货架结构上真实存在的取值 ----------
    for field, label in (("rows", "排数"), ("depths", "深数")):
        if field in clean and clean[field] not in ROW_DEPTH_ALLOWED:
            errors.append(
                f"{label}（{field}）只能是 "
                f"{' / '.join(str(x) for x in ROW_DEPTH_ALLOWED)}"
                f"（当前 {clean[field]}）—— 单深 1、双深 2；"
                f"实际货架按 1/2/4 排布置。写别的数不会报错的后果是"
                f"图上多出一排点不出货的格子")
            clean.pop(field)

    if instance is not None and getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False) and any(k in clean for k in ('rows','cols','levels','depths')):
        from wms.models import AsrsRackSlotLayout
        from wms.asrs_slot_exclusions import validate_exclusions
        excluded = AsrsRackSlotLayout.objects.filter(rack=instance).values_list('excluded_slots', flat=True).first() or []
        try:
            validate_exclusions(excluded, *(clean.get(k, getattr(instance, k)) for k in ('rows','cols','levels','depths')))
        except ValueError:
            errors.append('已应用的不存在格口超出新范围，请先调整格口结构再修改参数')

    # ---------- 米制别名 → 毫米 ----------
    # 两个都传且不等 → **拒绝**而不是"以毫米为准"：那等于替用户做了一个
    # 他从没做过的选择，而结果是"提交成功、但我填的米没生效"。
    for alias, mm_field in METRE_ALIAS.items():
        if alias not in data:
            continue
        raw = data[alias]
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            errors.append(f"{alias}（米）必须是数字")
            continue
        try:
            metres = float(raw)
        except (TypeError, ValueError):
            errors.append(f"{alias}（米）必须是数字（当前 {raw!r}）")
            continue
        mm = int(round(metres * 1000))
        if mm_field in clean and clean[mm_field] != mm:
            errors.append(
                f"{alias}（{metres} 米 = {mm} mm）与 {mm_field}"
                f"（{clean[mm_field]} mm）不一致 —— 两个都传时必须对得上，"
                f"否则不知道该信哪个。只传一个就行")
            continue
        clean.setdefault(mm_field, mm)

    # ---------- 新建必填（模型 NOT NULL 且无默认）----------
    # ⚠ 必须放在米制换算**之后**：用户只传 `w: 17.6` 时，`w_mm` 是在上面那步
    # 才进 clean 的。放前面会把"用米填的库房宽"误判成没填。
    # 漏了这道检查 → NOT NULL 撞库 → 全局处理器压成 409「数据已存在」，
    # 用户会去改库名，改到崩溃也建不出来。
    if creating:
        for field, label in REQUIRED_ON_CREATE.items():
            if field not in clean:
                errors.append(f"{label}（{field}）不能为空")

    # ---------- 关联区 ----------
    if "space_zone" in data:
        raw = data.get("space_zone")
        if raw in (None, ""):
            clean["space_zone"] = None
        else:
            from mdm.models import SpaceZone

            zone = SpaceZone.objects.filter(pk=_as_int(raw) or -1).first()
            if zone is None:
                errors.append(f"空间区域 {raw} 不存在（不能把立库参数挂到一个不存在的区）")
            else:
                clean["space_zone"] = zone

    # ---------- 其它 ----------
    if "note" in data:
        clean["note"] = str(data.get("note") or "")
    if "is_active" in data:
        clean["is_active"] = bool(data["is_active"])

    # ---------- 未知键：明确报错，绝不静默丢弃 ----------
    unknown = sorted(set(data) - WRITABLE - {"library", "revision"})
    if unknown:
        errors.append(
            f"不认识的字段：{'、'.join(unknown)}。"
            f"当前允许写的字段有 {'、'.join(sorted(WRITABLE))}；"
            f"传了不认识的字段一律报错而不是忽略 —— "
            f"否则你看到 200 会以为存上了")

    return errors, clean


def _revision_of(data):
    """从请求体里取 `revision`（乐观锁）。取不到返回 ``None``。"""
    return _as_int(data.get("revision"))


def _apply_clean(cfg, clean):
    """把校验后的干净值写到实例上（**只碰 clean 里有的字段**）。"""
    for field, value in clean.items():
        setattr(cfg, field, value)


def _get_rack(pk):
    """按主键取一座库（含已停用的 —— 详情页要能看"停用的那几座"）。"""
    cfg = AsrsRackConfig.objects.filter(pk=pk).first()
    if cfg is None:
        return None, fail("立库参数不存在", status=404)
    return cfg, None


# ==================== 端点 ====================
@api_view(["GET", "POST"])
@permission_classes(PERMS)
def rack_list(request):
    """列表（GET）/ 新建（POST，201）。

    GET 的 `?include_inactive=1` 会把软删掉的库也列出来（带 `is_active=false`）。
    默认只给启用的：画布要画的是"现在有哪些库"，把停用的也画上去会让用户
    以为那座库还在用 —— 而这是本项目最忌讳的那种"看起来对"。
    """
    if request.method == "GET":
        raw = str(request.query_params.get("include_inactive") or "").lower()
        qs = AsrsRackConfig.objects.all()
        if raw not in ("1", "true", "yes"):
            qs = qs.filter(is_active=True)
        rows = list(qs.order_by("zone"))
        # 一条 group by 数完所有库的已建库位（不是每行查一次）
        counts = _location_counts([r.library for r in rows])
        # can_edit 在这里算一次就够（同一个请求里用户不会变），
        # 但判据必须来自 _can_write —— 与 PATCH 的闸是同一份。
        can = _can_write(request.user)
        can_add = _can_add(request.user)
        return ok([_rack_row(r, counts, can, can_add) for r in rows],
                  count=len(rows))

    # ---- POST：新建 ----
    # 新增用 ADD_PERM（不是 change）：见 ADD_PERM 注释里的"两者后果不同级别"。
    can_add = _can_add(request.user)
    if not can_add:
        return _add_denied()
    data = dict(request.data or {})
    errors, clean = _validate_rack(data)
    if errors:
        return fail("；".join(errors))
    with transaction.atomic():
        cfg = AsrsRackConfig(**clean)
        cfg.save()
    # ⚠ 用关键字传 can_edit：第二个位置参数是 counts（已建库位数）。
    #   写成 _rack_row(cfg, can) 会把 True 当成 counts → counts.get() 崩成 500。
    return ok(_rack_row(cfg, can_edit=_can_write(request.user), can_add=can_add),
              message=f"立库「{cfg.name}」已创建", status=201)


@api_view(['GET', 'PUT', 'DELETE'])
@permission_classes(PERMS)
def rack_appearance(request, pk):
    """一座库的展示外观（v1.12）。读不需要写权限，写要 `wms.change_asrsrackconfig`。

    ## 为什么单独一个端点，而不是塞进 `PATCH /racks/<pk>/`

    1. **它不参与乐观锁**。参数有 `revision`（改错会画错格子、要重建库位），
       外观没有：颜色改成蓝的不会让任何一格换个位置。把两者放一个端点，
       就会出现"只想改个色，却因为别人改了参数而 409"。
    2. **写权限可以分开给**。将来要"让运营调色、不让运营碰几何"时，
       这里是唯一的挂点；合进 PATCH 就只能二选一。
    3. 出参形状也不同：PATCH 返回整行参数，这里返回 `appearance`。

    DELETE 是清除（回到旧发布版本 / 默认色），不是"停用外观"——
    留下一条"空外观"行只会让取值顺序多一个需要解释的状态。
    """
    from wms import asrs_appearance as appearance

    cfg, err = _get_rack(pk)
    if err is not None:
        return err

    if request.method == 'GET':
        return ok({
            'rack_id': cfg.pk, 'library': cfg.library, 'revision': cfg.revision,
            'appearance': appearance.appearance_row(cfg),
            'can_edit': _can_write(request.user),
        })

    if not _can_write(request.user):
        return _write_denied()

    if request.method == 'DELETE':
        if getattr(cfg, 'appearance', None) is not None:
            cfg.appearance.delete()
        return ok({'rack_id': cfg.pk, 'appearance': None},
                  message='外观已清除，视图回到发布配置或默认色')

    data = dict(request.data or {})
    # 空 PUT 不许静默成功：那会让"点了一下保存但什么都没变"变成常态。
    # 判据只能看**客户端传了什么**，不能看 values —— clean_appearance 无条件
    # 补 geometry/excluded_slots（服务端基准），于是 values 永远非空。
    if not set(data) & {'color', 'beam_color', 'beam_thickness', 'asrs_layout', 'zones'}:
        return fail('没有可保存的外观字段（可传 color / beam_color / '
                    'beam_thickness / asrs_layout / zones）', status=400)
    errors, values = appearance.clean_appearance(cfg, data)
    if errors:
        return fail('；'.join(errors), status=400)
    appearance.save_appearance(cfg, values)
    cfg.refresh_from_db()
    return ok({'rack_id': cfg.pk, 'appearance': appearance.appearance_row(cfg)},
              message=f'「{cfg.name}」外观已保存')


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes(PERMS)
def rack_detail(request, pk):
    """详情 / 改（PATCH 必须带 revision）/ 删（软删；还有库位则 409）。"""
    cfg, err = _get_rack(pk)
    if err is not None:
        return err

    can = _can_write(request.user)

    if request.method == "GET":
        return ok(_rack_row(cfg, can_edit=can, can_add=_can_add(request.user)))

    # ---- 写操作的门：权限 ----
    # 放在最前面（在读请求体、查版本号之前）：没权限的人不该先看到
    # "你的 revision 过期了"这种只有内部人才需要知道的信息。
    if not can:
        return _write_denied()

    if request.method == "PATCH":
        data = dict(request.data or {})

        # ---- 乐观锁：没带就是 400，带错就是 409 ----
        # 为什么"没带"也算错：两个人同时打开同一座库的参数页，
        # 各自改一列再保存 —— 后保存的那个把前一个的修改**静默覆盖**。
        # 没有版本号，系统连"发生了覆盖"这件事都不知道，用户事后只会觉得
        # "我明明改过"。所以强制带版本号，是让覆盖变成一次可见的冲突。
        sent = _revision_of(data)
        if sent is None:
            return fail(
                "修改立库参数必须带上 revision（版本号）。"
                "请先 GET 一次拿到当前 revision，改完一并提交 —— "
                "否则两个人的修改会互相覆盖，而且不报错")
        if sent != cfg.revision:
            return fail(
                f"这座库的参数已被别人改过（你的版本 {sent}，当前 {cfg.revision}）。"
                f"请重新加载后再改",
                code=CODE_CONFLICT, status=409)

        data.pop("revision", None)
        errors, clean = _validate_rack(data, instance=cfg)
        if errors:
            return fail("；".join(errors))

        # ---- 停用也要过"还有没有库位"这道闸 ----
        # ⚠ 这条是补的：DELETE 已经把住了，但 `PATCH {"is_active": false}`
        #   是同一个动作的另一个门 —— **只锁一扇门等于没锁**。
        #   危害完全一样：库位失去参数依托，图上画不出来、库里还在、可能压着货。
        if clean.get("is_active") is False and cfg.is_active:
            built = Location.objects.filter(library=cfg.library).count()
            if built:
                return fail(
                    f"「{cfg.name}」名下还有 {built} 个库位，不能停用（请先清掉库位）",
                    code=CODE_CONFLICT, status=409)

        with transaction.atomic():
            _apply_clean(cfg, clean)
            cfg.revision = cfg.revision + 1
            cfg.save()
        return ok(_rack_row(cfg, can_edit=can), message="已保存（版本号 +1）")

    # DELETE：软删。还有库位 → 409，**不 CASCADE**。
    built = Location.objects.filter(library=cfg.library).count()
    if built:
        return fail(
            f"「{cfg.name}」名下还有 {built} 个库位，不能停用。"
            f"停用之后那些库位就成了没有参数可依的孤儿（图上画不出来、"
            f"库里还在）。请先把库位清掉（先清货，再按零几何重建），或先下线这批库位",
            code=CODE_CONFLICT, status=409)
    cfg.is_active = False
    cfg.revision = cfg.revision + 1
    cfg.save(update_fields=["is_active", "revision", "updated_at"])
    return ok(_rack_row(cfg, can_edit=can),
              message=f"「{cfg.name}」已停用（软删，可再启用）")


@api_view(["POST"])
@permission_classes(PERMS)
def rack_apply(request, pk):
    """按当前参数**重建库位**。``?dry_run=1`` 只算不写。

    返回三类清单（新增 / 删除 / 保持）+ 计数 + 每类前 20 个 code 样本。

    ## 为什么默认就要人显式点一下，而不是"改参数自动重建"

    自动重建意味着"保存一次参数"顺手删掉几千行库位。而删库位是事实记录层面的
    动作（可能压着库存、可能被任务单引用），必须有人看着清单按下确认。
    `?dry_run=1` 是这个确认动作的"预览"，它**绝不写库**。
    """
    cfg, err = _get_rack(pk)
    if err is not None:
        return err
    # 权限门放在"库是否停用"之前：没权限的人不该先得知这座库的内部状态。
    if not _can_write(request.user):
        return _write_denied()
    if not cfg.is_active:
        return fail(f"「{cfg.name}」已停用，不能重建库位。请先启用它",
                    code=CODE_CONFLICT, status=409)

    raw = str(request.query_params.get("dry_run") or "").lower()
    # 也认请求体里的 dry_run：前端两种写法都会出现（查询串 or JSON body）。
    # ⚠ 这里必须两种都认 —— 只认一种的话，另一种会**静默变成真执行**：
    # 用户以为在预览，其实已经删了库位。这种"参数被忽略"的失败方式在本项目
    # 是最忌讳的一类（返回 200、行为却不是他要的那个）。
    if not raw:
        raw = str((request.data or {}).get("dry_run") or "").lower()
    dry_run = raw in ("1", "true", "yes")

    rack = rack_from_config(cfg)
    try:
        report = sync_asrs_locations(
            [rack], apply=not dry_run,
            # 接口侧**要删**：用户点"重建"的意思就是"按新参数对齐"。
            # 但删之前必须过库存闸门（guard_inventory=True）——
            # 有货的格口一律不删，宁可整体失败也不做半套几何。
            delete_removed=True, guard_inventory=True)
    except AsrsLocationsInUse as e:
        return fail(str(e), code=CODE_CONFLICT, status=409,
                    blocked=[{"code": c, "reason": r}
                             for c, r in e.blocked.items()])

    item = report["racks"][0]
    body = {
        "library": cfg.library,
        "dry_run": dry_run,
        "revision": cfg.revision,
        # ---- 三类清单（这是这个接口给人看的主要东西）----
        "add": item["add"], "remove": item["remove"], "keep": item["keep"],
        "add_codes": item["add_codes"],
        "remove_codes": item["remove_codes"],
        "keep_codes": item["keep_codes"],
        # 同分区但归属是别的库/未知的库位：**不自动删**，只报告（见 services 注释）
        "unattributed": item["unattributed"],
        "unattributed_codes": item["unattributed_codes"],
        # ---- 实际发生数（dry_run 时是"将会发生"的数）----
        "created": item["created"], "deleted": item["deleted"],
        "backfilled": item["backfilled"], "planned": item["planned"],
        "existed": item["existed"],
        "conflicts": item["conflicts"],
        "blocked_codes": item["blocked_codes"],
    }
    if dry_run:
        return ok(body, message=(
            f"预览：将新增 {item['add']} 个、删除 {item['remove']} 个库位，"
            f"{item['keep']} 个保持不变（未写库）"))
    return ok(body, message=(
        f"已重建：新增 {item['created']} 个、删除 {item['deleted']} 个库位"))


# Excel is a read-only import into the existing editing form.
_EXCEL_COLUMNS = (('库身份', 'library'), ('列数', 'cols'), ('排数', 'rows'),
                  ('深数', 'depths'), ('层数', 'levels'), ('巷道数', 'aisles'),
                  ('库房宽（米）', 'w'), ('库房深（米）', 'd'), ('库房高（米）', 'h'),
                  ('原点X（米）', 'x'), ('原点Y（米）', 'y'))


@api_view(['GET', 'POST'])
@permission_classes(PERMS)
def rack_slot_layout(request, pk):
    if not getattr(settings, 'ASRS_SLOT_LAYOUT_ENABLED', False):
        return fail('格口编辑功能尚未启用', status=404)
    cfg, err = _get_rack(pk)
    if err is not None:
        return err
    if request.method == 'GET':
        from wms.models import AsrsRackSlotLayout
        slots = AsrsRackSlotLayout.objects.filter(rack=cfg).values_list('excluded_slots', flat=True).first()
        return ok({'revision': cfg.revision, 'excluded_slots': slots if slots is not None else [],
                   'can_edit': _can_write(request.user)})
    if not _can_write(request.user):
        return _write_denied()
    action = request.data.get('action')
    if action not in ('preview', 'apply'):
        return fail('请选择预览或应用', status=400)
    from wms.asrs_slot_exclusions import preview_or_apply
    try:
        report = preview_or_apply(pk, request.data.get('revision'), request.data.get('excluded_slots'),
                                  apply=action == 'apply')
    except ValueError as e:
        return fail(str(e), status=400)
    except AsrsRackConfig.DoesNotExist:
        return fail('立库不存在或已停用', status=404)
    except AsrsLocationsInUse as e:
        return fail(str(e), code=CODE_CONFLICT, status=409,
                    blocked=[{'code': code, 'reason': reason} for code, reason in e.blocked.items()])
    cfg.refresh_from_db()
    return ok({'revision': cfg.revision, 'dry_run': action == 'preview', 'result': report['racks'][0]})


@api_view(['POST'])
@permission_classes(PERMS)
def rack_slot_damage(request, pk):
    if not getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
        return fail('库位损坏功能尚未启用', status=404)
    if not _can_write(request.user):
        return _write_denied()
    cfg, err = _get_rack(pk)
    if err is not None:
        return err
    if not cfg.is_active:
        return fail('立库已停用，不能修改库位状态', status=409)
    coords = [request.data.get(k) for k in ('row', 'col', 'layer', 'depth')]
    if any(type(v) is not int for v in coords):
        return fail('请填写有效的排、列、层和深', status=400)
    from twin.asrs_slot_mapping import resolve_rack_slot
    from wms.asrs_damage import set_location_damage
    try:
        match = resolve_rack_slot(cfg, *coords)
        if match['status'] != 'matched' or match.get('code_mismatch'):
            return fail('该格口没有匹配的真实库位，请先检查库位结构', status=409)
        loc = set_location_damage(match['location_id'], request.data.get('damaged'), request.data.get('reason', ''), library=cfg.library)
    except ValueError as e:
        return fail(str(e), status=400)
    except Location.DoesNotExist:
        return fail('库位不存在，请刷新后重试', status=404)
    return ok({'location_id': loc.pk, 'damaged': request.data.get('damaged'), 'status': loc.status})


@api_view(['POST'])
@permission_classes(PERMS)
def rack_slot_lock(request, pk):
    if not getattr(settings, 'ASRS_DAMAGE_ENABLED', False):
        return fail('库位状态功能尚未启用', status=404)
    if not _can_write(request.user):
        return _write_denied()
    cfg, err = _get_rack(pk)
    if err is not None:
        return err
    if not cfg.is_active:
        return fail('立库已停用，不能修改库位状态', status=409)
    coords = [request.data.get(k) for k in ('row', 'col', 'layer', 'depth')]
    if any(type(v) is not int for v in coords):
        return fail('请填写有效的排、列、层和深', status=400)
    from twin.asrs_slot_mapping import resolve_rack_slot
    from wms.asrs_damage import set_location_lock
    try:
        match = resolve_rack_slot(cfg, *coords)
        if match['status'] != 'matched' or match.get('code_mismatch'):
            return fail('该格口没有匹配的真实库位，请先检查库位结构', status=409)
        loc = set_location_lock(match['location_id'], request.data.get('locked'), library=cfg.library)
    except ValueError as e:
        return fail(str(e), status=400)
    except Location.DoesNotExist:
        return fail('库位不存在，请刷新后重试', status=404)
    return ok({'location_id': loc.pk, 'status': loc.status})


@api_view(["GET"])
@permission_classes(PERMS)
def rack_excel_template(request, pk):
    import io
    from django.http import HttpResponse
    from openpyxl import Workbook
    cfg, err = _get_rack(pk)
    if err is not None:
        return err
    row = _rack_row(cfg, can_edit=_can_write(request.user))
    book = Workbook()
    sheet = book.active
    sheet.title = '立库参数'
    sheet.append([label for label, _ in _EXCEL_COLUMNS])
    sheet.append([row[key] for _, key in _EXCEL_COLUMNS])
    stream = io.BytesIO()
    book.save(stream)
    response = HttpResponse(stream.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = 'attachment; filename="asrs-rack-parameters.xlsx"'
    return response


@api_view(["POST"])
@permission_classes(PERMS)
def rack_excel_preview(request, pk):
    import math
    import zipfile
    from openpyxl import load_workbook
    cfg, err = _get_rack(pk)
    if err is not None:
        return err
    if not _can_write(request.user):
        return _write_denied()
    upload = request.FILES.get('file')
    if not upload or not upload.name.lower().endswith('.xlsx') or upload.size > 2 * 1024 * 1024:
        return fail('请选择不超过 2 MB 的 .xlsx 文件')
    try:
        with zipfile.ZipFile(upload) as archive:
            if sum(item.file_size for item in archive.infolist()) > 20 * 1024 * 1024:
                return fail('文件解压后超过允许大小')
        upload.seek(0)
        book = load_workbook(upload, read_only=True, data_only=False, keep_links=False)
        try:
            if len(book.worksheets) != 1:
                return fail('文件只能包含一个工作表')
            sheet = book.worksheets[0]
            if sheet.max_row != 2 or sheet.max_column != len(_EXCEL_COLUMNS):
                return fail('请使用模板，保留一行表头和一行参数')
            header, cells = list(sheet.iter_rows(min_row=1, max_row=2))
            if [c.value for c in header] != [label for label, _ in _EXCEL_COLUMNS]:
                return fail('表头与模板不一致，请重新下载模板')
            if any(c.data_type == 'f' for c in cells):
                return fail('参数不能使用公式，请填写实际数字')
            values = {key: cell.value for (_, key), cell in zip(_EXCEL_COLUMNS, cells)}
        finally:
            book.close()
    except Exception:  # Invalid ZIP/XML and unsupported workbook variants.
        return fail('无法读取 Excel，请使用下载的模板')
    if values.pop('library') != cfg.library:
        return fail('文件所属立库与当前选择不一致，请切换立库或重新下载模板')
    for label, key in _EXCEL_COLUMNS[1:]:
        value = values[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return fail(f'{label}请填写有效数字')
    errors, _ = _validate_rack(values, instance=cfg)
    if errors:
        return fail('参数不符合立库设置要求：' + '；'.join(errors))
    return ok({'fields': values}, message='文件校验通过，请检查预览并保存参数')
