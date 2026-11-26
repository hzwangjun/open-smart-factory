from django.db import migrations


def classify_existing(apps, schema_editor):
    System = apps.get_model('openplatform', 'NorthboundSystem')
    Source = apps.get_model('openplatform', 'IotSource')
    System.objects.update(business_direction='unclassified')
    ids = Source.objects.exclude(system_id=None).values_list('system_id', flat=True)
    System.objects.filter(pk__in=ids).update(business_direction='south')


class Migration(migrations.Migration):
    dependencies = [('openplatform', '0012_northboundsystem_business_direction')]
    operations = [migrations.RunPython(classify_existing, migrations.RunPython.noop)]
