"""孪生模块的服务层：默认值收口 / 覆盖率口径 / 节点注册（rebuild）。

为什么这些逻辑不放 model、也不放 view
------------------------------------
* **model 只管"这一行对不对"**（字段合法、约束满足）；
* **view 只管"参数怎么进来、响应怎么出去"**（不写业务判断，否则改个界面就改业务）；
* 剩下的"跨多行/跨多表、要被命令和接口同时调用"的规则，全部放这里。

本文件里的每一个函数都至少有两个调用方 —— 只有一处用的逻辑不该放这儿。
"""

from django.db import transaction
from django.db.models import Count, Q

from twin.constants import DEVICE_NODE_VALUES, NodeType


# ==================== 组件默认值收口 ====================
def apply_semantic_default(component, *, force=False, asset_type=None):
    """把字典里的 `is_bindable_default` 复制到组件上 —— **四条创建路径的唯一收口**。

    为什么必须有这个函数（产物评审追加，缺了它字典就是摆设）
    ------------------------------------------------------
    `TwinAssetComponent.is_bindable` 是 team-lead 裁定的**列默认值 True**，
    而字典里 `panel`（护罩）/`rack`（货架）/`structural`（结构件）的默认是 **False**。
    两者同时存在时，如果创建路径不显式从字典取值，列默认值 `True` 就会把字典的
    `False` 抹平 —— 表现是"结构件也能点"，**没有任何报错**，也没人会去查为什么。

    四条路径：① 单条新建（admin / B7）② 批量导入 ③ CLI 补导 ④ 将来的 v2 导入。
    `save()` 里已经调了一次（覆盖 ①②），但 `bulk_create()` **绕过 save()**，
    所以 ③④ 必须自己调本函数 —— 这就是它必须是一个**独立可调用的函数**而不是
    "写在 save 里的一行"的原因。

    :param force: True = 无条件用字典值覆盖（创建时用）；False = 只在新建时生效
    :param asset_type: 已知资产类型时直接传，省一次查询（批量导入传它可避免 2 万次查询）
    :raises ValueError: 字典里没有这个 code（不允许静默当 True 处理）
    """
    from twin.models import TwinSemanticType

    code = component.semantic_type_id or "other"
    default = (TwinSemanticType.objects
               .filter(code=code)
               .values_list("is_bindable_default", flat=True)
               .first())
    if default is None:
        # 字典缺失必须炸。若静默按 True 处理，那批组件的语义就是"编的"，
        # 而"能点/不能点"会决定图上哪些部件会响应鼠标 —— 编不得。
        raise ValueError(
            f"语义类型 {code!r} 不在 TwinSemanticType 字典里，"
            f"无法决定 is_bindable 初值（先跑 migrate 灌字典）")

    if force or component.pk is None:
        component.is_bindable = default

    # 阶二：`slots_container` 资产的组件一律强制不可绑（team-lead 裁决）。
    # 这个判断**跨两跳**（component → version → asset.asset_type），所以 DB 约束写不出来。
    if asset_type is None:
        asset_type = _asset_type_of(component)
    if asset_type == "slots_container":
        component.is_bindable = False

    return component


def enforce_slot_container_unbindable(component, *, asset_type=None):
    """立库货架的组件强制不可绑 —— 与 `apply_semantic_default` 同一判据的独立入口。

    为什么单独一个函数而不是塞进上面那个：
        上面那个会**写** `is_bindable`（创建时从字典取值）；
        这个只做**否决**（不管字典怎么说，货架就是不能绑）。
        两者语义不同 —— 将来若出现"格口可以被点（用来定位某个库位）"的需求，
        只需要放开这一个函数，而不会连带改掉"创建时从字典取初值"的行为。
    """
    if asset_type is None:
        asset_type = _asset_type_of(component)
    if asset_type == "slots_container":
        component.is_bindable = False
    return component


def _asset_type_of(component):
    """取组件所属资产的 `asset_type`；查不到时返回 None（不抛）。

    为什么拿不到不抛：这是在 `save()` 路径上，抛异常会把"建组件"整条链断掉；
    而"资产类型查不到"只可能发生在中间态（version 还没落库），此时
    字典那一步已经能兜住主要风险。

    用 `values_list("asset__asset_type")` 而不是 `component.asset_version.asset`：
    后者要两次 FK 解引用（两次查询），而且 version 不在库里时会抛
    `RelatedObjectDoesNotExist` —— 那会把"建组件"变成一个难懂的 500。
    """
    from twin.models import TwinAssetVersion

    if not component.asset_version_id:
        return None
    return (TwinAssetVersion.objects
            .filter(pk=component.asset_version_id)
            .values_list("asset__asset_type", flat=True)
            .first())


# ==================== 覆盖率口径（唯一一份） ====================
def node_coverage(qs=None):
    """节点覆盖率的**四个数** —— 接口、admin、自检、命令共用这一份。

    | 字段 | 数的是什么 |
    |---|---|
    | `node_total` | 全表行数 |
    | `scene_bound_total` | `scene` 非空的节点数（= 已入场景） |
    | `model_ready_total` | `asset_version` 非空的 **machine + equipment** 节点数 |
    | `model_missing_total` | `asset_version` 为空的 **machine + equipment** 节点数 |

    **恒等式**：`model_ready_total + model_missing_total == 设备型节点数`。
    `group`/`asrs_slots`/`model` **不进这个分母** —— 它们本来就不该有设备模型，
    混进去会让覆盖率永远显示"缺 30 个"，运维怎么补都补不完。

    为什么现在就给四个数而不是一个总数：
        运维看到"覆盖率 0%"不知道该补哪一样。**"未入场景"和"没模型"是两件事**，
        合成一个数就分不清下一步该做哪件。
    """
    from twin.models import TwinAssetNode

    qs = TwinAssetNode.objects.all() if qs is None else qs
    return qs.aggregate(
        node_total=Count("id"),
        scene_bound_total=Count("id", filter=Q(scene__isnull=False)),
        model_ready_total=Count(
            "id", filter=Q(node_type__in=DEVICE_NODE_VALUES,
                           asset_version__isnull=False)),
        model_missing_total=Count(
            "id", filter=Q(node_type__in=DEVICE_NODE_VALUES,
                           asset_version__isnull=True)),
    )


# ==================== 节点注册（rebuild，幂等） ====================
def rebuild_nodes(*, dry_run=False, include_zones=True,
                  include_machines=True, include_equipment=True):
    """由空间树 + 设备台账生成/更新孪生节点。**幂等**。

    幂等键（每类一个，都落在 DB 的部分唯一约束上）
    --------------------------------------------
    | 类型 | 幂等键 | 为什么 |
    |---|---|---|
    | `group` | `(node_type, space_zone)` | 一个区一个轮廓，不可能有两个 |
    | `machine` | `machine_id` | `uniq_twin_node_machine` 兜底 |
    | `equipment` | `wcs_equipment_id` | `uniq_twin_node_wcs` 兜底 |

    ⚠ 设备型节点**不复制 `pos_*`**：`ck_twin_node_no_pos_for_machine` 明确禁止
      机台节点在孪生侧另存一份坐标（坐标归 `mdm.Machine`，两份必然漂移）。

    ⚠ `is_manual=True` 的节点**不覆盖**：那条是人手调过的（比如把某台机器挪了
      2 毫米避开柱子），命令再跑一次就把它抹掉，等于"人做的工被机器吃掉"，
      而且**不会报错** —— 只会在某天发现画面又歪了。

    :return: ``{"created": n, "updated": n, "skipped_manual": n, "dry_run": bool}``
    """
    from mdm.models import Machine, SpaceZone
    from wcs.models import WcsEquipment

    from twin.models import TwinAssetNode

    report = {"created": 0, "updated": 0, "skipped_manual": 0,
              "dry_run": bool(dry_run)}

    # ---- 先把"要建什么"算出来（纯内存，不写库）----
    wanted = []  # [(node 实例 or 已存在行的 pk, 幂等键说明, 默认字段)]

    code_owner = {}  # code -> 说明，用于提前发现跨类型撞码

    def claim_code(code, what):
        if not code:
            raise ValueError(f"{what} 的编码为空，无法生成节点编码")
        if code in code_owner:
            raise ValueError(
                f"节点编码冲突：{code!r} 同时来自 {code_owner[code]} 和 {what}。"
                f"code 是全表唯一的，必须先改名再注册（否则会静默只留一条）")
        code_owner[code] = what

    if include_zones:
        for zone in SpaceZone.objects.select_related("floor__building").all():
            claim_code(f"zone:{zone.code}", f"区域 {zone.code}")
            wanted.append(("zone", zone))
    if include_machines:
        for m in Machine.objects.all():
            claim_code(m.code, f"机台 {m.code}")
            wanted.append(("machine", m))
    if include_equipment:
        for e in WcsEquipment.objects.all():
            claim_code(e.code, f"WCS 设备 {e.code}")
            wanted.append(("equipment", e))

    # ---- 一次把已存在的节点读进来（避免 300 次查询）----
    existing_zone = {n.space_zone_id: n for n in TwinAssetNode.objects.filter(
        node_type=NodeType.GROUP.value, space_zone__isnull=False)}
    existing_machine = {n.machine_id: n for n in TwinAssetNode.objects.filter(
        machine__isnull=False)}
    existing_equipment = {n.wcs_equipment_id: n for n in TwinAssetNode.objects.filter(
        wcs_equipment__isnull=False)}

    to_create, to_update = [], []

    for kind, obj in wanted:
        if kind == "zone":
            old = existing_zone.get(obj.pk)
        elif kind == "machine":
            old = existing_machine.get(obj.pk)
        else:
            old = existing_equipment.get(obj.pk)

        if old is not None and old.is_manual:
            # 人改过的，整行跳过 —— 连 code 都不动。
            report["skipped_manual"] += 1
            continue

        defaults = _node_defaults(kind, obj)
        if old is None:
            to_create.append(TwinAssetNode(**defaults))
        else:
            for field, value in defaults.items():
                setattr(old, field, value)
            to_update.append(old)

    report["created"] = len(to_create)
    report["updated"] = len(to_update)

    if dry_run:
        return report

    with transaction.atomic():
        # bulk_create 不调用 save()/clean()，这是**刻意的**：clean() 里那几条
        # "按类型该有什么"的规则在这里必然满足（都是本函数按类型拼出来的），
        # 逐行 full_clean 300 次会慢十倍，而它挡不住的东西（并发插入）由 DB 唯一约束兜。
        if to_create:
            TwinAssetNode.objects.bulk_create(to_create, batch_size=200)
        if to_update:
            TwinAssetNode.objects.bulk_update(
                to_update,
                fields=["code", "node_type", "space_zone", "machine",
                        "wcs_equipment", "asset_version", "scene", "sort_order"],
                batch_size=200)
    return report


def _node_defaults(kind, obj):
    """按来源对象拼出节点字段。**这里是"哪来的设备算什么类型"的唯一判断处。**"""
    if kind == "zone":
        return {
            "code": f"zone:{obj.code}",
            "node_type": NodeType.GROUP.value,
            "space_zone": obj,
            # group 型不许挂版本（格口/轮廓靠参数生成，不换 mesh）
            "asset_version": None,
            "sort_order": 0,
        }
    if kind == "machine":
        return {
            "code": obj.code,
            "node_type": NodeType.MACHINE.value,
            "machine": obj,
            "space_zone": obj.space_zone,
            # 机台节点的 asset_version 允许为空（裁决④）：P0-a 客户还没灌模型
            "asset_version": None,
        }
    return {
        "code": obj.code,
        "node_type": NodeType.EQUIPMENT.value,
        "wcs_equipment": obj,
        # ⚠ WcsEquipment 目前**没有 space_zone 字段**（任务 #47）。这里必须写 None，
        #   不能"猜一个区"——猜出来的归属会让覆盖率看起来正常，而实际是编的。
        "space_zone": None,
        "asset_version": None,
    }
