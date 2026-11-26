"""开放平台 / IoT 接入 —— 模型层。

## 这个 app 到底解决什么问题

MES 之前只有"人操作界面"这一条数据入口：机台状态靠人点、报工靠人填。
但真实的包装/薄膜工厂里，数据有两条**机器入口**：

    南向（往下接设备/子系统）   PLC / 电表 / 温控器 / 第三方采集网关
    北向（往上接业务系统）     WMS / TMS / 集团 ERP / 客户系统

这两条入口的共同点是"**配置驱动**"：接哪台设备、用什么协议、寄存器地址是什么、
对方的接口路径和字段叫什么 —— 全都是**数据**，不是代码。
所以本 app 的核心不是"写协议解析器"，而是把接入这件事**建成可维护的配置**：
运营在页面上加一个网关、一个物模型、一条字段映射，接入就通了。

## 与 mds（物料搬运）的边界 —— 必须分清，两者不要互相调用

    mds          业务级单点对接
                 MES ↔ 某一个具体 WMS 的**物料搬运**语义：
                 领料 / 完工入库 / 发货 / 退料。它懂"一张领料单该怎么拆单"，
                 属于**业务逻辑**，只对接那一个 WMS 适配器。

    openplatform 平台级多协议接入
                 北向：N 个业务系统的 API 网关，配置化（接口 + 字段映射）；
                 南向：物模型 / 协议 / 网关 / 设备实例 / 数据点。
                 它不懂任何业务语义 —— 它只知道"把 A 字段搬到 B 字段"。

判据：**需要理解业务单据含义的 -> mds；只是搬运/转换数据的 -> openplatform。**

所以 openplatform 里**不出现**"领料单/发货单"这类模型，也**不允许**让
mds 去 import openplatform（或反过来）。mds 的 WMS 适配器将来可以复用
openplatform 的字段映射**思路**，但必须是各自独立的实现 —— 一旦互相 import，
"换 WMS 要改谁"这件事就重新变模糊，那正是 mds 存在的理由。

## 演示阶段的三条明确边界（不要误以为已实现）

1. **没有真实协议栈**：不连 Modbus / OPC UA / MQTT，也不解析报文。
   设备探活是**模拟**的（`views.DeviceViewSet.test_connection`），
   返回里带 `demo_mode=true` 明说"未真实连接"。
2. **不是时序数据库**：`DataPoint` 每个 (device, identifier) **只留最新一条**
   （unique_together 物理保证）。历史曲线请接时序库，不要往这张表里灌。
3. **没有真实 HTTP 调用**：北向的 dry-run 只跑**字段映射**，不发请求；
   真实调用需要接出站网关（配额/重试/熔断/凭证托管），不属于本轮范围。
"""

from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from .runtime_models import IntegrationCall, TelemetryMessage, TelemetrySample
from .connection_models import IotSource, IotCollectJob
from .transport_models import TransportProfile, TransportSimulationTask
from .control_models import DeviceControlPolicy, DeviceCommand

from common.models import OperatorMixin, TimestampMixin


# ==================== 枚举 ====================
class GatewayType(models.TextChoices):
    """网关形态：决定"谁在做协议转换"。"""

    HARDWARE = "hardware", "硬件网关"
    EDGE = "edge", "边缘服务"
    DIRECT = "direct", "直连"


class Protocol(models.TextChoices):
    """南向协议。

    只列演示需要的四种。新增协议时**同步改** `services.PROTOCOL_ADDRESS_HINT`，
    否则页面上的地址填写提示会指错格式。
    """

    HTTP = "http", "HTTP"
    MODBUS_TCP = "modbus_tcp", "Modbus TCP"
    OPC_UA = "opc_ua", "OPC UA"
    MQTT = "mqtt", "MQTT"


class ConnStatus(models.TextChoices):
    ONLINE = "online", "在线"
    OFFLINE = "offline", "离线"
    UNKNOWN = "unknown", "未知"


class DataType(models.TextChoices):
    INT = "int", "整数"
    FLOAT = "float", "浮点"
    BOOL = "bool", "布尔"
    STRING = "string", "字符串"
    ENUM = "enum", "枚举"
    #: 结构体/组件（2026-10-26 struct 化）：它**不是可采集的点**，
    #: 而是一组属性的容器（spindle / controller / heater…）。
    #: 单独一个类型值而不是另建表：组件与属性天然同构（都要 identifier / name /
    #: sort），单开一张表会让"遍历一棵属性树"变成两次查询 + 手工拼装。
    STRUCT = "struct", "结构体"


class AccessMode(models.TextChoices):
    R = "r", "只读"
    RW = "rw", "读写"


class AuthType(models.TextChoices):
    NONE = "none", "无鉴权"
    TOKEN = "token", "Token / API Key"
    OAUTH2 = "oauth2", "OAuth 2.0"
    BASIC = "basic", "HTTP Basic"


class ApiDirection(models.TextChoices):
    """接口方向。

    OUT = 我们调对方（出向），例如把完工入库推给 WMS；
    IN  = 对方调我们（入向），例如 WMS 回执。
    方向决定**字段映射的 source/target 谁是谁**，所以必须显式存，
    不能靠猜 —— 同一个接口在两种方向上映射是反的。
    """

    OUT = "out", "出向（我方调用对方）"
    IN = "in", "入向（对方调用我方）"


# ==================== 南向 1：网关 ====================
class Gateway(TimestampMixin, OperatorMixin):
    """硬件网关 / 边缘服务 / 直连采集服务。

    为什么"连接信息"挂在网关上而不是设备上
    -------------------------------------
    一个 Modbus 网关下挂 30 台设备，它们共享同一个 IP:502。
    如果每台设备都存一份 host/port，改一次网关 IP 要改 30 行 ——
    漏一台就是"这台设备永远离线"，而且不报错。
    所以：**连接信息在网关，寻址信息在设备**（`Device.address`）。

    `direct` 类型（直连）没有网关，设备的 host/port 由 `device` 自己带，
    这里 null 是允许的。

    密码字段的处理（**改之前先读**）
    ------------------------------
    `password` 存的是 **Django 的 PBKDF2 密文**（`make_password`），不是明文。
    这么做的代价：**没法拿回来去连设备** —— 真实接入时正确的做法是
    接密钥托管（Vault / KMS），由采集服务侧读取，数据库里只留一个引用。
    现在这样做的价值是：即使演示库被拷走，也不会泄露网关口令，
    而且 API 层从结构上就不可能回显它（见 serializers.GatewaySerializer）。
    用 `set_secret()` / `check_secret()` 读写，不要直接碰 `password` 字段。
    """

    code = models.CharField("网关编码", max_length=64, unique=True)
    name = models.CharField("网关名称", max_length=128)
    gateway_type = models.CharField("网关类型", max_length=16,
                                    choices=GatewayType.choices,
                                    default=GatewayType.HARDWARE)
    protocol = models.CharField("协议", max_length=16,
                                choices=Protocol.choices,
                                default=Protocol.MODBUS_TCP)
    host = models.CharField("主机", max_length=128, blank=True)
    port = models.PositiveIntegerField("端口", null=True, blank=True)
    username = models.CharField("账号", max_length=64, blank=True)
    # 密文（PBKDF2）。空串 = 未配置口令，不是"口令为空"。
    password = models.CharField("口令(密文)", max_length=256, blank=True)
    status = models.CharField("状态", max_length=16, choices=ConnStatus.choices,
                              default=ConnStatus.UNKNOWN)
    last_seen_at = models.DateTimeField("最后心跳", null=True, blank=True)
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "网关"
        verbose_name_plural = "网关"
        ordering = ["code"]

    def __str__(self):
        return f"[{self.code}] {self.name}"

    # ---------- 口令 ----------
    def set_secret(self, raw):
        """写入口令（自动加盐哈希）。传空串表示清除。"""
        self.password = make_password(raw) if raw else ""

    def check_secret(self, raw):
        """校验口令；未配置口令时恒为 False。"""
        if not self.password:
            return False
        return check_password(raw or "", self.password)

    @property
    def has_secret(self):
        """是否配置了口令 —— 前端只该知道这个布尔值。"""
        return bool(self.password)

    @property
    def endpoint(self):
        """host:port 的展示串；直连且未填时返回空。"""
        if not self.host:
            return ""
        return f"{self.host}:{self.port}" if self.port else self.host


# ==================== 南向 2：物模型 ====================
class ThingModel(TimestampMixin, OperatorMixin):
    """物模型（设备"长什么样"的模板）。

    为什么需要模板层，而不是每台设备各写一遍属性
    ------------------------------------------
    制袋车间 80 台同型号制袋机，属性完全一样（转速/温度/产量/状态）。
    没有模板的话，80 台设备要各维护 6 个属性 = 480 行，改一个单位要改 480 次。
    模板 + 实例（`Device.thing_model`）后：属性只在模板上定义一次，
    设备只存"我是哪个模型 + 我的地址是什么"。

    代价（必须知道）：改模板属性会影响**所有**引用它的设备。
    所以 `version` 字段是有意义的 —— 结构性变更（删属性、改数据类型）
    应该发新版本，而不是原地改（历史 DataPoint 的 identifier 会对不上）。
    """

    code = models.CharField("模型编码", max_length=64, unique=True)
    name = models.CharField("模型名称", max_length=128)
    category = models.CharField("设备类别", max_length=64, blank=True,
                                help_text="制袋机 / 淋膜机 / 电表 / 温控器")
    version = models.CharField("版本", max_length=16, default="v1.0")
    description = models.TextField("说明", blank=True)
    is_active = models.BooleanField("是否启用", default=True)

    class Meta:
        verbose_name = "物模型"
        verbose_name_plural = "物模型"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} ({self.name} {self.version})"


    def leaf_properties(self):
        """**可采集的叶子属性**（排除 struct 组件，2026-10-26）。

        struct 化之后 `properties` 里混着组件行（data_type="struct"），
        任何"逐属性采数 / 绑定 / 渲染点位"的地方都必须跳过它们 ——
        组件没有地址、没有数据类型、也不该出现在点位清单里。
        逐个调用点各写一次 `.exclude(...)` 一定会漏（这次实际漏了 8 处），
        所以收成一个方法，谁要遍历点位就调它。
        """
        return self.properties.exclude(data_type=DataType.STRUCT)

class ByteOrder(models.TextChoices):
    """32 位数据跨两个寄存器时的字序（Modbus 现场必填的一个参数）。

    为什么必须有这个字段：同一个 float 在不同 PLC 上摆法是反的 ——
    字节序选错，采上来的数**不会报错**，只是"温度 25.3℃ 变成 1.1e-38"。
    这种错只能靠这张表说清楚，猜不出来。
    """

    ABCD = "ABCD", "ABCD（高字在前）"
    CDAB = "CDAB", "CDAB（字交换）"
    BADC = "BADC", "BADC（字节交换）"
    DCBA = "DCBA", "DCBA（低字在前）"


class ThingProperty(models.Model):
    """物模型属性（一个可采集/可下发的数据点定义）。

    `identifier` 是**跨系统标识**（temperature / speed / status），
    它同时是 DataPoint 里的 identifier —— 所以一旦有设备在报数，
    改 identifier 等于把那台设备的历史数据变成孤儿。重命名请用"停用+新增"。
    """

    thing_model = models.ForeignKey(ThingModel, on_delete=models.CASCADE,
                                    verbose_name="物模型",
                                    related_name="properties")
    identifier = models.CharField("标识符", max_length=64,
                                  help_text="如 temperature / speed / status")
    name = models.CharField("属性名称", max_length=128)
    data_type = models.CharField("数据类型", max_length=16,
                                 choices=DataType.choices,
                                 default=DataType.FLOAT)
    unit = models.CharField("单位", max_length=16, blank=True)
    access = models.CharField("读写权限", max_length=8,
                              choices=AccessMode.choices,
                              default=AccessMode.R)
    min_value = models.FloatField("最小值", null=True, blank=True)
    max_value = models.FloatField("最大值", null=True, blank=True)
    # enum 类型的可选值：{"0": "停机", "1": "运行"} 或 ["停机","运行"]
    # 两种形状都接受（前端渲染时统一成 kv），存库不做归一化 ——
    # 归一化会在"对方系统就是这么给的"场景下丢掉原始信息。
    enum_values = models.JSONField("枚举值", null=True, blank=True)
    sort = models.PositiveSmallIntegerField("排序", default=0)

    # ---------- 组件层级与点位分级（2026-10-26 struct 化）----------
    # 层级：parent 为空 = 顶层（属性或组件）；非空 = 属于某个组件。
    # **只允许一层**（组件的子项不能再是组件）—— 3D 绑定路径只到 `组件.属性`，
    # 允许多层会让绑定表达式没法表达。
    parent = models.ForeignKey("self", null=True, blank=True,
                               on_delete=models.CASCADE,
                               related_name="children",
                               verbose_name="所属组件")
    # 分级：L1 驱动 3D 动画 / L2 上卡片与看板 / L3 只进历史库（**不进物模型**）。
    # 留空 = 未分级（历史数据），界面上按 L2 对待，但不假装已经分过级。
    level = models.CharField("点位分级", max_length=2, blank=True,
                             choices=[("L1", "L1 驱动画面"),
                                      ("L2", "L2 卡片/看板"),
                                      ("L3", "L3 仅历史")])

    # ---------- 属性级点位（"一个属性 → 一个点位"这层映射）----------
    #
    # 为什么加在属性上而不是设备上：设备上原来只有一个 `address` 自由文本，
    # 一台设备 20 个属性共用它 —— 而 Modbus 的真实形态是**每个属性一个寄存器**
    # （40001、40003…）。共用地址的后果是"所有属性读到同一个值"，且不报错。
    address = models.CharField(
        "点位地址", max_length=64, blank=True,
        help_text="Modbus: 40001 / 3x0001；OPC UA: ns=2;s=Temp；MQTT: 主题/键。"
                  "留空 = 还没配点位")
    byte_order = models.CharField(
        "字节序", max_length=8, choices=ByteOrder.choices,
        default=ByteOrder.ABCD,
        help_text="32 位数据跨两个寄存器时的字序；选错数值会变成乱码但不报错")
    scale = models.FloatField(
        "缩放系数", default=1.0,
        help_text="工程值 = 原始值 × 该系数。不能为 0（会让所有采集值变成 0）")

    class Meta:
        verbose_name = "物模型属性"
        verbose_name_plural = "物模型属性"
        unique_together = [("thing_model", "identifier")]
        ordering = ["thing_model", "sort", "id"]
        constraints = [
            # 同一物模型内，非空的点位地址不得重复。
            #
            # 为什么用**条件唯一索引**而不是普通 unique_together：
            # 地址允许留空（还没配点位），而 SQL NULL/空串在唯一约束下会互相冲突，
            # 导致"第二个没配地址的属性存不进去"这种莫名其妙的错。
            # 条件只对非空地址生效，语义正好。
            models.UniqueConstraint(
                fields=["thing_model", "address"],
                condition=~models.Q(address=""),
                name="uniq_address_per_thing_model"),
            # scale = 0 会让所有采集值变成 0，而且不报错。
            # 放数据库约束：admin / 导入脚本 / 以后的采集服务都要过这一关。
            models.CheckConstraint(
                condition=~models.Q(scale=0),
                name="thing_property_scale_not_zero"),
        ]

    def __str__(self):
        return f"{self.thing_model.code}.{self.identifier}"


# ==================== 南向 3：设备实例 ====================
class Device(TimestampMixin, OperatorMixin):
    """南向设备实例（一台真实设备 / 一个采集点）。

    `machine` 可空是**刻意**的
    -------------------------
    不是所有 IoT 设备都是"机台"：电表、温控器、环境传感器都没有
    `mdm.Machine` 档案，也不该为了接个电表就硬造一条机台主数据 ——
    那会把机台台账变成垃圾桶，直接影响 OEE / 设备利用率的统计口径。
    所以：**能挂就挂（拿到机台维度的能耗/状态），挂不上也是合法数据**。

    车间可见性也跟着这个字段走：
    挂了机台的设备按 `machine.workshop` 过滤；没挂机台的（电表类）
    视为全厂共用，对所有车间可见（与 `common.scope` 的规则 R0 同口径）。
    """

    code = models.CharField("设备编码", max_length=64, unique=True)
    name = models.CharField("设备名称", max_length=128)
    thing_model = models.ForeignKey(ThingModel, on_delete=models.PROTECT,
                                    verbose_name="物模型",
                                    related_name="devices")
    gateway = models.ForeignKey(Gateway, on_delete=models.SET_NULL,
                                verbose_name="所属网关", null=True, blank=True,
                                related_name="devices")
    machine = models.ForeignKey("mdm.Machine", on_delete=models.SET_NULL,
                                verbose_name="关联机台", null=True, blank=True,
                                related_name="iot_devices")
    equipment = models.ForeignKey('wcs.WcsEquipment', on_delete=models.SET_NULL, null=True, blank=True, related_name='iot_devices')
    scope_workshop = models.CharField(max_length=32, blank=True)
    external_source = models.ForeignKey('openplatform.IotSource', on_delete=models.PROTECT, null=True, blank=True, related_name='imported_devices')
    external_id = models.CharField(max_length=128, blank=True)
    # 同一网关下可能混挂 Modbus 与 MQTT 设备，所以允许单台覆盖
    protocol_override = models.CharField("协议覆盖", max_length=16,
                                         choices=Protocol.choices,
                                         blank=True,
                                         help_text="留空表示沿用网关协议")
    address = models.CharField("设备地址", max_length=128, blank=True,
                               help_text="从站号/寄存器/节点ID，按协议解释")
    status = models.CharField("状态", max_length=16, choices=ConnStatus.choices,
                              default=ConnStatus.UNKNOWN)
    last_seen_at = models.DateTimeField("最后上报", null=True, blank=True)
    ingest_token_hash = models.CharField("上报令牌摘要", max_length=256, blank=True)
    is_active = models.BooleanField("是否启用", default=True)

    class Meta:
        verbose_name = "南向设备"
        verbose_name_plural = "南向设备"
        ordering = ["code"]
        indexes = [models.Index(fields=["gateway", "status"])]
        constraints=[models.UniqueConstraint(fields=['external_source','external_id'],condition=models.Q(external_source__isnull=False),name='unique_external_iot_device'),
            models.CheckConstraint(condition=~(models.Q(machine__isnull=False)&models.Q(equipment__isnull=False)),name='iot_device_business_exclusive')]

    def __str__(self):
        return f"[{self.code}] {self.name}"

    @property
    def effective_protocol(self):
        """实际生效的协议：设备覆盖优先，否则用网关的。"""
        if self.protocol_override:
            return self.protocol_override
        return self.gateway.protocol if self.gateway_id else ""

    @property
    def workshop(self):
        """归属车间（跟着机台走）；无机台返回空串 = 全厂共用。"""
        return self.machine.workshop if self.machine_id else (self.equipment.warehouse.workshop if self.equipment_id and self.equipment.warehouse_id else self.scope_workshop)


# ==================== 北向 1：对端系统 ====================
class NorthboundSystem(TimestampMixin, OperatorMixin):
    """北向对端系统（WMS / TMS / 集团 ERP / 客户系统）。

    `auth_config` 是 JSON：不同鉴权方式需要的键完全不同
    （token 只要一个 token；oauth2 要 client_id/client_secret/token_url）。
    做成 JSON 而不是拆列，是因为每接一个新系统就要加两列，
    最后表上挂着 30 个大部分为空的列。

    ⚠ **脱敏是出参的责任，不是存储的责任**：库里必须有真值（否则调不通），
    所以脱敏做在 serializers.mask_secrets() 里。**不要**在模型层做，
    否则 adapter 读配置时拿到的就是 "***" —— 那是"看起来安全、实际不可用"。
    """

    business_direction = models.CharField("业务方向", max_length=16,
        choices=[("north", "北向上游"), ("south", "南向下游"), ("unclassified", "待分类")],
        default="north", db_index=True)
    code = models.CharField("系统编码", max_length=64, unique=True)
    name = models.CharField("系统名称", max_length=128)
    base_url = models.CharField("接口根地址", max_length=256, blank=True)
    auth_type = models.CharField("鉴权方式", max_length=16,
                                 choices=AuthType.choices,
                                 default=AuthType.NONE)
    auth_config = models.JSONField("鉴权配置", default=dict, blank=True)
    inbound_token_hash = models.CharField('入向令牌摘要', max_length=256, blank=True)
    timeout_seconds = models.PositiveSmallIntegerField("超时(秒)", default=5)
    retry_times = models.PositiveSmallIntegerField("重试次数", default=2)
    is_active = models.BooleanField("是否启用", default=True)

    class Meta:
        verbose_name = "北向系统"
        verbose_name_plural = "北向系统"
        ordering = ["code"]

    def __str__(self):
        return f"[{self.code}] {self.name}"


# ==================== 北向 2：接口定义 ====================
class NorthboundApi(TimestampMixin, OperatorMixin):
    """北向接口定义（一个系统下多条）。

    `request_schema` / `response_schema` 是**字段定义**（不是 JSON Schema 校验器）：
        {"fields": [{"name": "orderNo", "type": "string", "required": true}, ...]}
    前端拿它渲染"对方要什么字段"，`FieldMapping` 的 source/target 就能做联想。
    不做完整 JSON Schema 是有意的：真做校验就得引 jsonschema 依赖，
    而且演示阶段没人写 schema —— 字段清单才是有用的那 20%。
    """

    system = models.ForeignKey(NorthboundSystem, on_delete=models.CASCADE,
                               verbose_name="所属系统",
                               related_name="apis")
    code = models.CharField("接口编码", max_length=64)
    name = models.CharField("接口名称", max_length=128)
    direction = models.CharField("方向", max_length=8,
                                 choices=ApiDirection.choices,
                                 default=ApiDirection.OUT)
    method = models.CharField("方法", max_length=8, default="POST")
    path = models.CharField("路径", max_length=256,
                            help_text="相对系统 base_url，如 /stock/inbound")
    request_schema = models.JSONField("请求字段", default=dict, blank=True)
    response_schema = models.JSONField("响应字段", default=dict, blank=True)
    enabled = models.BooleanField("是否启用", default=True)

    class Meta:
        verbose_name = "北向接口"
        verbose_name_plural = "北向接口"
        unique_together = [("system", "code")]
        ordering = ["system", "code"]

    def __str__(self):
        return f"{self.system.code}/{self.code}"


class FieldMapping(models.Model):
    """字段映射：我方字段 -> 对方字段（或反向，取决于接口 direction）。

    `transform` 为什么是**白名单字符串**而不是表达式
    ---------------------------------------------
    如果把这里做成 `eval()`/`exec()` 的自由表达式，任何能编辑这个字段的人
    （包括能调 API 的车间账号）就拿到了**服务端代码执行**能力 ——
    这是开放平台类产品最经典的一类漏洞。
    所以只允许 `services.TRANSFORMS` 里登记的几种：空/trim/upper/lower/int/
    float/date_fmt。要加新变换就往那张表里加一个纯函数，走代码评审。

    `is_required` 的含义是"**映射不上就算失败**"：
    dry-run 会把它们列进 `missing_required`，真实调用时应当拒绝发送 ——
    带着空字段发给对方，对方要么报 400，要么更糟：静默存一条脏数据。
    """

    api = models.ForeignKey(NorthboundApi, on_delete=models.CASCADE,
                            verbose_name="所属接口",
                            related_name="mappings")
    source_field = models.CharField("我方字段", max_length=128)
    target_field = models.CharField("对方字段", max_length=128)
    transform = models.CharField("转换", max_length=32, blank=True,
                                help_text="空/trim/upper/lower/int/float/date_fmt")
    is_required = models.BooleanField("必填", default=False)

    class Meta:
        verbose_name = "字段映射"
        verbose_name_plural = "字段映射"
        ordering = ["api", "id"]
        unique_together = [("api", "target_field")]

    def __str__(self):
        return f"{self.source_field} -> {self.target_field}"


# ==================== 南向 4：数据点（只留最新值） ====================
class DataPoint(models.Model):
    """设备数据点**最新值**（不是时序表！）。

    为什么只留最新一条
    ----------------
    这张表的唯一用途是"页面上显示设备现在多少度/转速多少"。
    一旦允许每个 identifier 堆 N 行，它会以每天几十万行的速度膨胀，
    而 99% 的行永远不会被读到 —— 那是时序库的活，不是业务库的活。
    `unique_together` 从**结构上**保证一条 identifier 只有一行
    （采集侧必须用 update_or_create，见 services.record_datapoint），
    这样"有人图省事往里 append"这件事写不出来。

    历史曲线请接 InfluxDB / TDengine / TimescaleDB，本表只做"当前值缓存"。

    `value` 存字符串 + `num_value` 存数值
    ------------------------------------
    value 是**原样**（"1"、""、"ERR"、带单位"23.5℃" 都可能），
    便于排障时看到对方到底发了什么；
    num_value 只在能解析成数字时填，供聚合/告警阈值判断。
    只存一个的话：全存数值 -> 丢掉 "ERR"/枚举；全存字符串 -> 每次聚合都要 cast。
    """

    device = models.ForeignKey(Device, on_delete=models.CASCADE,
                               verbose_name="设备",
                               related_name="datapoints")
    identifier = models.CharField("属性标识", max_length=64)
    value = models.CharField("值", max_length=256, blank=True)
    num_value = models.FloatField("数值", null=True, blank=True)
    collected_at = models.DateTimeField("采集时间")
    source = models.ForeignKey('openplatform.IotSource', on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        verbose_name = "设备数据点"
        verbose_name_plural = "设备数据点"
        # 一个设备的同一属性只留最新一条 —— 见类 docstring
        unique_together = [("device", "identifier")]
        ordering = ["device", "identifier"]
        indexes = [models.Index(fields=["identifier", "collected_at"])]

    def __str__(self):
        return f"{self.device.code}.{self.identifier}={self.value}"


# ==================== AI 接入（2026-10-22 新增） ====================
# 用户要求：「开放平台 增加二级菜单【AI 接入】和对应的功能，比如 MCP 配置、
#           AI 密钥等基础配置功能」。
#
# 定位：这一组是**平台级配置**（跟网关/物模型一样，不按车间切分），
#      只回答两件事 ——「调哪个模型、用什么钥匙」和「能挂哪些工具」。
#      它**不是**聊天功能本身：先把配置管起来，将来接 AI 应用时不用再改表。
#
# 为什么密钥单独建表、并且**接口只回掩码**：
#   密钥一旦下发到前端就等同于泄露（浏览器缓存、日志、截图都会带走）。
#   所以读接口永远只回 `sk-****cd12` 这种形状，写接口允许传新值但**不允许回读旧值**。
#   ⚠ P1 待办：库内明文存储应改为加密列（或外置 KMS），现在能做的只有"不回显"。


class AiProviderKind(models.TextChoices):
    """AI 服务的调用协议（决定 base_url 要不要带 /v1、鉴权头怎么拼）"""

    OPENAI = "openai", "OpenAI 兼容"
    AZURE = "azure", "Azure OpenAI"
    ANTHROPIC = "anthropic", "Anthropic"
    OLLAMA = "ollama", "本地 Ollama"
    CUSTOM = "custom", "其他 / 自建"


class McpTransport(models.TextChoices):
    """MCP 的传输方式：决定这一行是"本地命令"还是"远程地址" """

    STDIO = "stdio", "stdio（本地进程）"
    SSE = "sse", "SSE（远程）"
    HTTP = "http", "Streamable HTTP"


class AiProvider(TimestampMixin, OperatorMixin):
    """AI 模型服务（一个服务商 + 一把钥匙 + 一个默认模型）

    为什么允许"多个同时启用、只有一个默认"：
      现场常有"主力用云端、断网切本地 Ollama"的用法。全禁掉只留一个，
      断网那天没人能在界面上切回来 —— 所以是 enabled 多选 + is_default 单选。
    """

    GENERATION_CHOICES = [('', '不启用模型生成'), ('skill', '大模型 + 内置建模 Skill'),
                          ('meshy', 'Meshy 文本生成3D'), ('tripo', 'Tripo 文本生成3D'),
                          ('custom', '自建生成服务（通用任务协议）')]
    model_generation = models.CharField('模型生成方式', max_length=16, blank=True, default='', choices=GENERATION_CHOICES)
    generation_config = models.JSONField('生成服务参数', default=dict, blank=True)
    name = models.CharField("名称", max_length=64, unique=True)
    kind = models.CharField("调用协议", max_length=16,
                            choices=AiProviderKind.choices,
                            default=AiProviderKind.OPENAI)
    base_url = models.URLField("接口地址", max_length=255, blank=True,
                               help_text="例如 https://api.openai.com/v1；本地 Ollama 填 http://127.0.0.1:11434")
    model_name = models.CharField("默认模型", max_length=128, blank=True,
                                  help_text="例如 gpt-4o-mini / qwen2.5:7b")
    api_key = models.CharField("API 密钥", max_length=256, blank=True,
                               help_text="只存不读：列表接口永远只回掩码")
    is_default = models.BooleanField("默认", default=False,
                                     help_text="同一时刻只允许一个默认（保存时由服务层保证）")
    enabled = models.BooleanField("启用", default=True)
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "AI 服务"
        verbose_name_plural = "AI 服务"
        ordering = ["-is_default", "name"]

    def __str__(self):
        return f"{self.name}({self.get_kind_display()})"


class McpServer(TimestampMixin, OperatorMixin):
    """MCP 服务器配置（本地 stdio 进程 / 远程 SSE / Streamable HTTP）

    为什么 args 与 env 用 JSON 文本而不是子表：
      它们是**给外部进程用的原样参数**，键集合由每个 MCP 服务器自己定，
      建子表等于把别人的配置格式固化进我们的库 —— 每换一个服务器就要迁移。
    """

    name = models.CharField("名称", max_length=64, unique=True)
    transport = models.CharField("传输方式", max_length=8,
                                 choices=McpTransport.choices,
                                 default=McpTransport.STDIO)
    command = models.CharField("启动命令", max_length=255, blank=True,
                               help_text="仅 stdio：例如 npx / python")
    args_json = models.TextField("启动参数(JSON 数组)", blank=True,
                                 default="[]", help_text='例如 ["-y","@modelcontextprotocol/server-filesystem","D:/data"]')
    url = models.CharField("服务地址", max_length=255, blank=True,
                           help_text="仅 sse / http：例如 http://127.0.0.1:3001/sse")
    env_json = models.TextField("环境变量(JSON 对象)", blank=True, default="{}",
                                help_text='例如 {"TOKEN":"****"}；含密钥的项同样只存不读')
    enabled = models.BooleanField("启用", default=True)
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "MCP 服务器"
        verbose_name_plural = "MCP 服务器"
        ordering = ["name"]

    def __str__(self):
        return f"{self.name}({self.get_transport_display()})"


# ==================== 对外 MCP 服务（2026-10-22 新增）====================
# 与上面 `McpServer` 的方向**相反**，别混：
#   McpServer   = 我们是客户端，去连**别人的** MCP 服务器（拉工具给自己用）
#   McpExposure = 我们是**服务端**，把本系统的能力暴露给外部 AI 客户端来调
#
# 为什么做成"单行配置"而不是多条：
#   一个实例只对外提供一个 MCP 入口（协议里 serverInfo 只能有一个）。
#   要区分"给谁用"应该发不同令牌（将来的事），不该让同一台机器挂多个入口 ——
#   那样每个客户端要记不同地址，而地址是最容易配错的一样东西。


class McpExposure(TimestampMixin, OperatorMixin):
    """本系统对外提供的 MCP 服务配置（单行，pk 固定为 1）

    为什么不叫它 McpServerConfig：`McpServer` 已经占了那个名字，而两者方向相反。
    名字撞了以后，读代码的人一定会把"我们的令牌"配到"别人的命令"那一栏。
    """

    enabled = models.BooleanField("启用对外服务", default=False,
                                  help_text="关闭后 /mcp/ 一律 403，不影响已连的客户端重连")
    readonly = models.BooleanField("只读模式", default=True,
                                   help_text="只读时只暴露查询类工具；写操作工具一律不出现（不是调用时拒绝）")
    auth_token = models.CharField("访问令牌", max_length=64, blank=True,
                                  help_text="客户端用 Authorization: Bearer <令牌> 调用；只存不读，接口只回掩码")
    allowed_tools = models.TextField("允许的工具(JSON 数组)", blank=True, default="[]",
                                     help_text="留空 = 按只读模式自动给全部可用工具；填了就只给列出的这些")
    rate_limit_per_min = models.PositiveIntegerField("每分钟调用上限", default=120,
                                                     help_text="同一个令牌每分钟最多几次 tools/call，超出返回 429")
    remark = models.TextField("备注", blank=True)

    class Meta:
        verbose_name = "对外 MCP 配置"
        verbose_name_plural = "对外 MCP 配置"

    def __str__(self):
        return f"对外 MCP（{'启用' if self.enabled else '关闭'}）"

    @classmethod
    def load(cls):
        """取那唯一一行（没有就建一条默认关闭的）。

        为什么不用 get_or_create(pk=1) 直接写死：并发首次访问会撞 unique，
        用 try/except 兜一次比让两个请求互相报错更好。
        """
        obj = cls.objects.first()
        if obj is None:
            try:
                obj = cls.objects.create()
            except Exception:
                obj = cls.objects.first()
        return obj
