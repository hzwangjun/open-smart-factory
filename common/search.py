"""通用搜索：列表页「关键字 / 指定字段 / 主键 ID」的唯一实现。

为什么要有这个模块
------------------
列表页的搜索以前是每个视图各写一遍（全站 17 处），形如：

    kw = self.request.query_params.get("kw", "")
    if kw:
        qs = qs.filter(Q(order_no__icontains=kw) | Q(customer__name__icontains=kw))

这套写法有两个共同的毛病，用户都踩过：

  ① **只能"全字段模糊搜"**：想按订单号找，偏偏客户名里也含这几个字符，
     结果里混进一堆不相干的行；用户没法说"我就搜订单号"。
  ② **主键 ID 搜不到**：用户手里拿着单据 ID（同事口头告的、从接口响应里
     抄的、从打印单上看的），贴进搜索框得到"没有数据" —— 而那条记录明明存在。
     这不是数据问题，是搜索根本没去比过主键。

现在把规则收在这里，视图只做两件事：
  · 声明「本页有哪些字段可搜」的白名单（`XXX_SEARCH_FIELDS`）；
  · 调一次 `apply_search(...)`。

四条规则（顺序不能变，写错任何一条都会造成"看起来搜了、其实没搜"）
------------------------------------------------------------------
  1. `kw` 为空 → 原样返回，**不做任何过滤**。
     绝不能把空 kw 变成"全不匹配"：那样页面一进来就是空列表，
     用户会以为"数据没了"，而其实只是搜索框是空的。
  2. `kw_field == "id"` → 纯数字按主键**精确**匹配；非数字返回空结果，
     并把 "id" 作为 applied_field 返回（前端据此提示"ID 只能是数字"）。
     这里必须返回空集而不是抛 400：用户正在输入框里打字，
     敲到 "12a" 时弹一个红条打断操作，比"暂时没结果"更让人困惑。
  3. `kw_field` 在白名单里 → 只对该字段匹配。
  4. `kw_field` 为空 → 对白名单里**所有**字段做 OR 匹配，
     并且 `kw` 是纯数字时**额外并上主键精确匹配**（主键那条对
     "不指定字段"同样生效，否则用户还得先知道有 ID 这个途经）。

  ⚠ 匹配方式由 **kw 的前缀**决定（2026-10-25 加，界面不需要任何开关）：
      不加前缀 → `icontains`（模糊，默认）
      以 `=` 开头 → `iexact`（精确，`=` 本身被剥掉，不参与匹配）
    例：`=WO-20261019-0012` 只命中完全相等的那一条；
        而 `WO-20261019` 会命中所有包含它的单号。
    为什么用前缀而不是在界面上加"精确/模糊"开关：用户一天里绝大多数是模糊搜，
    为了少数精确场景让所有人多点一次，成本比记住一个 `=` 高得多。

⚠ 白名单（`field_map`）是**安全边界**，不是"推荐值"：
   它只允许指向本模型的字段或受限的 FK 路径。若把用户传来的字符串直接
   拼成 `filter(**{field + "__icontains": kw})`，等于开放了任意 ORM 路径 ——
   既能探测表结构（报错信息会说出哪些关联存在），也能构造跨表慢查询。
   所以这里只认白名单里的 key，认不出就 400（见规则 5）。

⚠ 本模块**只负责过滤**：不加 `.distinct()`、不改排序、不碰分页。
   那些是各视图自己的既有语义（有的 annotate 之后必须自己 order_by），
   在这里顺手"优化"一下，就会让某些页的分页悄悄错位。

⚠ 白名单里的字段集合**就是搜索框实际会去查的字段**：
   模糊搜索是对这一整组做 OR，所以**多一个字段 = 搜索范围变宽**。
   2026-10-25 按"列表上看得见、用户会记、且是文本列"的判据，把各页从
   "原来手写 Q 的那 1~3 个"补齐到 3~5 个 —— 这是**有意扩大**、不是悄悄改的。
   两条纪律：
     · 只放 CharField/TextField 或 FK 的 `__name`/`__code`；
       DecimalField/IntegerField 上的 icontains 要么报错、要么行为反直觉；
     · 加完必须在测试里钉一条"新字段确实能命中"，否则下次有人
       以为它只是文档、不是搜索行为。

## 怎么加一个可搜字段（问得最多，写成流程）

三步，缺一步都会出问题：

  1. **先确认列表上看得见这一列。** 看不见就不许加 —— 见下面那条铁律。
     看不见又确实需要搜的，正确做法是"加一列"（那是 UI 决定），
     而不是偷偷把它塞进搜索范围。
  2. 在该页的 `XXX_SEARCH_FIELDS` 里加一行 `"页面用名": (ORM 路径, "中文名")`。
     · 只放文本列（CharField/TextField）或 FK 的 `__name` / `__code`；
     · 路径最多一级 `__`（`sales_order__order_no` 可以，
       `customer__region__name` 这种跨两级 JOIN 会让列表出现重复行）；
     · **不许**放 DecimalField/IntegerField：`icontains "50"` 会命中 "500"。
  3. 加一条测试：造一条只有该字段含关键字的记录，断言能命中；
     再断言另一个字段不含关键字的记录不被命中（否则"范围变宽"这事没被守住）。

## ⚠ 铁律：白名单里的每一列，都必须能在列表上看见（2026-10-26）

用户报障：工单页搜「006」，结果里混进 3 张单号与 006 无关的工单。
逐列核对后：那 3 张的**产品编码**是 `P-LJ-006` —— 命中的是"隐藏列"
（列表「产品」列只渲染产品名称，编码在界面上任何地方都看不见）。

为什么这比"搜不到"更糟：**命中不可解释**。
用户看到的是一行没有 006 的记录，他能得出的唯一结论是"搜索坏了"，
于是不再信任搜索框 —— 而这个搜索框是全站 17 个列表页共用的。

判据：**搜索范围 = 用户能看见的东西**。
看不见的列参与匹配，等于系统在悄悄改口径，而改口径从不通知用户。
（审计出同类问题的三处：工单的产品编码、工艺路线的产品编码、
  销售订单的客户编码 + 产品编码。都已回收，原因写在各白名单的注释里。）
"""

import unicodedata

from django.db.models import Q
from rest_framework.exceptions import ValidationError

# 主键搜索的固定 key。为什么不叫 "pk" / "ID"：全站只认这一个写法，
# 大小写/别名一旦不统一，就会出现"传的是 ID、后端当成未知字段"的 400。
# （2026-10-25 起前端不再传 kw_field，但接口契约保留 —— 见 search_fields_payload）
SEARCH_ID = "id"

# 字段 key 的长度上限。key 是代码里的英文短标识（wo_no / customer），
# 40 已经远超实际需要；超长的基本是拼错的 URL 或攻击载荷，
# 提前挡掉比让它去查白名单更清楚（错误信息能直接说"太长了"）。
MAX_FIELD_KEY = 40


def _split_exact(raw):
    """把 kw 拆成 (真正要搜的文本, 是否精确匹配)。

    以 `=` 开头 = 精确匹配（`=WO-20261019-0012` 只命中完全相等的那条）。
    `=` 本身必须**剥掉**：留着它就成了"要找含等号的字符串"，
    用户搜什么都搜不到，还以为系统坏了。

    单独一个 `=`（剥完是空串）按"没搜"处理 —— 见 apply_search 规则 1：
    空关键词不过滤。这比"精确匹配空串"（会搜出所有空字段的行）更符合直觉。
    """
    kw = (raw or "").strip()
    if kw.startswith("="):
        return kw[1:].strip(), True
    return kw, False


def _pk_int(kw):
    """kw 能当主键用时返回 int，否则 None。

    三条都要满足：
      1. 是十进制数字（用 `isdecimal()` 而不是 `isdigit()`：
         `"²".isdigit()` 是 True，但 `int("²")` 会抛 ValueError → 500。
         搜索框里冒出上标字符并不罕见，复制粘贴就会带进来，
         而 500 的信号是"服务端有 bug"，真相只是"这不是数字"）；
      2. NFKC 归一后仍是同一串（全角 `"１２"` → `"12"`：中国人用全角输入
         也能按 ID 搜到，这是白捡的体验）；
      3. **是规范写法**：`str(int(kw)) == kw`。

    第 3 条是 2026-10-26 补的。原来只判 1、2，于是 `"006"` 被转成 6，
    顺手并上 `Q(pk=6)` —— 用户搜"006"却捞出一条编号毫无 006 的记录
    （它的 id 恰好是 6）。**带前导零的写法是"编号"，不是主键**：
    主键是 1、2、3…，写成 "006" 的那种属于文本（工单号 WO-…-006 里
    本来就含 006，走 icontains 自然命中）。
    判据就一句：`"006" != str(6)` → 不当主键。
    """
    if not kw:
        return None
    # 先对**原串**判 isdecimal：`"²".isdecimal()` 是 False（isdigit 才是 True），
    # 所以上标/罗马数字这类"看着像数字、int() 会炸或会误转"的字符在这里挡掉。
    # 不能只靠下面的 NFKC —— NFKC("²") = "2"，那就把上标当成了 2。
    if not kw.isdecimal():
        return None
    norm = unicodedata.normalize("NFKC", kw).strip()
    if not norm.isdecimal():
        return None
    try:
        value = int(norm)
    except (TypeError, ValueError):
        return None
    # 规范写法才认：`"006"` / `"6.0"` 一律不当主键
    return value if str(value) == norm else None


def _path_and_label(value):
    """把白名单的一项拆成 (ORM 路径, 中文名)。

    白名单有两种写法，这里都收：

        {"wo_no": "wo_no"}                     # 只有路径（中文名就用路径本身）
        {"wo_no": ("wo_no", "工单号")}          # 路径 + 下拉里显示的中文名

    为什么要两种：`apply_search()` 只关心路径（它不渲染界面），
    而 `/common/search-fields/` 要中文名。统一成一个元组会让"只想加个字段"
    的人写一堆括号；统一成字符串又会让下拉里显示 `customer__name` 这种
    只有程序员看得懂的名字。两种都收，各取所需。
    """
    if isinstance(value, (tuple, list)):
        path = value[0] if value else ""
        label = value[1] if len(value) > 1 else path
    else:
        path, label = value, value
    return str(path), str(label)


def _match_q(spec, kw, exact):
    """把白名单的**一项**变成一个 Q 条件。

    spec 支持两种形态：
      · 字符串：ORM 路径（绝大多数情况），直接 `__icontains` / `__iexact`；
      · 可调用对象 `fn(kw, exact) -> Q`：给"界面显示中文、库里存代码"的枚举字段用。

    为什么需要可调用形态（2026-10-25，派工单「车间」）：
    派工单表的 `workshop` 存的是 `bag` / `flexo` 这种代码，而界面上显示的是
    「制袋车间 / 柔印车间」。`workshop__icontains="制袋"` 永远命中不到 ——
    字段在下拉里存在、用户却搜不到，比没有这个字段更糟。
    这类字段的正确做法是"把用户输入的中文翻成代码再查"，那是一次**值映射**
    而不是一个 LIKE，光靠路径表达不了。所以白名单允许放一个小函数，
    由它自己决定怎么把关键词变成 Q。
    """
    if callable(spec):
        return spec(kw, exact)
    return Q(**{f"{spec}{'__iexact' if exact else '__icontains'}": kw})


def field_specs(field_map):
    """白名单 → {key: 过滤规格}（丢掉中文名，供过滤用）。

    注意 value 可能是字符串路径，也可能是 `_match_q` 里说的可调用对象，
    所以这里**不做 str() 转换** —— 转成字符串就把函数变成它的源码文本了。
    """
    out = {}
    for key, value in (field_map or {}).items():
        spec = value[0] if isinstance(value, (tuple, list)) and value else value
        out[key] = spec
    return out


def field_paths(field_map):
    """白名单 → {key: ORM 路径}；只保留**字符串路径**的项。

    给 `/common/search-fields/` 与错误提示用（那里只能展示文本）。
    可调用项没有路径，故不进这个字典 —— 但它的 key 仍然合法，
    见 `valid_keys()`。
    """
    return {key: str(spec) for key, spec in field_specs(field_map).items()
            if isinstance(spec, str)}


def valid_keys(field_map):
    """白名单里的合法 key（错误信息里要列出来，用户才知道能选什么）。"""
    return [SEARCH_ID] + list((field_map or {}).keys())


def apply_search(qs, request, field_map, none_qs=None):
    """在 queryset 上叠加"关键词 / 字段 / 主键"搜索，返回 (qs, applied_field)。

    :param qs:        已经做完数据范围（车间等）过滤的 queryset
    :param request:   DRF 的 request（要读 query_params 里的 kw / kw_field）
    :param field_map: 本页可搜字段白名单（见模块头的 ⚠）
    :param none_qs:   规则 2 命中"非数字 ID"时要返回的空集。
                      默认 `qs.none()`；需要保住 annotate 结果的调用方可以传自己的。
    :return:          (处理后的 queryset, 实际生效的字段 key)

    为什么返回值要带 applied_field：
      "ID 搜不到"和"ID 打错了"在界面上长得一模一样。把实际生效的字段带回去，
      将来视图/前端要提示"你输入的是 ID 但格式不对"时，后端已经算好了，
      不用为了这句话再改一次函数签名。

    **只过滤，不排序、不分页、不加 distinct** —— 理由见模块头最后一段。
    """
    params = request.query_params
    kw, exact = _split_exact(params.get("kw"))
    field = (params.get("kw_field") or "").strip()

    # ---- 规则 1：没有关键词就不动 queryset ----
    # 注意这里**不看 field**：kw 都空了，指定哪个字段都没意义。
    # （单独一个 "=" 也走这里：剥完是空串 = 用户还没输入要搜的内容）
    if not kw:
        return qs, ""

    if len(field) > MAX_FIELD_KEY:
        raise ValidationError({"detail": (
            f"kw_field 太长（最多 {MAX_FIELD_KEY} 个字符）：{field[:20]}…")})

    # 精确 / 模糊的区别集中在 _match_q 里（按 exact 选 iexact / icontains），
    # 不散到每个分支去写 —— 否则"某个字段忘了支持 ="这种 bug 会一直存在。

    # ---- 规则 2：按主键精确搜 ----
    if field == SEARCH_ID:
        pk_value = _pk_int(kw)
        if pk_value is None:
            # 空结果而不是 400：见模块头规则 2 的说明
            return (qs.none() if none_qs is None else none_qs), SEARCH_ID
        return qs.filter(pk=pk_value), SEARCH_ID

    specs = field_specs(field_map)

    # ---- 规则 3 / 5：指定了字段 ----
    if field:
        spec = specs.get(field)
        if spec is None:
            # **不许静默忽略**：忽略之后接口会返回"全字段搜索"的结果，
            # 用户以为"我按工单号搜的"，实际搜的是所有字段 ——
            # 这种"看起来生效了"的失败比报错难查十倍。
            raise ValidationError({"detail": (
                f"kw_field「{field}」不是本页可搜的字段。"
                f"可选：{valid_keys(field_map)}")})
        return qs.filter(_match_q(spec, kw, exact)), field

    # ---- 规则 4：不指定字段 → 白名单整组 OR ----
    # 一次 Q 拼完再 filter：写成 `qs.filter(A) | qs.filter(B)` 会产生 JOIN，
    # 同一条记录被匹配两次就出现重复行（本项目在 om/views.py 里踩过这个坑）。
    # 主键用 OR 并进同一个 Q，而不是再 filter 一次 —— 两次 filter 是 AND，
    # 会把"文本命中"和"主键命中"的交集当结果，等于什么都没加。
    # ⚠ 主键只在 kw 是**规范整数写法**时才并进来（`_pk_int`）：
    #   "006" 是编号写法，不当主键 6 用（2026-10-26 修）。
    q = Q()
    for spec in specs.values():
        q |= _match_q(spec, kw, exact)
    pk_value = _pk_int(kw)
    if pk_value is not None:
        q |= Q(pk=pk_value)
    return qs.filter(q), ""


def apply_search_rows(rows, request, field_map):
    """给"不是 queryset"的列表用的同款搜索（返回过滤后的 list）。

    为什么需要它：`/mdm/enums` 这类接口的数据来自内存里的字典/枚举，
    没有 ORM 可查。它们的搜索规则必须与查询集那套**一致**，
    否则同一个搜索框在"分类/单位"页和"产品"页行为不同，
    用户只会觉得"有时候搜得到、有时候搜不到"。

    与 apply_search 的差异（都是因为"没有表"）：
      · 没有主键：传 id 直接 400 并说明原因，而不是假装搜了；
      · 白名单的 value 是**行字典里的键**，不是 ORM 路径；
      · 大小写不敏感（与数据库 `icontains` / `iexact` 对齐）——
        用户不会去想"产品编码是大写还是小写"。
    """
    params = request.query_params
    kw, exact = _split_exact(params.get("kw"))
    field = (params.get("kw_field") or "").strip()

    if not kw:
        return rows
    if len(field) > MAX_FIELD_KEY:
        raise ValidationError({"detail": (
            f"kw_field 太长（最多 {MAX_FIELD_KEY} 个字符）：{field[:20]}…")})

    paths = field_paths(field_map)
    if field == SEARCH_ID:
        raise ValidationError({"detail": "该列表没有主键 ID，不能按 ID 搜"})
    if field and field not in paths:
        raise ValidationError({"detail": (
            f"kw_field「{field}」不是本页可搜的字段。"
            f"可选：{valid_keys(field_map)}")})

    keys = [paths[field]] if field else list(dict.fromkeys(paths.values()))
    needle = kw.lower()

    def hit(row):
        text = [str(row.get(k) or "").lower() for k in keys]
        # `=` 前缀 = 精确：整个单元格必须完全等于关键词（不分大小写）
        return any(t == needle for t in text) if exact else any(needle in t for t in text)

    return [r for r in rows if hit(r)]


# ==================== 字段清单（预留给后续高级筛选 / 多条件组合） ====================
# ⚠ 2026-10-25 起**前端不再请求这个接口**：界面上只有"一个输入框 + 搜索按钮"，
#   没有字段下拉，也就没有消费方。接口与登记表**故意保留**，原因有两个：
#     1) 后端 `kw_field` 契约还在（自动化调用 / 将来的多条件高级筛选要用）；
#     2) 字段白名单是"搜索框到底查哪几列"的唯一真相源，这份清单就是它的
#        对外视图 —— 排查"为什么搜不到某列"时直接 GET 一下就知道了。
#   前端不发请求也意味着：这里的任何改动都不会影响现有页面（纯后端能力）。
#
# view key 与前端 `PAGES` 的 key **必须一致**（将来谁要用就照这个 key 问）。
# 不一致的症状很隐蔽 —— 接口通、字段名也对，但按页面 key 查不到东西。
_REGISTRY = None


def _load_registry():
    """惰性构建 {view: 白名单}。

    为什么不在模块顶部 import 各 app 的 views：
    `common` 是被所有 app 依赖的底座（mdm/mes/om/wms 的 views 都 import
    common.api / common.scope）。若 common.search 在导入期反过来 import 它们，
    就会出现「mdm.views 导入 common.search → common.search 又导入 mdm.views」
    的循环导入，报错信息还指向一个毫不相干的模块。
    放到第一次请求时再导入：那时 Django 早已加载完所有 app，顺序不再是问题。

    为什么用 dict-of-dict 而不是新建一张表/一个 app：
    字段清单是**代码的一部分**（字段名改了，白名单不改就是错的）。
    存库会出现"库里有、代码里没有"的幽灵字段，下拉里选得到、搜了却没反应。
    """
    global _REGISTRY
    if _REGISTRY is not None:
        return _REGISTRY

    from common import sysviews, views as common_views
    from mdm import views as mdm_views
    from mes import views as mes_views
    from om import views as om_views
    from wms import views as wms_views

    _REGISTRY = {
        # 主数据
        "products": mdm_views.PRODUCT_SEARCH_FIELDS,
        "machines": mdm_views.MACHINE_SEARCH_FIELDS,
        "routes": mdm_views.ROUTE_SEARCH_FIELDS,
        # 订单
        "orders": om_views.SO_ORDER_SEARCH_FIELDS,
        "customers": om_views.CUSTOMER_SEARCH_FIELDS,
        "suppliers": om_views.SUPPLIER_SEARCH_FIELDS,
        # 生产
        "workorders": mes_views.WORKORDER_SEARCH_FIELDS,
        # 报工记录页与工单页是**同一个接口**（/mes/work-orders/），
        # 搜的也是同一批字段 —— 共用一份，避免两页的字段慢慢对不上。
        "reports": mes_views.WORKORDER_SEARCH_FIELDS,
        "dispatches": mes_views.DISPATCH_SEARCH_FIELDS,
        # 系统管理
        "users": sysviews.USER_SEARCH_FIELDS,
        "dicts": common_views.DICT_TYPE_SEARCH_FIELDS,
        # 产品分类 / 计量单位两页的数据源都是 /common/dict-items/
        # （见 app.js 里 PAGES.categories 的说明），所以共用一份。
        "categories": common_views.DICT_ITEM_SEARCH_FIELDS,
        "units": common_views.DICT_ITEM_SEARCH_FIELDS,
        # 仓储
        "wms_orders": wms_views.WMS_ORDER_SEARCH_FIELDS,
    }
    # 为什么这里**没有**开放平台/数字孪生那几页：
    # 它们的前端是自定义页（open.js / twin_*），不走通用列表的搜索框，
    # 登记了也没有消费方。登记表只放"真的会被前端问到的 PAGES key"——
    # 多登记的项会让"字段清单"看起来比实际能力更全，排查时会白找一圈。
    return _REGISTRY


def search_fields_payload(view):
    """组装 `/common/search-fields/` 的返回体。

    `id` 恒定排第一：它是"按 ID 搜"这个能力的入口，混在业务字段中间
    会让人以为它只是碰巧叫 id 的普通字段（有些表的业务字段也叫 id 语义）。

    返回的每项形状：{"key", "label", "kind"}。
    `kind` 现在只有 "id" / "text" 两种，前端据此换占位文案
    （ID 要提醒"只能是数字"）。留成字段而不是让前端猜 `key === 'id'`，
    是因为"哪种字段该怎么输入"是后端的知识，不该散到前端去。
    """
    fields = _load_registry().get(view)
    if fields is None:
        raise ValidationError({"detail": (
            f"view「{view}」没有登记可搜字段。已登记：{sorted(_load_registry())}"
            "（新增页面要支持按字段搜，先在对应 app 的 views 里声明 "
            "XXX_SEARCH_FIELDS，再登记到 common/search.py 的 _load_registry）")})

    out = [{"key": SEARCH_ID, "label": "ID", "kind": "id"}]
    for key, value in fields.items():
        _, label = _path_and_label(value)
        out.append({"key": key, "label": label, "kind": "text"})
    return {"view": view, "fields": out}
