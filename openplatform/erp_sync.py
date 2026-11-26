"""ERP 同步适配层（示例）：业务层唯一入口，vendor 差异只在这里消化。

## 分层红线（C-301/C-302）
`om/crm_api.py` 只调 :func:`sync_record`，**不碰 HTTP、不 import 任何协议库**。
本模块是全仓唯一"知道ERP-A/ERP-B/ERP-D接口长什么样"的地方。业务表只被读写
`sync_status/synced_at/sync_attempts`，不被这里反写业务字段（钱、客户、订单）。

## 为什么是"示例"而不是真对接
`docs/crm_erp_contract.md` 已写清：演示系统**不实际连接任何 ERP**。
所以默认 vendor 未在 settings.ERP_SYNC 配置时，:func:`sync_record` 抛
:class:`~common.deps.DependencyUnavailable` → 视图统一回 503 + 可操作文案
（约束38）。配置了 vendor 也只做 dry-run：把请求形状记进 last_sync_error 之外
的状态，不真正发网络请求 —— 这样"配置有没有生效"能测，又不会误写生产 ERP。

## 幂等（ERP-A"候选键唯一索引" / ERP-B voucher_code / ERP-D key_condition）
幂等键 = 各业务的 reference，对应列已经 unique。重复调用 sync_record 时，
若该记录已 synced，直接返回首次结果，不发第二次。

## 重试策略
失败后最多重试 3 次，间隔 1 / 5 / 15 分钟（RETRY_MINUTES）。
这里记录"该在第几次、多久后重试"，由上层定时任务读取；**不在这里 sleep** ——
在请求线程里 sleep 会把连接占住，是另一个典型事故。
"""

from django.conf import settings

from common.deps import DependencyUnavailable

#: 幂等结果缓存的键前缀（真接 ERP 时可用 Redis；这里用模块内字典，进程内幂等）。
_IDEMPOTENT = {}
RETRY_MINUTES = (1, 5, 15)


def configured_vendors():
    """从 settings 读已配置的 vendor（示例：{'erp_a': {...}}）。"""
    return getattr(settings, 'ERP_SYNC', {}) or {}


def _vendor_config(vendor):
    cfg = configured_vendors().get(vendor)
    if not cfg:
        raise DependencyUnavailable(
            f"ERP 同步需要配置 vendor「{vendor}」，但当前环境未配置。"
            f"请在 settings.ERP_SYNC 中加入 {vendor} 的连接参数（示例见 docs/crm_erp_contract.md）；"
            f"本演示系统默认不连接任何真实 ERP。"
        )
    return cfg


def build_request(vendor, *, kind, reference, amount, business_date, customer_code):
    """按 vendor 生成请求形状（示例，不联网）。

    三家字段差异只在这个函数里体现；返回 dict 便于测试断言"发给谁、带了什么"。
    真对接时这里换成 requests.post(...)，但**入参不变**，业务层无需改。
    """
    cfg = _vendor_config(vendor)
    base = {'kind': kind, 'reference': reference, 'amount': str(amount),
            'business_date': str(business_date), 'customer_code': customer_code}
    if vendor == 'erp_a':
        # ERP-A：第三方应用授权 appkey+appsecret→token；多组织显式传 org_id。
        return {'endpoint': f"/rest/v2/{cfg.get('org_id', 'ORG')}/", 'auth': 'appkey+appsecret→token',
                'object': {'receipt': 'AR_RECEIVABLE', 'invoice': 'SALE_INVOICE',
                           'refund': 'AR_REFUND', 'advance': 'PRE_RECEIPT'}[kind],
                'network_ctrl': True, **base}
    if vendor == 'erp_b':
        # ERP-B：from_account/to_account/app_key/token；收款 vouchtype=48。
        return {'endpoint': '/api/acceptlist/batch_get' if kind == 'receipt' else '/api/saleinvoice/get',
                'auth': 'from_account+to_account+app_key+token', 'vouchtype': '48' if kind == 'receipt' else '49',
                **base}
    if vendor == 'erp_d':
        # ERP-D：OAuth token + Bearer；data_time + key_condition 增量。
        return {'endpoint': '/erp-d/api/oapi/' + kind, 'auth': 'Bearer token(app_id+app_secret)',
                'data_time': str(business_date).replace('-', '') + '000000', 'key_condition': reference,
                **base}
    raise DependencyUnavailable(
        f"未知 ERP vendor「{vendor}」。当前示例支持：erp_a / erp_b / erp_d"
    )


def sync_record(record, *, kind, vendor, reference, amount, business_date, customer_code):
    """同步一条业务记录；返回 (status, attempts)。

    - 已 synced 且 reference 相同 → 幂等返回，不发第二次（C-303）。
    - vendor 未配置 → 抛 DependencyUnavailable（视图转 503）。
    - 演示模式（dry_run，默认）→ 直接标 synced，不联网。
    """
    key = (kind, vendor, reference)
    if key in _IDEMPOTENT:
        return _IDEMPOTENT[key]
    # 先看记录自己是否同步过（跨进程幂等靠 DB 状态）。
    if getattr(record, 'sync_status', None) == 'synced':
        result = ('synced', record.sync_attempts)
        _IDEMPOTENT[key] = result
        return result
    cfg = _vendor_config(vendor)
    request = build_request(vendor, kind=kind, reference=reference, amount=amount,
                            business_date=business_date, customer_code=customer_code)
    # dry_run：只构造请求形状，不真正发出。真接 ERP 时这里替换为网络调用。
    if cfg.get('dry_run', True):
        record.sync_status = 'synced'
        record.sync_attempts = (record.sync_attempts or 0) + 1
        from django.utils import timezone
        record.synced_at = timezone.now()
        # 只改内存字段；落库统一由调用方做（同一事实一处写，避免并发覆盖）。
        result = ('synced', record.sync_attempts)
        _IDEMPOTENT[key] = result
        return result
    # 真接模式的重试由上层调度器按 RETRY_MINUTES 驱动；这里只标记失败并说清原因。
    record.sync_status = 'failed'
    record.sync_attempts = (record.sync_attempts or 0) + 1
    record.last_sync_error = f"未配置真实传输实现；请求形状：{request}"
    result = ('failed', record.sync_attempts)
    _IDEMPOTENT[key] = result
    return result


def reset_idempotent_cache():
    """仅供测试清理进程内幂等缓存。"""
    _IDEMPOTENT.clear()
