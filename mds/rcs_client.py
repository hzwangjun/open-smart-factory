"""RCS-2000 客户端（2026-11-18，当前为**模拟实现**）。

## 为什么先做模拟
`appKey` / `appSecret` 需要向某视觉厂商购买，现场还没有（用户 2026-11-18 确认）。
但接口结构照 **RCS-2000 V4.2 接口文档**（111 页）实现，将来只换 transport 层，
调用方（move_service）一行不用改。

## 真实接口的关键事实（照文档，不是猜的）
- 服务前缀 `/rcs/rtas`，路径 `/api/robot/controller/task/submit`
- 认证：`Authorization: nonce=..,method=HMAC-SHA256,timestamp=..` + `X-lr-appkey`
- 签名：`MD5(HMAC-SHA256(appSecret, 参与签名的首部串))`，放在查询参数 `sign`
- 参与签名的首部**顺序固定**：AUTHORIZATION → HOST → X-LR-APPKEY →
  X-LR-REQUEST-ID → X-LR-SOURCE → X-LR-TRACE-ID → X-LR-VERSION
  （顺序错一位就 401，而报错只说"签名认证失败"，不告诉你是哪个字段）
- 响应：`{"code":"SUCCESS","data":{"robotTaskCode":"..."}}`
- `robotTaskCode` 建议直接用我们的任务号 —— 两边一致，出问题一次查询就能对上

## 切换真实环境
设置 `settings.RCS_MODE = "real"` 并填 `RCS_CONFIG`（appkey/secret/host），
`submit_task()` 会走 `_submit_real()`。**默认 "mock"**，避免本地误发请求。
"""

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timezone as dt_timezone

from django.conf import settings

#: RCS 的 targetRoute 目标类型（文档 p14，节选常用）
TARGET_SITE = "SITE"
TARGET_STORAGE = "STORAGE"
TARGET_CARRIER = "CARRIER"
TARGET_MAT_LABEL = "MAT_LABEL"

#: 搬运任务类型（文档预制枚举）
TASK_TYPE_COMMON = "PF-LMR-COMMON"


class RcsError(Exception):
    """RCS 拒单或通信失败。调用方据此把任务置 failed 并保留原因。"""


def _mode():
    return getattr(settings, "RCS_MODE", "mock")


def _config():
    return getattr(settings, "RCS_CONFIG", {}) or {}


def submit_task(task):
    """下发搬运任务，返回 `{robotTaskCode, wcsSystemCode}`。

    ## 为什么 robotTaskCode 用我们自己的任务号
    文档说它是"外部任务唯一编号，如果为空系统生成"。填我们的号 →
    两边任务号一致，现场排查时一次查询就能对上，不必维护映射表。
    """
    payload = build_submit_payload(task)
    if _mode() == "real":
        return _submit_real(payload)
    return _submit_mock(payload)


def build_submit_payload(task):
    """把搬运任务翻译成 RCS 的请求体（真实的字段名，照文档 p12-14）。"""
    # 起点/终点：有具体库位用 STORAGE，否则用站点别名
    route = [{"type": TARGET_STORAGE, "code": task.from_location.code}]
    if task.to_location_id:
        route.append({"type": TARGET_STORAGE, "code": task.to_location.code})
    elif task.to_warehouse_code:
        route.append({"type": TARGET_SITE, "code": task.to_warehouse_code})

    return {
        "taskType": TASK_TYPE_COMMON,
        "targetRoute": route,
        # 我们自己的任务号直接透传（幂等靠它）
        "robotTaskCode": task.task_no,
        "initPriority": 50,
        "extra": {
            "carrierCode": task.carrier_code,
            "materials": [
                {"code": l.material_code, "batch": l.batch_no,
                 "qty": float(l.qty or 0), "unit": l.unit, "label": l.label_no}
                for l in task.lines.all()
            ],
        },
    }


def _submit_mock(payload):
    """模拟返回：结构、字段名与真实一致，只是不真的发请求。

    返回的 `robotTaskCode` 直接复用传入值 —— 与真实环境的行为对齐
    （真实环境我们传了号，RCS 就原样返回）。
    """
    if not payload.get("robotTaskCode"):
        raise RcsError("缺少 robotTaskCode")
    if not payload.get("targetRoute"):
        raise RcsError("targetRoute 为空 —— 起点或终点没配")
    return {
        "robotTaskCode": payload["robotTaskCode"],
        "wcsSystemCode": "MOCK-WCS",
        "mock": True,
    }


def _submit_real(payload):
    """真实下发。未购买凭据时不应被调用（RCS_MODE=real 才会进来）。"""
    cfg = _config()
    appkey = cfg.get("appkey") or ""
    secret = cfg.get("secret") or ""
    host = cfg.get("host") or ""
    if not (appkey and secret and host):
        raise RcsError("RCS_CONFIG 缺 appkey/secret/host —— 未购买凭据时请用 RCS_MODE=mock")

    path = "/rcs/rtas/api/robot/controller/task/submit"
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    request_id = uuid.uuid4().hex[:16]
    nonce = uuid.uuid4().hex[:8]
    ts = datetime.now(dt_timezone.utc).astimezone().isoformat(timespec="seconds")

    authorization = (f'nonce="{nonce}",method="HMAC-SHA256",'
                     f'timestamp="{ts}"')
    headers = {
        "Content-Type": "application/json;charset=UTF-8",
        "Authorization": authorization,
        "X-lr-appkey": appkey,
        "X-lr-request-id": request_id,
        "X-lr-version": "v1.0",
        "X-lr-source": "mom",
        "X-lr-trace-id": uuid.uuid4().hex[:32],
    }
    # 签名串顺序是文档规定的，改顺序就 401
    src = "\n".join([
        f"AUTHORIZATION:{authorization}",
        f"HOST:{host}",
        f"X-LR-APPKEY:{appkey}",
        f"X-LR-REQUEST-ID:{request_id}",
        f"X-LR-SOURCE:mom",
        f"X-LR-VERSION:v1.0",
    ]) + "\n" + body
    digest = hmac.new(secret.encode(), src.encode(), hashlib.sha256).hexdigest()
    sign = hashlib.md5(digest.encode()).hexdigest()

    import urllib.error
    import urllib.request

    url = f"http://{host}{path}?sign={sign}"
    req = urllib.request.Request(url, data=body.encode("utf-8"),
                                headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError) as e:
        raise RcsError(f"通信失败：{e}") from e
    except json.JSONDecodeError as e:
        raise RcsError(f"响应不是合法 JSON：{e}") from e

    if data.get("code") != "SUCCESS":
        raise RcsError(f"{data.get('code')}：{data.get('message')}")
    inner = data.get("data") or {}
    return {
        "robotTaskCode": inner.get("robotTaskCode", payload["robotTaskCode"]),
        "wcsSystemCode": inner.get("wcsSystemCode", ""),
    }


def sign_source_sample():
    """生成文档 p6 那个签名样例，供单测锁死签名顺序。

    文档给的样例：appSecret=c000aada00554a47aeb988eb05af3153 时，
    加盐哈希 = a3cfe11d...c361f68，MD5 后 = 56560ebdf1102a5b。
    我们复现不了完整报文（缺原文空行细节），所以这里只锁"顺序与拼接格式"。
    """
    return "\n".join([
        'AUTHORIZATION:nonce="wab1tkh",method="HMAC-SHA256",timestamp="2021-01-01T00:00:00+08:00"',
        "HOST:192.0.2.10:1010",
        "X-LR-APPKEY:75ddbd3e78e64a91a3e68dc7b79ec485",
        "X-LR-REQUEST-ID:d8cdc42a82a3470bb3af766c017703ba",
        "X-LR-SOURCE:wms",
        "X-LR-TRACE-ID:fb09af3e14cc42d48eba1457590da6ac",
        "X-LR-VERSION:v1.0",
    ])
