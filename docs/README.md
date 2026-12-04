# 文档索引

本目录收录项目的设计、契约与决策记录。**代码是最终事实来源**——文档与代码冲突时以代码为准，
并请提 issue 指出过时的文档。

> 写作约定：所有术语用「中文（English）」并列，见 [术语表](glossary.md)；
> 任何契约类文档只有一处权威来源，副本一律视为过期。

## 入门与总览

- [documentation_guide](documentation_guide.md)
- [mvp-scope](mvp-scope.md)
- [open_source_readiness](open_source_readiness.md)
- [backend_module_assessment](backend_module_assessment.md)
- [business_reassessment](business_reassessment.md)
- [arch_gap_plan](arch_gap_plan.md)

## 工程约束与规范

- [constraints](constraints.md)
- [ui_spec](ui_spec.md)
- [design_review](design_review.md) —— 设计评审清单（机器守卫管不到的那部分：方向、丰富度位置、文案、构图）
- [anti_slop](anti_slop.md) —— 反 AI 味的三条可机读规则（跨色相渐变 / emoji 图标 / 过粗字重）
- [color_spec](color_spec.md)
- [components](components.md)
- [ui_component_roadmap](ui_component_roadmap.md)
- [ui_inspiration](ui_inspiration.md)
- [glossary](glossary.md)
- [manufacturing_terminology](manufacturing_terminology.md)
- [equipment_taxonomy](equipment_taxonomy.md)

## 主数据与工艺

- [product_master_ia](product_master_ia.md)
- [bom-workbench](bom-workbench.md)
- [bom_erp_gap](bom_erp_gap.md)
- [material_bom_product_design](material_bom_product_design.md)
- [material_dual_uom_design](material_dual_uom_design.md)
- [material_process_function_plan](material_process_function_plan.md)
- [material_genealogy_analysis](material_genealogy_analysis.md)
- [material_handling_assessment](material_handling_assessment.md)
- [manufacturing-example-data](manufacturing-example-data.md)
- [isa95_product_assessment](isa95_product_assessment.md)
- [soft_packaging_improvement_plan](soft_packaging_improvement_plan.md)

## 生产执行

- [qc_golive](qc_golive.md)
- [hot_paths](hot_paths.md)

## 订单 / 采购 / 客户

- [crm](crm.md)
- [crm_gap_plan](crm_gap_plan.md)
- [crm_erp_contract](crm_erp_contract.md)
- [purchasing](purchasing.md)

## 仓储与设备（ASRS / WCS）

- [asrs_component](asrs_component.md)
- [asrs_excel](asrs_excel.md)
- [asrs_followup_progress](asrs_followup_progress.md)
- [asrs_render_matrix](asrs_render_matrix.md)
- [asrs_slot_progress](asrs_slot_progress.md)
- [rack-slot-color-spec](rack-slot-color-spec.md)
- [agv_integration_contract](agv_integration_contract.md)

## 数字孪生

- [scene-editor](scene-editor.md)
- [twin-openplatform-readiness](twin-openplatform-readiness.md)
- [twin_borrow](twin_borrow.md)
- [cimpro_benchmark](cimpro_benchmark.md) —— CIMPro 孪大师对标：取数配置层 / 大屏编辑器 / 构件级绑定
- [twin_data_quality](twin_data_quality.md)
- [twin_exec_plan](twin_exec_plan.md)
- [twin_m5_publish](twin_m5_publish.md)
- [twin_prereq_slot_library](twin_prereq_slot_library.md)
- [twin_tech_route](twin_tech_route.md)
- [canvas_interaction_product_design](canvas_interaction_product_design.md)
- [scada_25d_product_design](scada_25d_product_design.md)
- [model-assets-workflow](model-assets-workflow.md)
- [ai-model-generation](ai-model-generation.md)
- [factory-twin-case-20261030](factory-twin-case-20261030.md)

## 开放平台与集成

- [openplatform-status](openplatform-status.md)
- [iot-twin-integration](iot-twin-integration.md)

## 报表与运营分析

- [reports](reports.md)
- [report_contract](report_contract.md)
- [report_touch_acceptance](report_touch_acceptance.md)
- [ops_module](ops_module.md)
- [metric_scope_two_screens_review](metric_scope_two_screens_review.md)
- [two_screens_api_assessment](two_screens_api_assessment.md)
- [two_screens_functional_spec](two_screens_functional_spec.md)
- [two_screens_ux_design](two_screens_ux_design.md)
- [screen_scope](screen_scope.md)
- [data_platform_design](data_platform_design.md)

## 权限与组织

- [permission_model_review](permission_model_review.md)
- [role_permissions](role_permissions.md)
- [role_special_optimization](role_special_optimization.md)
- [organization_authorization_roadmap](organization_authorization_roadmap.md)

## 项目管理

- [pm_p0_spec](pm_p0_spec.md)
- [pm_plane_gap](pm_plane_gap.md)
- [ai-enablement-proposal](ai-enablement-proposal.md)
- [DRAFT-20261030-ui-shell-and-save-policy](DRAFT-20261030-ui-shell-and-save-policy.md)

## 架构决策记录（ADR）

不可逆或有代价的技术选择，每条一个文件，格式见 [template](adr/template.md)。

- [ADR-0001-sqlite-vs-postgresql](adr/ADR-0001-sqlite-vs-postgresql.md)
- [ADR-0002-output-counting-three-branches](adr/ADR-0002-output-counting-three-branches.md)
- [ADR-0003-mcp-readonly-list-level-filter](adr/ADR-0003-mcp-readonly-list-level-filter.md)
- [ADR-0004-remove-transfer-1to1-guard](adr/ADR-0004-remove-transfer-1to1-guard.md)
- [ADR-0016-no-ui-framework-runtime](adr/ADR-0016-no-ui-framework-runtime.md)
- [ADR-20261119-001-工程复盘-IOC大屏](adr/ADR-20261119-001-工程复盘-IOC大屏.md)
- [ADR-20261120-001-下线运营分析页](adr/ADR-20261120-001-下线运营分析页.md)
