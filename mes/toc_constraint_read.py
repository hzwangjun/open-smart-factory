"""TOC M4：排产侧对约束档案的**只读**查询（独立模块，不建不写档案）。

为什么单独放一个模块而不是写在 `mes/scheduling.py` 里：
  `mes/tests_toc_constraint.py::test_screen_and_toc_helpers_never_create_constraints`
  把 `scheduling.py` 列入「观测/计算代码不许引用约束档案」的静态名单，
  防的是大屏/排产自动把候选写成约束（观测层不得自动成档）。
  但 M4 的「约束优先」必须**读**主约束来加权 → 读操作收进本模块：
    · 只有 `primary_capacity_constraint()` 一个只读函数；
    · 没有任何 create / update / delete；
    · 档案的唯一写入口仍是 `mes/toc_constraint_api.py`（人工建档/确认/设主）。
"""

from .models import (TocConstraint, TocConstraintStatus,
                     TocConstraintType)


def primary_capacity_constraint():
    """当前生效的主约束，且仅当它是**产能约束**时返回；否则 None。

    判据照 M1 现有模型：`is_primary=True` 必为生效档案（DB 约束），
    这里再显式带 `status=active` + `constraint_type=capacity`：
      · 没有主约束 / 只有草稿或关闭档案 → None（不加权、不编基准）；
      · 主约束是投料/政策/市场 → None（**非产能类不加权**，口径同 M2b）。
    """
    return (TocConstraint.objects
            .filter(is_primary=True, status=TocConstraintStatus.ACTIVE,
                    constraint_type=TocConstraintType.CAPACITY)
            .order_by("pk").first())
