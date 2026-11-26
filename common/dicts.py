"""数据字典的读取工具：把"码 → 显示名"的查询集中到一处。

## 为什么需要这个文件

产品分类、计量单位从**代码枚举**改成**数据字典**之后，
任何"把 `composite` 翻成「复合手提袋」"的地方都不能再去读枚举 ——
否则枚举与字典会各说各的（这正是本轮要消灭的"割裂"）。

统一入口在这里：
  * `dict_labels(code)`  —— 一次查出 {码: 显示名}，给"要翻一批"的场景（序列化器）
  * `label_of(code, v)`  —— 翻单个值，查不到就**回退成码本身**

## 为什么查不到要回退成码，而不是报错或留空

历史数据里可能存在字典已被删掉的旧码（比如某个分类停用后从字典移除）。
那时的正确表现是"界面上显示原码"，让人看得见这行有问题、能去修；
留空会让人以为"这行没填"，报错则会让整个列表 500 ——
**两种都掩盖了真正要修的东西**。

## 为什么不做全局缓存

字典改动后必须**立刻**生效（用户会在"产品分类"页改完，再回产品档案看下拉）。
进程级缓存一加，就会出现"改了但界面没变，重启后才对"的鬼故事。
字典只有几十行，一次查询的代价远小于一次"改了没生效"的排查。
"""
from common.models import DictItem


def dict_labels(code, active_only=True):
    """返回某个字典的 {码: 显示名}。

    :param active_only: 只要启用项（下拉用）。翻历史数据时传 False，
        否则被停用的分类会翻不出名字、退化成裸码。
    """
    qs = DictItem.objects.filter(dict_type__code=code)
    if active_only:
        qs = qs.filter(is_active=True)
    return dict(qs.values_list("code", "label"))


# 字典**尚未初始化**时的兜底来源（枚举）。
#
# 为什么保留这层兜底：全新部署、或迁移刚跑完还没执行 seed_dicts 的那个窗口里，
# 字典表是空的。此时如果只认字典，界面上所有分类/单位都会显示成裸码
# （`wan_piece` 而不是「万个」），而产品创建也会被"不在字典里"全盘拒绝 ——
# 一次忘跑命令就把系统变成不可用，代价太大。
#
# 兜底**只读**，不会写库、也不会覆盖字典；一旦字典有条目，就以字典为准。
_ENUM_FALLBACK = {
    "product_category": ("mdm.models", "ProductCategory"),
    "uom": ("mdm.models", "Uom"),
}


def _enum_items(code):
    spec = _ENUM_FALLBACK.get(code)
    if spec is None:
        return []
    import importlib

    module = importlib.import_module(spec[0])
    enum_cls = getattr(module, spec[1])
    return [(c.value, c.label) for c in enum_cls]


def valid_codes(code):
    """该字典当前**认可的取值**：优先字典，字典空则退回枚举。

    返回集合用于校验（`Product.category` / `unit` 的取值检查）。
    为什么"字典空就退回枚举"：见 `_ENUM_FALLBACK` 的说明 ——
    字典是唯一维护入口，但它必须先被初始化。
    """
    codes = set(dict_labels(code))
    if codes:
        return codes
    return {c for c, _ in _enum_items(code)}


def label_of(code, value, default=None):
    """把单个码翻成显示名；查不到就回退。

    回退顺序：`default`（若给了）→ 码本身。**不回退成空串**：
    空串在界面上和"没填"完全同形，是本章开头说的那种"掩盖问题"。
    """
    if not value:
        return default or ""
    labels = dict_labels(code, active_only=False)
    if value in labels:
        return labels[value]
    # 字典里没有：先退回枚举标签（老数据/未初始化），最后才退回码本身
    enum_labels = dict(_enum_items(code))
    if value in enum_labels:
        return enum_labels[value]
    return default if default is not None else value
