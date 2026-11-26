import hashlib
import json
import math
import re
from django.db import IntegrityError, transaction
from django.views.decorators.cache import never_cache
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, render, redirect
from django.contrib.auth.decorators import login_required
# 权限拦截抛哪个 `PermissionDenied`：用 **Django 的**，不是 `rest_framework.exceptions`
# 里那个同名类。两者现在都能给出干净的 `detail`（`common/api.py` 已在 b015170 修好
# "单键 detail 被拼成 `detail: xxx`"，机器 key 不再漏到人眼前），这里仍选 Django 的，
# 是因为它在信封里走专门分支、直接 `str(exc)`，不经过任何拼装逻辑 —— 少一层依赖，
# 也就少一处"哪天信封改了、403 文案又带上调试痕迹"的可能。
# ⚠ 别在本文件改回 DRF 那个：`common/api.py` 是**全站共用**的，它的行为会被别人改；
# 这条 403 的文案要能直接贴给现场，不能押在别人的格式化分支上。
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from common.api import DenyReadonlyRoleWrites
from common.scope import scoped, visible_workshops
from . import storage
from .conversion import capabilities
from .import_service import upload_model, publish_version, upload_limit_bytes
from .models import (TwinModelAsset, TwinAssetVersion, TwinAssetNode, TwinLightweightJob,
                     TwinScreenPublish, TwinScreenScene)

PERMS = [IsAuthenticated, DenyReadonlyRoleWrites]

#: 写操作被拒时的固定文案。两个入口（发布 / 选场景）必须一字不差 ——
#: 前端会把 `detail` 原文弹给用户，两句话写法不同就是"同一个问题两个答案"。
PUBLISH_DENIED = '发布到大屏需要「发布场景」权限，请联系系统管理员开通'


def _can_publish(user):
    """能不能改大屏 —— 判据只有这一份，发布与选场景共用。

    为什么是**权限点**而不是 `is_staff` 或硬判 `is_superuser`（team-lead 2026-10-31 裁决）：
      · 病象是"门太松"，病根是**根本没有这道门**：`IsAdminUser` 判的是
        "能不能进后台"，而这里缺的判据是"**能不能对外发布交付物**" —— 两件事不是一回事
        （销售、访客、计划员都能进后台）。实测 8 个演示账号里 7 个是 staff，
        于是谁都能把大屏上在放的场景换掉：`zhuguan` 点一次就 201，
        把 warehouse 指针从 4 改成 78，而且不留任何流水。
      · 硬判 `is_superuser` 则没法把发布权交给"仓管主管"这类具体岗位，
        每次调整都要改代码发版。
    权限点挂在本模块的 `TwinScreenPublish.Meta.permissions`（codename `publish_screen`），
    由 `post_migrate` 自动建行，后台勾一下即可授权。

    ⚠ 两个入口都必须调它：`screen_publish`（发版并写流水）与 `screen_scene` 的
      POST/DELETE（**同样改 `TwinScreenScene` 指针，但不写流水**）。
      只收口发布 = 换个入口就能绕过流水改大屏，且事后查不到是谁改的。
    """
    return bool(user and user.is_authenticated
                and (user.is_superuser or user.has_perm('twin.publish_screen')))


def assets_in_scope():
    qs = scoped(TwinModelAsset, 'space_zone__workshop')
    shops = visible_workshops()
    if shops is not None and list(shops):
        qs = qs | TwinModelAsset.objects.filter(space_zone__isnull=True)
    from common.models import current_user
    user = current_user.get()
    if not user or not user.is_staff:
        qs = qs.filter(Q(is_staging=False) | Q(created_by=user)) if user else qs.filter(is_staging=False)
    return qs


def version_row(v,include_scene=False):
    from .models import TwinComponentBinding
    from .component_sources import visible_detail_ids
    bindings=list(TwinComponentBinding.objects.filter(component__asset_version=v))
    detail_ids=visible_detail_ids(bindings)
    navigation={b.component_id:{'navigation':b.navigation,'detail_version_id':b.detail_version_id if b.detail_version_id in detail_ids else None} for b in bindings}
    job = v.jobs.filter(status='succeeded').order_by('-id').first()
    from .placement_views import published_layout
    from .gis import public_document,image_row
    document=job.params.get('editor_document') if job else None
    return {**published_layout(v),'id': v.id, 'version_no': v.version_no, 'status': v.status,
            'status_label': '待导入' if job and not v.import_confirmed else v.get_status_display(), 'triangle_count': v.triangle_count,
            'import_confirmed':v.import_confirmed, 'asset_id':v.asset_id, 'is_staging':v.asset.is_staging,
            'source_url': f'/api/v1/twin/versions/{v.id}/source/',
            'render_url': f'/api/v1/twin/versions/{v.id}/render/' if job else '',
            'asset_name': v.asset.name,
            'asrs_snapshots': job.params.get('asrs_snapshots', {}) if job else {},
            'scene_document':public_document(document) if document and include_scene else None,
            'scene_document_url':f'/api/v1/twin/versions/{v.id}/editor-snapshot/',
            'map_images':[image_row(i) for i in v.map_images.all()] if document and include_scene and document.get('gis') else [],
            'components': [{**c,**navigation.get(c['id'],{'navigation':{},'detail_version_id':None})} for c in v.components.values('id', 'parent_id', 'comp_id', 'name', 'path', 'node_index', 'mesh_index', 'is_bindable', 'semantic_type_id')],
            'job': None if not v.jobs.exists() else job_row(v.jobs.order_by('-id').first())}


#: 排队超过这么久还没被认领，就认为**转换服务没在跑**（2026-10-27 加）。
# 为什么需要这条：worker 是独立进程（`manage.py twin_worker`），没启动时
# 任务会永远停在"排队中"，界面上只是转圈 —— 用户根本想不到是"少启动一个进程"。
# 实测就踩过：一个任务从 18:03 排到 18:30，界面上看起来像"模型太大卡住了"。
QUEUE_STALE_SECONDS = 120


def job_row(job):
    stale = False
    if job.status == 'queued' and job.queued_at:
        stale = (timezone.now() - job.queued_at).total_seconds() > QUEUE_STALE_SECONDS
    return {'id': job.id, 'status': job.status, 'attempt_count': job.attempt_count,
            'model_scope': job.params.get('model_scope', 'device'),
            'error_code': job.error_code, 'error_message': job.error_message,
            'in_triangles': job.in_triangles, 'out_triangles': job.out_triangles,
            'report': job.params.get('report', {}), 'updated_at': job.updated_at.isoformat(),
            # 排队太久 = 没人消费。界面必须把它说出来，不能让用户干等。
            'stale': stale,
            'stale_hint': ('转换服务未运行：请在服务器执行 '
                           '`python manage.py twin_worker`（保持窗口不关）' if stale else ''),
            'timeout_sec': job.timeout_sec}


@login_required
def workspace(request):
    return redirect('/app/#twin_assets')


#: 内置组件库的资产编码前缀。这些是"素材"，不是"整屏场景"，不进发布清单。
#: 抽成常量是因为它现在有两个读者：`screen_options` 的过滤，和
#: `readiness_views` 的 `is_kit` blocker。两处各写一遍字面量，改的时候必漏一处，
#: 而漏了**不报错** —— 只表现为"诊断说能发、下拉里没有"。
KIT_CODE_PREFIX = 'LIB-KENNEY-'

#: `publishable_versions(current=...)` 的哨兵：区分"没传"和"传了 None"。
#: 见该函数 docstring —— 两者语义不同（自己去查 / 已知没有指针）。
_LOOKUP_POINTER = object()


def screen_pointer_version_id(target='warehouse', assets=None):
    """该屏当前指针上的版本 id（没有指针 / 版本不在可见范围 → None）。"""
    scope = assets_in_scope() if assets is None else assets
    return (TwinScreenScene.objects.filter(target=target, version__asset__in=scope)
            .values_list('version_id', flat=True).first())


def publishable_versions(target='warehouse', assets=None, current=_LOOKUP_POINTER):
    """「发布到大屏」下拉里的版本 —— **判据只有这一份**。

    谁在读它：
        · `screen_options`（下拉本身）
        · `readiness_views.publish_readiness`（"这一版能不能发、差哪一步"诊断）

    为什么必须只有一个函数（这不是整洁问题，是正确性问题）：
        这段条件有 **7 项**（已发布 / 已确认导入 / 转换成功 / 资产启用 /
        非暂存 / 非内置库 / 场景文档或当前指针），漏任何一项的后果不是报错，
        而是"诊断说可以发、下拉里却没有"——用户会照着诊断去点发布，
        然后回到下拉发现还是空的，而且**两个接口都不会报错**。
        所以第二个读者不许复制这段 filter，只能调这个函数。

    ⚠ 改这里之前先看 `readiness_views` 文件头的三条硬判据，尤其是
      "blockers 为空 ⟺ 出现在这里"；`twin/tests_readiness.py` 有一条
      交叉一致性测试会把两个接口的 version_id 集合逐条对拍，改漂了它先红。

    :param target: `warehouse` / `twin`；调用方保证在白名单内（路由或视图校验）
    :param assets: 可见资产 queryset（复用调用方已经建好的那一份，避免重复求值）
    :param current: 已算好的「该屏当前指针版本 id」。**不传**＝本函数自己查一次；
                    **显式传 `None`** ＝ 调用方已确认"确实没有指针"，不再查库。
                    为什么要这个参数：`screen_options` / `publish_readiness`
                    本来就要把 `current_version_id` 下发给前端，让它们各自再查一次
                    会多一条 SQL，而且两条 SQL 之间指针可能被人改掉 —— 那一版会
                    按"在放的不许消失"的规则被放行，可下发给前端的却是旧指针。
                    一个请求里只认一个快照。
    """
    scope = assets_in_scope() if assets is None else assets
    if current is _LOOKUP_POINTER:
        current = screen_pointer_version_id(target, scope)
    return (TwinAssetVersion.objects.filter(
        asset__in=scope, asset__is_active=True,
        asset__is_staging=False, status='published', import_confirmed=True,
        jobs__status='succeeded').filter(
            Q(jobs__params__model_scope='scene') | Q(asset__editor_draft__isnull=False)
            | Q(pk=current)
        ).exclude(asset__code__startswith=KIT_CODE_PREFIX))


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def screen_options(request,target='warehouse'):
    """Published scenes are discoverable without changing either screen configuration."""
    current=screen_pointer_version_id(target)
    rows=publishable_versions(target, current=current).select_related('asset').distinct().order_by('-published_at','-id')[:200]
    return Response({'items':[{'id':v.pk,'asset_id':v.asset_id,'name':v.asset.name,'version_no':v.version_no,
                              'published_at':v.published_at.isoformat() if v.published_at else None} for v in rows],
                     'current_version_id':current,
                     # ⚠ 与写权限同源（`_can_publish`），不再用 `is_staff`：
                     # 两套判据迟早出现"按钮亮着、点下去 403"，而那种不一致最难查。
                     # `warehouse_scene.js` 用它隐藏「应用」按钮，必须与真权限一致。
                     'can_manage':_can_publish(request.user)})


def _publishable_version_or_404(raw_id):
    """版本能不能发到大屏 —— 判据只有这一份，`screen_scene` 与 `screen_publish` 共用。

    为什么抽出来：这段条件有 5 个过滤项 + 1 个 job 判断，复制出去早晚一处改一处漏。
    漏的后果不是报错，而是**一条不该发的版本被发上大屏**（比如未确认导入的半成品）。
    两个入口的文案也一并保持一致 —— 前端按 `detail` 原文展示，不该按入口分叉。

    :param raw_id: 请求里的 `version_id` 原值（不校验类型：`None` / 非数字 / 乱传都
                   落到下面那条中文 404，不再冒成 500）。
    :raises Http404: 版本不存在 / 不属于可见范围 / 未 published / 未确认导入 / 资产停用或暂存。
                     文案是中文人话（2026-10-31 改）：原来 `get_object_or_404` 抛的是
                     `No TwinAssetVersion matches the given query.`，会原样显示在配置页上，
                     面向的是仓管和车间主任 —— 报错要能直接贴给现场。
    :raises ValidationError: 版本合法但**还没转换成功**（400，文案给用户看）
    """
    try:
        version = TwinAssetVersion.objects.filter(
            pk=raw_id, status='published', import_confirmed=True,
            asset__is_staging=False, asset__is_active=True,
            asset__in=assets_in_scope()).first()
    except (ValueError, TypeError):
        # 手搓的 `version_id`（'abc' / {} / []）在 filter 阶段就会抛 ValueError。
        # 对现场来说这与"版本不存在"是同一件事，不该变成 500。
        version = None
    if version is None:
        raise Http404('版本不存在或不可发布（需已发布、已确认导入，且转换成功）')
    if not version.jobs.filter(status='succeeded').exists():
        raise ValidationError('该版本尚未完成模型转换')
    return version


def _root_component_or_error(version, raw_id):
    """入口组件判据 —— **只有这一份**，`screen_scene` 与 `screen_publish` 共用。

    为什么必须抽：两个入口原来各写一遍（一个 `get_object_or_404`、一个
    `filter().first()`），直接后果就是**同一个错误两个状态码两种文案**：
    `/screens/` 回 404 `No TwinAssetComponent matches the given query.`（Django 英文原文），
    `/publish/` 回 400 `入口组件不属于该版本`。而带 `root_component_id` 的真实调用方是
    孪生工作台（`twin_workbench.js:393/394` 选具体组件时传非空值）——
    用户在界面上真能看到那句英文（team-lead 2026-10-31 批准统一）。

    为什么是 400 而不是 404：**版本是存在的**，只是"你给的组件不属于它" ——
    这是参数内容不对，不是资源不存在。回 404 会把人引去查"版本是不是没了"。

    :param version: 已通过 `_publishable_version_or_404` 的那一版
    :param raw_id: 请求里的 `root_component_id` 原值（调用方保证非 None）
    :raises ValidationError: 非整数（含 bool）/ 不属于该版本 → 400，中文
    """
    if not isinstance(raw_id, int) or isinstance(raw_id, bool):
        # bool 是 int 的子类：`True` 会悄悄变成 pk=1 去查库，必须单独挡。
        raise ValidationError('入口组件ID应为整数')
    component = version.components.filter(pk=raw_id).first()
    if component is None:
        raise ValidationError('入口组件不属于该版本')
    return component


def version_checksum(version):
    """版本内容指纹 = sha256(version_no + status + import_confirmed + 成功任务的产物键)。

    为什么用**渲染产物**而不是 `document`：大屏最终加载的就是那个 GLB。
    文档改了但 GLB 没变，大屏上什么都看不到 —— 用文档算指纹会造出"改了但屏幕没变"的
    假发布记录。反过来 GLB 变了（重新转换），指纹必须变，否则新文件发不上去。
    """
    job = version.jobs.filter(status='succeeded').order_by('-id').first()
    raw = '|'.join([str(version.version_no), str(version.status),
                    '1' if version.import_confirmed else '0',
                    (job.output_object_key if job else '') or ''])
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def publish_row(record, unchanged=False):
    """发布记录对外形状（白名单：字段只有这几个，加字段必须先改契约）。

    `published_by` 取 `created_by.username` —— 流水不可改，所以 operator 的
    `created_by` 就是"发布人"，不再单独存一列（存两列必然有一天不一致）。
    """
    return {'publish_no': record.publish_no, 'seq': record.seq,
            'target': record.target,
            'version_id': record.version_id, 'version_no': record.version.version_no,
            'asset_code': record.version.asset.code, 'asset_name': record.version.asset.name,
            'note': record.note, 'checksum': record.checksum,
            'published_at': record.published_at.isoformat(),
            'published_by': record.created_by.username if record.created_by_id else '',
            'unchanged': unchanged}


@never_cache
@api_view(['GET', 'POST'])
@permission_classes(PERMS)
def screen_publish(request, target='warehouse'):
    """发布到大屏 = 写一条 append-only 流水 + 改 `TwinScreenScene` 指针。

    为什么两个动作必须在同一个事务里：流水是"发生过什么"的证据，指针是"现在用哪一版"。
    只写一半的后果是"历史里有这条发布，屏幕上却没有"（或反过来），
    而两种状态**都不会报错**，只会在某天对不上时才发现。

    幂等（契约 §2.3）：同一版重复点发布 → `unchanged: true` + **不写流水**。
    否则点两次就多两条"发布"，历史立刻失真，而界面上看起来完全正常。
    """
    if request.method == 'POST' and not _can_publish(request.user):
        raise PermissionDenied(PUBLISH_DENIED)

    if request.method == 'GET':
        pointer = (TwinScreenScene.objects.filter(target=target)
                   .values_list('version_id', flat=True).first())
        rows = (TwinScreenPublish.objects.filter(target=target)
                .select_related('version__asset', 'created_by').order_by('-seq', '-id'))
        # `current` = 当前屏幕上那一版的发布记录（不是"最近一条流水"：
        # 有人绕过本接口用旧入口改过指针时，两者会不同，那时界面该说实话）。
        current = rows.filter(version_id=pointer).first() if pointer else None
        return Response({'current': publish_row(current) if current else None,
                         'history': [publish_row(r) for r in rows[:20]],
                         # 指针上没有对应流水时（旧入口写的），前端据此提示"当前版本无发布记录"
                         'screen_version_id': pointer})

    version = _publishable_version_or_404(request.data.get('version_id'))
    note = request.data.get('note', '')
    if note is None:
        note = ''
    if not isinstance(note, str):
        raise ValidationError('备注应为文本')
    note = note.strip()
    if len(note) > 128:
        # 不截断：静默截断=用户以为存上了备注，实际后半句没了。
        raise ValidationError('备注不能超过 128 字')
    checksum = version_checksum(version)
    user = request.user

    # 入口组件（`root_component`）：这里有条**看起来矛盾、其实是两件事**的规则。
    #
    # ① 显式传了 `root_component_id` → 用它，且必须属于**本次要发布的这一版**
    #    （拿别的版本的组件当入口，等于把两版的几何拼一起，加载时缺组件或错位，
    #     而这两种情况都**不报错**，只是画出来不对）。
    # ② 没传 → **不静默清空**（那会让"只想换一版"的人丢掉入口选择），
    #    但**跨版本引用必须置空**：`root_component` 指的是某一版的组件，
    #    发新版后旧 id 在新版里不存在，大屏会拿到"旧版入口 id + 新版 GLB"。
    #    置空这件事**不悄悄做** —— 响应里带 `root_component_reset: true` 告诉调用方。
    root_id = request.data.get('root_component_id')
    set_root = request.data.get('set_root', False)
    if type(set_root) is not bool:
        raise ValidationError('入口设置标记无效')
    if set_root and 'root_component_id' not in request.data:
        raise ValidationError('请明确选择入口组件或整体场景')
    explicit_root = root_id is not None or set_root
    root = _root_component_or_error(version, root_id) if root_id is not None else None

    root_reset = False
    for attempt in (1, 2):
        try:
            with transaction.atomic():
                # 先锁指针行：同一 target 的并发发布在这里排队（支持 FOR UPDATE 的库）。
                pointer = (TwinScreenScene.objects.select_for_update()
                           .filter(target=target).first())
                last = (TwinScreenPublish.objects.select_for_update()
                        .filter(target=target).order_by('-seq', '-id').first())
                if (pointer and pointer.version_id == version.pk
                        and last and last.checksum == checksum):
                    # ⚠ 幂等分支不能顺手吞掉"换入口"的意图（2026-10-31，后端实测发现）。
                    # 同一版、但显式传了一个**不同的** root_component：
                    # 调用方要的是"改入口"，而这里返回 unchanged 就等于
                    # 「回 200 成功、屏幕没变、不写流水、没有任何提示」——
                    # 正是本项目反复要消的那类静默失效。
                    # 结论：发布口只管"发哪一版"，改入口请走配置页的选场景接口；
                    # 这里明确拒绝并指路，不假装成功。
                    if explicit_root and pointer.root_component_id != (root.pk if root else None) and not set_root:
                        raise ValidationError(
                            '内容未变化；改入口组件请用配置页的「设为该屏场景」'
                            f'（POST /api/v1/twin/screens/{target}/）')
                    if not set_root or not explicit_root or pointer.root_component_id == (root.pk if root else None):
                        return Response(publish_row(last, unchanged=True), status=200)
                if not explicit_root and pointer and pointer.root_component_id:
                    keep = pointer.root_component
                    # ⚠ 组件上的版本外键叫 `asset_version`，不是 `version`：
                    # 按 `version` 去取会在"指针上已有入口组件"时直接 500，
                    # 而且只有这一条路径会踩到（首次发布没有 root_component 就绕过了）。
                    # 注：这句话故意不写那个错误的属性字面量 —— 否则将来任何
                    # "禁止出现 xxx" 的 grep 守卫都会命中这段注释、永久假红。
                    if keep.asset_version_id == version.pk:
                        root = keep                      # 同一版 → 原样保留
                    else:
                        root_reset = True                # 跨版本 → 置空，并在响应里说明
                seq = (last.seq if last else 0) + 1
                record = TwinScreenPublish.objects.create(
                    target=target, version=version, seq=seq,
                    publish_no=f'{target}-R{seq:04d}', note=note, checksum=checksum,
                    published_at=timezone.now(), created_by=user, updated_by=user)
                TwinScreenScene.objects.update_or_create(
                    target=target,
                    # ⚠ `created_by` **不许**放在 defaults：defaults 在"更新"分支也会写，
                    # 那会把"这行是谁建立的"改成本次发布者，而 `created_at`（auto_now_add）
                    # 又不会跟着变 —— 于是出现"3 月建的行、created_by 是 10 月的人"，
                    # 审计时最难解释。放 create_defaults 里只在首次创建时生效。
                    defaults={'version': version, 'root_component': root,
                              'updated_by': user},
                    create_defaults={'version': version, 'root_component': root,
                                     'created_by': user, 'updated_by': user})
            body = publish_row(record)
            if root_reset:
                # 不悄悄改：调用方要知道"入口组件被清空了、因为旧的那个属于上一版"。
                body['root_component_reset'] = True
            return Response(body, status=201)
        except IntegrityError:
            # `(target, seq)` 撞唯一键 = 有另一个发布者刚刚抢先写入了同一个 seq。
            # 为什么可能撞：SQLite 不支持 FOR UPDATE（本地/演示环境），
            # 上面那个 select_for_update 在它上面是空操作 —— 两个请求可能读到同一个
            # `last`，算出一模一样的 seq。**应用层的"查最大 +1"永远有窗口**，
            # 唯一约束才是真正挡住重复编号的那句话；这里重试一次（重试时会读到
            # 对方写入的新 seq），第二次再撞就是真异常，让它冒出去。
            if attempt == 2:
                raise


@never_cache
@api_view(['GET', 'POST', 'DELETE'])
@permission_classes(PERMS)
def screen_scene(request,target='warehouse'):
    # 写（选场景 / 清空）与"发布"是**同一件事的两种入口**：都改 `TwinScreenScene` 指针。
    # 所以判据必须是同一个 `_can_publish`，否则换个入口就能绕过流水改大屏（且不留记录）。
    if request.method != 'GET' and not _can_publish(request.user):
        raise PermissionDenied(PUBLISH_DENIED)
    if request.method == 'DELETE':
        TwinScreenScene.objects.filter(target=target, version__asset__in=assets_in_scope()).delete()
        return Response(status=204)
    if request.method == 'POST':
        version = _publishable_version_or_404(request.data.get('version_id'))
        root_id=request.data.get('root_component_id')
        # 判据与发布口**同一份**（`_root_component_or_error`）：不传即 None（重设整场景），
        # 传了就必须属于这一版，否则 400 中文。以前这里是 `get_object_or_404`，
        # 于是同一个错误在这里是 404 + 英文原文，与 `/publish/` 的 400 + 中文分叉。
        root=_root_component_or_error(version, root_id) if root_id is not None else None
        TwinScreenScene.objects.update_or_create(
            target=target,
            # 同 `/publish/`：created_by 只在首次创建时写，否则会把建行人改成最后操作的人。
            defaults={'version': version, 'root_component': root,
                      'updated_by': request.user},
            create_defaults={'version': version, 'root_component': root,
                             'created_by': request.user, 'updated_by': request.user})
    configured = TwinScreenScene.objects.filter(target=target, version__asset__in=assets_in_scope(),
        version__status='published', version__asset__is_active=True).select_related('version__asset').first()
    return Response({'version': version_row(configured.version,include_scene=True) if configured else None,'root_component_id':configured.root_component_id if configured else None})


@api_view(['GET'])
@permission_classes(PERMS)
def conversion_capabilities(request):
    return Response({**capabilities(), 'max_upload_mb': upload_limit_bytes() // (1024 * 1024),
                     'worker_command': 'python manage.py twin_worker'})


@api_view(['GET', 'POST'])
@permission_classes(PERMS)
def asset_versions(request, pk):
    asset = get_object_or_404(assets_in_scope(), pk=pk)
    if request.method == 'GET':
        return Response({'items': [version_row(v) for v in asset.versions.order_by('-id')],
                         'properties': asset.properties, 'behaviors': asset.behaviors})
    file = request.FILES.get('file')
    if not file:
        raise ValidationError('请选择文件，字段名 file')
    version, job = upload_model(asset, file, request.data.get('version_no'), request.user, request.data)
    return Response({'version': version_row(version), 'job': job_row(job)}, status=201)


@api_view(['GET'])
@permission_classes(PERMS)
def version_file(request, pk, kind):
    if kind not in ('source', 'render'):
        from rest_framework.exceptions import NotFound
        raise NotFound('未知文件类型')
    v = get_object_or_404(TwinAssetVersion, pk=pk, asset__in=assets_in_scope())
    key = v.object_key
    if kind == 'render':
        job = v.jobs.filter(status='succeeded').order_by('-id').first()
        if not job:
            raise ValidationError('模型尚未转换成功')
        key = job.output_object_key
    try:
        path = storage.abs_path(key)
        stream = path.open('rb')
    except (OSError, ValueError):
        from rest_framework.exceptions import NotFound
        raise NotFound('模型文件缺失，请检查存储或重新上传')
    response = FileResponse(stream, as_attachment=kind == 'source', filename=path.name,
                            content_type='model/gltf-binary' if kind == 'render' else 'application/octet-stream')
    response['Cache-Control'] = 'private, no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@api_view(['POST'])
@permission_classes(PERMS)
def version_publish(request, pk):
    v = get_object_or_404(TwinAssetVersion, pk=pk, asset__in=assets_in_scope())
    return Response(version_row(publish_version(v, request.user)))


@api_view(['POST'])
@permission_classes(PERMS)
def job_action(request, pk, action):
    with transaction.atomic():
        job = get_object_or_404(TwinLightweightJob.objects.select_for_update(), pk=pk,
                               asset_version__asset__in=assets_in_scope())
        if action == 'retry':
            if job.status not in ('failed', 'cancelled') or job.attempt_count >= 3:
                raise ValidationError('只能重试失败/取消任务，最多3次')
            job.status = 'queued'
            job.attempt_count += 1
            job.queued_at = timezone.now()
            job.started_at = job.finished_at = None
            job.error_code = job.error_message = ''
        elif action == 'cancel':
            if job.status != 'queued':
                raise ValidationError('只能取消尚未被 worker 领取的排队任务')
            job.status = 'cancelled'
            job.cancel_reason = '用户取消'
            job.finished_at = timezone.now()
        else:
            raise ValidationError('未知任务操作')
        job.save()
    return Response(job_row(job))


def validate_profile(data):
    if not isinstance(data, dict):
        raise ValidationError('属性配置必须为对象')
    properties, behaviors = data.get('properties', {}), data.get('behaviors', [])
    if not isinstance(properties, dict) or len(properties) > 100:
        raise ValidationError('属性必须是对象，最多100项')
    if not isinstance(behaviors, list) or len(behaviors) > 50:
        raise ValidationError('行为必须是数组，最多50项')
    try:
        serialized = json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError):
        raise ValidationError('配置不能包含 NaN/Infinity')
    if len(serialized) > 32000:
        raise ValidationError('属性与行为合计不能超过32KB')
    for rule in behaviors:
        if not isinstance(rule, dict) or rule.get('kind') not in ('highlight', 'visibility', 'rotate'):
            raise ValidationError('行为类型支持 highlight/visibility/rotate')
        if not isinstance(rule.get('property'), str) or not rule['property']:
            raise ValidationError('行为必须指定 property 点位标识')
        if rule.get('operator', 'gte') not in ('gte', 'gt', 'lte', 'lt', 'eq'):
            raise ValidationError('行为比较支持 gte/gt/lte/lt/eq')
        if rule.get('kind') == 'highlight' and not re.fullmatch(r'#[0-9a-fA-F]{6}', rule.get('color', '#ff4444')):
            raise ValidationError('高亮色必须为 #RRGGBB')
        for key in ('threshold', 'speed'):
            if key in rule and (isinstance(rule[key], bool) or not isinstance(rule[key], (int, float)) or not math.isfinite(rule[key])):
                raise ValidationError(f'{key} 必须为有限数字')
    return properties, behaviors


@api_view(['PATCH'])
@permission_classes(PERMS)
def asset_profile(request, pk):
    asset = get_object_or_404(assets_in_scope(), pk=pk)
    if asset.is_staging:
        raise ValidationError('请先确认导入模型，再配置属性与行为')
    asset.properties, asset.behaviors = validate_profile(request.data)
    asset.updated_by = request.user
    asset.save(update_fields=['properties', 'behaviors', 'updated_by', 'updated_at'])
    return Response({'properties': asset.properties, 'behaviors': asset.behaviors})


@api_view(['POST'])
@permission_classes(PERMS)
def node_model(request, pk):
    node = get_object_or_404(scoped(TwinAssetNode, 'space_zone__workshop'), pk=pk)
    v = get_object_or_404(TwinAssetVersion, pk=request.data.get('version_id'), asset__in=assets_in_scope(), status='published', asset__is_active=True)
    if node.node_type in ('group', 'asrs_slots') or v.asset.asset_type == 'slots_container':
        raise ValidationError('区域轮廓和参数化格口不能绑定外部设备模型')
    node.asset_version = v
    node.full_clean()
    node.save(update_fields=['asset_version', 'updated_at'])
    return Response({'id': node.id, 'version_id': v.id})


@api_view(['GET'])
@permission_classes(PERMS)
def node_state(request, pk):
    from openplatform.views import scoped_devices
    node = get_object_or_404(scoped(TwinAssetNode, 'space_zone__workshop').select_related('asset_version__asset'), pk=pk)
    device = scoped_devices().filter(code=node.dp_device_code).first()
    values = {}
    dev_quality = None
    if device:
        # 2026-10-26：质量位下沉到属性级（口径见 openplatform/quality.py 的 docstring）。
        # 原来这里只有一个硬编码 120 秒的 `stale` 布尔：
        #   · 不看采集周期 —— 5 秒轮询的设备 40 秒没更新其实早该报警；
        #   · 没有 BAD —— 网关整条断了，属性还显示"上次的值"，大屏像在演戏。
        from openplatform import quality as iot_quality

        dev_quality = iot_quality.device_quality(device)
        for point in device.datapoints.all():
            values[point.identifier] = iot_quality.point_payload(device, point)
    asset = node.asset_version.asset if node.asset_version_id else None
    return Response({'id': node.id, 'version': version_row(node.asset_version) if asset else None,
                     'properties': asset.properties if asset else {}, 'behaviors': asset.behaviors if asset else [],
                     'device_code': node.dp_device_code if device else '', 'values': values,
                     # 设备级质量位（网关离线 → BAD）：3D 侧据此把整台设备降级，
                     # 而不是逐个属性去猜（一个网关下的设备必然同时红）。
                     'quality': dev_quality['quality'] if dev_quality else None,
                     'quality_reason': dev_quality['reason'] if dev_quality else ''})
