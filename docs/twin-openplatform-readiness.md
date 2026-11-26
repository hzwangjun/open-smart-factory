# 数字孪生与开放平台评估及交付说明

更新日期：2026-10-23。

本轮沿用 Django、Python 和现有原生 JavaScript / Three.js，补充可运行的模型处理与接入流程。模型操作集中在「孪生配置 → 模型资产」当前页面；设备、外部接口和 AI 联调放在原开放平台及 AI 接入页面内，遵循现有系统样式，不增加操作跳转。

原数字孪生大屏总览继续使用 2D/2.5D 平面布局。可在「设备查找」输入机台编码或名称，点击「查看模型与详情」直接打开详情，也可在区域平面图点选机台。原详情抽屉会读取该机台孪生节点绑定的已发布 GLB，显示三维模型、资产属性和实时点位，并应用声明式展示行为。未绑定模型、接口失败或 WebGL 不可用时，保留原平面图与业务详情。

## 1. 评估结论

白皮书第 1.3、2.1、2.2 节强调几何、机理和数据驱动的结合，以及模型轻量化、多源数据接入与分析。本项目当前适合先完成“模型资产 → 设备身份 → 实时属性 → 展示行为”的链路。机理仿真、预测维护和工业控制需要额外模型、数据及业务规则，不能仅凭三维画面和 AI 配置视为已经具备。

| 范围 | 本轮补充 | 使用边界 |
| --- | --- | --- |
| 模型资产 | 文件上传、内容指纹去重、转换队列、失败原因、重试、超时恢复、预览、审核发布、节点绑定 | 静态模型；复杂模型仍需实测精度与终端性能 |
| 资产数字信息 | 属性 JSON、组件信息、点位驱动高亮/显隐/旋转 | 声明式展示行为，不执行用户脚本，不下发硬件指令 |
| IoT | 独立设备令牌、HTTP 上报、物模型校验、缩放、最新值与历史采样 | MQTT / Modbus / OPC UA 由采集网关转换后接入；未新增直接采集驱动 |
| 外部系统出向 | 复用字段映射、Token/Basic 鉴权、真实 HTTP 调用、幂等键、调用审计 | 仅管理员可真实调用；超时后的远端执行结果需要核实 |
| 外部系统入向 | 系统令牌、字段映射、持久收件记录、重复请求去重 | 收件状态为 `received`；尚需具体业务消费者创建或修改单据 |
| AI | OpenAI 兼容、Anthropic、Ollama 调用适配、错误与耗时审计 | 需要有效地址、模型及密钥；仅发送手动输入内容 |
| MCP | 保留原配置及对外 MCP 功能，环境变量不通过读接口回显 | 不自动执行配置中的 stdio 命令；远程 MCP 客户端完整联调不在本轮范围 |

## 2. 启动与运行

先完成项目原有依赖安装，再安装模型转换依赖并迁移数据库：

```powershell
.venv\Scripts\python -m pip install -r requirements-twin.txt
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py check
```

Web 服务与模型 worker 分别运行。worker 使用 Django 数据库队列，转换在有超时限制的 Python 子进程中执行，无需 Redis、Celery 或新增服务框架。

```powershell
# 终端一：沿用现有 Web 服务启动方式
.venv\Scripts\python manage.py runserver

# 终端二：持续处理模型任务
.venv\Scripts\python manage.py twin_worker

# 也可只处理当前一批任务后退出
.venv\Scripts\python manage.py twin_worker --once
```

未启动 worker 时，上传文件会保存在队列中等待处理。部署时应由进程管理工具保持 worker 运行；本轮未创建操作系统计划任务。

## 3. 模型资产操作

1. 在「模型资产」选择或新建资产，上传文件并填写版本号。
2. 设置源坐标单位、目标面数与 CAD 曲面精度，提交转换。
3. 检查转换结果、三维外观、尺寸、组件名称与材质，确认后审核发布。
4. 将指定已发布版本绑定到设备节点，配置资产属性和点位展示行为。
5. 在孪生节点关联 IoT 设备，核对实时点位及数据时间。

源文件默认上限 500MB，可通过 `TWIN_MAX_UPLOAD_MB` 调整；转换结果仍限制为单设备30MB、整场景100MB。单设备目标面数范围 100～30000，整场景可设置至500000面，CAD 曲面精度范围 0.01～10mm。实际支持格式由已安装依赖决定，页面读取能力接口显示结果；常用格式转换与超限处理详见 [模型资产操作说明](model-assets-workflow.md)。

- STEP/STP、IGES/IGS：通过 OpenCascade XCAF 读取装配树、名称、实例变换和已有图层，再逐组件三角化；参数历史、约束及完整BIM语义未导入。
- STL、OBJ、PLY、GLB：转换为浏览器可展示的 GLB；毫米、厘米、米可选，GLB 按米处理。
- OBJ 仅读取单文件几何，不读取服务器磁盘或网络上的外部材质、贴图。GLB 需要内嵌资源。
- 当前轻量化面向静态工业模型，骨骼与动画需先导出静态版本。DWG、RVT、FBX 需通过原设计软件导出受支持格式。
- 减面可能改变材质与 UV，减面组件使用统一材质；文件体积也不保证按面数同比下降。原始文件保留，发布前应比较外观与尺寸。

属性示例与行为示例：

```json
{
  "properties": {"manufacturer": "设备供应商", "serial_no": "EQ-001"},
  "behaviors": [
    {"kind": "highlight", "property": "temperature", "operator": "gte", "threshold": 80, "color": "#ff4444"}
  ]
}
```

行为支持 `highlight`、`visibility`、`rotate`，比较方式支持 `gte/gt/lte/lt/eq`。超过 120 秒的数据标记过期并停止驱动展示。资产版本发布与节点绑定是明确操作，不会因上传新文件自动替换正在使用的版本。

## 4. IoT 与外部系统接入契约

设备上报入口为 `POST /api/v1/open/ingest/<device_code>/`，使用 `Authorization: Bearer <设备令牌>`。令牌生成时仅返回一次，数据库保存摘要；轮换或撤销后旧令牌失效。

```json
{
  "message_id": "gateway-001-20261022-0001",
  "collected_at": "2026-10-22T15:00:00+08:00",
  "values": {"temperature": 250, "running": true}
}
```

点位必须已在物模型中定义。数值按物模型 `scale` 换算后校验范围；布尔值必须为 JSON `true/false`。`collected_at` 必须带时区，接受最近 30 天且不超过当前时间 5 分钟的采样。同一 `message_id` 与同一内容重复发送不重复入库；同一 ID 不同内容会被拒绝。迟到采样保留历史，但不会覆盖更新的当前值。历史接口一次最多返回最近 500 项。

维护命令可标记离线设备，并按需要清理旧采样，幂等收件标识保留：

```powershell
.venv\Scripts\python manage.py open_maintenance --offline-seconds 120
.venv\Scripts\python manage.py open_maintenance --offline-seconds 120 --prune-days 30
```

外部出向调用需要 `Idempotency-Key` 请求头或 `request_id`，先验证字段映射再发送。写请求不自动重试：连接超时时，对方可能已经处理，应先核实远端结果，避免重复业务。OAuth2 自动换取及刷新令牌尚未实现，可由网关维护令牌后使用 Token 配置。

外部入向入口为 `POST /api/v1/open/receive/<system_code>/<api_code>/`，使用该系统独立 Bearer 令牌及 `Idempotency-Key`。成功返回 HTTP 202，映射结果持久保存在收件记录中。对接订单、工单、库存时，需要新增明确的业务消费者、业务校验和处理结果回执；当前不会自动改动这些单据。

## 5. AI、审计与扩展

OpenAI 兼容服务的接口根地址填写到 `/v1`，适配器调用 `/chat/completions`；Ollama 填写服务根地址，调用 `/api/chat`；Anthropic 使用 Messages 协议。Azure 专有协议尚未适配，可在服务支持 OpenAI 兼容 `/openai/v1` 时使用兼容配置，并以真实服务联调结果为准。

AI 提示词上限 8000 字，输出请求上限 512 token，HTTP 请求有超时与响应大小限制。调用日志记录目标、请求键、状态、耗时、错误，不保存 AI 提示词/回复或外部出向请求正文。API 密钥保留在服务端；库内 AI 密钥、外部系统鉴权配置尚未迁入密钥管理系统，生产部署仍需控制数据库和配置访问权限。

扩展时继续增加 Python 适配器：模型解析放在 `twin/conversion.py`，外部 HTTP 与 AI 协议放在 `openplatform/adapters.py`，物模型上报校验放在 `openplatform/telemetry.py`。业务单据消费者应调用现有业务服务层，不直接绕过校验写表。

## 6. 验证与交付边界

代码测试覆盖模型上传/转换/发布绑定、下载鉴权、车间范围、重复上报、乱序保护、批量校验原子性、令牌轮换、出向幂等、入向收件、AI 协议与失败审计。可重跑：

```powershell
.venv\Scripts\python manage.py test twin openplatform --noinput
.venv\Scripts\python manage.py makemigrations --check --dry-run
```

本次实际验证结果：

- STEP 与 IGES 实体分别转换为 12 面 GLB，100×200×300mm 包围盒保持一致，并通过 GLB 体检。
- 81920 面 STL 减至 2000 面，重新加载 GLB 核对面数成功。
- 孪生与开放平台共 194 项后端用例：193 项通过、1 项既有跳过；旧页面文案断言调整后，受影响用例及管理员调用权限用例定向复测通过。
- 16 项页面测试、2598 条前端回归断言通过；Django 检查、迁移一致性检查与依赖检查通过。
- 浏览器实际走通同页上传、预览、发布、绑定、机台抽屉 GLB 展示，以及开放平台历史数据读取和 AI 同页联调面板，未出现页面脚本异常。
- 已在本机 `127.0.0.1:8000` 使用项目 `.venv` 启动 Web 服务及模型 worker；重启电脑后按本文命令重新启动。测试数据使用独立数据库，不混入现有业务数据。

本地测试服务和样例模型能验证软件流程，不能替代真实现场验收。正式投用前仍需使用实际 CAD 文件、工控终端、采集网关、上游业务系统和 AI 服务密钥验证模型外观与性能、设备点位/单位、业务映射、断网恢复、调用额度及负载。当前未完成真实云服务、现场硬件与生产吞吐验收。

整场景导入、工作区交互及仓库大屏操作见 [模型资产操作说明](model-assets-workflow.md)。

## 参考

- 用户提供的《腾讯数字孪生云白皮书 2023》，重点参考第 1.3、2.1、2.2 节；原文件：`C:/Users/PC/Downloads/腾讯数字孪生云白皮书2023(1).pdf`。
- [Trimesh API](https://trimesh.org/trimesh.html)、[GLB 导出接口](https://trimesh.org/trimesh.exchange.gltf.html)。
- [CadQuery / OpenCascade 相关形状与导入 API](https://cadquery.readthedocs.io/en/latest/classreference.html)。
- [OpenAI Chat Completions 接口](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)。
