"""统一登录入口 + 仪表盘聚合 API。

登录体系与 /admin 完全同一套：一个账号，两边都能进。
未登录访问 /app/ 会 302 到 /login/。
"""

from django.contrib.auth import authenticate, login, logout
from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from rest_framework.decorators import api_view, permission_classes

from mdm.site_api import _etag_hit
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

# 达成率等"两处都要显示"的指标，算法只在 metrics.py 里写一份（见该文件头）
from dashboard.metrics import achievement_by_unit

# 单据全生命周期追溯（实现见 dashboard/trace.py，这里只做转发）
from dashboard.trace import trace as trace_api

from common.api import DenyReadonlyRoleWrites
from datetime import timedelta

from common.models import today
from common.enums import workshop_label
from common.scope import scoped, visible_workshop_choices
from dashboard import roles
from mes.models import ReportRecord, WoStatus, WorkOrder
from mdm.models import Machine, Product, Workshop
from om.models import OrderStatus, SalesOrder
from wms.models import MovementType, StockMovement


# ==================== 页面 ====================
@never_cache
def index(request):
    """应用首页；未登录 -> 302 到统一登录页。

    为什么必须 no-store
    ------------------
    这个 HTML 是**整个 SPA 的入口**，它引用的 `app.js` / `base.html` 里的模板
    会随开发不断变化。实测这个响应原本**没有任何 Cache-Control / ETag /
    Last-Modified** —— 没有验证器时，浏览器会对 HTML 做**启发式缓存**，
    于是"改了前端、刷新看不到效果"。

    今天因此产生了两次假结论：
      · 有人报 smoke 有语法错误（其实读到了半写文件）
      · 有人报深链高亮渲不出来（其实拿到的是**旧模板**的 HTML，
        新 app.js 有 isDeepHit、旧 HTML 里根本没调用它 —— 状态全对但类名 0）

    这类问题的可怕之处是：**你看到的页面不是你以为的那份代码**，
    于是所有"实测"都变成不可信。宁可每次多传几 KB HTML。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/index.html", {
        "me": roles.user_profile(request.user),
    })


# ==================== 开源字体许可声明（/licenses/fonts/）====================
# 字体许可证全文与字体资源一并分发，匿名用户也可查看。
#
# 为什么许可正文**直接读磁盘上的 LICENSE 文件**、不粘进模板：
# 粘一份就是第二个副本。将来换字体版本/换子集时两份必然漂移，
# 而漂移的一定是没人看的那一份（模板里的），到时候声明的就是错的许可。
_FONT_LICENSES = (
    {
        "name": "Noto Sans SC",
        "license_name": "SIL Open Font License 1.1",
        "copyright": "Google Inc.",
        "usage": "正文与界面文字（101 个 unicode-range 子集，按需加载）",
        "path": "vendor/fonts/noto-sans-sc/LICENSE",
    },
    {
        "name": "Inter",
        "license_name": "SIL Open Font License 1.1",
        "copyright": "The Inter Project Authors",
        "usage": "界面字体及后备字体",
        "path": "vendor/inter/LICENSE",
    },
)


def font_licenses_page(request):
    """渲染字体许可证全文。

    公开页（不要求登录）：许可声明本身不该被登录墙挡住 —— 拿到分发包的人
    未必有账号，而许可证要求的是"任何拿到分发的人都能看到声明"。

    文本缺失时不 500：装载路径写错、或者部署时 static 没同步，都会让这一页
    在"版权声明"这种最不该崩的地方崩掉。缺了就把缺的文件名显示出来，
    让人一眼知道该补哪个文件。
    """
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static

    items = []
    for cfg in _FONT_LICENSES:
        abs_path = finders.find(cfg["path"])
        text, missing = "", False
        if abs_path:
            try:
                with open(abs_path, encoding="utf-8", errors="replace") as fh:
                    text = _clean_license_text(fh.read())
            except OSError:
                missing = True
        else:
            missing = True
        items.append(dict(cfg, text=text, missing=missing, href=static(cfg["path"])))

    return render(request, "legal/font_licenses.html", {"items": items})


def _clean_license_text(raw):
    """把许可证原文洗干净再上页面。

    ⚠ 历史上已移除的某字体许可证文件是
    **按 32KB 块补 NUL 的** —— 文件 32768 字节里有 29411 个 `\\x00`，
    真正的正文只有 3300 多字符。直接塞进 <pre> 的话页面末尾会跟着两万多个
    不可见字符：看起来像"许可页下面一大片空白、滚不到底"，而 HTML 本身
    完全合法、浏览器不报任何错，测试只要断言"含关键词"也照样绿。
    所以这里必须显式去 NUL、统一换行、折叠多余空行。
    """
    import re

    text = (raw or "").replace("\x00", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def login_page(request):
    """登录页（品牌信息取自数据库里的 SiteConfig，与 /app 的 {{ site.* }} 同源）

    已登录时不再静默跳转 —— 直接 302 会让"打开 /login 却看到应用"
    像是登录页坏了。改为渲染一个"当前身份 + 切换账号"的确认页。

    ⚠ 皮肤配置键跟着皮肤走（2026-10-25 换回 unfold）：
      这里只读登录页配图 `UNFOLD["LOGIN"]["image"]`（那确实属于皮肤资产）。
      2026-10-23~10-25 期间本项目用过 django-daisy，那时读的是
      `DAISY_SETTINGS["LOGIN"]["image"]`；换回后键名跟着变，
      两个包都支持 LOGIN.image 这个形状，所以只改取值来源、不改下游渲染。
      `colors` 不再读：项目模板（login.html / already_in.html）从来不读它。
    """
    from django.conf import settings
    from django.templatetags.static import static

    cfg = getattr(settings, "UNFOLD", {}) or {}
    # logo 必须带 ?v= 版本戳：换 logo 后浏览器还拿旧图，看起来像"改了没生效"。
    # （dashboard/tests.py::test_login_page_logo_has_cache_buster 就守这条）
    _ver = getattr(settings, "STATIC_VERSION", "")

    def resolve(v):
        """取静态地址。皮肤配置值可能是**已经带 /static/ 前缀的字符串**（不是 static() 的相对路径），
        再套一次 static() 会拼成 /static//static/... 这种坏地址 —— 所以要先判一下。"""
        if not v:
            return None
        if callable(v):
            return v(request)
        url = v if str(v).startswith("/static/") else static(v)
        if _ver and "?" not in url:
            url = f"{url}?v={_ver}"
        return url

    # ---- 品牌信息统一从 SiteConfig 取（与 /app 的 {{ site.* }} 同一个来源）----
    # 为什么不再直接读皮肤配置里的 SITE_TITLE：
    # 那是**写死在 settings.py 里的字符串**，改系统名称要改代码发版；
    # 而 SiteConfig 是后台可改的。两边各读一处就会出现
    # "登录页叫 Open Smart-Factory、作业台叫别的名字"——同一套系统两个名字。
    # 站点标题保留 "品牌名 副标题" 这个拼法（= 皮肤 SITE_TITLE 的格式），
    # 所以登录页的视觉没有任何变化。
    from common.branding import site_context

    site = site_context()["site"]

    base_ctx = {
        "site_title": f"{site['brand_name']} {site['brand_subtitle']}".strip(),
        "site_header": f"{site['brand_name']} {site['brand_subtitle']}".strip(),
        # ⚠ logo 必须带 ?v= 版本戳（换 logo 后浏览器还拿旧图，看起来像"改了没生效"）。
        # branding.logo_url() 已经带上了：没上传时是 `静态图?v=STATIC_VERSION`，
        # 上传后是 `/brand/logo/?v=<文件mtime>`。
        # （dashboard/tests.py::test_login_page_logo_has_cache_buster 守这条）
        "site_logo": site["logo_url"],
    }

    if request.user.is_authenticated:
        from dashboard import roles as _r

        ctx = dict(base_ctx)
        ctx.update({
            "next": request.GET.get("next") or "/app/",
            "profile": _r.user_profile(request.user),
        })
        return render(request, "already_in.html", ctx)

    ctx = dict(base_ctx)
    ctx.update({
        "next": request.GET.get("next") or "/app/",
        "login_image": resolve((cfg.get("LOGIN") or {}).get("image")),
    })
    return render(request, "login.html", ctx)


def logout_page(request):
    """GET 登出；支持 ?next= 回指定页（已登录确认页的"切换账号"用）"""
    logout(request)
    return redirect(request.GET.get("next") or "/login/")


# ==================== 认证 API ====================
@require_POST
def api_login(request):
    """建立 Django session（SPA 登录框提交到这里）"""
    username = (request.POST.get("username") or "").strip()
    password = request.POST.get("password") or ""
    nxt = request.POST.get("next") or "/app/"
    user = authenticate(request, username=username, password=password)
    if user is None:
        return JsonResponse({"ok": False, "error": "账号或密码不正确"},
                            status=400)
    login(request, user)
    return JsonResponse({"ok": True, "next": nxt})


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def api_me(request):
    """当前用户档案：角色 / 权限 / 菜单 / 可见车间"""
    return Response(roles.user_profile(request.user))


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def api_nav(request):
    """左侧菜单（按角色过滤后的结构化菜单）"""
    me = roles.user_profile(request.user)
    groups = {}
    for m in me["menus"]:
        groups.setdefault(m["group"], []).append(m)
    return Response({
        "groups": [{"title": k, "items": v} for k, v in groups.items()],
        "workshops_all": me["workshops_all"],
        "workshops": me["workshops"],
    })


# ==================== 仪表盘聚合 ====================
# 本节修复的越权漏洞
# --------------------
# 原来 dashboard_summary 里**每一处**都是裸 Model.objects / _count()，
# 完全没走车间过滤。后果：车间主任（只授权 flexo）打开列表页只看到本车间工单，
# 一进首页却看到全厂订单数、工单数、达成率 —— 同一账号两套口径。
# 更糟的是首页还会把**别车间**的最近订单/工单列出来（recent_orders 带客户名），
# 那是实打实的跨车间数据泄露。
# 现在全部改走 common.scope.scoped()，口径与列表页、与 /admin/ 完全一致。


def _receipt_exists():
    """工单是否已有完工入库流水（子查询条件，供 filter 用）"""
    from mes.serializers import receipt_movements_subquery
    return receipt_movements_subquery()


@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def dashboard_summary(request):
    """首页一次性返回所有聚合数据（全部按当前用户可见车间过滤）"""
    # 车间过滤后的三个主数据集。后面的所有统计都从这三个派生，
    # 这样"首页口径"和"列表页口径"物理上就是同一份数据，不可能对不上。
    from mes.scoping import visible_work_orders, work_orders_of_workshop, scope_by_work_order

    # 工单的车间可见性走派工单（见 mes/scoping.py）
    wo_qs = visible_work_orders()
    so_qs = scoped(SalesOrder, "product__workshop")
    machine_qs = scoped(Machine, "workshop")

    # ---- 统计卡片 ----
    stats = {
        "total_products": scoped(Product, "workshop").count(),
        "total_machines": machine_qs.count(),
        "running_machines": machine_qs.filter(status="running").count(),
        "total_orders": so_qs.count(),
        "pending_orders": so_qs.filter(status=OrderStatus.PENDING).count(),
        "overdue_orders": so_qs.exclude(status=OrderStatus.DONE).filter(
            delivery_date__lt=today()).count(),
        "total_workorders": wo_qs.count(),
        "running_workorders": wo_qs.filter(status=WoStatus.RUNNING).count(),
        "done_today": wo_qs.filter(status=WoStatus.DONE,
                                   actual_end__date=today()).count(),
    }
    agg = wo_qs.aggregate(plan=Sum("plan_qty"), good=Sum("good_qty"))
    plan = float(agg["plan"] or 0)
    good = float(agg["good"] or 0)
    stats["plan_qty"] = plan
    stats["good_qty"] = good

    # ---- 达成率：**分单位**给，不给一个跨单位相除出来的百分数 ----
    # 算法在 dashboard/metrics.py（唯一一份）：/admin/ 首页用的是同一个函数。
    # 为什么不在这里就地算：这里算一份、admin 算一份，两处就一定会各长一个值
    # ——本项目产量指标出过 6 倍错误就是这么来的。
    by_unit, rate, units = achievement_by_unit(wo_qs)
    stats["achievement_by_unit"] = by_unit
    stats["achievement_rate_units"] = units
    # 旧字段保留但**跨单位时主动置空**：跨单位时它没有意义。
    # 前端必须看 achievement_rate_units 决定显示什么，不许直接用这个数。
    stats["achievement_rate"] = rate

    # ---- 待入库 KPI（P0-3 新增）----
    # 业务含义：工单已经报完工了，但成品还没进成品仓。
    # 这批货"账上完工、实物没到"，是仓管每天最该盯的数字：
    #   - 发货端被它卡住（没入库就没成品仓库存，shippable 直接为 0）；
    #   - 它通常是"入库事件没触发 + 没配成品库位"造成的，可以从待入库入口补做。
    # 判定条件与 mes 的 `?unreceived=1` 保持完全一致：status=done 且无入库流水。
    from mes.serializers import pending_receipts
    from common.dicts import label_of
    unreceived_qs = pending_receipts(wo_qs)
    urec = unreceived_qs.aggregate(n=Count("id"), qty=Sum(F('good_qty') - F('pending_received_qty')))
    stats["unreceived_wo_count"] = urec["n"] or 0
    stats["unreceived_wo_scope_unknown_count"] = unreceived_qs.filter(receipt_scope_complete=False).count()
    units = {label_of('uom', unit) for unit in unreceived_qs.values_list('product__unit', flat=True).distinct()}
    stats["unreceived_wo_qty"] = None if stats["unreceived_wo_scope_unknown_count"] or len(units) > 1 or '' in units else float(urec["qty"] or 0)
    stats["unreceived_wo_qty_reason"] = ('部分工单超出可见范围，请逐单核对' if stats['unreceived_wo_scope_unknown_count'] else
                                        '单位不同或未设置，请逐单查看' if stats['unreceived_wo_qty'] is None else '')

    # ---- 车间达成率 ----
    # 用 visible_workshop_choices 而不是 Workshop.choices：
    # 车间主任不该看到别车间的达成率（既是无权查看，也让图表出现恒为 0 的噪声行）。
    workshop_rates = []
    for code, name in visible_workshop_choices(Workshop):
        # 车间达成率：工单没有车间字段了，按"存在本车间派工单"筛。
        # 走 work_orders_of_workshop（Exists 子查询），不是 join ——
        # join 会让一张多派工的工单被 Sum 两遍，达成率凭空变大。
        a = work_orders_of_workshop(code, wo_qs).aggregate(
            plan=Sum("plan_qty"), good=Sum("good_qty"))
        p, g = float(a["plan"] or 0), float(a["good"] or 0)
        workshop_rates.append({
            "workshop": code, "workshop_display": name,
            "plan_qty": p, "good_qty": g,
            "rate": round(g / p * 100, 1) if p else 0,
        })

    # ---- 机台状态分布 ----
    machine_status = [
        {"status": r["status"],
         "status_display": dict(Machine._meta.get_field("status").choices)
         .get(r["status"], r["status"]),
         "count": r["n"]}
        for r in (machine_qs.values("status")
                  .annotate(n=Count("id")).order_by("-n"))
    ]

    # ---- 今日报工 ----
    rep = (scope_by_work_order(ReportRecord)
           .filter(reported_at__date=today())
           .aggregate(qty=Sum("qty"), good=Sum("good_qty")))
    stats["today_reported"] = float(rep["qty"] or 0)
    stats["today_good"] = float(rep["good"] or 0)

    # ---- 最近单据（同样必须过滤，否则泄露别车间客户名）----
    recent_orders = so_qs.select_related("product").order_by("-created_at")[:6]
    recent_wos = list(
        wo_qs.select_related("product").prefetch_related("dispatches")
        .order_by("-plan_start")[:6])

    # ---- 报工热力图（车间 × 日期，最近 7 天，2026-10-28）----
    # 用户要求：生产总览把「机台状态」四张数字卡换成热力图。
    #
    # 值 = **报工笔数**，不是良品数：良品量的单位混着 万个 / kg / 米，
    # 跨车间相加没有意义（项目硬规则「跨单位不可相加」）。笔数是纯计数，可横向比。
    # 为什么按天而不是按小时：库里报工记录只覆盖少数几天（实测 130 条 / 10-17~10-24），
    # 按小时切会得到一张几乎全空的热力图 —— 空白图比没有图更误导人。
    # 只列**可见车间**：车间主任不该在屏上看到别车间的产出（哪怕只是笔数）。
    hm_days = [today() - timedelta(days=i) for i in range(6, -1, -1)]
    ws_names = dict(visible_workshop_choices(Workshop))
    hm_rows = (scope_by_work_order(ReportRecord)
               .filter(reported_at__date__gte=hm_days[0],
                       reported_at__date__lte=hm_days[-1])
               .values("dispatch__workshop", "reported_at__date")
               .annotate(n=Count("id")))
    hm_cells = []
    hm_max = 0
    for row in hm_rows:
        code = row["dispatch__workshop"]
        day = row["reported_at__date"]
        # 没有派工单的报工（整批报工）归不到车间，热力图上没有它的位置；
        # 这类记录不丢，它仍然计入「今日报工」等卡片口径。
        if code not in ws_names or day not in hm_days:
            continue
        n = row["n"]
        hm_cells.append([hm_days.index(day), list(ws_names).index(code), n])
        hm_max = max(hm_max, n)

    return Response({
        "stats": stats,
        "workshop_rates": workshop_rates,
        "machine_status": machine_status,
        # 热力图：值=报工笔数（纯计数，可跨车间比）；日期为最近 7 天
        "report_heatmap": {
            "x": [d.strftime("%m-%d") for d in hm_days],
            "y": [{"code": c, "name": n} for c, n in ws_names.items()],
            "cells": hm_cells,
            "max": hm_max or 1,
            "note": "值=报工笔数（可跨车间比）；良品量跨单位不相加",
        },
        "recent_orders": [
            {"order_no": o.order_no,
             "customer": o.customer.name if o.customer_id else "",
             "product_name": o.product.name, "total_qty": float(o.total_qty),
             "status_display": o.get_status_display(),
             "delivery_date": o.delivery_date, "is_overdue": o.is_overdue}
            for o in recent_orders],
        "recent_workorders": [
            {"wo_no": w.wo_no, "product_name": w.product.name,
             # 车间来自派工单：未派工就是"未派工"，跨车间就列多个，
             # 不替业务挑一个（挑就是猜，而且猜错不报错）
             "workshop_display": "、".join(
                 workshop_label(c) for c in sorted(
                     {d.workshop for d in w.dispatches.all() if d.workshop})
             ) or "未派工",
             "plan_qty": float(w.plan_qty),
             "finished_qty": float(w.finished_qty),
             "progress_pct": w.progress_pct,
             "status_display": w.get_status_display()}
            for w in recent_wos],
    })


# ==================== 车间数字孪生（2D/2.5D 组态视图） ====================
# 独立页面 /app/twin/，刻意**不 extends base.html**：
#   - 并行开发中 base.html / app.js / app.css 正在被另一处改动，extends 会把两边锁死；
#   - 大屏要整屏无侧栏，走 base 的修饰类反而更绕。
# 页面自己引 mes_theme.css（同一套设计 token）+ static/js/twin.js，
# 数据全部来自已有 API（不改任何接口），几何来自 static/data/factory_layout.json。
def twin_page(request):
    """车间数字孪生 demo 页；未登录 -> 302 到统一登录页（与 index 同一套判断）"""
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/twin.html")


def twin_config_page(request):
    """孪生配置（M1 新版，只读）：1 页 3 区 —— 左空间树 / 中画布 / 右属性。

    为什么新开一页而不是直接改旧编辑器（4 页签那套）：
    旧页承载着 2600 行 canvas/GIS/3D 交互，正在被使用；M1 的目标是**先证明
    新版结构成立**（左树读 mdm、画布只读、右侧属性），再逐步把编辑能力搬过来。
    一步到位改旧页 = 把在用的功能拆掉重装，风险与收益倒挂。
    旧页保留并在菜单里标"旧版"，等 M2/M3 补齐编辑与绑定后再切换。

    独立页外壳（与 twin / wms-screen 同一取舍）：画布需要整屏高度。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/twin_config.html")


def wms_grid_page(request):
    """立库库位网格（2D）。

    独立页，与 twin_page / wms_screen_page 同一套：不 extends base.html。
    为什么不做成 SPA 内页：它是**操作员的找货位工具**，要能单独开一个窗口
    贴在工位屏上（和大屏同一类用法），塞进 SPA 外壳反而要处理侧栏/主题三套生命周期。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/wms_grid.html")


def asrs_3d_page(request):
    """立库 3D 参数化视图（P3，三视图里的 WebGL-3d 那一路）。

    与 wms_grid_page 是**兄弟页**，不是替代：
      · 2D 库位网格 = 正交俯视，仓管按编号找格子（精确）；
      · 本页        = 透视 3D，厂长/客户看体量与密度（可转、可钻）。
    两页读**同一个接口**（/api/v1/wms/asrs/grid/?all=1）、同一套编号口径，
    四态配色也逐字相同 —— 口径只有一份，投影有两份（见 docs/twin_exec_plan.md §1.7）。

    为什么也是独立页（不 extends base.html）：它要能单独开一个窗口投到会议室屏上，
    塞进 SPA 会为了侧栏/顶栏/主题付三套生命周期，而这页不需要侧栏。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/asrs_3d.html")


def wms_screen_page(request):
    """仓库大屏（库存 / 物料 / 出入库）。

    与 twin_page 同一套：**独立页、不 extends base.html**。
    大屏机只有一个用途 —— 满屏挂着看，塞进 SPA 外壳反而要处理
    侧栏/顶栏/主题切换三套生命周期，而且大屏上根本不该出现侧边栏。

    未登录 -> 302 到登录页并带上 next，登录后回到这块屏
    （大屏机首次部署时手敲地址，登录完不能掉回首页）。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/wms_screen.html")


def production_screen_page(request):
    """生产大屏（独立页，投屏/大屏机直接打开）。

    与 wms_screen_page 同一套：不 extends base.html，未登录 302 带 next。
    为什么还要一个独立页：大屏机常驻挂墙，不该为了看一眼屏先进作业台点菜单；
    同时这个地址可以直接发给客户投屏，不需要带整个 SPA 外壳。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/production_screen.html")


def toc_buffer_page(request):
    """按单缓冲 PB（TOC M2a）—— 独立只读页（/app/toc-buffer/）。

    与 production_screen_page 同一套：不 extends base.html，未登录 302 带 next。
    页面只消费 GET /api/v1/dashboard/toc-buffer：口径、阈值、颜色、优先序
    全部由后端下发，前端不重算、不补口径。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/toc_buffer.html")


def toc_constraints_page(request):
    """TOC M1 约束档案 —— 独立页（/app/toc-constraints/）。

    与 toc_buffer_page 同一套：不 extends base.html，未登录 302 带 next。
    页面消费 /api/v1/mes/toc-constraints/（列表/建档/确认/设主/关闭）；
    路由下方「可选车间」与「能否设主」两个展示前提由服务端下发，
    真正的权限与校验仍在接口里（前端隐藏按钮不算权限，403 仍会显示后端 message）。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    from common.enums import Workshop as WorkshopEnum
    from common.workshop_scope import resolve_user_workshops
    workshops = visible_workshop_choices(WorkshopEnum)
    # 只读角色（与 roles.user_profile 的 readonly 同源）只展示不提供写按钮；
    # 服务端仍由 DenyReadonlyRoleWrites 兜底，前端隐藏不算权限。
    is_readonly = False
    if not request.user.is_superuser:
        for name in request.user.groups.values_list("name", flat=True):
            cfg = roles.role_config(name)
            if cfg and cfg.get("readonly"):
                is_readonly = True
                break
    return render(request, "app/toc_constraints.html", {
        "toc_boot": {
            "workshops": [{"code": c, "label": l} for c, l in workshops],
            "scopeFull": len(workshops) == len(WorkshopEnum.choices),
            "canWrite": not is_readonly,
            "canManagePrimary": (not is_readonly) and
                                (resolve_user_workshops(request.user) is None),
        },
    })


def components_demo_page(request):
    """组件库（独立页，开发与设计参考用，不是业务页面）。

    为什么需要它（2026-11-20）：
      做 TOC 大屏时前端找不到 `.kpi` 的子类结构，手写了 99 行模板 + 542 行 JS
      自造一套 `.ps-cell-*`，被用户当场否掉。根因不是能力问题，是**组件只有
      CSS 没有说明书** —— app.css 3186 行里 15 个组件被引用 1800+ 次，
      但没人知道"正确写法"长什么样，于是每个新页面都从零猜一遍。

    这一页把 11 类共用组件的**真实渲染效果 + 可直接复制的代码**放在同一屏，
    并列出还缺的 6 类业务形态组件。新页面前先看这里。

    与 production_screen_page 同一套外壳约定：不 extends base.html、未登录 302。
    """
    if not request.user.is_authenticated:
        return redirect(f"/login/?next={request.path}")
    return render(request, "app/components_demo.html")


# ==================== 生产大屏（单端点聚合） ====================
@api_view(["GET"])
@permission_classes([IsAuthenticated, DenyReadonlyRoleWrites])
def production_screen(request):
    """生产大屏：一次返回首屏 4 卡 + 明细 5 块（契约 §2 顶层 schema）。

    ## 为什么必须是一个端点
    K9 是**比值**（首道 24h 完工量 ÷ 瓶颈 24h 产出）。分子分母来自两次请求，
    就会算出一个**根本不存在的比值**，而且没有任何地方会报错。
    所以：一次取数、一个 `as_of`。

    ## 参数
    - `window`：本期只接受 `24h`，其他值 400 `unsupported_window`；
    - `workshop`：必须与 `scoped()` 可见集求交，传了不可见车间 → 403
      `workshop_not_visible`（**不能返回空**：空集和"这个车间真没数据"
      长得一模一样，而这两件事该由不同人处理）。

    ## ETag
    `sha1(规范化 JSON（不含 as_of）)[:16].scope_tag`；`If-None-Match` 命中 → 304。
    先算哈希再决定组不组 body —— 304 的价值就是不序列化、不传输。
    """
    from common.scope import visible_workshops

    from dashboard.production_screen import build_payload, etag_of

    window = request.query_params.get("window", "24h")
    if window != "24h":
        return Response(
            {"code": "unsupported_window",
             "detail": f"本期只支持 window=24h，收到 {window}"}, status=400)

    shop = request.query_params.get("workshop") or None
    shops = visible_workshops()
    if shop:
        if shops is not None and shop not in set(shops):
            return Response(
                {"code": "workshop_not_visible",
                 "detail": f"你看不到车间 {shop} 的数据"}, status=403)

    payload = build_payload(request, workshop_filter=shop)
    etag = '"%s"' % etag_of(payload)
    headers = {
        "ETag": etag,
        "Cache-Control": "private, no-cache",
        "Vary": "Cookie",
    }
    if _etag_hit(request, etag):
        return Response(status=304, headers=headers)

    # as_of 只在返回体里出现，**不进哈希**（见 etag_of 的注释）
    from django.utils import timezone

    body = dict(payload)
    body["as_of"] = timezone.localtime(timezone.now()).isoformat(
        timespec="seconds")
    return Response(body, headers=headers)
