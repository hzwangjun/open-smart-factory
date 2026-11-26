from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('wms', '0028_asrs_rack_slot_layout')]
    operations = [migrations.CreateModel(
        name='AsrsLocationDamage',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('reason', models.CharField(blank=True, default='', max_length=256)),
            ('updated_at', models.DateTimeField(auto_now=True)),
            ('location', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                related_name='asrs_damage', to='wms.location')),
        ],
    )]
