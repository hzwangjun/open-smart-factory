"""L2 例外清单：**库存写入不走「单据 + 任务」的、有理由的例外**。

L2 的方向是"新增的库存写入一律走单据 + 任务"。存量里有几处是**业务本身不需要单据**
的，它们留在 `wms_service` 直调上，但必须在这里登记，否则三个月后会变成
"没人知道为什么这些没做"的名单。

## 每条例外的三条硬要求（有测试逐条机械检查，不靠人复核）

1. `why` 必须是**判据式**的理由 —— 能被人拿数据反驳的那种。
   「暂时没时间」不合格；「已有领料单时它必须不生效」合格。
2. `test` 指向的用例必须**真实存在** —— 用 unittest loader 按名字取，取不到就红。
   （防"清单里写了个测试名，但那个测试不存在或改过名"：那种情况清单和断言都绿，
     而守卫是空的。）
3. 不许有待补充条目 —— `why` 里出现 `BANNED_WORDS` 任一即红。

## 为什么不把理由写成注释散在各处

散在注释里的理由不会有人读到，也不会有人核对它是否还成立。
写成一个结构 + 三条断言，"还成立吗"这个问题就变成可以机器回答的问题。
"""

# `why` 里禁止出现的词：出现即说明这条理由还不是理由。
# 写成常量而不是靠记性 —— 下一个人往清单里加例外时会先撞上它。
BANNED_WORDS = (
    "暂", "暂时", "待", "待补充", "以后", "后续", "先这样", "TBD", "TODO",
    "FIXME", "没时间", "先不做",
)

# key 形式：`相对仓库根的路径::函数或方法名`
L2_EXCEPTIONS = {
    # ---- ③ 凹印倒扣：料耗的兜底，不是出库业务 ----
    "mes/handlers.py::_backflush_for_operation": {
        "why": "按工序倒扣是料耗的兜底，不是出库业务；料耗的正主是领料单（或投料单），"
               "该函数开头已有 already_issued 判断：已有执行完成的领料单时"
               "它必须不生效。若收编成出库单，已领料的会重复扣减、未领料的会"
               "凭空产生一张没人领过的领料凭证。",
        "test": ("mes.tests.StepBackflushTests."
                 "test_T23b_skips_backflush_when_material_already_issued"),
    },
    # ---- 工单完工入库：工序级入库已接管时的兜底 ----
    "mes/handlers.py::receive_for_work_order": {
        "why": "工单完工整体入库只是**未配工序产出时的兜底**：路线里只要有工序"
               "配了产出，工序级入库已经把它们逐道入账，此处必须拒绝（否则成品仓"
               "凭空多一份）。判据是该函数里的 configured 判断。",
        "test": ("mes.tests.StepLevelReceiptTests."
                 "test_T22_no_double_receipt_into_finished"),
    },
    # ---- 销售发货：履约单据，不是仓库作业单 ----
    "om/services.py::ship": {
        "why": "发货扣的是**已检可用库存**，且已有独立校验（未检品不进可用量、"
               "超交允收率上限）；它的凭证是发货单，不是仓库出库作业单。"
               "再包一层出库单会让同一次发货出现两张凭证，且发货不以"
               "拣货任务为前提（客户自提时现场直接装车）。",
        "test": "om.tests.ShipRuleTests.test_ship_rejects_over_delivery",
    },
    # ---- 领料/退料：领料单本身已经是单据 ----
    "mds/adapters.py::submit": {
        "why": "领料单（MaterialDispatch）本身就已经是单据，且它已经带了"
               "库区定位与缺料报错（见 _pick_location 与 shortage）；"
               "再生成出库单等于同一次领料两张凭证，而对账时没人知道该认哪张。",
        "test": "mds.tests.LocalExecuteTests.test_submit_executes_and_deducts",
    },
}
