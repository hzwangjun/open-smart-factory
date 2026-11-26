# IoT 与数字孪生统一设备配置

## 使用入口

进入「孪生配置 → 模型资产 → 组件与数据 → 设备布局」。选择已有设备、直接接入 PLC / 网关、API 接入 WCS / SCADA 或模拟设备。「配置接入 / 新增设备」在当前页面弹窗内完成操作，复用开放平台的同一份 IoT 配置。开放平台保留集中运维入口，不再复制设备台账。

已有模型中的设备：选中原组件，绑定已有 IoT 设备，无需再增加几何。基础模型缺少设备：选设备、外观和所属分组，点击模型放置或输入位置，也可保存后选实例拖动摆放。坐标以所属分组为基准，单位米；旋转为度。默认外观含制袋机、CNC、淋膜机、输送机、传感器和货架，属于低面数示意模型；也可使用已发布的精细设备模型。

新增、移动、修改和删除实例先保存草稿，在「发布与接口 → 发布设备布局」发布快照。基础模型须先审核发布。大屏刷新后读取新布局；未发布的修改不影响已发布版本。仓库大屏和数字孪生共用模型清单、组件实时数据接口及设备实例标识，不另建数据接口。业务库存和生产统计继续使用原 WMS / MES 接口。

## 三种接入

- PLC / 网关：创建或选择设备及物模型，选择 Modbus TCP、OPC UA 或 MQTT，填写 IP、端口和点位映射。直接连接设备和连接本地网关使用同一套驱动，地址填写实际可到达的设备/网关地址。
- API：选择已在开放平台配置的外部系统，填写只读 GET 相对路径、数组路径、外部设备编码及名称字段、属性路径。先预览，再启用并执行「同步目录并采集」。初次同步创建设备，后续按“源 + 外部设备编码”更新同一设备，周期采集只更新已同步设备。新设备须手动再次同步目录；不自动删除外部目录中消失的设备。WCS / SCADA 的不同字段映射到统一物模型后供组件绑定。已有 WCS 业务设备可在 IoT 设备台账中关联；同步目录不会自动修改业务设备台账。
- 模拟：在接入弹窗内展开「无 PLC 调试」，打开「新增 / 编辑模拟设备与点位」，自行创建设备、选择协议、配置点位。保存后刷新模拟设备清单，选择设备与协议，创建接入配置，再真实读取测试、启用并采集。模拟设备具有显式 [模拟] 标记，默认不会启用周期采集。

默认物模型提供制袋机、CNC、淋膜机、传感器常用属性；PLC 地址必须按现场点表填写。可复用或自行维护开放平台中的其他物模型。一个属性只能有一个启用的数据源，防止 HTTP 上报与轮询互相覆盖。

## 运行命令

使用项目 Python 虚拟环境：

```powershell
.venv/Scripts/python -m pip install -r requirements-iot.txt
.venv/Scripts/python -m pip install -r requirements-simulator.txt
.venv/Scripts/python manage.py migrate
.venv/Scripts/python manage.py iot_worker
# 另一个终端，按需启动可配置模拟器
.venv/Scripts/python manage.py iot_simulator
```

保持现有 Django / Python 技术栈，采集和模拟器各为独立管理命令，无需引入另一套业务服务。Web 请求提交采集任务，iot_worker 执行有时限的真实读取。探活和预览不写设备测量值；同步 / 采集写入现有 IoT 最新点位和历史消息。采样时间、属性类型、量程、字序和来源在入库前验证。超过 120 秒的数据在孪生运行接口中标记 stale；错误或旧样本不会把设备恢复为在线。

模拟器默认监听本机：HTTP 8930、Modbus TCP 15020、OPC UA 14840、MQTT 11883。模拟器配置保存在 `.run/iot-simulator.json`，支持 JSON 导入合并和导出；默认一台制袋机仅为示例。启动参数支持自定义端口和 `--config-path`，`IOT_SIMULATOR_BASE_URL` 可指定同机 HTTP 管理地址。浏览器内嵌控制台经过 Django 管理员鉴权和 CSRF 校验，再访问服务端本机模拟器；无需从用户电脑直连服务端本机端口。

### 十二台模拟机台示例

本示例会在当前数据库创建标有 `[模拟]` 的机台、南向设备、物模型和本机 Modbus 网关，机台会进入现有统计；仅在明确允许写入演示数据的环境运行。模拟器产生运行和温度点位，采集成功后温度点绑定到对应机台；没有配置真实设备或自动创建空间位置。离线兜底使用同一组演示编码，但其静态文件本身不会采集数据。

在项目目录下，使用有采集管理权限的现有管理员账号，依次执行（后两条保持各自进程运行）：

```powershell
python manage.py demo_gateway --user <管理员账号> --config .run/demo-iot.json
.venv/Scripts/python manage.py iot_simulator --config-path .run/demo-iot.json
python manage.py demo_gateway --user <管理员账号> --poll
```

在「开放平台 → 南向设备」查看模拟设备及网关，在「制造执行 → 生产设备」查找 `DEMO-` 机台。采集进程只轮询 `DEMO-IOT-` 开头的启用源，每轮间隔 30 秒；重新执行配置时保留已有记录，编码冲突时拒绝覆盖。进程不会随电脑重启自动恢复；应先确认端口和进程状态，再按上述命令重启。停止模拟器或采集进程后数据会过期，不能当作真实现场状态。

可配置至多 50 台模拟设备，每台 50 个点位；可使用固定值、正弦、递增、计数、随机及布尔脉冲。支持手动覆盖值、运行、停机、报警、通信异常/停报、冻结及越界场景。变化参数为 min/max/step/period；属性量程为 limit_min/limit_max，可选 scale、enum_values。Modbus 通过不同 Unit ID 区分设备，OPC UA 通过节点、MQTT 通过主题、HTTP 通过设备编码区分。

## 协议边界与连接配置

Modbus TCP 支持功能码 1/2/3/4，只读线圈、离散量、保持和输入寄存器；格式 uint16/int16/uint32/int32/float32/bool。地址从 0 开始，例如 holding:0:float32、input:2:uint16、coil:0，也接受传统 40001/30001 形式。32 位字序由物模型属性的 ABCD/CDAB/BADC/DCBA 配置决定。

OPC UA 使用明确 NodeId。匿名调试和 Basic256Sha256,SignAndEncrypt 安全模式可用；账号认证必须配合安全模式。高级配置示例：

```json
{"security":"Basic256Sha256,SignAndEncrypt","username_env":"IOT_OPC_USER","password_env":"IOT_OPC_PASSWORD","certificate_env":"IOT_OPC_CERT","private_key_env":"IOT_OPC_KEY","server_certificate_env":"IOT_OPC_SERVER_CERT"}
```

采集进程中的上述环境变量分别保存凭据或证书绝对路径，JSON 中只存环境变量名称。MQTT 使用明确主题及 timestamp_path，可配置 tls、username_env、password_env、ca_certificate_env；账号认证须使用 TLS。当前 MQTT 采用有时限的订阅读取，适合低频状态联调；不是面向高频消息的长连接消费集群。采集周期最少 5 秒，单次时限最长 20 秒。PLC / MQTT 主机填写有效 IP。

API 当前一次最多读取 500 台设备，单个数据源使用同一物模型；异构设备按类型分源。复杂分页需在外部 API / 网关按库区、类型或车间提供受限目录。IoT 属性采集只读，不下发生产设备控制指令。S7、EtherNet/IP、Modbus RTU 等原生驱动尚未实现，可先由网关转为已支持协议；不能将协议枚举理解为采集驱动已经可用。

单个模型布局最多 500 个实例，整体三角形预算 50 万。设备行为可复用属性驱动高亮、显隐和转动；示意外观不代表真实设备几何或物理仿真。现场 PLC 仍需使用真实点表和实际设备联调。

## 开源组件

模拟器直接使用 Python 开源协议实现：[PyModbus](https://github.com/pymodbus-dev/pymodbus)、[asyncua](https://github.com/FreeOpcUa/opcua-asyncio)、[aMQTT](https://amqtt.readthedocs.io/en/latest/)、[Eclipse Paho Python](https://eclipse.dev/paho/clients/python/docs/)。版本锁定在两个 requirements 文件。Django 负责配置、权限、任务和模型关联，协议服务由这些组件承载。

## 本次验证

后端回归 268 项通过（1 项跳过），前端既有断言 2598 条通过。通过真实网络连接本地模拟器验证了四种协议；自定义 CNC 点表的 CDAB 字序也通过四种协议读取核对。模拟器停报时 Modbus/OPC UA/MQTT 读取失败、API 保留旧时间戳，越界值在入库前拒绝。浏览器验证了当前模型页内配置模拟设备、采集、添加默认外观、发布布局，以及仓库大屏和数字孪生组件实时数据展示。测试业务记录仅存在独立 QA 数据库，当前业务库未自动插入模拟设备。
