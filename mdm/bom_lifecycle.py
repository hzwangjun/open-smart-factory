"""One production BOM selector for issue notes and backflush.

这是投料单与报工倒扣**共用的唯一选版入口**。选版优先级：

1. **工单已冻结的 BOM** —— 最高优先，任何规则都不再改它；
2. **选版规则命中**（按客户/克重/工厂等维度，2026-11-20 P2-1）—— 仅未冻结时；
3. **默认 BOM**；
4. **唯一已审核 BOM**；多套未设默认则拒绝猜测。

**有效期过滤（2026-11-24 P0 / G5）**：3/4 两档先按 `as_of` 日期过滤掉不在有效期内的版本。
`effective_from/to` 为空表示不限 —— 存量数据的选版结果完全不变。

规则层是"从已有多版本里选一张"，不生成订单专属 BOM、不复制 BOM 行。
无规则命中时行为与改造前一致（回落 3/4 档）。
"""
from django.db import transaction
from django.db.models import Q
from .models import Bom, BomHeader, BomStatus, BomUsage


def _effective_as_of(as_of):
    """"在这一天有效"的查询条件。空区间 = 不限（存量数据全走这一支）。"""
    if as_of is None:
        return Q()
    return ((Q(effective_from__isnull=True) | Q(effective_from__lte=as_of))
            & (Q(effective_to__isnull=True) | Q(effective_to__gte=as_of)))


def _freeze(work_order, header):
    """把选中的 header 冻结到工单（带 SQLite 兼容的串行化 UPDATE）。"""
    from django.utils import timezone
    if not BomHeader.objects.filter(pk=header.pk, status=BomStatus.AUDITED).update(updated_at=timezone.now()):
        raise ValueError('BOM 状态已变更，请重试')
    type(work_order).objects.filter(pk=work_order.pk, bom_header__isnull=True).update(bom_header=header)
    work_order.refresh_from_db(fields=['bom_header'])
    return work_order.bom_header


def _as_of_from(work_order):
    """默认按**工单计划开始日**判断有效期；没有计划日就看今天。

    为什么不用"今天"一刀切：一张 12 月才开工的工单，今天（11 月）取 BOM 时
    应按 12 月的有效期选；用今天的日期会选到 11 月截止的旧版，到开工时就错了。
    """
    from django.utils import timezone

    plan_start = getattr(work_order, "plan_start", None) if work_order else None
    if plan_start:
        return plan_start.date() if hasattr(plan_start, "date") else plan_start
    return timezone.localdate()


def production_header(product, work_order=None, as_of=None):
    with transaction.atomic():
        # 1) 冻结优先：工单一旦冻住版本，后续谁改默认/加规则都不影响它。
        if work_order:
            work_order.refresh_from_db(fields=['bom_header'])
            if work_order.bom_header_id:
                header = work_order.bom_header
                if header.product_id != product.pk or header.status != BomStatus.AUDITED:
                    raise ValueError('工单的冻结 BOM 与产品或审核状态不一致，请联系管理员核查')
                return header

        when = as_of or _as_of_from(work_order)

        # 未冻结时，默认 BOM 若存在但没审核，先拦（保持既有语义）。
        # 只看**生产用途**的默认：别人把成本 BOM 设成默认不该影响投料。
        configured = BomHeader.objects.filter(
            product=product, is_default=True, usage=BomUsage.PRODUCTION).first()
        if configured and configured.status != BomStatus.AUDITED:
            raise ValueError(f'{product.code} 的默认 BOM 还没审核，请先审核')

        # 2) 选版规则（P2-1）：仅在有工单时匹配（规则需要客户/克重等上下文）。
        if work_order is not None:
            from .bom_selection import build_context, resolve_bom_header
            rule_header = resolve_bom_header(
                product, build_context(work_order=work_order, product=product))
            if rule_header is not None:
                return _freeze(work_order, rule_header)

        # 3) 默认 BOM；4) 唯一已审核 BOM —— 都先按**用途=生产**与有效期过滤
        #    （2026-11-24：用途 P1/G5b、有效期 P0/G5）。
        # 为什么用途必须过滤：成本/工程 BOM 与生产 BOM 往往行数相近但不该投料，
        # 混进来会让"改了个成本口径"悄悄影响车间扣料。
        headers = (BomHeader.objects
                   .filter(product=product, status=BomStatus.AUDITED,
                           usage=BomUsage.PRODUCTION)
                   .filter(_effective_as_of(when)))
        header = headers.filter(is_default=True).first()
        if header is None:
            choices = list(headers[:2])
            if len(choices) != 1:
                # 多套命中却没有唯一答案 → 报错不猜。区间重叠（如两版都没填生效止）
                # 也会落到这里，提示必须点明"按哪个日期"，否则人以为是数据丢了。
                raise ValueError(
                    f'{product.code} 在 {when} 没有唯一的已审核 BOM'
                    f'（命中 {len(choices)} 套），请审核并设为默认，或补全有效期区间')
            header = choices[0]

        if work_order:
            return _freeze(work_order, header)
        return header
