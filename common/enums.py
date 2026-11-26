"""公共枚举：车间定义在 common，避免各 app 循环引用。

注意：必须用**显式类成员**写法（FABRIC = "fabric", "制布车间"），
不能用 TextChoices("X", [(value, label), ...]) 的列表构造 ——
Django 的函数式 API 在这里会把 value/label 顺序反转，导致数据库里
存进中文而过滤时用 code，永远匹配不上。
"""

from django.db import models


class Workshop(models.TextChoices):
    """车间（全系统组织维度）"""

    FABRIC = "fabric", "制布车间"
    COATING = "coating", "淋膜车间"
    FLEXO = "flexo", "柔印车间"
    BAG = "bag", "制袋车间"
    BLOWN = "blown", "吹膜车间"
    # 显示名用「凹印车间」而不是「印刷车间」（用户 2026-10-19 决定；
    # 出处：提交 11b5d72 的说明原文「用户 2026-10-19 裁定：无纺布行业大部分是
    # 凹印，"印刷"是含凹印与复合印的统称，现场只有凹印一道工序 —— 显示名统一
    # 改成「凹印车间」」；截至 2026-10-21 未见后续覆盖）：
    # 无纺布行业里**大部分是凹印**，"印刷"是包含凹印与复合印的统称，
    # 而本厂现场只有凹印这一道工序 —— 叫"印刷车间"会让人以为还有别的印刷工艺。
    # 码仍然是 `print`：它是数据锚点（15 台机器 / 5 道工序 / 1 个仓库都存着这个值），
    # 改码等于静默断掉全部引用，而界面上只会看到"车间没了"。
    PRINT = "print", "凹印车间"
    COMPOSITE = "composite", "复合车间"


# 供非模型场景使用（仓储过滤、接口参数校验等）
WORKSHOP_CODES = [c.value for c in Workshop]
WORKSHOP_LABELS = dict(Workshop.choices)


def workshop_label(code):
    return WORKSHOP_LABELS.get(code, code)


def valid_workshop(code):
    return code in WORKSHOP_LABELS
