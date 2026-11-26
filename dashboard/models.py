"""dashboard 是「聚合层」，不定义任何业务模型。

历史遗留说明
------------
本文件早期曾复制过一份 Product / SalesOrder / WorkOrder / Machine（教程第 6 章的
简化版），但它们从未生成迁移（dashboard/migrations 只有 __init__.py），属于孤儿模型：
一旦有人执行 `makemigrations`，会凭空生成 dashboard_product / dashboard_salesorder /
dashboard_workorder / dashboard_machine 四张重复表，与 mdm/om/mes 的表并存，
造成「两个产品档案」的数据割裂。

权威模型位置（唯一事实来源）：
    产品 / BOM / 工艺路线 / 机台  -> mdm.models
    销售订单                     -> om.models
    生产工单 / 报工 / 质检        -> mes.models
    仓库 / 库位 / 库存 / 流水     -> wms.models

请不要在此重新定义业务模型。
"""
