"""数据字典的序列化器。

分两组：
1. 维护用（DictTypeSerializer / DictItemSerializer）—— 后台与 API 的增删改查；
2. 前端取数用（DictItemOut）—— 只暴露下拉框真正需要的 4 个字段。

为什么维护用和前端取数用要分开
----------------------------
维护接口要回显 remark / is_active / sort_no 等全部字段，
前端只要 code / label / value / sort_no。
共用一个序列化器的话，前端就会收到一堆用不上的字段，
而且一旦以后加了内部备注字段，接口就自动泄露出去 ——
出参应该由"给谁看"决定，而不是由"库里有什么"决定。
"""

from rest_framework import serializers

from .models import DictItem, DictType


class DictItemOut(serializers.Serializer):
    """下拉框用的精简结构（字段名与前端约定，不能随意改名）"""

    code = serializers.CharField()
    label = serializers.CharField()
    value = serializers.CharField()
    sort_no = serializers.IntegerField()


class DictTypeSerializer(serializers.ModelSerializer):
    """字典类型维护。带 item_count，前端/后台好知道哪个类型是空的。"""

    item_count = serializers.SerializerMethodField()

    class Meta:
        model = DictType
        fields = ["id", "code", "name", "remark", "is_system", "item_count"]

    def get_item_count(self, obj):
        # 用 .count 而不是 len(obj.items)：前者一条 SQL，后者会把全部项拉进内存
        return obj.items.count()


class DictItemSerializer(serializers.ModelSerializer):
    dict_type_code = serializers.CharField(source="dict_type.code", read_only=True)

    class Meta:
        model = DictItem
        fields = ["id", "dict_type", "dict_type_code", "code", "label", "value",
                  "sort_no", "is_active", "remark"]

    def validate(self, attrs):
        """同一字典下不允许重复项编码（与 unique_together 对齐）。

        为什么除了数据库约束还要在这里校验：
        unique_together 违例会抛 IntegrityError → 500，前端只能看到"服务器错误"；
        在序列化器里校验则是 400 + 可读提示，用户知道是"编码重复了"。
        """
        if self.instance is not None and self.instance.dict_type.code in {"uom", "product_category"}:
            if "code" in attrs and attrs["code"] != self.instance.code:
                raise serializers.ValidationError({"code": "编码建后不可修改，请新建字典项。"})
            if "dict_type" in attrs and attrs["dict_type"].pk != self.instance.dict_type_id:
                raise serializers.ValidationError({"dict_type": "字典类型建后不可修改，请新建字典项。"})
        dict_type = attrs.get("dict_type") or self.instance.dict_type
        code = attrs.get("code") or (self.instance.code if self.instance else None)
        if dict_type and code:
            dup = DictItem.objects.filter(dict_type=dict_type, code=code)
            if self.instance:
                dup = dup.exclude(pk=self.instance.pk)
            if dup.exists():
                raise serializers.ValidationError(
                    f"字典「{dict_type.name}」下已存在编码为 {code} 的字典项")
        return attrs


# ==================== 写字段白名单基类 ====================
# 为什么需要这个基类
# ------------------
# 本项目几乎所有"绕过业务规则"的 bug 都是同一个模式：**默认开放、逐个封堵**。
# 黑名单（read_only_fields）改到第 4 个 serializer 就开始漏 —— 而漏的那个
# 不会报错、不会失败，只是默默开放了 status / plan_qty / over_delivery_rate。
# A14 审计实测：两个 ModelViewSet 名义只读 6 个字段，实际可写 13 / 11 个。
#
# 所以把规则反过来：默认全只读，只有显式列进 WRITABLE_FIELDS 的才可写；
# 而且**不声明就抛异常** —— 新加 ViewSet 时想不清白名单就起不来。
from django.core.exceptions import ImproperlyConfigured


class WhitelistModelSerializer(serializers.ModelSerializer):
    """写字段白名单基类。

    用法::

        class ProductSerializer(WhitelistModelSerializer):
            WRITABLE_FIELDS = {"name", "spec", "remark"}   # 其余全只读

        class BomSerializer(WhitelistModelSerializer):
            WRITABLE_FIELDS = frozenset()                  # 整表只读（合法）

    注意 `is None` 判断（千万别写成 `if not`）
    ----------------------------------------
    `frozenset()` 表示"整表只读"，是**合法声明**（如 Bom：唯一写入口是
    service 层的 bulk PUT）。若写成 `if not self.WRITABLE_FIELDS: raise`，
    空集合会被当成"没声明"，偏偏在最需要锁死的 Bom 上抛异常。
    """

    # None = 没声明（报错）；frozenset() / set() = 整表只读（合法）
    WRITABLE_FIELDS = None

    # 仅"创建"可写、更新时只读的字段（如编码类）。
    # 为什么需要这一档：编码创建时必须让用户填（POST 带 code），
    # 但改单时绝不能再改（改了等于静默断链）。DRF 的 read_only 是全局的，
    # 不区分 create/update —— 所以这里用 instance 是否存在来判断。
    CREATE_ONLY_FIELDS = frozenset()

    def __init_subclass__(cls, **kwargs):
        """在**类定义时**就拦"没声明白名单"的子类。

        为什么不能只在 get_fields() 里判
        ------------------------------
        DRF 的字段是**惰性构建**的：实例化 serializer 不会调 get_fields()，
        要到真正序列化/反序列化（也就是第一个请求进来）才调。
        只在 get_fields() 里抛，等于"忘了声明的 serializer 能正常 import、
        能正常启动、能正常跑 300 多个测试，要等线上第一个写请求才炸" ——
        那时排障成本最高。

        __init_subclass__ 在子类定义那一行就执行，接不到就启动不了，
        属于真正的 fail-fast。
        """
        super().__init_subclass__(**kwargs)
        if cls.WRITABLE_FIELDS is None:
            raise ImproperlyConfigured(
                f"{cls.__name__} 必须声明 WRITABLE_FIELDS；"
                f"整表只读请显式写 frozenset()"
            )

    def get_fields(self):
        fields = super().get_fields()
        writable = set(self.WRITABLE_FIELDS)
        # self.instance is None = 新建（POST）；否则是改单（PATCH/PUT）
        if self.instance is None:
            writable |= set(self.CREATE_ONLY_FIELDS)
        for name, f in fields.items():
            if name not in writable:
                f.read_only = True
        return fields
