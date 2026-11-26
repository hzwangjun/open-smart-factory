"""扫码入库：令牌、二维码、H5 页面与"确认入库"动作（2026-10-26）。

## 这条链路为什么存在

改造前的闭环是：**派工单完工那一刻自动**建入库单 → 确认 → 收货 → 上架任务自动完成。
也就是说"入库"是系统的动作，仓库那边只是事后看到账上多了货。

用户要的口径（2026-10-26 拍板）：
    报工只代表"做出来了"，**入库必须由仓库扫码确认**才算数。

所以现在分两段：
    ① 完工时 `mes/handlers.py::_receive_via_inbound_document` 只**建单并确认**
       （`confirmed` = 已确认待收货），库存不动；
    ② 仓管扫报工记录上的二维码 → 打开 H5 页 → 点【确认入库】→ 本模块确认收货并写库存。

    另有**同口径的人工入口**：作业台「出入库管理 → 按单号入库」输单号即可。
    两者共用 `wms.services.receive_all_and_putaway`（唯一实现），
    免得"扫码按应收收、人工按实收收"这种两处口径不一致。

⚠ **只改 `inbound` 类工序，`transfer`（线边仓转成品仓）保持自动**：
   那是移库不是入库（进出都是自家仓），让仓管去"确认入库"没有业务含义。

⚠ **级联后果（必须知道）**：制袋完工不入库 ⇒ 线边仓没货 ⇒ 质检入库（transfer）
   就转不动。所以现场顺序变成「制袋完工 → 扫制袋码收货 → 质检完工 → 转库」。
   这不是 bug，是不收货就没东西可检 —— 但排产/培训要按这个顺序讲。

## 为什么用签名令牌而不是登录

扫码的是仓库现场的平板/手机，要求先登录会把"扫一下就入库"变成"登录→找报工→入库"，
用户明确要的是扫码即用。折中是：
    · 令牌用 `SECRET_KEY` 签名，改过一个字符就打不开；
    · **有效期 7 天**（`MAX_AGE_SEC`）—— 贴出去的单子一周内可扫，之后失效；
    · 令牌只能指向**一张报工记录**，不能遍历（不是自增 id 直连）；
    · 真正确认时仍会校验"这张报工所属派工单的入库单是否已入库"（幂等），
      重复扫不会重复入库。
风险写在这里：**拿到二维码照片的人在有效期内可以完成这次入库**。
现场这是可接受的（等同于拿到纸质单据），但如果以后要更严，加"扫码后再输一次工号"即可。
"""

import io
import logging

from django.core import signing
from django.utils import timezone

from common.deps import require_module

logger = logging.getLogger(__name__)

SALT = "mes.scan.inbound"
# 有效期 7 天：贴在工作台上的单子一周内可扫。
MAX_AGE_SEC = 7 * 24 * 3600


# ============================================================
# 令牌
# ============================================================
def report_token(report_id):
    """把报工记录 id 编成签名令牌（URL 安全）。"""
    return signing.dumps({"r": int(report_id)}, salt=SALT, compress=True)


def parse_token(token):
    """令牌 → 报工记录 id；过期或篡改返回 None（**不抛异常**）。

    为什么不抛：调用方是页面与接口，两者都要把"链接失效"渲染成一句人话，
    而不是 500。返回 None 最省事，判断只有一处。
    """
    try:
        payload = signing.loads(token, salt=SALT, max_age=MAX_AGE_SEC)
    except signing.BadSignature:
        return None
    except signing.SignatureExpired:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        return int(payload.get("r"))
    except (TypeError, ValueError):
        return None


def expires_at():
    return timezone.now() + timezone.timedelta(seconds=MAX_AGE_SEC)


# ============================================================
# 二维码
# ============================================================
def qr_svg(text):
    """生成 SVG 字符串（内联到页面/接口里，不落文件、不用 Pillow）。

    为什么出 **SVG** 而不是 PNG：
      · 不需要 Pillow（少一个二进制依赖，离线部署更省事）；
      · 打印时不糊（贴单要放大到 40mm 以上）；
      · 前端可以直接 `innerHTML` 塞进去，不用引第三方 QR 库、不用连 CDN。
    """
    qrcode = require_module("qrcode", feature="扫码入库（生成二维码）",
                            install='pip install "qrcode==8.2"')
    from qrcode.image.svg import SvgPathImage

    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                       box_size=10, border=2)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(image_factory=SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode("utf-8")


# ============================================================
# 报工 → 入库单
# ============================================================
def inbound_order_of(report):
    """这张报工对应哪张入库单（找不到返回 None）。

    口径：入库单是**按派工单**建的（`source_no = dispatch_no`，见 handlers），
    而报工是**按次**记的 —— 一张派工单可能报多次，只有完工那次才产出。
    所以这里按"报工所属派工单"去找，而不是按报工 id。
    """
    from wms.models import InboundOrder

    if report is None or report.dispatch_id is None:
        return None
    return (InboundOrder.objects
            .filter(biz_type="production",
                    source_no=report.dispatch.dispatch_no)
            .order_by("-id").first())


def confirm_inbound(report, actor=""):
    """旧报工扫码不能确认库存；请使用周转标签和仓库任务。"""
    return None, "请使用周转标签发起申请，并通过搬运任务确认到库。"


# ============================================================
# 工单 / 派工单二维码（2026-10-26 用户要求：显示当前订单信息）
# ============================================================
OBJ_SALT = "mes.scan.object"
OBJ_KINDS = {"wo": "work-order", "dp": "dispatch"}


def object_token(kind, obj_id):
    """工单/派工单的令牌。`kind` 只认 wo / dp —— 白名单，别让 URL 决定查哪张表。"""
    if kind not in OBJ_KINDS:
        raise ValueError(f"不认识的单据类型：{kind}")
    return signing.dumps({"k": kind, "i": int(obj_id)}, salt=OBJ_SALT,
                         compress=True)


def parse_object_token(token):
    """→ (kind, id)；失效/篡改返回 (None, None)。"""
    try:
        payload = signing.loads(token, salt=OBJ_SALT, max_age=MAX_AGE_SEC)
    except (signing.BadSignature, signing.SignatureExpired):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    kind = payload.get("k")
    if kind not in OBJ_KINDS:
        return None, None
    try:
        return kind, int(payload.get("i"))
    except (TypeError, ValueError):
        return None, None


def workorder_context(wo):
    """工单二维码页要显示的内容：订单、产品、数量、进度、派工与入库概况。

    刻意**不显示成本/客户联系方式**：这张纸会贴在车间，能看到的人很多，
    二维码只是"扫一下知道这是哪张单、做到哪一步"。
    """
    from .models import DispatchList, DispatchStatus

    dispatches = list(DispatchList.objects
                      .filter(work_order=wo)
                      .values("dispatch_no", "status", "done_qty", "plan_qty",
                              "machine__code", "workshop"))
    from wms.models import InboundOrder

    inbound = list(InboundOrder.objects
                   .filter(biz_type="production", source_no__in=
                           [d["dispatch_no"] for d in dispatches])
                   .values("order_no", "status", "source_no"))
    return {
        "kind": "wo",
        "wo_no": wo.wo_no,
        "order_no": wo.sales_order.order_no if wo.sales_order_id else "",
        "product": wo.product.name if wo.product_id else "",
        "product_code": wo.product.code if wo.product_id else "",
        "unit": wo.product.unit if wo.product_id else "",
        "plan_qty": str(wo.plan_qty or ""),
        "finished_qty": str(wo.finished_qty or ""),
        "good_qty": str(wo.good_qty or ""),
        "status": wo.get_status_display(),
        "delivery_date": (wo.sales_order.delivery_date.isoformat()
                          if wo.sales_order_id and wo.sales_order.delivery_date else ""),
        "route": wo.route.name if wo.route_id else "",
        "dispatches": [{"no": d["dispatch_no"],
                        "status_display": dict(DispatchStatus.choices)
                                               .get(d["status"], d["status"]),
                        "done": str(d["done_qty"] or ""),
                        "plan": str(d["plan_qty"] or ""),
                        "machine": d["machine__code"] or "",
                        "workshop": d["workshop"] or ""} for d in dispatches],
        "inbound": [{"no": i["order_no"], "source": i["source_no"],
                     "status": i["status"]} for i in inbound],
    }


def dispatch_context(dp):
    """派工单二维码页：工单号、工序、机台、计划/完成、报工与入库状态。"""
    from wms.models import InboundOrder

    order = (InboundOrder.objects
             .filter(biz_type="production", source_no=dp.dispatch_no)
             .order_by("-id").first())
    return {
        "kind": "dp",
        "dispatch_no": dp.dispatch_no,
        "wo_no": dp.work_order.wo_no,
        "order_no": (dp.work_order.sales_order.order_no
                     if dp.work_order.sales_order_id else ""),
        "product": (dp.work_order.product.name if dp.work_order.product_id else ""),
        "step": dp.step.name if dp.step_id else "",
        "workshop": dp.get_workshop_display() if dp.workshop else "",
        "machine": dp.machine.code if dp.machine_id else "",
        "team": dp.team,
        "operator": dp.operator_name,
        "plan_qty": str(dp.plan_qty or ""),
        "done_qty": str(dp.done_qty or ""),
        "good_qty": str(dp.good_qty or ""),
        "status": dp.get_status_display(),
        "inbound_no": order.order_no if order else "",
        "inbound_status": order.get_status_display() if order else "",
    }
