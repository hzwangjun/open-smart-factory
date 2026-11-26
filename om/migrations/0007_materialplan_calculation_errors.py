from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('om', '0006_material_planning')]

    operations = [
        migrations.AddField(
            model_name='materialplan',
            name='calculation_errors',
            field=models.JSONField(default=None, null=True),
        ),
    ]
