"""开放平台的服务层：字段映射引擎 + 数据点写入 + 探活模拟。

为什么字段映射要单独一层，而不是写在序列化器里
-------------------------------------------
同一套映射规则有三处会用：
  1. 页面上的 dry-run（给人看"这条映射会产生什么"）；
  2. 将来的真实出站调用（adapter）；
  3. 单元测试。
写在 serializer 里就只能服务第 1 处，第 2 处会抄一份 —— 然后两份慢慢分叉。
"""

import datetime
import re

from django.utils import timezone


# ==================== 协议提示 ====================
# 地址该填什么，完全由协议决定。放进后端常量而不是前端硬编码：
# 前端硬编码的话，新加协议时页面会给出**错的**格式提示（比不提示更坏）。
PROTOCOL_ADDRESS_HINT = {
    "modbus_tcp": "从站号（1-247），如 1",
    "opc_ua": "NodeId，如 ns=2;s=Coating03.Speed",
    "mqtt": "主题，如 factory/bag/line01/telemetry",
    "http": "接口路径，如 /meter/bag-01",
    "": "未指定协议",
}


# ==================== 字段变换（白名单，绝不 eval） ====================
def _identity(v):
    return v


def _trim(v):
    return v.strip() if isinstance(v, str) else v


def _upper(v):
    return v.upper() if isinstance(v, str) else v


def _lower(v):
    return v.lower() if isinstance(v, str) else v


def _to_int(v):
    """转整数；转不了返回 None（**不要返回 0** —— 0 是一个合法业务值）。"""
    if v is None or v == "":
        return None
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return None


def _to_float(v):
    if v is None or v == "":
        return None
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


_ISO_HINT = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _date_fmt(v):
    """把日期统一成 YYYY-MM-DD（对方系统常见要求）。

    只处理三种输入：date/datetime、"YYYY-MM-DD..." 字符串、以及
    能被 `fromisoformat` 认的字符串。认不出来原样返回 ——
    静默清空日期字段会让对方存一条"没有交期"的单，比报错更难查。
    """
    if v is None or v == "":
        return ""
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%Y-%m-%d")
    text = str(v).strip()
    if _ISO_HINT.match(text):
        return text[:10]
    try:
        return datetime.datetime.fromisoformat(text).strftime("%Y-%m-%d")
    except ValueError:
        return text


# 变换名 -> 纯函数。**新增变换只能往这里加**（server 端白名单），
# 不要做成用户可输入表达式 —— 那等于开放服务端代码执行。
TRANSFORMS = {
    "": _identity,
    "trim": _trim,
    "upper": _upper,
    "lower": _lower,
    "int": _to_int,
    "float": _to_float,
    "date_fmt": _date_fmt,
}

TRANSFORM_CHOICES = [
    ("", "原样"),
    ("trim", "去首尾空格"),
    ("upper", "转大写"),
    ("lower", "转小写"),
    ("int", "转整数"),
    ("float", "转小数"),
    ("date_fmt", "日期格式化为 YYYY-MM-DD"),
]


def apply_transform(name, value):
    """按变换名处理一个值；未登记的名字原样返回（并在结果里被标 warning）。"""
    fn = TRANSFORMS.get(name or "", _identity)
    return fn(value)


# ==================== 字段映射 dry-run ====================
def dry_run_mapping(api, payload=None, *, limit_rows=200):
    """用给定入参走一遍字段映射，**不发任何 HTTP 请求**。

    返回结构（前端直接渲染成两列对照表）：

        {
          "api": {...},                       # 接口摘要
          "demo_mode": true,                  # 常驻：没有真实调用
          "direction": "out",
          "source_side": "我方字段",           # 列头文案，由 direction 决定
          "target_side": "对方字段",
          "rows": [{source,target,transform,raw_value,value,status,required}],
          "mapped": {"orderNo": "..."},       # 实际要发出去的 body
          "missing_required": ["skuCode"],    # 必填但映射不上 -> 真实调用应拒绝
          "unmapped_source_fields": ["remark"],  # 入参里有、但没配映射的字段
          "unknown_transforms": ["foo"],      # 配了但白名单里没有的变换
          "ok": true,
          "message": "..."
        }

    `direction` 只影响**文案**，不影响算法：映射永远是
    "从 source_field 取值 -> 转换 -> 写到 target_field"。
    入向接口的 source 是对方传来的字段，出向是我方字段 ——
    配置时由人保证 source/target 填对，这里不去猜。
    """
    payload = payload if isinstance(payload, dict) else {}
    mappings = list(api.mappings.all())
    inbound = api.direction == "in"

    rows, mapped, missing, unknown = [], {}, [], []
    used_sources = set()

    for m in mappings[:limit_rows]:
        raw = payload.get(m.source_field)
        # 区分"没传这个 key" 和 "传了空串"：
        # 前者是配置/调用契约问题，后者是业务上确实为空。
        present = m.source_field in payload
        used_sources.add(m.source_field)

        if (m.transform or "") not in TRANSFORMS:
            unknown.append(m.transform)

        if not present or raw is None or raw == "":
            status = "missing"
            value = None
        else:
            value = apply_transform(m.transform, raw)
            status = "ok" if value is not None and value != "" else "empty_after_transform"
            # int/float 转换失败时 apply_transform 返回 None，这里会落到
            # "empty_after_transform" —— 必须显式暴露，不能假装成功，
            # 否则对方收到 null 而不是 500 件，是一笔查不出来的错账。

        if status != "ok" and m.is_required:
            missing.append(m.target_field)

        mapped[m.target_field] = value
        rows.append({
            "id": m.pk,
            "source": m.source_field,
            "target": m.target_field,
            "transform": m.transform,
            "required": m.is_required,
            "raw_value": raw if present else None,
            "value": value,
            "status": status,
        })

    unmapped = sorted(k for k in payload if k not in used_sources)

    if not mappings:
        ok, message = False, "该接口还没有配置字段映射，dry-run 无法进行"
    elif missing:
        ok = False
        message = (f"演示模式：未真实发送请求。{len(missing)} 个必填字段映射不上："
                   f"{'、'.join(missing)}")
    else:
        ok = True
        message = (f"演示模式：未真实发送请求。{len(rows)} 条映射全部完成"
                   + ("（部分字段转换后为空，请核对）"
                      if any(r["status"] != "ok" for r in rows) else ""))

    if unknown:
        message += f"；未登记的转换：{'、'.join(sorted(set(unknown)))}"

    return {
        "demo_mode": True,
        "api": {
            "id": api.pk,
            "code": api.code,
            "name": api.name,
            "system_code": api.system.code,
            "system_name": api.system.name,
            "direction": api.direction,
            "method": api.method,
            "path": api.path,
            "base_url": api.system.base_url,
        },
        "direction": api.direction,
        "source_side": "对方字段" if inbound else "我方字段",
        "target_side": "我方字段" if inbound else "对方字段",
        "rows": rows,
        "mapped": mapped,
        "missing_required": missing,
        "unmapped_source_fields": unmapped,
        "unknown_transforms": sorted(set(unknown)),
        "ok": ok,
        "message": message,
    }


def sample_payload(api):
    """给 dry-run 造一份**示例入参**（页面"填入示例"按钮用）。

    来源优先级：已配映射的 source_field > request_schema 里的字段名。
    用映射优先，是因为我们真正关心的就是"这些映射能不能走通"。
    """
    names = [m.source_field for m in api.mappings.all()]
    if not names:
        for f in (api.request_schema or {}).get("fields") or []:
            if isinstance(f, dict) and f.get("name"):
                names.append(f["name"])

    sample = {}
    for n in names:
        low = n.lower()
        if "date" in low or "time" in low:
            sample[n] = timezone.localdate().isoformat()
        elif "qty" in low or "quantity" in low or "count" in low or "num" in low:
            sample[n] = 100
        elif "code" in low or "no" in low or "id" in low:
            sample[n] = f"DEMO-{n.upper()[:8]}"
        elif "unit" in low or "uom" in low:
            sample[n] = "pcs"
        else:
            sample[n] = "demo"
    return sample


# ==================== 数据点写入 ====================
def record_datapoint(device, identifier, value, *, prop=None, when=None):
    """写一个数据点（**只保留最新值**，见 models.DataPoint 的说明）。

    用 update_or_create 而不是 create：unique_together(device, identifier)
    物理上只允许一行，create 第二次就会撞唯一键。
    """
    from .models import DataPoint, DataType

    when = when or timezone.now()
    num = None
    if prop is not None and prop.data_type in (DataType.INT, DataType.FLOAT):
        try:
            num = float(str(value).strip())
        except (TypeError, ValueError):
            num = None

    obj, _ = DataPoint.objects.update_or_create(
        device=device, identifier=identifier,
        defaults={"value": str(value), "num_value": num, "collected_at": when},
    )
    return obj
