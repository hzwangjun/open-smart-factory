from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("wcs", "0007_equipment_stage_and_inspection"),
    ]

    operations = [
        migrations.CreateModel(
            name="EquipmentPositionSample",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("source", models.CharField(max_length=64)),
                ("timestamp", models.FloatField()),
                ("x", models.FloatField()),
                ("y", models.FloatField()),
                ("z", models.FloatField()),
                ("equipment", models.ForeignKey(
                    db_index=False, on_delete=django.db.models.deletion.CASCADE,
                    related_name="position_samples", to="wcs.wcsequipment")),
            ],
            options={
                "indexes": [models.Index(fields=["equipment", "timestamp", "id"],
                                         name="wcs_position_prune")],
                "constraints": [models.UniqueConstraint(
                    fields=("equipment", "source", "timestamp"), name="wcs_position_source_time")],
            },
        ),
    ]
