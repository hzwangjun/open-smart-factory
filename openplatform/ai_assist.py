"""AI 场景编排层（2026-11-21，P0：自然语言查数 + 质检不良归类）

## 这一层做什么、不做什么

openplatform 已经有「插座」：`AiProvider`（调哪个模型 / 用什么钥匙）、
`adapters.call_ai`（单轮 prompt→text）、对外 MCP 网关（5 个工具）。
本文件是「电器」：把业务问题翻译成一次模型调用，再把结果校验成人能核对的答案。

**只做两件事**：
  1. A1 自然语言查数 —— 用户问一句话，系统去查真实数据，模型只负责"组织语言"；
  2. A2 质检不良归类 —— 质检员写不良描述，模型从**已有代码白名单**里建议一个。

## 三条不能破的规矩（改这个文件前先读）

1. **模型不产数字，只组织语言**。工单号、数量、库位码全部来自数据库查询，
   模型只把它们写成一段话。为什么：模型编造一个"工单 WO-999 延期"比查不到危险得多 ——
   查不到是明确的，编造的会被当成事实写进班前会。
2. **查询必须带车间范围**。对外 MCP 的 4 个只读工具用 `Model.objects.all()`，
   那是"外部客户端带自己的令牌、由网关授权"的场景；内部 AI 助手面对的是本系统用户，
   必须走 `common.scope.scoped()`。直接复用 MCP 的 run() 会把车间主任的范围捅穿。
3. **失败要降级成"我看不懂 / 暂时查不到"**，不许把模型异常、超时包装成业务结论。

## 教学注：为什么用白名单校验而不是让模型自由输出

A2 让模型"从已有 defect_code 里选一个"。即使模型返回了一个不存在的代码，
白名单比对会把它挡掉，前端展示"暂无匹配代码"。这叫**约束解码的穷人版**：
不追求模型一定对，只保证模型错了也污染不了数据。
"""

import json
import re

from django.db.models import Q

from common.scope import scoped
from mes.models import DispatchList, QualityRecord, WorkOrder
from mes.scoping import visible_work_orders
from mdm.models import Machine
from wms.models import Inventory

from .adapters import call_ai
from .http_client import IntegrationError
from .models import AiProvider


# ---------- A1：意图 → 结构化查询 ----------
# 每个意图给：一个判据（关键词）、一个查询函数。
# 为什么不用模型自己决定调哪个工具：项目现有 call_ai 是单轮 prompt→text，
# 没有 function calling；引入 tool calling 要改适配器 + 加协议分支，
# 那是 P1 的事。P0 用关键词路由，覆盖现场最高频的四类问法，够用且可测。

_QUERY_LIMIT = 20  # 与 MCP 工具默认一致：一次最多 20 条，防止答案刷屏

INTENTS = [
    ("inventory", ("库存", "余料", "还有多少", "多少库存", "物料")),
    ("machine", ("机台", "设备状态", "开机", "停机", "运行")),
    ("dispatch", ("派工", "派单", "工单派")),
    ("work_order", ("工单", "订单进度", "完工", "生产进度")),
]


def detect_intent(question):
    """先按关键词定意图。命中多个时取第一个（列表已按"最具体"排序）。

    为什么不让模型选：模型选错时用户看不到"为什么查的是库存"；
    关键词命中是确定的，答案下方能直接写"已按库存查询"，错了用户一眼能纠正。
    """
    q = (question or "").strip()
    for name, words in INTENTS:
        for w in words:
            if w in q:
                return name, w
    return None, None


def _work_order_rows():
    # 工单没有 workshop 字段，车间归属来自派工单。用 mes.scoping 的既定口径：
    # Exists 子查询（不 join、不乘行）、一个车间才归属、空集合返回空。
    return list(visible_work_orders().order_by("-id")[:_QUERY_LIMIT].values(
        "wo_no", "status", "plan_qty", "finished_qty"))


def _dispatch_rows():
    # 派工单 workshop 必填，所以 shared=False（不加"空串=全厂可见"的 R0）——
    # 与 mes/quality_batch_api.py 的口径一致。
    return list(scoped(DispatchList, "workshop", shared=False).select_related(
        "work_order", "machine").order_by("-id")[:_QUERY_LIMIT].values(
        "dispatch_no", "status", "plan_qty", "done_qty",
        "work_order__wo_no", "machine__code"))


def _inventory_rows():
    return list(scoped(Inventory, "location__warehouse__workshop").select_related(
        "location").order_by("-id")[:_QUERY_LIMIT].values(
        "material_code", "material_name", "batch_no", "quantity", "unit",
        "location__code"))


def _machine_rows():
    return list(scoped(Machine).order_by("-id")[:_QUERY_LIMIT].values(
        "code", "name", "status", "workshop"))


# 每个意图回答"查到了什么"用的中文标签 + 主键字段 + 中文列头。
# 列头必须是中文：C-005 规定界面上不许逐字显示 wo_no 这种字段名。
INTENT_META = {
    "work_order": ("生产工单", "wo_no", _work_order_rows, [
        ("wo_no", "工单号"), ("status", "状态"),
        ("plan_qty", "计划数"), ("finished_qty", "完工数")]),
    "dispatch": ("派工单", "dispatch_no", _dispatch_rows, [
        ("dispatch_no", "派工单号"), ("work_order__wo_no", "工单号"),
        ("machine__code", "机台"), ("status", "状态"),
        ("plan_qty", "计划数"), ("done_qty", "完成数")]),
    "inventory": ("库存", "material_code", _inventory_rows, [
        ("material_code", "物料编码"), ("material_name", "物料名称"),
        ("batch_no", "批次"), ("location__code", "库位"),
        ("quantity", "数量"), ("unit", "单位")]),
    "machine": ("机台", "code", _machine_rows, [
        ("code", "机台编码"), ("name", "机台名称"),
        ("status", "状态"), ("workshop", "车间")]),
}


def query_rows(intent):
    """返回 (中文标签, 主键字段名, 行列表, 中文列定义)。行里的数字都是 Decimal，
    交给 JSON 前由视图层转字符串 —— 这一层不碰序列化。"""
    label, key, fn, columns = INTENT_META[intent]
    return label, key, fn(), columns


def build_query_prompt(question, label, rows, key):
    """模型只做一件事：把给定数据写成一段话。

    提示词里明确写"只能用下面给出的数据，不许补充"，并要求带上主键 ——
    但**不依赖模型听话**：视图层还会做主键校验（见 assert_key_present）。
    """
    shown = []
    for r in rows:
        shown.append({k: (str(v) if k == key else v) for k, v in r.items()})
    data = json.dumps(shown, ensure_ascii=False, default=str)
    return (
        "你是车间的查数助手。用户问：\"%s\"\n"
        "系统已按【%s】查到以下真实数据（共 %d 条，最多 20 条）：\n%s\n"
        "要求：\n"
        "1. 只用上面的数据回答，不要编造任何单号、数量、库位或时间；\n"
        "2. 回答里必须至少出现一个真实标识（如 %s）；\n"
        "3. 数据为空时只回答\"没有查到符合条件的记录\"，不要推测原因；\n"
        "4. 用不超过 80 个字的中文回答，不要列表、不要 Markdown。"
    ) % (question[:500], label, len(rows), data, key)


def assert_key_present(answer, rows, key):
    """可核对守卫：模型回答里必须至少有一个真实主键。

    为什么在服务端校验而不是只靠提示词：提示词是"请求"，校验是"保证"。
    模型偶尔会写"有几张工单延期了"却不带单号 —— 这时答案无法核对，
    宁可降级成结构化表格，也不能让用户拿着一句没出处的话去开会。
    """
    if not rows:
        return True  # 空结果允许"没查到"
    text = answer or ""
    return any(str(r.get(key, "")) in text for r in rows if r.get(key))


# ---------- A2：质检不良代码建议 ----------
CODE_RE = re.compile(r"[A-Za-z0-9_\-]{1,64}")


def known_defect_codes(limit=200):
    """历史里出现过的不良代码，作为模型输出的白名单。

    为什么从真实记录取、不建字典表：不良代码目前就是自由文本（64 字），
    没有字典表；建一张新表要迁移 + 维护，而历史值已经天然是"本厂口径"。
    P1 若要治理代码规范，再建字典表，这里改读字典即可。
    """
    rows = (QualityRecord.objects.exclude(defect_code="")
            .values_list("defect_code", flat=True).distinct()[:limit])
    return sorted(str(x) for x in rows)


def build_defect_prompt(description, codes):
    """让模型从白名单里挑一个最贴近的代码；没有合适的就说 none。"""
    opts = "、".join(codes) if codes else "（暂无历史代码）"
    return (
        "你是质检员的不良代码助手。质检员写的不良描述是：\"%s\"\n"
        "本厂历史用过的不良代码有：%s\n"
        "要求：只从上面的代码里选一个最贴近的，只输出代码本身，不要解释；"
        "如果一个都不贴切，只输出 none。"
    ) % (description[:256], opts)


def parse_defect_answer(text, codes):
    """解析模型输出，并强制白名单校验。

    返回值：(code, reason)。code 为空表示"不建议"，reason 给前端展示原因。
    模型输出可能是 `STITCH_SKIP`、``"STITCH_SKIP"``、``none``、
    甚至夹一句解释 —— 用宽松正则取第一个像代码的 token，再比对白名单。
    """
    raw = (text or "").strip()
    if not raw:
        return "", "模型未返回建议"
    if raw.lower().startswith("none"):
        return "", "现有代码都不贴切，请手动填写"
    m = CODE_RE.search(raw)
    if not m:
        return "", "建议结果无法识别，请手动填写"
    candidate = m.group(0)
    if candidate.lower() == "none":
        return "", "现有代码都不贴切，请手动填写"
    if codes and candidate not in codes:
        return "", "建议的代码不在本厂历史代码中，未采纳"
    return candidate, ""


def default_provider():
    """取默认、启用、且是文本问答用途的服务。

    为什么排除 model_generation：3D 生成服务（Meshy/Tripo）不会说人话，
    拿它回答车间问题只会拿到错误结构。
    """
    return (AiProvider.objects.filter(enabled=True, is_default=True)
            .filter(Q(model_generation="") | Q(model_generation="skill")).first())


def ask(provider, prompt, max_tokens=200):
    """统一调用入口。异常原样抛给视图层，由视图层决定降级文案。"""
    if provider is None:
        raise IntegrationError("尚未配置默认的 AI 服务，请在「开放平台 → AI 接入」添加")
    return call_ai(provider, prompt, max_tokens=max_tokens)
