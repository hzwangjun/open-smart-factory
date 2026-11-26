"""Delete an imported asset and its owned records, protecting external users."""
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from rest_framework.exceptions import APIException

from .models import (
    TwinModelAsset, TwinAssetVersion, TwinAssetNode, TwinComponentBinding,
    TwinLightweightJob, TwinGenerationJob, TwinScreenScene, TwinSceneReleaseVersion,
    TwinSceneComposition, TwinDevicePlacement,
)


class AssetInUse(APIException):
    status_code = 409
    default_code = 'asset_in_use'


@transaction.atomic
def delete_asset(asset):
    asset = TwinModelAsset.objects.select_for_update().get(pk=asset.pk)
    versions = list(TwinAssetVersion.objects.select_for_update().filter(asset=asset).values_list('pk', flat=True))
    # Workers may already have fetched a queued ID; cancellation prevents claiming it.
    jobs = list(TwinLightweightJob.objects.select_for_update().filter(asset_version_id__in=versions))
    if any(job.status == 'running' for job in jobs):
        raise AssetInUse('模型仍在转换中，请等待转换结束或取消任务后再删除。')
    if TwinGenerationJob.objects.filter(asset=asset, status__in=('queued', 'submitting', 'remote', 'polling', 'importing')).exists():
        raise AssetInUse('模型仍有 AI 生成任务，请先取消或等待生成结束后再删除。')

    references = []
    from .models import TwinSceneDraftReference
    if TwinSceneDraftReference.objects.filter(version__asset=asset).exclude(draft__asset=asset).exists():
        references.append('其他画布工程仍引用此模型，请先在对应画布中移除该元素')
    screens = set(TwinScreenScene.objects.filter(version_id__in=versions).values_list('target', flat=True))
    for key, label in (('warehouse', '仓库大屏'), ('twin', '数字孪生界面')):
        if key in screens:
            references.append(f'{label}正在使用，请先在「发布与接口」替换或解除上屏模型')
    if TwinAssetNode.objects.filter(asset_version_id__in=versions).exists():
        references.append('孪生节点仍绑定此模型，请先解除节点模型绑定')
    if TwinSceneReleaseVersion.objects.filter(asset_version_id__in=versions).exists():
        references.append('场景发布快照仍引用此模型，需保留快照对应的版本')
    if TwinComponentBinding.objects.filter(detail_version_id__in=versions).exclude(component__asset_version__asset=asset).exists():
        references.append('其他模型的组件仍将此模型作为详情，请先在对应模型的「组件与数据」解除关联')
    external_placements = TwinDevicePlacement.objects.filter(
        Q(model_version_id__in=versions) | Q(parent_component__asset_version_id__in=versions)
    ).exclude(composition__version__asset=asset)
    if external_placements.filter(is_deleted=False).exists():
        references.append('其他模型的设备布局仍引用此模型，请先移除或更换设备外观并发布布局')
    # A published layout is an immutable JSON snapshot, independent of its draft.
    snapshot_reference = False
    version_set = set(versions)
    for snapshot in TwinSceneComposition.objects.exclude(version__asset=asset).values_list('published_items', flat=True).iterator():
        if any(isinstance(item, dict) and item.get('model_version_id') in version_set for item in snapshot):
            snapshot_reference = True
            break
    if snapshot_reference:
        references.append('其他模型的已发布设备布局仍引用此模型，请修改设备外观后重新发布该布局')
    if references:
        raise AssetInUse('暂不能删除：' + '；'.join(references) + '。')

    try:
        # These tombstones no longer participate in either draft or published layout.
        external_placements.filter(is_deleted=True).update(model_version=None, parent_component=None)
        # PROTECT applies even to internally owned records. Delete them explicitly
        # before cascading versions, without changing business devices or IoT data.
        TwinDevicePlacement.objects.filter(composition__version__asset=asset).delete()
        TwinComponentBinding.objects.filter(component__asset_version__asset=asset).delete()
        TwinLightweightJob.objects.filter(asset_version_id__in=versions, status='queued').update(status='cancelled')
        TwinLightweightJob.objects.filter(asset_version_id__in=versions).delete()
        asset.delete()
    except ProtectedError:
        # Atomic rollback also restores any owned records deleted above.
        raise AssetInUse('模型仍被其他数据引用，请解除相关模型绑定后再删除。') from None
    # Content-addressed blobs can be shared by other assets. Do not unlink them
    # here: deleting a record must not break shared files or concurrent imports.
