from django.dispatch import Signal

# Business modules ask registered consumers whether a zone is still referenced.
zone_has_external_references = Signal()
