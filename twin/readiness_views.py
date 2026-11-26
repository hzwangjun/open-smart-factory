"""「这一版能不能发到大屏、差哪一步」—— 发布就绪诊断（`GET /api/v1/twin/publish-readiness/`）。

它为什么存在（根因，不是"再补一个接口"）
========================================
孪生配置页 `/app/twin-config/` 的「发布到大屏」版本下拉为空时，只给一句话
（`static/js/twin_config.js:2004`）：

    "没有可发布的版本：先去模型资产里选一版、完成转换并勾选「已确认导入」，再回来发布"

用户照做了、回来还是空的，而且**不知道差哪一条**。因为下拉的数据源
`screen_options` 只返回**能发的**版本 —— 五六个过滤条件同时命中才有行，
差任何一条它都不说。于是现场就在「配置页 → 资产页 → 配置页」之间打转。

本接口把 `screen_options` 的每一条过滤条件**逐个翻译成人话**（`blockers`），
带上 `fix` 指到具体那一步该点哪个按钮。

三条硬判据（改这个文件前先读这三条）
====================================
1. **`blockers` 为空 ⟺ 这个版本会出现在 `screen_options` 里。**
   这是本接口的全部价值，所以它必须与 `screen_options` **同源**：筛选条件
   只有一份，就是 `runtime_views.publishable_versions()`；`screen_options`
   和本接口都调它，谁也不许在本地再写一遍 `filter(...)`。
   各写一份必然漂，而且漂了**不报错**，表现为"诊断说能发、实际发不了"——
   比没有诊断更坏，因为用户会信它。
   注意 `screen_options` 的条件比"五条"多，本文件逐一镜像（见 `_blockers`）：
   除「已发布 / 已确认导入 / 转换成功 / 非暂存 / 非内置库」外，还有
   **资产必须启用** 与 **场景文档条件**（下面 `no_scene_document` 一条解释为什么）。
   漏掉任何一条，判据 1 就不成立。
   ⚠ 实测依据（**是快照，不是固定前提**）：2026-11-01 某次 `twin_archive_assets --apply`
   把全库 153 个资产都归档成 `is_active=0`，半小时后又有人 `--revoke` 回来；
   那一刻只镜像五条的话本接口会对 58 个版本报 `ready=true`，而 `screen_options`
   的实际返回是**空**。数据会动，判据不会 —— 别把"153 个全归档"写进任何断言。
2. **一个资产只报一版**，优先"最新那一版里能发的"。
   153 个资产 × 多版本全列出来会刷屏，而用户关心的只有"我现在能发吗"。
   若某资产只有一个旧版能发、新版过不了检查，就报那个旧版：`is_newest=false`
   ＋ `note` 说明"更新的那一版差在哪"，不让用户以为"我的新版本不见了"。
3. **staging 默认排除**，但"只有 staging 版本的资产"仍要出现并带
   `is_staging` blocker —— 库里 153 个资产有 87 个是 staging（57%），
   全列出来第一屏过半是废弃草稿；可要是干脆不列，用户又会遇到
   "我的模型明明在资产列表里，诊断接口却找不到它"。

对外契约（前端在按它写按钮，改之前先看 `BLOCKER_CODES` 的注释）
==============================================================
顶层：`target` / `ready_count` / `options_count` / `items` / `note`。
每个 item（白名单，多一个字段就等于多一份要维护的契约）：
    asset_id / asset_code / asset_name / version_id / version_no / is_staging /
    ready / is_newest / note / job / blockers
`blockers[]`：`code` / `label` / `fix`，`code` 的全部取值见 `BLOCKER_CODES`。
`job`（**给「重试 / 取消」按钮用的**，`null` = 该版本没有任务或资产无版本）：
    id / status / status_label / attempt_count / error_code / error_message /
    stale / can_retry
    ⚠ `can_retry` 由后端算（判据在 `job_action`），前端**不要**按 status 自己猜，
      否则迟早"按钮亮着、点下去 400"。`tests_readiness.py` 拿真的重试接口对拍它。

查询数（`assertNumQueries` 钉在 `tests_readiness.py`，实测上限见该文件）
=====================================================================
    当前指针（`screen_pointer_version_id`）        1
    assets（含 `editor_draft` 的 LEFT JOIN）      1
    versions（`select_related('asset')`）         1
    jobs（`prefetch_related`，一次取全部）        1
    `publishable_versions(target)` 的 pk 集合     1
    ── 合计 **5 条**，与资产数/版本数**无关**（~150 资产、上千版本同样 5 条）。
    （请求级测试里还有 2 条鉴权查询 `django_session` / `auth_user`，
    所以 `tests_readiness.py` 钉的是 7。）
"与数量无关"这件事靠 `prefetch_related` 与「一次聚合」保证；任何在循环里
访问 `asset.versions` / `version.jobs` / `asset.editor_draft` 的写法都会退化成
N+1，而 N+1 在开发库（153 个资产）上只慢一点，**不会报错**。
"""

import logging

from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import ValidationError

from common.api import ok

from .constants import MAX_JOB_ATTEMPTS
from .models import TwinAssetVersion
from .runtime_views import (KIT_CODE_PREFIX, PERMS, QUEUE_STALE_SECONDS,
                            assets_in_scope, publishable_versions,
                            screen_pointer_version_id)

logger = logging.getLogger(__name__)

#: 必须是白名单，与 `twin/urls.py` 里 `screen_publish` 的两条 target 一致。
#: 不用 `<str:target>` 通配是同一个理由：target 是**枚举**，不是自由文本
#: （通配会让 `?target=screenn` 也走通，然后安静地返回一份"什么都不缺"的空清单）。
TARGETS = ('warehouse', 'twin')

#: `blockers[].code` 的**全部可能取值** —— 这份清单是对外契约，不是内部实现细节。
#:
#: 为什么它必须是一个写明了的常量（2026-11-01，接前端时补）：
#:   素材抽屉（`research-asset-drawer`）按 `code` 决定这一行显示哪个按钮：
#:   `not_confirmed` → 「确认导入」、`not_published` → 「审核发布」、
#:   `job_not_succeeded` → 「重试 / 取消」，其余只显示 label+fix。
#:   **改一个 code 的名字不会报错**，只会让那个按钮在界面上静默消失 ——
#:   用户看到的是"这一步没有按钮"，而没有任何日志。这就是本项目反复要消的
#:   那一类失效。
#:   所以：① 这里列全；② `tests_readiness.py` 的 `BlockerCodeContractTest`
#:   断言"实际发出的 code ⊆ 这份清单"且"除 `judgement_mismatch` 外每种都至少
#:   被 Fixture 触发过一次"。改名 = 测试先红，而不是抽屉静默少个按钮。
#:   真要加/改 code：先动这个元组，再改前端映射 —— 测试会强制你走完这两步。
BLOCKER_CODES = (
    'asset_inactive',        # 资产被归档（is_active=False）
    'is_kit',                # 内置组件库素材（LIB-KENNEY-）
    'is_staging',            # 资产还是草稿
    'not_published',         # 版本未审核发布
    'not_confirmed',         # 版本未确认导入
    'job_not_succeeded',     # 转换没成功（label 带当前状态）
    'no_scene_document',     # 没有场景文档（大屏放整屏场景）
    'no_version',            # 该资产一版都没有
    # ⚠ `judgement_mismatch` 是**内部矛盾**的兜底（实例判据与发布清单打架），
    #   正常情况下永远发不出来；前端不给它任何按钮是**正确的**。
    'judgement_mismatch',
)


# ==================== 每一条 blocker ====================
# 统一形状：{'code': 机读码, 'label': 人话现状, 'fix': 下一步点哪 / 跑什么}
# `code` 给前端做分支（比如"转换未成功"时额外显示一个「重试」按钮），
# `label` + `fix` 是**直接给现场看的**，所以一律中文、不带表名/字段名。

def _latest_job(jobs):
    """该版本最新的那个任务（`jobs` 已是列表，避免在循环里再查库）。"""
    return jobs[-1] if jobs else None


def _job_stale(job):
    """排队超过 `QUEUE_STALE_SECONDS` 还没人领 = 转换服务没在跑。

    与 `runtime_views.job_row` 的 `stale` **同一个判据**（同一常量、同一比法）：
    抽屉和资产页对同一个任务必须给出同一个结论，否则用户会在两个页面上
    得到"卡住了"和"正常排队"两种说法。
    """
    return bool(job is not None and job.status == 'queued' and job.queued_at
                and (timezone.now() - job.queued_at).total_seconds() > QUEUE_STALE_SECONDS)


def _job_payload(job):
    """item 里的 `job` —— 给前端「重试 / 取消」按钮用的最小信息。

    为什么要把 job 下发（而不是让前端只看 `job_not_succeeded` 这句话）：
        抽屉/资产页要有「重试」按钮就必须拿到 `job.id`；没有它，
        **别人上传的失败任务**在这些页面上只能显示一句 fix、点不了，
        用户只能去翻上传者是谁 —— 又一个"看得见、修不了"。
    为什么是**白名单**（只给这几个字段）：
        `job_row` 那份是给资产页用的（含 report / 面数 / 超时），
        这里只要"能不能重试、为什么失败"。多给的字段迟早被当成契约用。

    `can_retry` 由后端算，前端不要自己按 status 猜：重试的判据在
    `runtime_views.job_action`（`failed`/`cancelled` 且 `attempt_count < MAX_JOB_ATTEMPTS`），
    前端各写一份必然漂，而漂了表现为"按钮亮着、点下去 400"。
    `tests_readiness.py` 有一条测试拿**真的重试接口**对拍这个布尔值。
    """
    if job is None:
        return None
    return {'id': job.pk,
            'status': job.status,
            # 中文状态：抽屉的按钮文案和 label 同一措辞，不各翻一套
            'status_label': job.get_status_display() or job.status,
            'attempt_count': job.attempt_count,
            'error_code': job.error_code or '',
            'error_message': job.error_message or '',
            'stale': _job_stale(job),
            'can_retry': (job.status in ('failed', 'cancelled')
                          and job.attempt_count < MAX_JOB_ATTEMPTS)}


def _b_job(jobs):
    """转换这一条 —— 唯一会把「当前实际状态」写进 label 的 blocker。

    为什么必须带实际状态：用户看到"转换未成功"会去点重试，而任务其实还在
    排队/正在跑；重试被接口拒（`只能重试失败/取消任务`）→ 又一个死路。
    所以 label 写成「模型转换未成功（当前：排队）」，一眼能看出是"等"还是"重试"。

    判据与 `publishable_versions` 里的 `jobs__status='succeeded'` 同义：
    **存在**一个成功任务即通过（不是"最新那个必须成功"—— 重转过一次、
    成功过又新提了一个任务时，版本仍然是可以发的）。
    """
    if any(j.status == 'succeeded' for j in jobs):
        return None
    if not jobs:
        return {'code': 'job_not_succeeded',
                'label': '该版本没有转换记录',
                'fix': '点这一版的「重新转换」；如果没有这个按钮，重新上传源文件后再点转换'}
    last = _latest_job(jobs)
    now_label = last.get_status_display() or last.status
    label = f'模型转换未成功（当前：{now_label}）'
    if last.status == 'queued':
        if _job_stale(last):
            # 与 `job_row` 的 `stale_hint` 同一个判据、同一句话的要点：
            # 排队不动 = 转换服务没启动，这是现场**最想不到**的一个原因。
            label = f'模型转换未成功（当前：{now_label}，已排队超过 {QUEUE_STALE_SECONDS} 秒没人领）'
            fix = ('转换服务可能没启动：在服务器上执行 `python manage.py twin_worker` '
                   '（保持窗口不关），任务会自己开始跑')
        else:
            fix = ('等转换完成；若长时间停在「排队」，检查服务器上 '
                   '`python manage.py twin_worker` 是否在跑')
    elif last.status == 'running':
        fix = '等这一次转换跑完（大模型要几分钟），跑完这一条会自动消失'
    elif last.status == 'failed':
        reason = (last.error_message or last.error_code or '').strip()
        fix = ('点这一版的「重试」'
               + (f'（上次失败原因：{reason}）' if reason else '')
               + f'；同一版最多重试 {MAX_JOB_ATTEMPTS} 次')
    else:                                   # cancelled
        fix = '这一版的任务被取消了，点「重试」重新排队'
    return {'code': 'job_not_succeeded', 'label': label, 'fix': fix}


def _blockers(version, *, asset, current_version_id, has_editor_draft, jobs=None):
    """这一版差在哪几步 —— 每一条都必须能在 `publishable_versions` 里找到同义的过滤。

    顺序是**用户该动手的顺序**（先看资产是否被归档，再看版本状态，最后看转换），
    不是过滤条件的书写顺序。

    :param jobs: 该版本的任务列表（调用方已 prefetch 并排好序）。不传则现查一次
                 —— 只给测试/单条调试用，视图里必须传，否则退化成 N+1。
    """
    if jobs is None:
        jobs = sorted(version.jobs.all(), key=lambda j: j.pk or 0)
    out = []
    code = asset.code or ''

    # —— 资产层 ——
    if not asset.is_active:
        # `screen_options` 的 `asset__is_active=True`。
        # 实测这一条是全库空下拉的**主因**：某次 `twin_archive_assets --apply`
        # 把 153 个资产全归档成 is_active=0；后来又有人 --revoke，数量会变。
        # ⚠ 别把"153 个全归档"当固定前提写断言（会跟着数据变红）。
        out.append({'code': 'asset_inactive',
                    'label': '该模型资产已停用（归档）',
                    'fix': '在「模型资产」里把它重新启用；'
                           '若是批量归档的，执行 `python manage.py twin_archive_assets --revoke --apply`'})
    if code.startswith(KIT_CODE_PREFIX):
        out.append({'code': 'is_kit',
                    'label': '这是内置组件库素材，不用于整屏发布',
                    'fix': '整屏发布只收自己灌进来的场景模型；组件库素材请到场景里当部件用'})
    if asset.is_staging:
        out.append({'code': 'is_staging',
                    'label': '这是草稿（尚未正式导入）',
                    'fix': '在「模型资产」里点「确认导入」，转成正式资产后才谈得上发布'})

    # —— 版本层 ——
    if version.status != 'published':
        # 把实际状态写出来：draft / transcoding / pending_review 三档要点的按钮不一样。
        out.append({'code': 'not_published',
                    'label': f'版本尚未审核发布（当前：{version.get_status_display()}）',
                    'fix': '在该版本行点「审核发布」'})
    if not version.import_confirmed:
        out.append({'code': 'not_confirmed',
                    'label': '未确认导入',
                    'fix': '在版本行点「确认导入」'})

    job_blocker = _b_job(jobs)
    if job_blocker:
        out.append(job_blocker)

    # —— 场景文档层（`screen_options` 的第三个 filter，最容易被漏掉的一条）——
    # `screen_options` 要求：该版本有 `model_scope='scene'` 的成功任务，或该资产存过
    # 编辑器草稿，或这一版**已经**是这屏的当前场景（`Q(pk=current)`，即"在放的不许消失"）。
    # 意思是：大屏加载的是**整屏场景**，不是单个模型 —— 只做过单体减面的资产
    # 不能直接铺到大屏上（发上去会是"一个孤零零的堆垛机占满整屏"）。
    scene_ok = (has_editor_draft
                or version.pk == current_version_id
                or any((j.params or {}).get('model_scope') == 'scene' for j in jobs))
    if not scene_ok:
        out.append({'code': 'no_scene_document',
                    'label': '还没有场景文档（大屏放的是整屏场景，不是单个模型）',
                    'fix': '在孪生工作台用这个资产做一版场景并保存（存过草稿即可）；'
                           '或者先把这一版设为该屏的当前场景'})
    return out


def _ready_item(asset, version, *, current_version_id, has_editor_draft, publishable_ids):
    """组装一个 item，并把 `ready` 与发布清单对齐（判据 1 的运行时兜底）。"""
    asset_head = {'asset_id': asset.pk, 'asset_code': asset.code or '',
                  'asset_name': asset.name or ''}
    if version is None:
        # 没有任何版本的资产也要出现：库里 153 个资产有 85 个一版都没传，
        # 用户在资产页能看到这些"空壳"，诊断接口装作看不见就会变成
        # "我的模型在列表里，但诊断说没有可发布的资产"—— 又一圈死路。
        return {**asset_head, 'version_id': None, 'version_no': '', 'is_staging': asset.is_staging,
                'ready': False, 'is_newest': True, 'note': '', 'job': None,
                'blockers': [{'code': 'no_version',
                              'label': '该资产还没有任何版本',
                              'fix': '在「模型资产」里上传模型文件，等转换成功后「审核发布」'}]}

    # 任务列表只取一次：label、`job` 字段与场景文档判据都读它。
    # 在视图里已 prefetch，这里是内存排序（不在循环里查库）。
    jobs = sorted(version.jobs.all(), key=lambda j: j.pk or 0)
    blockers = _blockers(version, asset=asset, current_version_id=current_version_id,
                         has_editor_draft=has_editor_draft, jobs=jobs)
    ready = not blockers

    # ⚠ 兜底：`publishable_versions` 才是"会不会出现在下拉里"的唯一真源，
    # 它在本次请求里已经算过一次（就是下拉会用的那份）。两处结论不一致时
    # **以它为准**，并且*不静默*：
    #   · 清单里有、实例判据说不行 → 判据漏了一条，宁可回 200 让用户去发
    #     （发布口才是最终裁判），同时把矛盾留在日志里等人修；
    #   · 实例判据说行、清单里没有 → 这就是"诊断说能发、实际发不了"，
    #     必须挡住并把矛盾说出来，否则用户又要打开一次死循环。
    if version.pk in publishable_ids:
        if blockers:
            logger.warning('发布就绪判据与 screen_options 不一致（version=%s，漏了 %s）：'
                           '以 screen_options 为准', version.pk,
                           ','.join(b['code'] for b in blockers))
        ready, blockers = True, []
    elif ready:
        logger.error('发布就绪判据说 version=%s 可发，但 screen_options 的清单里没有它；'
                     '判据漂了，见 twin/tests_readiness.py 的交叉一致性测试', version.pk)
        ready = False
        blockers = [{'code': 'judgement_mismatch',
                     'label': '系统内部判据不一致（这一版看似可以发，发布清单里却没有）',
                     'fix': '这是后端 bug，请把这段响应连同资产编码报给管理员'}]

    return {**asset_head, 'version_id': version.pk, 'version_no': version.version_no,
            'is_staging': asset.is_staging, 'ready': ready,
            'is_newest': True, 'note': '', 'job': _job_payload(_latest_job(jobs)),
            'blockers': blockers}


@never_cache
@api_view(['GET'])
@permission_classes(PERMS)
def publish_readiness(request):
    """逐个资产回答「能不能发、差哪一步」。

    `?target=warehouse|twin`（默认 warehouse，与发布口的 target 白名单同一份）。
    """
    target = request.query_params.get('target') or 'warehouse'
    if target not in TARGETS:
        # 400 而不是"宽容地当 warehouse 处理"：静默改写参数会让前端把
        # warehouse 的答案贴给 twin 的页面，两屏判据不同，用户照着修还是空。
        raise ValidationError(f'target 只能是 {" 或 ".join(TARGETS)}')

    current_version_id = screen_pointer_version_id(target)
    # 一次算好"下拉里会出现的版本集合"—— 既做各自"能发吗"的真源，也避免逐资产查库。
    # `current=` 显式传进去：整条请求只认一个指针快照（不传会再查一次，
    # 而两条 SQL 之间指针可能被改，见 `publishable_versions` 的参数说明）。
    publishable_ids = set(publishable_versions(target, current=current_version_id)
                          .values_list('pk', flat=True))

    scope = assets_in_scope()
    # `select_related('editor_draft')`：`_blockers` 要判"存过草稿没有"，走 LEFT JOIN
    # 一次取回；用 `asset.editor_draft` 逐条访问就是 150 次查询（N+1）。
    assets = list(scope.select_related('editor_draft').order_by('code'))

    by_asset = {}
    versions = (TwinAssetVersion.objects.filter(asset__in=scope)
                .select_related('asset')
                .prefetch_related('jobs')
                # 顺序 = 「最新」的定义：发布时间倒序，其次 id 倒序（未发布过则
                # published_at 为空、靠 id 兜底 —— 新建的那版 id 必然更大）。
                .order_by('asset_id', '-published_at', '-id'))
    for version in versions:
        by_asset.setdefault(version.asset_id, []).append(version)

    items = []
    for asset in assets:
        own = by_asset.get(asset.pk) or []
        has_editor_draft = getattr(asset, 'editor_draft', None) is not None
        # 判据 2：优先"能发的版本里最新的那一版"；都不能发才报最新一版并说清楚差在哪。
        chosen = next((v for v in own if v.pk in publishable_ids), own[0] if own else None)
        item = _ready_item(asset, chosen, current_version_id=current_version_id,
                           has_editor_draft=has_editor_draft,
                           publishable_ids=publishable_ids)
        if chosen is not None and own and chosen.pk != own[0].pk:
            item['is_newest'] = False
            item['note'] = (f'更新的版本 {own[0].version_no} 过不了检查；'
                            f'这里列的是能发的 {chosen.version_no}')
        items.append(item)

    # 顺序：能发的排前面（按编码），其余按编码 —— 不让 153 条按 id 乱序铺开。
    items.sort(key=lambda it: (0 if it['ready'] else 1, it['asset_code'] or ''))
    return ok({'target': target,
               'ready_count': sum(1 for it in items if it['ready']),
               # 下拉里到底有几条。它 ≥ ready_count：同一资产有两个都能发的版本时，
               # 下拉里两条都在，而本接口按判据 2 只报最新那一版。
               # 把这个数下发出来，是为了让"诊断 1 条 / 下拉 2 条"这件事
               # **看得见**，而不是让用户怀疑哪个数字是错的。
               'options_count': len(publishable_ids),
               'items': items,
               # 说明必须与真实行为一致：确实"每资产一版"、"确实排除 staging 但不隐藏"。
               # 写错一句，用户就会按错误的前提去资产页翻。
               'note': ('每个资产只列一版：优先列能发布的；都不能发时列最新那版并逐条给出 blockers。'
                        'staging 资产只有在"它就是这个资产的唯一版本"时才会出现（带 is_staging）。'
                        f'ready=true 的版本与 /api/v1/twin/screens/{target}/options/ 是同一份判据；'
                        'options_count 是下拉里的条数，它 ≥ ready_count 是因为同一资产可能有多个'
                        '都能发的版本（下拉全列，诊断只报最新一版）。')})
