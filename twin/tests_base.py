"""测试用的公共造数装置（**不是**测试文件本身，只被 tests_*.py 继承）。

为什么单独一个文件而不是每个测试文件各写一份 setup：
    孪生测试至少要一棵"楼栋→楼层→区→机台"的树。两份 setup 会漂移 ——
    最典型的是"某个文件给机台填了 space_zone、另一个没填"，于是同一个断言
    在两个文件里结果不同，而两边都是绿的（因为各自断言的东西本来就不一样）。
    造数只有一份，"同一份数据跑不同断言"才成立。

⚠ 文件名以 `tests_` 开头是为了让 `manage.py test twin` **能发现**它
  （Django 的发现规则是 `test*.py`）；它里面没有 TestCase，所以不会被当成测试跑。
"""

from types import SimpleNamespace


class TwinWorldMixin:
    """造一套最小空间树 + 两台机台 + 一台 WCS 设备。"""

    def make_world(self):
        from mdm.models import Building, FloorLevel, Machine, SpaceZone
        from wcs.models import WcsEquipment

        building = Building.objects.create(code="T8", name="测试8#楼")
        floor = FloorLevel.objects.create(building=building, level=0, name="1F")
        zone_a = SpaceZone.objects.create(floor=floor, code="ZA", name="A车间",
                                          workshop="fabric")
        zone_b = SpaceZone.objects.create(floor=floor, code="ZB", name="B车间",
                                          workshop="bag")
        machine_a = Machine.objects.create(code="MC-A1", name="机台A1",
                                           workshop="fabric", space_zone=zone_a)
        machine_b = Machine.objects.create(code="MC-B1", name="机台B1",
                                           workshop="bag", space_zone=zone_b)
        equipment = WcsEquipment.objects.create(
            code="EQ-01", name="堆垛机01", equipment_type="stacker")
        return SimpleNamespace(
            building=building, floor=floor, zone_a=zone_a, zone_b=zone_b,
            machine_a=machine_a, machine_b=machine_b, equipment=equipment,
        )

    def make_asset(self, world, code="AS-01", asset_type="equipment",
                   versions=("v1",), status="published"):
        """造一个资产 + 若干版本（默认一版已发布）。

        `published_at` 必须显式写：`status="published"` 但 `published_at` 为空的行，
        在"当前版本 = 已发布版本里 published_at 最大者"这条规则下**不会被选中** ——
        也就是一个"已发布但没有发布时间"的自相矛盾状态。测试要造的是正常数据。
        """
        from django.utils import timezone

        from twin.models import TwinAssetVersion, TwinModelAsset

        asset = TwinModelAsset.objects.create(
            code=code, name=f"{code} 资产", asset_type=asset_type,
            space_zone=world.zone_a)
        for i, vno in enumerate(versions, start=1):
            TwinAssetVersion.objects.create(
                asset=asset, version_no=vno, status=status,
                object_key=f"models/{asset_type}/{code}/{vno}/abc{i}.glb",
                file_sha256=f"{i:064x}",
                triangle_count=1000 * i,
                published_at=timezone.now() if status == "published" else None,
            )
        return asset
