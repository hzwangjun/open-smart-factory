"""造一版能直接看的孪生演示数据（幂等）。

## 为什么需要这条命令
`seed_demo` 只造业务单据（销售/工单/库存），**孪生域是空的**。
按 README 的快速开始起完环境，打开「数字孪生」是空画布、打开仓库大屏
中间只有线框 —— 因为 `TwinScreenScene`（"现在屏幕上用哪一版"）一条都没有。

2026-11-26 有人正是这么起的库，然后以为"3D 渲染坏了"，排查两小时才定位到
纯数据问题。这条命令补的就是那个缺口：**让 README 的"起完就能看"成立**。

## 四步，都可重复执行
1. 组件库：49 个 CC0 工业组件 —— 调 `twin_install_library`
2. 场景模板：5 个车间/立库场景草稿 —— 调 `twin_install_workshop_templates`
3. 挑一个场景编译成 GLB —— 与编辑器里点「生成」同一条链路
4. 发布到大屏 —— 写一条 append-only 流水 + 改场景指针（与点「发布」同构）

## 为什么编译不直接调 `compile_draft` 视图
那是 API 视图：要 request、要处理 revision 冲突、要返回 DRF Response。
这里走它内部**同一串调用**（`validate_document` → `build_glb` → 落库），
参数逐字一致。为了复用二十行去伪造一个 request，会把命令和视图焊死 ——
以后视图改个签名，这条命令就在某个凌晨静默崩掉。

## 为什么不需要先跑 twin_worker
场景编译出的 `canvas.glb` **本身就是给浏览器用的**（`build_glb()` 按编辑器
文档直接生成 THREE 能加载的 GLB），不存在"源文件还要再轻量化"那一步。

`twin_install_library` 也是"不转换、直接造一条 succeeded 的 job" ——
这是仓库里已有的先例（见 `twin/import_service.py::_reuse_output` 的注释），
不是这里发明的旁路。

## 幂等口径
- 资产/模板：复用 install 命令本身的幂等
- 编译：同一份画布内容（sha256 相同）复用已有版本，不重造
- 发布：`--target` 上**已经指向某个版本**时默认跳过（不覆盖别人发布过的东西），
  要重发得显式 `--force`。演示命令不该替人做"换掉屏幕上那版"的决定。
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from django.contrib.auth.models import User
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from twin import storage
from twin.models import (TwinAssetVersion, TwinLightweightJob, TwinModelAsset,
                         TwinSceneDraft, TwinScreenPublish, TwinScreenScene)


class Command(BaseCommand):
    help = "造一版可看的孪生演示：装组件库 + 车间模板 + 编译并发布一个场景到大屏"

    def add_arguments(self, parser):
        parser.add_argument("--rack-motion", action="store_true",
                            help="从已有堆垛机库与四向车库生成演示模型，保留大屏默认版本")
        parser.add_argument("--live-factory", action="store_true",
                            help="安装模拟生产线并写入一轮演示数据，保留已有发布")
        parser.add_argument("--scene", default=None,
                            help="按名称挑场景（子串匹配，默认取含「厂区」的模板）")
        parser.add_argument("--target", default="twin",
                            help="发布到哪个大屏（默认 twin，即「数字孪生」页）")
        parser.add_argument("--force", action="store_true",
                            help="该大屏已发布过时也重新发布（默认跳过，不覆盖别人的发布）")
        parser.add_argument("--no-publish", action="store_true",
                            help="只装库与模板、只编译，不发布到大屏")

    # ---------------- 主流程 ----------------
    def handle(self, *args, **opts):
        user = (User.objects.filter(is_superuser=True, is_active=True)
                .order_by("id").first())
        if user is None:
            raise CommandError(
                "没有可用的超级管理员账号 —— 发布流水要记 `created_by`。"
                "先跑 `manage.py seed_demo`（它会建演示账号），再回来跑这条。")

        if opts["rack_motion"]:
            if opts["force"] or opts["scene"] or opts["live_factory"] or opts["target"] != "twin":
                raise CommandError("立库演示仅生成预览版本，请勿同时指定其他模板或大屏。")
            version = self._rack_motion(user)
            self.stdout.write(f"可在场景列表预览「{version.asset.name}」{version.version_no}，大屏默认版本未变。")
            return
        if opts["live_factory"]:
            if opts["force"] or opts["scene"] or opts["target"] != "twin":
                raise CommandError("示例工厂仅用于数字孪生屏，请勿指定模板、其他大屏或强制覆盖。")
            self._live_factory(user, opts["no_publish"])
            return

        self.stdout.write("① 组件库（49 个 CC0 工业组件）…")
        self._quietly("twin_install_library")
        self.stdout.write("② 场景模板（5 个车间/立库）…")
        self._quietly("twin_install_workshop_templates")

        draft = self._pick_draft(opts["scene"])
        self.stdout.write(f"③ 编译场景「{draft.asset.name}」…")
        version = self._compile(draft, user)

        if opts["no_publish"]:
            self.stdout.write(self.style.WARNING(
                f"已编译 v{version.version_no}（id={version.pk}），按 --no-publish 未发布。"))
            return

        target = opts["target"]
        if self._published_version(target) and not opts["force"]:
            self.stdout.write(self.style.WARNING(
                f"大屏「{target}」已经有发布内容，跳过发布（要覆盖请加 --force）。"))
            return
        record = self._publish(version, user, target)

        self.stdout.write(self.style.SUCCESS(
            f"完成：大屏「{target}」→ 场景「{draft.asset.name}」"
            f" {version.version_no}（发布号 {record.publish_no}）"))
        self.stdout.write(
            "刷新页面即可看到。要改场景请进「孪生配置 → 场景」，改完点「生成」再「发布」。")

    # ---------------- 步骤实现 ----------------
    @transaction.atomic
    @transaction.atomic
    def _rack_motion(self, user):
        from uuid import uuid4

        from wms.models import AsrsRackConfig
        from twin.scene_editor_views import validate_document

        code = "DEMO-TWIN-ASRS-MOTION"
        name = "演示立库 · 堆垛机与四向车"
        asset, created = TwinModelAsset.objects.get_or_create(
            code=code, defaults=dict(name=name, asset_type="building", created_by=user))
        if not created:
            draft = TwinSceneDraft.objects.filter(asset=asset).first()
            if (draft and draft.compiled_version and draft.compiled_version.status == "published"
                    and storage.exists(draft.compiled_version.object_key)
                    and draft.compiled_version.jobs.filter(params__seeded_by="seed_twin_demo").exists()):
                return draft.compiled_version
            raise CommandError("演示编码已有其他资产或缺少可用版本，请在画布检查后发布。")

        nodes, offset = [], 0
        for lib in ("stacker_a", "multishuttle"):
            rack = AsrsRackConfig.objects.select_for_update().filter(library=lib, is_active=True).first()
            if not rack:
                raise CommandError("请先启用示例堆垛机库 A 和四向车库。")
            width = rack.w_mm / 1000
            params = dict(cols=rack.cols, rows=rack.rows, levels=rack.levels,
                          bay_width=width / rack.cols, row_depth=rack.rack_depth_mm / 1000,
                          layer_height=rack.h_mm / 1000 / rack.levels,
                          aisle_width=rack.aisle_width_mm / 1000)
            nodes.append(dict(id=uuid4().hex, name=rack.name, kind="asrs", params=params,
                              position=[offset + width / 2, 0, 0], rotation=0, color="#367d9b",
                              asrs_rack_id=rack.pk, asrs_revision=rack.revision,
                              navigation={"role": "storage_zone"}))
            offset += width + 14
        for node in nodes:
            node["position"][0] -= (offset - 14) / 2
        doc = validate_document(dict(schema=1, name=name, nodes=nodes), asset)
        draft = TwinSceneDraft.objects.create(asset=asset, document=doc, revision=1,
                                              created_by=user, updated_by=user)
        return self._compile(draft, user)

    def _live_factory(self, user, no_publish):
        from twin.demo_factory import create_factory, simulate_tick

        draft = create_factory(user)
        if draft.revision != 1:
            self.stdout.write("示例已有编辑记录，保留草稿及原有发布。模拟采集请运行 twin_demo_run。")
            return
        version = draft.compiled_version or self._compile(draft, user)
        if version.status != "published" or not storage.exists(version.object_key):
            raise CommandError("示例版本已变更或文件缺失，请在场景编辑器中核对。")
        updated = simulate_tick()
        self.stdout.write(f"「{draft.asset.name}」场景编号 {draft.asset_id}，模拟更新 {updated} 个点位。")
        if no_publish or self._published_version("twin"):
            self.stdout.write("保留原有发布，可在孪生配置的场景列表打开示例。")
        else:
            record = self._publish(version, user, "twin")
            self.stdout.write(f"数字孪生屏已发布示例 {record.publish_no}。")
        self.stdout.write("继续模拟请执行 python manage.py twin_demo_run --ticks 60")

    def _quietly(self, command_name):
        """调既有 install 命令，把它的逐项输出压掉 —— 49 个组件会刷满一屏。

        失败不吞：`call_command` 抛什么就往上抛什么（演示数据装不上要立刻知道）。
        """
        from io import StringIO

        buf = StringIO()
        call_command(command_name, stdout=buf, stderr=buf)

    def _pick_draft(self, name):
        """挑场景：默认「厂区」优先 —— 那是「数字孪生 · 厂区通行」页最贴切的内容。"""
        qs = (TwinSceneDraft.objects
              .filter(is_template=True, asset__is_active=True)
              .select_related("asset").order_by("pk"))
        if name:
            drafts = [d for d in qs if name in (d.asset.name or "")]
            if not drafts:
                raise CommandError(f"没有名称含「{name}」的场景模板")
            return drafts[0]
        drafts = list(qs)
        if not drafts:
            raise CommandError("没有场景模板 —— `twin_install_workshop_templates` 没装上")
        return next((d for d in drafts if "厂区" in (d.asset.name or "")), drafts[0])

    def _compile(self, draft, user):
        """画布 → GLB → 版本行（+ 一条 succeeded 的转换任务）。同内容复用，不重造。"""
        import trimesh

        from twin.scene_editor_views import GEOMETRY_VERSION, build_glb, validate_document
        from twin.asrs_component import snapshot_for_node
        from wms.models import AsrsRackConfig

        asset = TwinModelAsset.objects.get(pk=draft.asset_id)
        document = validate_document(draft.document, asset)
        snapshots = {}
        for node in document["nodes"]:
            if node.get("asrs_rack_id"):
                rack = AsrsRackConfig.objects.get(pk=node["asrs_rack_id"], is_active=True)
                if rack.revision != node.get("asrs_revision"):
                    raise CommandError("立库参数已变更，请在画布重新加载后发布。")
                snapshots[node["id"]] = snapshot_for_node(rack, node)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "canvas.glb"
            triangles = build_glb(document, path)
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            size = path.stat().st_size

            # 同内容已存在：直接复用（与 compile_draft 的判据一致 —— 除了 deprecated 都算）
            existing = (asset.versions.filter(file_sha256=digest)
                        .exclude(status="deprecated").first())
            if existing is not None:
                self._remember_compile(draft, existing)
                return existing

            key = storage.object_key_for(digest, ".glb")
            storage.save_file(path, key)

            # 面的统计从产物本身读，不手算：大屏的"三角形数"是给人看性能的，
            # 写死一个数就会和模型对不上，而这种不一致没人会去核。
            # `trimesh.load(force="scene")` 给的是 Scene：它**没有** .vertices，
            # 顶点要按 geometry 逐个累加（Scene.vertices 在 trimesh 里不存在，
            # 写成 mesh.vertices 会 AttributeError —— 第一版就是这么崩的）。
            mesh = trimesh.load(path, force="scene")
            geoms = list(mesh.geometry.values())
            vertex_count = sum(len(g.vertices) for g in geoms)
            bbox = mesh.bounds.tolist() if mesh.bounds is not None else [[0, 0, 0], [0, 0, 0]]

            with transaction.atomic():
                asset = TwinModelAsset.objects.select_for_update().get(pk=asset.pk)
                number = 1
                while asset.versions.filter(version_no=f"v{number}").exists():
                    number += 1
                version = TwinAssetVersion.objects.create(
                    asset=asset, version_no=f"v{number}",
                    object_key=key, file_sha256=digest, file_size_bytes=size,
                    triangle_count=int(triangles), vertex_count=int(vertex_count),
                    mesh_count=int(len(geoms)),
                    bbox_x=round((bbox[1][0] - bbox[0][0]) * 1000),
                    bbox_y=round((bbox[1][1] - bbox[0][1]) * 1000),
                    bbox_z=round((bbox[1][2] - bbox[0][2]) * 1000),
                    # import_confirmed：不置真，版本在列表里显示「待导入」，
                    # 大屏那头看着像"没准备好"。命令产出的是成品，直接确认。
                    import_confirmed=True,
                    status="published", published_at=timezone.now(),
                    note="seed_twin_demo：由编辑器场景编译生成")
                job = TwinLightweightJob.objects.create(
                    asset_version=version, status="succeeded",
                    output_object_key=key,
                    in_triangles=int(triangles), out_triangles=int(triangles),
                    finished_at=timezone.now(),
                    params={"units": "m", "model_scope": "scene",
                            "target_triangles": 500000,
                            "editor_document": document,
                            "editor_revision": draft.revision,
                            "geometry_version": GEOMETRY_VERSION,
                            "asrs_snapshots": snapshots,
                            "seeded_by": "seed_twin_demo"})
                if snapshots or any(node.get("binding") for node in document["nodes"]):
                    # 用实际 GLB 中的节点索引建立组件，与编辑器发布复用相同的绑定服务。
                    from twin.conversion import glb_components
                    from twin.import_service import apply_report, publish_version
                    from twin.scene_editor_views import apply_bindings

                    apply_report(version, key, {
                        "components": glb_components(path.read_bytes()),
                        "out_triangles": triangles, "vertices": vertex_count, "meshes": len(geoms),
                        "bbox_mm": [version.bbox_x, version.bbox_y, version.bbox_z],
                    })
                    apply_bindings(version, job, user)
                    version = publish_version(version, user)
            self._remember_compile(draft, version)
            return version

    def _remember_compile(self, draft, version):
        """把"这条草稿已经编译成哪一版"记回草稿 —— 编辑器再次打开时不会重复生成。"""
        draft.compiled_revision = draft.revision
        draft.compiled_version = version
        draft.save(update_fields=["compiled_revision", "compiled_version", "updated_at"])

    def _published_version(self, target):
        return (TwinScreenScene.objects.filter(target=target)
                .values_list("version_id", flat=True).first())

    def _publish(self, version, user, target):
        """发布 = 写流水 + 改指针（同一事务）。与 `runtime_views.screen_publish` 同构。

        为什么必须同一事务：流水是"发生过什么"的证据，指针是"现在用哪一版"。
        只写一半，两种状态都不报错，只在某天对不上时才发现。
        """
        with transaction.atomic():
            last = (TwinScreenPublish.objects.select_for_update()
                    .filter(target=target).order_by("-seq").first())
            seq = (last.seq if last else 0) + 1
            record = TwinScreenPublish.objects.create(
                target=target, version=version, seq=seq,
                publish_no=f"{target}-R{seq:04d}",
                note="seed_twin_demo 自动发布（演示数据）",
                checksum=version.file_sha256,
                published_at=timezone.now(),
                created_by=user, updated_by=user)
            TwinScreenScene.objects.update_or_create(
                target=target,
                defaults={"version": version, "root_component": None,
                          "updated_by": user},
                # created_by 只在首次创建时写：放进 defaults 会把"这行是谁建的"
                # 改成本次发布者，而 created_at 不会跟着变，审计时无法解释。
                create_defaults={"version": version, "root_component": None,
                                 "created_by": user, "updated_by": user})
        return record
