"""质检批次账本接口；入库与正式放行尚未接入。"""
from django.shortcuts import get_object_or_404
from rest_framework import serializers, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import scoped
from mes.models import DispatchList, QualityBatch, QualityBatchEvent
from mes.scoping import visible_work_orders
from mes import quality_batches


class BatchPermission(BasePermission):
    def has_permission(self, request, view):
        permission = "view_qualityrecord" if request.method in ("GET", "HEAD", "OPTIONS") else (
            "change_qualityrecord" if getattr(view, "action", "") in ("events", "sources", "revoke_source") else "add_qualityrecord")
        return request.user.has_perm("mes." + permission)


class EventSerializer(serializers.ModelSerializer):
    remaining_defect = serializers.SerializerMethodField()

    def get_remaining_defect(self, obj):
        if obj.kind == QualityBatchEvent.SCRAP:
            return None
        return obj.quantity - obj.good_qty - sum((child.quantity for child in obj.dispositions.all()), 0)

    class Meta:
        model = QualityBatchEvent
        fields = ["id", "kind", "parent", "quantity", "good_qty", "remaining_defect", "actor", "remark", "request_key", "created_at"]
        read_only_fields = fields


class BatchSerializer(serializers.ModelSerializer):
    events = EventSerializer(many=True, read_only=True)
    totals = serializers.SerializerMethodField()
    dispatch_no = serializers.CharField(source="dispatch.dispatch_no", read_only=True)
    wo_no = serializers.CharField(source="work_order.wo_no", read_only=True)

    class Meta:
        model = QualityBatch
        fields = ["id", "work_order", "wo_no", "dispatch", "dispatch_no", "batch_no", "quantity", "unit", "totals", "events"]
        read_only_fields = fields

    def get_totals(self, obj):
        return quality_batches.batch_totals(obj)


class BatchCreateSerializer(serializers.Serializer):
    work_order = serializers.IntegerField(min_value=1)
    dispatch = serializers.IntegerField(min_value=1)
    batch_no = serializers.CharField(max_length=64, trim_whitespace=True)
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    unit = serializers.CharField(max_length=16, trim_whitespace=True)


class EventCreateSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=QualityBatchEvent._meta.get_field("kind").choices)
    parent = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    quantity = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0)
    good_qty = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=0, default=0)
    remark = serializers.CharField(max_length=256, allow_blank=True, required=False, default="", trim_whitespace=True)
    request_key = serializers.CharField(max_length=64, trim_whitespace=True)


class QualityBatchViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = BatchSerializer
    permission_classes = [IsAuthenticated, DenyReadonlyRoleWrites, BatchPermission]

    def get_queryset(self):
        visible_dispatch = scoped(DispatchList, "workshop", shared=False)
        queryset = (QualityBatch.objects.filter(dispatch__in=visible_dispatch)
                    .select_related("work_order", "dispatch").prefetch_related("events__dispositions"))
        work_order = self.request.query_params.get("work_order")
        if work_order:
            queryset = queryset.filter(work_order_id=work_order) if work_order.isdigit() else queryset.none()
        dispatch = self.request.query_params.get("dispatch")
        if dispatch:
            queryset = queryset.filter(dispatch_id=dispatch) if dispatch.isdigit() else queryset.none()
        return queryset.order_by("-id")

    def create(self, request):
        data = BatchCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        wo = get_object_or_404(visible_work_orders(), pk=values["work_order"])
        dispatch = get_object_or_404(scoped(DispatchList, "workshop", shared=False), pk=values["dispatch"], work_order=wo)
        try:
            batch = quality_batches.create_batch(wo, dispatch, values["batch_no"], values["quantity"], values["unit"])
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(batch).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get", "post"])
    def sources(self, request, pk=None):
        target = self.get_object()
        visible = self.get_queryset().filter(work_order=target.work_order).exclude(pk=target.pk)
        if request.method == "POST":
            source_id = request.data.get("source")
            if not str(source_id or "").isdigit():
                return Response({"detail": "请选择来源批次。"}, status=400)
            source = get_object_or_404(visible, pk=int(source_id))
            try:
                link = quality_batches.link_batch_source(target, source, request.data.get("quantity"), request.user.username)
            except ValueError as exc:
                return Response({"detail": str(exc)}, status=400)
            return Response({"id": link.pk}, status=201)
        from django.db.models import Sum
        from mes.models import QualityBatchSource, ReportRecord
        candidates = []
        sources = list(visible.select_related("dispatch__step"))
        ids = [source.pk for source in sources]
        reported_by_batch = dict(ReportRecord.objects.filter(quality_batch_id__in=ids, reversed_at__isnull=True)
                                 .values_list("quality_batch_id").annotate(total=Sum("good_qty")))
        used_by_batch = dict(QualityBatchSource.objects.filter(source_id__in=ids, revoked_at__isnull=True)
                             .values_list("source_id").annotate(total=Sum("quantity")))
        linked_source_ids = set(QualityBatchSource.objects.filter(
            target=target, source_id__in=ids, revoked_at__isnull=True
        ).values_list("source_id", flat=True))
        for source in sources:
            if source.pk in linked_source_ids:
                continue
            if not quality_batches.is_upstream_batch(target.work_order, source, target):
                continue
            reported = reported_by_batch.get(source.pk) or 0
            used = used_by_batch.get(source.pk) or 0
            if reported > used:
                candidates.append({"id": source.pk, "batch_no": source.batch_no,
                    "dispatch_no": source.dispatch.dispatch_no, "unit": source.unit,
                    "available": str(reported - used)})
        links = target.source_links.filter(source__in=visible).select_related("source", "source__dispatch")
        return Response({"candidates": candidates, "links": [{"id": x.pk, "batch_no": x.source.batch_no,
            "dispatch_no": x.source.dispatch.dispatch_no, "quantity": str(x.quantity), "unit": x.source.unit,
            "revoked_at": x.revoked_at, "revoked_by": x.revoked_by, "revoke_reason": x.revoke_reason} for x in links]})

    @action(detail=True, methods=["post"], url_path=r"sources/(?P<link_id>[^/.]+)/revoke")
    def revoke_source(self, request, pk=None, link_id=None):
        from mes.models import QualityBatchSource
        target = self.get_object()
        if not str(link_id or "").isdigit():
            return Response({"detail": "来源记录无效。"}, status=400)
        visible = self.get_queryset().filter(work_order=target.work_order)
        link = get_object_or_404(QualityBatchSource.objects.select_related("target"), pk=int(link_id), target=target,
                                 source__in=visible)
        try:
            link, changed = quality_batches.revoke_batch_source(link, request.user.username, request.data.get("reason"))
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=400)
        return Response({"id": link.pk, "revoked": changed})

    @action(detail=True, methods=["post"])
    def events(self, request, pk=None):
        batch = self.get_object()
        data = EventCreateSerializer(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        parent_id = values.get("parent")
        parent = get_object_or_404(QualityBatchEvent, batch=batch, pk=parent_id) if parent_id else None
        try:
            event, created = quality_batches.record_event(batch, kind=values["kind"], quantity=values["quantity"],
                good_qty=values["good_qty"], parent=parent, request_key=values["request_key"], actor=request.user.username,
                remark=values["remark"])
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        batch = self.get_queryset().get(pk=batch.pk)
        return Response({"created": created, "event": EventSerializer(event).data, "batch": self.get_serializer(batch).data},
                        status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)
