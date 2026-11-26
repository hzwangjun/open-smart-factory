# 立库参数 Excel 导入契约 v1.0

- `GET /api/v1/wms/asrs/racks/<id>/excel-template/` 下载当前立库的一行参数模板；`POST /api/v1/wms/asrs/racks/<id>/excel-preview/` 通过 multipart `file` 上传 .xlsx，只校验并返回表单参数，不修改参数或库位。写权限沿用立库参数权限。
- 工作簿仅一个工作表、表头及一行数据：库身份、列数、排数、深数、层数、巷道数、库房宽（米）、库房深（米）、库房高（米）、原点X（米）、原点Y（米）。库身份必须与当前选择的立库一致，不接受公式。
- 成功返回 `data.fields`，键为 cols、rows、depths、levels、aisles、w、d、h、x、y。前端填入现有编辑表单，用户检查预览后沿用现有带版本号的保存和库位变更预览流程。文件大小限制 2 MiB、解压后 20 MiB。
