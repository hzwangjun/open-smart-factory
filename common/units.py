"""单位写法的归一 —— **全系统只有这一处实现**。

## 为什么需要它
同一个物理单位在这个库里存在两种写法：
  · 字典码 `wan_piece`（`Product.unit` 存的是它，`Uom` 的 value 也是它）
  · 中文标签 `万个`（`mes/models.py` 的 `unit.help_text` 曾经**教人填中文**，
    库存表里已经有人这么填了）

不归一就会被拆成两个桶：`wan_piece 2 笔 / 万个 3 笔`。
**而屏幕上完全正常** —— 只是某个单位的数偏小，没人会怀疑。

## 谁该用它
任何"按单位分组/分桶"的地方：`wms/wip.py`、`mdm/site_api.py` 的分桶、
将来的报表。**不要各写一份** —— 那会长出第二套语义，而且两边都不会报错。

## 判据（防重犯）
看到空单位，先问"它是不是**设计上的沿用**"：
`ReportRecord.unit` 留空 = 沿用 `Product.unit`（见 `ReportRecord.effective_unit`），
**不是"无单位"**。把沿用当缺失去补，会填上一批本该自动继承的值，
从此回落链断开，而看起来像修好了。
所以本模块对空串**只返回空**，由调用方决定是"未定桶"还是"回落产品单位"。
"""
from common.dicts import dict_labels


def uom_labels():
    """单位的 `{码: 中文}`，**字典优先、枚举兜底**。

    为什么要有兜底：归一化靠"中文标签 → 码"的反查表。如果字典没 seed
    （全新环境、或测试库），`dict_labels()` 返回空表 → 反查失败 →
    `万个` 又会被当成独立单位分出去，而且**表面看不出任何异常**。
    这类"逻辑对、但它依赖的数据不存在"比写错代码难发现得多。
    """
    from mdm.models import Uom

    labels = dict_labels("uom", active_only=False)
    for choice in Uom:
        labels.setdefault(choice.value, choice.label)
    return labels


def normalize_unit(raw, label_to_code=None):
    """把一个"单位写法"归一到**字典码**。

    :return: ``(code, was_normalized)``
      · 已经是字典码 → ``(码, False)``
      · 是中文标签 → ``(对应码, True)``
      · 空串 → ``("", False)``（**不猜、不回落**，由调用方决定）
      · 都不认识 → ``(原值, False)``（宁可让它在屏上以陌生写法出现，
        也不要并进"看起来差不多"的单位 —— 猜错比留着更糟）
    """
    if label_to_code is None:
        label_to_code = {v: k for k, v in uom_labels().items()}
    value = (raw or "").strip()
    if not value:
        return "", False
    if value in label_to_code.values():      # 已经是字典码
        return value, False
    if value in label_to_code:               # 中文标签（或历史写法）
        return label_to_code[value], True
    return value, False
