# 约束档案列表契约 v1.1

本轮变更（v1.1）：增加关键词、逾期复核筛选和车间范围内的总数、草稿数、逾期数。

`GET /api/v1/mes/toc-constraints/` 仅返回账号可见的档案。显式指定无权访问的
`workshop` 返回 403。列表按档案编号倒序，筛选先于分页，`count` 是筛选后的总条数。

- `q` 去掉首尾空白后，按对象名称或编号、判定依据、备注任一字段包含关键词匹配，空串不筛选。
- `overdue=1` 仅返回生效且复核日早于本地今天的档案，等同于行字段 `review_overdue` 为真。
- 可与 `status`、`constraint_type`（别名 `type`）、`object_type`、`workshop`、`page` 组合。
- `summary` 只受权限和车间影响。计数为 `total_count`（含已关闭）、`draft_count`、
  `active_count` 和 `overdue_count`（生效中的逾期子集）。原有 `primary_present`、
  `primary`、`pending_primary`、`note` 保持不变，无主约束时 `primary` 为 null。

守卫见 `mes/tests_toc_constraint.py` 中的 `test_search_and_review_scope` 和空范围摘要测试。
