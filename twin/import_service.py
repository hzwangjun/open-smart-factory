"""Upload -> durable queue -> isolated Python conversion -> review -> publication."""
import hashlib
import io
import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from . import storage
from .constants import AssetVersionStatus, JobStatus, TriggeredBy
from .conversion import capabilities
from .models import TwinAssetComponent, TwinAssetVersion, TwinLightweightJob, TwinModelAsset

logger = logging.getLogger(__name__)

SCENE_RENDER_MAX_BYTES = 100 * 1024 * 1024

#: 跨资产复用产物的"转换器版本闸门"。
#: **必须与 `conversion.CONVERTER_VERSION` 相等**，当前值 3
#: （2 → 3 保留画布坐标；外部模型继续归一到基座中心）。
#:
#: 为什么这里刻意写一个**字面量**，而不是 `from .conversion import CONVERTER_VERSION`：
#:   那样写虽然"永远不会不一致"，但也就永远发现不了"有人改了转换器的几何口径、
#:   却没意识到复用也要跟着换钥匙"。写成两个独立的数 + 下面 `report_converter_version()`
#:   里的等值断言，漂移会在**下一次转换**当场炸成 failed（fail-closed），
#:   而不是变成"某天开始复用全部失效"或"旧几何被当新几何复用"。
#:
#: 为什么漂移必须 fail-closed、不许打条日志继续跑：
#:   产物是内容寻址的（key = sha256(产物)），复用判据是"**源文件** sha 相同 + 参数相同"。
#:   换了几何口径之后，同一个源文件会产出一份"几何不同、但源 sha 完全相同"的新产物。
#:   继续跑的结果只有两种：① 复用全废（白烧 CPU，没人发现）；
#:   ② 旧口径的产物被发给新场景 —— **原点在几何中心的模型会半埋进地面 2.25 米**，
#:   位置全错，而且日志里一个字都没有。两种都只能靠人到现场看图才知道。
#:   所以宁可让下一次转换直接失败，把问题摆在台面上。
#:
#: 库里的存量产物（`converter_version` 为 1 或缺失）原点未归一，口径不同，**绝不可复用**。
REUSE_CONVERTER_VERSION = 3

#: 转换参数的"指纹五项" + 上传路径的缺省值。
#:
#: 这五项合起来回答一句话：**"这次转换要交给转换器的输入到底是什么"**。
#: 少一项就会复用错产物，而且错得看不出来：
#:   · `target_triangles` 不同 → 面数预算不同，产物是两份不同精度的模型；
#:   · `units` 不同 → 缩放差 10 / 1000 倍，场景里不是大 1000 倍就是小到看不见；
#:   · `tolerance_mm` 不同 → 曲面三角化精度不同（CAD 才用，但一样要算进去）；
#:   · `model_scope` 不同 → 面数/体积预算不同（device 3 万 vs scene 50 万）；
#:   · `draco` 不同 → 产物能不能被前端直接解码不同（开了必须有 DRACOLoader）。
#:
#: 为什么**不**把源文件扩展名放进来：产物由"字节内容 + 参数 + 转换器版本"决定。
#: 同一个 sha 意味着字节完全相同，扩展名只影响"用哪个导入器去解析这批字节"，
#: 而能解析成功的那一个才是真的（换了扩展名多半直接解析失败）。
#: 所以扩展名进来只会让复用变成"永远不命中"，却不增加任何安全性。
FINGERPRINT_DEFAULTS = {
    'target_triangles': 30000,
    'units': 'mm',
    'tolerance_mm': 0.5,
    'model_scope': 'device',
    'draco': False,
}

#: 被当成"真"的字符串写法（与 `upload_model` 里解析 draco 开关的规则**同一份**）。
_TRUE_WORDS = ('1', 'true', 'on', 'yes')

#: 复用源的版本状态必须落在这一档："转换成功、产物可用"。
#:   · `draft` / `transcoding`：还没转完（或转过但没成），没有可信产物；
#:   · `deprecated`：人明确不让它再被用 —— 单独一条也不会进来；
#:   · `pending_review` / `published`：转换成功过，产物就是它名下那条 succeeded job。
REUSABLE_VERSION_STATUSES = (AssetVersionStatus.PENDING_REVIEW, AssetVersionStatus.PUBLISHED)


def upload_limit_bytes():
    return settings.TWIN_MAX_UPLOAD_MB * 1024 * 1024


def _truthy(value):
    """把一个"开关"值解析成布尔。**只认明确的真值，别的一律当关。**

    为什么不能直接用 `bool(value)`：`bool('false')` 是 `True`。
    前端表单、URL query、JSON 里都可能出现字符串 `'false'`，
    用 `bool()` 会把"用户明确关掉了 Draco"读成"打开了" —— 于是产物需要
    DRACOLoader 才能解码，而没有解码器的浏览器打开就是白屏。
    """
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in _TRUE_WORDS


def fingerprint_params(*, target_triangles=FINGERPRINT_DEFAULTS['target_triangles'],
                       units=FINGERPRINT_DEFAULTS['units'],
                       tolerance_mm=FINGERPRINT_DEFAULTS['tolerance_mm'],
                       model_scope=FINGERPRINT_DEFAULTS['model_scope'],
                       draco=FINGERPRINT_DEFAULTS['draco']):
    """把"本次要用的转换参数"收敛成一份**可直接比对**的指纹。

    为什么要有这个函数而不是各处自己拿 `params` 比：
        比对的两边来源不同 —— 一边是"这次上传解析出来的值"，另一边是
        "从 JSONField 里读回来的历史值"。JSON 往返后 `30000` 可能变成 `'30000'`、
        `False` 可能变成 `'false'`。两边不过同一个规范化函数，就会一边判"不同"
        （白转一遍）或一边判"相同"（复用错产物），两种都不报错。
    """
    return {
        'target_triangles': int(target_triangles),
        'units': str(units),
        'tolerance_mm': float(tolerance_mm),
        'model_scope': str(model_scope),
        'draco': _truthy(draco),
    }


def fingerprint_of(stored):
    """从历史 job 的 `params` 里取出五项指纹并规范化；取不出来就返回 `None`。

    返回 `None` 的语义是**"不可比对，因此不许复用"**。
    为什么不能"取不到就套默认值"：套出来的默认值一旦刚好等于本次指纹，
    就会复用一份参数其实是别的产物 —— 这正是"静默丢弃/静默用错"那一类失败。
    宁可多转一次（浪费 CPU），不可错用一次（出错要人到现场看模型歪在哪）。
    """
    if not isinstance(stored, dict):
        return None
    try:
        return {
            'target_triangles': int(stored.get('target_triangles',
                                               FINGERPRINT_DEFAULTS['target_triangles'])),
            'units': str(stored.get('units', FINGERPRINT_DEFAULTS['units'])),
            'tolerance_mm': float(stored.get('tolerance_mm',
                                             FINGERPRINT_DEFAULTS['tolerance_mm'])),
            'model_scope': str(stored.get('model_scope',
                                           FINGERPRINT_DEFAULTS['model_scope'])),
            'draco': _truthy(stored.get('draco', FINGERPRINT_DEFAULTS['draco'])),
        }
    except (TypeError, ValueError):
        return None


def find_reusable(sha, fingerprint):
    """找一份"同一源文件 + 同一套参数 + 同一版转换器"的现成产物。

    命中就返回那条 `succeeded` 的 `TwinLightweightJob`（复用它的
    `output_object_key` 与 `params['report']`），没有就返回 `None`。

    五条判据，缺一条都可能复用错东西 —— 逐条说明见下面的注释。
    **一条都不许省**：复用是在"省一次转换（实测一份 4.9M 面的 SKP 要 8 分 03 秒）"
    与"可能把错的模型发给现场"之间做选择，判据越松，后者越可能发生。
    """
    wanted = {**FINGERPRINT_DEFAULTS, **(fingerprint or {})}
    candidates = (
        TwinLightweightJob.objects
        .filter(
            # ① 只有成功过的任务才有产物。失败/取消/进行中的行里没有可信的 key。
            status=JobStatus.SUCCEEDED,
            # ② 源文件内容相同。这是"同一份东西"的唯一硬证据。
            asset_version__file_sha256=sha,
            # ③ 来源版本没有被人弃用：弃用是"这个模型不要再用"，不是"转换失败"。
            asset_version__deprecated_at__isnull=True,
            # ④ 来源版本的状态必须落在"转换成功"那一档（自己确认枚举值，别猜）。
            asset_version__status__in=[status.value for status in REUSABLE_VERSION_STATUSES],
        )
        # ⑤ 产物键非空：空 key 的 succeeded 本来就是一条自相矛盾的脏数据
        #    （"成功但没文件"按项目口径等于失败），不许拿来做复用源。
        .exclude(output_object_key='')
        # 最新的优先：同一份内容转过多次时，用最近那次（通常是当前转换器、当前参数）。
        .order_by('-finished_at', '-id')[:20]
    )
    # 为什么只取 20 条：正常情况同一份源文件的历史任务只有 1~3 条；
    # 设上限是防止某天有人把几千份同内容文件灌进来时，这里把整表扫进内存。
    for job in candidates:
        report = (job.params or {}).get('report') or {}
        # ⑥ 转换器版本必须一致。**这条是防"几何不同但 sha 相同"的唯一手段**，
        #    见文件顶部 `REUSE_CONVERTER_VERSION` 的说明。
        if report.get('converter_version') != REUSE_CONVERTER_VERSION:
            continue
        # ⑦ 五项参数指纹全等。
        if fingerprint_of(job.params) != wanted:
            continue
        # ⑧ 产物文件必须真的还在盘上。**数据库记着 key 不代表文件还存在**：
        #    换机器、手工清理 media/、备份恢复漏了文件，都会留下"行在、文件没了"。
        #    不判这一条，复用会把一个空版本推成待审，前端打开是 404 / 白屏，
        #    而 report 里的面数、包围盒全都正常 —— 最难查的那类故障。
        try:
            if not storage.exists(job.output_object_key):
                continue
        except (OSError, ValueError):
            # key 非法（历史脏数据）也算没命中：宁可重转。
            continue
        return job
    return None


def report_converter_version(report):
    """确认这份 report 出自"当前复用口径"的转换器，返回**要落库**的版本号。

    三条分支，每条都有理由：
      ① report 自带版本号且与 `REUSE_CONVERTER_VERSION` 相等 → 就用它。
         **以转换器报上来的为准**：转换器是产物的产出方，它最清楚自己用了哪套口径。
      ② report 自带版本号但**不相等** → 抛 ValueError 让这次转换 failed（fail-closed）。
         这是唯一能挡住"有人改了 conversion.py、忘了同步这里"的时机：
         继续跑下去的结果是"复用全部静默失效"或"旧几何被当新几何复用"，两者都不报错。
      ③ report 里**没有**这个字段 → 用当前口径兜底，并留一条 warning。
         旧产物（字段是后来才加的）就是这种；`find_reusable` 那边对它们
         `report.get('converter_version') != REUSE_CONVERTER_VERSION` 恒真，所以**不会被复用**
         —— 兜底只影响"这次新转换的行怎么记"，不影响"老行能不能被拿来复用"。
         为什么还要 warning：兜底本身意味着"转换器没报口径"，这不该静默发生。
    """
    reported = (report or {}).get('converter_version')
    if reported is None:
        logger.warning('转换报告未带 converter_version，按当前复用口径 %s 兜底记录',
                       REUSE_CONVERTER_VERSION)
        return REUSE_CONVERTER_VERSION
    if reported != REUSE_CONVERTER_VERSION:
        raise ValueError(
            f'转换器版本 {reported} 与复用口径 {REUSE_CONVERTER_VERSION} 不一致，'
            '请把 import_service.REUSE_CONVERTER_VERSION 与 '
            'conversion.CONVERTER_VERSION 对齐（换几何口径必须两边一起 +1）')
    return reported


def apply_report(version, key, report):
    """把一份转换报告（report）落成"这一版"的全部派生数据。

    两条路径共用这一份（**不要复制粘贴成两份**）：
      · `process_job`：worker 真的转了一次，转完调它；
      · `upload_model`：命中跨资产复用，直接调它（没有转换发生过）。

    它做的事：
      ① 重建该版的全部组件行（`TwinAssetComponent`）与父子关系；
      ② 回填几何指标 `triangle_count` / `vertex_count` / `mesh_count` / `bbox_x,y,z`；
      ③ 把版本状态推到 `pending_review`（= "转换成功、待人审"）。

    它**不做**的事（两条路径的来源不同，所以留在各自那边）：
      job 的 `output_object_key` / `in_triangles` / `out_triangles` / `params['report']`。
      转换路径是"把 running 的 job 收尾"，复用路径是"新建一条 already-succeeded 的 job"。

    ⚠ 为什么组件必须**按当前版本重建**，绝不能从来源版本复制行：
      `comp_id` 的锚点是 `sha1(str(asset_id) + '/' + path)[:12]` —— 里面带 `asset_id`。
      从别的资产的版本复制行，这些组件的 `comp_id` 就会指向**另一个资产**，
      于是外部绑定、发布快照都挂到一个根本不属于它的模型上，而界面看起来完全正常
      （有名字、有面数、能点）。所以这里按 `version` 重算 anchor，锚点才是这一版自己的。

    ⚠ 为什么还要用 `key` 确认一次产物在盘上：
      report 是"账面数字"，产物文件是另一件东西。数据库记着 succeeded + key，
      而磁盘上的文件可能已经被人清掉。不确认就把版本标成 pending_review，
      症状是"打开模型白屏 / render 接口 404"，而面数、包围盒、组件列表全都正常 ——
      根因其实在上传这一刻，事后靠猜是猜不到的。当场错，比事后查便宜。
    """
    if not storage.exists(key):
        raise ValueError('转换产物文件不存在，拒绝把版本标记为待审：' + key)
    # Components are version-local and retain a deterministic stable anchor by graph name.
    version.components.all().delete()
    component_rows = {}
    for index, component in enumerate(report['components']):
        name = component['name']
        path = component.get('path', name)
        anchor = hashlib.sha1((str(version.asset_id) + '/' + path).encode()).hexdigest()
        component_rows[component.get('node_index', index)] = TwinAssetComponent.objects.create(
            asset_version=version, comp_id='c_' + anchor[:12], name=name[:128], path=path,
            path_hash=hashlib.sha1(path.encode()).hexdigest()[:16],
            node_index=component.get('node_index', index), identity_match='name',
            mesh_index=component.get('mesh_index'),
            is_bindable=component.get('is_mesh', True))
    for component in report['components']:
        if component.get('parent_index') in component_rows:
            row = component_rows[component['node_index']]
            row.parent = component_rows[component['parent_index']]
            row.save(update_fields=['parent'])
    version.triangle_count = report['out_triangles']
    version.vertex_count = report['vertices']
    version.mesh_count = report['meshes']
    version.bbox_x, version.bbox_y, version.bbox_z = report['bbox_mm']
    version.status = AssetVersionStatus.PENDING_REVIEW
    version.save()


def assert_glb_loads(raw):
    """真的把这个 GLB 解开一遍，确认"能画出东西来"。**不通过就抛 ValueError。**

    为什么 `inspect_glb` 之后还要这一步（分工必须说清，否则以后有人会删掉一边）：
      · `inspect_glb` 管**账面数字**：只读 12 字节头 + JSON 块，不解码 BIN。
        它能查"面数超预算 / 用了 KTX2 / 文件太大 / 头不合法"，毫秒级。
        但它**看不见** BIN：BIN 块比声明短（文件被截断）、顶点数据全零，它照样返回 ok。
      · `trimesh` 管**真的能解出来**：把 BIN 按 accessor 解释成顶点/索引，
        再数一遍网格与三角形。截断的 BIN 在这里会炸，顶点全零会得到 0 个三角形。

    没有这一步的后果是前端白屏：上传成功、任务 succeeded、面数/包围盒都好看，
    但浏览器加载时才发现 BIN 不完整 —— 那时错误信息在控制台里，是英文的，
    用户只会说"模型打不开"，而我们已经把这条 job 标成成功了。

    代价：worker 里多花 1~3 秒（解一份 3 万面的 GLB）。这个时间花得值：
    它把"白屏"从"现场投诉"变成"任务失败 + 一句能看懂的话"。
    """
    # 为什么把 trimesh 的 import 放在函数里：worker 是常驻进程，import trimesh
    # 要 1~2 秒。跨资产复用命中时根本没有产物要解，不该为它付这笔启动成本。
    import trimesh

    unloadable = ('产物结构校验通过但无法加载：%s。'
                  '这通常是转换器输出的 BIN 块被截断或顶点数据为空，请重试或换导出方式')
    try:
        # force='scene'：强制按场景（多网格）解，不因为只有一个网格就返回 Trimesh ——
        # 后面要数 `scene.geometry`，类型不定会让这里变成一个 AttributeError。
        scene = trimesh.load(io.BytesIO(raw), file_type='glb', force='scene')
    except Exception as error:      # trimesh 的异常类型不止一种，统一转成人话
        # 有些异常的消息是空的（实测 BIN 被截断时抛的是 `AssertionError` 且 str() == ''）。
        # 只贴 str(error) 会得到"无法加载：。"这种什么都没说的句子 ——
        # 而这条消息最终会显示给用户，所以空消息时退回异常类型名。
        reason = str(error).strip() or type(error).__name__
        raise ValueError(unloadable % reason[:200]) from error
    geometry = getattr(scene, 'geometry', None) or {}
    if not geometry:
        raise ValueError(unloadable % '解出的场景里没有任何网格')
    # ⚠ 这里**不能**写 `getattr(mesh, 'faces', ()) or ()`：`mesh.faces` 是 numpy 数组，
    # 对多元素数组求布尔会抛 "truth value of an array is ambiguous"，而这句话
    # 恰好会把"产物是好的"这种正常情况变成异常（首版就是这么写错的，
    # 靠 tests_reuse 里那条正向对照用例当场抓住）。老实用 None 判空。
    # 为什么用 getattr 而不是直接 `mesh.faces`：geometry 里可能混进 Path3D 这类
    # 非网格几何，直接取属性会在那种文件上抛 AttributeError，把一句人话变成 traceback。
    total_faces = 0
    for mesh in geometry.values():
        faces = getattr(mesh, 'faces', None)
        if faces is not None:
            total_faces += len(faces)
    if not total_faces:
        raise ValueError(unloadable % '解出的网格里没有任何三角形')


def upload_model(asset, uploaded, version_no, user, params):
    if not asset.is_active:
        raise ValidationError('资产已停用')
    version_no = str(version_no or '').strip()
    if not version_no or len(version_no) > 16:
        raise ValidationError('请填写不超过16字的版本号')
    ext = Path(uploaded.name).suffix.lower().lstrip('.')
    caps = capabilities()
    if ext not in caps['formats'] + caps['cad_formats']:
        supported = '、'.join(caps['formats'] + caps['cad_formats']).upper()
        raise ValidationError(
            f'不支持 .{ext}。当前可直传：{supported}；'
            'DWG/RVT 请先用原软件导出 STEP 或 GLB（SketchUp 的 .skp 可以直接传）')
    max_upload = upload_limit_bytes()
    too_large = f'源文件不得超过{settings.TWIN_MAX_UPLOAD_MB}MB；请先减面、缩小贴图并导出 GLB，或联系管理员调整导入上限'
    if uploaded.size > max_upload:
        raise ValidationError(too_large)
    model_scope = params.get('model_scope', 'device')
    if model_scope not in ('device', 'scene'):
        raise ValidationError('模型用途为 device 或 scene')
    budget = 500000 if model_scope == 'scene' else 30000
    try:
        target = int(params.get('target_triangles', 30000))
        tolerance = float(params.get('tolerance_mm', .5))
    except (ValueError, TypeError):
        raise ValidationError('面数预算、曲面精度必须为数字')
    units = params.get('units', 'mm')
    # draco 是可选开关：只认明确的真值，别的值一律当关 ——
    # 不能让字符串 'false' 被当 truthy 把压缩打开。
    # 解析规则只有 `_truthy` 一份（指纹那边也用同一个函数）：
    # 两处各写一遍的话，某天只改一处就会出现"这次按开了算、那次按关着算"。
    draco = _truthy(params.get('draco'))
    if not 100 <= target <= budget or not .01 <= tolerance <= 10 or units not in ('mm', 'cm', 'm'):
        raise ValidationError(f'面数100~{budget}，曲面精度0.01~10mm；单位mm/cm/m')
    # Store by content hash. Uploaded filenames never become filesystem paths.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / ('source.' + ext)
        digest = hashlib.sha256()
        size = 0
        with path.open('wb') as stream:
            for chunk in uploaded.chunks():
                size += len(chunk)
                if size > max_upload:
                    raise ValidationError(too_large)
                digest.update(chunk)
                stream.write(chunk)
        if not size:
            raise ValidationError('文件为空')
        sha = digest.hexdigest()
        with transaction.atomic():
            TwinModelAsset.objects.select_for_update().get(pk=asset.pk)
            if asset.versions.filter(version_no=version_no).exists():
                raise ValidationError('版本号已存在')
            if asset.versions.filter(file_sha256=sha).exclude(status='deprecated').exists():
                raise ValidationError('相同内容已上传，请使用已有版本')
            # ---- 跨资产内容复用（2026-10-28）----
            # 前提事实：产物是**内容寻址**的（key = sha256(产物)），所以"同一份源文件 +
            # 同一套参数"必然产出同一个 key —— 重复转换**不浪费磁盘，只白烧 CPU**
            # （实测一份 4.9M 面的 SKP 转了 8 分 03 秒）。
            # ⚠ 注意上面那条"相同内容已上传"**必须保留**：同一资产内重复上传仍然是错
            #   （会产生两个看起来一样但 id 不同的版本，绑定与发布快照各挂一半）。
            #   这里加的是**跨资产**复用：客户把同一个通用件模型挂到第二台设备上。
            fingerprint = fingerprint_params(target_triangles=target, units=units,
                                             tolerance_mm=tolerance,
                                             model_scope=model_scope, draco=draco)
            reusable = find_reusable(sha, fingerprint)
            key = storage.object_key_for(sha, '.' + ext)
            storage.save_file(path, key)
            version = TwinAssetVersion.objects.create(asset=asset, version_no=version_no,
                object_key=key, file_sha256=sha, file_size_bytes=size,
                import_confirmed=not params.get('defer_import', False),
                status=AssetVersionStatus.TRANSCODING, created_by=user)
            job = None
            if reusable is not None:
                try:
                    job = _reuse_output(reusable, version, user, sha, fingerprint)
                except (OSError, ValueError) as error:
                    # 极端情况：`find_reusable` 刚确认文件在、到这里文件被清掉了
                    # （换机、清理脚本、备份漏文件）。**不把这次上传变成 500，
                    # 也不假装成功** —— 退回正常排队：用户最终仍拿到模型，只是慢一些。
                    # 只接 OSError/ValueError 这两种"存储侧"失败；report 结构不对
                    # 属于代码 bug，必须原样抛出去（那种错不能被一层兜底吃掉）。
                    logger.warning('reuse 未完成，退回正常转换：%s', error)
                    job = None
            if job is None:
                job = _queue_new_job(version, user, ext, fingerprint)
    return version, job


def _reuse_output(reusable, version, user, sha, fingerprint):
    """把来源 job 的现成产物"领"到目标版本上：写版本派生数据 + 造一条 succeeded 的 job。

    这是本文件里唯一"没有转换发生过、却直接产出 succeeded"的地方。
    ⚠ **绝不能在这里建 queued 任务**：
      queued 的 job 会被 worker 领走，于是同一份内容又转一遍 —— 复用省下的时间白省；
      更要紧的是两个 queued 会跑到同一个 `output_object_key`
      （`twin/models.py` 里 `uniq_open_job_per_version_mode` 的注释说的就是这个场景），
      后完成的覆盖先完成的，而"哪个是最终产物"无人能判，且不报错。
    这套"直接造一条 succeeded 行"的做法在仓库里已有先例：
    `management/commands/twin_install_library.py`（组件库安装）就是这么写的。
    """
    report = reusable.params['report']
    # 省下多少秒：取来源那次转换的**实测**耗时（finished_at - started_at）。
    # 为什么不用"猜一个 30 秒"：估出来的数字一旦显示给用户就变成了承诺；
    # 实测值随模型规模自己变，才是真话。
    saved_seconds = 0.0
    if reusable.started_at and reusable.finished_at:
        saved_seconds = round((reusable.finished_at - reusable.started_at).total_seconds(), 1)
    # 先写版本侧（组件 + 面数 + 状态 = pending_review），再补 job 行。
    # 顺序与 `process_job` 一致，便于两边对照阅读。
    apply_report(version, reusable.output_object_key, report)
    now = timezone.now()
    job = TwinLightweightJob.objects.create(
        asset_version=version, requested_by=user,
        # `triggered_by` 记 'reuse' 而不是 'upload'：这一列是"这次转换是谁干的"
        # 的唯一证据来源。复用与真转换混成同一个值，就没法用一条 GROUP BY
        # 回答"到底省了多少次转换、省了多少时间"。
        # （2026-10-28 已补 `constants.TriggeredBy.REUSE` + 迁移 0014，
        #   `views.py::triggered_by_display` 现在显示「复用已有产物」而不是英文原文。）
        triggered_by=TriggeredBy.REUSE,
        status=JobStatus.SUCCEEDED,
        output_object_key=reusable.output_object_key,
        # in/out 面数照抄来源 report：源文件字节完全相同（同一个 sha），
        # 所以"输入面数"必然一致；输出面数就是这份产物的面数。
        in_triangles=report.get('in_triangles', 0),
        out_triangles=report.get('out_triangles', 0),
        started_at=now, finished_at=now,
        params={**fingerprint, 'report': report,
                'reused_from_version': reusable.asset_version_id})
    logger.info('reuse sha=%s from_version=%s key=%s',
                sha, reusable.asset_version_id, reusable.output_object_key)
    # 给调用方的标记：前端据此提示"内容相同，已复用现有转换结果"，
    # 而不是让用户盯着"转换中"干等 8 分钟。
    job.reuse_info = {'reused': True, 'saved_seconds': saved_seconds,
                      'reused_from_version': reusable.asset_version_id}
    return job


def _queue_new_job(version, user, ext, fingerprint):
    """排一条新任务（真正会跑转换器的那条路）。参数由指纹直接展开。

    为什么参数从 `fingerprint` 展开而不是重新拼一遍：
      排队用的参数与"复用判据用的参数"必须是**同一份数据**。拼两遍的话，
      某天有人只改了一处（比如只在排队时报 `units`），
      就会出现"判定不复用、转出来的产物却和判据不符"的分叉 —— 不报错，只出错。
    """
    # 超时按格式给：SketchUp 场景常上万组件，600s 会在中途被 reaper 取消。
    timeout_sec = (settings.TWIN_SKP_TIMEOUT_SEC if ext == 'skp'
                   else settings.TWIN_CONVERT_TIMEOUT_SEC)
    job = TwinLightweightJob.objects.create(
        asset_version=version, requested_by=user, triggered_by=TriggeredBy.UPLOAD,
        timeout_sec=timeout_sec,
        params={**fingerprint,
                # 记下源格式：转换器要据此决定超时与合并策略
                'source_ext': ext})
    job.reuse_info = {'reused': False, 'saved_seconds': 0.0}
    return job


def reap_stuck_jobs():
    count = 0
    for job in TwinLightweightJob.objects.filter(status='running', started_at__isnull=False):
        if (timezone.now() - job.started_at).total_seconds() > job.timeout_sec + 30:
            count += TwinLightweightJob.objects.filter(pk=job.pk, status='running').update(
                status='failed', error_code='timeout', error_message='转换进程超时或中断，可重试', finished_at=timezone.now())
    return count


def process_job(job_id):
    now = timezone.now()
    claimed = TwinLightweightJob.objects.filter(pk=job_id, status='queued').update(
        status='running', claimed_by='django-worker', started_at=now, error_code='', error_message='')
    if not claimed:
        return False
    job = TwinLightweightJob.objects.select_related('asset_version__asset').get(pk=job_id)
    version = job.asset_version
    try:
        source = storage.abs_path(version.object_key)
        with tempfile.TemporaryDirectory() as folder:
            out, report_path = Path(folder) / 'render.glb', Path(folder) / 'report.json'
            command = [sys.executable, str(Path(__file__).with_name('conversion.py')), str(source), str(out), str(report_path),
                '--target', str(job.params.get('target_triangles', 30000)), '--units', job.params.get('units', 'mm'),
                '--tolerance', str(job.params.get('tolerance_mm', .5))]
            # 可选 Draco 压缩：默认关（实测省 53%，没到值得当默认的程度）。
            # 开关值随任务 params 走，重试时的行为与首次一致。
            if job.params.get('draco'):
                command.append('--draco')
            result = subprocess.run(command, timeout=job.timeout_sec, capture_output=True,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            report = json.loads(report_path.read_text(encoding='utf-8')) if report_path.exists() else {}
            if result.returncode or not out.exists():
                raise ValueError(report.get('error', '转换进程失败，请检查 Python 转换依赖'))
            # 先判口径，再判产物：口径不一致时连产物都不用看（这次转换不能算成功）。
            # 放在这里而不是写库前，是为了"什么都没写就把 job 判 failed"。
            version_label = report_converter_version(report)
            from .glb_inspect import inspect_glb
            whole_scene = job.params.get('model_scope') == 'scene'
            # 只读一次盘：这段字节要喂给两道校验（账面数字 / 真的能解出来），
            # 读两遍等于把同一个 30MB 文件搬两次，白花 IO。
            raw = out.read_bytes()
            inspected = inspect_glb(raw, max_triangles=500000 if whole_scene else 30000,
                                    max_bytes=SCENE_RENDER_MAX_BYTES if whole_scene else 30*1024*1024)
            if not inspected['ok']:
                raise ValueError('；'.join(i['message'] for i in inspected['issues']))
            # 第二道：`inspect_glb` 只读头和 JSON 块，**不解码 BIN**，所以"BIN 被截断"
            # 和"顶点全零"它都看不出来。这里真的加载一遍，见 `assert_glb_loads` 的说明。
            assert_glb_loads(raw)
            key = storage.object_key_for(storage.sha256_of(out), '.glb')
            storage.save_file(out, key)
        with transaction.atomic():
            locked = TwinLightweightJob.objects.select_for_update().get(pk=job.pk)
            if locked.status != 'running':
                return False
            version = TwinAssetVersion.objects.select_for_update().get(pk=version.pk)
            # 版本侧的派生数据（组件/面数/状态）与"复用"路径共用同一份实现。
            apply_report(version, key, report)
            locked.status = JobStatus.SUCCEEDED
            locked.in_triangles = report['in_triangles']
            locked.out_triangles = report['out_triangles']
            locked.output_object_key = key
            locked.finished_at = timezone.now()
            # 版本号**以转换器报上来的为准**（`version_label` 已与复用口径比对过），
            # 这里绝不再用常量覆盖它：覆盖等于把"旧口径跑出来的产物"盖上当前版本的戳，
            # 复用那道闸门就被自家人废掉了 —— 而且不报错。
            locked.params = {**locked.params,
                             'report': {**report, 'converter_version': version_label}}
            locked.save()
        return True
    except Exception as error:
        code = 'timeout' if isinstance(error, subprocess.TimeoutExpired) else 'conversion_failed'
        TwinLightweightJob.objects.filter(pk=job.pk, status='running').update(status='failed',
            error_code=code, error_message=str(error)[:512], finished_at=timezone.now())
        return False


def publish_version(version, user):
    with transaction.atomic():
        version = TwinAssetVersion.objects.select_for_update().get(pk=version.pk)
        if not version.import_confirmed:
            raise ValidationError('请先预览并确认「导入模型」，再审核发布')
        if version.status != 'pending_review':
            raise ValidationError('只有转换成功且待审核的版本才能发布')
        job = version.jobs.filter(status='succeeded').order_by('-id').first()
        if not job or not storage.exists(job.output_object_key):
            raise ValidationError('渲染文件缺失，请重新转换')
        version.status = 'published'
        version.published_at = timezone.now()
        version.published_by = user
        version.save()
    return version
