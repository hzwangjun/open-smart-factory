"""孪生模块的枚举与常量 —— **唯一一份**。

为什么集中在这里，而不是各模型文件里各写一遍 choices
----------------------------------------------------
同一个"状态"会在四个地方被读到：模型的 `choices`、admin 的筛选、接口的序列化、
命令的校验。只要其中一处自己抄一份字符串列表，就会有一天两边不一致，而
**不一致不会报错** —— 表现是"后台里能选、接口里查不到"或"筛选少一行数据"。
所以这里定义一次，别处 import。

与 DDL 的对应关系：`report/twin_asset_ddl.md` §0A（枚举）与 §0A 末尾（常量）。
"""

from django.db import models


# ==================== E1 资产类型 ====================
class AssetType(models.TextChoices):
    """模型资产的类型。**决定它能被放进哪一级场景**。

    为什么 `slots_container`（立库货架）要单独一档而不是 `equipment` 的一种：
    货架的"格口"是**参数化生成**的（1768 个格子按 cols×levels×rows×depths 算），
    不是模型里一个个画出来的。把它和"一台设备"混在一档，渲染层就分不清
    "这个模型里的 mesh 要不要 1:1 画出来"。所以它必须自成一档，并且
    **禁止作为 `model` 型节点插入场景**（服务层校验）。
    """

    BUILDING = "building", "楼栋"
    FLOOR = "floor", "楼层"
    ZONE = "zone", "区域"
    EQUIPMENT = "equipment", "单机设备"
    LINE = "line", "产线/输送线"
    SLOTS_CONTAINER = "slots_container", "立库货架"


# ==================== E2 版本状态（5 态） ====================
class AssetVersionStatus(models.TextChoices):
    """资产版本状态。**状态机在服务层，不在枚举里**。

    ⚠ 为什么 P0-a 也一定要有 `published` 这一档，而不新造一个 `ready`：
    **一个状态只许有一个名字。** 若 P0-a 写 `ready`、P0-b 写 `published`，
    迁移脚本、报表、前端就都要分叉判断 —— 而这正是本项目反复在治的病。
    P0-a 只是把**可走的边**收紧到 `STATUS_EDGES_P0A`（draft → published），
    枚举本身仍然是 5 态。
    """

    DRAFT = "draft", "草稿"
    TRANSCODING = "transcoding", "转码中"
    PENDING_REVIEW = "pending_review", "待审"
    PUBLISHED = "published", "已发布"
    DEPRECATED = "deprecated", "已弃用"


# ==================== E3 节点类型（5 类） ====================
class NodeType(models.TextChoices):
    """场景节点的 5 种类型 —— **设备身份来源是类型的一部分**。

    为什么是 5 类而不是 3 类（区域/模型/格口）：
    数据库要能表达"`machine` 型节点必须有 `machine`"。如果"有模型的机台"和
    "楼栋体块"都叫 `model`，约束就写不出来 —— 只能靠代码自觉，而代码会漏。

    每类的"必须有什么 / 不许有什么"见 `TwinAssetNode.Meta.constraints`。
    """

    GROUP = "group", "区域轮廓"
    ASRS_SLOTS = "asrs_slots", "参数化格口"
    MODEL = "model", "纯模型节点"
    MACHINE = "machine", "生产机台"
    EQUIPMENT = "equipment", "仓储设备"


#: 参与"设备模型覆盖率"的两类节点。
#:
#: `group`/`asrs_slots`/`model` **不进这个分母**：它们本来就不该有"设备模型"
#: 这回事。混进去会让覆盖率永远显示"缺 30 个"，而运维怎么补都补不完。
#: 接口的 `coverage` 四个数与 admin 的"缺模型"筛选都读这一份。
DEVICE_NODE_TYPES = (NodeType.MACHINE, NodeType.EQUIPMENT)

#: 上一条的**裸值**列表（给 `filter(node_type__in=...)` 用）。
#:
#: 为什么单独给一份 list 而不是直接 `DEVICE_NODE_TYPES`：枚举成员是 str 子类，
#: 传进 `__in` 大多数时候能工作，但"大多数时候"正是最坑的那种 —— 一旦某天
#: Django 改了 `__str__` 的行为，筛选会**静默变成空集**（页面显示"没有缺模型的设备"），
#: 而这种绿看起来像好消息。裸值不会有歧义。
DEVICE_NODE_VALUES = [NodeType.MACHINE.value, NodeType.EQUIPMENT.value]



# ==================== E4 精度级 ====================
class PrecisionLevel(models.TextChoices):
    """场景精度级。三角形预算是**成本闸门**，必须能被单独设定和审计。"""

    L1 = "L1", "城市级/厂区级"
    L2 = "L2", "区域级"
    L3 = "L3", "场景级"
    L4 = "L4", "构件级"
    L5 = "L5", "零件级"


#: 精度级 → 观看距离与三角形预算（DDL §0A E4 全表）。
#: `single_tri_budget`（单构件上限）是**硬上限**：超了就是自检 error，阻断发布。
PRECISION_LEVELS = {
    "L1": {"name": "城市级/厂区级", "min_view_m": 3000,
           "tri_budget": 50_000, "single_tri_budget": 2_000},
    "L2": {"name": "区域级", "min_view_m": 1000,
           "tri_budget": 200_000, "single_tri_budget": 5_000},
    "L3": {"name": "场景级", "min_view_m": 200,
           "tri_budget": 500_000, "single_tri_budget": 30_000},
    "L4": {"name": "构件级", "min_view_m": 10,
           "tri_budget": 1_500_000, "single_tri_budget": 100_000},
    "L5": {"name": "零件级", "min_view_m": 3,
           "tri_budget": 5_000_000, "single_tri_budget": 500_000},
}

#: 单构件三角形硬上限（team-lead 裁决）。与上表的 L3 值一致 ——
#: 本项目主用 L3，所以"硬上限"就取 L3 的单构件预算，避免出现"默认级超硬上限"。
SINGLE_COMPONENT_TRI_LIMIT = 30_000


# ==================== E5 组件身份匹配方式 ====================
class IdentityMatch(models.TextChoices):
    """新版本里的组件是"怎么认出来的"。`seq` 是弱匹配，要报警。"""

    EXTRAS = "extras", "extras.comp_id"
    NAME = "name", "父节点+名称"
    SEQ = "seq", "父节点+顺序位（弱）"
    NEW = "new", "新增"


# ==================== E6/E7 轻量化任务 ====================
class LightweightMode(models.TextChoices):
    MODEL = "model", "减面"
    PARAMETRIC = "parametric", "格口参数化"


class JobStatus(models.TextChoices):
    QUEUED = "queued", "排队"
    RUNNING = "running", "进行中"
    SUCCEEDED = "succeeded", "成功"
    FAILED = "failed", "失败"
    CANCELLED = "cancelled", "取消"


#: 任务可走的边。只在服务层的 `can_move_job_to()` 里读，别处不许写 if。
JOB_EDGES = {
    ("queued", "running"), ("queued", "cancelled"),
    ("running", "succeeded"), ("running", "failed"), ("running", "cancelled"),
    ("failed", "queued"),
}

#: 失败重试上限。超了 `failed → queued` 拒绝（409 retry_limit）。
MAX_JOB_ATTEMPTS = 3

#: 单版本组件数硬上限（B6 不分页的保护）。
MAX_COMPONENTS_PER_VERSION = 20_000


# ==================== E8 绑定种类 ====================
class BindingKind(models.TextChoices):
    """`static` = 位置不变的对象；`dynamic` = 状态会变的对象。空 = 未绑定。"""

    STATIC = "static", "静态"
    DYNAMIC = "dynamic", "动态"


class GeomType(models.TextChoices):
    """节点在平面上的几何形态。输送线用 line，AGV 用 point。"""

    BOX = "box", "面（矩形）"
    LINE = "line", "线"
    POINT = "point", "点"


class DataDirection(models.TextChoices):
    READ = "read", "只读"
    WRITE = "write", "只写"
    BOTH = "both", "读写"


class RefreshMode(models.TextChoices):
    """`event` 要推送通道，P0 没有 —— 服务层只放行 none/polling。"""

    NONE = "none", "不刷新"
    POLLING = "polling", "轮询"
    EVENT = "event", "事件推送"


class TriggeredBy(models.TextChoices):
    """任务是谁发起的。**这一列是"客户自助 ≤5 分钟"这条验收的唯一证据来源**：
    全是 `manual` 就说明还在靠人跑命令，P95 必然不达标 —— 一条 GROUP BY 就能看出来。
    """

    UPLOAD = "upload", "上传即入队"
    SYNC = "sync", "同步触发"
    MANUAL = "manual", "人工"
    # 2026-10-28 新增：跨资产内容复用（源文件 sha256 + 参数指纹都相同 → 不重转，
    # 直接把已有产物挂到新版本上）。**必须单独一档，不能塞进 upload**：
    # 这一列是"客户自助 ≤5 分钟"的验收证据来源，复用几乎不耗时；混进 upload 会让
    # 平均耗时的分母里混进一堆 0.02 秒的记录，P95 就再也反映不出真实的转换成本了。
    REUSE = "reuse", "复用已有产物"


class ReleaseStatus(models.TextChoices):
    """发布快照的状态。**撤销是状态，不是删除** —— 客户截图里的第 3 版要能查。"""

    PUBLISHED = "published", "已发布"
    REVOKED = "revoked", "已撤销"


# ==================== 状态机常量（P0-a / P0-b 的唯一开关） ====================
#: P0-a 只开一条边：CLI 摄入直接到 published（不做转码、不做审核）。
STATUS_EDGES_P0A = {("draft", "published")}

#: P0-b 开全表（规格 §7.1）。
STATUS_EDGES_FULL = {
    ("draft", "transcoding"), ("draft", "pending_review"),
    ("transcoding", "pending_review"), ("transcoding", "draft"),
    ("pending_review", "published"), ("pending_review", "draft"),
    ("published", "deprecated"),
}

#: ⚠ **P0-b 只改这一行**（一个 switch，不是散落各处的 if）。
STATUS_EDGES = STATUS_EDGES_P0A


# ==================== 字典种子（9 行，0001 的 RunPython 灌） ====================
#: (code, name, is_bindable_default, sort_order)
#:
#: 为什么必须挪到迁移里灌而不是"用户自己建"：`TwinAssetComponent.semantic_type`
#: 的默认值是字符串 `"other"`，且外键是 `PROTECT`。字典是空的时候，
#: 组件导入的第一行就会因为找不到 `other` 而失败 —— 一个空字典就能让整条导入链断掉。
SEMANTIC_TYPE_SEEDS = [
    ("equipment", "设备主体", True, 10),
    ("conveyor", "输送段", True, 20),
    ("bay", "货位/库位", True, 30),
    ("door", "门", True, 40),
    ("panel", "面板/护罩", False, 50),
    ("rack", "货架/支腿", False, 60),
    ("structural", "结构件（柱/梁/地坪）", False, 70),
    ("label_point", "标注点（无几何）", False, 80),
    ("other", "其他", False, 90),
]


# ==================== 设备主类型分类（2026-10-22）====================
# 分类树"子类"用这个（用户要求：按设备主类型分，如堆高车/AGV、输送线/移载机、提升机）。
#
# ⚠ **wcs 的 equipment_type 词表不改**：
#   它是 WCS 自己的协议词表（还有别处在用），而"主类型"是**给人看的归类**，
#   两个层次不同。所以分类表放在 twin 侧，靠 types 列表把词表值归到主类型。
#   这也是"弱对齐"：一份映射表，而不是去改别人的词表。
#
# 真实分布（2026-10-22 实测 170 台）：
#   conveyor 62 / other 48 / lifter 25 / shuttle 13 / hoist 8 / rgv 4
#   rack 3 / agv 2 / lift 2 / stacker 2 / depalletizer 1
# 其中 **lifter(25) 与 lift(2) 是同一个意思的两种拼写** —— 词表脏，
# 这里合并归类（不改 wcs 词表，只在归类时当同一个）。
EQUIPMENT_CATEGORIES = [
    {"key": "handling", "label": "调度与搬运", "types": ["agv", "rgv", "hoist",
                                                     "forklift", "dispatch", "att"]},
    {"key": "conveying", "label": "输送系统", "types": ["conveyor", "transfer",
                                                      "roller", "chain"]},
    {"key": "storage_lift", "label": "存取与提升", "types": ["stacker", "shuttle",
                                                          "lifter", "lift",
                                                          "fourway", "asrs"]},
    {"key": "packing", "label": "拆码与包装", "types": ["depalletizer",
                                                      "palletizer", "wrapper",
                                                      "labeler"]},
    {"key": "storage", "label": "存储与工位", "types": ["rack", "station", "shelf",
                                                      "workbench"]},
    {"key": "utility", "label": "公用与辅助", "types": ["other", "power", "env",
                                                      "compressor", "light"]},
]

#: 词表值 → 主类型 key 的反查表（构建一次，避免每次查都遍历）
_EQUIPMENT_TYPE_TO_CATEGORY = {}
for _c in EQUIPMENT_CATEGORIES:
    for _t in _c["types"]:
        _EQUIPMENT_TYPE_TO_CATEGORY[_t] = _c["key"]


def equipment_category(equipment_type):
    """把 wcs 的 equipment_type 归到"主类型"。

    返回 (key, label)。**认不出的值归到「其他设备」**而不是丢掉 ——
    丢掉的话那台设备在树里就消失了，用户会以为"没有这台设备"。
    """
    if not equipment_type:
        return ("utility", "公用与辅助")
    key = _EQUIPMENT_TYPE_TO_CATEGORY.get(str(equipment_type).lower())
    if key:
        for c in EQUIPMENT_CATEGORIES:
            if c["key"] == key:
                return (c["key"], c["label"])
    return ("other", "其他设备")
