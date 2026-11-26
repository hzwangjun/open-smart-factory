"""报表壳后端：仓储报表 / 生产报表（契约见 docs/report_contract.md）。

为什么单独一个 reports.py，而不是往 charts.py 里再加两个端点
----------------------------------------------------------
`charts.py` 的形态是「一个图一个端点」，返回 ECharts option 片段（x + series）。
报表是**一页一请求**：KPI 卡 + 3~4 个块 + 口径说明 + 降级提示必须来自同一次
取数、同一个 `generated_at`。拆成几次请求会出现两个后果：

1. KPI 与图不是同一时刻的数（一张单恰好在两次请求之间完工 → 页面对不上账）；
2. 哪一块失败就整页空一块，用户不知道"是没数据还是算不出来" ——
   而报表页恰恰要能解释"这块为什么没有"。

所以这里一次取数、一次组包；单块失败只降级那一块（status=unknown / 空 rows +
warning），**绝不整页 500**。契约里的 `null` 与 `0` 严格区分：
0 = 确实是 0；null = 不可算（无基准 / 混单位 / 无数据）。

口径归属（不许在本文件重写第二套）
----------------------------------
- 仓储：`common.scope.scoped(Inventory, "location__warehouse__workshop", shared=True)`、
  `scoped(StockMovement, "workshop", shared=True)` —— 与库存列表 / 流水列表同口径。
- 生产：`mes.scoping.visible_work_orders / scope_by_work_order / workshop_map`、
  `mes.services.counts_for_wo_output / last_step_ids`（末道工序判定只有一份）、
  `dashboard.metrics.achievement_by_unit`（达成率只有一份）。
- 时间窗：最近 N 天（含今天），东八区；分组一律 `TruncDate(..., tzinfo=当前时区)`
  或 `timezone.localtime(...)`，原因见 charts.py 头部的"时区分组"一段。
- 缺失日必须补 0：柱/折线图不补零会把两天前的柱子和今天并排画，用户会以为
  "中间那天没生产"而不是"产量为 0"。

`days` 参数：默认 30，夹 1..365；非数字回落 30，绝不 500。

v1.1（2026-10-29）两处口径变更（见 docs/report_contract.md §6）：
  · 生产报表计划量窗口基准 `created_at` → **`plan_start`**（为空回退 `created_at`
    并下发 `plan_start_missing` warning）；`report.plan_window_basis` 声明基准；
  · 仓储报表新增 `?stale_days=` 呆滞阈值（与 `?days=` 独立），
    下发 `report.stale_days`，影响 `stale_sku_count` 与 `stale_materials`。

v1.2（2026-10-30）两处新增（都是 additive，不改既有字段语义）：
  · **CSV 导出**：同一端点加 `?format=csv`（不新增第二个报表端点，也不引 openpyxl）。
    为什么在同一端点：CSV 与页面必须是同一次取数、同一份 payload、同一套口径；
    另开一个 `/reports/<code>/export/` 就等于允许两边各写一套组装逻辑，
    迟早出现"页面 7 种呆滞、导出的文件 9 种"。实现见 `_csv_response`。
  · **呆滞阈值可配置**：优先级 `?stale_days=` > `common.SiteConfig.stale_days` >
    常量 30，`report.stale_days_source` 下发"这次的值是哪来的"
    （`query`/`site`/`default`）—— 用户看到"45 天"时必须能知道是自己手改的 URL
    还是管理员改的站点配置，否则改完配置发现数字没变会以为是 bug。
    改配置的端点见 `report_settings`（仅管理员）。

响应结构严格照契约 §1（字段名、层级一个字都不改）；本文件不定义字段，
只实现。字段若有争议先改契约 + 前后端同步，不允许"先写一边再说"。
"""

import csv
import datetime
import io
import logging
from collections import defaultdict
from decimal import Decimal

from django.db.models import DecimalField, Max, Q, Sum
from django.db.models.functions import TruncDate
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from rest_framework.decorators import api_view, permission_classes
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.enums import Workshop, workshop_label
from common.models import SiteConfig
from common.scope import scoped, visible_workshops
from dashboard.metrics import achievement_by_unit
from mes.models import ReportRecord, WoStatus
from mes.scoping import scope_by_work_order, visible_work_orders, workshop_map
from mes.services import counts_for_wo_output, last_step_ids
from wms.models import Inventory, MovementType, StockMovement, Warehouse

logger = logging.getLogger(__name__)

DAYS_DEFAULT = 30
DAYS_MIN = 1
DAYS_MAX = 365

# 呆滞判定的默认年龄阈值（天）：最近 STALE_DAYS_DEFAULT 天内有出库 → 不算呆滞。
# 与 ?days= 是两个独立概念，见 _int_stale_days 的 docstring。
#
# ⚠ v1.2 起它是**最后一道兜底**，不再是"默认值"的唯一含义：
# 实际生效值 = ?stale_days= → SiteConfig.stale_days → 本常量。
# 常量留在代码里的意义是"配置读不出来时报表还能出数"，所以它必须存在且合理。
STALE_DAYS_DEFAULT = 30

# 阈值来源（随响应下发，前端据此显示"本次生效 N 天（来自站点配置）"）。
STALE_DAYS_SOURCE_QUERY = "query"
STALE_DAYS_SOURCE_SITE = "site"
STALE_DAYS_SOURCE_DEFAULT = "default"
_STALE_SOURCE_LABELS = {
    STALE_DAYS_SOURCE_QUERY: "URL 参数",
    STALE_DAYS_SOURCE_SITE: "站点配置",
    STALE_DAYS_SOURCE_DEFAULT: "系统默认",
}


def _stale_source_label(source):
    """来源 code → 中文。中文文案也在服务端给：前端不必维护第二份映射表。"""
    return _STALE_SOURCE_LABELS.get(source, _STALE_SOURCE_LABELS[
        STALE_DAYS_SOURCE_DEFAULT])

# 报表 code -> (标题, 副标题)。code 是契约锚点，改它等于改前端深链。
_REPORT_TITLES = {
    "warehouse": ("仓储报表", "吞吐 · 呆滞 · 周转"),
    "production": ("生产报表", "计划 · 产出 · 达成"),
}


# ==================== 小工具 ====================
def _int_days(request):
    """解析 ?days= 并夹到 1..365。

    为什么非法值回落 30 而不是报 400：报表页是只读看板，用户手改 URL 里的
    `days=abc` 时给他一张能看的报表比给一个红色错误页有用；而区间外的值
    （0 / 999999）仍然要夹住 —— 后者会让 SQLite 去截一个巨大日期区间。
    """
    try:
        n = int(request.query_params.get("days", DAYS_DEFAULT))
    except (TypeError, ValueError):
        n = DAYS_DEFAULT
    return max(DAYS_MIN, min(DAYS_MAX, n))


def _site_stale_days():
    """读站点配置里的呆滞阈值；读不到就返回 None（由调用方回落常量）。

    ## 为什么用 `filter(pk=1).values_list(...).first()` 而不是 `SiteConfig.load()`

    `SiteConfig.load()` 是 `get_or_create` —— 它在"库里没有这一行"时会**建一行**。
    报表接口全是 GET，一个 GET 顺手往数据库写一行，是那种"平时看不出来、
    审计时说不清"的副作用（并发下还可能撞唯一键）。所以报表侧只用**只读**写法：
    有就读，没有就当没配（None → 常量）。

    ## 为什么要 try/except 包住整个查询

    报表页的铁律是"宁可退化，不许白屏"。这个查询失败的现实原因有好几种：
      · 迁移还没跑（老库 / 新部署第一次启动，`stale_days` 列不存在 → OperationalError）；
      · 表被误删 / 连接池耗尽 → DatabaseError；
      · 以后有人手改过模型但忘了生成迁移 → ProgrammingError。
    任何一种都不该让**整张报表**变成 500 —— 呆滞阈值只有 1 个 KPI 和一个块用它，
    兜底成 30 天完全是用户可接受的降级，而白屏不是。

    ## 为什么读出来还要自己夹一次 1..365

    模型上的 validators **只在表单/序列化器校验时生效，数据库层不校验**。
    `SiteConfig.objects.update(stale_days=9999)`、脚本直写、老数据导入都能绕过它。
    阈值一旦是 0 或负数，呆滞窗口会算成空区间/反向区间，SQL 里变成
    "最近 -5 天内没出库" —— 结果不是报错，而是**所有物料都不算呆滞**（静默的错答案）。
    所以在离 SQL 最近的地方再夹一次。
    """
    try:
        value = (SiteConfig.objects
                 .filter(pk=SiteConfig.SINGLETON_PK)
                 .values_list("stale_days", flat=True)
                 .first())
    except Exception:
        # warning 而不是 exception：这是设计内的降级路径，不该触发 ERROR 级告警
        logger.warning("reports: 读 SiteConfig.stale_days 失败，回落到常量 %s 天",
                       STALE_DAYS_DEFAULT, exc_info=True)
        return None
    if value is None:
        # 库里没有这一行（新库/被清过）→ 视为"没配过"，与常量等价
        return None
    return max(DAYS_MIN, min(DAYS_MAX, int(value)))


def _stale_days_from_site():
    """站点配置层的解析结果 `(value, source)`；什么都没有就是常量 30。

    单独抽出来是为了让"设置页 GET"与"报表"共用同一条读路径 ——
    设置页显示的 45 与报表算的 45 必须来自同一个函数，否则会出现
    "设置页说 45、报表按 30 算"这种最难排查的不一致。
    """
    try:
        value = _site_stale_days()
    except Exception:
        # 第二层兜底：_site_stale_days 自己已经 try 过了，但它是可以被
        # monkeypatch / 被以后的重构换掉的，所以这一层不省 —— 报表不许 500。
        logger.warning("reports: 呆滞阈值站点配置解析异常，回落到常量 %s 天",
                       STALE_DAYS_DEFAULT, exc_info=True)
        value = None
    if value is None:
        return STALE_DAYS_DEFAULT, STALE_DAYS_SOURCE_DEFAULT
    return value, STALE_DAYS_SOURCE_SITE


def _int_stale_days(request):
    """解析呆滞阈值，返回 `(天数, 来源)`，来源 ∈ query / site / default。

    `days` 与 `stale_days` 是**两个独立参数**，不要合并：
      · `days`       = 报表统计窗口（趋势图看多少天、周转用多少天的出库）；
      · `stale_days` = 呆滞判定的年龄阈值（"多久没出库算呆滞"）。
    "看 90 天的趋势、只判 30 天呆滞"是完全合理的使用方式，合并就做不到了。
    生产报表忽略该参数（不报错）：呆滞是仓储概念。

    ## 优先级：URL `?stale_days=` > 站点配置 `SiteConfig.stale_days` > 常量 30

    为什么 URL 排在站点配置前面：站点配置是"全厂的默认口径"，
    URL 参数是"这一次我想换个值看看"。临时覆盖不能改掉全厂的默认值 ——
    否则任何人分享一个 `?stale_days=7` 的链接给别人，别人点开就被改了口径，
    而且**他不会知道**（配置是无形的，链接是有形的）。

    ## 非法 URL 值为什么回落到站点配置、而不是硬跳 30

    用户手改 URL 写成 `abc` 时，他真正想说的是"给我这张报表"，
    而不是"把阈值重置成系统默认"。站点配置 45 的情况下跳到 30，
    会让报表数字与设置页对不上，用户会以为报表没读配置。
    回落链路只有一条（URL → 站点 → 常量），每层都夹 1..365，任何一层都不 500。

    ## 为什么要把 source 一起返回

    "本次生效 45 天"这句话不说清来源，排查时就是猜：
    是管理员改的配置？是我 URL 里带的？还是配置读失败退回了 30？
    把来源随响应下发（`report.stale_days_source`），这三个问题的答案就在响应里。
    """
    raw = request.query_params.get("stale_days") if request is not None else None
    if raw is not None and str(raw).strip() != "":
        try:
            # 区间外的值仍然要夹住：0 / 999999 会让 SQL 去截一个反向或巨大日期区间，
            # 结果不是报错而是**算错**（见 _site_stale_days 的注释）。
            return (max(DAYS_MIN, min(DAYS_MAX, int(raw))),
                    STALE_DAYS_SOURCE_QUERY)
        except (TypeError, ValueError):
            # 非数字：不是 400，继续往下走站点配置（报表页不因为一个参数变错误页）
            pass
    return _stale_days_from_site()


def _date_range(days):
    """最近 N 天（含今天）的 date 列表，升序。"""
    today = timezone.localdate()
    start = today - datetime.timedelta(days=days - 1)
    return [start + datetime.timedelta(days=i) for i in range(days)]


def _fmt(d):
    return d.strftime("%Y-%m-%d")


def _num(v):
    """Decimal / None -> float。None 统一成 0（用于"确实为 0"的数量）。"""
    return float(v or 0)


def _r2(v):
    return round(_num(v), 2)


def _dec_sum(field="total"):
    """Sum 的 output_field：显式 Decimal，避免 SQLite 用 float 累加出尾数。

    同 charts.py 的 _dec_sum；两处各自定义是因为跨 app import 私有函数
    会让"图表口径"和"报表口径"耦合到同一个下划线函数上，改一处影响两页。
    """
    return DecimalField(max_digits=18, decimal_places=4)


def _start_dt(dates):
    """窗口起点（东八区当天 00:00 的 aware datetime）。"""
    return timezone.make_aware(
        datetime.datetime.combine(dates[0], datetime.time.min))


def _utc_window(dates):
    """返回 (窗口起点, 窗口终点) 两个 aware datetime；终点开区间。"""
    start = _start_dt(dates)
    return start, start + datetime.timedelta(days=len(dates))


def _unit_text(unit):
    return unit or "未标注"


def _units_text(units):
    return "/".join(_unit_text(u) for u in units)


def _mixed_hint(units):
    """混单位数量类指标的 hint（契约 §2：总量类 KPI 混单位时必须说明不可换算）。

    为什么 status=ok 也要给 hint：这个数**能算**（数量直接求和是项目既有做法），
    但不能拿去换算或算成本。只挂一个 flags 前端未必展示，所以用 hint 再说一次限制。
    """
    return ("存在多种单位（%s），总量为直接求和，仅用于数量级参考，"
            "不可换算或用于成本计算。" % _units_text(units))


def _unit_label(units, default=""):
    """把单位集合变成一个可展示的 unit 文案（KPI 卡右上角那个）。"""
    if len(units) == 1:
        return _unit_text(units[0])
    if len(units) > 1:
        return "（混合单位）"
    return default


def _scope_info():
    """契约 §1 的 report.scope：all / workshops / labels。"""
    shops = visible_workshops()
    if shops is None:
        return {"all": True, "workshops": [], "labels": []}
    codes = sorted(shops)
    return {
        "all": False,
        "workshops": codes,
        "labels": [workshop_label(c) for c in codes],
    }


def _kpi(key, label, value, unit, definition, status="ok", hint=None,
         flags=None):
    return {
        "key": key,
        "label": label,
        "value": value,
        "unit": unit,
        "status": status,
        "definition": definition,
        "hint": hint,
        "flags": list(flags or []),
    }


def _warning(code, severity, message):
    return {"code": code, "severity": severity, "message": message}


def _defn(key, label, unit, formula):
    return {"key": key, "label": label, "unit": unit, "formula": formula}


def _meta(code, request):
    """报表头部信息（内部同时带上 days/dates，供各块复用）。

    两个**按报表不同**的头部字段（2026-10-29 加，契约 docs/report_contract.md）：
      · warehouse  → `stale_days`：呆滞判定的年龄阈值（?stale_days=，默认 30）；
      · production → `plan_window_basis: "plan_start"`：计划量窗口基准，
                     工单按计划开始时间归属，plan_start 为空时回退创建时间。
    只放本报表有意义的字段：给仓储报表下发 plan_window_basis、给生产报表下发
    stale_days 都会让前端以为"这个参数对这张报表有用"，而实际被忽略。

    v1.2：仓储报表同时下发 `stale_days_source` / `stale_days_source_label`，
    说明"这个 45 是哪来的"（URL / 站点配置 / 系统默认）。两者都在 `_meta` 里
    一次取好，下游（definition 文案、CSV 注释、前端提示）统一用它，
    避免各自去猜来源。
    """
    title, subtitle = _REPORT_TITLES[code]
    days = _int_days(request)
    dates = _date_range(days)
    meta = {
        "code": code,
        "title": title,
        "subtitle": subtitle,
        "days": days,
        "dates": dates,
        "period": {
            "days": days,
            "start": _fmt(dates[0]),
            "end": _fmt(dates[-1]),
        },
        "generated_at": timezone.localtime().replace(microsecond=0).isoformat(),
        "scope": _scope_info(),
    }
    if code == "warehouse":
        stale_days, stale_source = _int_stale_days(request)
        meta["stale_days"] = stale_days
        meta["stale_days_source"] = stale_source
        meta["stale_days_source_label"] = _stale_source_label(stale_source)
    else:
        meta["plan_window_basis"] = "plan_start"
    return meta


def _envelope(meta, definitions, kpis, blocks, warnings):
    report = {
        "code": meta["code"],
        "title": meta["title"],
        "subtitle": meta["subtitle"],
        "period": meta["period"],
        "generated_at": meta["generated_at"],
        "scope": meta["scope"],
        "definitions": definitions,
    }
    # 条件字段：只在对应报表出现（见 _meta 的说明）
    if meta.get("stale_days") is not None:
        report["stale_days"] = meta["stale_days"]
        # 来源必须与值同时出现：只给值不给来源，用户无法判断"是不是我改的那次生效了"
        report["stale_days_source"] = meta.get("stale_days_source",
                                               STALE_DAYS_SOURCE_DEFAULT)
        report["stale_days_source_label"] = meta.get(
            "stale_days_source_label",
            _stale_source_label(meta.get("stale_days_source")))
    if meta.get("plan_window_basis"):
        report["plan_window_basis"] = meta["plan_window_basis"]
    return {
        "report": report,
        "kpis": kpis,
        "blocks": blocks,
        "warnings": warnings,
    }


def _empty_block(key, title, unit, definition, kind, columns=None):
    """取数失败时的块兜底：保留结构、清空数据 + status 由 warning 表达。"""
    block = {
        "kind": kind,
        "key": key,
        "title": title,
        "unit": unit,
        "definition": definition,
        "flags": [],
    }
    if kind == "trend":
        block["x"] = []
        block["series"] = []
    elif kind == "bars":
        block["items"] = []
    else:
        block["columns"] = columns or []
        block["rows"] = []
    return block


def _degraded_envelope(meta):
    """整页兜底：全部块算不出来时也不能 500，给一页可读的空态。"""
    return _envelope(
        meta, [], [], [],
        [_warning("report_failed", "warn",
                  "报表取数失败，本页暂时无法展示数据；请稍后刷新，"
                  "若持续失败请联系管理员。")])


# ==================== 仓储报表 ====================
def _warehouse_definitions(stale_days, source_label=""):
    """仓储口径表。stale_days 进 definition 文案 —— 呆滞判据依赖它，必须随响应下发。

    v1.2 起连**来源**也写进去：口径区是用户核对数字的第一落点，
    只写"最近 45 天内没有出库"而不写"45 是站点配置给的"，用户下次看到
    数字变化时仍然要重走一遍"我是不是带了个参数"的排查。
    """
    # 阈值既能来自 URL 也能来自站点配置，所以文案不再写死"?stale_days="
    stale_basis = (f"阈值 {stale_days} 天（来源：{source_label}）"
                   if source_label else f"阈值 {stale_days} 天")
    return [
        _defn("total_qty", "当前库存总量",
              "（混合单位）",
              "Σ Inventory.quantity（按物料/批次/库位/单位分行，跨单位直接求和，"
              "仅作数量级参考，不可换算）"),
        _defn("sku_count", "物料种类", "种", "按 material_code 去重后计数"),
        _defn("inbound_qty", "窗口入库量", "（混合单位）",
              "窗口内 StockMovement 中 mtype=inbound 的 quantity 求和"),
        _defn("outbound_qty", "窗口出库量", "（混合单位）",
              "窗口内 StockMovement 中 mtype=outbound 的 quantity 求和"),
        _defn("turnover_days", "库存周转天数", "天",
              "期末库存量 ÷ (窗口出库量 ÷ 窗口天数)，以期末代替平均，属估算；"
              "窗口出库=0 或跨单位时不可算（null）"),
        _defn("stale_sku_count", "呆滞物料数", "种",
              f"当前有库存、且最近 {stale_days} 天内没有出库流水的 material_code "
              f"去重计数（{stale_basis}；优先级：URL 参数 > 站点配置 > 系统默认）"),
        _defn("io_trend", "出入库吞吐", "（混合单位）",
              "按流水日期（东八区）分组，缺失日补 0；数量直接求和，不做单位换算"),
        _defn("stock_by_warehouse", "各仓库存量", "（混合单位）",
              "按仓库聚合 Inventory.quantity（空仓显示 0），取前 8，"
              "其余合并为「其他」"),
        _defn("stale_materials", "呆滞物料 Top 10", "",
              f"当前有库存、且最近 {stale_days} 天内无出库流水的物料（{stale_basis}）；"
              "停滞天数 = 今天 − 最近一条出库流水日期（全历史）；"
              "从未出库过则显示 null 并排最前"),
    ]


def _warehouse_facts(meta, warnings):
    """仓储报表的取数。每个数据组独立 try/except：一组失败不连坐其余组。"""
    dates = meta["dates"]
    days = meta["days"]
    start_dt, end_dt = _utc_window(dates)
    tz = timezone.get_current_timezone()

    inv_qs = scoped(Inventory, "location__warehouse__workshop", shared=True)
    mv_qs = scoped(StockMovement, "workshop", shared=True)
    # 窗口终点只用于过滤，不下发（契约 period 只给 start/end 两个日期）
    mv_window = mv_qs.filter(created_at__gte=start_dt, created_at__lt=end_dt)

    facts = {
        "inv_rows": [],
        "inv_units": [],
        "warehouses": [],
        "warehouse_qty": {},
        "inbound_qty": Decimal("0"),
        "outbound_qty": Decimal("0"),
        "inbound_units": [],
        "outbound_units": [],
        "movement_units": [],
        "in_by_day": {},
        "out_by_day": {},
        "stale": [],
        "outbound_codes": set(),
        "has_movement": False,
        "errors": set(),
    }

    # ---------- ① 库存聚合（每物料 + 单位一行）----------
    try:
        facts["inv_rows"] = list(
            inv_qs.values("material_code", "material_name", "unit")
            .annotate(qty=Sum("quantity", output_field=_dec_sum()))
            .order_by("material_code", "unit"))
        facts["inv_units"] = sorted({(r["unit"] or "") for r in facts["inv_rows"]})
        facts["warehouse_qty"] = {
            r["location__warehouse_id"]: r["qty"]
            for r in (inv_qs.values("location__warehouse_id")
                      .annotate(qty=Sum("quantity", output_field=_dec_sum())))
        }
    except Exception:
        logger.exception("reports.warehouse: 库存汇总失败")
        facts["errors"].add("inventory")
        warnings.append(_warning(
            "block_failed", "warn", "库存汇总取数失败，库存类指标已置为不可算。"))

    # ---------- ② 仓库清单（含空仓 —— 契约要求空仓也要出现）----------
    try:
        facts["warehouses"] = list(
            scoped(Warehouse, "workshop", shared=True)
            .values("id", "code", "name").order_by("code"))
    except Exception:
        logger.exception("reports.warehouse: 仓库清单取数失败")
        facts["errors"].add("warehouse")
        warnings.append(_warning(
            "block_failed", "warn", "仓库清单取数失败，各仓库存块已置为空。"))

    # ---------- ③ 窗口内流水（入/出总量 + 单位 + 按天）----------
    try:
        facts["has_movement"] = mv_window.exists()
        facts["inbound_units"] = sorted(
            {u or "" for u in mv_window.filter(mtype=MovementType.INBOUND)
             .values_list("unit", flat=True).distinct()})
        facts["outbound_units"] = sorted(
            {u or "" for u in mv_window.filter(mtype=MovementType.OUTBOUND)
             .values_list("unit", flat=True).distinct()})
        facts["movement_units"] = sorted(
            {u or "" for u in mv_window.values_list("unit", flat=True).distinct()})
        facts["inbound_qty"] = mv_window.filter(
            mtype=MovementType.INBOUND).aggregate(
                q=Sum("quantity", output_field=_dec_sum()))["q"] or Decimal("0")
        facts["outbound_qty"] = mv_window.filter(
            mtype=MovementType.OUTBOUND).aggregate(
                q=Sum("quantity", output_field=_dec_sum()))["q"] or Decimal("0")

        daily = (mv_window.filter(mtype__in=[MovementType.INBOUND,
                                             MovementType.OUTBOUND])
                 .annotate(day=TruncDate("created_at", tzinfo=tz))
                 .values("day", "mtype")
                 .annotate(q=Sum("quantity", output_field=_dec_sum())))
        for row in daily:
            bucket = (facts["in_by_day"] if row["mtype"] == MovementType.INBOUND
                      else facts["out_by_day"])
            bucket[row["day"]] = bucket.get(row["day"], Decimal("0")) + (
                row["q"] or Decimal("0"))
    except Exception:
        logger.exception("reports.warehouse: 流水汇总失败")
        facts["errors"].add("movement")
        warnings.append(_warning(
            "block_failed", "warn", "出入库流水取数失败，吞吐类指标与趋势块已置空。"))

    # ---------- ④ 呆滞判定（阈值 = stale_days，**与报表窗口 days 独立**）----------
    try:
        # 呆滞判据：当前有库存 且 最近 stale_days 天内无出库流水。
        # 这里的窗口**不是**报表的统计窗口：看 90 天吞吐趋势时仍然只判 30 天呆滞
        # 是正常用法（前端下拉 30/60/90 改的就是这个阈值，不是 days）。
        stale_days = meta["stale_days"]
        stale_start_dt, stale_end_dt = _utc_window(_date_range(stale_days))
        facts["outbound_codes"] = set(
            mv_qs.filter(mtype=MovementType.OUTBOUND,
                         created_at__gte=stale_start_dt,
                         created_at__lt=stale_end_dt)
            .values_list("material_code", flat=True).distinct())
        # "最近一次出库"取全历史：停滞天数要回答"到底多久没动了"，
        # 不能只看到阈值窗（否则 100 天没动的物料会被显示成 null/未知）。
        last_out = {
            r["material_code"]: r["last"]
            for r in (mv_qs.filter(mtype=MovementType.OUTBOUND)
                      .values("material_code")
                      .annotate(last=Max("created_at")))
        }
        qty_by_mat = defaultdict(Decimal)
        units_by_mat = defaultdict(set)
        name_by_mat = {}
        for row in facts["inv_rows"]:
            code = row["material_code"]
            qty_by_mat[code] += row["qty"] or Decimal("0")
            units_by_mat[code].add(row["unit"] or "")
            if row["material_name"] and code not in name_by_mat:
                name_by_mat[code] = row["material_name"]
        today = timezone.localdate()
        stale = []
        for code, qty in qty_by_mat.items():
            if code in facts["outbound_codes"]:
                continue            # 阈值窗内有出库 → 不算呆滞
            if not (qty or 0) > 0:
                continue            # 账面为 0 的行不算"当前有库存"
            last = last_out.get(code)
            last_date = timezone.localtime(last).date() if last else None
            stale.append({
                "material_code": code,
                "material_name": name_by_mat.get(code, ""),
                "quantity": _r2(qty),
                "units": units_by_mat[code],
                "last_out": last_date,
                "days_idle": (today - last_date).days if last_date else None,
            })
        # 排序：从未出库（days_idle=null）排最前，其余按停滞天数降序
        stale.sort(key=lambda r: (0 if r["days_idle"] is None else 1,
                                  -(r["days_idle"] or 0)))
        facts["stale"] = stale
    except Exception:
        logger.exception("reports.warehouse: 呆滞物料取数失败")
        facts["errors"].add("stale")
        warnings.append(_warning(
            "block_failed", "warn", "呆滞物料取数失败，该块已置为空表。"))

    return facts


def _build_warehouse(request, meta):
    warnings = []
    facts = _warehouse_facts(meta, warnings)
    days = meta["days"]
    stale_days = meta["stale_days"]
    # 阈值来源的中文（URL 参数 / 站点配置 / 系统默认）。下面 KPI 与块的 definition
    # 都拼这一份 —— 文案只有一处来源，改措辞不用改三遍。
    stale_basis = f"阈值 {stale_days} 天（来源：{meta['stale_days_source_label']}）"
    dates = meta["dates"]
    today_fmt = _fmt(dates[-1])

    inv_units = facts["inv_units"]
    mixed_inv = len(inv_units) > 1
    total_qty = round(sum(_r2(r["qty"]) for r in facts["inv_rows"]), 2)
    sku_count = len({r["material_code"] for r in facts["inv_rows"]})
    warehouse_count = len(facts["warehouses"])

    inbound_qty = _r2(facts["inbound_qty"])
    outbound_qty = _r2(facts["outbound_qty"])
    mixed_in = len(facts["inbound_units"]) > 1
    mixed_out = len(facts["outbound_units"]) > 1

    # ---------- KPI（固定 7 个，顺序即展示顺序）----------
    kpis = []

    kpis.append(_kpi(
        "total_qty", "当前库存总量", total_qty, _unit_label(inv_units),
        "Σ Inventory.quantity（当前时点可见库存行的数量直接求和）",
        status="empty" if not facts["inv_rows"] else "ok",
        hint=(_mixed_hint(inv_units) if mixed_inv
              else None if facts["inv_rows"] else "当前没有任何库存记录。"),
        flags=["mixed_unit"] if mixed_inv else []))

    kpis.append(_kpi(
        "sku_count", "物料种类", sku_count, "种",
        "按 material_code 去重计数",
        status="empty" if not sku_count else "ok",
        hint=None if sku_count else "当前没有任何库存记录。"))

    kpis.append(_kpi(
        "warehouse_count", "仓库数", warehouse_count, "个",
        "当前可见仓库数（含空仓）",
        status="empty" if not warehouse_count else "ok",
        hint=None if warehouse_count else "当前没有可见仓库。"))

    kpis.append(_kpi(
        "inbound_qty", "窗口入库量", inbound_qty, _unit_label(facts["inbound_units"]),
        f"最近 {days} 天内 mtype=inbound 的 StockMovement.quantity 求和",
        status="ok" if facts["has_movement"] or inbound_qty else "empty",
        hint=(_mixed_hint(facts["inbound_units"]) if mixed_in
              else None if (facts["has_movement"] or inbound_qty)
              else "窗口内没有入库流水。"),
        flags=["mixed_unit"] if mixed_in else []))

    kpis.append(_kpi(
        "outbound_qty", "窗口出库量", outbound_qty, _unit_label(facts["outbound_units"]),
        f"最近 {days} 天内 mtype=outbound 的 StockMovement.quantity 求和",
        status="ok" if facts["has_movement"] or outbound_qty else "empty",
        hint=(_mixed_hint(facts["outbound_units"]) if mixed_out
              else None if (facts["has_movement"] or outbound_qty)
              else "窗口内没有出库流水。"),
        flags=["mixed_unit"] if mixed_out else []))

    # 周转天数：比率类。混单位 / 窗口无出库一律 null（§0 铁律），不硬算。
    turnover_units = sorted(set(inv_units) | set(facts["outbound_units"]))
    turnover_flags = ["estimated"]
    if mixed_inv or mixed_out:
        turnover_flags.append("mixed_unit")
        turnover_value, turnover_status = None, "unknown"
        turnover_hint = ("库存或出库量跨多种单位（%s），周转天数不能把不同单位"
                         "相除；请按单位分别核对。" % _units_text(turnover_units))
    elif outbound_qty == 0:
        turnover_value, turnover_status = None, "unknown"
        turnover_hint = "窗口内无出库，不可计算（分母为 0）。"
    else:
        turnover_value = round(total_qty * days / outbound_qty, 2)
        turnover_status, turnover_hint = "ok", None
    kpis.append(_kpi(
        "turnover_days", "库存周转天数", turnover_value, "天",
        f"期末库存量 ÷ (窗口出库量 ÷ 窗口天数)，窗口 {days} 天；"
        "以期末代替平均，属估算",
        status=turnover_status, hint=turnover_hint, flags=turnover_flags))

    stale_count = len(facts["stale"])
    kpis.append(_kpi(
        "stale_sku_count", "呆滞物料数", stale_count, "种",
        f"当前有库存、且最近 {stale_days} 天内无出库流水的 material_code "
        f"去重计数（{stale_basis}）",
        status="empty" if not facts["inv_rows"] else "ok",
        hint=None if facts["inv_rows"] else "当前没有任何库存记录。"))

    # ---------- 块（固定 3 个）----------
    blocks = []

    # ① 出入库吞吐趋势
    try:
        io_flags = ["mixed_unit"] if len(facts["movement_units"]) > 1 else []
        io_series = [
            {"name": "入库", "type": "bar",
             "data": [_r2(facts["in_by_day"].get(d)) for d in dates]},
            {"name": "出库", "type": "bar",
             "data": [_r2(facts["out_by_day"].get(d)) for d in dates]},
        ]
        blocks.append({
            "kind": "trend",
            "key": "io_trend",
            "title": "出入库吞吐",
            "unit": _unit_label(facts["movement_units"], "（混合单位）"),
            "definition": "按流水日期（东八区）分组，缺失日补 0；"
                          "数量直接求和，不做单位换算",
            "flags": io_flags,
            "x": [_fmt(d) for d in dates],
            "series": io_series,
        })
    except Exception:
        logger.exception("reports.warehouse: io_trend 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「出入库吞吐」块组装失败，已置为空图。"))
        blocks.append(_empty_block("io_trend", "出入库吞吐", "（混合单位）",
                                   "按流水日期分组、缺失日补 0", "trend"))

    # ② 各仓库存量（top 8 + 其他；空仓显示 0）
    try:
        items = []
        for wh in facts["warehouses"]:
            items.append({
                "label": wh["name"],
                "sublabel": wh["code"],
                "value": _r2(facts["warehouse_qty"].get(wh["id"])),
            })
        items.sort(key=lambda it: it["value"], reverse=True)
        if len(items) > 8:
            rest = items[8:]
            items = items[:8] + [{
                "label": "其他",
                "sublabel": "",
                "value": round(sum(it["value"] for it in rest), 2),
            }]
        blocks.append({
            "kind": "bars",
            "key": "stock_by_warehouse",
            "title": "各仓库存量",
            "unit": _unit_label(inv_units, "（混合单位）"),
            "definition": "按仓库聚合 Inventory.quantity（空仓显示 0），"
                          "取前 8，其余合并为「其他」",
            "flags": ["mixed_unit"] if mixed_inv else [],
            "items": items,
        })
    except Exception:
        logger.exception("reports.warehouse: stock_by_warehouse 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「各仓库存量」块组装失败，已置为空图。"))
        blocks.append(_empty_block("stock_by_warehouse", "各仓库存量",
                                   "（混合单位）", "按仓库聚合 Inventory.quantity",
                                   "bars"))

    # ③ 呆滞物料 Top 10
    try:
        rows = [{
            "material_code": r["material_code"],
            "material_name": r["material_name"],
            "quantity": r["quantity"],
            "unit": (next(iter(r["units"])) if len(r["units"]) == 1 else None),
            "last_out": _fmt(r["last_out"]) if r["last_out"] else None,
            "days_idle": r["days_idle"],
        } for r in facts["stale"][:10]]
        blocks.append({
            "kind": "table",
            "key": "stale_materials",
            "title": "呆滞物料 Top 10",
            "unit": "",
            "definition": f"当前有库存、且最近 {stale_days} 天内无出库流水的物料"
                          f"（{stale_basis}）；"
                          "停滞天数 = 今天 − 最近一条出库流水日期（全历史）；"
                          "从未出库显示 null 并排最前",
            "flags": [],
            "columns": [
                {"key": "material_code", "label": "物料编码", "align": "left"},
                {"key": "material_name", "label": "物料名称", "align": "left"},
                {"key": "quantity", "label": "数量", "align": "right"},
                {"key": "unit", "label": "单位", "align": "left"},
                {"key": "last_out", "label": "最近出库", "align": "left"},
                {"key": "days_idle", "label": "停滞天数", "align": "right"},
            ],
            "rows": rows,
        })
    except Exception:
        logger.exception("reports.warehouse: stale_materials 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「呆滞物料」块组装失败，已置为空表。"))
        blocks.append(_empty_block("stale_materials", "呆滞物料 Top 10", "",
                                   f"当前有库存、最近 {stale_days} 天内无出库流水",
                                   "table"))

    # ---------- warnings ----------
    all_units = sorted(set(inv_units) | set(facts["movement_units"]))
    if len(all_units) > 1:
        warnings.append(_warning(
            "mixed_unit", "warn",
            "库存/流水存在多种单位（%s），总量已直接求和，"
            "不可用于换算或成本计算；周转天数等比率指标已置为不可算。"
            % _units_text(all_units)))
    if not facts["has_movement"]:
        warnings.append(_warning(
            "no_data", "info",
            f"最近 {days} 天（{_fmt(dates[0])} ~ {today_fmt}）内没有任何出入库流水。"))

    return _envelope(meta, _warehouse_definitions(
        stale_days, meta["stale_days_source_label"]), kpis, blocks, warnings)


# ==================== 生产报表 ====================
# 计划量窗口基准（2026-10-29 改）：plan_start 优先，缺失回退 created_at。
# 为什么改：按创建时间归属会把"几天前下的单、这周才开工"的计划量算到下单那周，
# 与按 actual_end/reported_at 统计的完工/产出错位，达成率的分子分母不在同一期间。
# 代价：plan_start 为空的工单必须回退并显式告知（warning plan_start_missing），
# 不能静默丢单 —— "漏计有角标可以补，错计没有角标"。
PLAN_WINDOW_BASIS = "plan_start"


def _production_definitions():
    return [
        _defn("plan_qty", "计划量", "（混合单位）",
              "计划开始时间（plan_start）落在窗口内的工单 plan_qty 求和；"
              "plan_start 为空回退工单创建时间（created_at）；"
              "跨计量单位直接求和，仅作数量级参考"),
        _defn("good_qty", "良品量", "（混合单位）",
              "同一批窗口工单（按 plan_start 归属、缺失回退 created_at）的 "
              "good_qty 求和（工单台账口径）"),
        _defn("scrap_qty", "报废量", "（混合单位）",
              "同一批窗口工单（按 plan_start 归属、缺失回退 created_at）的 "
              "scrap_qty 求和（工单台账口径）"),
        _defn("finished_wo", "完工工单数", "单",
              "status='done' 且 actual_end 落在窗口内的工单数（按完工时刻，"
              "不按创建时刻）"),
        _defn("achievement_rate", "达成率", "%",
              "Σ工单良品量 ÷ Σ工单计划量 × 100（同一批按 plan_start 归属的工单）；"
              "工单跨计量单位时不可计算（null）"),
        _defn("reported_qty", "报工量", "（混合单位）",
              "窗口内报工流水按 mes.services.counts_for_wo_output 只计末道工序产出"
              "后求和（与生产趋势图同一判定函数）"),
        _defn("output_trend", "产出趋势", "（混合单位）",
              "按报工日（东八区）分组，只计末道工序产出；缺失日补 0；"
              "报工量与良品量来自报工流水"),
        _defn("workshop_achievement", "各车间达成率", "%",
              "对同一批窗口工单（按 plan_start 归属）按派工单的唯一车间归并"
              "计划量/良品量后算达成率；跨车间或未派工不摊派；"
              "无计划量或跨单位 → null"),
        _defn("by_unit", "按计量单位", "（混合单位）",
              "对同一批窗口工单（按 plan_start 归属）按产品计量单位分组统计"
              "工单数/计划量/良品量/达成率；该单位计划量为 0 时达成率为 null"),
        _defn("scrap_top", "报废率 Top 5", "%",
              "报废率 = Σscrap_qty ÷ Σfinished_qty × 100（分母用完工量，含报废），"
              "取同一批窗口工单中完工量>0 的产品 Top 5"),
    ]


def _production_facts(meta, warnings):
    dates = meta["dates"]
    days = meta["days"]
    start_dt, end_dt = _utc_window(dates)

    facts = {
        "unit_rows": [],
        "unit_count": 0,
        "rate": None,
        "plan": 0.0,
        "good": 0.0,
        "scrap": 0.0,
        "units": [],
        "finished_wo": 0,
        "reported_qty": 0.0,
        "report_units": [],
        "day_qty": {},
        "day_good": {},
        "ws_plan": {},
        "ws_good": {},
        "ws_units": {},
        "scrap_top": [],
        "has_wo": False,
        "plan_start_fallback": 0,
        "has_report": False,
        "errors": set(),
    }

    # ---------- ① 窗口工单：计划 / 良品 / 报废 / 按单位（复用 metrics）----------
    #
    # 窗口归属（2026-10-29 改口径）：**plan_start 优先，为空回退 created_at**。
    # 为什么不再按 created_at：计划量回答的是"这几天**计划要干**多少"，
    # 而工单可能是上周下的、这周才开工；按创建时间归属会把计划量算到上周，
    # 与按 actual_end / reported_at 统计的完工、产出错位，达成率的分子分母
    # 不在同一期间。代价是历史工单 plan_start 可能为空（实测 88 张中 8 张），
    # 这类必须回退并显式发 warning，不能静默丢掉。
    #
    # ⚠ 同一批工单必须同时喂给 plan/good/scrap/achievement/by_unit/scrap_top，
    # 不许一个 KPI 按 plan_start、另一个按 created_at —— 否则"计划量"和
    # "良品量"根本不是同一批工单的和，达成率会被算成两个集合的比值。
    wo_qs = None
    try:
        base = visible_work_orders()
        in_plan_window = Q(plan_start__gte=start_dt, plan_start__lt=end_dt)
        fallback_to_created = Q(plan_start__isnull=True,
                                created_at__gte=start_dt,
                                created_at__lt=end_dt)
        wo_qs = base.filter(in_plan_window | fallback_to_created)
        # 回退工单数只统计"真正落进窗口"的那部分（否则 warning 会虚高）
        facts["plan_start_fallback"] = base.filter(fallback_to_created).count()
        facts["has_wo"] = wo_qs.exists()
        # 达成率只有一个口径来源：dashboard.metrics.achievement_by_unit。
        # 本文件不自己写"按单位分组再相除"，否则首页与报表会各算一个数。
        rows, rate, unit_count = achievement_by_unit(wo_qs)
        facts["unit_rows"] = rows
        facts["rate"] = rate
        facts["unit_count"] = unit_count
        facts["units"] = [r["unit"] for r in rows]
        facts["plan"] = round(sum(r["plan"] for r in rows), 2)
        facts["good"] = round(sum(r["good"] for r in rows), 2)
        facts["scrap"] = _r2(wo_qs.aggregate(
            q=Sum("scrap_qty", output_field=_dec_sum()))["q"])
    except Exception:
        logger.exception("reports.production: 工单汇总失败")
        facts["errors"].add("workorder")
        warnings.append(_warning(
            "block_failed", "warn",
            "工单汇总取数失败，计划/良品/报废/达成率类指标已置为不可算。"))

    # ---------- ② 完工工单数（actual_end 落在窗口）----------
    try:
        facts["finished_wo"] = (
            visible_work_orders()
            .filter(status=WoStatus.DONE,
                    actual_end__gte=start_dt, actual_end__lt=end_dt)
            .count())
    except Exception:
        logger.exception("reports.production: 完工工单数失败")
        facts["errors"].add("finished")
        warnings.append(_warning(
            "block_failed", "warn", "完工工单数取数失败，该指标已置为不可算。"))

    # ---------- ③ 报工流水：只计末道工序（唯一判定函数）----------
    try:
        raw_reports = list(
            scope_by_work_order(ReportRecord)
            .filter(reported_at__gte=start_dt, reported_at__lt=end_dt)
            .select_related("dispatch", "work_order__product"))
        # 末道工序一次查完（2 条 SQL），不要每张工单查一次
        last_steps = last_step_ids({r.work_order_id for r in raw_reports})
        day_qty = defaultdict(Decimal)
        day_good = defaultdict(Decimal)
        report_units = set()
        reported_total = Decimal("0")
        counted_any = False
        for rec in raw_reports:
            counted = counts_for_wo_output(
                last_step_id=last_steps.get(rec.work_order_id),
                dispatch_step_id=(rec.dispatch.step_id if rec.dispatch_id
                                  else None),
                has_dispatch=bool(rec.dispatch_id))
            if not counted:
                # 中间工序的报工不计入产出（实物还在产线上）
                continue
            counted_any = True
            day = timezone.localtime(rec.reported_at).date()
            qty = rec.qty or Decimal("0")
            good = rec.good_qty or Decimal("0")
            day_qty[day] += qty
            day_good[day] += good
            reported_total += qty
            product_unit = (rec.work_order.product.unit
                            if rec.work_order_id else "")
            report_units.add(rec.unit or product_unit or "")
        facts["day_qty"] = dict(day_qty)
        facts["day_good"] = dict(day_good)
        facts["report_units"] = sorted(report_units)
        facts["reported_qty"] = _r2(reported_total)
        facts["has_report"] = counted_any
    except Exception:
        logger.exception("reports.production: 报工流水汇总失败")
        facts["errors"].add("report")
        warnings.append(_warning(
            "block_failed", "warn",
            "报工流水取数失败，报工量与产出趋势块已置空。"))

    # ---------- ④ 各车间达成率（唯一车间归并，不摊派）----------
    try:
        if wo_qs is not None:
            ws_of = workshop_map(wo_qs)
            plan_by = defaultdict(Decimal)
            good_by = defaultdict(Decimal)
            units_by = defaultdict(set)
            for row in wo_qs.values("id", "plan_qty", "good_qty",
                                    "product__unit"):
                ws = ws_of.get(row["id"])
                if ws is None:
                    continue        # 未派工 / 跨车间：不摊派到任何车间
                plan_by[ws] += row["plan_qty"] or Decimal("0")
                good_by[ws] += row["good_qty"] or Decimal("0")
                units_by[ws].add(row["product__unit"] or "")
            facts["ws_plan"] = dict(plan_by)
            facts["ws_good"] = dict(good_by)
            facts["ws_units"] = {k: sorted(v) for k, v in units_by.items()}
    except Exception:
        logger.exception("reports.production: 车间达成率取数失败")
        facts["errors"].add("workshop")
        warnings.append(_warning(
            "block_failed", "warn",
            "各车间达成率取数失败，该块已置为空图。"))

    # ---------- ⑤ 报废率 Top 5（按产品）----------
    try:
        if wo_qs is not None:
            scored = []
            for row in (wo_qs.filter(finished_qty__gt=0)
                        .values("product_id", "product__name")
                        .annotate(
                            total=Sum("finished_qty",
                                      output_field=_dec_sum()),
                            scrap=Sum("scrap_qty",
                                      output_field=_dec_sum()))
                        .order_by()):
                total = _num(row["total"])
                if total <= 0:
                    continue
                rate = round(_num(row["scrap"]) / total * 100, 2)
                if rate <= 0:
                    continue
                scored.append({
                    # 列定义只有 产品/报废率/报废量/完工量，不塞契约外的字段
                    "product": row["product__name"] or row["product_id"],
                    "scrap_rate": rate,
                    "scrap_qty": _r2(row["scrap"]),
                    "finished_qty": round(total, 2),
                })
            scored.sort(key=lambda r: r["scrap_rate"], reverse=True)
            facts["scrap_top"] = scored[:5]
    except Exception:
        logger.exception("reports.production: 报废率 Top 取数失败")
        facts["errors"].add("scrap")
        warnings.append(_warning(
            "block_failed", "warn", "报废率 Top 5 取数失败，该块已置为空表。"))

    return facts


def _build_production(request, meta):
    warnings = []
    facts = _production_facts(meta, warnings)
    days = meta["days"]
    dates = meta["dates"]
    today_fmt = _fmt(dates[-1])

    units = [u for u in facts["units"]]
    mixed_unit = facts["unit_count"] > 1
    mixed_report = len(facts["report_units"]) > 1
    unit_label = _unit_label(units, "")

    # ---------- KPI（固定 6 个）----------
    kpis = []

    kpis.append(_kpi(
        "plan_qty", "计划量", facts["plan"], unit_label,
        f"计划开始时间（plan_start）落在最近 {days} 天内的工单 plan_qty 求和；"
        "plan_start 为空回退工单创建时间（created_at）",
        status="empty" if not facts["has_wo"] else "ok",
        hint=(_mixed_hint(units) if mixed_unit
              else None if facts["has_wo"] else "窗口内没有工单。"),
        flags=["mixed_unit"] if mixed_unit else []))

    kpis.append(_kpi(
        "good_qty", "良品量", facts["good"], unit_label,
        f"同一批窗口工单（按 plan_start 归属、缺失回退 created_at）的 "
        "good_qty 求和（工单台账口径，不是报工流水）",
        status="empty" if not facts["has_wo"] else "ok",
        hint=(_mixed_hint(units) if mixed_unit
              else None if facts["has_wo"] else "窗口内没有工单。"),
        flags=["mixed_unit"] if mixed_unit else []))

    kpis.append(_kpi(
        "scrap_qty", "报废量", facts["scrap"], unit_label,
        f"同一批窗口工单（按 plan_start 归属、缺失回退 created_at）的 "
        "scrap_qty 求和（工单台账口径）",
        status="empty" if not facts["has_wo"] else "ok",
        hint=(_mixed_hint(units) if mixed_unit
              else None if facts["has_wo"] else "窗口内没有工单。"),
        flags=["mixed_unit"] if mixed_unit else []))

    kpis.append(_kpi(
        "finished_wo", "完工工单数", facts["finished_wo"], "单",
        f"实际完工时间（actual_end）落在最近 {days} 天内的已完工工单数",
        status="empty" if not facts["finished_wo"] else "ok",
        hint=None if facts["finished_wo"]
        else "窗口内没有完工的工单（按实际完工时间判定）。"))

    # 达成率：比率类。跨单位一律 null（§0 铁律），不硬算。
    if mixed_unit:
        achieve_value, achieve_status = None, "unknown"
        achieve_hint = ("工单跨多种计量单位（%s），达成率没有业务含义 —— "
                        "不能把米、个、卷相加后相除。" % _units_text(units))
    elif facts["plan"] <= 0:
        achieve_value, achieve_status = None, "unknown"
        achieve_hint = "窗口内计划量为 0，没有分母，达成率不可计算。"
    else:
        achieve_value, achieve_status = facts["rate"], "ok"
        achieve_hint = None
    kpis.append(_kpi(
        "achievement_rate", "达成率", achieve_value, "%",
        "Σ工单良品量 ÷ Σ工单计划量 × 100（同一批按 plan_start 归属的工单；"
        "单位唯一时才给数）",
        status=achieve_status, hint=achieve_hint,
        flags=["mixed_unit"] if mixed_unit else []))

    kpis.append(_kpi(
        "reported_qty", "报工量", facts["reported_qty"],
        _unit_label(facts["report_units"], ""),
        f"最近 {days} 天报工流水中，只计末道工序产出（counts_for_wo_output）"
        "的 qty 求和",
        status="ok" if facts["has_report"] else "empty",
        hint=(_mixed_hint(facts["report_units"]) if mixed_report
              else None if facts["has_report"]
              else "窗口内没有可计入产出的报工（只计末道工序）。"),
        flags=["mixed_unit"] if mixed_report else []))

    # ---------- 块（固定 4 个）----------
    blocks = []

    # ① 产出趋势（报工量 / 良品量，按天补 0）
    try:
        blocks.append({
            "kind": "trend",
            "key": "output_trend",
            "title": "产出趋势",
            "unit": _unit_label(facts["report_units"], "（混合单位）"),
            "definition": "按报工日（东八区）分组，只计末道工序产出；"
                          "缺失日补 0",
            "flags": ["mixed_unit"] if mixed_report else [],
            "x": [_fmt(d) for d in dates],
            "series": [
                {"name": "报工量", "type": "bar",
                 "data": [_r2(facts["day_qty"].get(d)) for d in dates]},
                {"name": "良品量", "type": "bar",
                 "data": [_r2(facts["day_good"].get(d)) for d in dates]},
            ],
        })
    except Exception:
        logger.exception("reports.production: output_trend 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「产出趋势」块组装失败，已置为空图。"))
        blocks.append(_empty_block("output_trend", "产出趋势", "（混合单位）",
                                   "按报工日分组、只计末道工序、缺失日补 0",
                                   "trend"))

    # ② 各车间达成率（未派工/跨车间不摊派；混单位 → null）
    try:
        order = {c.value: i for i, c in enumerate(Workshop)}
        order[""] = 99
        ws_codes = sorted(facts["ws_plan"], key=lambda w: order.get(w, 99))
        items = []
        for ws in ws_codes:
            plan = _num(facts["ws_plan"].get(ws))
            good = _num(facts["ws_good"].get(ws))
            ws_units = facts["ws_units"].get(ws, [])
            if plan <= 0 or len(ws_units) > 1:
                value = None     # 无分母 / 跨单位：不可算，前端显示「—」
            else:
                value = round(good / plan * 100, 2)
            items.append({
                "label": "全厂共用" if not ws else workshop_label(ws),
                "sublabel": ws,
                "value": value,
            })
        blocks.append({
            "kind": "bars",
            "key": "workshop_achievement",
            "title": "各车间达成率",
            "unit": "%",
            "definition": "按派工单的唯一车间归并工单计划量/良品量后算达成率；"
                          "跨车间或未派工不摊派；无计划量或跨单位显示 null",
            "flags": ["mixed_unit"] if mixed_unit else [],
            "items": items,
        })
    except Exception:
        logger.exception("reports.production: workshop_achievement 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「各车间达成率」块组装失败，已置为空图。"))
        blocks.append(_empty_block("workshop_achievement", "各车间达成率", "%",
                                   "按车间归并计划量/良品量后算达成率", "bars"))

    # ③ 按计量单位
    try:
        rows = [{
            "unit": r["unit"] or "未标注",
            "workorders": r["workorders"],
            "plan": r["plan"],
            "good": r["good"],
            "rate": r["rate"],
        } for r in facts["unit_rows"]]
        blocks.append({
            "kind": "table",
            "key": "by_unit",
            "title": "按计量单位",
            "unit": "（混合单位）" if mixed_unit else unit_label,
            "definition": "对同一批窗口工单（按 plan_start 归属）按产品计量单位"
                          "分组统计工单数/计划量/良品量/达成率；"
                          "该单位计划量为 0 时达成率显示 null",
            "flags": ["mixed_unit"] if mixed_unit else [],
            "columns": [
                {"key": "unit", "label": "计量单位", "align": "left"},
                {"key": "workorders", "label": "工单数", "align": "right"},
                {"key": "plan", "label": "计划量", "align": "right"},
                {"key": "good", "label": "良品量", "align": "right"},
                {"key": "rate", "label": "达成率(%)", "align": "right"},
            ],
            "rows": rows,
        })
    except Exception:
        logger.exception("reports.production: by_unit 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「按计量单位」块组装失败，已置为空表。"))
        blocks.append(_empty_block("by_unit", "按计量单位", "（混合单位）",
                                   "按计量单位分组统计", "table"))

    # ④ 报废率 Top 5
    try:
        blocks.append({
            "kind": "table",
            "key": "scrap_top",
            "title": "报废率 Top 5",
            "unit": "%",
            "definition": "报废率 = Σscrap_qty ÷ Σfinished_qty × 100"
                          "（分母用完工量，含报废）；取同一批窗口工单"
                          "（按 plan_start 归属）中完工量>0 的产品 Top 5",
            "flags": [],
            "columns": [
                {"key": "product", "label": "产品", "align": "left"},
                {"key": "scrap_rate", "label": "报废率(%)", "align": "right"},
                {"key": "scrap_qty", "label": "报废量", "align": "right"},
                {"key": "finished_qty", "label": "完工量", "align": "right"},
            ],
            "rows": facts["scrap_top"],
        })
    except Exception:
        logger.exception("reports.production: scrap_top 组装失败")
        warnings.append(_warning("block_failed", "warn",
                                 "「报废率 Top 5」块组装失败，已置为空表。"))
        blocks.append(_empty_block("scrap_top", "报废率 Top 5", "%",
                                   "报废率 = 报废量 ÷ 完工量", "table"))

    # ---------- warnings ----------
    if mixed_unit:
        warnings.append(_warning(
            "mixed_unit", "warn",
            "工单存在多种计量单位（%s），计划量/良品量/报废量已直接求和，"
            "不可用于换算或成本计算；达成率已置为不可算。"
            % _units_text(units)))
    if facts["plan_start_fallback"]:
        # 口径变更的"角标"：没有它，用户看到计划量比上周小会以为系统丢单。
        warnings.append(_warning(
            "plan_start_missing", "info",
            f"{facts['plan_start_fallback']} 张工单没有计划开始时间"
            "（plan_start），已按创建时间（created_at）归属到窗口。"))
    if not facts["has_wo"] and not facts["has_report"]:
        warnings.append(_warning(
            "no_data", "info",
            f"最近 {days} 天（{_fmt(dates[0])} ~ {today_fmt}）内没有工单或报工流水。"))

    return _envelope(meta, _production_definitions(), kpis, blocks, warnings)


# ==================== CSV 导出 ====================
#
# 为什么是 CSV、为什么就在这个文件里
# ----------------------------------
# 导出**不重新取数**：它吃的是 `report_api` 刚组装好的同一份 payload。
# 这是本项目的铁律（"两处显示的指标算法只写一份"）在导出上的落地方式：
# 只要导出走另一条组装路径，就一定会出现"页面 7 种呆滞、文件里 9 种"这类
# 无法解释的差异，而且**没人会去核对文件**，错了也没人发现。
#
# 为什么不引 openpyxl 做 .xlsx：
#   · 新依赖要登记 `common/checks.py::OPTIONAL_DEPS`（漏登记 = 换台机器就 ImportError）；
#   · 部署面变大（离线环境要带上 wheel）；
#   · 而 CSV + UTF-8 BOM 在 Windows/Excel 里双击就能正确显示中文，够用。
# 需要"带样式/多 sheet"的那天再上 xlsx，那时按可选依赖处理，不提前付这个成本。

CSV_BOM = "\ufeff"                  # Excel 认它：有 BOM 才按 UTF-8 解码中文
CSV_HEADER = ("区块", "指标", "数值", "单位")
CSV_KPI_BLOCK_TITLE = "关键指标"     # KPI 不是 block，但导出里也要有个"区块"归属
CSV_COMMENT_MAX_LINES = 5           # 末尾口径注释最多几行（见 _csv_comment_lines）


def _csv_cell(value):
    """payload 里的值 → 单元格文本。

    None → **空串**，不是 "0"。契约 §0：null 是"不可算"，0 是"确实是 0"。
    导出里两者必须还能区分：0 写 "0"，不可算写空 —— 用户扫一眼空白就知道
    "这一格没数"，写 0 会被当成真实数字拿去求和。
    """
    if value is None:
        return ""
    if isinstance(value, bool):        # 顺序很重要：bool 是 int 的子类
        return "是" if value else "否"
    return str(value)


def _csv_rows(payload):
    """把整页 payload 摊成 `(区块, 指标, 数值, 单位)` 四元组序列。

    ## 为什么是"一条数据一行"的长表（Tidy/Long 格式）

    契约里 KPI / 趋势 / 柱状 / 明细表四种形状字段完全不同（value / x+series /
    items / columns+rows）。固定四列要都能装下，只有两种做法：
      ① 每种形状一段、每段自己的表头 —— 一个文件里三套表头，Excel 里没法筛选排序；
      ② 统一成长表 —— 一行一个数值，靠「区块 + 指标」定位它是谁。
    选 ②：留档、二次处理（透视表、导入别的系统）都是长表更省事。

    ## 摊法（行数 = 下面四条之和，测试按这个公式独立算预期）

      KPI   区块=「关键指标」，指标=kpi.label                     → len(kpis) 行
      trend 每个数据点一行，指标 = "{系列名} {日期}"                → len(x)×len(series) 行
      bars  每个条目一行，指标 = item.label（有 sublabel 时带括号）  → len(items) 行
      table 每个单元格一行，指标 = "{首行标识} · {列名}"            → len(rows)×len(columns) 行

    ## 明细表为什么要摊到"单元格"

    四列固定就没法保留宽表的多列结构。这里选"每个单元格一行"，行标识取**第一列**
    的值（呆滞表是物料编码、按单位表是计量单位）—— 这样任何一格数字都不会丢。
    代价是同一个物料的 6 个字段变成 6 行，读起来比页面上的表啰嗦；
    想在 Excel 里看"一张宽表"请用页面上的表（那才是给人看的），
    导出的定位是**留档与二次处理**。这个取舍写在这里，改之前先想清楚谁在消费它。

    ## 单位列

    第 4 列是**块级单位**（block["unit"]）。明细表自己带「单位」列的那种
    （呆滞表的 kg/个、按单位表的计量单位），那个值会出现在**数值**列里 ——
    因为同一张表里每行的单位可能不同，抬到第 4 列就是把逐行信息压成一个值。
    """
    rows = []

    for kpi in payload.get("kpis") or []:
        rows.append((CSV_KPI_BLOCK_TITLE,
                     kpi.get("label") or kpi.get("key") or "",
                     _csv_cell(kpi.get("value")),
                     kpi.get("unit") or ""))

    for block in payload.get("blocks") or []:
        title = block.get("title") or block.get("key") or ""
        unit = block.get("unit") or ""
        kind = block.get("kind")

        if kind == "trend":
            x = block.get("x") or []
            for series in block.get("series") or []:
                name = series.get("name") or ""
                data = series.get("data") or []
                for i, day in enumerate(x):
                    # 用索引对齐而不是 zip：series 与 x 不等长时 zip 会**静默截断**
                    # （少几行没人看得出来），这里至少把缺的点导成空值。
                    rows.append((title, f"{name} {day}".strip(),
                                 _csv_cell(data[i] if i < len(data) else None),
                                 unit))
        elif kind == "bars":
            for item in block.get("items") or []:
                label = item.get("label") or ""
                sub = item.get("sublabel") or ""
                rows.append((title,
                             f"{label}（{sub}）" if sub else label,
                             _csv_cell(item.get("value")),
                             unit))
        else:                                   # table
            columns = block.get("columns") or []
            for row in block.get("rows") or []:
                # 行标识 = 第一列的值；没有列定义就退化成空（不抛异常）
                row_key = _csv_cell(row.get(columns[0]["key"])) if columns else ""
                for col in columns:
                    col_label = col.get("label") or col.get("key") or ""
                    rows.append((title,
                                 f"{row_key} · {col_label}" if row_key else col_label,
                                 _csv_cell(row.get(col.get("key"))),
                                 unit))
    return rows


def _csv_comment_lines(payload, row_count):
    """文件末尾的口径注释（每行以 `# ` 开头，最多 5 行）。

    `row_count` = **真正写出去的数据行数**（由 `_csv_text` 数同一份 rows 传进来）。

    ## 为什么第一行要写"本文件共 N 行数据"（2026-10-30 加）

    导出的下载走的是 `<a download>`（不用 fetch+blob：那会把整表塞进内存，
    而且拿不到浏览器的下载进度）。代价是 **`download` 不看 Content-Type** ——
    后端万在这瞬间 500，浏览器会把那段错误 JSON **存成 .csv**，
    用户双击打开看到的是一个"看起来是表格、其实一行都不是"的文件。

    加探活能挡住，但要把最重的那次聚合查询翻倍（页面渲染一次、探活一次），
    不换这笔。所以改成让假文件**可发现**：文件自己声明应该有多少行数据，
    用户怀疑时数一眼 Excel 行数就能对上/对不上。

    ⚠ N 必须来自**同一份 rows**（`len()`），不能另跑一次 count 查询 ——
    两次统计在并发写入下会不一致，而不一致的样子正好长得像"文件被截断"，
    比没有这一行更糟。`test_comment_declares_exact_data_row_count` 钉住这一点。

    ## 为什么放末尾、为什么限制 5 行、为什么要 `# ` 前缀

    CSV 没有标准注释语法。任何"注释"都会破坏某个解析器，只能选**破坏面最小**的方案：
      · 放**末尾**：Excel 双击打开时表格从第 1 行开始，用户直接就能筛选排序；
        放顶部则第一行变成注释，表头跑到第二行，`Ctrl+A` 做透视表会带进脏行。
      · 限 **5 行**：末尾脏行越少，`csv.reader` 之类"容忍尾部异常行"的实现越容易跳过；
        真出了解析问题，用户往上翻 5 行就能删掉。
      · 每行都加 `# `：只写 `#` 也有工具当成数据；`# ` 至少人一眼能看出不是数据。

    ## 为什么口径一定要写进去

    导出的文件会离开系统（发微信、进归档），看文件的人**看不到**页面上那句
    "阈值 45 天（来源：站点配置）"。数字一旦脱离口径就只是数字 ——
    下周有人拿它去汇报，没人能解释这 7 种呆滞是按 30 天还是 45 天算的。
    所以 definition 不占每一行的列（那会把表格撑成一半是解释文本），
    但必须在文件里留一句可追溯的话。
    """
    report = payload.get("report") or {}
    period = report.get("period") or {}
    lines = [
        # 数据行占 Excel 第 2 ~ N+1 行（第 1 行是表头）—— 把"表头算不算""注释算不算"
        # 这两个含糊点直接写死，用户不用自己减两次。
        "# 本文件共 %d 行数据（Excel 里是第 2–%d 行；不含表头，也不含本段 # 说明）。"
        % (row_count, row_count + 1),
        # 「同一次取数」这句与报表信息合并成一行：5 行封顶，多一行就得挤掉别的，
        # 而"每行指标是什么意思、空值不是 0"比"分两行写"更值钱。
        "# 报表：%s（%s）；期间：%s ~ %s，共 %s 天；生成时间：%s；"
        "与报表页同一次取数"
        % (report.get("title", ""), report.get("code", ""),
           period.get("start", ""), period.get("end", ""),
           period.get("days", ""), report.get("generated_at", "")),
    ]
    if report.get("stale_days") is not None:
        lines.append("# 呆滞阈值：%s 天（来源：%s）。"
                     % (report["stale_days"],
                        report.get("stale_days_source_label", "")))
    lines.append("# 每行『指标』是该数值的完整含义；空数值表示不可算（不是 0）。")
    # 最后一行留给"这段是注释"的自我说明。留一行给它是为了行数守恒：
    # 内容行先截到 MAX-1，加上这一行正好 ≤ MAX，且那句话里的"共 N 行"是真的。
    # ⚠ 截断只在极端情况下发生（当前内容行最多 4 行），但那时"共N行数据"那句
    # 会在最前面 —— 它是最不能被挤掉的一行，所以排第一位。
    lines = lines[:CSV_COMMENT_MAX_LINES - 1]
    total = len(lines) + 1
    lines.append("# 本段以 # 开头，不是数据行，共 %d 行；脚本解析时请跳过文件末尾的这几行。"
                 % total)
    return lines


def _csv_text(payload):
    """payload → CSV 文本（**不含** BOM，BOM 由 _csv_response 加）。

    三个容易踩的点：
      · `io.StringIO(newline="")` + `csv.writer`：不传 newline="" 时 Python 会把
        `\\r\\n` 再翻成 `\\r\\r\\n`，Excel 里每行之间多一个空行（看着像"数据被拆开"）。
      · `lineterminator="\\r\\n"`：RFC 4180 规定行结束是 CRLF。用 "\\n" 在 Excel
        里也能打开，但有些老式导入工具会当成一行。
      · **行数只数一次**：`rows` 既用来写、又用 `len(rows)` 喂给页脚的"共 N 行数据"。
        另起一次统计就等于承认有两套计数口径，迟早分叉（见 `_csv_comment_lines`）。
    """
    rows = _csv_rows(payload)
    buf = io.StringIO(newline="")       # newline="" 是 csv 模块要求的写法，别省
    writer = csv.writer(buf, lineterminator="\r\n")   # 默认引号/转义规则即 RFC 4180
    writer.writerow(CSV_HEADER)
    writer.writerows(rows)
    # 没有空行分隔：空行会让 Excel 行号与"N 行数据"对不上（见 _csv_comment_lines）

    # 注释行直接 write 而不是 writerow：writerow 会给含逗号的行加引号，
    # 而注释一旦被引号包住就不再是"人能认出的注释"了。注释里刻意不用半角逗号。
    for line in _csv_comment_lines(payload, len(rows)):
        buf.write(line + "\r\n")
    return buf.getvalue()


def _csv_filename(code):
    """附件名：`<code>_report_YYYYMMDD_HHMM.csv`。

    为什么不用中文报表名：`Content-Disposition` 里放非 ASCII 需要 RFC 5987 的
    `filename*=UTF-8''...` 形式，各家浏览器/下载器（尤其旧版 Safari、部分国产
    下载器、企业微信内置浏览器）解码行为不一致，轻则文件名乱码、重则截断成
    "download"。用 code + 时间戳全 ASCII 最稳；中文报表名在 CSV 第二行注释里有。
    """
    stamp = timezone.localtime().strftime("%Y%m%d_%H%M")
    return f"{code}_report_{stamp}.csv"


def _csv_response(code, payload):
    """payload → `HttpResponse`（text/csv + BOM + attachment）。

    ## 为什么返回 HttpResponse 而不是 Response

    DRF 的 `Response` 会过渲染器（JSONRenderer 把它编成 JSON 字符串）。
    CSV 要的是"这些字节原样出去"，走渲染器只会多一层转义要处理。
    `APIView.finalize_response` 明确接受 `HttpResponse`
    （`assert isinstance(response, HttpResponseBase)`），所以这条路是官方支持的，
    不是绕过去 —— 但它有个前提：**内容协商不能先把请求打回 404**，
    见 `ReportFormatNegotiation`。

    ## BOM 为什么加在这里

    `\\ufeff` 是零宽不换行空格，编码成 UTF-8 就是 `EF BB BF`。Excel（Windows）
    打开无 BOM 的 UTF-8 CSV 会按系统 ANSI（GBK）解码，中文全变乱码 ——
    这不是"可能"，是双击必现。加在字符串最前面，`HttpResponse` 按 charset=utf-8
    编码时自然落在文件头三个字节。
    """
    body = CSV_BOM + _csv_text(payload)
    response = HttpResponse(body, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="%s"' % _csv_filename(
        code)
    return response


# ==================== 内容协商（让 ?format= 归本视图管） ====================
class ReportFormatNegotiation(DefaultContentNegotiation):
    """把 `?format=` 从 DRF 的"选渲染器"里摘出来。

    ## 不摘会怎样（这是本文件里最反直觉的一处）

    DRF 默认把 URL 里的 `?format=xxx` 当成"换一个渲染器"的指令：
    `DefaultContentNegotiation.select_renderer` 会调 `filter_renderers(renderers, 'csv')`，
    而 `filter_renderers` 在**没有 format=='csv' 的渲染器**时直接 `raise Http404`。
    这个协商发生在 `APIView.initial()` —— **视图函数执行之前**。
    也就是说：不处理的话，`?format=csv` 会在我们的代码跑起来之前就变成 404
    （而且是个和"未知报表"完全无关的 404，排查时极易误判成路由写错）。

    ## 为什么不是"注册一个 CSVRenderer"

    也可以，但那会把导出逻辑塞进渲染器（渲染器拿不到 request，只有 data），
    并且仍然解决不了第二个问题：`?format=xlsx`（用户手抖/旧前端传错）同样 404。
    而契约要求"format 只认 csv，其它值按 JSON 处理，不报错"。

    ## 做法：让 filter_renderers 不过滤

    重写 `filter_renderers` 原样返回（不抛 404、不筛），协商就退回"只看 Accept 头"，
    于是 `?format=任意值` 都能正常拿到 JSON 响应。真正的分流由视图自己判断
    （`report_api` 里那句 `format == "csv"`）—— 判断点只有一处，好读也好测。
    """

    def filter_renderers(self, renderers, format):
        # 这里**故意**忽略 format 参数：?format= 是本接口自己的开关，不是渲染器开关
        return renderers


def _format_negotiation(negotiation_cls):
    """把内容协商类挂到函数视图上（必须在 @api_view **下面**写）。

    DRF 的 `@api_view` 从函数属性里读 `content_negotiation_class`
    （见 rest_framework/decorators.py），但没提供对应的装饰器 ——
    所以这里照 DRF 自己 `@permission_classes` 的写法补一个：只做"挂属性"一件事。
    顺序：装饰器从下往上执行，本装饰器先跑（把属性挂上），`@api_view` 后跑时才读得到。
    """

    def decorator(func):
        func.content_negotiation_class = negotiation_cls
        return func

    return decorator


# ==================== 入口 ====================
_BUILDERS = {
    "warehouse": _build_warehouse,
    "production": _build_production,
}


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
@_format_negotiation(ReportFormatNegotiation)
def report_api(request, code):
    """GET /api/v1/reports/<code>/ —— 一次返回整页报表（契约 §1）。

    ## 参数

      `?days=N`         统计窗口（两表通用），默认 30，夹 1..365
      `?stale_days=M`   呆滞阈值（仅仓储），优先级 URL > 站点配置 > 30
      `?format=csv`     导出 CSV（v1.2）；其它值（含不传）一律回 JSON

    ## 为什么导出挂在同一个端点、而不是 `/reports/<code>/export/`

    导出必须与页面**同一次取数、同一份 payload**。开第二个端点就意味着允许
    "导出自己再组装一遍"，而两套组装逻辑一定会分叉（这一页的指标已经有 13 个，
    没人会去逐项比对文件与页面）。所以这里只是"同一份 payload 换个出口"：

        payload == 页面 JSON   →  Response(payload)
        payload == 页面 JSON   →  CSV 文本（_csv_response）

    注意 `format` 只认 `csv`：写错成 `xlsx` 时**不报错、按 JSON 返回**。
    报错只会让"手抖打错一个字母"变成一次看起来像接口坏了的 404，
    而用户真正要的是"这张报表的数据"。

    权限：登录 + 只读角色可读（与 charts 接口同一套：`DenyReadonlyRoleWrites`
    只拦写，GET 不受影响）。数据范围仍由各取数函数里的 scoped() / visible_*()
    决定 —— 本视图不做第二套过滤。
    """
    builder = _BUILDERS.get(code)
    if builder is None:
        # 契约 §3：未知 code → 404 {"detail": "未知报表"}。
        # 不要返回空报表：空报表与"这个 code 不存在"长得一样，前端无法区分。
        return Response({"detail": "未知报表"}, status=404)

    meta = _meta(code, request)
    try:
        payload = builder(request, meta)
    except Exception:
        # 最后一道兜底：任何一个取数组的异常都不许变成整页 500。
        logger.exception("reports: 报表 %s 构建失败", code)
        payload = _degraded_envelope(meta)

    if (request.query_params.get("format") or "").strip().lower() == "csv":
        # 降级页也照样导：一个只有表头 + warning 注释的 CSV，比 500 或静默空文件都好
        return _csv_response(code, payload)
    return Response(payload)


# ==================== 设置：呆滞阈值 ====================
def _settings_payload():
    """设置端点的响应体；GET 与 PUT 共用，保证两条路径字段完全一致。

    共用是刻意的（同 common/views.py::_pref_payload 的理由）：
    PUT 返回少一个字段，前端用返回值覆盖本地状态时就会把那个字段抹成 undefined。
    """
    value, source = _stale_days_from_site()
    return {
        "stale_days": value,
        "source": source,                      # site / default（不会出现 query）
        "source_label": _stale_source_label(source),
        # 上下限也下发：前端不要写死 1/365，否则以后调范围要改两处（且只改一处时没人发现）
        "min": DAYS_MIN,
        "max": DAYS_MAX,
    }


@api_view(["GET", "PUT"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def report_settings(request):
    """GET/PUT /api/v1/reports/settings/ —— 呆滞阈值的站点配置。

        GET  -> 200 {"stale_days": 30, "source": "site"|"default",
                     "source_label": "站点配置"|"系统默认", "min": 1, "max": 365}
        PUT  body {"stale_days": 45} -> 200 上述同形状（写入后的**最终状态**）

    ## 为什么 GET 也要下发 source

    "30" 这个数有两个来源：库里存着 30，或者库里根本没有这一行（回落常量 30）。
    对用户是同一件事，对排障不是：看到 `source: "default"` 就知道
    "没人配过"，而不是"配过但配成了 30"。设置页据此决定要不要提示"当前是系统默认"。

    ## 权限：仅管理员（本项目的既有判定是 is_superuser）

    沿用 `common/views.py::menu_layout` 的写法：这是**全厂一份**的口径配置，
    一个车间主任改掉，所有人的报表数字都会变（而且没人知道是谁改的、什么时候改的）。
    所以不按"有没有写权限"判，直接要求 `is_superuser`。
    `DenyReadonlyRoleWrites` 已在权限层先拦掉只读角色（返回它自己的 403 文案），
    走到这里的非管理员就是"有写权限但改的是全局配置"这一类。

    ## 非法值为什么是 400 而不是像报表那样夹取

    报表接口是**读**：用户手改 URL 写了 `abc`，给他一张能看的报表比给他红字有用。
    改配置是**写**：他明确在说"把阈值设成 0"。这时静默夹成 1，
    返回 200 而且页面显示 1，用户以为自己设成了 0 —— 这是本项目最忌讳的
    "静默改值"（写操作要么真写、要么明确报错）。所以写入口一律 400，
    文案里带出允许范围与实际收到的值。
    """
    if request.method == "GET":
        return Response(_settings_payload())

    # ---- PUT：只有管理员 ----
    if not request.user.is_superuser:
        return Response({"detail": "只有管理员能改呆滞阈值"}, status=403)

    raw = request.data.get("stale_days", None)
    if raw is None:
        return Response(
            {"detail": "请提供 stale_days（呆滞阈值，%s~%s 的整数）"
                       % (DAYS_MIN, DAYS_MAX)}, status=400)
    try:
        # 走 int(str(x))：前端表单传上来的是字符串 "45"；传 "45.5"/"abc" 都会被拒。
        # 不用 float() —— 阈值是天数，45.5 天没有意义，接受它等于悄悄取整。
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return Response(
            {"detail": "呆滞阈值必须是 %s~%s 之间的整数（收到：%r）"
                       % (DAYS_MIN, DAYS_MAX, raw)}, status=400)
    if not DAYS_MIN <= value <= DAYS_MAX:
        return Response(
            {"detail": "呆滞阈值必须在 %s~%s 天之间（收到：%s）"
                       % (DAYS_MIN, DAYS_MAX, value)}, status=400)

    # load() 是"取不到就建一条"的语义 —— 单行配置的正确入口（pk 永远是 1）。
    cfg = SiteConfig.load()
    cfg.stale_days = value
    cfg.save()
    return Response(_settings_payload())


@never_cache
def report_page(request):
    """GET /app/report/ —— 报表独立页（模板由前端同事提供，这里只按名引用）。

    为什么 @never_cache：与 `index` 同一类问题 —— 报表页引用的 report.js /
    模板会随开发变化，HTML 被浏览器启发式缓存后会"改了看不到效果"，
    于是所有"实测"都变成不可信（详见 dashboard/views.py::index 的注释）。
    未登录 302 到统一登录页并带 next，登录后回到报表页而不是掉回首页。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/report.html")
