from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('wms', '0027_asrs_rack_type')]
    operations = [
        migrations.CreateModel(
            name='AsrsRackSlotLayout',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('excluded_slots', models.JSONField(default=list)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('rack', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                               related_name='slot_layout', to='wms.asrsrackconfig')),
            ],
        ),
    ]
