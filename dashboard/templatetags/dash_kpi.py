"""后台首页 KPI 的注入标签（2026-10-23 换皮肤时新增）

## 为什么需要它

换皮肤前，`/admin/` 首页的 KPI 是这样来的：

    UNFOLD = {"DASHBOARD_CALLBACK": "dashboard.admin.dashboard_callback"}

`django-unfold` 会在渲染 admin 首页时调用这个函数，把返回的 dict 合并进模板 context，
模板里直接写 `{{ kpi_total_products }}` 就能用。

换成 django-daisy 之后这条路断了：daisy 没有 "dashboard callback" 这个概念，
`UNFOLD` 配置整块也删了。**如果不管，首页会静默全部变成 0/空** ——
注意是"静默"：模板里 `{{ kpi_x|default:0 }}` 会把缺失的变量渲染成 0，
页面看起来完全正常，只是每个数字都是 0。这种错最难发现。

## 为什么用模板标签，而不是自定义 AdminSite

Django 的常规做法是写 `class MyAdminSite(AdminSite)` 覆盖 `index()`。
本项目**不能这么做**，原因是 import 顺序：

1. `django_daisy/apps.py` 在**模块顶层**就 `import_string(自定义 AdminSite)`；
2. 这个 import 会连带 import `dashboard.admin`，而它里面有 40 个 `@admin.register(...)`；
3. 那时 admin.site 还是 Django 默认的那个，register 全注册到默认 site；
4. 随后 `ready()` 再把 `admin.site` 整个换掉 —— **之前注册的 40 个 ModelAdmin 全部丢失**。

表现是"后台一个模型都没有"，而且不报错。

模板标签没有这个问题：它在**渲染时**才执行，那时一切早就绪了。
代价是首页多一次查询（每次打开首页算一遍 KPI），与原来 dashboard_callback 的开销相同。

## 用法

    {% load dash_kpi %}
    {% dash_kpi %}          ← 执行后 context 里就有 kpi_* 了
    {{ kpi_total_products }}

为什么用 `takes_context=True` + `context.update()` 而不是返回值：
这样模板里原有那一堆 `{{ kpi_xxx }}` **一个字都不用改**，
换皮肤这件事就不会顺手改坏 30 个指标名。
"""
from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def dash_kpi(context):
    """把后台首页的 KPI 合并进渲染 context。返回空串（它只负责副作用）。"""
    request = context.get("request")
    if request is None:
        # 没有 request 就取不到"当前用户可见车间"，算出来的数是全厂的 ——
        # 那会让车间主任在后台看到别人的数据。宁可不显示，也不显示错的。
        return ""

    # 延迟 import：避免模板标签模块与 admin.py 在启动期互相 import。
    from dashboard.admin import dashboard_callback

    context.update(dashboard_callback(request, {}))
    return ""
