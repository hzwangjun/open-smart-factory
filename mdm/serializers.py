from rest_framework import serializers

from common.serializers import WhitelistModelSerializer

from .models import (Bom, BomHeader, BomStatus, Employee, Machine, MachineStatus,
                     MaterialLot, MaterialUom, Operation, OrgUnit, Position,
                     ProcessRoute, ProcessStep,
                     Product, ProductCategory, ProductType, Uom, Workshop,
                     WorkCenter, StepOutputMode)


class MaterialUomSerializer(serializers.ModelSerializer):
    """物料单位换算（2026-11-26 多单位）—— 只读。

    写入口是后台 `MaterialUomInline`：它是低频配置（一个物料配 1~3 条），
    放进物料编辑表单做嵌套写会引出"删哪行/新增哪行"的整套 diff 逻辑，
    而那一屏的主任务是改物料信息（Less is better）。
    """
    unit_display = serializers.SerializerMethodField()

    class Meta:
        model = MaterialUom
        fields = ["id", "unit", "unit_display", "factor", "sort", "is_active", "remark"]

    def get_unit_display(self, obj):
        from common.dicts import label_of

        return label_of("uom", obj.unit) or obj.unit


class ProductSerializer(WhitelistModelSerializer):
    bom_status = serializers.SerializerMethodField()
    bom_status_display = serializers.SerializerMethodField()

    def get_bom_status(self, obj):
        if obj.product_type not in (ProductType.FINISHED, ProductType.SEMI):
            return "not_applicable"
        has_header = getattr(obj, "_has_bom_header", None)
        has_lines = getattr(obj, "_has_bom_lines", None)
        if has_header is None:
            has_header = obj.bom_headers.exists()
        if not has_header:
            return "missing"
        if has_lines is None:
            has_lines = Bom.objects.filter(header__product=obj, parent__isnull=False).exists()
        return "present" if has_lines else "empty"

    def get_bom_status_display(self, obj):
        return {"not_applicable": "不适用", "missing": "未建立 BOM",
                "empty": "BOM 待补明细", "present": "已建立 BOM"}[self.get_bom_status(obj)]

    # 显示名改从**数据字典**取（不是 get_category_display）：
    # 分类/单位已去掉 choices，`get_*_display` 不再存在，而且即便存在，
    # 它读的也是枚举 —— 那就是第二份白名单（本轮要消灭的"割裂"）。
    category_display = serializers.SerializerMethodField()
    product_type_display = serializers.CharField(
        source="get_product_type_display", read_only=True)
    unit_display = serializers.SerializerMethodField()
    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)
    price_mode_display = serializers.CharField(
        source="get_price_mode_display", read_only=True)
    # ---------- 生效单价（2026-10-27）----------
    # `unit_price` 是**人工**填的值；`unit_cost` 是**真正用于成本**的值：
    #   price_mode=manual → 就取 unit_price
    #   price_mode=rollup → 按自己的默认 BOM 卷积（见 `mdm/costing.py`）
    # 为什么两个都下发：界面要能显示"你填的是 12.40，但生效的是 8.73（卷积）"，
    # 只给一个值的话，改价不生效会被当成 bug。
    unit_cost = serializers.SerializerMethodField()
    cost_source = serializers.SerializerMethodField()
    cost_reason = serializers.SerializerMethodField()
    cost_partial_rows = serializers.SerializerMethodField()
    #: 该物料分类的属性字段模板（2026-11-20 P1-1）。只读。
    # 前端要按模板渲染"固含量 / VOC / 食品接触等级"这些输入框 —— 只给 values
    # 不给模板，前端不知道该渲染哪些键（更不能硬编码一份，会与后端漂移）。
    attribute_template = serializers.SerializerMethodField()
    #: 单位换算（2026-11-26 多单位）。显式声明只读，不让 DRF 生成可写的
    #: PrimaryKeyRelatedField(many=True) —— 那等于开了"整表替换 uoms"的写口子。
    uoms = MaterialUomSerializer(many=True, read_only=True)

    def get_attribute_template(self, obj):
        from mdm.material_attributes import template_for

        tpl = template_for(obj)
        if not tpl:
            return None
        # 输出成有序列表，前端按 group 分组渲染；dict 顺序即定义顺序
        return [dict(key=k, **v) for k, v in tpl.items()]

    def validate_attributes(self, value):
        from mdm.material_attributes import validate_attributes

        # 分类可能在同一次 PATCH 里一起改，优先用请求里的新分类
        cat = self.initial_data.get("category", getattr(self.instance, "category", ""))
        errs = validate_attributes(None, cat, value)
        if errs:
            raise serializers.ValidationError("；".join(errs))
        return value or {}

    def _cost(self, obj):
        """一次列表只算一次（递归结果按编码缓存在 serializer 实例上）。

        DRF 的 ListSerializer 复用同一个 child 实例，所以这个缓存天然跨行生效。
        """
        from mdm.costing import resolve

        cache = getattr(self, "_cost_cache", None)
        if cache is None:
            cache = self._cost_cache = {}
        return resolve(obj.code, cache=cache)

    def get_unit_cost(self, obj):
        value = self._cost(obj)["value"]
        return None if value is None else format(value, "f")

    def get_cost_source(self, obj):
        return self._cost(obj)["source"]

    def get_cost_reason(self, obj):
        return self._cost(obj)["reason"]

    def get_cost_partial_rows(self, obj):
        return self._cost(obj)["partial_rows"]

    class Meta:
        model = Product
        # ⚠ over_delivery_rate 必须在这里（**读**侧）。
        #
        # 先把话说准（架构报的是"加 product_type 时漏掉"，git 不是这么记的）：
        #   `git show a720c9b:mdm/serializers.py | grep -c over_delivery_rate` → 0
        # （a720c9b = 补这个字段之前的最后一个提交）
        # 也就是说这一列**从来没有下发过**，不是"谁改回去"的问题：
        # 前端 `row.over_delivery_rate` 一直是 undefined → 表格「超交率」列
        # 渲染成空白 → **不报错**，用户只会觉得"这个字段没数据"。
        #
        # 写侧**刻意仍然只读**，本轮不开：`common/tests.py` 的
        # `SerializerWhitelistTests.NEVER_WRITABLE` 明确锁着
        # `over_delivery_rate`（注释原文："改了就能绕过业务规则"）——
        # 产品级允收率一旦可写，客户端就能把"防超交发货（R2）"的上限整体放宽。
        # 要开放必须先改那条守卫，两处必须同批改，否则总闸会红。
        # 现状的已知代价：产品档案表单里的"超交允收率"输入框会假保存（见给
        # 团队的报告，未决 P 项），那是前端该先置灰、而不是后端偷偷收下的。
        fields = ["id", "code", "name", "category", "category_display",
                  "product_type", "product_type_display", "bom_status", "bom_status_display",
                  "spec", "unit", "unit_display", "workshop",
                  "workshop_display", "over_delivery_rate",
                  # 标准单价（2026-10-27）：BOM 明细的「材料单价 / 材料成本」两列
                  # 全靠它。**必须在这里读侧下发**，否则前端拿不到价，
                  # 而"拿不到"的表现是成本列一片空 —— 不报错，只让人以为没数据。
                  "unit_price",
                  # 单价来源 + 生效价（同批）：unit_cost 才是真正参与成本的那个数
                  "price_mode", "price_mode_display",
                  "unit_cost", "cost_source", "cost_reason", "cost_partial_rows",
                  # 物料属性（2026-11-20 P1-1）：键值 + 该分类的字段模板。
                  # 只下发 values 前端没法知道该渲染哪些输入框，所以模板一起给。
                  "attributes", "attribute_template",
                  # 单位换算（2026-11-26 多单位）：只读下发。维护走后台的
                  # MaterialUomInline（低频配置），不在物料编辑表单里做嵌套写 ——
                  # 嵌套写要处理"删哪行/改哪行"，而这一屏的主任务是改物料信息。
                  "uoms",
                  "remark", "created_at"]

    # code 创建时可填（POST 建产品），改单时只读（改了等于静默断链）
    #
    # product_type 仅创建时可选，更新时只读：既能建立四种物料档案，
    # 又不允许通过编辑改变已有 BOM 和库存引用的类型含义。
    #
    # over_delivery_rate 同理，且已有守卫盯着：见上面 Meta.fields 里的说明。
    #
    # unit_price（2026-10-27）**开放写入**：物料档案是它**唯一**的维护入口
    # （BOM 行上没有第二份，见 `Product.unit_price` 的注释），
    # 不开放就等于"价格永远只能跑命令改"，现场调价做不到。
    # 它不参与任何业务规则（不影响超交、不影响审核），只是成本口径的输入。
    WRITABLE_FIELDS = {"name", "category", "spec", "unit", "workshop",
                       "remark", "unit_price", "price_mode", "attributes"}
    CREATE_ONLY_FIELDS = {"code", "product_type"}

    def validate(self, attrs):
        """成品必须有袋型 —— 模型 CheckConstraint 的 400 版本。

        为什么两处都要：数据库约束是最后一道防线（admin / shell / 导入脚本
        都要经过它），但撞到约束时全局异常处理器只能回一句
        「数据已存在或正在被使用」—— 用户根本想不到自己在"漏填类别"。
        所以入口处先给可读的 400，规则只有一条，写在这里的注释里。
        """
        if self.instance is not None:
            product_type = self.instance.product_type
            category = attrs.get("category", self.instance.category)
        else:
            product_type = attrs.get("product_type", ProductType.FINISHED)
            category = attrs.get("category", "")
        if product_type == ProductType.FINISHED and not (category or "").strip():
            raise serializers.ValidationError({
                "category": "成品必须选择产品类别（袋型）。"
                            "半成品、原料和包材可不选择袋型。"})
        return attrs

    # ---- 显示名（从字典取，不是枚举）----
    # 缓存挂在 serializer 实例上：DRF 的列表序列化**复用同一个 child 实例**，
    # 所以一次列表请求只查一次字典，而不是每行一次。
    _label_cache = None

    def _labels(self):
        if self._label_cache is None:
            from common.dicts import dict_labels

            self._label_cache = {
                "product_category": dict_labels("product_category",
                                                active_only=False),
                "uom": dict_labels("uom", active_only=False),
            }
        return self._label_cache

    def get_category_display(self, obj):
        return self._labels()["product_category"].get(obj.category, obj.category)

    def get_unit_display(self, obj):
        return self._labels()["uom"].get(obj.unit, obj.unit)

    # ---- 字典取值校验（替代被去掉的 choices）----
    def validate_category(self, value):
        """分类必须是字典里存在的项。

        为什么校验放在这里而不是模型 choices：字典可随时新增，
        choices 是**写死的**第二份白名单；两者并存时，从字典新加的分类
        会"下拉能选、保存被拒"，且报错发生在 save 那一刻（看起来像系统错误）。
        这里查字典能给出可读的 400。
        空值放行：half-finished / raw 产品本来就不需要袋型（见 validate()）。
        """
        if not (value or "").strip():
            return value
        from common.dicts import valid_codes

        if value not in valid_codes("product_category"):
            raise serializers.ValidationError(
                f"产品分类「{value}」不在数据字典里。"
                f"请先在「产品分类」页新增该分类，或改选已有分类。")
        return value

    def validate_unit(self, value):
        """单位同样必须在字典里（空值放行 → 回落默认单位）。"""
        if not (value or "").strip():
            return value
        from common.dicts import valid_codes

        if value not in valid_codes("uom"):
            raise serializers.ValidationError(
                f"计量单位「{value}」不在数据字典里。"
                f"请先在「计量单位」页新增该单位，或改选已有单位。")
        return value


class BomSerializer(WhitelistModelSerializer):
    product_code = serializers.CharField(source="product.code", read_only=True)
    # net_quantity 是模型上的 @property（净用量 = 用量 × (1 - 损耗率)），
    # 不是数据库字段。DRF 的 ModelSerializer 不会为 property 自动生成字段，
    # 所以这里显式声明。注意 source 不能写 "net_quantity"（等于字段名会被
    # DRF 判定为冗余 source 直接断言报错），省略 source 即默认按字段名取值。
    net_quantity = serializers.DecimalField(
        max_digits=12, decimal_places=3, read_only=True)
    #: 消耗工序的名字。``operation`` 为空时必须返回**空字符串**而不是
    #: 整个键消失 —— 这是本项目踩过的坑：``source`` 走空外键时
    #: ``getattr(None, "name")`` 抛 AttributeError，DRF 的 Field.get_attribute
    #: 接住后按"没声明 default → SkipField"把整个键**静默丢掉**，
    #: 于是前端 `row.operation_name === undefined` 永远为真，
    #: 表现为"这一列一直空白"，而没人知道是序列化器丢的。
    operation_name = serializers.CharField(
        source="operation.name", read_only=True, default="")

    class Meta:
        model = Bom
        fields = ["id", "product", "product_code", "parent", "material",
                  "material_code", "material_name",
                  "quantity", "loss_rate", "net_quantity",
                  # 平铺接口也要下发"是否示意值"：产品详情页的 BOM 若拿不到它，
                  # 那个 4% 就会被默认按实测讲 —— 正是这条字段要防的。
                  "is_illustrative",
                  "unit", "level", "path", "remark",
                  # 2026-10-27 加：BOM 单明细浮层要靠这三个字段回答
                  # "这一行属于哪张单的哪道工序"。缺 header 时前端没法判断
                  # 这行是不是当前打开的那张单；缺 operation 时"改归属工序"
                  # 就没有回显（下拉框每次打开都是空的）。
                  "header", "operation", "operation_name",
                  # 行级选择条件（2026-11-24 P0 / G2）：空 dict = 永远选中。
                  # 必须下发：前端要知道"这一行是不是带条件的 150% 行"，
                  # 否则用户看到一行料却不知道它只在某些客户下生效。
                  "selection_condition",
                  # 替代组（P1 / G3，2026-11-24）：同组只取一个主选。
                  # 前端要能标出"这是替代料"并显示组名，否则用户会以为两个料都扣。
                  "alt_group", "alt_priority"]

    # BOM 的写入权限（2026-10-19 放宽，但**只放宽叶子属性**）
    # ------------------------------------------------------------
    # 原来整表只读，理由是"唯一写入口 PUT /products/{id}/bom/ 会做物料校验 +
    # 重复行提示 + bom_version CAS"。那个端点至今不存在，于是 BOM 只能靠 seed/admin
    # 写 —— 现场想在界面上改一个用量都做不到，而 seed 改一次要跑命令。
    #
    # 现在放开四个**叶子属性**：quantity / loss_rate / unit / remark。
    # 它们只影响"这一行用多少料"，不影响树的结构。
    #
    # **刻意不放开** product / parent / material / level / path：
    #   * parent / material 一改就是"换父节点/换物料"——那是改结构，
    #     而 level / path 是由 parent 派生出来的（editable=False），
    #     换父之后它们立刻失效，整棵树的层级会错乱而**不会报任何错**；
    #   * product 是树根，改它等于把这一行搬到另一张 BOM；
    #   * level / path 是派生值，人手写只会和真实层级对不上。
    # 要做结构调整，正确做法是"删掉这一行 + 新增一行"（那是另一件事，
    # 需要连带重算 level/path，只能在 service 层做）。
    #
    # 2026-10-27 再加一个 operation：**不改结构、只改归属**。
    # 它决定"这一行的料在哪道工序被消耗"（投料单与倒扣都按它找料），
    # 现场补料单时最常要改的就是这一列 —— 原来只能跑 seed 改。
    #
    # ⚠ 材料单价**不在**这里（2026-10-27 同日改口径）：单价挂在物料档案
    # （`Product.unit_price`，一个料一个价），BOM 行上只读。
    # 行上可写会造成"同一个料在不同 BOM 里两个价"，改价漏改一处就静默算错成本。
    #: 行级选择条件也是叶子属性（2026-11-24 P0 / G2）：它只决定"这一行在
    #: 什么订单条件下被选中"，不改树结构，所以与 quantity/loss_rate 同一档。
    #: 不给写的话，"客户 A 用 A 料"只能靠命令改 —— 而这是业务天天要调的事。
    #: 替代组字段同一档（2026-11-24 P1 / G3）：只决定"同组用哪个"，
    #: 不改树结构。缺料切换就是把两行的优先级对调，必须能在界面上改。
    WRITABLE_FIELDS = {"quantity", "loss_rate", "unit", "remark", "operation",
                       "selection_condition", "alt_group", "alt_priority"}

    #: header 只在**新建**时能填：一行 BOM 必须挂在某张 BOM 单上（模型层非空）。
    #: 改单时把它置为只读 —— 把行"搬"到另一张单（比如从 V1.0 搬到 V2.0）
    #: 表面看只是换个版本，实际是换了一整套口径（用量/损耗率/工序归属都可能不同），
    #: 而且旧单会悄悄少一行、新单会悄悄多一行，两边都不报错。
    #: 真要换版本，正确做法是复制整张单，不是逐行搬。
    CREATE_ONLY_FIELDS = {"header"}

    def validate_quantity(self, value):
        """用量必须 > 0。

        0 用量的物料行没有意义：算料时它贡献 0，但会让人以为"这行需要这个料"，
        而且除零/漏料的路径都从这里开始（净用量 = 用量 × (1-损耗率)）。
        """
        if value is None or value <= 0:
            raise serializers.ValidationError("用量必须大于 0（0 用量的物料行没有意义）")
        return value

    def validate_loss_rate(self, value):
        """损耗率必须在 0~100 之间（单位是百分数，不是小数比例）。"""
        if value is None:
            return value
        if value < 0 or value > 100:
            raise serializers.ValidationError("损耗率必须介于 0 到 100 之间（百分数）")
        return value

    def validate_unit(self, value):
        """单位不能为空。

        为什么**不**强制限定在 `Uom` 枚举内（查过存量数据才敢这么定）：
        `Bom.unit` 里存的是**中文文案**（`kg` / `个` / `米` / `吨` / `万个`，共 34 行），
        而 `Uom` 的 value 是码（`piece` / `wan_piece` / `meter` / ...）——
        两者根本不在一个取值域。硬套枚举会把所有存量行都判成非法。
        （这也是一个"两处各算一遍"的旧账：单位在 Bom 上是自由文本，
          在 Uom 里是枚举；本轮不统一，只在注释里记下来。）
        """
        if not (value or "").strip():
            raise serializers.ValidationError("单位不能为空（报表要靠它显示数量）")
        return value


class ProcessStepSerializer(WhitelistModelSerializer):
    # seq 创建时可填（也可省略由后端 max+1），改单时只读 ——
    # 改顺序的唯一入口是 /routes/{id}/steps/reorder/（整表重排 + DAG 校验）。
    #: operation（工序类型，2026-10-27 加）必须可写：
    #  倒扣按它找"这道工序吃哪些料"，所以现场必须能在工艺路线页把它补上。
    #  漏登记会被白名单基类静默置为 read_only —— 表现为"改了没生效、也不报错"。
    # work_center 2026-11-20 起是 FK（WorkCenter 主数据）。前端仍按名字字符串
    # 读写（既有契约不变），用 SlugRelatedField(name) 自动转成 FK；name 唯一由模型保证。
    #
    # 工序产出四列（2026-11-20 P0-2 开入口）：output_mode / output_product /
    # output_warehouse / default_machine 原先只有迁移与命令能写，业务无法自助维护。
    # 它们决定"这道工序做完货去哪"，不开放入口等于让人拿命令改生产事实 ——
    # 而改错不报错（入库去向悄悄变），比不让改更危险。
    WRITABLE_FIELDS = {"name", "workshop", "work_center", "std_hours",
                       "std_rate", "qc_required", "remark", "operation",
                       "output_mode", "output_product", "output_warehouse",
                       "default_machine"}
    # route 必须在这里，否则**全站「新增工序」都是坏的**（2026-10-17 修）：
    #   mdm/views.py 在 POST 时会把 data["route"] = route.pk 塞进去，
    #   但白名单基类把不在任何一档的字段一律置 read_only，
    #   于是 route 被 DRF **静默丢弃** → route_id 为 NULL →
    #   IntegrityError → 中间件映射成 409「数据已存在或正在被使用」。
    #   用户看到的是"数据重复"，实际是必填外键没落地。
    #
    # 这和工单建单那个 P0（product/sales_order 漏登记）是**同一类**。
    # 已经不靠人工记了：common/tests.py 里的
    # `test_required_fields_are_reachable_on_create` 会遍历所有白名单
    # 序列化器，逐个断言"模型上必填的字段，在创建态必须可写"。
    CREATE_ONLY_FIELDS = {"seq", "route"}

    """单道工序。前端"列表样式"视图直接用它渲染可编辑表格。

    字段名是前端已定契约，不要改名。
    """

    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)
    #: 工序类型名，只读出参 —— 列表要显示"制布/凹印/…"，
    #: 而前端拿到的 operation 是 id，翻成名字还得再查一次。
    operation_name = serializers.CharField(source="operation.name",
                                           read_only=True, allow_null=True,
                                           default=None)
    #: 工作中心按**名字**读写（前端契约不变：TEXT 框里填"包装台"）。
    # FK 化后若用默认 PrimaryKeyRelatedField，前端传名字会被当 pk 解析失败，
    # 表现为"保存没反应/400"，所以显式声明按 name 互转。
    # allow_null：30 道工序本来就没填，清空单元格提交 null 是合法的。
    work_center = serializers.SlugRelatedField(
        slug_field="name", queryset=WorkCenter.objects.all(),
        required=False, allow_null=True)
    #: 产出四列的**只读名字出参**（2026-11-20 P0-2）。列表要显示"入哪个仓/什么产出物"，
    # 而前端拿到的 output_warehouse/output_product 是 id，翻名字还得再查一次。
    output_product_name = serializers.CharField(
        source="output_product.name", read_only=True, allow_null=True, default=None)
    output_warehouse_name = serializers.CharField(
        source="output_warehouse.name", read_only=True, allow_null=True, default=None)
    default_machine_name = serializers.CharField(
        source="default_machine.name", read_only=True, allow_null=True, default=None)
    # 模型上 seq 是 IntegerField(null=True, blank=True)，本来就能存NULL，
    # 所以这里显式声明 allow_null：DRF 默认会在"字段校验"阶段就拒绝 null，
    # to_internal_value 的归一化还没机会生效。
    # 前端在"新增工序"时 seq 留空是正常操作（由后端接 max+1），不是错误。
    seq = serializers.IntegerField(required=False, allow_null=True)

    class Meta:
        model = ProcessStep
        fields = ["id", "route", "seq", "name", "workshop", "workshop_display",
                  "work_center", "operation", "operation_name",
                  "std_hours", "std_rate", "qc_required", "remark",
                  "output_mode", "output_product", "output_product_name",
                  "output_warehouse", "output_warehouse_name",
                  "default_machine", "default_machine_name"]
        # route / seq 由**调用方**决定，不在序列化器里强制：
        #   - 新建走 POST /routes/{id}/steps/，route 由路径决定、seq 自动 max+1，
        #     前端只提交 name/workshop/工时这些业务字段；
        #   - 改单条走 PATCH /steps/{pk}/，本来就只传要改的字段。
        # 让它们 required=True 会让上面两种最常见的调用直接 400。
        extra_kwargs = {"route": {"required": False},
                        "seq": {"required": False}}

    def validate_seq(self, v):
        """seq 必须是 >= 1 的整数。

        为什么 0/负数要拦：(route, seq) 是 unique_together，
        0 本身能存进去，但会让"序号从 1 开始"的前端表格出现一行看不见的
        工序，而 seq=-5 更是纯粹的脏数据。宁可在这里拒绝。
        """
        if v is not None and int(v) < 1:
            raise serializers.ValidationError("工序序号必须大于等于 1")
        return v

    # null → 空值 的映射表：字段名 -> 该字段的"空"是什么
    #
    # 为什么要做这层归一化（而不是直接把字段改成 allow_null=True）
    # -------------------------------------------------------
    # 模型上这些字段都是 **NOT NULL**（有 default 或 blank=True）：
    #   workshop / work_center / remark  CharField(blank=True) → 空是 ""
    #   std_hours / std_rate             DecimalField(default=0) → 空是 0
    #   qc_required                      BooleanField(default=False) → 空是 False
    # 所以 DB 里根本不存在 NULL，直接开 allow_null 会把 NULL 写进库，
    # 之后所有 ``float(step.std_hours)`` 都会TypeError。
    #
    # 真正的问题在于**前端表单**：用户在可编辑表格里清空一个单元格，
    # 提交上来的就是 null（而不是空串）。DRF 默认的报错是
    # 「该字段不能为 null。」—— 用户完全看不懂是自己漏填了，
    # 而且"清空工时"根本不是错误，是一个合法的中间状态。
    #
    # 所以在入口把 null 翻译成模型认的空值，而不是报错。
    # 这是 DRF 处理"null 即空值"的推荐做法（to_internal_value）。
    _NULL_AS_EMPTY = {
        "workshop": "",
        # work_center 改成 FK(SlugRelatedField by name) 后，空值必须是 None；
        # "" 会被当成"找名字为空串的工作中心"而 400。前端传 null 走 allow_null。
        "remark": "",
        # output_mode 是 CharField(NOT NULL, default=none)：清空下拉要落回 none，
        # 写 NULL 会 IntegrityError。三个 FK 列（output_product/warehouse/
        # default_machine）本身就是 null=True，null 直接放行，不进这张表。
        "output_mode": StepOutputMode.NONE,
        "std_hours": 0,
        "std_rate": 0,
        "qc_required": False,
        "seq": None,          # 模型上 seq 允许 null（IntegerField(null=True)）
    }

    def to_internal_value(self, data):
        """把请求体里的 null 归一化成模型可接受的空值。"""
        if isinstance(data, dict):
            data = dict(data)
            for field, empty in self._NULL_AS_EMPTY.items():
                if field in data and data[field] is None:
                    data[field] = empty
            # 工作中心是 FK(by name)：空串不代表"名字为空的中心"，代表没填。
            # 前端旧代码在清空单元格时可能提交 ""，这里归一化成 None。
            if "work_center" in data and data["work_center"] == "":
                data["work_center"] = None
        return super().to_internal_value(data)

    def validate_workshop(self, v):
        """改车间时校验落在当前用户可见范围内（纵深防御）。

        为什么前端已经限制了还要后端再校验：前端把下拉框置灰只是 UI 行为，
        直接 curl 传 JSON 就能把工序改到别的车间 —— 那会污染别的车间的
        产能/工时统计。assert_in_scope 是common/scope.py 提供的统一入口。
        """
        from common.scope import assert_in_scope

        req = self.context.get("request")
        if req is None:
            return v                    # 脚本/后台任务无 request，跳过
        assert_in_scope(v, "工序")
        return v

    # ---- 变更留痕（2026-10-19 用户要求："配置开放，记录修改日志就行"）----
    # 只记**会改变业务结论**的字段：
    #   workshop   决定排产时取哪个车间的机台候选
    #   std_hours / std_rate  决定加工时长（缺了这道工序就排不出来）
    #   qc_required 决定报工要不要过质检门禁
    #   name       会让人对不上现场叫法
    # 备注之类的改十次也不影响任何计算，记进来只会把日志淹掉。
    WATCH_FIELDS = {
        "workshop": "执行车间",
        "std_hours": "标准工时",
        "std_rate": "标准节拍",
        "qc_required": "需质检",
        "name": "工序名称",
    }

    def update(self, instance, validated_data):
        """保存前先比一遍旧值，把变化写成 ProcessStepChange。

        为什么在序列化器里做而不是用 signal：
        signal 拿不到"谁改的"（request.user），而这条日志的价值一半在操作人。
        序列化器有 context，是唯一同时拿得到"旧值 / 新值 / 操作人"的地方。
        """
        from .models import ProcessStepChange

        before = {k: getattr(instance, k) for k in self.WATCH_FIELDS}
        obj = super().update(instance, validated_data)

        req = self.context.get("request")
        who = ""
        if req is not None and getattr(req, "user", None) is not None:
            u = req.user
            who = getattr(u, "display_name", "") or getattr(u, "username", "") or ""

        logs = []
        for field, label in self.WATCH_FIELDS.items():
            old_v, new_v = before.get(field), getattr(obj, field)
            if _plain(old_v) == _plain(new_v):
                continue
            logs.append(ProcessStepChange(
                step=obj,
                route_code=getattr(obj.route, "code", "") or "",
                step_name=obj.name or "",
                step_seq=obj.seq,
                field=field, field_label=label,
                old_value=_plain(old_v)[:255], new_value=_plain(new_v)[:255],
                operator=who,
            ))
        if logs:
            ProcessStepChange.objects.bulk_create(logs)
        return obj


def _plain(v):
    """比较/落库用的字符串化：Decimal('2.00') 与 2 要算"没变"。

    为什么不直接 str()：Decimal('2.00') → '2.00'、float 2.0 → '2.0'，
    同一笔"没改"的保存会被记成一次变更，日志立刻变成噪音。
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return str(v)
    from decimal import Decimal as _D

    if isinstance(v, _D):
        n = v.normalize()
        return format(n, "f")
    return str(v).strip()


class ProcessRouteSerializer(WhitelistModelSerializer):
    # code / product 创建时可填，改单时只读（换产品等于换一条路线）
    WRITABLE_FIELDS = {"name", "version", "remark", "category"}
    CREATE_ONLY_FIELDS = {"code", "product"}

    product_code = serializers.CharField(source="product.code", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)
    steps = ProcessStepSerializer(many=True, read_only=True)
    step_count = serializers.IntegerField(source="steps.count", read_only=True)
    # layout 只读：保存必须走 /routes/{id}/layout/（那里有结构校验）。
    # 如果放进可写字段，前端一个普通的"编辑路线"表单就会把画布覆盖掉，
    # 而且绕过了 400 校验 —— 脏数据就是这么进来的。
    layout = serializers.JSONField(read_only=True)
    has_layout = serializers.SerializerMethodField()

    category_display = serializers.CharField(source="get_category_display",
                                             read_only=True)
    terminal_step_name = serializers.SerializerMethodField()
    chain_ok = serializers.SerializerMethodField()

    class Meta:
        model = ProcessRoute
        fields = ["id", "code", "name", "product", "product_code",
                  "product_name", "version", "is_active", "category",
                  "category_display", "terminal_step_name", "chain_ok",
                  "remark", "steps", "step_count", "layout", "has_layout",
                  "created_at"]

    def get_has_layout(self, obj):
        return obj.layout is not None

    # 工序是否已登记由实时工序数据计算，不据数量推断工艺完整度。
    @staticmethod
    def _ordered_steps(obj):
        """按 seq 取工序，**必须消费 prefetch 缓存**。

        `ProcessRouteViewSet.get_queryset` 里有 `prefetch_related("steps")`，
        用 `obj.steps.all()` 拿的是内存里的人 prefetch 结果；
        一旦写成 `.count()` / `.filter()` / `.order_by()`，Django 会**重新查库** ——
        列表 39 行就是 39 次额外 SQL，而且不报错，只是慢。
        `sorted()` 在内存里排序，正好不触发新查询。
        """
        return sorted(obj.steps.all(), key=lambda s: (s.seq, s.pk))

    def get_terminal_step_name(self, obj):
        """末道工序名。没有工序返回空串（**不是 None**）——
        前端 `x-text` 显示 "null" 比显示空白更让人困惑。"""
        steps = self._ordered_steps(obj)
        return steps[-1].name if steps else ""

    def get_chain_ok(self, obj):
        """是否已登记工序；工艺是否完整须由业务人员核对。"""
        return bool(self._ordered_steps(obj))


class MachineSerializer(WhitelistModelSerializer):
    # code / workshop 创建时可填，改单时只读（机台换车间会让历史派工单归属对不上）
    #
    # pos_* 刻意**不在**白名单里：坐标属于"由 CAD 导入 / 后台维护"的主数据，
    # 不走业务 API。否则谁都能随手把机器挪一格，图上位置和真实车间/CAD就分叉了，
    # 而且不会报错 —— 数字孪生最怕的就是"图看着对、实际不对"。
    # 需要手工修正坐标时，走 Django 后台或 `manage.py seed_layout`。
    WRITABLE_FIELDS = {"name", "machine_type", "rated_speed",
                       "utilization_rate", "remark"}
    CREATE_ONLY_FIELDS = {"code", "workshop"}

    workshop_display = serializers.CharField(
        source="get_workshop_display", read_only=True)
    status_display = serializers.CharField(
        source="get_status_display", read_only=True)
    # 所属空间区域（只读）。数字孪生大屏要它做两件事：
    #   ① L3 按 zone 过滤机台 —— 用 workshop 过滤会在"同一车间出现在两栋楼"
    #      时多画别栋的机台，而且不报错；
    #   ② L1/L2 的机台状态计数必须与 L3 是同一份数据（否则会出现
    #      "L1 说 3 台故障、点进去 2 个红点"，这种不一致无法向用户解释）。
    # 这是已有外键的暴露，不是 schema 变更，也不需要迁移。
    # space_zone 为空时 space_zone_code 必须是 null 而不是**整个键消失**：
    # `getattr(machine, "space_zone")` 对 null 外键返回 None（Django 2.0+ 不再抛
    # RelatedObjectDoesNotExist），接着 DRF 会去 `getattr(None, "code")` 抛
    # AttributeError，再被 Field.get_attribute 当成"字段可跳过"静默 SkipField ——
    # 结果前端拿不到这个键，写 `m.space_zone_code === undefined` 永远为真。
    # `default=None` 是把这个静默丢键改成显式 null 的最小代价写法。
    #
    # 代价：`source` 会走关联表，所以要配 select_related（见 views 里两处），
    # 否则 130 台机台 = 130 条额外 SQL，而大屏是 30 秒轮询一次。
    space_zone = serializers.PrimaryKeyRelatedField(read_only=True)
    space_zone_code = serializers.CharField(
        source="space_zone.code", read_only=True, default=None)
    # 坐标来源的**中文名**（"现场实测" / "按台数规划网格生成"）。
    # 只读输出，不参与写入：`pos_src` 不在 WRITABLE_FIELDS 里，
    # 和 pos_* 一样由命令 / 导入程序维护（见 A06）。
    # 前端要显示它，才能让人一眼看出"这个位置是编的还是量的"。
    pos_src_display = serializers.CharField(
        source="get_pos_src_display", read_only=True)

    class Meta:
        model = Machine
        fields = ["id", "code", "name", "workshop", "workshop_display",
                  "machine_type", "status", "status_display", "rated_speed",
                  "utilization_rate", "bought_at", "remark",
                  # 车间平面坐标（mm，相对车间原点）+ 是否已布点。
                  # 数字孪生页靠它摆放设备；没坐标的进「未布点」清单。
                  "pos_x", "pos_y", "pos_w", "pos_h", "pos_rot",
                  # A06：坐标来源（none/grid/sim/cad/field）+ 中文名。
                  # 只读：写入口是 seed_layout / sim_machine_layout / 导入程序，
                  # 不是业务 API —— 谁都能改来源，这个字段就失去意义了。
                  "pos_src", "pos_src_display",
                  "has_position",
                  # 所属空间区域（厂区 → 楼栋 → 楼层 → 区域 → 机台）
                  "space_zone", "space_zone_code",
                  "created_at"]


class ChoiceSerializer(serializers.Serializer):
    """给前端下拉框用的枚举"""
    value = serializers.CharField()
    label = serializers.CharField()


class ChoicesOut(serializers.Serializer):
    workshops = ChoiceSerializer(many=True)
    categories = ChoiceSerializer(many=True)
    units = ChoiceSerializer(many=True)
    machine_status = ChoiceSerializer(many=True)


# ==================== 组织架构 ====================
# 组织树对**所有登录用户可见**（通讯录性质），所以这里的 ViewSet 不用 scoped()。
# 这不是漏了车间过滤 —— 车间过滤是生产数据（库存/工单）的隔离手段，
# 而"谁在哪个部门、电话多少"是全厂通讯录，按车间过滤会让人查不到跨部门协作人。

class OrgUnitSerializer(WhitelistModelSerializer):
    kind_display = serializers.CharField(source="get_kind_display", read_only=True)
    workshop_display = serializers.CharField(source="get_workshop_display",
                                             read_only=True)
    parent_name = serializers.CharField(source="parent.name", read_only=True,
                                        default=None)

    # 编码创建后不许改：组织编码是外部引用（授权映射、报表）的锚点，
    # 改了等于静默断链，而界面上看不出任何异常。
    WRITABLE_FIELDS = {"name", "kind", "parent", "workshop", "leader",
                       "sort", "is_active"}
    CREATE_ONLY_FIELDS = {"code"}

    class Meta:
        model = OrgUnit
        fields = ["id", "code", "name", "kind", "kind_display", "parent",
                  "parent_name", "workshop", "workshop_display", "leader",
                  "sort", "is_active"]

    def validate(self, attrs):
        """把模型层的 `clean()` 接进 API。

        为什么不靠 `save()` 里自动 full_clean：Django 的 save 默认**不做**
        校验，所以"模型写了 clean 但接口能存进去脏数据"是常态。
        这里显式调用，保证 API 写入与 shell/命令行走同一套规则。
        """
        from django.core.exceptions import ValidationError as DjangoValidationError

        instance = self.instance or OrgUnit()
        for key, value in attrs.items():
            setattr(instance, key, value)
        # 新建时 code 还没进 attrs 之前已被 setattr（CREATE_ONLY 在 validate 之后处理），
        # 这里补一次，保证唯一性报错来自数据库之外的同一处（可读文案）。
        if not self.instance and "code" not in attrs:
            instance.code = self.initial_data.get("code", "")
        try:
            instance.clean()
        except DjangoValidationError as e:
            raise serializers.ValidationError(
                getattr(e, "message_dict", None) or {"detail": e.messages})
        return attrs


class PositionSerializer(WhitelistModelSerializer):
    org_unit_name = serializers.CharField(source="org_unit.name", read_only=True)

    WRITABLE_FIELDS = {"org_unit", "name", "code", "headcount", "is_active"}

    class Meta:
        model = Position
        fields = ["id", "org_unit", "org_unit_name", "name", "code",
                  "headcount", "is_active"]


class EmployeeSerializer(WhitelistModelSerializer):
    org_unit_name = serializers.CharField(source="org_unit.name", read_only=True)
    position_name = serializers.CharField(source="position.name", read_only=True,
                                          default=None)
    # 用户只下发 id + 用户名。**不下发** password / email / is_superuser 等 ——
    # 员工列表是通讯录，把账号的完整信息带出来等于开了个后台。
    user_id = serializers.IntegerField(source="user.id", read_only=True, default=None)
    username = serializers.CharField(source="user.username", read_only=True,
                                     default=None)

    WRITABLE_FIELDS = {"name", "org_unit", "position", "phone", "email",
                       "hire_date", "is_active", "user"}
    CREATE_ONLY_FIELDS = {"employee_no"}

    class Meta:
        model = Employee
        fields = ["id", "employee_no", "name", "org_unit", "org_unit_name",
                  "position", "position_name", "phone", "email", "hire_date",
                  "is_active", "user_id", "username", "user"]

    def validate_user(self, value):
        """一个登录账号只能绑一个员工。

        为什么要显式判：`OneToOneField` 的数据库约束会拦，但报错是
        `UNIQUE constraint failed` —— 用户看不懂，而且它发生在保存那一刻，
        前端只能显示"服务器错误"。这里提前判，给可读原因。
        """
        if value is None:
            return value
        qs = Employee.objects.filter(user=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        other = qs.first()
        if other is not None:
            raise serializers.ValidationError(
                f"账号 {value.username} 已经绑给员工「{other.employee_no} {other.name}」，"
                f"一个账号只能对应一名员工")
        return value

    def validate(self, attrs):
        """岗位必须属于所选部门（跨部门挂岗是最常见的脏数据）。

        为什么不拦死"岗位为空"：有的员工（如外包/兼职）暂时不设岗位是真实情况。
        但一旦填了，就必须和部门一致 —— 否则"生产部的人挂着人事部的岗"，
        按岗位统计编制会两边都算错。
        """
        org = attrs.get("org_unit", getattr(self.instance, "org_unit", None))
        pos = attrs.get("position", getattr(self.instance, "position", None))
        if pos is not None and org is not None and pos.org_unit_id != org.pk:
            raise serializers.ValidationError(
                {"position": f"岗位「{pos.name}」属于「{pos.org_unit.name}」，"
                             f"与所选部门「{org.name}」不一致"})
        return attrs


class BomHeaderSerializer(WhitelistModelSerializer):
    """BOM 单（多版本之一）。BOM 维护列表用它。

    口径三条（与模型层的约束一一对应，不在这里重算）：
      · `status` 是**人工**审核的结果（用户拍板"审核要人工点击"）；
      · `is_default` 同产品只能有一个（数据库条件唯一约束兜底）；
      · `pickable` = 已审核 —— 工单只认它，未审核的能录不能投。
    """

    product_code = serializers.CharField(source="product.code", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)
    status_display = serializers.CharField(source="get_status_display",
                                           read_only=True)
    #: 用途显示名（2026-11-24 P1 / G5b）：列表要能一眼看出哪张是成本 BOM。
    usage_display = serializers.CharField(source="get_usage_display",
                                         read_only=True)
    line_count = serializers.SerializerMethodField()
    pickable = serializers.BooleanField(read_only=True)

    class Meta:
        model = BomHeader
        fields = ["id", "code", "name", "product", "product_code",
                  "product_name", "version", "status", "status_display",
                  # 用途（2026-11-24 P1 / G5b）：选版只认「生产」，成本/工程 BOM
                  # 不参与投料。必须下发，否则前端分不出"这张是成本用的"。
                  "usage", "usage_display",
                  "audited_by", "audited_at", "is_default", "pickable",
                  # 有效期区间（2026-11-24 P0）：空 = 不限。选版时按工单计划开始日过滤。
                  "effective_from", "effective_to",
                  "line_count", "remark", "created_at", "updated_at"]

    # 审核 / 默认 / 版本这些**不允许通过普通 PATCH 改** ——
    # 它们各自有专用的动作端点（audit / revoke / set-default）：
    # 直接 PATCH is_default 会绕过"同产品只能一个默认"和"默认必须已审核"两条规则，
    # 而绕过之后**不会报错**，只会出现两个默认或一个未审核的默认。
    #: 有效期区间可写（2026-11-24 P0）：这是"从哪天起用新版"的唯一维护入口，
    #: 不给写就只能跑命令改 —— 而"什么时候换版"本来就是业务天天要看的事。
    #: 不与 audit/is_default 同级受限：填日期不改口径，只改"哪段时间用它"。
    WRITABLE_FIELDS = {"name", "remark", "effective_from", "effective_to"}
    #: product / code **创建时必须能填**（模型上必填 + code 唯一）。
    #: 漏登记的表现是 POST 被 DRF 静默丢弃 → 撞 NOT NULL → 中间件映射成
    #: 409「数据已存在或正在被使用」—— 用户看到的是"单号重复"，
    #: 实际是"必填字段根本没写进去"。这条闸门（common.tests.CreateReachabilityTests）
    #: 就是盯这个的，2026-10-27 被它抓到过一次。
    #: 改单时它们必须只读：换产品等于换一整套口径（行与单要同产品）。
    #: 2026-11-16：`version` 也必须能建时填。它原先既不在 WRITABLE_FIELDS
    #: 也不在这里，于是 POST 被白名单静默改成只读 → 每张新单都落模型的
    #: 默认 "V1.0"；给同一产品建第二张单时撞 `uniq_bom_version_per_product`，
    #: 报错文案却是"数据已存在"，用户以为单号重复、其实是版本被吞了。
    #: 版本只在新建时可填：改版本等于换一套口径，要走复制版本工具。
    #: `usage` 只在建时能填（2026-11-24 P1 / G5b）：用途进了唯一键
    #: （product+version+usage），建后改用途等于把这张单从"生产"挪到"成本"，
    #: 已引用它的方案/工单口径会跟着变 —— 要做就新建一张。
    CREATE_ONLY_FIELDS = {"product", "code", "version", "usage"}

    def get_line_count(self, obj):
        # 列表页要显示"N 行"，逐条 count() 就是 N+1。
        # ViewSet 的 queryset 已 annotate line_total；单条对象退回 count()。
        total = getattr(obj, "line_total", None)
        return total if total is not None else obj.lines.count()


class MaterialLotSerializer(WhitelistModelSerializer):
    """物料批次（ISA-95 MaterialLot）—— 只读台账，不在此页做入库/放行动作。

    派生字段为什么在后端算：
      `days_to_expiry` / `is_expiring` / `coa_state` 三个都是**判断**，
      前端自己按日期减会得出第二个口径（时区一差就差一天）。
      C-004：前端不把后端算过的结论再算一遍。
    """

    # 整表只读：批次台账不在本页改（放行/拒收走质量管理），
    # 按门禁要求显式声明空集，而不是靠"没写就是只读"的默认。
    WRITABLE_FIELDS = frozenset()

    status_display = serializers.CharField(source="get_status_display", read_only=True)
    days_to_expiry = serializers.SerializerMethodField()
    is_expiring = serializers.SerializerMethodField()
    coa_state = serializers.SerializerMethodField()

    class Meta:
        model = MaterialLot
        fields = [
            "id", "lot_no", "material_code", "material_name", "category",
            "supplier_code", "supplier_name", "produced_at", "expiry_at",
            "coa_no", "coa_ok", "status", "status_display",
            "qty", "unit", "remark",
            # 批次级浮动换算（2026-11-26 "每卷称重"）：这一批对应几卷、
            # 实际换算率多少。前端要能显示"1 卷 / 287.5 kg"，
            # 而不是拿主数据的固定 factor 猜。
            "uom_qty", "uom_unit", "actual_factor",
            "days_to_expiry", "is_expiring", "coa_state",
        ]
        read_only_fields = fields

    def get_days_to_expiry(self, obj):
        """剩余天数；没有有效期返回 None（不是 0 —— 0 会被读成"今天到期"）。"""
        if not obj.expiry_at:
            return None
        from django.utils import timezone
        return (obj.expiry_at - timezone.localdate()).days

    def get_is_expiring(self, obj):
        """临期判据：剩余 ≤30 天（含已过期）。阈值写这里，前端只管显示。"""
        d = self.get_days_to_expiry(obj)
        return d is not None and d <= 30

    def get_coa_state(self, obj):
        """COA 三态：无编号 / 有编号未合格 / 合格。压成两态会看不出"有没有交"。"""
        if not (obj.coa_no or "").strip():
            return "missing"
        return "ok" if obj.coa_ok else "pending"
