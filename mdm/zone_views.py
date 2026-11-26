"""区域（`SpaceZone`）增删改 + 设备分配 —— **孪生配置页**的写入口。

## 为什么需要这组接口（而不是让前端去调 admin）

孪生配置页要能"新建区 / 改尺寸 / 删区 / 把设备拨到某个区"。这些能力在
Django admin 里**本来就有**，但 admin 是给主数据管理员维护用的整页表单，
页面里没法嵌。所以这里补一组**函数式端点**：

- **不是第二套能力**：判据、权限、校验都与 admin 共用同一份（见 `_validate_zone`）；
- **不是第二套结构**：走 `common.api` 的统一信封、走 `common.scope` 的车间范围；
- 端点写法学 `mdm/site_api.py`（`@api_view` + 显式权限），**不引入 ViewSet**——
  这组只有 5 个动作，套 ViewSet/序列化器会多出三层没人读的代码。

## 三条判据（写死在这里，别的入口要复用得先来改这里）

1. **能看见 ≠ 能改**。`scoped()` 决定"看得到哪些区"（`workshop=''` 的全厂可见）；
   写操作另有一道 `_can_edit()`：非超管只能改**自己车间**的区，
   `workshop=''`（全厂共用）只有超管能改 —— 否则任何人改一刀就影响全厂大屏。
2. **阻断 vs 警告**（照 `mdm/pos_validation.py` 的分层）：
   结构性错误（编码空/重复、宽深<=0、楼层不存在、类型非法、跨车间搬设备）→ **400**；
   区内**几何问题**（同层矩形相交、原点为负）→ **只警告**，仍然保存并把
   `warnings` 带回去。理由：现场确实会有"区域画得压了一点"的历史数据，
   拦下来等于让人先去改一个他看不出来的坐标。
3. **删除只有在"没人引用"时允许**（409）。**绝不 CASCADE 设备归属** ——
   那会把 80 台机台的归属悄悄改成"无区"，而且不报错。
"""

from django.db import transaction
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated

from common.api import CODE_CONFLICT, DenyReadonlyRoleWrites, fail, ok
from common.scope import is_all_workshops, scoped, visible_workshops
from mdm.models import FloorLevel, Machine, SpaceZone, ZoneKind

# 写操作要"登录 + 非只读角色"。只读角色（访客/运维）连自己的区也不许改。
PERMS = [IsAuthenticated, DenyReadonlyRoleWrites]


# ==================== 公共判据（唯一一份） ====================
def _zone_row(z):
    """区在接口里的形状。**只在这里定义一次**，五个端点共用。"""
    return {
        "id": z.pk, "code": z.code, "name": z.name,
        "floor": z.floor_id, "floor_name": z.floor.name,
        "building": z.floor.building_id,
        "kind": z.kind, "workshop": z.workshop,
        "ox": z.ox, "oy": z.oy, "w": z.w, "h": z.h,
        "machine_count": z.machines.count(),
    }


def _can_edit(user, zone=None):
    """能不能改这个区（新建时 zone=None 表示"要建的那个区"）。

    与 `scoped()` 的区别必须记住：`scoped()` 允许看全厂共用区（`workshop=''`），
    但**不许改** —— 改一刀影响所有人，所以留两道门。
    """
    if user.is_superuser or is_all_workshops():
        return True
    mine = set(visible_workshops())
    if zone is None:
        return bool(mine)          # 至少有一个车间才谈得上新建
    return bool(zone.workshop) and zone.workshop in mine


def _check_workshop(user, workshop):
    """能不能把区域归到这个车间。返回中文原因，``None`` = 允许。

    ## 为什么必须是**一处函数、两个调用点**

    新建区和"改区的车间归属"看起来是同一件事，权限上其实是两件事：
    只校验新建，等于留了一扇后门 —— 先在自己车间建一个区，再 PATCH 把
    ``workshop`` 改成别的车间，区就跑到别人地盘上了。而这个改动**不报错**，
    对方只会某天发现"我的空间树里多了一个区、少了一个区"。

    ## ``None`` 是"不限车间"，不是"没有车间"

    ``visible_workshops()`` 的三种返回值（见 ``common/scope.py:24``）：

    | 值 | 含义 | 本函数怎么办 |
    |---|---|---|
    | ``None`` | 超管 / 角色声明 ``workshops: None``（如「系统管理员」） | 任何车间都合法 |
    | ``set()`` | 有账号但一个车间都没授权 | 一律拒绝 |
    | ``{"bag"}`` 等 | 明确授权了若干车间 | 只允许集合内 |

    ⚠ 早期实现写成 ``workshop not in set(visible_workshops())``，直接把 ``None``
      丢进 ``set()`` → ``TypeError`` → **500**。而且这条路径**平时测不到**：
      超管在 ``_can_edit`` 就放行了、车间主任拿到的是集合 —— 只有"非超管 +
      角色声明不限车间"这一种账号（「系统管理员」正是）去建带车间的区才会炸，
      用户看到的是"服务器内部错误，请联系管理员"，完全猜不到原因。

    ## 空车间（``workshop=''`` = 全厂共用）是**管理员专属**

    这条不是洁癖。共用区的三条性质叠起来就是一个陷阱：
      1. ``scoped(shared=True)`` 让它对**每个车间**都可见 —— 建一个就改动了
         所有人的空间树；
      2. ``_can_edit`` 规定车间主任改不了共用区 —— 他把它造出来之后，
         自己就再也改不回去了（包括想删掉它）；
      3. 它不会报错，只会在别人的图上多出一块区域。

    所以"我能管什么"和"我能造什么"必须一致：车间主任只能建/改**本车间**的区；
    要造公用区就找管理员。反过来（允许清空）会留下一个不可逆的操作 ——
    用户点一下就把自己的区变成了自己管不了的东西，且没有任何提示。

    ## ⚠ "管理员"在这里的准确含义：**不限车间的账号**，不是只有超管

    这条必须写清，否则容易在两个方向上同时理解错。本函数与 ``_can_edit``
    用的是**同一个口径**：``visible_workshops() is None`` —— 即"不限车间"。

    实测 ``dashboard/roles.py`` 里声明 ``workshops: None`` 的角色有 7 个：
    系统管理员 / 生产主管 / 计划员 / 销售员 / 仓管员 / 设备维护 / 只读访客。
    **这些非超管账号都能建共用区**（2026-11-01 由 ``fv-cfg-right`` 实测 201
    钉住，见 ``tests_zone_crud.ZoneWorkshopScopeTests``）。

    为什么不收紧成"只有 is_superuser 能建共用区"：
    那会和 ``_can_edit`` 打起来 —— 它已经让"不限车间"的账号能改**任何**区。
    既然他能把一个已有的区改成共用区，却不许新建一个共用区，是同一件事
    开两扇门，比现在更糟。要真收紧就得两处一起改，那是产品口径变更，
    不是权限 bug 的顺手修。

    被拒的是**有明确车间范围的账号**（车间主任这类）。所以给他们的文案
    说"找管理员"是有效的指引 —— 对他们来说管理员确实能办。
    """
    if user.is_superuser:
        return None
    shops = visible_workshops()
    if shops is None:              # 不限车间（管理层）—— 与 _can_edit 同源
        return None
    if not workshop:
        return ("只有不限车间的账号（管理员 / 管理层）能把区域设为「全厂共用」"
                "（不填车间）—— 共用区对所有车间可见，且之后只有他们能修改或删除它")
    if workshop not in set(shops):
        return f"不能把区域归到「{workshop}」—— 不在你的车间范围内"
    return None


def _overlap(a, b):
    """两个区矩形的相交面积（0 表示不相交）。区用 ox/oy + w/h 表示，单位 mm。"""
    ax2, ay2 = a["ox"] + a["w"], a["oy"] + a["h"]
    bx2, by2 = b["ox"] + b["w"], b["oy"] + b["h"]
    dx = min(ax2, bx2) - max(a["ox"], b["ox"])
    dy = min(ay2, by2) - max(a["oy"], b["oy"])
    return dx * dy if dx > 0 and dy > 0 else 0


def _validate_zone(data, instance=None):
    """结构校验 + 几何警告。返回 (errors, warnings)。

    `errors` 非空 → 400；`warnings` 非空但无 error → 照存，随响应带回去。
    这是**唯一一份**区校验：`zone_create` / `zone_detail(PATCH)` 都调它。
    """
    errors, warnings = [], []
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()
    floor_id = data.get("floor", instance.floor_id if instance else None)

    if instance is None:                      # 新建才要求 code/name
        if not code:
            errors.append("区域编码不能为空")
        elif SpaceZone.objects.filter(code__iexact=code).exists():
            errors.append(f"区域编码「{code}」已被占用（编码是外部引用的锚点，不能重名）")
        if not name:
            errors.append("区域名称不能为空")

    floor = None
    if floor_id:
        floor = FloorLevel.objects.filter(pk=floor_id).first()
        if floor is None:
            errors.append(f"楼层 {floor_id} 不存在")
    elif instance is None:
        errors.append("必须指定所属楼层")

    kind = data.get("kind", instance.kind if instance else ZoneKind.MACHINE)
    valid_kinds = {c[0] for c in ZoneKind.choices}
    if kind not in valid_kinds:
        errors.append(f"区域类型「{kind}」非法（可选：{'、'.join(sorted(valid_kinds))}）")

    # 宽深：<=0 是结构错误。默认值来自模型（40000/30000），这里只校验传了的。
    for field, label in (("w", "宽"), ("h", "深")):
        if field in data:
            try:
                value = int(data[field])
            except (TypeError, ValueError):
                errors.append(f"{label}必须是整数（毫米）")
                continue
            if value <= 0:
                errors.append(f"{label}必须大于 0（当前 {value}）")
            data[field] = value
    for field in ("ox", "oy"):
        if field in data:
            try:
                data[field] = int(data[field])
            except (TypeError, ValueError):
                errors.append(f"{field} 必须是整数（毫米）")

    # ---- 几何警告（只警告，不拦）----
    if not errors and floor is not None:
        probe = {
            "ox": int(data.get("ox", instance.ox if instance else 0)),
            "oy": int(data.get("oy", instance.oy if instance else 0)),
            "w": int(data.get("w", instance.w if instance else 40000)),
            "h": int(data.get("h", instance.h if instance else 30000)),
        }
        if probe["ox"] < 0 or probe["oy"] < 0:
            warnings.append(f"原点坐标为负（ox={probe['ox']}, oy={probe['oy']}），"
                            "画布上会落在楼层左上角之外")
        others = SpaceZone.objects.filter(floor=floor)
        if instance is not None:
            others = others.exclude(pk=instance.pk)
        for other in others:
            area = _overlap(probe, {"ox": other.ox, "oy": other.oy,
                                    "w": other.w, "h": other.h})
            if area:
                warnings.append(
                    f"与区「{other.name}（{other.code}）」相交 {area / 1e6:.1f} 平方米")

    return errors, warnings


def _get_zone(pk, for_write=False):
    """取区：先按可见范围过滤（看不见就是 404，不泄露存在性），再判能不能改。"""
    zone = scoped(SpaceZone, "workshop").select_related("floor").filter(pk=pk).first()
    if zone is None:
        return None, fail("区域不存在或无权访问", status=404)
    if for_write and not _can_edit(_current_user(), zone):
        return None, fail("只能修改本车间的区域（全厂共用的区域需要系统管理员）",
                          status=403)
    return zone, None


# DRF 的函数式视图里拿 user 要 request；`_get_zone` 被多处调用，
# 用一个上下文变量传比给每个调用点加参数更不容易漏。
_CURRENT = {"user": None}


def _current_user():
    return _CURRENT["user"]


# ==================== 端点 ====================
@api_view(["POST"])
@permission_classes(PERMS)
def zone_create(request):
    """新建区。编码/名称必填，楼层必填；几何相交只警告。"""
    _CURRENT["user"] = request.user
    data = dict(request.data or {})
    errors, warnings = _validate_zone(data)
    if errors:
        return fail("；".join(errors))

    floor = FloorLevel.objects.select_related("building").get(pk=data["floor"])
    if not _can_edit(request.user):
        return fail("没有可维护的车间范围，无法新建区域", status=403)
    # 车间归属：**只认显式传入的值，没有"从楼栋推导"这一步**。
    # 早期注释写"否则从楼层所属楼栋的车间推导"，那是在描述一个不存在的字段：
    # `Building`（mdm/models.py 的 class Building）只有 code/name/kind/batch/
    # rotation/props，**没有 workshop** —— 想按楼栋推也推不出来。
    # 不填的语义是**全厂共用区**（`workshop=''`）：`scoped(shared=True)` 让它对
    # 每个车间都可见（否则车间主任打开空间树会看到一片空洞），但只有超管能改它
    # （见 `_can_edit` 的注释）。这是"明确的状态"，不是"忘了填"。
    workshop = (data.get("workshop") or "").strip()
    why = _check_workshop(request.user, workshop)
    if why:
        return fail(why, status=403)

    with transaction.atomic():
        zone = SpaceZone.objects.create(
            floor=floor, code=(data.get("code") or "").strip(),
            name=(data.get("name") or "").strip(),
            kind=data.get("kind") or ZoneKind.MACHINE,
            workshop=workshop,
            ox=int(data.get("ox") or 0), oy=int(data.get("oy") or 0),
            w=int(data.get("w") or 40000), h=int(data.get("h") or 30000))
    body = _zone_row(zone)
    return ok(body, message="区域已创建", status=201,
              **({"warnings": warnings} if warnings else {}))


@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def zone_detail(request, pk):
    """单个区：GET 读 / PATCH 改（code 与 floor 不许改）/ DELETE 删（有引用则 409）。"""
    _CURRENT["user"] = request.user
    zone, err = _get_zone(pk, for_write=request.method != "GET")
    if err is not None:
        return err

    if request.method == "GET":
        from common.enums import Workshop
        shops = visible_workshops()
        data = _zone_row(zone)
        data['kind_options'] = [{'value': c.value, 'label': c.label} for c in ZoneKind]
        data['workshop_options'] = ([{'value': '', 'label': '全厂共用'}] if shops is None else []) + [
            {'value': c.value, 'label': c.label} for c in Workshop if shops is None or c.value in shops]
        return ok(data)

    if request.method == "PATCH":
        data = dict(request.data or {})
        # code / floor 不许改：它们是外部引用（孪生节点、任务、报表）的锚点，
        # 改了不会报错，只会让引用静默断掉。
        for locked in ("code", "floor"):
            if locked in data:
                data.pop(locked)
        errors, warnings = _validate_zone(data, instance=zone)
        if errors:
            return fail("；".join(errors))
        # 改车间归属要**单独**过一道权限闸：`_can_edit` 只回答"这个区现在归你管吗"，
        # 不回答"你想把它挪给谁"。少了这一句，车间主任就能把本车间的区 PATCH 到
        # 任意别的车间 —— 等于绕过新建时的那道校验（先建后改，同一件事两扇门）。
        if "workshop" in data:
            why = _check_workshop(request.user, str(data.get("workshop") or "").strip())
            if why:
                return fail(why, status=403)
        for field in ("name", "kind", "workshop", "ox", "oy", "w", "h"):
            if field in data:
                setattr(zone, field, data[field])
        zone.save()
        body = _zone_row(zone)
        return ok(body, message="区域已保存",
                  **({"warnings": warnings} if warnings else {}))

    # DELETE：有引用就拒绝，绝不 CASCADE
    from common.signals import zone_has_external_references
    if any(result for _, result in zone_has_external_references.send(sender=SpaceZone, zone=zone)):
        return fail('此区域已关联画布场景，请先在相关画布解除区域关联后再删除。', code=CODE_CONFLICT, status=409)
    machines = zone.machines.count()
    nodes = zone.twin_nodes.count() if hasattr(zone, "twin_nodes") else 0
    if machines or nodes:
        bits = []
        if machines:
            bits.append(f"{machines} 台设备")
        if nodes:
            bits.append(f"{nodes} 个孪生节点")
        return fail(f"区「{zone.name}」下还有{'、'.join(bits)}，不能删除。"
                    "请先把这些设备/节点分配到别的区，或先把它们移出本区。",
                    code=CODE_CONFLICT, status=409)
    zone.delete()
    return ok(None, message="区域已删除")


@api_view(["POST"])
@permission_classes(PERMS)
def zone_assign_machines(request, pk):
    """把若干设备拨到这个区。

    跨车间一律拒绝（借这个接口把别的车间的设备藏到自己区里，是一条真实的越权路径）。
    """
    _CURRENT["user"] = request.user
    zone, err = _get_zone(pk, for_write=True)
    if err is not None:
        return err

    raw = (request.data or {}).get("machine_ids")
    if not isinstance(raw, list) or not raw:
        return fail("machine_ids 必须是非空数组")
    try:
        ids = [int(x) for x in raw]
    except (TypeError, ValueError):
        return fail("machine_ids 里必须都是整数 id")

    visible = scoped(Machine, "workshop").filter(pk__in=ids)
    found = {m.pk: m for m in visible}
    skipped = []
    moved = 0
    with transaction.atomic():
        for mid in ids:
            m = found.get(mid)
            if m is None:
                skipped.append({"id": mid, "reason": "设备不存在或不在你的车间范围内"})
                continue
            if m.space_zone_id == zone.pk:
                skipped.append({"id": mid, "reason": "该设备已在这个区"})
                continue
            if zone.workshop and m.workshop != zone.workshop:
                skipped.append({"id": mid, "reason": "设备所属车间与区域不一致"})
                continue
            m.space_zone = zone
            m.save(update_fields=["space_zone"])
            moved += 1
    return ok({"moved": moved, "skipped": skipped},
              message=f"已分配 {moved} 台设备" + (f"，跳过 {len(skipped)} 台" if skipped else ""))


@api_view(["DELETE"])
@permission_classes(PERMS)
def zone_remove_machine(request, pk, machine_id):
    """把设备移出这个区（`space_zone` 置 NULL，不删设备）。"""
    _CURRENT["user"] = request.user
    zone, err = _get_zone(pk, for_write=True)
    if err is not None:
        return err
    m = scoped(Machine, "workshop").filter(pk=machine_id).first()
    if m is None:
        return fail("设备不存在或无权访问", status=404)
    if m.space_zone_id != zone.pk:
        return fail("该设备不在此区", status=400)
    m.space_zone = None
    m.save(update_fields=["space_zone"])
    return ok({"id": m.pk, "space_zone": None}, message=f"设备 {m.code} 已移出本区")
