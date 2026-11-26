"""Damage state changes preserve inventory and keep the location blocked."""
from django.db import transaction
from .models import AsrsLocationDamage, Location


@transaction.atomic
def set_location_damage(location_id, damaged, reason='', *, library=None):
    if type(damaged) is not bool or not isinstance(reason, str) or len(reason) > 256:
        raise ValueError('损坏状态或原因无效')
    location = Location.objects.select_for_update().get(pk=location_id)
    if not location.library or (library is not None and location.library != library):
        raise ValueError('请选择已归属立库的真实库位')
    if damaged:
        AsrsLocationDamage.objects.update_or_create(location=location, defaults={'reason': reason.strip()})
        if location.status != 'locked':
            location.status = 'locked'
            location.save(update_fields=['status'])
    else:
        AsrsLocationDamage.objects.filter(location=location).delete()
    return location


@transaction.atomic
def set_location_lock(location_id, locked, *, library):
    if type(locked) is not bool:
        raise ValueError('锁定状态无效')
    location = Location.objects.select_for_update().get(pk=location_id)
    if not location.library or location.library != library:
        raise ValueError('库位归属已变化，请刷新后重试')
    if not locked and AsrsLocationDamage.objects.filter(location=location).exists():
        raise ValueError('请先清除损坏状态，再解除锁定')
    location.status = 'locked' if locked else 'free'
    location.save(update_fields=['status'])
    return location
