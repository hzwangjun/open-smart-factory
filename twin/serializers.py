"""孪生只读接口的序列化器 —— **白名单，一个字段一个字段列**。

为什么不用 `ModelSerializer`
--------------------------
`ModelSerializer` 的默认行为是"模型有什么就吐什么"，`fields = "__all__"` 更是
把**将来新加的列自动公开**。那意味着某天有人给 `TwinAssetVersion` 加一列
`internal_cost`，接口会**立刻**把它吐给前端，而没有任何一行代码被改过、
没有任何测试会红。

本项目对这件事的态度写在序列化器惯例里：**默认拒绝，要开就显式列**。
所以这里全部是 `serializers.Serializer`（纯出参，无模型绑定）。

为什么要有 `*_label` 这种"重复"字段
--------------------------------
`status="pending_review"` 是机读值，`status_label="待审"` 是机读值的**显示名**。
两者不是两份真值 —— label 由 `choices` 现算（`get_status_display()`），
不存在"库里存了中文、代码里改了枚举"的漂移。
前端拿到 label 就不必自己维护一份"英文码 → 中文"的映射表（那份表一定会过期）。
"""

from rest_framework import serializers


# ==================== 公共小件 ====================
class ZoneBriefSerializer(serializers.Serializer):
    """区域的最小投影（id + code + name）。不给 w/h/ox/oy —— 那些画图时才要。"""

    id = serializers.IntegerField()
    code = serializers.CharField()
    name = serializers.CharField()


# ==================== 资产版本 ====================
class AssetVersionBriefSerializer(serializers.Serializer):
    """版本摘要。`object_key` 非空 = 文件已入库（前端据此判断"有没有文件"）。

    ⚠ 这里**不给 URL**：P0 不做 HTTP 下载（没有鉴权的下载口等于让任何人拖走模型）。
      将来要下载时给的是带权限校验的 `source_url` / `render_url` 两个字段，
      而且必须两个都给 —— 只给一个会把**源文件**当渲染文件加载，首屏直接破。
    """

    id = serializers.IntegerField()
    version_no = serializers.CharField()
    status = serializers.CharField()
    status_label = serializers.CharField(source="get_status_display")
    object_key = serializers.CharField()
    file_sha256 = serializers.CharField()
    file_size_bytes = serializers.IntegerField()
    triangle_count = serializers.IntegerField()
    lod_level = serializers.CharField(allow_null=True)
    published_at = serializers.DateTimeField(allow_null=True)
    created_at = serializers.DateTimeField()


# ==================== 资产（列表 / 详情） ====================
class TwinModelAssetListSerializer(serializers.Serializer):
    """资产列表行。

    `version_count` / `latest_version` / `triangle_count` / `status` 全部
    **派生自版本表**，资产表里没有这几列（DDL §1 明确"刻意不加"）。
    落列 = 两个真相源，不一致时不报错，只是某天有人发现"显示的版本不对"。
    """

    id = serializers.IntegerField()
    code = serializers.CharField()
    name = serializers.CharField()
    asset_type = serializers.CharField()
    asset_type_label = serializers.CharField(source="get_asset_type_display")
    is_active = serializers.BooleanField()
    is_staging = serializers.BooleanField()
    version_count = serializers.SerializerMethodField()
    latest_version = serializers.SerializerMethodField()
    triangle_count = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    status_label = serializers.SerializerMethodField()
    updated_at = serializers.DateTimeField()

    # 说明：下面四个都读 `obj.versions.all()`。**必须**用 prefetch_related 预取，
    # 否则 100 行资产 = 100 次额外查询（N+1），而它在测试里也是绿的
    # （数据少时看不出慢）—— 这类性能问题只能靠"写的时候就知道"。
    def _versions(self, obj):
        return list(obj.versions.all())

    def _latest(self, obj):
        """当前版本 = 已发布版本里 `published_at` 最大者；没有已发布的就取最新一条。

        为什么"已发布优先"：客户在界面上问"现在用的是哪一版"，答案永远该是
        **已经发布的那一版**，而不是某个人刚传上来还没过审的草稿。
        """
        versions = self._versions(obj)
        if not versions:
            return None
        published = [v for v in versions if v.status == "published" and v.published_at]
        pool = published or versions
        return max(pool, key=lambda v: (v.published_at or v.created_at, v.id))

    def get_version_count(self, obj):
        return len(self._versions(obj))

    def get_latest_version(self, obj):
        latest = self._latest(obj)
        return latest.version_no if latest else ""

    def get_triangle_count(self, obj):
        latest = self._latest(obj)
        return latest.triangle_count if latest else 0

    def get_status(self, obj):
        latest = self._latest(obj)
        return latest.status if latest else ""

    def get_status_label(self, obj):
        latest = self._latest(obj)
        return latest.get_status_display() if latest else ""


class TwinModelAssetDetailSerializer(TwinModelAssetListSerializer):
    """资产详情 = 列表行 + 备注 + 区 + 版本列表 + 组件数/引用数。

    继承而不是重写：详情页与列表页对同一批字段的**口径必须一致**，
    继承能保证"列表里显示 3 个版本、详情里也一定是 3 个"。

    `component_count` / `ref_count` 由视图算好后经 `context` 传进来：
        它们是**跨表计数**，放在序列化器里算会让每个字段各查一次库
        （而且是在序列化的循环里，N 行就是 N 次查询）。视图知道"这次只查一行"，
        由它算一次最省。
    """

    remark = serializers.CharField()
    space_zone = ZoneBriefSerializer(allow_null=True)
    versions = AssetVersionBriefSerializer(many=True)
    component_count = serializers.SerializerMethodField()
    ref_count = serializers.SerializerMethodField()

    def get_component_count(self, obj):
        return self.context["component_count"]

    def get_ref_count(self, obj):
        return self.context["ref_count"]
