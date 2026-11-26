from django.dispatch import receiver
from common.signals import zone_has_external_references
from .models import TwinSceneDraft


@receiver(zone_has_external_references, dispatch_uid='twin.scene_zone_reference')
def scene_uses_zone(sender, *, zone, **kwargs):
    for doc in TwinSceneDraft.objects.values_list('document', flat=True):
        if isinstance(doc, dict) and any(
            isinstance(node, dict) and node.get('zone_ref') == zone.pk
            for node in doc.get('nodes', [])
        ):
            return True
    return False
