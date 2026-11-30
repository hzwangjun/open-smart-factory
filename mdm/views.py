"""MDM API：产品 / BOM / 工艺路线 / 机台 / 枚举。"""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Exists, OuterRef, ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from common.api import DenyReadonlyRoleWrites, RequireAccountAdminWrites
from common.enums import workshop_label
from common.scope import can_see_workshop, scoped, visible_workshops
from common.search import apply_search, apply_search_rows

from rest_framework import status, viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.repository import Repository
from mdm.models import (Bom, BomHeader, BomStatus, Employee, Machine,
                        MachineStatus, MaterialLot, Operation, OrgKind, OrgUnit,
                        Position,
                        ProcessRoute, ProcessStep, Product, ProductCategory,
                        ProductType, StepOutputMode, Uom, Workshop)
from mdm.serializers import (BomHeaderSerializer, BomSerializer,
                             ChoiceSerializer, ChoicesOut, EmployeeSerializer,
                             MachineSerializer, OrgUnitSerializer,
                             MaterialLotSerializer, PositionSerializer,
                             ProcessRouteSerializer, ProcessStepSerializer,
                             ProductSerializer)


def _dec(v):
    """Decimal → 字符串，保留模型里定义的小数位（``1.000`` 就是 ``"1.000"``）。

    为什么不直接返回 Decimal 让 DRF 去转：DRF 的 JSON 编码器用
    ``float(o)`` 转 Decimal，``1.000`` 会变成 ``1.0``。前端把它当作
    "用量输入框的初值"时，用户看到的是 ``1`` 而不是 ``1.000`` ——
    看起来像精度丢了，然后会有人来问"是不是存进去就四舍五入了"。
    这一步不值得解释，原样给字符串最省事（前端 ``Number()`` 一下就能算）。

    空值返回 ``""`` 而不是 ``None``：前端 ``x-model.number`` 拿到 null
    会渲染成空，两者视觉一样，但断言里 ``null !== ""`` 会翻红 ——
    统一成一种"没有值"的表示。
    """
    if v is None:
        return ""
    return format(Decimal(v), "f")
from mdm.serializers import (BomHeaderSerializer, BomSerializer,
                             ChoiceSerializer, ChoicesOut, EmployeeSerializer,
                             MachineSerializer, OrgUnitSerializer,
                             PositionSerializer, ProcessRouteSerializer,
                             ProcessStepSerializer, ProductSerializer)


class ProductRepo(Repository):
    model = Product
    workshop_field = "workshop"


class MachineRepo(Repository):
    model = Machine
    workshop_field = "workshop"


# ==================== 本页可搜字段（搜索框到底去查哪几列） ====================
# 形状：key（前端高级筛选可回传的 kw_field）→ (ORM 路径, 下拉里显示的中文名)。
# 2026-10-25 起界面只有"一个输入框"，这份白名单就是"输入内容时去哪几列找"。
# 判据：列表上看得见 + 用户会记 + 是文本列（FK 用 __name/__code）。
# ⚠ 不放 DecimalField/IntegerField：icontains 在数字列上要么报错、
#   要么把 "50" 匹配成 "500"。
PRODUCT_SEARCH_FIELDS = {
    "code": ("code", "产品编码"),
    "name": ("name", "产品名称"),
    "spec": ("spec", "规格"),
}
MACHINE_SEARCH_FIELDS = {
    "code": ("code", "机台编码"),
    "name": ("name", "机台名称"),
    "machine_type": ("machine_type", "设备类型"),
}
# 路线加了产品：列表上有「产品」列，而用户经常是"拿着产品找路线"。
# ⚠ 只放 `product__name`，**不放** `product__code`（2026-10-26 全站审计）：
#   路线列表的「产品」列渲染的是产品名称，编码在界面上看不见 ——
#   而看不见的列参与匹配 = 用户搜到了"页面上找不到依据"的行。
#   判据见 common/search.py 模块头：**白名单里每一列都要在列表上看得见**。
ROUTE_SEARCH_FIELDS = {
    "code": ("code", "路线编码"),
    "name": ("name", "路线名称"),
    "product": ("product__name", "产品名称"),
}
# 组织架构那一组（org-units / positions / employees）不是通用列表页，
# 它们的前端是组织树 + 右侧明细（搜索框在明细上方），但搜索规则同源，
# 所以也走同一个 helper，只是不登记到 /common/search-fields/。
ORG_UNIT_SEARCH_FIELDS = {
    "name": ("name", "组织名称"),
    "code": ("code", "组织编码"),
    "leader": ("leader", "负责人"),
}
POSITION_SEARCH_FIELDS = {
    "name": ("name", "岗位名称"),
    "code": ("code", "岗位编码"),
    "org_unit": ("org_unit__name", "所属组织"),
}
EMPLOYEE_SEARCH_FIELDS = {
    "name": ("name", "姓名"),
    "employee_no": ("employee_no", "工号"),
    "phone": ("phone", "电话"),
    "email": ("email", "邮箱"),
}
# 产品分类 / 计量单位用的旧接口（/mdm/enums）返回的是**内存里的行**，
# 没有 ORM 可查，所以用 apply_search_rows（它按行字典的键过滤）。
ENUM_ROW_SEARCH_FIELDS = {
    "code": ("code", "编码"),
    "label": ("label", "名称"),
}


class ProductViewSet(viewsets.ModelViewSet):
    """产品档案 CRUD。

    ⚠ 从 2026-10-18 起，`Product` 里**还有半成品**（BOM 树的上游，见
    `report/bom_tree_contract.md`）。所以列表**默认只返回成品**：
    不这样做的后果不是"多几行"，而是 `/mdm/choices` 的 500 条护栏会被
    半成品挤满 —— 前端下拉里突然没有立体袋了，而所有人都会去查"下拉框"
    而不是查数据量（契约 §9 R4）。要看全部传 `?type=all`。
    """
    serializer_class = ProductSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        repo = ProductRepo()
        cat = self.request.query_params.get("category", "")
        ws = self.request.query_params.get("workshop", "")
        ptype = self.request.query_params.get("type", "")
        # 搜索（关键字 / 指定字段 / 主键 ID）走 common.search，字段见
        # PRODUCT_SEARCH_FIELDS：原来是 repo.list() 里对 code/name/spec 做
        # icontains，现在换成同一组字段 + 支持按 ID 精确搜。
        qs, _ = apply_search(repo.qs().annotate(
            _has_bom_header=Exists(BomHeader.objects.filter(product_id=OuterRef("pk"))),
            _has_bom_lines=Exists(Bom.objects.filter(header__product_id=OuterRef("pk"), parent__isnull=False)),
        ), self.request, PRODUCT_SEARCH_FIELDS)
        # 排序与原来的 repo.list(..., ["code"]) 完全一致 ——
        # 换了取数写法但**不动排序**，否则分页顺序会跟着变。
        qs = qs.order_by("code")
        if cat:
            qs = qs.filter(category=cat)
        if ws:
            qs = qs.filter(workshop=ws)
        # type=all 才给全部；type=semi / type=finished 精确筛；不传 = 只要成品
        #
        # ⚠ **只对 list 生效**（2026-10-27 修）：`get_queryset` 同时给 detail 用，
        # 默认过滤成品会让 `/products/{原料档案id}/` 直接 404 ——
        # 于是原料/包材的档案**改不了**（改名、改单价全 404），
        # 而「物料信息」页恰恰要靠它维护那 12 条原料档案。
        # list 的顾虑（半成品挤满 /mdm/choices、下拉里找不到立体袋）与 detail 无关：
        # detail 是按主键精确定位，不存在"被挤满"。
        if self.action == "list":
            if ptype == "all":
                pass
            elif ptype:
                qs = qs.filter(product_type=ptype)
            else:
                qs = qs.filter(product_type=ProductType.FINISHED)
        return qs


class MachineViewSet(viewsets.ModelViewSet):
    """机台 CRUD"""
    serializer_class = MachineSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        repo = MachineRepo()
        ws = self.request.query_params.get("workshop", "")
        st = self.request.query_params.get("status", "")
        # select_related("space_zone")：序列化器要输出 space_zone_code，
        # 不预取会变成"每台机一条 SQL"（分页 20 条 = 20 条额外查询）
        qs, _ = apply_search(repo.qs(), self.request, MACHINE_SEARCH_FIELDS)
        qs = qs.order_by("code").select_related("space_zone")
        if ws:
            qs = qs.filter(workshop=ws)
        if st:
            qs = qs.filter(status=st)
        return qs

    @action(detail=False, methods=["get"], url_path="all")
    def all_machines(self, request):
        """**不分页**的全量机台（含平面坐标），给数字孪生大屏用。

        为什么单独开一个端点
        ------------------
        大屏要一次画出整个车间，分页对它没有意义：DRF 默认 20/页，
        130 台机台要发 7 个请求，而大屏是 30 秒轮询一次 ——
        每轮 7 个请求 × N 块屏，纯属浪费，而且 7 次响应之间数据可能不一致
        （画出来会出现"同一时刻两个车间状态对不上"）。

        代价：一次返回约 30KB。对大屏（有线内网、单机）可以接受；
        **移动端/列表页不要用这个端点**，那是分页的活。

        仍然过车间数据范围（scoped）：车间主任只看得到自己车间的机台 ——
        大屏也一样，不能因为"要全量"就绕过权限。
        """
        qs = scoped(Machine, "workshop").select_related("space_zone") \
            .order_by("workshop", "code")
        ws = request.query_params.get("workshop", "")
        if ws:
            qs = qs.filter(workshop=ws)
        return Response(MachineSerializer(qs, many=True).data)


class BomViewSet(viewsets.ModelViewSet):
    def perform_destroy(self, instance):
        from django.db import transaction
        with transaction.atomic():
            header=BomHeader.objects.select_for_update().get(pk=instance.header_id)
            if header.status==BomStatus.AUDITED or header.production_orders.exists() or header.lines.filter(issue_lines__isnull=False).exists():
                raise ValidationError('已审核或已投产的BOM不能删除行，请复制为新版本后调整')
            instance.delete()

    """BOM 物料清单。

    说明：BOM 自身没有 workshop 字段，可见性取决于所属产品 ——
    所以 scoped 用 product__workshop，与产品档案、工艺路线同一口径，
    避免出现"产品看不到、它的 BOM 却看得到"的两套口径。

    写入：**全字段只读**（`BomSerializer.WRITABLE_FIELDS = frozenset()`）。
    契约 §0.4 实测那个"唯一写入口" `PUT /products/{id}/bom/` 从来没有实现过，
    本轮 P2 裁决也不做 —— 所以 BOM 只能由 seed / admin 写。
    """

    serializer_class = BomSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def get_queryset(self):
        # select_related("material")：序列化器要输出 material 这一列，
        # 不预取会变成"每行一条 SQL"（分页 20 条 = 20 条额外查询）。
        qs = (scoped(Bom, "product__workshop")
              .select_related("product", "parent", "material"))
        pid = self.request.query_params.get("product", "")
        if pid:
            qs = qs.filter(product_id=pid)
        return qs.order_by("level", "id")

    def create(self, request, *args, **kwargs):
        """BOM 行**不提供 POST**（返回 405，而不是让它撞 409）。

        为什么不做成"能建"：一行 BOM 必须 `product` / `parent` / `level` / `path`
        成套成立，而 `level` / `path` 是**派生值**。让客户端逐个字段拼，
        等于把"整棵树的层级"交给前端算 —— 算错不报错，只是树塌了。
        结构调整的正确做法是"删一行 + 加一行"，由 service/admin 侧成套写入。

        为什么返回 405 而不是交给 ORM 报 IntegrityError：后者会被中间件统一
        映射成 409「数据已存在或正在被使用」—— 用户看到"这行重复了"，
        实际是"这个端点根本不支持新建"。这正是本项目反复踩的那类误导。
        """
        return Response(
            {"detail": "BOM 行不支持直接新建。请在 BOM 树上新增子件，"
                       "或删除该行后重新添加（结构调整要成套计算层级）。"},
            status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def list(self, request, *args, **kwargs):
        """列表固定返回**分页信封**；``?all`` 一律 400（不是"忽略"）。

        为什么没有 `?all=1`（它一度被加过，本轮删掉）
        ------------------------------------------
        这个参数的唯一消费者是"页内平表"，而产品档案页 Block C 已改回
        复用 BOM 树浮层（一套渲染）—— 参数没有消费者了。
        **"为将来保留"是所有死代码的出生证明**：写不出"触发条件 + 到时谁来加"
        的不做机制，就该删。

        为什么传了 `all` 要 400 而不是静默忽略
        --------------------------------------
        忽略的话，调用方以为拿到的是"全部行"，实际拿到第 1 页（20 行），
        于是渲染半棵树 —— 而"这个产品没配 BOM"是**真实存在**的常态
        （32/40 个产品确实没配），半棵树的界面和真实情况**完全同形**，
        没人会怀疑接口。本项目的既有口径也是如此：`boms/tree/?product=`
        返回 400 而不是忽略。

        保住的通用规则（约束所有带参数的端点）：**形状是契约，分页是参数。**
        将来谁要加"不分页"，`count/next/previous/results` 的信封不许变 ——
        前端漏写 `Array.isArray(d) ? d : d.results` 就是空树。
        """
        if "all" in request.query_params:
            return Response(
                {"detail": "不支持 ?all 参数：本接口固定返回分页信封"
                           "（count/next/previous/results）。"
                           "要一次取整棵 BOM 树请用 GET /api/v1/mdm/boms/tree/。"},
                status=status.HTTP_400_BAD_REQUEST)
        return super().list(request, *args, **kwargs)

    @action(detail=False, methods=["get"], url_path="tree")
    def tree(self, request):
        """整棵 BOM 树：成品袋 → 成品 → 半成品 → 原料（一次全量）。

        契约：``report/bom_tree_contract.md`` §3。构建逻辑在 ``mdm/bom_tree.py``，
        这里只做三件事：拿内容哈希 → 判 304 → 组装响应头。

        为什么 ETag 是 ``revision + 权限域哈希``
        --------------------------------------
        这棵树**按人不同**（车间用户只看到自己车间的产品枝），
        所以缓存必须按人分离。少了权限域哈希，车间主任会拿到管理层的树
        —— 那不是"多看了点数据"，而是他认为"全厂只有 3 个成品"。

        为什么 304 时**不构造 body**：304 的全部价值就是"不序列化、不传输"。
        先算哈希再决定要不要组装，顺序反了就白做。

        为什么 ``Cache-Control: private, no-cache``（不是 no-store）：
        no-store 会让浏览器根本不存响应，``If-None-Match`` 就永远不会发出，
        304 一次都不会发生（空间树同款）。
        """
        from mdm.bom_tree import build_payload, etag_hit, _scope_tag

        # ⚠ `?product=` **不支持**，而且必须显式拒绝（不能静默忽略）。
        #
        # 契约 §3.1 只定义"一棵总树"，没有按产品取子树的端点。如果放任参数
        # 传进来被忽略，调用方会以为"按产品过滤了、省了传输量" —— 实际每次
        # 都拉全量（今天 16KB 看不出，40 个产品时就是 20KB×N）。
        # 这与本项目"200 但字段没生效"是同一类失败：**看起来成功，实际没做**。
        #
        # 前端已选择"一次全量 + 本地按 product 节点切子树"，那条路不需要这个参数。
        product_param = request.query_params.get("product")
        if product_param:
            return Response(
                {"detail": "本接口不支持 ?product=：返回的是**整棵树**（一棵总树，"
                           "契约 §3.1）。请在前端按 product 节点本地切子树，"
                           "不要用这个参数 —— 传了也不会过滤。"},
                status=400)

        include_semi = request.query_params.get("include_semi", "0")
        if include_semi not in ("0", "1"):
            return Response({"detail": "半成品选项只能为 0 或 1。"}, status=400)
        payload = build_payload(include_semi=include_semi == "1")
        etag = '"%s.%s"' % (payload["revision"], _scope_tag())
        headers = {
            "ETag": etag,
            "Cache-Control": "private, no-cache",
            # 鉴权靠 session cookie，响应体又按人不同；少了这个头，
            # 中间层会把 A 的树发给 B
            "Vary": "Cookie",
        }
        if etag_hit(request, etag):
            return Response(status=304, headers=headers)

        payload["as_of"] = timezone.localtime().isoformat(timespec="seconds")
        return Response(payload, headers=headers)


# ⚠ 分页陷阱：`mdm/*` 这一族**不认 `page_size` 参数**（就近提醒，别再踩）
# ---------------------------------------------------------------------------
# 本文件的列表端点走 DRF 默认的 `PageNumberPagination`（`config/settings.py` 里
# `PAGE_SIZE: 20`），而**没有配 `page_size_query_param`** —— 于是 `?page_size=200`
# 被**静默忽略**：不报错、不降级、也 不提示，永远只给 20 条。
# 实测：`/api/v1/mdm/routes/?page_size=200` → `count=39, results=20, next=true`。
#
# 两条后果，都真实发生过：
#   1. 拿它做"全量扫描"的脚本会**只看到前 20 条**，而结论看起来完全正常
#      （比如"39 条路线里 20 条有图"——分母悄悄变成了 20）；
#   2. 判断"是否取完"的唯一依据是响应里的 **`next == null`**，不是条数、不是 `count`。
#
# 对照（别把这条当成"全站都这样"去改本来没坏的地方）：
#   · `twin/*` 是**自定义**分页信封 `{total, items}`，`page_size` 生效（实测 135/135）；
#   · `twin/nodes/` 认参数但另有 200 硬上限，那是另一件事。
# 需要全量数据：翻页循环，或在后端脚本里直接走 ORM（`Model.objects.all()`）。
def _require_editable_route(route):
    """已固定的工艺版本不能再修改业务内容。"""
    from mes.models import FrozenRouteStep

    if route.production_plans.filter(state="confirmed").exists():
        raise ValidationError({"detail": "该路线已用于确认的生产方案，请复制新版本后修改。"})
    if FrozenRouteStep.objects.filter(step__route_id=route.pk).exists():
        raise ValidationError({"detail": "该版本已用于工单的固定工艺，请复制新版本后修改。"})


class ProcessRouteViewSet(viewsets.ModelViewSet):
    """工艺路线 CRUD"""
    serializer_class = ProcessRouteSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def perform_update(self, serializer):
        _require_editable_route(serializer.instance)
        serializer.save()

    @action(detail=True, methods=["post"], url_path="copy-version")
    def copy_version(self, request, pk=None):
        """复制路线和工序；新版本独立编辑，不改变既有工单。"""
        from django.db import transaction
        from mdm.models import ProcessStep

        with transaction.atomic():
            source = self.get_queryset().select_for_update().get(pk=self.get_object().pk)
            # SQLite 没有行级 select_for_update；先拿写锁，再生成编码和版本。
            ProcessRoute.objects.filter(pk=source.pk).update(is_active=source.is_active)
            for index in range(1, 10000):
                suffix = f"-COPY{index}"
                code = source.code[:64 - len(suffix)] + suffix
                version_suffix = f"-R{index}"
                version = source.version[:16 - len(version_suffix)] + version_suffix
                if (not ProcessRoute.objects.filter(code__iexact=code).exists()
                        and not ProcessRoute.objects.filter(product=source.product, version__iexact=version).exists()):
                    break
            else:
                raise ValidationError({"detail": "无法生成新版本编号，请先整理该产品的工艺版本。"})
            new_route = ProcessRoute.objects.create(
                code=code, name=source.name, product=source.product, version=version,
                category=source.category, remark=source.remark, is_active=True)
            step_fields = [field.attname for field in ProcessStep._meta.concrete_fields
                           if field.name not in {"id", "route", "created_at", "updated_at"}]
            mapping = {}
            for step in source.steps.order_by("seq", "pk"):
                new_step = ProcessStep.objects.create(route=new_route, **{
                    field: getattr(step, field) for field in step_fields})
                mapping[str(step.pk)] = str(new_step.pk)
            # 布局节点引用工序 ID；只复制能完整映射的有效布局。
            layout_copied = False
            if source.layout:
                from copy import deepcopy
                layout = deepcopy(source.layout)
                try:
                    for node in layout.get("nodes", []):
                        node["id"] = mapping[str(node["id"])]
                    for edge in layout.get("edges", []):
                        edge["source"] = mapping[str(edge["source"])]
                        edge["target"] = mapping[str(edge["target"])]
                    new_route.layout = validate_route_layout(layout)
                    new_route.save(update_fields=["layout", "updated_at"])
                    layout_copied = True
                except (KeyError, TypeError, ValidationError):
                    # 已失效的旧布局不应阻止复制工序，新路线自动生成布局。
                    pass
            payload = self.get_serializer(new_route).data
            payload["layout_reset"] = bool(source.layout and not layout_copied)
            return Response(payload, status=201)

    def perform_destroy(self, instance):
        """删路线前检查：还有工序就拒绝（A1/A5b）。

        ProcessStep.route 是 PROTECT —— 因为 DispatchList.step 引用了工序，
        删路线会连带删工序、进而让历史派工单的工序归属无处可指。
        停用路线请用 is_active=False，不要物理删除。
        """
        from django.db.models import ProtectedError

        try:
            instance.delete()
        except ProtectedError:
            raise ValidationError({
                "detail": "该工艺路线下还有工序，且可能被派工单引用，不能删除。"
                          "不再使用时请「停用」（is_active=False），保留历史追溯。"
            })

    def get_queryset(self):
        # 车间数据范围：ProcessRoute 自身没有 workshop 字段，可见性取决于
        # 它所属的产品。原来这里直接 ProcessRoute.objects.select_related("product")
        # **零过滤** —— 车间用户在工艺路线列表里能看到别车间产品的路线，
        # 与产品档案自身的可见性自相矛盾（产品看不到、路线却看得到）。
        # 改为按 product__workshop 走 common.scope.scoped()，与产品档案同一口径。
        qs = (scoped(ProcessRoute, "product__workshop")
              .select_related("product").prefetch_related("steps"))
        qs, _ = apply_search(qs, self.request, ROUTE_SEARCH_FIELDS)
        p = self.request.query_params
        pid = p.get("product", "")
        if pid:
            qs = qs.filter(product_id=pid)
        # 分类筛选（2026-10-27）。风格跟 product 一致：空值不过滤。
        # 为什么不校验取值是否合法：传个不存在的 code 只是筛出 0 条，
        # 报 400 反而让"前端下拉里的值与后端不同步"变成一个红色错误页，
        # 而列表空态本来就会说"没有符合条件的数据"。
        cat = p.get("category", "")
        if cat:
            qs = qs.filter(category=cat)
        return qs.order_by("code")

    # ---------- 画布布局（AntV X6 可视化编辑器）----------
    @action(detail=True, methods=["get", "put"])
    def layout(self, request, pk=None):
        """读取 / 保存这条工艺路线的画布布局。

        GET 自动生成
        ------------
        layout 为空时（从没保存过，或工序改动后被置空），
        按工序 seq 顺序**自动生成一条水平直线布局**并直接返回，
        前端一进来就能看到工序链，而不是白屏或降级成只读列表。

        为什么要自动生成而不是让前端自己排
        ------------------------------------
        前端确实有"无 layout 时用 steps 排一条直线"的兜底（app.js 的
        paintCanvas），但那只是**画在内存里**，用户点"保存"才落库。
        也就是说用户什么都没改就点保存，会存下一份布局 —— 这没问题。
        问题在于"自动排版"按钮与"保存"的语义容易打架。
        由后端生成一份确定的初始布局，两边行为就完全一致了。

        PUT 载荷（**与前端 app.js 的实际请求体对齐**）
        ---------------------------------------------
            {"nodes": [{"id": "17", "x": 60, "y": 120}, ...],
             "edges": [{"source": "17", "target": "18",
                        "sourcePort": "out", "targetPort": "in"}, ...],
             "names": {"17": "印刷", "18": "复合"}}

        为兼容历史调用方，仍接受 {"layout": {...}} 的嵌套写法。

        为什么单独开一个接口而不用 ModelViewSet 的 update
        ----------------------------------------------
        ProcessRoute 的字段全是"业务属性"（编码/版本/是否启用），
        layout 是**画布快照**，两者更新语义完全不同：
        如果走通用 update，前端就得把整条记录回传一次才能改布局 ——
        而 PUT 是全量覆盖语义，前端漏传一个字段就会被清空。
        独立接口只接受布局相关的键，天然是"只改布局"的语义。

        为什么校验必须在服务端
        ----------------------
        布局 JSON 由前端自由构造，直接入库的风险：
          - 连线指向不存在的节点 -> 前端 X6 加载时抛异常，画布整个白屏；
          - 节点数几万个 -> 单行数据几十 MB，列表页 select_related 时直接拖垮；
          - 传个字符串/数组 -> 后续所有读这个字段的地方都炸。
        所以这里把"结构对不对"卡住，返回 400 + 明确原因，
        前端弹提示，工程师不用去翻日志。
        """
        route = self.get_object()

        if request.method == "GET":
            layout = route.layout or build_default_layout(route)
            # nodes/edges 同时放在**顶层**：前端 buildCanvas 直接读
            # `d.nodes || d.edges`（app.js:2412），藏在 layout 里它会当成
            # "没有布局"而降级成只读列表 —— 这是双视图最常见的"图是空的"。
            payload = {
                "id": route.pk,
                "code": route.code,
                "nodes": layout.get("nodes") or [],
                "edges": layout.get("edges") or [],
                "layout": layout,
                "has_layout": route.layout is not None,
                "generated": route.layout is None,   # 本次是自动生成的
            }
            return Response(payload)

        # ---- PUT：校验并保存 ----
        body = request.data
        if not isinstance(body, dict):
            raise ValidationError({"layout": "请求体必须是 JSON 对象"})
        names = body.get("names")
        if isinstance(names, dict) and any(
                str(names.get(str(step.pk), "")).strip()
                and str(names[str(step.pk)]).strip() != step.name
                for step in route.steps.all()):
            _require_editable_route(route)
        # 兼容旧写法 {"layout": {...}}；新写法是顶层 nodes/edges
        if "layout" in body and isinstance(body["layout"], dict):
            incoming = body["layout"]
        else:
            incoming = {"nodes": body.get("nodes") or [],
                        "edges": body.get("edges") or []}

        layout = validate_route_layout(incoming)
        route.layout = layout
        # 只更新 layout 一个字段：这里绝不能用 save() 全量保存，
        # 免得并发编辑时把别人刚改的 version/is_active 覆盖回旧值。
        route.save(update_fields=["layout", "updated_at"])

        # ---- 处理 names：在画布里改了节点名 → 同步回工序名 ----
        renamed = apply_step_names(route, body.get("names"))

        node_count = len(layout.get("nodes") or [])
        edge_count = len(layout.get("edges") or [])
        return Response({
            "id": route.pk,
            "saved": True,
            "node_count": node_count,
            "edge_count": edge_count,
            "renamed": renamed,
        })


# ==================== 工序 ====================
# 重排时用的临时偏移量。
#
# 为什么需要它：ProcessStep 的 Meta.unique_together = [("route", "seq")]，
# 所以"把第 3 道工序改成 seq=2"在有 seq=2 已存在时会直接撞唯一键报错。
# 而**逐条 update 是绕不过去的**：无论按什么顺序更新，中间态总有两条
# 相同的 seq，唯一约束在那一刻就炸了。
# 解法是先整体搬到"没人用的号段"（seq + SEQ_TEMP_OFFSET），
# 一次性 bulk_update，再写回 1..N —— 中间态互不冲突。
#
# 偏移量取 10000：工序数量实际在 1~30 之间，10000 足够远；
# 又不会大到超出 PositiveSmallInteger(0~32767) 的范围。
SEQ_TEMP_OFFSET = 10000


class ProcessStepViewSet(viewsets.ModelViewSet):
    """单道工序的增删改（列表样式视图用）。

    列表/新建走 ``/routes/{route_id}/steps/``（父资源嵌套），
    改/删走 ``/steps/{pk}/``（单资源），这样前端"表格里改一行"
    只需要知道那一行的 id，不必再带路线 id。
    """

    serializer_class = ProcessStepSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def perform_create(self, serializer):
        route = serializer.validated_data.get("route")
        if route is None:
            raise ValidationError({"route": "请选择工艺路线。"})
        from common.scope import can_see_workshop
        if not self.request.user.is_superuser and not can_see_workshop(route.product.workshop):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("无权修改该产品的工艺路线。")
        _require_editable_route(route)
        serializer.save()

    def get_queryset(self):
        # 工序的可见性取决于所属路线的**产品车间**（ProcessRoute 自身无
        # workshop 字段），所以走关联路径。工单类接口已验证过这个模式。
        qs = ProcessStep.objects.select_related("route", "route__product")
        route_id = self.request.query_params.get("route", "")
        if route_id:
            qs = qs.filter(route_id=route_id)
        return qs.order_by("seq", "id")

    @action(detail=True, methods=["get"])
    def changes(self, request, pk=None):
        """这道工序的关键字段变更记录（最近 20 条，只读）。

        为什么不做成可编辑/可删除的资源：
        日志的用途是"出问题时回答是谁改的"。给了删除入口，它就只能证明
        "没人删过"，不能证明"没改过"——那等于没记。
        """
        step = self.get_object()
        rows = list(step.changes.all()[:20])
        return Response({"results": [{
            "id": c.pk,
            "field": c.field,
            "field_label": c.field_label or c.field,
            "old_value": c.old_value,
            "new_value": c.new_value,
            "operator": c.operator,
            "at": c.created_at.isoformat() if c.created_at else None,
        } for c in rows]})

    def _check_workshop_scope(self, instance):
        """车间受限用户只能改自己可见车间的工序。

        为什么读也要拦：scoped() 只管列表过滤，"改单条"接口如果不管，
        车间用户只要猜到/拿到别的车间的工序 id，PATCH 一下就能改 ——
        这就是典型的**行级越权**（IDOR）。
        """
        if instance is None:
            return
        user = self.request.user
        if user.is_superuser:
            return
        from common.scope import can_see_workshop

        if not can_see_workshop(instance.workshop):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(
                f"无权修改「{instance.get_workshop_display()}」的工序")

    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_workshop_scope(instance)
        _require_editable_route(instance.route)
        self._resolve_seq_conflict(request, instance)
        before = {"seq": instance.seq, "name": instance.name}
        res = super().partial_update(request, *args, **kwargs)
        # seq / name 变了 -> 画布的位置与标签不再可信（任务E）
        self._invalidate_if_structure_changed(instance, before)
        return res

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_workshop_scope(instance)
        _require_editable_route(instance.route)
        self._resolve_seq_conflict(request, instance)
        before = {"seq": instance.seq, "name": instance.name}
        res = super().update(request, *args, **kwargs)
        self._invalidate_if_structure_changed(instance, before)
        return res

    def _invalidate_if_structure_changed(self, instance, before):
        """只有 seq 或 name 真的变了才置空 layout。

        为什么只看这两个字段：改工时/车间/节拍并不影响画布的
        **位置与连线**，让用户每次改个数都要重画一次布局是纯粹的骚扰。
        而 seq 变了连线方向就反了、name 变了图上标签就旧了，这两种必须置空。

        ⚠ 为什么要**重新从库里读一遍**再比较
        ------------------------------------
        DRF 的 ``super().partial_update()`` 内部会**再调一次 get_object()**，
        它拿到的是另一个 Python 实例并在新实例上.save()。
        也就是说上面那个 ``instance`` 引用在super() 之后**仍然是旧值**，
        直接拿它和新值比会永远判定为"没变"，layout 就永远不会被置空
        （这是很容易写错且很难发现的坑：功能看起来正常，只是画布不刷新）。
        所以这里显式 refresh 一遍，用数据库里的真值比较。
        """
        instance.refresh_from_db()
        if (str(before["seq"]) != str(instance.seq)
                or str(before["name"]) != str(instance.name)):
            invalidate_layout(instance.route)

    def _resolve_seq_conflict(self, request, instance):
        """改了 seq 且与同路线已有工序重号时，给出可读的 400 而不是撞唯一键。

        为什么不在这里自动顺延
        ----------------------
        改seq 是**用户主动的排序意图**（比如把第 5 道提到第 2 位）。
        此刻正确做法是让用户用 /reorder/ 整体重排，而不是悄悄把它挪到
        第 6 位 —— 后者会让"我想插到第2位"变成"它跑到末尾了"，
        界面顺序和预期不符，比报错更难排查。
        """
        new_seq = request.data.get("seq")
        if new_seq is None or int(new_seq) == instance.seq:
            return
        if instance.route.steps.filter(seq=int(new_seq)).exclude(
                pk=instance.pk).exists():
            raise ValidationError(
                {"seq": f"该路线已有序号为 {int(new_seq)} 的工序。"
                        f"调整顺序请用 POST /routes/{instance.route_id}"
                        f"/steps/reorder/ 整体重排"})

    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        self._check_workshop_scope(instance)
        _require_editable_route(instance.route)
        # 尚未派工的工序也可能属于已冻结的执行路线；删除它会使后续
        # 按快照派工无法关联原工序。已派工的工序另有数据库外键保护。
        from mes.models import WorkOrder

        snapshots = (WorkOrder.objects.filter(route_id=instance.route_id)
                     .exclude(route_snapshot={})
                     .values_list('route_snapshot', flat=True))
        if any(any(str(step.get('id')) == str(instance.pk)
                   for step in (snapshot or {}).get('steps', []))
               for snapshot in snapshots):
            raise ValidationError({
                'detail': '该工序已用于工单的固定工艺，不能删除；请复制工艺路线后调整。'
            })
        # 删工序 = 路线结构变了，画布连线也不再准确
        route = instance.route
        res = super().destroy(request, *args, **kwargs)
        # 删工序 = 路线结构变了，画布连线也不再准确
        invalidate_layout(route)
        return res


class RouteStepViewSet(viewsets.ViewSet):
    """路线下的工序集合：列表 / 新建 / 重排。"""

    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def _route(self, pk):
        route = get_object_or_404(
            ProcessRoute.objects.select_related("product"), pk=pk)
        # 路线可见性同样取决于产品车间（车间用户别看别车间产品的路线）
        from common.scope import can_see_workshop

        user = self.request.user
        if not user.is_superuser and not can_see_workshop(
                route.product.workshop):
            from rest_framework.exceptions import PermissionDenied

            raise PermissionDenied(
                f"无权访问「{route.product.name}」的工艺路线"
                f"（属{route.product.get_workshop_display()}）")
        return route

    def list(self, request, route_pk=None):
        """该路线的工序，按 seq 升序（前端表格直接照这个顺序渲染）"""
        route = self._route(route_pk)
        steps = route.steps.order_by("seq", "id")
        return Response(ProcessStepSerializer(steps, many=True).data)

    def create(self, request, route_pk=None):
        """新增工序。seq 可省略 —— 由后端取当前最大值 +1。

        为什么不让前端自己算seq
        -----------------------
        前端算的话要"先取列表再数一遍"，而且两个用户同时新增会算出同一个
        seq 撞唯一键。放后端算则是在同一个事务里读 max 再写，
        仍然是 check-then-act（并发下可能撞），但配合下面的
        "撞了就退到 max+1 重试"可以覆盖绝大多数情况；
        真正的并发安全由事务 + 唯一约束兜底（撞了就报错，不会写脏数据）。
        """
        route = self._route(route_pk)
        _require_editable_route(route)
        data = request.data.copy() if hasattr(request.data, "copy") else dict(request.data)
        if not data.get("seq"):
            last = route.steps.order_by("-seq").values_list("seq", flat=True).first()
            seq = (last or 0) + 1
            # 撞上已占用的 seq（并发新增，或前端硬传了一个重复 seq）就顺延。
            # 与其让唯一约束直接 500（"UNIQUE constraint failed" 用户看不懂），
            # 不如在这里把它变成一次确定性的顺延。
            while route.steps.filter(seq=seq).exists():
                seq += 1
            data["seq"] = seq
        data["route"] = route.pk
        ser = ProcessStepSerializer(data=data, context={"request": request})
        ser.is_valid(raise_exception=True)
        step = ser.save()
        # 新增工序后画布要重新生成（少了一个节点）
        invalidate_layout(route)
        return Response(ProcessStepSerializer(step).data, status=201)

    # detail=False：URL 是 /routes/{id}/steps/reorder/，
    # 这里的 "id" 来自嵌套路由的 route_pk，**不需要** DRF 再插一个 {pk}。
    # 若写成 detail=True，DRF 会生成 /routes/{id}/steps/{pk}/reorder/ —— 与前端契约不符。
    @action(detail=False, methods=["post"], url_path="reorder")
    def reorder(self, request, route_pk=None):
        """按给定顺序重排工序：``{"ordered_ids": [3, 1, 2]}`` → seq 变成 1,2,3。

        返回重排后的完整工序列表（前端采信后端返回的 seq，不做本地乐观更新）。

        为什么必须"先加偏移再写回"：见 SEQ_TEMP_OFFSET 的注释。
        为什么必须严格校验 ordered_ids：工序是**有向无环图**，
        少一个 id 就意味着有一道工序会被静默丢掉，它的顺序就丢了 ——
        这类错误事后极难发现，所以宁可当场 400。
        """
        route = self._route(route_pk)

        _require_editable_route(route)

        ordered = request.data.get("ordered_ids")
        if not isinstance(ordered, list):
            raise ValidationError(
                {"ordered_ids": "请求体必须是 {\"ordered_ids\": [3, 1, 2]} 结构"})

        steps = list(route.steps.order_by("seq", "id"))
        existing = [s.pk for s in steps]

        # --- 校验 1：长度必须一致（少了说明前端拿的是脏数据）---
        if len(ordered) != len(existing):
            raise ValidationError(
                {"ordered_ids": f"工序数量不符：该路线有 {len(existing)} 道工序，"
                                f"但收到了 {len(ordered)} 个 id"})
        # --- 校验 2：集合必须完全一致（既不能多也不能少，也不能重复）---
        try:
            wanted = [int(x) for x in ordered]
        except (TypeError, ValueError):
            raise ValidationError({"ordered_ids": "ordered_ids 必须是工序 id 列表"})
        if len(set(wanted)) != len(wanted):
            raise ValidationError({"ordered_ids": "ordered_ids 中存在重复的工序 id"})
        if set(wanted) != set(existing):
            missing = set(existing) - set(wanted)
            unknown = set(wanted) - set(existing)
            detail = []
            if missing:
                detail.append(f"缺少工序 {sorted(missing)}")
            if unknown:
                detail.append(f"包含不存在的工序 {sorted(unknown)}")
            raise ValidationError(
                {"ordered_ids": "ordered_ids 与该路线的工序不匹配：" + "，".join(detail)})

        by_id = {s.pk: s for s in steps}

        # ===== 第一步：整体搬到临时号段，一次 bulk_update =====
        # 此时所有 seq 都 +10000，彼此不冲突，也不可能与别的路线冲突
        # （unique_together 是 (route, seq)，同路线内才唯一）。
        for s in steps:
            s.seq = s.seq + SEQ_TEMP_OFFSET
        ProcessStep.objects.bulk_update(steps, ["seq"])

        # ===== 第二步：按目标顺序写回 1..N =====
        for idx, step_pk in enumerate(wanted, start=1):
            by_id[step_pk].seq = idx
        ProcessStep.objects.bulk_update(
            [by_id[pk] for pk in wanted], ["seq"])

        # 顺序变了 -> 画布连线方向不再准确，置空让下次 GET 重新生成
        invalidate_layout(route)

        result = route.steps.order_by("seq", "id")
        return Response(ProcessStepSerializer(result, many=True).data)


def invalidate_layout(route):
    """把路线的画布布局置空（工序结构变了，连线/位置就不再可信）。

    为什么置空而不是"尽量修正"
    ----------------------
    工序增删改序之后，layout 里可能引用了已删除的工序 id、
    或者连线方向与新seq 相反。前端对"引用了不存在节点"有兜底
    （app.js 会重画成一条链），但对"方向反了"没有任何检测 ——
    图会看起来能点，但顺序是错的，比空白更糟。
    置空 = 明确告诉前端"重画"，前端本来就有 layoutStale 机制配合。
    """
    if route.layout is None:
        return
    route.layout = None
    route.save(update_fields=["layout", "updated_at"])


# ==================== 画布布局校验 ====================
# 画布最多允许的节点数。100 道工序的路线已经远超实际需要，
# 200 是"足够宽松 + 天然限制单行体积"的经验值。
MAX_LAYOUT_NODES = 200

# 自动生成直线布局时的节点尺寸与间距。
# 与前端 app.js 的 NODE_W/NODE_H/GAP_X 保持一致，
# 这样"后端自动生成"与"前端自动排版"落库后看起来完全一样。
NODE_W, NODE_H, GAP_X, GAP_Y = 168, 56, 90, 30
LAYOUT_ORIGIN_X, LAYOUT_ORIGIN_Y = 60, 120


def build_default_layout(route):
    """按工序 seq 顺序生成一条水平直线布局。

    ==================== 节点 id 规则（重要，改之前先读）====================
    节点 id 就是 **工序主键的字符串**，例如 "17"、"18"。

    为什么不是 "step-17" 这种带前缀的写法
    ------------------------------------
    前端从工序数据构造节点时用的是``String(s.id)``（app.js:2474），
    保存时也是 ``String(n.id)``（app.js:2857），即**纯数字字符串**。
    如果后端返回 "step-17"，前端拿自己的工序（id="17"）去匹配这些节点
    会**匹配不上**—— 同一个工序在图上出现两个节点，或工序直接从图上消失，
    而且不报任何错，只是"看起来不对"，极难排查。
    所以这里必须与前端保持一致：``id = str(step.pk)``。

    这个 id 还必须是**字符串**而非整数：X6 的节点 id 是字符串，
    连线的 source/target 也按字符串匹配，混用类型会连不上。
    """
    steps = list(route.steps.order_by("seq", "id"))
    nodes, edges = [], []
    for i, s in enumerate(steps):
        nodes.append({
            "id": str(s.pk),
            "x": LAYOUT_ORIGIN_X + i * (NODE_W + GAP_X),
            "y": LAYOUT_ORIGIN_Y,
            "label": s.name,
            "shape": "process-step",
        })
        # 连线：相邻两道工序之间一条边，形成一条链
        if i > 0:
            edges.append({
                "source": str(steps[i - 1].pk),
                "target": str(s.pk),
                "sourcePort": "out",
                "targetPort": "in",
            })
    return {"nodes": nodes, "edges": edges}


def apply_step_names(route, names):
    """按前端传来的 names 映射改工序名，返回被改的条数。

    names 形状：``{"17": "印刷", "18": "复合"}``（key 是工序 id 字符串）。

    三条规则（前端已定，不要改）：
      1. **只有出现在 names 里且值非空的工序才改名**；
      2. 值去掉首尾空白后为空 → **不改**（绝不能把工序名改成空串）；
      3. 改名要有 ``change_processroute`` 权限。

    为什么必须"空值不改"
    -------------------
    前端是``(this.canvas.steps||[]).forEach(s => names[s.id] = s.name)``
    无差别提交全部工序。如果用户在右侧面板把名字清空、还没改回来就点了保存，
    后端若无脑照抄，就会把工序名存成空串 —— 之后列表、画布、
    派工单的工序下拉框全都变成一个空白项，且**没有任何数据能把它找回来**。
    """
    if not names:
        return 0
    if not isinstance(names, dict):
        raise ValidationError({"names": "names 必须是 {\"工序id\": \"工序名\"} 对象"})

    max_len = ProcessStep._meta.get_field("name").max_length
    steps = {str(s.pk): s for s in route.steps.all()}

    changed = 0
    unmatched = []
    for raw_id, raw_name in names.items():
        # 纯数字字符串比较，不当整数解析（前端就是按字符串传的）
        sid = str(raw_id)
        if sid not in steps:
            # 对不上就报错，不要静默忽略。
            #
            # 为什么改：names 里的 id 来自前端刚拉到的工序列表，正常情况下
            # 一定能对上。对不上只可能是"前后端节点 id 规则不同步"或
            # "工序刚被别人删了"——这两种都是必须暴露的问题。
            # 静默忽略的后果是：改名全部不生效，接口却返回 200、
            # 前端还弹"保存成功"，用户以为名字改好了，刷新又变回去，
            # 这种 bug 极难排查。宁可报错让人立刻看到。
            unmatched.append(sid)
            continue
        if raw_name is None:
            continue
        new_name = str(raw_name).strip()
        if not new_name:
            continue                      # 规则 2：空名不改
        if len(new_name) > max_len:
            raise ValidationError(
                {"names": f"工序「{steps[sid].name}」的名称超长"
                          f"（{len(new_name)} 字），最多 {max_len} 字"})
        if new_name != steps[sid].name:
            steps[sid].name = new_name
            changed += 1

    if unmatched:
        raise ValidationError(
            {"names": f"names 里���工序 id 对不上：{unmatched}。"
                      f"该路线当前有工序 {sorted(steps.keys())}。"
                      f"请刷新页面后重试。"})
    if changed:
        ProcessStep.objects.bulk_update(
            [s for s in steps.values()], ["name"])
        # 名字变了，画布上的标签也过期了 → 让下次GET 重新生成
        route.layout = None
        route.save(update_fields=["layout", "updated_at"])
    return changed


def validate_route_layout(layout):
    """校验画布布局并返回规范化的结果，非法抛 ValidationError(400)。

    期望的形状（对应 AntV X6 的 graph.toJSON()）：
        {
          "nodes": [{"id": "17", "x": 100, "y": 200, ...}, ...],
          "edges": [{"source": "17", "target": "18"}, ...]
        }

    注意节点 id 是**工序主键的字符串**（"17"），不是 "step-17"，
    也不当整数解析 —— 与前端 app.js 的 ``String(s.id)`` 严格对齐，
    详见 build_default_layout 的说明。

    校验规则（每条都对应一种真实会出问题的前端 bug）：
      1. 必须是 dict            —— 传数组/字符串会让读方全部炸掉
      2. nodes/edges 必须是列表 —— "nodes": 12 这种常见手写错误
      3. 节点数 <= 200          —— 防止单行数据膨胀到几十 MB
      4. 每个节点必须有 id     —— 没有 id 的节点无法被边引用，是死数据
      5. 边两端必须存在于节点中 —— 否则 X6 加载时抛异常、画布白屏
    """
    if not isinstance(layout, dict):
        raise ValidationError(
            {"layout": "画布布局必须是对象（dict），不能是数组或字符串"})

    nodes = layout.get("nodes", [])
    edges = layout.get("edges", [])

    if not isinstance(nodes, list):
        raise ValidationError({"layout": "nodes 必须是列表"})
    if not isinstance(edges, list):
        raise ValidationError({"layout": "edges 必须是列表"})

    if len(nodes) > MAX_LAYOUT_NODES:
        raise ValidationError(
            {"layout": f"节点数 {len(nodes)} 超过上限 {MAX_LAYOUT_NODES}"})

    # ---- 收集节点 id，顺便查缺 id ----
    node_ids = set()
    for i, n in enumerate(nodes):
        if not isinstance(n, dict):
            raise ValidationError({"layout": f"第 {i + 1} 个节点不是对象"})
        nid = n.get("id")
        if nid is None or nid == "":
            raise ValidationError({"layout": f"第 {i + 1} 个节点缺少 id"})
        node_ids.add(str(nid))

    # ---- 边的两端必须落在节点集合里 ----
    for i, e in enumerate(edges):
        if not isinstance(e, dict):
            raise ValidationError({"layout": f"第 {i + 1} 条连线不是对象"})
        src = e.get("source")
        dst = e.get("target")
        if src is None or dst is None:
            raise ValidationError(
                {"layout": f"第 {i + 1} 条连线缺少 source 或 target"})
        if str(src) not in node_ids:
            raise ValidationError(
                {"layout": f"第 {i + 1} 条连线的起点 {src} 不在节点列表中"})
        if str(dst) not in node_ids:
            raise ValidationError(
                {"layout": f"第 {i + 1} 条连线的终点 {dst} 不在节点列表中"})

    return layout


# ==================== 组态图（按工艺路线自动生成，M0） ====================
#
# 「组态图」和上面那个 `ProcessRoute.layout`（工艺路线页的 X6 双视图）
# **不是一个产物**，两者互不影响：
#   · layout 是**手画画布**：一个人在白纸上摆工序，位置是操作者的意图，落库；
#   · 组态图是**派生图**：以路线工序为骨架、按车间分泳道，位置全由本函数算出来，
#     机台位置/数量来自 `Machine` 主数据，图自己**不存**任何机台坐标。
# 所以本函数**既不读也不写** `layout`，也不改它 —— 合并两者会让"手工布局"
# 和"自动重算"争夺同一份坐标，而争的那天没有任何地方会报错。
#
# ## 为什么生成接口是只读 GET，没有"保存"这一步
#
# 生成结果**不落库**：它完全由主数据推导出来，同一份数据每次都必须得到同一份结果。
# 前端拿到后自己改位置、改样式，改完存进 `TwinSceneDraft.document['process']`
# （那份才是人改过的产物，随场景一起发布）。
#
# ## 确定性约定（同一条路线、同一份数据 → 响应 JSON 逐字节相同）
#
# 前端保存时按 **节点 id** 把拖动后的位置对回节点，所以 id 必须稳定；
# 而"每次刷新位置都变一点"会让用户以为图在自己动。因此本函数里：
#   · 所有列表都显式排序（泳道按该道最小 seq、工序按 seq、机台按 code）；
#   · 不依赖 dict/set 的迭代顺序、不用随机数、不读当前时间；
# 测试里用「调两次 + 比较 json.dumps 字符串」直接钉住这件事，
# 见 `mdm/tests_config_graph.py::test_two_complete_routes_are_deterministic`。

#: 该接口返回的图形单位。**像素，不是米** —— 组态图是 2D 示意图，
#: 与 3D 画布（本地米制）之间没有换算关系，混用会让"图上 200 宽"变成"现场 200 米"。
CONFIG_GRAPH_UNIT = "px"


def route_chain_ok(route):
    """复用路线接口的工序配置状态。"""
    return ProcessRouteSerializer.get_chain_ok(ProcessRouteSerializer(), route)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def route_config_graph(request, pk):
    """按一条工艺路线生成「组态图」骨架（只读、确定性、不落库）。

    返回结构见 `CONFIG_GRAPH_UNIT` 上方注释；字段清单被
    `twin/process.py::validate_process` 用白名单镜像住 ——
    **改这里的字段就要同时改那份白名单**，否则前端保存时会 400。

    本轮新增 ``rank``（该工序在**整条路线**上的 0-based 序号，即列号）：
    工序节点、机台池节点、泳道都带它，且工序的 ``x = rank * (W + GAP)``
    （原来是泳道内下标）。动机与取舍写在函数体内那段
    「为什么节点的 x 改成 rank * (W + GAP)」里，**先读那段再改坐标**。
    """
    # ---------------- 车间范围收口（第一层：整条路线能不能看）----------------
    # ProcessRoute 自身没有 workshop 字段，可见性取决于它所属的产品 ——
    # 与 `ProcessRouteViewSet.get_queryset` 完全同一个口径（product__workshop）。
    # 不用 404 之外的表达：越权要表现得和"不存在"一模一样，否则路线编码本身
    # 就成了一条信息泄露（能不能猜中，就知道全厂有哪些路线）。
    route = get_object_or_404(scoped(ProcessRoute, "product__workshop"), pk=pk)

    warnings = []
    steps = list(route.steps
                 .select_related("operation", "default_machine")
                 .order_by("seq", "pk"))

    # ---------------- 车间范围收口（第二层：哪些泳道能看）----------------
    # 第一层收的是"产品归属车间"。但同一条路线会跨车间（制布→凹印→淋膜→制袋），
    # 所以车间用户在这里还要再收一次：**看不到别车间的泳道**。
    #
    # 为什么把被挡掉的工序和它的边一起删掉，而不是画成灰节点：
    # 灰节点等于把别车间的工序名、顺序、机台数都露出来了，
    # 与"车间主任只看本车间"的数据隔离直接矛盾。
    # 代价是本车间的工序可能没有上游（图上是断头链）—— 这是隔离的应有之义，
    # 界面上用 meta.warnings 说清楚，比画一张"看着完整但其实缺工序"的图诚实。
    shops = visible_workshops()
    hidden_workshops = []
    if shops is not None:
        allowed, kept = set(shops), []
        for step in steps:
            workshop = step.workshop or ""
            # `workshop=""` 表示"还没归属车间"（全厂共用，见 common/scope.py 规则 R0）。
            # 它不属于任何车间，藏起来只会让车间用户看到一条凭空的断链，
            # 所以照旧显示在「未分车间」泳道里。
            if workshop and workshop not in allowed:
                hidden_workshops.append(workshop)
                continue
            kept.append(step)
        steps = kept
    hidden_workshops = sorted(set(hidden_workshops))
    if hidden_workshops:
        labels = "、".join(workshop_label(w) for w in hidden_workshops)
        warnings.append(
            f"已按车间数据范围隐藏 {len(hidden_workshops)} 个泳道（{labels}）："
            f"图上只有你可见车间的工序，工序链可能是断开的")

    # ---------------- rank（列号）= 工序在**整条路线**上的 0-based 序号 ----------------
    # 用 enumerate 的下标，而不是 `step.seq - 1`：seq 允许跳号（历史数据里有
    # 10/20/30 这种，也允许删掉中间的工序），跳号的 seq 直接当列号会在图上留空白列，
    # 一条 5 道工序的路线排出 30 列宽，横向一眼看不到头。
    # `steps` 此刻已按 `(seq, pk)` 排好序，且**已按车间范围过滤** ——
    # 所以车间用户拿到的 rank 是"他能看见的那部分"的连续序号，
    # 与纵向位置（泳道 index）同一个口径：过滤后重新排，不沿用过滤前的道号/列号。
    # 否则车间用户会看到图从屏幕中间开始、上面空一块、左边空几列
    # （见下面「只剩一条泳道时它必须是 index 0」那段取舍）。
    step_rank = {step.pk: index for index, step in enumerate(steps)}

    # 最后一个工序列号 = 工序占用的最右一列。机台节点排在它**右侧**的独立列带里
    # （`(max_step_rank + 1 + slot)`），这样任何一步 → 它绑的机台都是**朝右**的箭头。
    # 空路线时取 -1（下面没有工序就不会有 assign 边，这个值用不上，
    # 但保持"最大列号"的语义、不让它变成 None 去参与算术）。
    max_step_rank = max(step_rank.values()) if step_rank else -1

    # ## 为什么节点的 x 改成 `rank * (W + GAP)`（不再是**泳道内**下标）
    #
    # 原来泳道内每道工序从 x=0 开始向右排（index 是泳道内下标），于是**每条泳道都从
    # 第 0 列重新开始数**。这在单泳道路线上看不出来，跨泳道就出两种毛病：
    #   1. **箭头向左回退**：某道工序是所在泳道的第 3 个（x=516），下一道工序是
    #      另一条泳道的第 1 个（x=0）—— 物料边从右往左画回去，读起来像"倒序做了两步"。
    #      实测 route 9（seq 1/2 制布提手在 fabric，seq 3 凹印在 print，
    #      seq 4/5 制袋质检在 bag）上，seq 2 → seq 3 就是这种回头箭头：
    #        旧：提手 x=258 → 凹印 x=0    （Δx = -258，往回走一格）
    #        新：提手 x=258 → 凹印 x=516  （Δx = +258，跟其它每一条边同斜率）
    #      同一条路线上其余几道工序的 x 也一起变了（各自独占一列）：
    #        制布 0→0、凹印 0→516、制袋 0→774、质检入库 258→1032。
    #   2. **斜率各不相同**：跨泳道时 Δx 可能是 -258、0、+516、+774……
    #      每条边倾角都不一样，眼睛没法顺着一条流线看下去。
    # 改用全局 rank 当列号之后：rank 沿工序链**严格递增 1**，跨泳道时
    # Δx 恒为一个列宽（W+GAP=258）、Δy 恒为一个泳道节距（LANE_H，现 152）——
    # **每一条物料边都是同一个斜率的"右下"线，永远不会朝左回退**。
    # 判据是"图不许说假话"：横向位置只能编码工艺先后，不能编码"这道是它所在泳道的第几个"。
    #
    # ⚠ 注意这里**不是**"改成竖直向下"：相邻两道工序的 rank 相差 1，
    #   列号必然不同，边一定是斜的。要竖直就得让同列放多道工序（分层布局），
    #   那是 M1 的事，本轮只做"列对齐 + 不回退"。

    # ---------------- 可用机台池（一次查询，按车间分组）----------------
    # 可用口径**复用排产候选池**那一份（`mes/views.py` 的 SCHEDULABLE_MACHINE_STATUS
    # = running / standby），不在这里再写一遍状态列表：
    # 两份清单一旦分叉，组态图上写着"N 台可用"而排产只认更少的台数，
    # 现场就会照着图问"剩下那些呢" —— 而两个数都是系统给的。
    #
    # 为什么在函数内 import：mdm 是基础数据层，mes 反过来依赖 mdm。
    # 顶层 import 会把这条依赖倒过来（并可能在启动期形成循环 import），
    # 放在函数内则只在真正调用时解析，且此时 settings/apps 早已就绪。
    from mes.views import SCHEDULABLE_MACHINE_STATUS

    machines_by_workshop = {}
    for machine in (Machine.objects
                    .filter(status__in=SCHEDULABLE_MACHINE_STATUS)
                    .order_by("code")):          # code 字典序：池里的机台列表要稳定
        machines_by_workshop.setdefault(machine.workshop, []).append(machine)

    # ---------------- 常量：只在这里定义一处 ----------------
    # W（节点宽）**必须等于前端 `app.js:665` 的 NODE_W=200**：
    # 两边不一致时，自动布局算出的位置与前端手工摆放的坐标会差一个 GAP，
    # 用户看到的是"拖动一下节点就跳一下"，而且没有任何报错。
    # 改这里必须同步改前端，反之亦然。
    #
    # 顺带记一笔已知不一致（本轮**不动**）：`mdm/views.py` 里老的工序流程画布
    # 用的 `NODE_W=168`（见上方 `LAYOUT_ORIGIN_X` 附近的常量），与前端 200 不符 ——
    # 那是既有缺陷，属于另一个产物（`ProcessRoute.layout`），
    # 不在本次"组态图"范围内，改了会牵连老画布的坐标。
    W, H, GAP, LANE_H = 200, 64, 58, 152
    #: 池节点（及机台节点）在本泳道里的纵向偏移：紧贴工序节点这一行下面。
    #: 64 + 32 = 96，与规格给的样例一致。
    #:
    #: ⚠ `LANE_H` 由 140 改成 **152** = 池底 144 + 8px 呼吸。
    #: 这一改**修掉的是两处"内容被带沿切掉"，不是一处** —— 只写"修了池底下溢"
    #: 会让下一个人以为还有一处没修：
    #:   a) **有池道**：池底 144 > 节距 140 → 带子压到下一条带子上 4px
    #:      （"池底越过带底 2px"，即池子卡片下沿露出带子外 2px）；
    #:   b) **无池道**：带子上沿被中缝切进内容 **2px**（pitch=140 时 `padTop = 12−14 = −2`），
    #:      即那条道的工序卡片**顶边**露出带子外 2px。
    #:   152 之后两者都是 **+4**：`(152−144)/2 = 4`、`12 − (144+24−152)/2 = 12−8 = 4`。
    #: 为什么必须改根因，而不是让每个消费者各自兜底：
    #:   · 前端编辑器 `static/js/scene_process.js` 写了一段"中缝切分"，
    #:     把两条带子在重叠中线劈开，把那 4px 吸收掉；
    #:   · 新做的大屏拓扑 `twin_topology.js` 没有那段，它选择**报警**
    #:     （端到端首次上屏时 route 9 上常驻黄条"车间分带重叠 2 处"）。
    #:     ⚠ 但**那条黄条不能当本缺陷的证据**：它当时按"画出来的带子（含 padding）"判重叠，
    #:     而 padding 不是邻里感知的 —— 即使节距改成 152 它照样会报。
    #:     它已改成按**内容区间**判（`345e9d7`）；报过的处数我未核对，见下面「重叠 N 处」那段。
    #:     所以："**黄条消失**"不等于"改节距修好了告警"，实际是**判据换了**。
    #:     记这一笔是因为"结论对、判据错"最危险：它当时报了，而且恰好有真问题，
    #:     于是没人会去查判据本身 —— 换一份健康数据它就会误报。
    #:   · 于是同一个布局缺陷，两个消费者各写一份补偿，第三个消费者只能报警 ——
    #:     这正是我们在图层校验上刚收口掉的那类分叉。
    #: 判据：**布局常量不该让每个消费者都去补偿它。**
    #: 连带影响（不加高、不改宽，只调节距）：
    #:   · `96 / 48` 没动 → **内容高**不变：有池 144（= 96+48）、无池 64（= 工序行高 H）。
    #:     ⚠ **"内容高与节距无关" ≠ "带高与节距无关"**（这里原先写成后者，是错的）：
    #:       带高 = 内容高 + 前后留白，而留白由前端"固定 pad 12 + 中缝切分"算出，
    #:       切分位置随节距走 → **带高随节距变**。
    #:       前端实测（route 9，图内单位，**三条道都带池**）：节距 140 → 152 时，
    #:       fabric/bag 154 → **160**、中道 print 140 → **152**（两头都被中缝切）。
    #:       这条**不是我在本层量的**（后端看不见浏览器几何），只作参考；
    #:       **改节距必须让前端重测带高，任何一组旧数都不能当判据。**
    #:   · ⚠ 我一度把上面那组"140 → 152"当成**无池道**的数，并据此判 `74` 作废 ——
    #:     **那是我读错**：print 道**有池**，`74` 其实是**无池道 pitch=140** 的实测值
    #:     （现 80，见下方带高段）。教训：引用别人的读数必须连**"他在什么几何下量的"**
    #:     一起抄 —— 至少要有"这条道有没有池、在首/中/末哪一位、量的是带子还是文字"；
    #:     **抄不全就不要引用**，否则同一个数会被套到另一档几何上。
    #:     所以：**任何一组带高数字都不能当判据**，判据只有"前端每次现量"，且引用时写明维度。
    #:   · 想自检"我标的是切过的带还是没切的"，只用这一个恒等式：
    #:     **未切分带高 = 内容高 + 2×LANE_PAD_Y** = 144+24 = **168**（有池）
    #:     / 64+24 = **88**（无池）。标注的区间跨度对不上 168 / 88，就是标注错了。
    #:   · 泳道竖排标签由前端每次现量带高决定，自动跟随，不用改；
    #:   · 编辑器的**中缝切分仍然会触发**（实测 route 9 上 2 次），因为前端
    #:     `LANE_PAD_Y = 12`（`scene_process.js:83`）：带子是"内容 ±12"，
    #:     **未切分带高** ≈ 144 + 24 = 168 > 节距 152，
    #:     相邻带子仍重叠 16px（= 2×12 − (152−144)）。**删它会让相邻带子叠出深色色块**。
    #:     切分把这段重叠**平分成每侧 4px**：池底→带底间距
    #:     **改前 −2px（越过带底）→ 改后 +4px**。
    #:     ⚠ 那个 4px **不是 pad 没算满**（pad 满额是 12）—— 是被切分吃掉之后每侧剩下的。
    #:       看到 4 就以为"pad 算错了"是最容易犯的误读。
    #:       它的前提是 `POOL_H=48` / `H=64` / `LANE_PAD_Y=12` 三者都不变；
    #:       算式就是 `(节距 − 内容高) / 2 = (152 − 144) / 2 = 4`
    #:       （twins 侧同一结论写在 `twin_topology.js` 的 buildLanes 注释里）。
    #:     ⚠ 别把"内容不越界"和"带子不重叠"当成一件事：
    #:       内容不越界靠**节距**（本条改动，已 0 条越界）；
    #:       带子不重叠靠**中缝切分**（或改前端的 pad），两者缺一不可。
    #:     **想让切分退役的唯一办法**：`pitch > 内容 + 2×pad = 144 + 24 = 168`。
    #:     本文件当前 152，是**故意**不退役它 —— 152 的 8px 呼吸被切分平分成每侧 4px，
    #:     接缝看得清；而加到 168 会让每条泳道白占 16px 纵向空间
    #:     （**56 条泳道** = 演示库 39 条路线扫出来的泳道总数，2026-10-29 全库扫描，
    #:      所以是 56×16 = 896px 的纵向浪费；这个 56 会随演示数据增加而变，别当常数）。
    #:
    #: ⚠ 关于"大屏报泳道重叠 N 处"这个数字 —— **不要拿它反推后端是否还错**：
    #:   · 大屏（`twin_topology.js`）早期按"**画出来的带**（含它自己的 pad）"判重叠，
    #:     而带的留白是渲染选择，于是**健康数据被报成坏数据**；
    #:   · 它已在 `345e9d7` 把判据换成**内容区间**（`laneIssues` 用 `minY/maxY`），
    #:     并把留白改成按邻居间距算 `clamp(⌊gap/2⌋, 2, 16)`（对 152 节距得 pad=4、
    #:     带高 152，两两相切）。所以**黄条消失是它换判据的结果，不是本节距改动的功劳**。
    #:   · 我见过的报数有两个且不同源：route 9 报过"2 处"，另有一版报过"9 处"
    #:     （据称 7 处来自某个 132px 缺带、2 处是重复覆盖）。**这两个数我未逐处核对**，
    #:     132px 缺带在当前 `twin_topology.js` 里也找不到（那个常量已不在）。
    #:     要复核请看 `345e9d7` 与 fv-screen-topo 的实测探针，**别据此判断后端对错**。
    #:   判据分工：后端只保证**内容不越界**（全库 56 条泳道 = 0 条）；
    #:   "带子看起来重不重叠"是渲染层的事，由它自己的判据负责说真话。
    #:     相关证据在 `static/smoke.test.js` 的第 ⑬ 组断言里（真浏览器读数
    #:     −12..148 / 148..300 / 300..460，其中 148 与 300 就是切出来的边界）。
    POOL_DY, POOL_H = 96, 48
    MAX_NODES = MAX_LAYOUT_NODES          # 200，与老画布同一个上限

    # 泳道纵向顺序 = 该泳道内**最小的 seq**（工艺实际先后）。
    #
    # 为什么不是 Workshop 枚举的定义顺序（第一版就是那么写的，实测读起来是错的）
    # --------------------------------------------------------------------
    # 枚举顺序看着"整齐、跨产品一致"，但一旦工艺顺序和枚举顺序不一致，
    # 图上的物料流就要**横穿一条无关泳道**再折回来。实测 route 9
    # （seq 1 制布/2 提手 = fabric，3 凹印 = print，4 制袋/5 质检 = bag）：
    #   · 按枚举顺序（fabric → bag → print）竖排 → 第 2 道泳道里放着 seq 3，
    #     箭头必须从第 1 道右端绕到第 3 道左端再回来，眼睛读成 1→2→4→5，然后倒回去做 3；
    #   · 按 min(seq)（fabric 1 → print 3 → bag 4）竖排 → 箭头单调向下，不用回折。
    # 这不是审美问题：**读错的顺序会变成排产/工艺评审时的错误认识**。
    # 跨产品一致的诉求靠"同一份 seq 数据"就满足了，不靠枚举顺序。
    #
    # 平局用枚举下标兜底（`unique_together (route, seq)` 保证不会平局，
    # 这一层只是"万一"时的确定性保险，绝不允许排序结果依赖 dict 迭代顺序）。
    lane_order = [choice.value for choice in Workshop] + [""]
    lane_rank = {code: index for index, code in enumerate(lane_order)}

    by_workshop = {}
    for step in steps:                        # steps 已按 (seq, pk) 排序
        by_workshop.setdefault(step.workshop or "", []).append(step)

    lanes, nodes, edges = [], [], []
    step_node_id = {}                         # step.pk -> 节点 id
    lane_y = {}                               # workshop -> 泳道 y
    machine_node_id = {}                      # machine.pk -> 节点 id（同一台机只画一次）
    machine_slot = {}                         # workshop -> 本泳道已放的机台节点数

    # 「未分车间」（workshop=''）与其它泳道**一视同仁**地按 min(seq) 排，**不强行垫底**。
    #
    # 为什么这条在"兜底桶恒排最后"和"图上不许有朝上的箭头"之间选了后者
    # ------------------------------------------------------------------
    # 这两条要求在一种真实情况下会互相打架：某道工序 **seq 在链中间、却没填车间**
    # （顺序 制布(fabric,1) → 提手(未填,2) → 淋膜(coating,3)）。
    #   · 若把「未分车间」强行垫底：提手落到最下面一道，于是
    #     制布(y=0) → 提手(y=3×节距) 向下，提手(y=3×节距) → 淋膜(y=1×节距) **向上回退**。
    #     （用"×节距"而不是写死像素：pitch 改过（140→152），写死的数会立刻过期，
    #      而这个例子要说明的是**道号差**，与具体节距无关。）
    #     图上就出现一条朝上的箭头 —— 那正是这次要修掉的"图在说假话"，
    #     只不过换了个触发条件（缺车间数据）而已。
    #   · 让它按 min(seq) 就位：箭头单调向下，图是**真的**；
    #     "这段还没归属车间"由 `warn=true` + meta.warnings 原文说明，不靠纵向位置表达。
    # 判据：纵向位置只能编码**工艺先后**这一件事；"数据缺口"是另一件事，
    # 用标记表达，不要把两个语义塞进同一个坐标里。
    # 顺带说明：实测演示库 39 条路线的空车间工序数为 0，所以这条改动对现有图没有影响；
    # 常见形态（占位工序「质检入库」排在末尾且没填车间）本来就会自然落到最后一道。
    present_lanes = sorted(
        by_workshop,
        key=lambda code: (min(step.seq for step in by_workshop[code]),
                          lane_rank[code]))

    for lane_index, workshop in enumerate(present_lanes):
        lane_steps = by_workshop[workshop]
        y = lane_index * LANE_H
        lane_y[workshop] = y
        pool = machines_by_workshop.get(workshop, []) if workshop else []
        # 本泳道里**最小的** rank = 这条泳道在横向上从哪一列开始。
        # 泳道自己不带"第几列"的概念（它的纵向位置才编码工艺先后），
        # 但前端要拿它对齐泳道的左边界/画泳道表头，所以给一个"最左边那一列"。
        # 用 min 而不是 lane_steps[0]：lane_steps 已按全局 seq 排好，第一个就是最小的，
        # 但这里显式用 min 表达意图 —— 排序口径将来一改，这句不会跟着变错。
        first_rank = min(step_rank[step.pk] for step in lane_steps)
        lane = {
            "workshop": workshop,
            # 本泳道最左边那一列的列号（= 该泳道内最小的 rank）。
            # 泳道级的 rank 只用于布局对齐，**不表示工艺先后**（那是 y 的事）。
            "rank": first_rank,
            # 「未分车间」的泳道**现在可能出现在中间**（按 min(seq) 就位，见上面那段
            # 取舍说明），所以 label 必须保留"第几道"这个位置信息 ——
            # 否则读者看到一条"未分车间"夹在两道正式车间之间，第一反应是
            # "这里漏了一道车间"，而不是"这道工序的车间没填"。
            #
            # 为什么是 12 个字（**不是文案偏好，但也**不是**竖排的判据**）
            # --------------------------------------------------------------
            # ⚠ 判据是**实测**，不是字数；而且**实测还必须量对对象** ——
            #   量的是"不设高度时的单列自然长度"（`getBoundingClientRect().height`），
            #   不是 `scrollHeight`/`clientHeight`。原因：真实泳道里那个 span 被 flex
            #   **拉伸到带子高度**，这两个值会恒等于带高，永远显示"刚好装满"。
            #   最小可验证形式（M1 改 pitch 后可直接拿来核对带高）：
            #     建一个 `width:26px`、**不设 height** 的容器 → 塞入 `.proc-lane-name`
            #     → 读 `getBoundingClientRect().height`。
            #   **别用「字数 × 平均字距」去推** —— 这条路我已经走错两次，两次都是假数：
            #     · 第一次按"20 字 / scrollHeight 199px"得 9.95px/字 → 说"余量 10px"；
            #     · 第二次按"纯汉字 12.83px/字" → 说"余量 0，临界值"。
            #   根因有两个，都很隐蔽：
            #     a) 那个元素被 flex **拉伸到带子高度**，于是 `scrollHeight` 恒等于
            #        `clientHeight` —— 它量不出"内容有多长"，看到的水远是"刚好装满"；
            #     b) `·`、空格、阿拉伯数字在 `writing-mode: vertical-rl` +
            #        `text-orientation: mixed` 下**侧倒排列**，纵向占位比汉字少，
            #        所以"混合串平均字距"必然偏小。
            #   用上面那个量法量出来的一张表（**2026-10-29 实测，pitch=152，字体相关**；
            #   fv-m1-canvas 真浏览器，图内坐标，量的是 lane cell 的 position()+size()，
            #   **不是** `getBoundingClientRect()` —— 两者差一个缩放系数，别混用）：
            #
            #   | 文本                                | 字数 | 单列自然长度 | 有池带 160px | 无池带 80px |
            #   | 制布车间 / 未分车间                   |  4  |   48.0px    | ✅ 余 112  | ✅ 余 32   |
            #   | 未分车间 · 第 2 道（= 本契约的 12 字）  | 12  |   96.0px    | ✅ 余 64   | ❌ 差 16   |
            #   | 未分车间 · 2 道                       | 10  |   86.7px    | ✅         | ❌ 差 6.7  |
            #
            #   ⚠ 旧表的 101.4px / 154px / 74px 是**更早一版布局的实测值**，都过期了
            #     （现在 96px / 168·160·152px / 80px）。这些数**随节距与字体变**，
            #     一律只能当样例、**不能当判据**；判据是前端每次现量
            #     （`needed > availablePx + 1`）。改节距不用改代码，但注释里的数字会过期。
            #
            #   **12 字不是像素上限，是约定**：按"纯汉字 ≈12.83px/字"粗估，
            #   160px 的带子约 12 字、168px 约 13 字（**估算、不当判据**；前端按现量比）；
            #   12 字选它是为了跨出口（悬停/导出/横向/告警）简短一致。
            #   唯一装不下的是**无池**那条道（本图最矮的带）：
            #   `needed 96 > 80 + 1`（上一条有池时的 80px）→ 前端**确实会退让**成「未分车间」
            #   （`degraded=true`）；即使它是首条、拿到未切的 88px，`96 > 88 + 1` 仍然退让 ——
            #   所以这条结论**不依赖它落在哪一位**。
            #   而**砍字救不了它**：退到 10 字仍有 86.7px、还差 6.7px；
            #   砍到能放下（≤6 字）就没有"第几道"了。
            #
            # 那 12 字为什么还要定死？它服务于**不依赖竖排高度**的那几个出口：
            #   悬停提示（`title`）、导出、横向布局、告警文案。
            #   ⚠ **不要在任何地方写"12 字正好能装进竖排泳道"** —— 那取决于字体、字号
            #   和测量方式；竖排能不能显示由前端实测决定（装不下就退化成
            #   车间名 + `title` + 黄条）。
            #
            # 带高由"这道有没有池节点"**和它与邻居的关系**共同决定 ——
            # 只有**内容高**是本文件的结构事实，带高还要算上前端 pad（`LANE_PAD_Y=12`，两侧）
            # 再经过中缝切分，所以同一档内容会给出几个不同的带高：
            #   · 有池：内容高 = 池 y 偏移 96 + 池高 48 = 144 → 未切分带高 = 144 + 24 = **168px**
            #     实测三形态（**pitch=152**）：上下都不被切 **168**、只有下沿被切 **160**、
            #     上下都切 **152**；route 9 上 fabric/bag = 160、中道 print = 152。
            #   · 无池：内容高 = 工序一行 64 → 未切分带高 = 64 + 24 = **88px**
            #     实测：**上一条是有池道**时被切成 **74(@140) / 80(@152)**（末位同值）；
            #     自己是首条、或上一条也是无池道时**不切**，恒 **88**（两档节距都是 88）。
            #     ⚠ 决定因素是"**上一条有没有池**"，**不是**"它在首/中/末哪一位"——
            #       末位若上一条有池照样是 74/80（实测 4 排布 × 2 节距 = 8 个读数）。
            #   ⚠ 旧注释写的"带高约 154 / 74px"：`154` 是 pitch=140 时有池道的实测值（已过期），
            #     `74` 是 **pitch=140 时无池道的实测值**（已过期，现 80）——
            #     **两个数都能解释，但都不能当判据**：改节距必须让前端重测。
            #
            # ✅ **可自检的算式**（不用重测就能判断"某个带高数字是否有可能是对的"）：
            #   依据前端源码：`scene_process.js:83` 的 `LANE_PAD_Y=12`、
            #   `:478-479` 的 `y0 = top-12 / y1 = bottom+12`、
            #   `:495-501` 的重叠切中缝（`seam = Math.round((prev.y1+cur.y0)/2)`）。
            #   ⚠ 那个 `Math.round` 意味着重叠为奇数时会有 ±0.5px 取整 ——
            #     所以别用这个算式去解释 1px 级别的差异。
            #   设本道内容高 `C`、上一道内容高 `C_prev`、节距 `P`、两端 pad `LANE_PAD_Y=12`：
            #     上沿重叠 = max(0, C_prev + 24 − P)   下沿重叠 = max(0, C + 24 − P)
            #     带高 = C + 24 − 上沿重叠/2 − 下沿重叠/2
            #            （**首道无上沿项、末道无下沿项**；中缝切在重叠区中点，各让一半）
            #   ⚠ 那两个 `max(0, …)` 不是装饰：**没有重叠的那条边压根不切**。
            #     少了它们就会像"按边界取中点"那样把每条边都当成被切 ——
            #     对无池道会算出 114 这种不存在的值（实测只有 74/80/88）。
            #
            #   八个实测点全部对得上（`C=144` 有池 / `C=64` 无池，前端真浏览器）：
            #   | 形态                        | 决定因素            | P=140          | P=152          |
            #   | 有池 · 首/末（只一侧被切）   | 下(或上)邻有池      | 168−14 = **154** | 168−8 = **160** |
            #   | 有池 · 中（两侧都被切）      | 上下邻都有池        | 168−14−14 = **140** | 168−8−8 = **152** |
            #   | 无池 · 上一条**有池**        | 位置无关（末位同值）| 88−14 = **74**  | 88−8 = **80**   |
            #   | 无池 · 首条 **或** 上一条无池 | 上沿不重叠 → 不切   | **88**          | **88**          |
            #   机制（fv 实测的 pad 分解）：无池道 `padBottom` **恒 12**（下沿从不被切，
            #   因为 `C+24=88 < P`），`padTop` = 12 / **−2**(@140) / **4**(@152) ——
            #   `−2` 意味着 pitch=140 时带子上沿**切进内容 2px**（与"池底越过带底 2px"同源），
            #   pitch=152 修好后变 +4。**独立变量是"上一条有没有池"，不是它在首/中/末哪一位**
            #   （末位若上一条有池，照样是 74/80 —— 这个直觉错了会推错一整列数）。
            #
            #   ⚠ 别用一个点上的观测写全域结论（我自己和 lead 各犯过一次）：
            #     lead 的 "带高 = 内容高 + 12 + (节距−内容高)/2" 只在**有池的首/末道**成立，
            #     代到 pitch140 就给出 158（实测 154）；
            #     而"按边界一律取中点"的写法会在**不重叠的那条边**上多切一次。
            #     通用式必须带 `max(0, …)`（或等价地"先判有没有重叠"）。
            #   判据仍是"前端现量"，这个算式只用来**证伪**一个可疑数字。
            #
            #   ⚠ **本式的适用边界（待验，不是"已验证适用"）**：
            #     推导时假定 `C` 只有两档 —— 有池 `96+48 = 144`、无池 `H = 64`，
            #     也就是"本道内容 = 工序行 + 机台池"这一种结构。
            #     若将来**机台节点的纵向范围超出池底**（`POOL_DY + POOL_H`，
            #     比如机台卡比池子高、或机台行排到池行下面），内容高 `C` 会 **> 144**，
            #     本式必须换新的 `C` 重算 —— **别拿 144 代进去**。
            #     这一条现在**没有任何数据能验证**：演示库 `ProcessStep.default_machine`
            #     绑定数 = 0 → 压根没有机台节点。所以标"待验"：
            #     等真有绑定数据、真有机台卡改变了带高，再回来把这条改成实测结论。
            #
            # ⚠ 改 `LANE_H`（pitch）时的联动清单 —— 写在这里就是因为
            #   改的人一定先改这个函数：
            #     1) 上面 `POOL_DY=96` / `POOL_H=48` 若不变，池与带高的推导关系不变；
            #     2) pitch ≥ 内容高（144）之后，**节点内容**不再下溢到下一道；
            #        但前端的**中缝切分仍是活代码**：它切的是"带子"，而带子 = 内容 ± LANE_PAD_Y(12)，
            #        带高 ≈168 > pitch 152 → 相邻带子仍重叠 16px。删掉会在接缝叠出深色色块。
            #        切分把重叠平分成每侧 4px → 池底→带底 改前 **−2px** → 改后 **+4px**
            #        （4px 不是 pad 满额 12，是被切分吃掉后的余量）。
            #        （实测 route 9：切分触发 2 次，边界 148 / 300；见 smoke 第 ⑬ 组断言）
            #        **不要**因为"内容不越界了"就删它 —— 两件事，缺一不可；
            #        想让它退役的唯一办法是 `pitch > 内容 + 2×pad = 168`，
            #        而本文件当前 152 是**故意**不退役（8px 呼吸被平分成每侧 4px，接缝看得清）；
            #     3) **内容高**与 pitch 无关（有池 96+48=144、无池 = 工序行 64）；
            #        但**带高随 pitch 变**（带 = 内容 + 前端 pad 12 两侧，切分位置随节距走）：
            #        实测 pitch 140→152 时，有池道 154→160、无池道 140→152。
            #        旧注释写的"`154 / 74` 与 pitch 无关、不需重量"是**错的**，已删。
            #        改 pitch **必须让前端重测带高**；只想自检标注对不对，用恒等式
            #        `未切分带高 = 内容高 + 2×12`（有池 168 / 无池 88）。
            #        只有改 `POOL_DY` / `POOL_H` / `H` 才需要重量"内容高"那一半；
            #     4) **泳道竖排标签不用改** —— 前端判据是每次现量带高，
            #        带高一变它自己跟着变；需要同步的只有"别处依赖这组常数的地方"。
            #     5) 判据：pitch 必须 ≥ 内容高（现在 152 ≥ 144），否则**每条带池的泳道
            #        都会压到下一条带子上**，而每个消费者（编辑器 / 大屏拓扑 / 导出）
            #        都得各写一份补偿 —— 布局常量不要让消费者去兜底。
            # 「未分车间」恒无池（`machine_count` 恒为 0，下面 `if pool:` 不成立），
            # 所以它是本图里**最矮**的一条带，12 字竖排**确实装不下**：
            # `needed 96px > available 80 + 1` → 前端退让成「未分车间」（`degraded=true`）。
            # ⚠ 无池道带高实测两档：**pitch=140 → 74、pitch=152 → 80**
            #   （只有 1 道工序、无 pool 节点、夹在两条有池道中间，上沿被中缝切）。
            #   所以旧表里那个 `74` **不是错数**，而是"pitch=140 时的无池道"——
            #   它过期了（现 80），但可解释；**照样不能当判据**（判据是前端现量）。
            #   也别把它跟有池道那几档（160 / 152）混着比：内容高差一倍。
            #
            # 真正兜住"这条道为什么夹在中间"的是 `meta.warnings`（下面那句完整原文）：
            # 它在面板上是**常驻黄条**，不依赖悬停，触摸屏/挂墙屏也看得到。
            # 判据：一个字段只承载一件事 —— label 说"在哪"，warnings 说"为什么、怎么办"。
            "label": workshop_label(workshop) if workshop
                     else f"未分车间 · 第 {lane_index + 1} 道",
            "step_ids": [],
            # 泳道上的机台数 = 该车间的可用机台数（与池节点同一个值）。
            # 未分车间没有"车间的机台池"这个概念，给 0 而不是把全厂机台数塞进来。
            "machine_count": len(pool),
        }
        if not workshop:
            # 未分车间：**不猜**。把没填车间的工序硬塞进某个泳道，
            # 图上看起来一切正常，而那道工序的位置、机台池全是错的。
            # warn=true 让前端标黄，提醒去主数据里补车间。
            lane["warn"] = True
            names = "、".join(step.name for step in lane_steps)
            warnings.append(
                f"有 {len(lane_steps)} 道工序未指定车间（{names}），"
                f"已放进「未分车间」泳道（图中第 {lane_index + 1} 道）；"
                f"该工序未填车间，图中按工艺顺序摆放，请补全车间归属")

        for step in lane_steps:
            node_id = f"s{step.pk}"
            step_node_id[step.pk] = node_id
            lane["step_ids"].append(node_id)
            nodes.append({
                "id": node_id,
                "type": "step",
                "label": step.name,
                # M0 用水平直线：泳道内按 seq 向右排，泳道之间按 lane_index 向下排。
                # 分层布局（按 DAG 层级/长边折行）是 M1 的事，这里刻意不做 ——
                # 先保证"位置由数据唯一决定"，否则前端保存的坐标没有基准可比。
                # ⚠ 上一段里的**「泳道内」已被取代**（原文保留，便于对照历史）：
                #   横向不再是泳道内下标，而是整条路线上的 rank（全局列号）。
                #   "泳道之间按 lane_index 向下排"和"不做分层布局"这两条**仍然成立**。
                # rank = 这道工序在整条路线上的 0-based 序号，也就是它的**列号**。
                # 前端可以拿它做"同一列对齐"、按列聚合、或者在重排后复位；
                # 同时它也是下面 x 的唯一依据（见上面那段"为什么改成按 rank 排 x"）。
                "rank": step_rank[step.pk],
                # 横向：按**全局列号**排（rank 沿工序链严格递增 1）。
                # 原来这里写的是 `index * (W + GAP)`（泳道内下标），
                # 会让每条泳道都从 x=0 重新开始数，于是跨泳道的箭头出现
                # "向左回退"与"每条边斜率都不一样"两种毛病 —— 详见上面那段注释。
                # 纵向仍是泳道号（y 只编码工艺先后），所以跨泳道时 Δx=258、Δy=节距(152)，
                # 全图所有物料边同一个斜率，读起来是一条不回头的流线。
                "x": step_rank[step.pk] * (W + GAP),
                "y": y,
                "w": W, "h": H,
                "src": "from_route",
                # diagram_id：这个元素属于哪条路线的组态图。
                # 场景里可以并存多张图（多条路线），前端靠它做"只看这条 / 只重算这条"。
                "diagram_id": route.code,
                "binding": {"kind": "step", "id": step.pk},
                "workshop": workshop,
                "seq": step.seq,
                "qc_required": bool(step.qc_required),
                # incomplete = 这道工序没挂工序类型主数据（operation 为空）。
                # 不猜、也不隐藏：演示库里有一批工序的名字不在主数据里，
                # 按工序类型做的统计会悄悄少算它 —— 界面上必须看得出这一格是空的。
                "incomplete": step.operation_id is None,
            })

        if pool:
            nodes.append({
                "id": f"pool:{workshop}",
                "type": "machine_pool",
                "label": f"{workshop_label(workshop)} {len(pool)} 台可用",
                # 池节点的 rank = **本泳道最小的 rank**（不是它自己某一列的序号）：
                # 池子代表"这个车间有哪些机台可用"，它不属于任何一道工序，
                # 所以给它一个"从第几列开始"的值就够了 —— 前端拿它对泳道表头/列宽。
                "rank": first_rank,
                # x 跟着**本泳道首列**走（`first_rank * (W + GAP)`），不再固定 0。
                #
                # 曾经固定 0，理由是"池节点没有任何连线（assign 边只连机台节点），
                # 横向位置不影响箭头；固定最左能让各道池子竖着对齐成一列"。
                # 这个取舍**在画布上站不住**：前端的泳道底色是按"本道元素的 x 范围"画的，
                # 于是 print 道（工序 x=516..716、池 x=0..200）的带子被从 0 拉到 716，
                # 左半截是**空白**。读图的人看到的是"这一段漏了工序" ——
                # 而组态图的唯一职责就是"顺序 + 归属"，空白会被读成缺失。
                #
                # 跨泳道的池子因此不再竖着对齐，这是**对的**：列号表达的是"第几道工序"，
                # 各车间本来就从不同的列开始介入（bag 从第 3 步才开始），
                # 带子呈阶梯状恰好把这件事画出来了。
                # 判据仍是那条：**一个坐标只能表达一个语义** ——
                # 列 = 工艺位置，不要为了"看起来整齐"让它同时表达"池子对齐"。
                "x": first_rank * (W + GAP),
                "y": y + POOL_DY,
                "w": W, "h": POOL_H,
                "src": "derived",
                "diagram_id": route.code,
                "machine_count": len(pool),
                "workshop": workshop,
                # 只给 code 列表，**不铺逐台节点**：制袋车间 80 台，
                # 每条路线都为它们建 80 个节点会直接撑爆 200 的上限，
                # 而且那些节点在图上没有任何人要看 —— 机台的具体位置在
                # 2.5D 空间视图里看，组态图只回答"这个车间有几台能用"。
                # 列表按 code 字典序（上面 order_by("code") 已保证），
                # 否则每次刷新机台顺序都在跳。
                "machines": [machine.code for machine in pool],
            })
        lanes.append(lane)

    # ---------------- 物料边：工序之间按 seq 连成一条链 ----------------
    # 注意用的是**过滤后**的 steps：被车间范围挡掉的工序如果还留在链上，
    # 边会指向一个不存在的节点（前端加载直接白屏）。
    for previous, current in zip(steps, steps[1:]):
        source, target = step_node_id[previous.pk], step_node_id[current.pk]
        edges.append({
            "id": f"e-{source}-{target}",
            "type": "material",
            "source": source,
            "target": target,
            "src": "from_route",
            "diagram_id": route.code,
        })

    # ---------------- 机台节点：只在工序**已绑**默认机台时生成 ----------------
    # 未绑 → 什么都不生成（工序走车间机台池，池节点已经表达过了）。
    # 不要在未绑时也画一个"未指定"的空机台节点：那会让"没配"和"配了但不在图里"
    # 长得一样，而前者需要人去补，后者不需要。
    #
    # ## 已知限制与上界（本轮**不改**排法，但把边界写清楚）
    #
    # 机台是"每台一列"排在工序列右侧的独立列带里：
    #   · 机台节点数 ≤ **被 `default_machine` 绑定的工序数**（一道工序只绑一台机，
    #     同一台机被多道工序绑只会画一次 —— 见下面 `if machine.pk not in machine_node_id`）；
    #   · 所以列带总宽 ≈ `(最大工序列号 + 1 + 本泳道被绑定机台数) × (W + GAP)`，
    #     与"工序数"**同阶**，不是无界增长；
    #   · 当前演示库 `ProcessStep.default_machine` 绑定数 = 0 → 现在没有任何图会碰到，
    #     这也是本轮不动它的理由。
    # 样例实测（6 道工序 + 3 台不同机，maxRank=5）：最右机台 x=1548、带子总宽 2060px、
    # 左栏 256px 下整图 fit ≈ 0.09 倍（缩略图档）。
    # ⚠ 这三个数（1548 / 2060 / 0.09）**来自前端探针（fv-m1-canvas 真浏览器，构造样例）**，
    #   **不是我在本层量的**，也没复核过；量法是"图内坐标 + 给定左栏宽下的 fit 倍率"。
    #   换一份样例（工序数/机台数变）这三个数就变 —— 只能当"同一量级"的示意。
    # 注意这是"3 台不同机"的样例，
    # 不是增长趋势 —— 别把它读成"会一直变宽"。
    # 若将来真出现"一条路线绑很多台机"，方向是**左侧栏收起 / 画布横向滚动**，
    # 而不是把机台合成一列带（制袋车间 80 台竖着叠会爆纵向，且 assign 边需要具体落点）。
    for step in steps:
        machine = step.default_machine
        if machine is None:
            continue
        if not can_see_workshop(machine.workshop):
            # 机台属于别的车间 —— 与泳道同一条隔离规则，不画、但要说清楚。
            warnings.append(
                f"工序「{step.name}」绑定的机台不在你可见的车间范围内，图中未画出")
            continue
        workshop = step.workshop or ""
        if machine.workshop != workshop:
            # 数据不一致（工序在制布车间、绑的机台在制袋车间）。
            # 不纠正、只播报：改哪一边是业务决定，程序替人改只会改错。
            warnings.append(
                f"工序「{step.name}」绑定的机台 {machine.code} 属于"
                f"{workshop_label(machine.workshop)}，与工序所在车间"
                f"（{workshop_label(workshop) if workshop else '未分车间'}）不一致")
        if machine.pk not in machine_node_id:
            slot = machine_slot.get(workshop, 0)
            machine_slot[workshop] = slot + 1
            node_id = f"m{machine.pk}"
            machine_node_id[machine.pk] = node_id
            # 列号 = 工序列之后的第一列起，按槽位排。
            # 先算成一个变量而不是两处各写一遍 `max_step_rank + 1 + slot`：
            # rank 与 x 必须**永远一致**（rank 就是列号），分两处写迟早会改一处忘一处。
            column = max_step_rank + 1 + slot
            nodes.append({
                "id": node_id,
                "type": "machine",
                "label": f"{machine.code} {machine.name}",
                # 列号 = 它在图上的第几列（= x / (W+GAP)）。
                #
                # 为什么机台**也必须**带 rank（工序/池/泳道都有）：
                # 同一字段在一类节点上有、另一类上没有，读的人只能靠猜。
                # 将来谁写了 `node.rank ?? 0`，机台就会被画到 0 号列 ——
                # 正好和最左边那道工序**重叠**，而且**不报错**。
                # 这与"`type:"machine"` 没有渲染分支、静默落进工序分支"是同一类缺陷：
                # 缺省值填出来的位置看起来"正常"，错的地方没有任何信号。
                "rank": column,
                # 与池节点同一行，从 1 号位起向右排（0 号位留给池节点）。
                # 池节点不存在时也留空 0 号位，不把机台左移 ——
                # 同一台机在不同路线里位置保持一致，人的肌肉记忆才成立。
                #
                # ⚠ 上一段**两句都已废止**（原文保留，便于对照历史）：
                #   · 这句讲的是"机台排在本泳道第几号位"，现在机台排在**工序列右侧的独立列带**
                #     （`(最大工序列号 + 1 + 槽位) × 列宽`），理由见下面那段；
                #   · "0 号位留给池节点"也不再成立：池节点已改成跟**本泳道首列**走
                #     （`first_rank × 列宽`），池可能落在任意一列，不再是固定的 0 号位。
                #   · 为什么必须动（否则"改 rank"会带出一个新 bug）：
                #   工序的 x 现在是全局列号 rank*(W+GAP)，若机台还按 slot 排在 1、2 号列，
                #   那么任何 rank ≥ 2 的工序画出 assign 边时都会**朝左回退** ——
                #   正是这次要消灭的那种"图在说假话"。而且"同一台机被两道工序绑定"时，
                #   按 rank 定位也一样会朝左（机器只有一个位置，两道工序列号不同），
                #   只有"统一放到工序右侧"能保证**所有 assign 边一律朝右**。
                #   代价：机台横向位置随路线工序数变化，跨路线不再一致。
                #   这个取舍是有意的 —— "箭头方向对"比"肌肉记忆"重要（读错流向会读错工艺）。
                #   判据同物料边：横向位置只能编码工艺先后，不能编码"本道第几号位"。
                "x": column * (W + GAP),
                "y": lane_y.get(workshop, 0) + POOL_DY,
                "w": W, "h": POOL_H,
                "src": "derived",
                "diagram_id": route.code,
                "binding": {"kind": "machine", "id": machine.pk},
                "workshop": machine.workshop,
            })
        edges.append({
            "id": f"a-{step_node_id[step.pk]}-{machine_node_id[machine.pk]}",
            "type": "assign",
            "source": step_node_id[step.pk],
            "target": machine_node_id[machine.pk],
            "src": "derived",
            "diagram_id": route.code,
        })

    # ---------------- 数据完整度播报 ----------------
    chain_ok = route_chain_ok(route)
    if len(steps) == 1:
        only = steps[0]
        if (only.operation_id and only.operation.code == "QC") or "质检" in (only.name or ""):
            warnings.append("该路线仅登记质检工序，请结合实际生产流程核对。")
    if len(nodes) > MAX_NODES:
        warnings.append(
            f"节点数 {len(nodes)} 超过上限 {MAX_NODES}，前端会拒绝渲染这张图")

    return Response({
        "diagram_id": route.code,
        "route": {
            "id": route.pk,
            "code": route.code,
            "name": route.name,
            "version": route.version,
            "chain_ok": chain_ok,
        },
        "unit": CONFIG_GRAPH_UNIT,
        "lanes": lanes,
        "nodes": nodes,
        "edges": edges,
        "meta": {
            # step_count 只数**工序节点**（不含池/机台），这样"5 道工序"与
            # 列表页的 step_count 对得上；node_count 是图上的全部节点。
            "step_count": len(step_node_id),
            "node_count": len(nodes),
            "edge_count": len(edges),
            "max_nodes": MAX_NODES,
            # warnings 恒定存在（没有问题时是空数组）：
            # 前端不必写 `(meta.warnings || [])` 这种分支，少一个"忘了兜底"的机会。
            "warnings": warnings,
        },
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def enums(request):
    """**代码枚举**的只读清单：产品分类 / 计量单位 / 车间。

    为什么要有这个接口
    -----------------
    这三样现在都不是数据表，而是 `TextChoices`（`mdm/models.py` 的
    `ProductCategory` / `Uom`，`common/enums.py` 的 `Workshop`）。
    所以「基础数据」菜单里它们只能"看"，不能增删改 ——
    要可维护，必须先把它们表化（V1.2 的 A2 主数据改造）。

    返回形状刻意做成 `{count, results}`，与其它列表接口一致：
    前端的通用列表页不需要为这三个"假列表"写特殊分支。
    一旦将来表化了，只要把 PAGES 的 endpoint 指到真正的 ViewSet，
    页面一行都不用改。
    """
    kind = request.query_params.get("kind", "categories")
    # categories / units 已改成**数据字典**（2026-10-19）：
    # 这里继续保留同一个 URL 与返回形状，但数据源换成字典表 ——
    # 前端页面与产品档案下拉一行都不用改，"同一数据源"自然成立。
    # workshops 仍是代码枚举（车间参与数据隔离，不做成可维护字典）。
    dict_kind = {"categories": "product_category", "units": "uom"}.get(kind)
    if dict_kind is not None:
        from common.models import DictItem

        items = (DictItem.objects
                 .filter(dict_type__code=dict_kind, is_active=True)
                 .order_by("sort_no", "id"))
        rows = [{"code": i.code, "label": i.label,
                 "value": i.value or i.code} for i in items]
        # 这里的数据是**内存里的行**（不是 queryset），所以用 apply_search_rows：
        # 规则与查询集那套一致（kw_field 白名单 / 未知字段 400），
        # 只是"没有主键" —— 选 id 会明确报错，而不是假装搜了。
        rows = apply_search_rows(rows, request, ENUM_ROW_SEARCH_FIELDS)
        return Response({
            "count": len(rows),
            "results": rows,
            # note 是给"基础数据"页显示的说明，必须跟着事实改：
            # 原来写"代码枚举，不支持新增或修改"，那已经不对了。
            "note": "数据字典：可在本页新增/改名/停用，产品档案的下拉会同步变化",
        })

    if kind != "workshops":
        raise ValidationError(
            {"kind": f"只支持 ['categories', 'units', 'workshops']，收到的是 {kind}"})
    rows = [{"code": c.value, "label": c.label, "value": c.value}
            for c in Workshop]
    rows = apply_search_rows(rows, request, ENUM_ROW_SEARCH_FIELDS)
    return Response({
        "count": len(rows),
        "results": rows,
        "note": "代码枚举，不支持新增或修改（车间参与数据隔离，改动需发版）",
    })


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def choices(request):
    """给前端下拉框用的枚举（避免前端硬编码）。

    也带上产品列表：建销售订单/工单时产品要做成下拉，不能让人手填 ID
    （填错就是一张挂到别的产品上的单，而且不报错）。

    ⚠️ 产品这里**只取前 500 条**：现在库里 7 个产品，一次全给没问题；
    但 V1.3 要从上游系统导入 21k 个产品，全量塞进下拉会让页面首屏多几 MB JSON、
    下拉卡死。到那时必须改成「远程搜索」的 combobox（输入编码/名称再查），
    不能照抄这份实现。这个上限是**临时护栏**，不是设计。

    ⚠️ 从 2026-10-18 起产品表里还有**半成品**（BOM 树的上游）。下拉**默认
    只给成品**：不加这条过滤，那 500 条护栏会被半成品挤满，前端下拉里
    成品会**消失** —— 而这种 bug 会被归因成"下拉框坏了"，真因在数据量
    （契约 §9 R4）。要半成品请显式传 ``?include=semi``。
    """
    def pack(enum_cls):
        return [{"value": c.value, "label": c.label} for c in enum_cls]

    def dict_pack(dict_code, enum_cls):
        """从数据字典取 {value, label} 列表；字典空则回落到枚举。

        2026-10-19 把 choices 接口的 4 个枚举字段从"硬编码 pack(枚举)"
        改为"字典优先，兜底枚举"：业务方在字典里改了显示名、加了新项，
        前端下次发请求就能拿到新值，**不再**靠改代码、重新部署。
        为什么仍要兜底：全新部署或迁移刚跑完还没 seed_dicts 的窗口里，
        字典表是空的 —— 直接 [] 会让前端所有下拉变空。详见 common/dicts.py
        的 _ENUM_FALLBACK 注释。
        """
        from common.dicts import dict_labels
        labels = dict_labels(dict_code)
        if labels:
            return [{"value": k, "label": v}
                    for k, v in labels.items()]
        return pack(enum_cls)

    include = request.query_params.get("include", "")
    types = [ProductType.FINISHED]
    if "semi" in [x.strip() for x in include.split(",") if x.strip()]:
        types.append(ProductType.SEMI)
    product_rows = list(Product.objects.filter(product_type__in=types)
                        .order_by("code")[:500])
    # 下单单位联动（2026-11-30）：每个产品带出"它能用哪些单位"。
    # 为什么放这里而不是让前端发第二次请求：choices 已经把 products 全量下发，
    # 单位换算行一次批量查完按 product_id 分组 —— 500 个产品只查 1 次，
    # 不是 500 次（N+1 会让建单弹窗首屏变慢，且没理由慢）。
    # 口径复用 common.uom.available_units，后端校验与前端下拉同一份，不会漂移（C-36）。
    from common.uom import available_units
    from mdm.models import MaterialUom
    uom_by_product = {}
    for row in (MaterialUom.objects.filter(is_active=True)
                .order_by("product_id", "sort", "unit")):
        uom_by_product.setdefault(row.product_id, []).append(row)
    products = [{
        "value": str(p.id),
        "label": f"{p.code} {p.name}" + (f" ({p.unit})" if p.unit else ""),
        "code": p.code, "name": p.name, "unit": p.unit, "spec": p.spec,
        "workshop": p.workshop,
        "available_units": available_units(p, uom_by_product.get(p.id, [])),
        # 类型也下发给前端：树/下拉里要能区分"成品"和"半成品"，
        # 而 value 是 id，前端没法从 id 反推（也不该去反推）
        "product_type": p.product_type,
    } for p in product_rows]

    return Response({
        # 4 个枚举字段**走字典**（2026-10-19）：字典是下拉的唯一维护入口
        "workshops": dict_pack("workshop", Workshop),
        "categories": dict_pack("product_category", ProductCategory),
        "units": dict_pack("uom", Uom),
        "machine_status": dict_pack("machine_status", MachineStatus),
        # 工序类型（2026-10-27）：工艺路线页给「工序类型」下拉用。
        # 它不是数据字典而是一张真实的表（`Operation`）—— 因为它要参与倒扣
        # 匹配（BOM 行按它找"这道工序吃哪些料"），字典是给人看的枚举，不够。
        "operations": [{"value": o.id, "label": f"{o.name}（{o.code}）"}
                       for o in Operation.objects.all()],
        "products": products,
        # 工序产出四列（2026-11-20 P0-2）：前端表单要选产出物/入库仓/默认机台/
        # 产出方式。不给选项就只能手填 id —— 填错会挂到别的仓/机台上且不报错。
        "output_modes": [{"value": m.value, "label": m.label}
                         for m in StepOutputMode],
        "warehouses": _warehouse_choices(),
        "machines": [{"value": str(m.id), "label": f"{m.code} {m.name}"}
                     for m in Machine.objects.all().order_by("code")],
        # 工厂（2026-11-24 统一叫法，原"生产基地"）：生产方案选工厂用。只列 kind=site，
        # 部门/车间不是工厂（选错会让"这套 BOM 在哪投产"挂到错误层级）。
        "sites": [{"value": str(u.id), "label": f"{u.code} {u.name}"}
                  for u in OrgUnit.objects.filter(kind="site").order_by("code")],
    })


def _warehouse_choices():
    """仓库下拉选项。

    局部导入 wms：mdm 模型对 Warehouse 是字符串引用（避免模块级循环 import），
    views 顶层也不该硬依赖 wms。这里只在请求时取一次。
    """
    from wms.models import Warehouse
    return [{"value": str(w.id), "label": f"{w.code} {w.name}"}
            for w in Warehouse.objects.all().order_by("code")]


# ==================== 组织架构 ====================
# ⚠ 这一组 ViewSet **不用 scoped()**，这是有意的：
# 组织树是通讯录（谁在哪个部门、负责人是谁），全厂都该看到；
# 车间数据范围过滤是为了隔离**生产数据**（工单/库存），把它套到组织树上
# 会让车间用户查不到自己要协作的部门。**不是漏写。**

class OrgUnitViewSet(viewsets.ModelViewSet):
    """组织单元 CRUD（集团 / 厂区 / 部门 / 科室-车间）。"""
    serializer_class = OrgUnitSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, RequireAccountAdminWrites]

    def get_queryset(self):
        qs = OrgUnit.objects.select_related("parent")
        kind = self.request.query_params.get("kind", "")
        parent = self.request.query_params.get("parent", "")
        if kind:
            qs = qs.filter(kind=kind)
        if parent:
            qs = qs.filter(parent_id=parent)
        qs, _ = apply_search(qs, self.request, ORG_UNIT_SEARCH_FIELDS)
        return qs.order_by("sort", "code")

    # ---------------- 负责人（2026-11-12） ----------------
    #
    # 为什么不塞进 OrgUnitSerializer：那个序列化器走 `WhitelistModelSerializer`
    # 的字段白名单（`WRITABLE_FIELDS`），加一个模型上没有的 `managers`
    # 要么被白名单拦掉、要么得同时改白名单与它的守卫测试。而"设置负责人"
    # 本来就是**一个独立动作**（全量覆盖一组人），单开端点语义更清楚。
    #
    # 路径都用 action 而不是手写路由：`org-units/managers/` 会被 router 的
    # detail 路由 `<pk>` 先吃掉（pk 是 `[^/.]+`，"managers" 是个合法 pk），
    # 表现为 404/500 而不是"找不到路由"。`url_path` 用短横线也避开这类碰撞。

    @action(detail=False, methods=["get"], url_path="manager-map")
    def manager_map(self, request):
        """全量负责人映射：`{组织单元id: [{user_id, username, name, is_primary}]}`。

        为什么一次给全而不是每个单元带：组织架构页要渲染 17 个节点，
        逐个取会变成 17 次请求；而负责人的总量是几十条，一次取完更省。
        """
        from mdm.models import OrgUnitManager

        out = {}
        rows = (OrgUnitManager.objects
                .select_related("user")
                .order_by("org_unit_id", "-is_primary", "id"))
        for row in rows:
            out.setdefault(str(row.org_unit_id), []).append({
                "user_id": row.user_id,
                "username": row.user.get_username(),
                "name": row.user.get_full_name() or row.user.get_username(),
                "is_primary": row.is_primary,
            })
        return Response(out)

    @action(detail=True, methods=["put"], url_path="managers",
            permission_classes=[IsAuthenticated, DenyReadonlyRoleWrites,
                                RequireAccountAdminWrites])
    def set_managers(self, request, pk=None):
        """全量设置某组织单元的负责人。

        语义是**覆盖**而不是追加：页面提交的是"这个部门最终由谁负责"。
        `users` 每项 `{user_id, is_primary}`，最多一个 `is_primary=true`
        （多传时以**第一个**为准，其余降为副 —— 不报错是因为这不是数据错误，
        而是界面并发提交时可能出现的情况，静默纠正比 400 更好用）。

        空数组 = 清空负责人。允许清空：部门暂时没有负责人是真实状态，
        审批会按 `resolve_approver` 往上一级找。
        """
        from django.contrib.auth import get_user_model

        from mdm.models import OrgUnitManager

        unit = self.get_object()
        users = request.data.get("users")
        if not isinstance(users, list):
            return Response({"detail": "users 必须是数组："
                                       "[{user_id, is_primary}]"}, status=400)
        parsed, seen, primary_taken = [], set(), False
        for item in users:
            if not isinstance(item, dict) or not item.get("user_id"):
                return Response({"detail": "每项必须包含 user_id"}, status=400)
            uid = item["user_id"]
            if uid in seen:
                continue                      # 同一个人传两次，以前一条为准
            seen.add(uid)
            want_primary = bool(item.get("is_primary")) and not primary_taken
            if want_primary:
                primary_taken = True
            parsed.append((uid, want_primary))

        known = set(get_user_model().objects.filter(
            pk__in=[u for u, _ in parsed]).values_list("pk", flat=True))
        missing = [u for u, _ in parsed if u not in known]
        if missing:
            return Response({"detail": f"账号不存在：{missing}"}, status=400)

        OrgUnitManager.objects.filter(org_unit=unit).delete()
        for uid, is_primary in parsed:
            OrgUnitManager.objects.create(org_unit=unit, user_id=uid,
                                          is_primary=is_primary)
        return Response({"org_unit": unit.pk, "count": len(parsed),
                         "primary": next((u for u, p in parsed if p), None)})

    def destroy(self, request, *args, **kwargs):
        """删除：被下级/岗位/员工引用时返回 400 并说清先去处理什么。

        为什么不交给数据库：`on_delete=PROTECT` 抛出的是
        `ProtectedError`，DRF 不认它 —— 会变成 500，用户只看到"服务器错误"，
        而真实原因是"这个部门还有 3 个人"，他完全能自己处理。
        """
        from mdm.models import OrgUnitProtected

        try:
            return super().destroy(request, *args, **kwargs)
        except OrgUnitProtected as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except ProtectedError as e:
            return Response(
                {"detail": f"不能删除：仍有数据引用它（{e}）。"
                           f"请先把引用方改到别的组织，或停用本节点"},
                status=status.HTTP_400_BAD_REQUEST)


class PositionViewSet(viewsets.ModelViewSet):
    """岗位 CRUD。列表支持 ?org_unit=<id>。"""
    serializer_class = PositionSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, RequireAccountAdminWrites]

    def get_queryset(self):
        qs = Position.objects.select_related("org_unit")
        org = self.request.query_params.get("org_unit", "")
        if org:
            qs = qs.filter(org_unit_id=org)
        qs, _ = apply_search(qs, self.request, POSITION_SEARCH_FIELDS)
        return qs


class EmployeeViewSet(viewsets.ModelViewSet):
    """员工 CRUD。列表支持 ?org_unit=<id>&include_children=1&kw=<姓名/工号>。"""
    serializer_class = EmployeeSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, RequireAccountAdminWrites]

    def get_queryset(self):
        qs = Employee.objects.select_related("org_unit", "position", "user")
        org = self.request.query_params.get("org_unit", "")
        include_children = self.request.query_params.get("include_children", "")
        if org:
            if include_children in ("1", "true", "True"):
                # 含子孙：先取出整棵子树的 id 再 in 一次。
                # 为什么不递归查询：百级节点递归会变成 N+1 次 SQL，
                # 而"整棵树的 id"一次就能拿到（见 org_subtree_ids）。
                qs = qs.filter(org_unit_id__in=org_subtree_ids(int(org)))
            else:
                qs = qs.filter(org_unit_id=org)
        # 搜索字段见 EMPLOYEE_SEARCH_FIELDS（姓名 / 工号），规则与其它列表页同源
        qs, _ = apply_search(qs, self.request, EMPLOYEE_SEARCH_FIELDS)
        return qs


def org_subtree_ids(root_id):
    """返回 root 及其所有后代的 id 列表（含自己）。

    一次查出"父→子"映射再在内存里展开：组织节点是百级、关系简单，
    这比递归 SQL（每层一次查询）快，也比 `parent__parent__...` 这种
    写死深度的做法能适应层级变化。
    """
    pairs = list(OrgUnit.objects.values_list("id", "parent_id"))
    children = {}
    for node_id, parent_id in pairs:
        children.setdefault(parent_id, []).append(node_id)
    result, stack = [], [root_id]
    while stack:
        current = stack.pop()
        result.append(current)
        stack.extend(children.get(current, []))
    return result


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def org_tree(request):
    """整棵组织树（一次请求返回全部嵌套节点 + 计数）。

    为什么不分层懒加载：组织架构最多百级节点、数据量以 KB 计；
    前端递归请求会变成几十次 HTTP，比"一次全量"慢得多，而且展开/折叠
    时还要处理加载态。**一次给全树**是这个场景下的正确取舍。

    计数口径（`counts`）：
      * `children`        直接下级数
      * `positions`       本节点岗位数
      * `employees`       **本节点**员工数（不含下级）
      * `employees_total` 本节点 + 所有后代员工数 ← 别把这两个混用
    """
    nodes = list(OrgUnit.objects.values(
        "id", "code", "name", "kind", "parent_id", "workshop", "leader",
        "sort", "is_active"))
    # 一次查完统计，避免每个节点两次 COUNT（百级节点 = 几百次 SQL）
    from django.db.models import Count

    pos_count = dict(Position.objects.values_list("org_unit_id")
                     .annotate(n=Count("id")).values_list("org_unit_id", "n"))
    emp_count = dict(Employee.objects.values_list("org_unit_id")
                     .annotate(n=Count("id")).values_list("org_unit_id", "n"))

    by_parent = {}
    for node in nodes:
        by_parent.setdefault(node["parent_id"], []).append(node)

    def build(node):
        child_nodes = sorted(by_parent.get(node["id"], []),
                             key=lambda x: (x["sort"], x["code"]))
        children = [build(c) for c in child_nodes]
        own_emp = emp_count.get(node["id"], 0)
        return {
            "id": node["id"], "code": node["code"], "name": node["name"],
            "kind": node["kind"],
            "kind_display": dict(OrgKind.choices).get(node["kind"], node["kind"]),
            "parent": node["parent_id"],
            "workshop": node["workshop"],
            "workshop_display": dict(Workshop.choices).get(node["workshop"], ""),
            "leader": node["leader"],
            "sort": node["sort"],
            "is_active": node["is_active"],
            "counts": {
                "children": len(children),
                "positions": pos_count.get(node["id"], 0),
                "employees": own_emp,
                # 含后代合计：用子节点的 total 递归相加（子节点已算过自己的子树）
                "employees_total": own_emp + sum(c["counts"]["employees_total"]
                                                 for c in children),
            },
            "children": children,
        }

    roots = sorted(by_parent.get(None, []), key=lambda x: (x["sort"], x["code"]))
    return Response({"results": [build(r) for r in roots]})


class BomHeaderViewSet(viewsets.ModelViewSet):
    """BOM 单（多版本）—— 「BOM 维护」列表用（2026-10-27 方案 B）。

    为什么列表列的是**单头**而不是 BOM 行：用户要的是ERP-A那种
    「一个产品多套 BOM，靠默认决定用哪套」。行是单的内容，单才是被审核、
    被设默认、被工单选用的对象。列行的话，"审核"就没有落点。
    """

    serializer_class = BomHeaderSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites]

    def perform_create(self, serializer):
        """新建 BOM 单时**自动建根行**，让它一建出来就是可录明细的空树。

        为什么不让前端再发一次"建根行"请求
        ------------------------------------
        `bom_workbench.check()` 要求「有且仅有一条根行」，而根行是产品基准
        （quantity=1、不带物料编码），不是用户要填的业务数据。把它拆成两步
        交给前端，等于逼用户先做一次没有任何业务意义的点击；更糟的是若前端
        漏掉第二步，这张单会一直显示"没有明细"，而且看不出是**没建根行**
        还是**建了没子件** —— 两者在界面上完全同形。

        根行的字段全部来自产品本身（产品是已知的），所以由服务端一次做完。
        已审核 / 冻结的单不走这里（本方法只在 POST 时触发）。
        """
        from decimal import Decimal
        from django.db import transaction
        with transaction.atomic():
            header = serializer.save()
            if not header.lines.exists():
                Bom.objects.create(
                    product=header.product, header=header,
                    quantity=Decimal("1"),
                    unit=header.product.unit or "个",
                    is_illustrative=False,
                    remark="产品基准行（建单时自动生成，勿填物料）")

    def get_queryset(self):
        # 可见性跟产品走（BOM 单没有自己的车间字段），与产品档案同一口径 ——
        # 否则会出现"物料信息看不到这个产品，它的 BOM 单却看得到"。
        qs = (scoped(BomHeader, "product__workshop")
              .select_related("product")
              .annotate(line_total=Count("lines", distinct=True)))
        p = self.request.query_params
        kw = (p.get("kw") or "").strip()
        if kw:
            # 搜编码 / 名称 / 产品编码 / 产品名称 / 版本 —— 与ERP-A那个搜索框同口径。
            # 用 apply_search 白名单而不是自己拼 Q：全站搜索口径只允许有一个。
            qs = apply_search(qs, kw, ["code", "name", "version",
                                       "product__code", "product__name"])
        for key, field in (("product", "product_id"), ("status", "status")):
            val = p.get(key, "")
            if val:
                qs = qs.filter(**{field: val})
        if p.get("is_default") in ("0", "1"):
            qs = qs.filter(is_default=p.get("is_default") == "1")
        return qs.order_by("product__code", "-is_default", "version")

    @action(detail=True, methods=["post"])
    def audit(self, request, pk=None):
        """人工审核通过（用户拍板：审核要人点，不自动过）。"""
        order = self.get_object()
        try:
            order.audit(request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(order).data)

    @action(detail=True, methods=["post"])
    def revoke(self, request, pk=None):
        """反审核：退回未审核，供修改。

        已审核的 BOM 不允许直接改行（`Bom.save()` 里锁着），
        所以"改 BOM"这条路的唯一走法就是：反审核 → 改 → 再审核。
        """
        order = self.get_object()
        try:
            order.revoke_audit(request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(order).data)

    @action(detail=True, methods=["post"], url_path="set-default")
    def set_default(self, request, pk=None):
        """设为该产品的默认 BOM。未审核的会被拒（否则工单按没审过的 BOM 扣料）。"""
        order = self.get_object()
        try:
            order.set_default(request.user.username)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(self.get_serializer(order).data)

    @action(detail=True, methods=["get"])
    def lines(self, request, pk=None):
        """这张 BOM 单的**行明细**（2026-10-27）。

        为什么单独一个 action 而不塞进 BomHeaderSerializer
        ------------------------------------------------
        列表页一次 34 张单，每张塞 6~11 行就是几百行数据；
        而用户 99% 的时间只是"看哪张是默认、审没审"。
        把它做成 detail action 的好处是**只有点进去才付出这个代价**，
        而且 `editable` / `editable_reason` 这两个"当前能不能改"的判定
        只在一个地方算，不用前端各写一遍。

        为什么返回 `editable` 而不是让前端自己看 status
        ------------------------------------------------
        "能不能改"的规则在 `Bom.save()`（已审核单拒绝改行）和
        `BomHeader.status` 两处。前端自己拼一遍，规则改了就会两边不一致 ——
        典型表现是按钮亮着、点下去报错。所以由这里下发，前端只负责渲染。

        排序用 `path`
        ------------
        物化路径序 = 树的**先序**（父在子前面，兄弟按创建顺序），
        前端按 `level` 缩进就能直接渲成树。
        ⚠ 不能靠 `Bom.Meta.ordering = ["level", "id"]`：那会把不同父节点下的
        同层行排在一起（A 的第 2 层、B 的第 2 层交错），画出来的"树"是错的，
        而且**不会报错**，只是看起来不像树。
        """
        order = self.get_object()
        qs = (Bom.objects.filter(header=order)
              .select_related("material", "operation")
              # child_count 一次 annotate 出来，别逐行 count()：
              # 一张单十几行就是十几次额外 SQL，而这是"点一下就要立刻出"的界面。
              .annotate(child_count=Count("children", distinct=True))
              .order_by("path", "id"))
        editable = order.status == BomStatus.DRAFT
        # 先落地成 list：下面要按编码**批量**查单价，不能边遍历 queryset 边查
        # （那是 N+1；一张单十几行就是十几次额外 SQL）。
        lines = list(qs)

        # ---------- 材料单价（2026-10-27；2026-10-27 下午加卷积）----------
        # 单价挂在**物料档案**（`Product.unit_price` / `price_mode`）上，一个料一个价。
        # 生效价由 `mdm.costing.resolve()` 给：人工价，或按该料自己的默认 BOM 卷积。
        # **不要**在这里再写一遍"取 unit_price"——那会把半成品的卷积口径绕过去，
        # 表现是"半成品行显示人工价、成本却按卷积算"，两个数对不上。
        from mdm.costing import resolve as resolve_cost

        cost_cache = {}

        def _cost(b):
            code = b.material.code if b.material_id else (b.material_code or "")
            if not code:
                return {"value": None, "source": "none", "reason": "no_archive",
                        "partial_rows": 0}
            return resolve_cost(code, cache=cost_cache)

        rows = [{
            "id": b.pk,
            "level": b.level,
            "path": b.path,
            "parent": b.parent_id,
            "material": b.material_id,
            # 编码/名称**以关联的 Product 为准**，字段本身只在叶子行（原料）才有值。
            # 反过来取（先读字段再退回 FK）会让子件行显示成空或旧名字 ——
            # 与 `Bom.__str__` 的口径保持一致，两处不能不一样。
            "material_code": (b.material.code if b.material_id
                              else (b.material_code or "")),
            "material_name": (b.material.name if b.material_id
                              else (b.material_name or "")),
            "quantity": _dec(b.quantity),
            "unit": b.unit or "",
            "loss_rate": _dec(b.loss_rate),
            # ⚠ net_quantity 在模型上是**普通方法**（`def net_quantity(self)`），
            # 不是 @property —— 全站调用点（bom_tree / dashboard.trace / mds）
            # 都写成 `.net_quantity()`。这里少写一对括号就是
            # `Decimal(<bound method>)` → TypeError → 整个接口 500。
            "net_quantity": _dec(b.net_quantity()),
            "operation": b.operation_id,
            # operation 为空时给空串（**不是 null**）：前端下拉框的 value 要能直接比对
            "operation_name": b.operation.name if b.operation_id else "",
            "child_count": b.child_count,
            "remark": b.remark or "",
            "is_illustrative": bool(b.is_illustrative),
            # 单价为空串表示**未维护**（档案上是 null）。另给一个布尔 `priced`
            # 把这个区别显式带出去：前端只看 `"0.0000"` 分不清
            # "这颗料不要钱"和"我们还不知道多少钱"，而两者在合计里处理不同
            # （前者算 0，后者跳过并报数）。
            # `price_src`：manual（人工价）/ rollup（按自己的 BOM 卷积）/ none。
            # 界面要能显示"这个 8.73 是卷积出来的"，否则有人会去档案里找 8.73。
            "unit_price": _dec(_cost(b)["value"]),
            "priced": _cost(b)["value"] is not None,
            "price_src": _cost(b)["source"],
            # 算不出来的原因（no_default_bom / cycle / unpriced / no_archive）——
            # 三种情况的处理动作不同，界面不许混成一句"未定价"。
            "price_reason": _cost(b)["reason"],
            # 卷积时缺价的子件行数（>0 = 这个单价是"部分料"算出来的）
            "price_partial_rows": _cost(b)["partial_rows"],
            # 成本 = 净用量（含损耗的实际领用量）× 单价；未维护时给空串。
            "cost": _dec(b.material_cost(_cost(b)["value"])),
            # 「根行」= 这张单里代表**产品本身**的那一行（没有物料、也没有编码）。
            # 它不是一条"用多少料"的行，而是"这批做多少"的基准 ——
            # 渲染成物料行会让人以为能改它的用量（改了也不影响任何扣料）。
            "is_root": (not b.material_id) and not (b.material_code or ""),
        } for b in lines]

        # 合计只算**物料行**（根行是"做多少"，不是"花多少钱"）。
        # 未维护单价的行不计入，但把条数报出去 —— 静默跳过会让
        # "只有 3 行有价"看起来像"这套 BOM 很便宜"。
        material_rows = [r for r in rows if not r["is_root"]]
        priced_rows = [r for r in material_rows if r["priced"]]
        total_cost = None
        if priced_rows:
            total_cost = sum((Decimal(r["cost"]) for r in priced_rows),
                             Decimal("0"))
        response = {
            "header": self.get_serializer(order).data,
            "editable": editable,
            "editable_reason": "" if editable else (
                "已审核的 BOM 不能直接改行 —— 先「反审核」→ 改 → 再「审核」"),
            "lines": rows,
            # ---------- 成本汇总（口径由后端给，前端不自己加总）----------
            # 为什么由后端加：前端加总会漏掉"未定价"这一态，也不该知道
            # 根行要不要算。金额口径与 `Bom.material_cost()` 必须同源。
            "cost_total": _dec(total_cost),
            "cost_currency": "CNY",
            "cost_rows": len(priced_rows),
            "unpriced_rows": len(material_rows) - len(priced_rows),
            "cost_note": "材料成本 = 净用量（用量×(1+损耗率)）× 单价；"
                         "单价来自物料档案的标准单价（不含税，元/该行单位）；"
                         "未维护单价的行不计入合计",
        }
        return Response(response)


# ============================================================
# 机台布局保存（2026-10-31，M2：画布拖动写回）
# ============================================================
@api_view(["POST"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def machine_layout_save(request):
    """批量保存画布上拖动后的机台坐标（**只改 pos_*，不改归属**）。

    body::

        {"items": [{"id": 12, "pos_x": 3800, "pos_y": 0,
                    "pos_w": 600, "pos_h": 400, "pos_rot": 0}]}

    ## 为什么单独开一个端点，而不放开 `MachineSerializer` 的 pos_*

    序列化器里 `pos_*` 是**只读**的，注释写明理由：坐标属于"CAD 导入/后台维护"
    的主数据，谁都能 PATCH 的话，图上位置会与图纸悄悄分叉。
    但"画布上拖动"是**正当需求**，所以给它一条**专用通道**，而不是把闸门拆了：
      · 走 `mdm/pos_validation.py::validate_pos` 同一套判据（越界/重叠/缺归属…）；
      · 拒绝改 `pos_src ∈ {cad, field}` 的机台（图纸/实测坐标是保护级，
        拖动会把"来源"变成假的）；
      · 保存后 `pos_src` 一律标 `manual`（谁产生坐标谁标注来源）。

    ## 为什么"全部校验通过才写"

    一次拖动可能带多台（框选）。边校验边写的话，第 2 台不合法时第 1 台已经落库，
    用户看到"保存失败"但位置已经变了 —— 正是本项目反复要避免的半截状态。
    """
    from mdm.models import Machine
    from mdm.pos_validation import format_problem, split_by_severity, validate_pos

    items = (request.data or {}).get("items")
    if not isinstance(items, list) or not items:
        return Response({"detail": "items 必须是非空数组"}, status=400)

    PROTECTED = {"cad", "field"}
    planned = []          # [(machine, 新值 dict)]
    errors = []
    warnings = []

    for raw in items:
        try:
            mid = int(raw.get("id"))
        except (TypeError, ValueError):
            return Response({"detail": "id 必须是数字"}, status=400)
        machine = (scoped(Machine, "workshop").filter(pk=mid)
                   .select_related("space_zone").first())
        if machine is None:
            return Response({"detail": f"机台不存在或无权限：{mid}"}, status=404)
        if (machine.pos_src or "") in PROTECTED:
            errors.append(f"{machine.code}：坐标来源是"
                          f"「{machine.get_pos_src_display()}」，不能在画布上拖动"
                          f"（图纸/实测坐标是保护级）")
            continue

        new = {}
        for key in ("pos_x", "pos_y", "pos_w", "pos_h"):
            if key in raw and raw[key] is not None:
                try:
                    new[key] = int(round(float(raw[key])))
                except (TypeError, ValueError):
                    errors.append(f"{machine.code}：{key} 必须是数字")
                    continue
        if "pos_rot" in raw and raw["pos_rot"] is not None:
            try:
                new["pos_rot"] = int(round(float(raw["pos_rot"])))
            except (TypeError, ValueError):
                errors.append(f"{machine.code}：pos_rot 必须是数字")
        if not new:
            continue

        # 用"探针对象"跑校验：不改 instance，避免校验失败时内存里已是新值
        probe = Machine(pk=machine.pk, code=machine.code,
                        pos_x=new.get("pos_x", machine.pos_x),
                        pos_y=new.get("pos_y", machine.pos_y),
                        pos_w=new.get("pos_w", machine.pos_w),
                        pos_h=new.get("pos_h", machine.pos_h),
                        pos_rot=new.get("pos_rot", machine.pos_rot),
                        pos_src="manual",
                        space_zone=machine.space_zone)
        problems = validate_pos(probe, zone=machine.space_zone, old=machine)
        blocking, warns = split_by_severity(problems)
        for p in blocking:
            errors.append(f"{machine.code}：{format_problem(p)}")
        for p in warns:
            warnings.append(f"{machine.code}：{format_problem(p)}")
        planned.append((machine, new))

    if errors:
        return Response({"detail": errors[0], "errors": errors,
                         "warnings": warnings}, status=400)

    for machine, new in planned:
        for k, v in new.items():
            setattr(machine, k, v)
        machine.pos_src = "manual"
        if request.user and request.user.pk:
            machine.updated_by = request.user
        machine.save(update_fields=list(new.keys())
                     + ["pos_src", "updated_by", "updated_at"])

    return Response({"saved": len(planned), "warnings": warnings,
                     "items": [{"id": m.pk, "code": m.code,
                                "pos_x": m.pos_x, "pos_y": m.pos_y,
                                "pos_w": m.pos_w, "pos_h": m.pos_h,
                                "pos_rot": m.pos_rot,
                                "pos_src": m.pos_src}
                               for m, _ in planned]})


class MaterialLotViewSet(viewsets.ReadOnlyModelViewSet):
    """批次追溯（ISA-95 Inventory Operations 的 Tracking）。

    为什么只读：这一页回答"哪些批次不能用/快过期/缺 COA"，
    是台账查询；放行/拒收是质量动作，走质量管理，不在看账的地方改账。

    查询参数（都可不传）：
      category=胶粘剂        按物料分类
      status=quarantine      按批次状态
      expiring=30            剩余 ≤N 天（含已过期）
      coa_missing=1          只缺 COA（无编号或未合格）
      kw=xxx                 批次号/物料/供应商模糊搜索
    """

    serializer_class = MaterialLotSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        from django.db.models import Q
        from django.utils import timezone

        qs = MaterialLot.objects.all()
        p = self.request.query_params

        if p.get("category"):
            qs = qs.filter(category=p["category"])
        if p.get("status"):
            qs = qs.filter(status=p["status"])
        if p.get("expiring"):
            try:
                days = int(p["expiring"])
            except (TypeError, ValueError):
                days = 30
            qs = qs.filter(expiry_at__isnull=False,
                           expiry_at__lte=timezone.localdate() + timedelta(days=days))
        if p.get("coa_missing") in ("1", "true", "True"):
            qs = qs.filter(Q(coa_no="") | Q(coa_ok=False))
        if p.get("kw"):
            kw = p["kw"].strip()
            qs = qs.filter(Q(lot_no__icontains=kw) | Q(material_code__icontains=kw)
                           | Q(material_name__icontains=kw)
                           | Q(supplier_name__icontains=kw))
        # 临期优先：仓储按 FEFO 作业，先看到期的
        return qs.order_by("expiry_at", "material_code")


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def lot_trace(request):
    """成品 → 原料批次的反向谱系（ISA-95 backward genealogy）。

    业务链（四张既有表，不新建）：
      成品批次 ← StockMovement(ref_type=work_order, ref_no=工单号)
               ← WorkOrder.wo_no
               ← MaterialIssue.work_order_no（字符串引用，有 db_index）
               ← StockMovement(ref_type=material_issue, ref_no=投料单号)
               ← material_code + batch_no → MaterialLot（供应商/COA/有效期）

    ## 为什么返回 gaps 而不是省略空节点
    领料流水允许 batch_no 为空（历史数据 3/7 条为空）。若直接跳过，
    界面会显示"这批只用了 4 种料"，而实际是 5 种、其中 1 种没记批次 ——
    少一行会被读成"没用这个料"，那是比报错更危险的静默错误。

    ## 为什么不建谱系表
    谱系是查询结果，不是存储实体。落表就要同步维护，一漏就永久错。
    """
    from wms.models import StockMovement

    product_code = (request.query_params.get("product_code") or "").strip()
    wo_no = (request.query_params.get("wo_no") or "").strip()
    lot_no = (request.query_params.get("lot_no") or "").strip()
    if not (product_code or wo_no):
        return Response({"detail": "请给 product_code 或 wo_no"}, status=400)

    # ① 找成品入库流水 → 工单集合
    mv = StockMovement.objects.filter(ref_type="work_order", mtype="inbound")
    if wo_no:
        mv = mv.filter(ref_no=wo_no)
    else:
        # 按成品编码找它入过库的工单；再按批次号收窄
        mv = mv.filter(material_code=product_code)
        if lot_no:
            mv = mv.filter(batch_no=lot_no)
    finished = list(mv.values("ref_no", "batch_no", "quantity", "created_at"))
    wo_nos = sorted({x["ref_no"] for x in finished if x["ref_no"]})
    if not wo_nos:
        return Response({
            "product": {"code": product_code, "name": ""},
            "orders": [], "summary": {"orders": 0, "materials": 0, "lots": 0, "gaps": 0},
            "message": "该成品没有入库记录 —— 可能尚未完工入库，或批次号与工单号不一致",
        })

    from mds.models import MaterialIssue

    orders, gap_total, mat_total, lot_total = [], 0, 0, 0
    for no in wo_nos:
        issues = list(MaterialIssue.objects.filter(work_order_no=no)
                      .values("issue_no", "dispatch_no", "status", "plan_qty"))
        issue_nos = [i["issue_no"] for i in issues]

        # ② 领料流水（按投料单号）。同一物料可能分多批领，按批次分组保留
        flows = StockMovement.objects.filter(
            ref_type="material_issue", ref_no__in=issue_nos, mtype="outbound")
        materials, gaps = [], []
        seen = set()
        for f in flows:
            key = (f.material_code, f.batch_no or "")
            if key in seen:
                continue
            seen.add(key)
            row = {
                "material_code": f.material_code,
                "material_name": f.material_name,
                "qty": float(f.quantity or 0),
                "unit": f.unit,
                "batch_no": f.batch_no,
                "lot": None,
            }
            if f.batch_no:
                lot = MaterialLot.objects.filter(lot_no=f.batch_no).first()
                if lot:
                    row["lot"] = {
                        "supplier": lot.supplier_name,
                        "coa_no": lot.coa_no,
                        "coa_ok": lot.coa_ok,
                        "expiry_at": lot.expiry_at.isoformat() if lot.expiry_at else None,
                        "status": lot.get_status_display(),
                    }
                    lot_total += 1
            else:
                # 没记批次：进 gaps，不静默省略
                gaps.append(f"{f.material_code}（{f.movement_no}）未记批次")
            materials.append(row)
            mat_total += 1

        # 没有任何领料流水的投料单也要报出来（应投但没领或走倒扣）
        no_flow = [i["issue_no"] for i in issues
                   if not any(f.ref_no == i["issue_no"] for f in flows)]
        for ins in no_flow:
            gaps.append(f"投料单 {ins} 没有领料流水（可能走完工倒扣）")

        gap_total += len(gaps)
        orders.append({
            "wo_no": no,
            "finished_lots": [x for x in finished if x["ref_no"] == no],
            "issues": issues,
            "materials": materials,
            "gaps": gaps,
        })

    name = ""
    from mdm.models import Product
    p = Product.objects.filter(code=product_code or "").first()
    if p:
        name = p.name
    return Response({
        "product": {"code": product_code, "name": name},
        "orders": orders,
        "summary": {"orders": len(orders), "materials": mat_total,
                    "lots": lot_total, "gaps": gap_total},
    })
