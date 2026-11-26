"""仓储基类：所有业务查询的唯一收口。

为什么需要它
------------
多车间（未来多租户）场景下，如果每个 ViewSet 都写
``Model.objects.filter(...)``，一定会漏掉车间过滤 → 数据越权。
所以规定：**queryset 只能从 Repository 产生**。

与 common/scope.py 的关系
-----------------------
**已统一**（2026-07-17，缺陷 QA-06 闭环）：本类的 qs() 直接委托
``scoped(model, workshop_field, shared=self.shared)``，不再自己手写过滤。

过去这里是 ``workshop__in=shops``（不含规则 R0），与 scoped() 分叉成两套口径：
同一个 ``workshop=''`` 的产品，在 ProductRepo 里车间用户看不到、
在别的走 scoped() 的地方却看得到 —— 这种"同一份数据两种口径"最难排查。
现在口径只在 common/scope.py 一处定义。

R0 规则（``workshop=''`` 对所有车间可见）**只对 shared=True 的共享资源类生效**，
本类默认 shared=False，语义见 scoped() 的 docstring。
"""

from django.core.exceptions import PermissionDenied


class Repository:
    """仓储基类：自动叠加"当前用户可见车间"过滤"""

    # 子类指定模型与车间字段名
    model = None
    workshop_field = "workshop"      # 模型上表示车间的字段名
    # 是否"全厂共用的实物"（仓库/库位/库存/流水=True；产品/机台等档案=False）
    shared = True          # 默认与 scoped() 一致（统一 R0 口径）

    def __init__(self, user=None):
        self.user = user

    # ---------- 基础 queryset ----------
    def qs(self):
        """车间过滤的唯一实现委托给 common.scope.scoped()。

        2026-07-17 起统一：过去这里手写 ``workshop__in=shops``（不含规则 R0），
        与 scoped() 分叉成两套口径（缺陷 QA-06）。现在改成**委托**，
        分叉消失 —— 口径只在一处定义，改一次全局生效。

        本类的语义是"归属类主数据"（目前只有 ``mdm.ProductRepo`` 与
        ``MachineRepo``），所以 ``shared=False``：
        ``workshop=''`` 表示主数据还没归属到任何车间，对车间用户不可见。
        仓库/库位/库存/流水那类共享实物不走本类，它们直接调
        ``scoped(Model, path, shared=True)``。
        """
        if self.model is None:
            raise NotImplementedError("子类必须设置 model")
        from common.scope import scoped
        return scoped(self.model, self.workshop_field, shared=self.shared)

    def visible(self):
        """别名，语义更清晰"""
        return self.qs()

    # ---------- 单条 ----------
    def get(self, pk):
        obj = self.qs().filter(pk=pk).first()
        if obj is None:
            raise self.model.DoesNotExist(f"{self.model.__name__} {pk}")
        return obj

    def get_or_404(self, pk):
        from django.http import Http404
        try:
            return self.get(pk)
        except self.model.DoesNotExist:
            raise Http404

    def by_code(self, code):
        return self.qs().filter(code=code).first()

    # ---------- 列表 ----------
    def list(self, keyword="", fields=(), ordering=None):
        """通用列表查询：keyword 在 fields 里做 icontains"""
        qs = self.qs()
        if keyword and fields:
            from django.db.models import Q
            q = Q()
            for f in fields:
                q |= Q(**{f"{f}__icontains": keyword})
            qs = qs.filter(q)
        if ordering:
            qs = qs.order_by(*ordering)
        return qs

    # ---------- 写操作 ----------
    def create(self, user=None, **fields):
        obj = self.model(**fields)
        if hasattr(obj, "created_by_id"):
            obj.created_by = user
        obj.save()
        return obj

    def update(self, pk, user=None, **fields):
        obj = self.get(pk)
        for k, v in fields.items():
            setattr(obj, k, v)
        if hasattr(obj, "updated_by_id"):
            obj.updated_by = user
        obj.save()
        return obj

    def delete(self, pk):
        obj = self.get(pk)
        obj.delete()

    # ---------- 聚合 ----------
    def count(self):
        return self.qs().count()

    def exists(self, **kw):
        return self.qs().filter(**kw).exists()


class ReadOnlyRepository(Repository):
    """只读仓储：禁止写操作（用于报表/看板）"""

    def create(self, *a, **k):
        raise PermissionDenied("该数据为只读")

    def update(self, *a, **k):
        raise PermissionDenied("该数据为只读")

    def delete(self, *a, **k):
        raise PermissionDenied("该数据为只读")
