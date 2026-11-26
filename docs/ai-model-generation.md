# 系统内 AI 模型生成

入口为「开放平台 → AI 接入」和「孪生配置 → 模型资产」，没有 Codex 自动任务。

在 AI 接入新增/编辑服务，选择「模型生成方式」，填写地址、模型名和密钥。密钥不回显。支持多个服务同时配置，在模型资产页按需选择：

| 生成方式 | 配置与能力 |
| --- | --- |
| 大模型 + 内置建模 Skill | OpenAI 兼容、Azure OpenAI兼容地址、Anthropic、Ollama、自建兼容协议；大模型返回声明式建模参数，由 Python 工具构建分组 GLB。支持3D和2.5D浅立体模型。 |
| Meshy | 地址通常为 `https://api.meshy.ai`，模型名称按账号可用版本配置。当前调用文本生成3D几何预览，不自动追加付费材质细化任务。 |
| Tripo | 地址通常为 `https://openapi.tripo3d.ai/v3`，模型名称按账号可用版本配置。当前生成分组几何模型，关闭材质，不启用Meshopt压缩。 |
| 自建生成服务 | 适配其他厂商、内部建模工具或 Skill 网关，采用下面的任务协议；支持服务声明的3D/2.5D输出。 |

原生接口依据 [Meshy 文档](https://docs.meshy.ai/en/api/text-to-3d) 和 [Tripo 文本生成接口](https://developers.tripo3d.ai/en/docs/generation-text-to-model/standard)、[任务查询](https://developers.tripo3d.ai/en/docs/task-query) 接入；具体模型与账号额度仍需使用现场配置联调。下载域名填写服务实际返回模型所在的公共 HTTPS 域名，不填写通配符、签名链接或密钥。

在模型资产页选择「AI生成」，选择服务和模型类型，描述尺寸、组件与分组，点击「生成并预览」。无需先创建资产。既有 `twin_worker` 负责生成与转换，Web请求不等待长任务；生成结果暂存为新版本，转换完成后预览并点击「导入模型」，再配置组件属性、数据和展示行为，最后审核发布。AI输出是示意几何，不代替真实尺寸测量或工程设计。

内置 Skill 只接受最多256个组件的分组、长方体、圆柱和球体参数，检查坐标、尺寸、颜色和父子关系；不执行 AI 返回的 Python、shell 或任意脚本。2.5D 通过压缩竖直方向生成浅立体几何，保留组件层级与绑定锚点。更复杂的CAD建模可由自建服务输出GLB再接入。

## 自建服务任务协议

配置相对提交路径（如 `/generate`）、查询路径（如 `/tasks/{task_id}`）和允许下载域名，使用所配置的API密钥进行Bearer鉴权：

```json
POST /generate
{"prompt":"两层货架","mode":"3d","format":"glb","request_id":"UUID"}

返回：{"task_id":"task-123"}

GET /tasks/task-123
处理中：{"status":"running","progress":50}
成功：{"status":"succeeded","progress":100,"model_url":"https://assets.example.com/model.glb"}
失败：{"status":"failed"}
```

成功结果必须是内嵌资源的静态GLB，沿用现有大小、面数与格式检查。下载不携带服务密钥，限制公共域名、重定向、大小和耗时，并固定解析地址避免访问本机或内网。

任务持久化保存，不依赖浏览器持续打开。提交请求按用户和UUID去重。远端提交超时不自动重复提交，避免重复计费；已知远端编号的失败任务可恢复查询。停止跟进会阻止后续自动处理，不能承诺终止厂商端已运行任务或退还费用。修改服务地址或模型后，不会把原任务发往新地址。

相关接口位于 `/api/v1/twin/generation/providers/`、`/generation/prepare/`、`/assets/<id>/generations/`、`/generation/jobs/<id>/cancel/`、`/generation/jobs/<id>/retry/`。生成发起与管理仅限有写权限的管理员；资产访问和后台处理均重新校验用户权限与数据范围。

验证使用隔离数据库与本地模拟HTTP服务，已实际走通配置服务、2.5D生成、分层GLB、自动转换、确认导入与审核发布；未调用用户真实付费接口。原生厂商接口通过协议测试，真实账号联调需配置有效服务与密钥。
