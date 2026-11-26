"""对外 MCP 服务（我们是**服务端**，把本系统能力暴露给外部 AI 客户端）
================================================================================
⚠ 与 `models.McpServer` 方向相反，别混：
    `McpServer`   = 我们去连别人的 MCP 服务器（客户端）
    `McpExposure` = 别人来连我们（服务端），本文件就是它

## 协议实现范围（刻意只做最小可用）
MCP 的 Streamable HTTP 传输，本质就是「POST 一个 JSON-RPC 2.0 请求，返回一个 JSON」。
本文件实现四个方法：
    initialize   握手（返回协议版本、能力、服务名）
    tools/list   列出可用工具（受"只读模式 + 允许清单"过滤）
    tools/call   调用工具
    ping         探活
**没有实现**：SSE 长连接、sampling、roots、prompts、resources、进度通知。
理由：这个项目要的是"AI 能查到 MES/WMS 的真实数据"，而不是协议完备性；
先把"查得到、控得住"做出来，需要推送时再补 SSE（补的时候只需加一个 GET 分支）。

## 三条安全约束（改这个文件前先读）
1. **默认关闭**：`McpExposure.enabled=False` 时一律 403。要开必须有人去页面点开。
2. **只读工具在"列表层"就过滤掉，不是调用时拒绝**：写工具不出现在 tools/list 里。
   —— 因为"看得见但调不动"会让 AI 反复重试，并把失败归因成"系统不稳定"。
3. **令牌比较用 `secrets.compare_digest`**：普通 `==` 会在第一个不同字节返回，
   时间差足以逐字节猜出令牌（这不是理论风险，是教科书攻击）。
"""

import json
import secrets
import time
from collections import defaultdict, deque

from django.db.models import Count, Sum
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from mdm.models import Machine
from mes.models import DispatchList, WorkOrder
from wms.models import Inventory

from .models import McpExposure

SERVER_NAME = "open-smart-factory"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"   # 客户端会按这个版本决定怎么发请求


# ==================== 工具注册表 ====================
# 每个工具：name / title / description / readonly / inputSchema / run
# `inputSchema` 用 JSON Schema（MCP 要求），参数名与 run 的签名一一对应。

def _tool_work_order_list(args):
    qs = WorkOrder.objects.all()
    status = (args.get("status") or "").strip()
    if status:
        qs = qs.filter(status=status)
    limit = min(int(args.get("limit") or 20), 100)
    rows = []
    for wo in qs.order_by("-id")[:limit]:
        rows.append({
            "wo_no": wo.wo_no,
            "status": wo.status,
            "plan_qty": float(wo.plan_qty or 0),
            "finished_qty": float(getattr(wo, "finished_qty", 0) or 0),
            "product": getattr(getattr(wo, "product", None), "name", ""),
        })
    return {"count": len(rows), "items": rows}


def _tool_dispatch_list(args):
    qs = DispatchList.objects.select_related("work_order", "machine")
    status = (args.get("status") or "").strip()
    if status:
        qs = qs.filter(status=status)
    limit = min(int(args.get("limit") or 20), 100)
    rows = []
    for d in qs.order_by("-id")[:limit]:
        rows.append({
            "dispatch_no": d.dispatch_no,
            "wo_no": getattr(d.work_order, "wo_no", ""),
            "machine": getattr(d.machine, "code", "") or "",
            "status": d.status,
            "plan_qty": float(d.plan_qty or 0),
            "done_qty": float(d.done_qty or 0),
        })
    return {"count": len(rows), "items": rows}


def _tool_inventory_query(args):
    qs = Inventory.objects.select_related("location")
    code = (args.get("material_code") or "").strip()
    if code:
        qs = qs.filter(material_code__icontains=code)
    limit = min(int(args.get("limit") or 20), 100)
    rows = []
    for inv in qs.order_by("-id")[:limit]:
        rows.append({
            "material_code": inv.material_code,
            "material_name": inv.material_name,
            "batch_no": inv.batch_no,
            "location": getattr(inv.location, "code", ""),
            "quantity": float(inv.quantity or 0),
            "unit": inv.unit,
        })
    return {"count": len(rows), "items": rows}


def _tool_machine_status(args):
    workshop = (args.get("workshop") or "").strip()
    qs = Machine.objects.all()
    if workshop:
        qs = qs.filter(workshop=workshop)
    dist = list(qs.values("status").annotate(n=Count("id")).order_by("-n"))
    running = list(qs.filter(status="running").values("code", "name")[:20])
    return {
        "total": qs.count(),
        "by_status": [{"status": d["status"], "count": d["n"]} for d in dist],
        "running": running,
    }


def _tool_work_order_append_note(args):
    """唯一一个**写**工具：给工单追加一条备注。

    为什么选它作为"写"的代表：可逆（备注是自由文本）、不影响数量与状态，
    却能真实证明"只读模式会把写工具从列表里摘掉"这条约束在工作。
    """
    wo_no = (args.get("wo_no") or "").strip()
    note = (args.get("note") or "").strip()
    if not wo_no:
        raise ValueError("缺少参数 wo_no")
    if not note:
        raise ValueError("缺少参数 note")
    try:
        wo = WorkOrder.objects.get(wo_no=wo_no)
    except WorkOrder.DoesNotExist:
        raise ValueError(f"工单不存在：{wo_no}")
    old = (wo.remark or "")
    wo.remark = (old + ("\n" if old else "") + f"[MCP] {note}")[:2000]
    wo.save(update_fields=["remark"])
    return {"ok": True, "wo_no": wo.wo_no, "remark_len": len(wo.remark)}


TOOLS = [
    {
        "name": "work_order_list",
        "title": "查询生产工单",
        "description": "按状态查生产工单，返回工单号、状态、计划数量、完工数量、产品名。",
        "readonly": True,
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "工单状态，如 pending/running/done；留空＝全部"},
                "limit": {"type": "integer", "description": "返回条数，默认 20，最大 100"},
            },
        },
        "run": _tool_work_order_list,
    },
    {
        "name": "dispatch_list",
        "title": "查询派工单",
        "description": "按状态查派工单，返回派工单号、所属工单、机台、状态、计划/完成数量。",
        "readonly": True,
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "pending/assigned/running/done；留空＝全部"},
                "limit": {"type": "integer", "description": "返回条数，默认 20，最大 100"},
            },
        },
        "run": _tool_dispatch_list,
    },
    {
        "name": "inventory_query",
        "title": "查询库存",
        "description": "按物料编码模糊查询库存，返回物料、批次、库位、数量、单位。",
        "readonly": True,
        "inputSchema": {
            "type": "object",
            "properties": {
                "material_code": {"type": "string", "description": "物料编码，支持模糊匹配；留空＝全部"},
                "limit": {"type": "integer", "description": "返回条数，默认 20，最大 100"},
            },
        },
        "run": _tool_inventory_query,
    },
    {
        "name": "machine_status",
        "title": "查询机台状态",
        "description": "统计机台运行状态分布，并列出正在运行的机台。",
        "readonly": True,
        "inputSchema": {
            "type": "object",
            "properties": {
                "workshop": {"type": "string", "description": "车间编码，如 bag/fabric/print；留空＝全厂"},
            },
        },
        "run": _tool_machine_status,
    },
    {
        "name": "work_order_append_note",
        "title": "给工单追加备注",
        "description": "在工单备注末尾追加一行（会带上 [MCP] 前缀）。这是写操作，只读模式下不可用。",
        "readonly": False,
        "inputSchema": {
            "type": "object",
            "properties": {
                "wo_no": {"type": "string", "description": "工单号"},
                "note": {"type": "string", "description": "备注内容"},
            },
            "required": ["wo_no", "note"],
        },
        "run": _tool_work_order_append_note,
    },
]


def visible_tools(cfg):
    """按配置过滤出"这个实例愿意给出去"的工具。

    两条规则，顺序不能反：
      1. 先按 readonly 过滤 —— 只读模式下写工具**根本不该存在**
      2. 再按 allowed_tools 收敛 —— 填了就只给列出的那些
    """
    tools = TOOLS
    if cfg.readonly:
        tools = [t for t in tools if t["readonly"]]
    try:
        allow = json.loads(cfg.allowed_tools or "[]")
    except Exception:
        allow = []
    if allow:
        allow_set = set(allow)
        tools = [t for t in tools if t["name"] in allow_set]
    return tools


def _schema_of(t):
    """出参里不带 run（函数不能序列化），只给协议要求的三样。"""
    return {
        "name": t["name"],
        "description": t["description"],
        "inputSchema": t["inputSchema"],
    }


# ==================== 限速（进程内） ====================
# P0 用进程内滑动窗口：单进程 runserver 下够用。
# ⚠ 多进程部署（gunicorn 多 worker）时它**只在单个进程内生效**，
#    那时要换成 Redis 计数 —— 这条写在这里，免得有人以为它是全局限速。
_HITS = defaultdict(deque)


def _rate_ok(cfg, token):
    limit = int(cfg.rate_limit_per_min or 0)
    if limit <= 0:
        return True
    now = time.time()
    q = _HITS[token]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


# ==================== JSON-RPC 出口 ====================
def _rpc_result(rid, result):
    return JsonResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _rpc_error(rid, code, message, data=None, status=200):
    payload = {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}
    if data is not None:
        payload["error"]["data"] = data
    resp = JsonResponse(payload, status=status)
    return resp


@csrf_exempt
@require_http_methods(["POST"])
def mcp_endpoint(request):
    """对外 MCP 入口：POST 一个 JSON-RPC 2.0，回一个 JSON。

    为什么 CSRF 豁免：调用方是 AI 客户端（服务器到服务器），不带浏览器 Cookie，
    也没有 CSRF token。真正的门是 Bearer 令牌 + enabled 开关，两样都在下面检查。
    """
    cfg = McpExposure.load()
    if not cfg.enabled:
        return JsonResponse({"error": "对外 MCP 服务未启用"}, status=403)
    if not cfg.auth_token:
        return JsonResponse({"error": "尚未生成访问令牌，请先在「AI 接入」页生成"}, status=403)

    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token or not secrets.compare_digest(token, cfg.auth_token):
        return JsonResponse({"error": "令牌无效"}, status=401)

    if not _rate_ok(cfg, token):
        return JsonResponse({"error": f"超过每分钟调用上限（{cfg.rate_limit_per_min} 次）"},
                            status=429)

    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except Exception:
        return _rpc_error(None, -32700, "Parse error：请求体不是合法 JSON")
    if not isinstance(payload, dict):
        return _rpc_error(None, -32600, "Invalid Request：JSON-RPC 只接受单个对象（暂不支持批量）")

    rid = payload.get("id")
    method = payload.get("method")
    params = payload.get("params") or {}

    if method == "initialize":
        return _rpc_result(rid, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })

    if method == "ping":
        return _rpc_result(rid, {})

    if method == "tools/list":
        return _rpc_result(rid, {"tools": [_schema_of(t) for t in visible_tools(cfg)]})

    if method == "tools/call":
        name = (params.get("name") or "").strip()
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _rpc_error(rid, -32602, "Invalid params：arguments 必须是对象")
        # 关键：**用过滤后的集合**去查，而不是用全表查再判断 ——
        # 前者"不存在"，后者是"存在但不让调"，两者对 AI 的行为完全不同。
        allowed = {t["name"]: t for t in visible_tools(cfg)}
        tool = allowed.get(name)
        if not tool:
            return _rpc_error(rid, -32602,
                              f"工具不可用：{name}（可能被只读模式或允许清单排除）")
        try:
            data = tool["run"](args)
        except Exception as exc:
            return _rpc_result(rid, {
                "content": [{"type": "text", "text": f"调用失败：{exc}"}],
                "isError": True,
            })
        return _rpc_result(rid, {
            "content": [{"type": "text",
                         "text": json.dumps(data, ensure_ascii=False, indent=2)}],
            "isError": False,
        })

    return _rpc_error(rid, -32601, f"Method not found：{method}")


@csrf_exempt
@require_http_methods(["GET", "OPTIONS"])
def mcp_info(request):
    """GET 不跑协议，只回一句人话 —— 免得有人用浏览器打开看到 405 以为服务挂了。"""
    cfg = McpExposure.load()
    return JsonResponse({
        "service": SERVER_NAME,
        "protocol": PROTOCOL_VERSION,
        "enabled": cfg.enabled,
        "readonly": cfg.readonly,
        "tools": [t["name"] for t in visible_tools(cfg)] if cfg.enabled else [],
        "usage": "POST JSON-RPC 2.0 到本地址，Header 带 Authorization: Bearer <令牌>",
    })
