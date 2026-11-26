from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('mes', '0020_workorder_frozen_terminal_step')]

    operations = [
        migrations.AddField(
            model_name='workorder',
            name='route_snapshot',
            field=models.JSONField(blank=True, default=dict, verbose_name='首次派工的工艺快照'),
        ),
    ]
