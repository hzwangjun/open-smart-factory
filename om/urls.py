from django.urls import path
from rest_framework.routers import DefaultRouter

from . import views
from . import crm_api
from . import purchase_api
from . import material_api

router = DefaultRouter()
router.register(r"orders", views.SalesOrderViewSet, basename="order")
router.register(r"customers", views.CustomerViewSet, basename="customer")
router.register(r"suppliers", views.SupplierViewSet, basename="supplier")

urlpatterns = [
    path('purchase/material-plans/', material_api.plan_list),
    path('purchase/material-plans/<int:pk>/<str:action>/', material_api.plan_action),
    path('purchase/options/',purchase_api.options),
    path('purchase/overview/',purchase_api.overview),
    path('purchase/demands/',purchase_api.demand_list),
    path('purchase/demands/<int:pk>/<str:action>/',purchase_api.demand_action),
    path('purchase/orders/',purchase_api.order_list),
    path('purchase/orders/<int:pk>/receive/',purchase_api.receive),
    path('purchase/orders/<int:pk>/<str:action>/',purchase_api.order_action),

    path('crm/options/',crm_api.options),
    path('crm/overview/',crm_api.overview),
    path('crm/customers/<int:pk>/',crm_api.customer_detail),
    path('crm/quotes/',crm_api.quotes),
    path('crm/quotes/<int:pk>/<str:action>/',crm_api.quote_action),
    path('crm/opportunities/<int:pk>/transition/',crm_api.transition),
    path('crm/<str:resource>/<int:pk>/complete/',crm_api.complete),
    path('crm/<str:resource>/<int:pk>/sync/',crm_api.sync_to_erp),
    path('crm/<str:resource>/<int:pk>/',crm_api.records),
    path('crm/<str:resource>/',crm_api.records),
    *router.urls,
    path("orders-stats", views.order_stats, name="om-stats"),
    # 建单下拉选项（客户 / 供应商）。单独一个接口，**不走分页**：
    # 下拉框要的是"全部可选值"，分页只给 20 条会让后半截客户根本选不到。
    # 这类主数据通常几十到几百条，一次全给比翻页简单得多。
    # 真正会到几万条的是产品（V1.3 导入后）——那一个必须改成远程搜索，
    # 不能照抄这里的做法。
    path("choices", views.om_choices, name="om-choices"),
]
