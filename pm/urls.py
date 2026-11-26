"""PM 路由。

为什么不用 ``DefaultRouter``：本模块的写入几乎全是"业务动作"
（transition / reschedule / sync-milestones），用 ModelViewSet 开放
POST/PATCH 就等于允许绕过状态机。逐条 ``path`` 写死，
新增接口时必须显式决定"它属于哪个动作"，不会顺手多开一个洞。

⚠ 注意顺序：``items/<int:pk>/...`` 这类带可变段的路径之间没有前缀冲突
（``<int:pk>`` 只匹配数字），所以顺序不敏感；但**项目下的子路径**
（``projects/<int:pk>/items/``）必须写在 ``projects/<int:pk>/`` **之前**，
否则 ``projects/1/items/`` 会被 ``projects/<pk>/`` 当成 pk="1/items" 匹配失败
（实际表现是 404，而路由表看起来"写过了"）。
"""

from django.urls import path

from pm import views

urlpatterns = [
    # ---------- 项目 ----------
    path("projects/", views.ProjectListCreateView.as_view(),
         name="pm-project-list"),
    path("projects/<int:pk>/items/", views.ProjectItemsView.as_view(),
         name="pm-project-items"),
    path("projects/<int:pk>/sync-milestones/", views.SyncMilestonesView.as_view(),
         name="pm-project-sync-milestones"),
    path("projects/<int:pk>/", views.ProjectDetailView.as_view(),
         name="pm-project-detail"),

    # ---------- 工作项 ----------
    path("items/", views.ItemCreateView.as_view(), name="pm-item-create"),
    path("items/<int:pk>/transition/", views.ItemTransitionView.as_view(),
         name="pm-item-transition"),
    path("items/<int:pk>/reschedule/", views.ItemRescheduleView.as_view(),
         name="pm-item-reschedule"),
    # ⚠ 协作层的子路径（items/<int:pk>/comments/ 等）必须写在
    #   items/<int:pk>/ **之前** —— 否则 "items/1/comments/" 会被
    #   "items/<int:pk>/" 抢走（表现是 404，而路由表看起来"写过了"）。
    #   与本文件头说的"项目下的子路径"是同一个道理。
    path("items/<int:pk>/comments/", views.ItemCommentsView.as_view(),
         name="pm-item-comments"),
    path("items/<int:pk>/raci/", views.ItemRaciView.as_view(),
         name="pm-item-raci"),
    path("items/<int:pk>/dependencies/", views.ItemDependenciesView.as_view(),
         name="pm-item-dependencies"),
    path("items/<int:pk>/", views.ItemDetailView.as_view(),
         name="pm-item-detail"),

    # ---------- 协作层：独立资源（评论 / 依赖 / 标签）----------
    path("comments/<int:pk>/", views.CommentDetailView.as_view(),
         name="pm-comment-detail"),
    path("dependencies/<int:pk>/", views.DependencyDetailView.as_view(),
         name="pm-dependency-detail"),
    path("labels/", views.LabelListCreateView.as_view(), name="pm-label-list"),
    path("labels/<int:pk>/", views.LabelDetailView.as_view(),
         name="pm-label-detail"),

    # ---------- 跨项目的两个视图 ----------
    path("my/", views.MyItemsView.as_view(), name="pm-my"),
    path("gantt/", views.GanttView.as_view(), name="pm-gantt"),
    path("work-orders/", views.WorkOrderPickerView.as_view(),
         name="pm-work-orders"),
]
