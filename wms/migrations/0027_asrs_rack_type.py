from django.db import migrations, models


def seed_types(apps, schema_editor):
    DictType = apps.get_model("common", "DictType")
    DictItem = apps.get_model("common", "DictItem")
    Rack = apps.get_model("wms", "AsrsRackConfig")
    db = schema_editor.connection.alias
    group, _ = DictType.objects.using(db).get_or_create(
        code="asrs_rack_type", defaults={"name": "立库类型", "is_system": True,
            "remark": "存储值填写基础工作方式：stacker 或 multi"})
    for code, label in (("stacker", "堆垛机库"), ("multi", "四向车库")):
        DictItem.objects.using(db).get_or_create(
            dict_type=group, code=code, defaults={"label": label, "value": code})
    for code in ("stacker", "multi"):
        Rack.objects.using(db).filter(kind=code).update(type_code=code)


class Migration(migrations.Migration):
    dependencies = [("wms", "0026_alter_asrsrackconfig_library_alter_location_library"),
                    ("common", "0012_systemsetting")]
    operations = [
        migrations.AddField(model_name="asrsrackconfig", name="type_code",
                            field=models.CharField(default="", max_length=64, verbose_name="立库类型编码")),
        migrations.RunPython(seed_types, migrations.RunPython.noop),
    ]
