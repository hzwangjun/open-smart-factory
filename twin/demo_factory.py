"""Explicit, local-only sample telemetry for a real editable canvas."""
import uuid

from django.core.management.base import CommandError
from django.db import transaction

from common.enums import Workshop
from mdm.models import Building, FloorLevel, Machine, MachineStatus, PosSource, SpaceZone
from openplatform.models import Device, TelemetryMessage, ThingModel, ThingProperty
from openplatform.simulation_devices import SimulatedDevice, bag_definition
from openplatform.telemetry import ingest

from .models import TwinModelAsset, TwinPointBinding, TwinSceneDraft
from .scene_editor_geometry import TEMPLATES
from .scene_editor_views import validate_document

ASSET = "DEMO-TWIN-FACTORY"
NAME = "演示工厂 · 模拟生产线"
MARK = "演示工厂模拟数据 · seed_twin_demo v1"
STATIONS = ((Workshop.COATING, "laminator"), (Workshop.BAG, "bag_machine"))
COLORS = [("running", 1, "#199678"), ("running", 0, "#da912d"), ("alarm", 1, "#dc4545")]


def definition():
    data = bag_definition()
    for prop in data["properties"]:
        if prop["identifier"] == "speed":
            prop.update(name="生产速度", unit="件/分钟")
        if prop["identifier"] == "count":
            prop["unit"] = "件"
        if prop["identifier"] == "temperature":
            prop["name"] = "工艺温度"
    data["properties"].append(dict(identifier="current", data_type="float", name="电流",
                                   unit="A", mode="sine", value=10, min=8, max=12, period=24))
    return data


def create_factory(user):
    """Existing assets are never rewritten, including user-edited sample scenes."""
    draft = TwinSceneDraft.objects.select_for_update().filter(
        asset__code=ASSET, asset__remark=MARK, asset__is_active=True, is_template=False).first()
    if draft:
        return draft

    if (TwinModelAsset.objects.filter(code=ASSET).exists()
            or Building.objects.filter(code="DEMO-TWIN").exists()
            or ThingModel.objects.filter(code=ASSET).exists()
            or Machine.objects.filter(code__startswith="DEMO-TWIN-M").exists()
            or Device.objects.filter(code__startswith="DEMO-TWIN-D").exists()):
        raise CommandError("示例编码已被占用，已停止生成。请先核对相关台账。")

    model = ThingModel.objects.create(code=ASSET, name="演示生产设备", description=MARK)
    for i, prop in enumerate(definition()["properties"]):
        ThingProperty.objects.create(
            thing_model=model, sort=i, identifier=prop["identifier"],
            name=prop["name"], data_type=prop["data_type"], unit=prop.get("unit", ""))

    asset = TwinModelAsset.objects.create(code=ASSET, asset_type="building", name=NAME,
                                          remark=MARK, created_by=user)
    building = Building.objects.create(code="DEMO-TWIN", name="演示生产楼", width=56000, depth=48000)
    floor = FloorLevel.objects.create(building=building, level=0, name="演示一层", height=5000)
    nodes = []
    process = {"nodes": [], "edges": []}

    def add(kind, name, role, parent, x, y, **sizes):
        spec = TEMPLATES[kind]
        params = {k: limits[0] for k, limits in spec["params"].items()}
        node = dict(id=uuid.uuid4().hex, name=name, kind=kind, navigation={"role": role},
                    parent_id=parent["id"] if parent else None, position=[x, y, 0],
                    params={**params, **sizes}, rotation=0, color=spec["color"])
        nodes.append(node)
        return node

    def connect(pair, diagram, kind):
        first, last = ["canvas:" + item["id"] for item in pair]
        for i, node in enumerate(pair):
            process["nodes"].append(dict(id="canvas:" + node["id"], type=kind, label=node["name"],
                                         x=40 + i * 240, y=60, w=168, h=64, diagram_id=diagram, src="manual"))
        process["edges"].append(dict(id="canvas:" + uuid.uuid4().hex, source=first, target=last,
                                     type="material", diagram_id=diagram, src="manual"))

    site = add("floor", NAME, "site", None, 0, -.1, width=72, depth=64, height=.1)
    hall = add("building", building.name, "building", site, 0, 0, width=56, depth=48, height=5)
    hall["building_ref"] = building.pk
    level = add("floor", floor.name, "floor", hall, 0, 0, width=54, depth=46)
    level["floor_ref"] = floor.pk
    rooms = []
    for i, (shop, kind) in enumerate(STATIONS):
        zone = SpaceZone.objects.create(
            code=f"DEMO-TWIN-{i+1}", name="演示" + shop.label, floor=floor, workshop=shop,
            ox=3000 + 26000 * i, oy=3500, w=24000, h=41000)
        x = -13 + 26 * i
        room = add("floor", zone.name, "workshop", level, x, .12, width=24, depth=41)
        room.update(zone_ref=zone.pk, color=("#a6bac8", "#adbfbc")[i])
        rooms.append(room)
        line = []
        for j, offset in enumerate((-3.8, 3.8)):
            number = 2 * i + j + 1
            name = f"演示{TEMPLATES[kind]['name']} {j+1}"
            width = round(TEMPLATES[kind]["params"]["width"][0] * 1000)
            depth = round(TEMPLATES[kind]["params"]["depth"][0] * 1000)
            machine = Machine.objects.create(
                code=f"DEMO-TWIN-M{number}", name=name, workshop=shop, space_zone=zone,
                machine_type=TEMPLATES[kind]["name"], remark=MARK, pos_src=PosSource.SIM,
                pos_x=12000 + round(offset * 1000) - width//2, pos_y=20500 - depth//2,
                pos_w=width, pos_h=depth)
            device = Device.objects.create(code=f"DEMO-TWIN-D{number}", name=name,
                                           machine=machine, thing_model=model)
            TwinPointBinding.objects.create(device=device, machine=machine, point="temperature")
            node = add(kind, name, "device", room, x + offset, .2)
            node.update(binding={"kind": "device", "id": device.pk},
                        behaviors=[dict(kind="highlight", property=key, operator="eq", threshold=t, color=color)
                                   for key, t, color in COLORS])
            line.append(node)
        connect(line, f"{zone.name} · 设备工序 {i+1}", "machine")
    connect(rooms, "车间之间", "step")
    document = validate_document(dict(schema=1, name=NAME, nodes=nodes,
                                      process={"layers": [], "elements": process}), asset)
    return TwinSceneDraft.objects.create(asset=asset, document=document, revision=1,
                                         created_by=user, updated_by=user)


@transaction.atomic
def simulate_tick():
    """Write exactly one atomic sample set. Do not start protocol clients or collectors."""
    if not TwinSceneDraft.objects.filter(asset__code=ASSET, asset__remark=MARK, asset__is_active=True).exists():
        raise CommandError("请先执行 seed_twin_demo --live-factory 安装示例工厂。")
    updated = 0
    for i in range(1, 2 * len(STATIONS) + 1):
        device = Device.objects.select_for_update().filter(
            code=f"DEMO-TWIN-D{i}", machine__code=f"DEMO-TWIN-M{i}", machine__remark=MARK,
            machine__workshop=STATIONS[(i-1)//2][0], thing_model__code=ASSET, thing_model__description=MARK,
            thing_model__is_active=True, is_active=True, gateway=None, equipment=None,
            address="", external_source=None, ingest_token_hash="").first()
        if (not device or device.name != device.machine.name or not device.name.startswith("演示")
                or device.connections.exists() or device.machine.iot_devices.exclude(pk=device.pk).exists()):
            raise CommandError(f"演示设备 {i} 已停用或关联变化，停止模拟，请核对设备台账。")
        last = TelemetryMessage.objects.filter(device=device).order_by("-id").first()
        if last and (not last.message_id.startswith("demo-") or not last.message_id[5:].isdigit()):
            raise CommandError("检测到外部上报，已停止模拟。")
        step = int(last.message_id[5:]) + 1 if last else 1
        phase = (step + (i-1)*10) % 40
        simulator = SimulatedDevice(definition())
        simulator.tick_count = step - 1 + (i-1)*10
        previous = device.datapoints.filter(identifier="count").first()
        simulator.values["count"] = int(previous.num_value) if previous else 0
        simulator.control({"scenario": "fault" if phase >= 36 else "stop" if phase >= 30 else "run"})
        if not simulator.running:
            simulator.control({"scenario": "set", "values": {"current": 0, "speed": 0}})
        simulator.tick()
        sample = simulator.row()
        report = ingest(device, {"message_id": f"demo-{step}", "values": sample["values"],
                                 "collected_at": sample["collected_at"]})
        if report["updated"] != len(sample["values"]):
            raise CommandError("示例采集时间冲突，本轮未写入。")
        updated += report["updated"]
        status = (MachineStatus.FAULT if simulator.alarm else
                  MachineStatus.RUNNING if simulator.running else MachineStatus.STANDBY)
        Machine.objects.filter(pk=device.machine_id).update(status=status)
    return updated
