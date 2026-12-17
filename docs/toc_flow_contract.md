# TOC 工序队列接口 v1.0

本轮变更新增 `GET /api/v1/dashboard/production-screen` 响应中的 `toc.flow.routes`。原有 `nodes` 保留跨路线汇总口径，`manual_stations`、排名及其他卡片不受队列选择影响。

## 可选路线

`routes` 是数组，只包含物料可见、有工序且启用的工艺路线，遵循工艺路线列表的物料车间权限。每项包含路线 `id`、`code`、`name`、`version`、物料 `product_code`、`product_name` 及 `steps`。车间筛选只限定在制和报工数据，保留路线原貌。

## 路线工序

`steps` 按原始 `seq` 升序，保留同一道工序的多次加工。每项的 `id` 为路线步骤主键，`code` 为路线编码加 # 和序号，`name` 为路线工序名称，`operation_name` 为关联的工序基础资料名称，未关联时为空字符串。

每步独立统计 `queue_days_median`（天，无可用产出为 null）、`dispatch_count`、`wip_qty`（数量字符串，多单位为 null）与 `wip_by_unit`（按 `unit`、`unit_display`、`wip_qty` 分列）。`is_manual` 标记人工工位。路线步骤不参与汇总节点的最长标记。勾选只改变队列展示，不改写基础资料。
