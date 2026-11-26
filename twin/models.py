"""数字孪生（Twin）：模型资产 / 场景节点 / 场景发布 / 语义字典 —— 9 张表。

数据层唯一真源是 `report/twin_asset_ddl.md`（架构师，v1.0）。
**team-lead 2026-10-22 的五处裁决优先于 DDL**，每处都用「⚠ 裁决覆盖」标出。

四族九表
--------
族 A 模型资产（客户自己灌的）
    TwinModelAsset            资产（编码/类型/默认归属区）：人读的稳定主体
    TwinAssetVersion          版本（文件/指纹/面数/精度级/状态）
    TwinAssetComponent        组件节点（跨版本稳定 comp_id，绑定的唯一锚点）
    TwinLightweightJob        轻量化任务（可能失败/重试/取消，所以要有表）
族 B 空间对象（设备在孪生里的身份）
    TwinAssetNode             场景节点（5 类），含设备双外键与变换
族 C 场景与发布（冻结快照）
    TwinScene / TwinSceneRelease / TwinSceneReleaseVersion
族 D 字典
    TwinSemanticType          组件语义类型（9 行，0001 里灌）

三条贯穿全文件的纪律
--------------------
1. **不存第二份真值**。`renderable`（能不能画）由 `asset_version` 派生、
   `current_version`（当前版本）由 `published_at` 派生、`asset_kind`（设备种类）
   由 `wcs_equipment.equipment_type` 派生 —— 一律不落列。
   落列 = 两份数据，不一致时**不报错**，只会在某天有人发现"显示的版本和实际用的不一样"。
2. **外键的 `on_delete` 逐条都有理由**（DDL §11）。判据是：
   删了之后这张图上会不会出现"有个框但没台账"的幽灵。
3. **`CheckConstraint` 用 `condition=` 而不是 `check=`**：Django 6.1 已移除
   `check` 参数（5.1 起废弃）。任务书/DDL 里写的 `check=` 照抄会 `TypeError`。

类顺序照 DDL §0 抄（不改）——目的是所有外键都能用类引用，`makemigrations`
的依赖顺序也稳定。
"""

from django.db import models
from django.utils import timezone

from common.models import OperatorMixin, TimestampMixin
from mdm.models import PosSource
from twin.constants import (
    AssetType,
    AssetVersionStatus,
    BindingKind,
    DataDirection,
    GeomType,
    IdentityMatch,
    JobStatus,
    LightweightMode,
    NodeType,
    PrecisionLevel,
    RefreshMode,
    ReleaseStatus,
    TriggeredBy,
)


# ==================== 族 D · 表 9/9：语义类型字典 ====================
class TwinSemanticType(models.Model):
    """组件语义类型（9 行，0001 的 RunPython 灌）。

    为什么它是一张表而不是 `choices` 常量
    ------------------------------------
    团队要求"新增『充电桩』『称重台』这类语义时不该发一次版"。
    `choices` 写死在代码里，加一个值就要改代码 + 部署；
    字典表加一行，后台点两下就完事。

    代价（刻意接受）：改 `code` 会撞 `PROTECT` —— 因为组件用
    `to_field="code"` 引用它。**这正是想要的**：改 code 等于断掉几百个组件的语义，
    而这种断裂在界面上表现为"这些部件突然不能点了"，不报错。
    """

    code = models.CharField("机读码", max_length=32, unique=True,
                            help_text="外键的被引用列，改它等于断引用")
    name = models.CharField("中文名", max_length=32)
    is_bindable_default = models.BooleanField(
        "默认可绑", default=True,
        help_text="该语义的组件**新建时** is_bindable 的初值（不是列默认值）")
    is_active = models.BooleanField("启用", default=True, db_index=True)
    sort_order = models.IntegerField("排序", default=0)
    remark = models.CharField("说明", max_length=128, blank=True)

    class Meta:
        verbose_name = "组件语义类型"
        verbose_name_plural = "组件语义类型"
        db_table = "twin_semantic_type"
        ordering = ["sort_order", "code"]

    def __str__(self):
        return f"{self.code} {self.name}"


# ==================== 族 A · 表 1/9：模型资产 ====================
class TwinModelAsset(TimestampMixin, OperatorMixin):
    """模型资产 —— 模型文件"人读的稳定主体"。

    为什么需要这一层（而不是直接管文件）
    ----------------------------------
    客户嘴上说的是"8# 楼那个模型""A 库堆垛机"，不是"某个 sha256"。
    绑定、版本、删除守卫都挂在这个主体下面；文件（`object_key`）放在版本上。

    刻意**没有**的三列（都是第二真值源）：
    - `current_version`：由"已发布版本中 `published_at` 最大者"派生；
    - `triangle_count` / `lod_level`：每版不同，属于**版本**不属于资产。
    """

    code = models.CharField("资产编码", max_length=64, unique=True,
                            help_text="建档后不许改：改了所有外部引用都断，而且不会报错")
    name = models.CharField("资产名称", max_length=128)
    is_staging = models.BooleanField('待确认导入', default=False, db_index=True)
    asset_type = models.CharField("资产类型", max_length=16,
                                  choices=AssetType.choices,
                                  default=AssetType.EQUIPMENT, db_index=True)
    source_format = models.CharField("源格式", max_length=8, default="glb",
                                     help_text="P0 只收单文件 glb（贴图内嵌）")
    space_zone = models.ForeignKey(
        "mdm.SpaceZone", verbose_name="默认归属区域",
        on_delete=models.SET_NULL, null=True, blank=True,
        related_name="twin_assets",
        help_text="删区域不被『一个默认归属』卡住；孤儿资产由自检报 asset_orphan")
    is_active = models.BooleanField("启用", default=True, db_index=True,
                                    help_text="停用而非删除；停用后不出现在『可插入资产』里")
    remark = models.CharField("备注", max_length=256, blank=True)
    properties = models.JSONField("资产属性", default=dict, blank=True)
    behaviors = models.JSONField("展示行为", default=list, blank=True,
                                 help_text="声明式规则，不执行脚本；通过设备点位驱动高亮、显隐与旋转")

    class Meta:
        verbose_name = "孪生模型资产"
        verbose_name_plural = "孪生模型资产"
        db_table = "twin_model_asset"
        ordering = ["code"]

    def __str__(self):
        return f"{self.code} {self.name}"


# ==================== 族 A · 表 2/9：资产版本 ====================
class TwinAssetVersion(TimestampMixin, OperatorMixin):
    """资产版本 —— 文件 + 面数 + 状态的最小不可分单元。

    为什么文件字段是 `object_key` 而不是 Django 的 `FileField`（DDL 差异 D2）
    ----------------------------------------------------------------------
    换存储后端若用 FileField，路径已经写进库里 → 要么写数据迁移，要么留一堆
    需要重新解释的历史路径。`object_key` 只存**相对键**（由 `twin/storage.py`
    解析成绝对路径），换后端/换机器零迁移。

    ⚠ 版本表**只存源文件**。渲染文件由接口派生：
      取该版本最新 `succeeded` 任务的 `output_object_key`，没有则回退 `object_key`。
      接口必须同时下发 `source_url` 与 `render_url` 两个字段 ——
      只给一个，前端会把**源文件**当渲染文件加载（10 万面，首屏 3 秒，而且不报错）。
    """

    asset = models.ForeignKey(TwinModelAsset, verbose_name="资产",
                              on_delete=models.CASCADE, related_name="versions")
    map_images = models.ManyToManyField('TwinMapImage', blank=True, related_name='versions')
    import_confirmed = models.BooleanField('已确认导入', default=True, db_index=True)
    version_no = models.CharField(
        "版本号", max_length=16,
        help_text="人读版本号（v1 / V1.0-2026Q4）。不许自动编号 —— 客户有自己的规矩")
    status = models.CharField("状态", max_length=20,
                              choices=AssetVersionStatus.choices,
                              default=AssetVersionStatus.DRAFT)

    # ---- 文件（只存相对键，绝不存绝对路径/URL）----
    object_key = models.CharField(
        "存储键", max_length=255, default="",
        help_text="如 models/equipment/stacker_a/v3/9f2c1d3a77b1.glb；文件名即内容指纹")
    file_sha256 = models.CharField("文件指纹", max_length=64, default="", db_index=True,
                                   help_text="三用途：同资产内去重 / 文件换没换的唯一判据 / 发布反查")
    file_size_bytes = models.BigIntegerField("文件大小(字节)", default=0)

    # ---- 几何指标（预算与优化方向的唯一分母）----
    triangle_count = models.IntegerField("三角形数", default=0, db_index=True,
                                         help_text="轻量化效果与场景预算的唯一分母")
    vertex_count = models.IntegerField("顶点数", default=0,
                                       help_text="WebGL 里顶点比面数更早撞墙")
    mesh_count = models.IntegerField("mesh 数", default=0, help_text="draw call 判据")
    material_count = models.IntegerField("材质数", default=0)
    texture_bytes = models.BigIntegerField("贴图大小(字节)", default=0,
                                           help_text="贴图常占 GLB 体积 90%；只报总大小会让优化方向错")
    bbox_x = models.IntegerField("包围盒X(mm)", default=0)
    bbox_y = models.IntegerField("包围盒Y(mm)", default=0)
    bbox_z = models.IntegerField("包围盒Z(mm)", default=0)

    lod_level = models.CharField("满足精度级", max_length=4,
                                 choices=PrecisionLevel.choices,
                                 null=True, blank=True, db_index=True,
                                 help_text="该版本**满足**的精度级（不是被压到第几级）")
    transcode_skipped_reason = models.CharField(
        "跳过转码原因", max_length=128, blank=True,
        help_text="直通必须留原因，否则半年后没人知道这版为什么没有轻量化任务")
    note = models.TextField("变更说明", blank=True)

    published_at = models.DateTimeField("发布时间", null=True, blank=True, db_index=True,
                                        help_text="派生『当前版本』的唯一依据")
    published_by = models.ForeignKey(
        "auth.User", verbose_name="发布人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")
    deprecated_at = models.DateTimeField("弃用时间", null=True, blank=True)
    deprecated_by = models.ForeignKey(
        "auth.User", verbose_name="弃用人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "资产版本"
        verbose_name_plural = "资产版本"
        db_table = "twin_asset_version"
        ordering = ["asset_id", "id"]
        constraints = [
            models.UniqueConstraint(fields=["asset", "version_no"],
                                    name="uniq_version_no_per_asset"),
            # 同一资产下，同一份文件只允许一个"活"版本。
            # 为什么不是全表唯一：不同资产可以复用同一个 glb（规格 AS-02 异常②）。
            # 为什么要唯一：重复上传会产生两个"看起来一样但 id 不同"的版本，
            #   绑定与发布快照会各挂一半 —— 而界面上完全正常。
            models.UniqueConstraint(
                fields=["asset", "file_sha256"],
                condition=~models.Q(status="deprecated"),
                name="uniq_live_sha_per_asset"),
        ]
        indexes = [models.Index(fields=["status", "created_at"])]

    def __str__(self):
        return f"{self.asset.code} {self.version_no}"


# ==================== 族 A · 表 3/9：组件节点 ====================
class TwinAssetComponent(models.Model):
    """组件节点 —— 业务绑定要绑到"那个门"，不是"整个模型"。

    `comp_id` 是**跨版本稳定**的锚点：模型每改一版，node 顺序/名字都会变，
    所以外部系统只准引用 `comp_id`（不准引用 `id` / `path`）。

    ⚠ 刻意**没有** `updated_at`（DDL §3 明确要求，别"补齐"）：
      组件行只会被改 `semantic_type` / `is_bindable`，变更留痕的价值在
      "谁改的绑定"那一侧，不在这张表上。加一个 `updated_at` 会让人以为
      "改了时间 = 组件变了"，而实际组件几何根本没动。
    """

    asset_version = models.ForeignKey(TwinAssetVersion, verbose_name="资产版本",
                                      on_delete=models.CASCADE, related_name="components")
    comp_id = models.CharField("组件ID", max_length=20, db_index=True,
                               help_text="c_ + uuid4().hex[:12]；外部系统只准引用它")
    path = models.CharField("节点路径", max_length=512, db_index=True,
                            help_text="人读路径 Body/Door_01/Hinge_L，排障靠它")
    path_hash = models.CharField("路径哈希", max_length=16,
                                 help_text="sha1(path)[:16]；唯一约束建在它上面（512 列做唯一索引太胖）")
    parent = models.ForeignKey("self", verbose_name="父组件",
                               on_delete=models.CASCADE, null=True, blank=True,
                               related_name="children",
                               help_text="没有它就没法『绑到整个门』而不是合页")
    name = models.CharField("节点名", max_length=128)
    # 用 to_field="code" 让外键指向**机读码**而不是 pk：字典重建/导出导入时
    # 语义引用不会因为 pk 变化而断（pk 是环境相关的，code 是业务相关的）。
    #
    # ⚠ 与 DDL §3 的一处**实现差异**（照抄会踩）：
    #   DDL 写"用 to_field='code' 让 default='other' 能直接写字符串"。前半句对，
    #   后半句只对 **`default`** 成立 —— Django 在 `Model.__init__` 里给默认值走的是
    #   `semantic_type_id`（attname），所以 `default="other"` 正常工作；
    #   但**显式赋值** `TwinAssetComponent(semantic_type="panel")` 会被
    #   `ForwardManyToOneDescriptor.__set__` 直接拒绝
    #   （`must be a "TwinSemanticType" instance`）。代码里要按码赋值请写
    #   `semantic_type_id="panel"`，或在测试/导入里传字典实例。
    semantic_type = models.ForeignKey(
        TwinSemanticType, verbose_name="语义类型",
        to_field="code", db_column="semantic_type",
        on_delete=models.PROTECT, default="other", related_name="components",
        help_text="PROTECT：删字典项会让几百个组件的语义变成空，而渲染层当 other 处理 → 静默丢失")
    is_bindable = models.BooleanField(
        "可绑定", default=True, db_index=True,
        help_text="⚠ 列默认 True，但**创建必须走 apply_semantic_default()**，"
                  "否则字典里的 False（护罩/结构件）会被抹平成可点")
    is_orphan = models.BooleanField(
        "上一版已没有", default=False,
        help_text="上一版有、这一版没有。不删行 —— 让旧绑定还有落点")
    node_index = models.IntegerField("原文件节点序号", null=True, blank=True)
    mesh_index = models.IntegerField("mesh 序号", null=True, blank=True)
    bb_min_x = models.IntegerField("包围盒最小X(mm)", default=0)
    bb_min_y = models.IntegerField("包围盒最小Y(mm)", default=0)
    bb_min_z = models.IntegerField("包围盒最小Z(mm)", default=0)
    bb_max_x = models.IntegerField("包围盒最大X(mm)", default=0)
    bb_max_y = models.IntegerField("包围盒最大Y(mm)", default=0)
    bb_max_z = models.IntegerField("包围盒最大Z(mm)", default=0)
    identity_match = models.CharField("身份匹配方式", max_length=8,
                                      choices=IdentityMatch.choices,
                                      default=IdentityMatch.NEW, db_index=True,
                                      help_text="seq 是弱匹配 → 该组件绑定置 stale，发布自检报警")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "资产组件"
        verbose_name_plural = "资产组件"
        db_table = "twin_asset_component"
        ordering = ["asset_version_id", "id"]
        constraints = [
            models.UniqueConstraint(fields=["asset_version", "comp_id"],
                                    name="uniq_comp_id_per_version"),
            models.UniqueConstraint(fields=["asset_version", "path_hash"],
                                    name="uniq_path_per_version"),
        ]

    def __str__(self):
        return f"{self.path} ({self.comp_id})"

    def save(self, *args, **kwargs):
        """保存前收口默认值（`apply_semantic_default`）与货架强制不可绑。

        为什么在 `save()` 里而不是只在视图里：
            组件有**四条创建路径**（单条新建 / 批量导入 / CLI 补导 / 将来的 v2），
            只在其中一条收口，其余三条就会用列默认值 `True` 把字典里的 `False`
            抹平 —— 表现是"结构件也能点"，没有任何人会发现少了什么。
        """
        from twin.services import apply_semantic_default, enforce_slot_container_unbindable

        # 顺序不能反：先从字典取初值（创建时生效），再用"货架强制不可绑"否决。
        apply_semantic_default(self)
        enforce_slot_container_unbindable(self)
        super().save(*args, **kwargs)


# ==================== 族 A · 表 4/9：轻量化任务 ====================
class TwinLightweightJob(TimestampMixin):
    """轻量化任务（转码/减面/格口参数化）。

    ⚠ `timeout_sec` 是**本表唯一的死锁面**：一个僵死的 `running`
      （进程被 kill / 机器重启 / 断网）会借 `uniq_open_job_per_version_mode`
      把该 `(version, mode)` 永久锁住 —— 不能提交新任务、也不会自动转 failed，
      界面只显示"有一个进行中的任务"而它永远不结束。
      配套巡检命令见 `twin_reap_stuck_jobs`（P0-b，DDL §14.1）。
    """

    asset_version = models.ForeignKey(
        TwinAssetVersion, verbose_name="资产版本",
        on_delete=models.PROTECT, related_name="jobs",
        help_text="PROTECT：『这版试过 3 次减面』是重要证据，不许因为删版本而蒸发")
    mode = models.CharField("模式", max_length=12,
                            choices=LightweightMode.choices,
                            default=LightweightMode.MODEL)
    status = models.CharField("状态", max_length=12,
                              choices=JobStatus.choices,
                              default=JobStatus.QUEUED)
    triggered_by = models.CharField(
        "发起方式", max_length=12, choices=TriggeredBy.choices,
        default=TriggeredBy.MANUAL, db_index=True,
        help_text="⚠ 全是 manual ⇒ 『客户自助 ≤5 分钟』必然不达标，一条 GROUP BY 就能看出来")
    attempt_count = models.PositiveSmallIntegerField(
        "第几次尝试", default=1, help_text=">3 时 failed → queued 拒绝（409 retry_limit）")
    params = models.JSONField(
        "实际生效参数", default=dict, blank=True,
        help_text="⚠ 回写**实际生效值**而不是入队时的期望值；"
                  "没有它，同一版本两次跑出 2.8 万面 vs 1.2 万面无法解释")
    queued_at = models.DateTimeField(
        "进入排队时间", default=timezone.now, db_index=True,
        help_text="每次进入 queued 都刷新（含重试）—— 否则重试等待被算进排队时长，P95 虚高")
    timeout_sec = models.PositiveSmallIntegerField("单次超时(秒)", default=600)
    in_triangles = models.IntegerField("输入面数", default=0,
                                       help_text="发起时从版本抄一份，运行期不许读版本（版本可能已被改）")
    out_triangles = models.IntegerField("输出面数", default=0)
    output_object_key = models.CharField(
        "产物键", max_length=255, default="",
        help_text="空 ⇒ 不许写 succeeded（『成功但没文件』是失败）")
    claimed_by = models.CharField("领取人", max_length=64, blank=True,
                                  help_text="queued → running 前必填")
    started_at = models.DateTimeField("开始时间", null=True, blank=True)
    finished_at = models.DateTimeField("结束时间", null=True, blank=True)
    error_code = models.CharField("错误码", max_length=32, blank=True,
                                  help_text="机读：parse_failed / oom / timeout")
    error_message = models.CharField(
        "错误摘要", max_length=512, blank=True,
        help_text="⚠ 不许只写『失败』—— 前端只能显示一句话时，这一句必须有用")
    cancel_reason = models.CharField("取消原因", max_length=256, blank=True)
    requested_by = models.ForeignKey(
        "auth.User", verbose_name="发起人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "轻量化任务"
        verbose_name_plural = "轻量化任务"
        db_table = "twin_lightweight_job"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["asset_version", "-created_at"]),
        ]
        constraints = [
            # 同一版本同 mode 只允许一个"未终结"任务。
            # 为什么连两个 queued 也要挡：它们会跑到同一个 output_object_key，
            # 后完成的覆盖先完成的，而"哪个是最终产物"无人能判 —— 且不报错。
            models.UniqueConstraint(
                fields=["asset_version", "mode"],
                condition=models.Q(status__in=["queued", "running"]),
                name="uniq_open_job_per_version_mode"),
        ]

    def __str__(self):
        return f"job#{self.pk} {self.mode}/{self.status}"


# ==================== 族 C · 表 6/9：场景 ====================
class TwinScene(TimestampMixin, OperatorMixin):
    """场景 —— 发布快照必须挂在一个"可命名的容器"上（SCN-<code>-R0001）。

    `precision_level` 是**成本闸门**：它决定三角形预算与最小观看距离，
    所以必须能单独设定与审计，不能藏在某个 JSON 里。
    """

    code = models.CharField("场景编码", max_length=64, unique=True)
    name = models.CharField("场景名称", max_length=128)
    precision_level = models.CharField("精度级", max_length=4,
                                       choices=PrecisionLevel.choices,
                                       default=PrecisionLevel.L3, db_index=True,
                                       help_text="预算表见 twin/constants.py::PRECISION_LEVELS")
    building = models.ForeignKey(
        "mdm.Building", verbose_name="楼栋", on_delete=models.PROTECT,
        null=True, blank=True, related_name="twin_scenes",
        help_text="PROTECT：场景是交付物，不能被顺手删楼栋带走")
    floor_level = models.ForeignKey(
        "mdm.FloorLevel", verbose_name="楼层", on_delete=models.PROTECT,
        null=True, blank=True, related_name="twin_scenes",
        help_text="L3 及以下必填 —— 服务层校验，不做 DB CHECK（依赖 precision_level，DB 写出来又长又难读）")
    is_active = models.BooleanField("启用", default=True, db_index=True,
                                    help_text="停用不删：历史发布还要能查")
    latest_release_id = models.BigIntegerField(
        "最新发布ID", null=True, blank=True,
        help_text="⚠ 只存 id 不建外键：否则 Scene ↔ Release 成环（迁移依赖会互相依赖）")
    remark = models.CharField("备注", max_length=256, blank=True)

    class Meta:
        verbose_name = "孪生场景"
        verbose_name_plural = "孪生场景"
        db_table = "twin_scene"
        ordering = ["code"]
        constraints = [
            # 同一楼栋同一层只允许一个 active 场景。
            # 为什么放 DB：两个"8#1F"同时存在时，图上两套节点互相打架而没有任何报错。
            models.UniqueConstraint(
                fields=["building", "floor_level"],
                condition=models.Q(is_active=True, building__isnull=False,
                                   floor_level__isnull=False),
                name="uniq_active_scene_per_floor"),
        ]

    def __str__(self):
        return f"{self.code} {self.name}"


# ==================== 族 C · 表 7/9：发布快照 ====================
class TwinSceneRelease(TimestampMixin):
    """发布快照 —— 发布 = 冻结。客户看过的那一版必须能原样重放。

    即使之后节点被改、绑定被停、版本被弃用，这份 `snapshot` 仍然是当时的样子。
    **撤销是状态（`revoked`），不是删除** —— 否则客户截图里的"第 3 版"就查不到了。
    """

    scene = models.ForeignKey(TwinScene, verbose_name="场景",
                              on_delete=models.PROTECT, related_name="releases")
    release_no = models.CharField("发布单号", max_length=32, unique=True,
                                  help_text="SCN-{scene.code}-R{n:04d}")
    status = models.CharField("状态", max_length=12,
                              choices=ReleaseStatus.choices,
                              default=ReleaseStatus.PUBLISHED)
    snapshot = models.JSONField("节点树快照", default=dict, blank=True,
                                help_text="变换/类型/版本id/区id/绑定摘要/格口摘要")
    triangle_total = models.IntegerField("面数总计", default=0,
                                         help_text="事后追『这版为什么卡』")
    node_count = models.IntegerField("节点数", default=0)
    binding_count = models.IntegerField("绑定数", default=0)
    checksum = models.CharField("快照指纹", max_length=64, db_index=True,
                                help_text="① 内容不变拒绝重复发布（409 nothing_changed）② 前端校验拿到的是这份")
    published_at = models.DateTimeField("发布时间", default=timezone.now, db_index=True)
    published_by = models.ForeignKey(
        "auth.User", verbose_name="发布人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")
    revoked_at = models.DateTimeField("撤销时间", null=True, blank=True)
    revoked_by = models.ForeignKey(
        "auth.User", verbose_name="撤销人", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+")
    revoke_reason = models.CharField("撤销原因", max_length=256, blank=True,
                                     help_text="撤销时强制必填（服务层）—— 半年后有人会问『为什么撤』")

    class Meta:
        verbose_name = "场景发布"
        verbose_name_plural = "场景发布"
        db_table = "twin_scene_release"
        ordering = ["-published_at", "-id"]
        indexes = [models.Index(fields=["scene", "status"])]

    def __str__(self):
        return self.release_no


# ==================== 族 C · 表 8/9：发布↔版本 关联 ====================
class TwinSceneReleaseVersion(models.Model):
    """发布锁定的版本。

    为什么单独一张表而不是 `snapshot` 里放一个 `asset_version_ids` 数组（DDL 差异 D3）
    ----------------------------------------------------------------------------
    删除守卫要算"这个版本被几个**未撤销**的发布引用"。对 JSON 数组做 `__contains`
    在 SQLite 上行为不一致 —— **本地绿、现场红**，这类代价最贵。
    关联表是一条能命中索引的 join。
    """

    release = models.ForeignKey(TwinSceneRelease, verbose_name="发布",
                                on_delete=models.CASCADE, related_name="version_links")
    asset_version = models.ForeignKey(
        TwinAssetVersion, verbose_name="锁定版本",
        on_delete=models.PROTECT, related_name="release_links",
        help_text="PROTECT 是删除守卫的第一道（第二道是服务层的 status=published 判定）")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        verbose_name = "发布锁定版本"
        verbose_name_plural = "发布锁定版本"
        db_table = "twin_scene_release_version"
        constraints = [
            models.UniqueConstraint(fields=["release", "asset_version"],
                                    name="uniq_release_version"),
        ]

    def __str__(self):
        return f"{self.release.release_no} → v{self.asset_version_id}"


# ==================== 族 B · 表 5/9：场景节点（设备孪生身份） ====================
class TwinAssetNode(TimestampMixin):
    """场景节点 —— 全模块唯一的"空间对象"表。

    它回答四个问题：
        ① 这是哪一类节点（区域轮廓 / 纯模型 / 机台 / 仓储设备 / 立库格口）；
        ② 摆在场景的哪（`translate_*` / `rotate_z` / `scale_*`）；
        ③ 它是哪台设备（`machine` / `wcs_equipment` 双外键，二选一）；
        ④ 它的状态从哪读（`binding_kind` + `state_field` / `dp_*`）。

    ⚠ 裁决覆盖①（team-lead 2026-10-22）：`scene` **可空**。
      理由：P0-a 没有任何场景数据（`TwinScene` 空表）。若必填，300 台设备
      一行都建不出来 —— 等于把 P0-a 的目标改成"先做场景"。
      代价：一台设备只能进一个场景（部分唯一约束会拒绝第二条）。
      到期条件：出现"同一台设备在**两个场景**里摆**不同位置**"的需求时，
      加 `TwinSceneNode` 摆位表（只加摆位，不加身份）。

    ⚠ 裁决覆盖④：`model` 型节点的 `asset_version` **允许为空**（P0-a 无模型）。
      能不能画由 `renderable` 属性派生（`asset_version_id is not None`），
      **绝不落列** —— 落列的话文件被删/版本被换时它不会跟着变，而界面看起来正常。

    为什么 `pos_*` 与 `translate_*` 两套坐标并存（DDL §5.3）
    ------------------------------------------------------
    `pos_*` 是设备**在所属区域内**的业务位置（L2 平面图用）；
    `translate_*` 是节点**在父节点坐标系**的渲染变换（L3 装配用）。
    两者用途不同、不许互相替代；一致性由一条规则保证：
    `is_manual=False` 的节点，其 `translate_*` 必须等于从 `pos_*` 派生的结果
    （派生函数只有一份，见 `twin/geometry.py`；不一致 ⇒ 自检 error `transform_drift`）。
    """

    # ---------- 身份 ----------
    code = models.CharField("节点编码", max_length=64, unique=True,
                            help_text="由生成器写，人不填。设备型 = 设备编码；区域型 = zone:<区编码>")
    # ---------- 归属 ----------
    scene = models.ForeignKey(
        TwinScene, verbose_name="所属场景", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="nodes",
        help_text="⚠ 可空（裁决①）：P0-a 无场景数据。删场景 → 节点回到『只注册未入场景』")
    space_zone = models.ForeignKey(
        "mdm.SpaceZone", verbose_name="所属区域", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="twin_nodes",
        help_text="SET_NULL：与 mdm.Machine.space_zone 同口径。"
                  "若用 PROTECT，删区域会出现『机台被置空、孪生节点被拒绝』两套结果")
    # ---------- 结构 ----------
    node_type = models.CharField("节点类型", max_length=16,
                                 choices=NodeType.choices,
                                 default=NodeType.MACHINE, db_index=True)
    parent = models.ForeignKey("self", verbose_name="父节点",
                               on_delete=models.CASCADE, null=True, blank=True,
                               related_name="children",
                               help_text="组嵌套。CASCADE：删组连子节点一起删（前端二次确认）")
    asset_version = models.ForeignKey(
        TwinAssetVersion, verbose_name="资产版本", on_delete=models.PROTECT,
        null=True, blank=True, related_name="nodes",
        help_text="PROTECT：被场景引用的版本不许删。SET_NULL 会让删版本静默把节点变成空框")
    # ---------- 业务身份（合并自 BizBinding）----------
    machine = models.ForeignKey(
        "mdm.Machine", verbose_name="机台", on_delete=models.CASCADE,
        null=True, blank=True, related_name="twin_nodes",
        help_text="CASCADE：孪生身份是设备主数据的从属物。设备删了留着就是幽灵节点")
    wcs_equipment = models.ForeignKey(
        "wcs.WcsEquipment", verbose_name="WCS 设备", on_delete=models.CASCADE,
        null=True, blank=True, related_name="twin_nodes")
    binding_kind = models.CharField(
        "绑定种类", max_length=8, choices=BindingKind.choices,
        null=True, blank=True,
        help_text="空 = 未绑定（P0-a 全部是这种）。static 不许配状态源；dynamic 必须配一个")
    biz_type = models.CharField(
        "预留业务类型", max_length=16, blank=True, default="",
        help_text="列先留：work_order / location / sensor。P0 不用 —— "
                  "给 location 建外键等于承认『格口是孪生对象』，27k 行会开始往这张表里爬")
    biz_code = models.CharField("预留业务编码", max_length=64, blank=True, default="",
                                help_text="存编码而非 pk：跨表 pk 会随重建漂移")
    # ---------- 状态读取配置 ----------
    data_direction = models.CharField("数据方向", max_length=8,
                                      choices=DataDirection.choices,
                                      default=DataDirection.READ)
    state_field = models.CharField("状态字段名", max_length=64, blank=True, default="",
                                   help_text="只存字段名（如 Machine.status），不存值")
    dp_device_code = models.CharField("数据点设备", max_length=64, blank=True, default="")
    dp_identifier = models.CharField("数据点标识", max_length=64, blank=True, default="")
    refresh_mode = models.CharField("刷新方式", max_length=12,
                                    choices=RefreshMode.choices,
                                    default=RefreshMode.NONE,
                                    help_text="P0 只允许 none/polling（event 要推送通道，没有）")
    refresh_sec = models.PositiveSmallIntegerField(
        "刷新间隔(秒)", default=30,
        help_text="必须有下限：5 秒以内 7×24 挂墙屏会把后端打满")
    # ---------- 渲染变换 ----------
    translate_x = models.IntegerField("平移X(mm)", default=0)
    translate_y = models.IntegerField("平移Y(mm)", default=0)
    translate_z = models.IntegerField("平移Z(mm)", default=0)
    rotate_z = models.DecimalField("绕Z旋转(度)", max_digits=6, decimal_places=2, default=0,
                                   help_text="只做 Z：楼栋/机台都在水平面上，Building.rotation 也只有 Z")
    scale_x = models.DecimalField("缩放X", max_digits=6, decimal_places=4, default=1)
    scale_y = models.DecimalField("缩放Y", max_digits=6, decimal_places=4, default=1)
    scale_z = models.DecimalField("缩放Z", max_digits=6, decimal_places=4, default=1)
    sort_order = models.IntegerField("同层绘制顺序", default=0,
                                     help_text="透明件要靠它")
    is_visible = models.BooleanField("显示", default=True,
                                     help_text="不删只隐：删了自检会报『少了 3 个区』，而实际只是不想画")
    is_manual = models.BooleanField("人工改过", default=False,
                                    help_text="generate 重新生成时靠它决定『不覆盖哪些』")
    # ---------- 业务位置（只在 wcs 侧允许非空，见 DDL §5.3）----------
    pos_x = models.IntegerField("区内X(mm)", null=True, blank=True)
    pos_y = models.IntegerField("区内Y(mm)", null=True, blank=True)
    pos_w = models.IntegerField("占地宽(mm)", null=True, blank=True)
    pos_h = models.IntegerField("占地深(mm)", null=True, blank=True)
    pos_rot = models.IntegerField("朝向(度)", default=0,
                                  choices=[(0, "0°"), (90, "90°"),
                                           (180, "180°"), (270, "270°")])
    pos_z = models.IntegerField("离地高(mm)", default=0)
    pos_src = models.CharField("坐标来源", max_length=12,
                               choices=PosSource.storable(), default=PosSource.NONE,
                               help_text="复用 mdm 的枚举，不复制")
    geom_type = models.CharField("几何形态", max_length=8,
                                 choices=GeomType.choices, default=GeomType.BOX)
    # ---------- 活属性 ----------
    is_controllable = models.BooleanField(
        "可接受指令", default=False,
        help_text="默认 False（安全侧）；L3 反向通道只对 True 开放")
    meta = models.JSONField(
        "静态说明", default=dict, blank=True,
        help_text="只放静态说明（如 {'note':'四向库末端'}）。"
                  "禁止放状态/占用率/时间 —— 会污染 ETag，症状是接口变慢而没人能归因")

    class Meta:
        verbose_name = "孪生场景节点"
        verbose_name_plural = "孪生场景节点"
        db_table = "twin_asset_node"
        ordering = ["scene_id", "parent_id", "sort_order", "id"]
        constraints = [
            # ① 全表：谁都不能两头都填（裁决③ 约束一，逐字照裁决写）
            models.CheckConstraint(
                condition=~(models.Q(machine__isnull=False)
                            & models.Q(wcs_equipment__isnull=False)),
                name="twin_node_biz_xor_at_most_one",
                violation_error_message="一个节点不能同时绑定机台与 WCS 设备"),
            # ② 按类型：该有的必须有、不该有的必须没有（裁决③ 约束二）
            #    ⚠ 这条才是"恰好一个"的那一半。只写 ① 会放过
            #      "machine 型节点没有 machine" —— 而那正是最容易漏的一条。
            #
            #    ⚠ 与裁决书写的 snippet 有一处差异，**必须说清**：
            #      裁决书里的第三支是 `~Q(node_type__in=["machine","equipment"])`，
            #      它对 group/model **恒真** ⇒ "group 填了 machine"照样通过，
            #      而验收用例③要求的正是"group 填了 machine → 拒"。
            #      也就是说 snippet 与它自己的 5 条反例不自洽（用用例③一测就露）。
            #      这里按**验收用例**实现：每个类型各占一支，互不放行。
            #
            #    为什么不顺手要求"group 必须带 space_zone"（DDL §5 原版）：
            #      space_zone 的 on_delete 是 SET_NULL —— 允许"删区域时把节点置空"。
            #      若 CHECK 要求 group 非空，SQLite 在删区域那条 SET NULL 的 UPDATE 上
            #      就会校验失败 ⇒ **删区域被孪生表挡住**，与 F2 的裁决直接冲突。
            #      所以"必须带区"放在 `clean()`（写入路径），不进 DB 约束。
            models.CheckConstraint(
                condition=(
                    # machine：必须有 machine，且不许同时有 wcs 设备
                    (models.Q(node_type="machine")
                     & models.Q(machine__isnull=False)
                     & models.Q(wcs_equipment__isnull=True))
                    # equipment：必须有 wcs 设备，且不许同时有 machine
                    | (models.Q(node_type="equipment")
                       & models.Q(wcs_equipment__isnull=False)
                       & models.Q(machine__isnull=True))
                    # group / asrs_slots：区域轮廓与格口**都没有设备身份、也不挂版本**
                    # （格口靠参数生成，不换 mesh —— 这是"格口不换 mesh"红线的落点）
                    | (models.Q(node_type="group")
                       & models.Q(machine__isnull=True)
                       & models.Q(wcs_equipment__isnull=True)
                       & models.Q(asset_version__isnull=True))
                    | (models.Q(node_type="asrs_slots")
                       & models.Q(machine__isnull=True)
                       & models.Q(wcs_equipment__isnull=True)
                       & models.Q(asset_version__isnull=True))
                    # model：纯模型节点，没有设备身份；asset_version **允许为空**（裁决④）
                    | (models.Q(node_type="model")
                       & models.Q(machine__isnull=True)
                       & models.Q(wcs_equipment__isnull=True))
                ),
                name="twin_node_biz_required_by_type",
                violation_error_message="节点类型与该有的业务身份不匹配（见节点类型的『必须有/必须没有』）",
            ),
            # ③ 一台设备只能有一个孪生身份（部分唯一：NULL 行不参与）。
            #    为什么放 DB：300 行由命令反复重建，应用层的"先查再插"挡不住并发。
            models.UniqueConstraint(
                fields=["machine"], condition=models.Q(machine__isnull=False),
                name="uniq_twin_node_machine"),
            models.UniqueConstraint(
                fields=["wcs_equipment"], condition=models.Q(wcs_equipment__isnull=False),
                name="uniq_twin_node_wcs"),
            # ④ Machine 侧不许存业务坐标：坐标归 mdm.Machine（DDL §5.3）。
            #    为什么这条能进 DB 而"group 必带区"不能：machine 的 FK 是 CASCADE，
            #    设备一删节点就跟着走，永远不会出现"被置空后违反约束"的行。
            models.CheckConstraint(
                condition=~(models.Q(machine__isnull=False)
                            & models.Q(pos_x__isnull=False)),
                name="ck_twin_node_no_pos_for_machine",
                violation_error_message="机台节点的坐标在 mdm.Machine 上，孪生侧不许另存一份"),
            # ⑤ 静态绑定不许配状态源；动态绑定必须配一个（规格 §6.2 约束 3）
            models.CheckConstraint(
                condition=(
                    models.Q(binding_kind__isnull=True)
                    | (models.Q(binding_kind="static", state_field="", dp_identifier="")
                       & models.Q(data_direction="read"))
                    | (models.Q(binding_kind="dynamic")
                       & (~models.Q(state_field="") | ~models.Q(dp_identifier="")))
                ),
                name="ck_twin_node_binding_state_source",
                violation_error_message="静态绑定不许配状态源；动态绑定必须配一个",
            ),
        ]
        indexes = [
            models.Index(fields=["space_zone", "node_type"]),
            models.Index(fields=["scene", "parent", "sort_order"]),
        ]

    def __str__(self):
        return f"{self.code}（{self.get_node_type_display()}）"

    # ---------- 派生属性（不落列）----------
    @property
    def renderable(self):
        """这个节点现在能不能画出来。**派生，不落列。**

        为什么不能存成一列：文件被删、版本被换、"可渲染"这一列不会自动跟着变，
        而界面上看起来完全正常 —— 这是最典型的一份假数据。
        """
        return self.asset_version_id is not None

    @property
    def needs_model(self):
        """这个节点是不是"该有模型但还没有"。只对设备型节点有意义。

        `group`/`asrs_slots`/`model` 一律返回 False：它们本来就不该有
        "设备模型"这回事，混进分母会让覆盖率永远显示"缺 30 个"。
        """
        return self.node_type in ("machine", "equipment") and not self.renderable

    def clean(self):
        """按类型校验"该有的必须有、不该有的必须没有"里**DB 写不出来**的那几条。

        为什么这几条不进数据库约束（写在这里，免得下一个人以为是漏了）
        ------------------------------------------------------------
        | 规则 | 为什么不进 DB |
        |---|---|
        | `group`/`asrs_slots` 必须带 `space_zone` | 该 FK 是 `SET_NULL`：删一个区是运维正常动作，删完之后这些行会变成**"永远不能被 UPDATE"的行**（SQLite 在 UPDATE 时校验 CHECK），于是"改个显示顺序"都会失败 |
        | `group`/`asrs_slots` 不许带 `asset_version` | 同上（反正有 clean + 下面那条），且这条与"格口不换 mesh"的红线绑在一起，改红线时要一起改 |
        | `model` 型不许带设备身份 | 已由 `twin_node_biz_xor_at_most_one` 覆盖一半（两个都填被拒），"model 带一个设备"由本方法兜 |

        ⚠ `model` 型的 `asset_version` **允许为空**（裁决④）—— 不要"为了数据完整"加非空校验，
          那会让 P0-a 的场景节点全部非法。
        """
        from django.core.exceptions import ValidationError

        super().clean()
        problems = []
        if self.node_type in ("group", "asrs_slots"):
            if self.space_zone_id is None:
                problems.append("区域轮廓 / 参数化格口节点必须归属到一个区域")
            if self.asset_version_id is not None:
                problems.append("区域轮廓 / 参数化格口节点不许挂资产版本（格口靠参数生成，不换 mesh）")
        if self.node_type == "model" and (self.machine_id or self.wcs_equipment_id):
            problems.append("纯模型节点不许带设备身份（要绑设备请用 machine / equipment 型）")
        if problems:
            raise ValidationError({"node_type": problems})


class TwinScreenScene(TimestampMixin, OperatorMixin):
    """An explicitly selected published model for a screen, independent of device bindings."""
    target = models.CharField(max_length=32, unique=True, default='warehouse')
    version = models.ForeignKey(TwinAssetVersion, on_delete=models.PROTECT, related_name='screen_scenes')
    root_component = models.ForeignKey(TwinAssetComponent, on_delete=models.SET_NULL, null=True, blank=True, related_name='screen_entries')

    class Meta:
        verbose_name = verbose_name_plural = '大屏模型场景'


class TwinScreenPublish(TimestampMixin, OperatorMixin):
    """大屏发布流水（**append-only 追加写，永不修改/删除**）。

    它回答的问题只有一个：**这块屏，历史上在什么时候、被谁、发过哪一版。**
    与之相对，`TwinScreenScene` 是**覆盖式指针**（一行一个 target，发新版盖掉旧值），
    它回答"现在用的是哪一版"。两个问题两张表 —— 不要合并。

    为什么新建表而不是复用 `TwinSceneRelease`
    ------------------------------------------
    后者挂在 `TwinScene`（节点树）上，字段是"节点树快照"（`node_count` /
    `triangle_total` / `snapshot`），与"资产版本"不是同一种东西；
    而且它**没有任何生产者**（全表 0 条，只有测试里 create 过）。
    硬套会逼着以后每个读它的人先判断"这条记录属于哪条线" —— 那正是这次要消掉的东西。

    为什么 append-only、为什么不加 `status`
    ---------------------------------------
    发布不是审核流程。撤销另有动作（**重新发一版即可**，流水自然记两条，
    "谁在哪天回滚"从历史里看得出）。一旦加 `status`，就必须回答
    "撤销之后大屏显示什么" —— 那是新需求，不属于这一版。

    为什么 `version` 用 PROTECT
    ---------------------------
    流水是**事实记录**。删掉被引用过的版本会让"上周三发的是哪一版"变成一条
    指向空白的记录。要删版本，先想清楚这条历史怎么办。

    `permissions = [("publish_screen", "发布场景到大屏")]`（team-lead 2026-10-31 裁决）
    ------------------------------------------------------------------------------------
    "能不能发布到大屏"用**权限点**表达，不用 `is_staff` 也不硬判 `is_superuser`：
      · `is_staff` 在这个项目里只等于"能进后台"——销售、访客都能进，
        跟"能不能对外发布交付物"不是一回事；实测 8 个演示账号里 7 个是 staff，
        用它判等于谁都能改大屏（前端实测 zhuguan 一次点击就把指针改了）。
      · 硬判 `is_superuser` 则没法把发布权交给"仓管主管"这种具体岗位，
        每次调整都要改代码发版。
    挂在本表上而不是另开一张表：权限点只是一个 codename，Django 的 `Permission`
    按 `app_label.codename` 落在 `auth_permission`，`Meta.permissions` 会由
    `post_migrate` 自动建行 —— 不需要多一张表，也不需要手写数据迁移。

    幂等 / 并发见 `twin/runtime_views.py::screen_publish`：
    `unique_together(target, seq)` 是**最后一道防线** —— 应用层"先查最大 seq 再 +1"
    在并发下必然有窗口，唯一键才是真正挡住重复编号的东西。
    """

    target = models.CharField(
        "目标大屏", max_length=32, db_index=True,
        help_text="warehouse=仓库大屏 / twin=数字孪生大屏")
    version = models.ForeignKey(
        TwinAssetVersion, verbose_name="发布版本",
        on_delete=models.PROTECT, related_name="screen_publishes",
        help_text="PROTECT：这条流水是事实记录，不许因为删版本而断链")
    seq = models.PositiveIntegerField(
        "序号", help_text="该 target 内递增 1,2,3…；与 target 组成唯一键")
    publish_no = models.CharField(
        "发布单号", max_length=48,
        help_text="f'{target}-R{seq:04d}'，如 twin-R0003。人读的号码，不做唯一约束（seq 已经保证了）")
    note = models.CharField(
        "备注", max_length=128, blank=True,
        help_text="『10-31 上架四向库右侧』；半年后靠它解释『为什么发这一版』")
    checksum = models.CharField(
        "版本指纹", max_length=64, blank=True,
        help_text="sha256(version_no + status + import_confirmed + succeeded job 的 output_object_key)；"
                  "用来判『内容没变就别再记一条』")
    published_at = models.DateTimeField("发布时间", default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "大屏发布流水"
        verbose_name_plural = "大屏发布流水"
        unique_together = [("target", "seq")]
        ordering = ["-id"]
        indexes = [models.Index(fields=["target", "-published_at"])]
        permissions = [("publish_screen", "发布场景到大屏")]

    def __str__(self):
        return self.publish_no


class TwinComponentBinding(TimestampMixin, OperatorMixin):
    component = models.OneToOneField(TwinAssetComponent, on_delete=models.CASCADE, related_name='data_binding')
    device = models.ForeignKey('openplatform.Device', on_delete=models.SET_NULL, null=True, blank=True)
    machine = models.ForeignKey('mdm.Machine', on_delete=models.SET_NULL, null=True, blank=True)
    equipment = models.ForeignKey('wcs.WcsEquipment', on_delete=models.SET_NULL, null=True, blank=True)
    location = models.ForeignKey('wms.Location', on_delete=models.SET_NULL, null=True, blank=True)
    navigation = models.JSONField(default=dict, blank=True)
    detail_version = models.ForeignKey(TwinAssetVersion, on_delete=models.PROTECT, null=True, blank=True, related_name='detail_entries')
    mappings = models.JSONField(default=dict)
    properties = models.JSONField(default=dict)
    behaviors = models.JSONField(default=list)

    class Meta:
        verbose_name = verbose_name_plural = '模型组件数据绑定'
        constraints = [models.CheckConstraint(condition=~(models.Q(machine__isnull=False) & models.Q(location__isnull=False)), name='twin_component_one_business_object')]
        constraints += [models.CheckConstraint(condition=~(models.Q(equipment__isnull=False) & (models.Q(machine__isnull=False)|models.Q(location__isnull=False))),name='twin_component_equipment_exclusive')]


class TwinGenerationJob(models.Model):
    asset = models.ForeignKey(TwinModelAsset, on_delete=models.CASCADE, related_name='generation_jobs')
    provider = models.ForeignKey('openplatform.AiProvider', on_delete=models.SET_NULL, null=True)
    requested_by = models.ForeignKey('auth.User', on_delete=models.SET_NULL, null=True)
    request_id = models.UUIDField()
    prompt = models.TextField()
    mode = models.CharField(max_length=8, default='3d')
    version_no = models.CharField(max_length=16)
    params = models.JSONField(default=dict)
    # Generated specs are data only; no AI-supplied program is executed.
    recipe = models.JSONField(default=dict)
    status = models.CharField(max_length=16, default='queued', db_index=True)
    remote_task_id = models.CharField(max_length=128, blank=True)
    progress = models.PositiveSmallIntegerField(default=0)
    error_message = models.CharField(max_length=256, blank=True)
    poll_errors = models.PositiveSmallIntegerField(default=0)
    version = models.OneToOneField(TwinAssetVersion, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    next_poll_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-id']
        constraints = [models.UniqueConstraint(fields=['requested_by', 'request_id'], name='uniq_twin_generation_request')]
        verbose_name = verbose_name_plural = 'AI 模型生成任务'


class TwinSceneComposition(TimestampMixin, OperatorMixin):
    version = models.OneToOneField(TwinAssetVersion,on_delete=models.CASCADE,related_name='composition')
    revision = models.PositiveIntegerField(default=0)
    published_revision = models.PositiveIntegerField(default=0)
    published_items = models.JSONField(default=list)
    published_at = models.DateTimeField(null=True,blank=True)
    published_by = models.ForeignKey('auth.User',null=True,blank=True,on_delete=models.SET_NULL,related_name='+')


class TwinDevicePlacement(TimestampMixin, OperatorMixin):
    import uuid as _uuid
    id = models.UUIDField(primary_key=True,default=_uuid.uuid4,editable=False)
    composition = models.ForeignKey(TwinSceneComposition,on_delete=models.CASCADE,related_name='placements')
    parent_component = models.ForeignKey(TwinAssetComponent,on_delete=models.PROTECT,null=True,blank=True,related_name='device_instances')
    device = models.ForeignKey('openplatform.Device',on_delete=models.PROTECT,related_name='twin_instances')
    model_version = models.ForeignKey(TwinAssetVersion,on_delete=models.PROTECT,null=True,blank=True,related_name='placed_instances')
    name = models.CharField(max_length=128)
    appearance = models.CharField(max_length=24,default='box')
    transform = models.JSONField(default=dict)
    properties = models.JSONField(default=dict)
    mappings = models.JSONField(default=dict)
    behaviors = models.JSONField(default=list)
    is_deleted = models.BooleanField(default=False)

    class Meta:
        ordering=['created_at','id']


class TwinSceneDraft(TimestampMixin, OperatorMixin):
    asset = models.OneToOneField(TwinModelAsset, on_delete=models.CASCADE, related_name='editor_draft')
    document = models.JSONField(default=dict)
    map_images = models.ManyToManyField('TwinMapImage', blank=True, related_name='drafts')
    is_template = models.BooleanField(default=False, db_index=True)
    revision = models.PositiveIntegerField(default=0)
    compiled_revision = models.PositiveIntegerField(default=0)
    compiled_version = models.ForeignKey(TwinAssetVersion, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')


class TwinSceneDraftReference(models.Model):
    draft = models.ForeignKey(TwinSceneDraft, on_delete=models.CASCADE, related_name='model_references')
    version = models.ForeignKey(TwinAssetVersion, on_delete=models.PROTECT, related_name='editor_references')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['draft', 'version'], name='uniq_editor_model_reference')]


class TwinMapImage(TimestampMixin, OperatorMixin):
    name = models.CharField(max_length=128)
    object_key = models.CharField(max_length=255)
    preview_key = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64, db_index=True)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    size = models.PositiveIntegerField()

    class Meta:
        ordering=['-id']


class TwinPointBinding(TimestampMixin, OperatorMixin):
    """图元（机台）↔ IoT 数据点 的绑定（M3）。

    ## 为什么这次建表（与"少建表"原则不冲突）

    用户拍板：**如果建表更快就建，历史表最后统一清理**。建这张表的理由是
    "一台机台只能绑一个点位"这条约束 —— 用 JSON 存（`document['bindings']`）
    表达不了唯一性，只能靠写入时判，而**并发两个请求各写一条不会互相看见**
    （本项目在 RACI 上踩过同一个坑：服务层"先查再插"挡不住并发）。
    一张表 + 一个唯一约束，把这件事交给数据库。

    它也不制造"垃圾表"：绑定是**配置实体**，有清晰的读写/校验/删除语义，
    不是"临时放一下"的数据。

    ## 为什么 point 是字符串而不是外键

    `openplatform.DataPoint` 是**时序表**（每次采集一行），把绑定外键到具体某一行
    会在下次采集后失效。绑定的应该是"设备 + 属性标识"这个**稳定身份**，
    取值时再按 (device, identifier) 查最新一条。
    """

    machine = models.OneToOneField(
        "mdm.Machine", verbose_name="机台", on_delete=models.CASCADE,
        related_name="point_binding")
    device = models.ForeignKey(
        "openplatform.Device", verbose_name="数据源设备",
        on_delete=models.CASCADE, related_name="twin_bindings")
    point = models.CharField(
        "点位标识", max_length=64,
        help_text="对应 DataPoint.identifier；不是 DataPoint 主键（那是时序行）")
    prop = models.CharField(
        "驱动属性", max_length=16, default="value",
        help_text="value=文本值 / num_value=数值 / status=在线状态")

    class Meta:
        verbose_name = "孪生数据绑定"
        verbose_name_plural = "孪生数据绑定"
        ordering = ["machine_id"]

    def __str__(self):
        return f"{self.machine_id}→{self.device_id}:{self.point}"
