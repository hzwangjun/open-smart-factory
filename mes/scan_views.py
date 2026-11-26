"""扫码入库的 H5 页面与接口（**无登录**，靠签名令牌，见 mes/scan.py 的说明）。

## 为什么单独一个模块、不走 /app/

`/app/` 那套是带侧边栏的 SPA 外壳，手机上打开会：侧栏挤掉一半屏、表格横滑、
按钮小得点不准。仓库现场要的是"扫一下、看一眼、点一下确认"，所以这里是一个
**独立极简页**（不 extends base.html），只承载一条报工的入库信息与一个动作。

## 三个入口

    GET  /scan/report/<token>/                     扫码页（仓管看）
    GET  /api/v1/scan/report/<token>/              同一条报工的 JSON（页面用）
    POST /api/v1/scan/report/<token>/receive/      确认入库（页面上的按钮调它）

⚠ POST 接口 **csrf_exempt**：页面没有登录态、拿不到 CSRF token。
   安全性由"签名令牌 + 7 天有效期 + 幂等"承担，理由写在 mes/scan.py 头部。
"""

import json
import logging

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import scan
from .models import ReportRecord

logger = logging.getLogger(__name__)


def _report_or_none(token):
    pk = scan.parse_token(token)
    if pk is None:
        return None
    return (ReportRecord.objects
            .select_related("work_order", "work_order__product",
                            "work_order__sales_order", "dispatch", "dispatch__step")
            .filter(pk=pk).first())


def _context(report):
    """一条报工 → 页面/接口共用的数据（口径只写一份）。"""
    order = scan.inbound_order_of(report)
    wo = report.work_order
    dispatch = report.dispatch
    from .route_signature import execution_step
    step = execution_step(dispatch) if dispatch else None
    warehouse = None
    if order is not None:
        warehouse = order.warehouse
    elif step is not None:
        # 入库单还没建（未完工）时，先把"本该入哪个仓"显示出来 ——
        # 否则仓管看到空白仓库名，会以为这单不用入库。
        warehouse = step.output_warehouse

    return {
        "report_id": report.pk,
        "wo_no": wo.wo_no if wo else "",
        "order_no": (wo.sales_order.order_no if wo and wo.sales_order_id else ""),
        "product": (wo.product.name if wo and wo.product_id else ""),
        "product_code": (wo.product.code if wo and wo.product_id else ""),
        "qty": str(report.qty or ""),
        "good_qty": str(report.good_qty or ""),
        "scrap_qty": str(report.scrap_qty or ""),
        "unit": report.effective_unit,
        "dispatch_no": dispatch.dispatch_no if dispatch else "",
        "step_name": step.name if step else report.step_name,
        "operator": report.operator,
        "reported_at": report.reported_at.strftime("%Y-%m-%d %H:%M")
                       if report.reported_at else "",
        "warehouse": warehouse.name if warehouse else "",
        "warehouse_code": warehouse.code if warehouse else "",
        "inbound_no": order.order_no if order else "",
        "inbound_status": order.get_status_display() if order else "",
        "inbound_done": bool(order and order.status == "done"),
        # "能不能点"只由一件事决定：入库单存在且还没完成。
        "can_confirm": False,
    }


@require_GET
def scan_report_page(request, token):
    report = _report_or_none(token)
    if report is None:
        # 失效/篡改都走这里。页面上要说清"为什么打不开"，而不是白屏。
        return render(request, "scan/report.html",
                      {"invalid": True, "token": token}, status=404)
    return render(request, "scan/report.html",
                  {"invalid": False, "token": token, "info": _context(report)})


@require_GET
def scan_report_info(request, token):
    report = _report_or_none(token)
    if report is None:
        return JsonResponse({"detail": "二维码已失效或无效"}, status=404)
    return JsonResponse(_context(report))


@csrf_exempt
@require_POST
def scan_report_receive(request, token):
    """确认入库。幂等：已完成的再点一次返回成功文案，不重复入库。"""
    return JsonResponse({"ok": False, "message": "请使用周转标签发起入库申请，货到后由仓管确认。"}, status=410)


# ============================================================
# 工单 / 派工单二维码页（2026-10-26，只读）
# ============================================================
@require_GET
def scan_object_page(request, token):
    """扫工单/派工单二维码打开的只读页（不需要登录，令牌即凭证）。

    与报工页的区别：这里**没有动作**，只显示"这是哪张单、做到哪一步"。
    贴在车间墙上的纸张，扫码的人可能是任何岗位。
    """
    kind, obj_id = scan.parse_object_token(token)
    if kind is None:
        return render(request, "scan/object.html",
                      {"invalid": True}, status=404)

    if kind == "wo":
        from .models import WorkOrder

        wo = (WorkOrder.objects
              .select_related("product", "sales_order", "route")
              .filter(pk=obj_id).first())
        if wo is None:
            return render(request, "scan/object.html", {"invalid": True}, status=404)
        info = scan.workorder_context(wo)
    else:
        from .models import DispatchList

        dp = (DispatchList.objects
              .select_related("work_order", "work_order__product",
                              "work_order__sales_order", "step", "machine")
              .filter(pk=obj_id).first())
        if dp is None:
            return render(request, "scan/object.html", {"invalid": True}, status=404)
        info = scan.dispatch_context(dp)
    return render(request, "scan/object.html", {"invalid": False, "info": info})


# ==================== 现场作业 H5（2026-11-18，需要登录）====================

@login_required
@never_cache
def h5_home(request):
    """移动端作业台：待办搬运任务 + 扫码 + 其它入口。

    ## 为什么这一页**需要登录**，而 scan/report 那几页不需要
    `scan/report/<token>/` 是"印刷标签上的二维码"：码本身就是凭证，
    仓管扫了就能看，不该让他先登录。
    本页是**作业台**：能看到"我的全部待办"、能改任务状态 ——
    这类权限不能靠一个印在标签上、撕下来就能传的令牌承担。
    代价是 PDA 上要登录一次（session 长期有效），可接受。

    ## 为什么不 extends base.html
    与 scan 那几个页同理：SPA 外壳在 5 寸屏上吃掉太多高度。
    """
    from django.shortcuts import render
    return render(request, "scan/h5.html")
