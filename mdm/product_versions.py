"""Product revisions and production plans."""

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import BasePermission, IsAuthenticated
from rest_framework.response import Response

from common.api import DenyReadonlyRoleWrites
from common.scope import scoped
from .models import (BomHeader, BomStatus, OrgUnit, ProcessRoute, Product,
                     ProductRevision, ProductionPlan, ProductionPlanBom)


class MaterialPermission(BasePermission):
    """Use the existing material permissions, never grant new access by role name."""
    def has_permission(self, request, view):
        action = {"GET": "view", "HEAD": "view", "OPTIONS": "view",
                  "POST": "add", "PUT": "change", "PATCH": "change",
                  "DELETE": "delete"}.get(request.method)
        if getattr(view, "action", "") == "confirm":
            action = "change"
        return bool(action and request.user.has_perm("mdm.%s_product" % action))


class ProductRevisionSerializer(serializers.ModelSerializer):
    product_code = serializers.CharField(source="product.code", read_only=True)
    product_name = serializers.CharField(source="product.name", read_only=True)

    class Meta:
        model = ProductRevision
        fields = ("id", "product", "product_code", "product_name", "version",
                  "specification", "remark")

    def get_fields(self):
        fields = super().get_fields()
        fields["product"].queryset = scoped(Product)
        if self.instance is not None:
            fields["product"].read_only = True
            fields["version"].read_only = True
        return fields


class ProductionPlanSerializer(serializers.ModelSerializer):
    revision_version = serializers.CharField(source="revision.version", read_only=True)
    product_code = serializers.CharField(source="revision.product.code", read_only=True)
    bom_code = serializers.CharField(source="bom.code", read_only=True)
    bom_version = serializers.CharField(source="bom.version", read_only=True)
    route_code = serializers.CharField(source="route.code", read_only=True)
    route_version = serializers.CharField(source="route.version", read_only=True)
    state_display = serializers.CharField(source="get_state_display", read_only=True)
    #: 工厂名（只读出参），前端下拉要显示"哪个工厂"，只给 id 不够。
    plant_name = serializers.CharField(source="plant.name", read_only=True,
                                       allow_null=True, default=None)

    class Meta:
        model = ProductionPlan
        fields = ("id", "revision", "revision_version", "product_code", "code", "name",
                  "bom", "bom_code", "bom_version", "route", "route_code", "route_version",
                  # 工厂（2026-11-24 统一叫法）：同一产品的不同工厂可各建一个方案，
                  # 组合不同 BOM/路线。留空 = 不限工厂。
                  "plant", "plant_name", "remark",
                  "state", "state_display", "confirmed_at")
        read_only_fields = ("state", "confirmed_at")

    def get_fields(self):
        fields = super().get_fields()
        products = scoped(Product)
        fields["revision"].queryset = ProductRevision.objects.filter(product__in=products)
        fields["bom"].queryset = BomHeader.objects.filter(product__in=products)
        fields["route"].queryset = ProcessRoute.objects.filter(product__in=products)
        # 工厂下拉只列 kind=site（工厂层级）；limit_choices_to 之外的兜底在模型 clean()
        fields["plant"].queryset = OrgUnit.objects.filter(kind="site")
        if self.instance is not None:
            fields["code"].read_only = True
        return fields

    def validate(self, attrs):
        revision = attrs.get("revision", getattr(self.instance, "revision", None))
        bom = attrs.get("bom", getattr(self.instance, "bom", None))
        route = attrs.get("route", getattr(self.instance, "route", None))
        if revision and ((bom and bom.product_id != revision.product_id) or
                         (route and route.product_id != revision.product_id)):
            raise serializers.ValidationError("产品版本、BOM 和工艺路线必须属于同一物料。")
        return attrs


class ProductRevisionViewSet(viewsets.ModelViewSet):
    serializer_class = ProductRevisionSerializer
    permission_classes = (IsAuthenticated, DenyReadonlyRoleWrites, MaterialPermission)

    def perform_update(self, serializer):
        if serializer.instance.production_plans.filter(state="confirmed").exists():
            raise serializers.ValidationError("该版本已用于确认的生产方案，请新建版本后修改。")
        serializer.save()

    def get_queryset(self):
        qs = ProductRevision.objects.filter(product__in=scoped(Product)).select_related("product")
        product = self.request.query_params.get("product")
        return qs.filter(product_id=product) if product and product.isdecimal() else qs.none() if product else qs


class ProductionPlanViewSet(viewsets.ModelViewSet):
    serializer_class = ProductionPlanSerializer
    permission_classes = (IsAuthenticated, DenyReadonlyRoleWrites, MaterialPermission)

    def perform_update(self, serializer):
        if serializer.instance.state == "confirmed":
            raise serializers.ValidationError("已确认的生产方案不能直接修改，请新建方案。")
        serializer.save()

    def perform_destroy(self, instance):
        if instance.state == "confirmed":
            raise serializers.ValidationError("已确认的生产方案不能删除。")
        instance.delete()

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        from .production_plan import collect_plan_boms, plan_fingerprints

        with transaction.atomic():
            visible = self.get_object()
            plan = self.get_queryset().select_for_update().get(pk=visible.pk)
            if plan.state != "draft":
                raise serializers.ValidationError("该方案已确认。")
            bom = BomHeader.objects.select_for_update().get(pk=plan.bom_id)
            route = ProcessRoute.objects.select_for_update().get(pk=plan.route_id)
            revision = ProductRevision.objects.select_for_update().select_related("product").get(pk=plan.revision_id)
            plan.bom, plan.route, plan.revision = bom, route, revision
            plan.full_clean()
            if bom.status != BomStatus.AUDITED:
                raise serializers.ValidationError("请先审核所选 BOM。")
            steps = list(route.steps.order_by("seq", "pk"))
            if not route.is_active or not steps:
                raise serializers.ValidationError("请选择已启用且已登记工序的路线。")
            try:
                selections = collect_plan_boms(plan)
            except ValueError as e:
                raise serializers.ValidationError(str(e)) from e
            if plan.bom_selections.exists():
                raise serializers.ValidationError("方案已有 BOM 记录，请重新建立方案。")
            revision_fingerprint, bom_fingerprint, route_fingerprint, _ = plan_fingerprints(plan)
            plan.state = "confirmed"; plan.confirmed_at = timezone.now(); plan.confirmed_by = request.user
            plan.revision_fingerprint = revision_fingerprint
            plan.bom_fingerprint = bom_fingerprint; plan.route_fingerprint = route_fingerprint
            plan.save()
            ProductionPlanBom.objects.bulk_create([
                ProductionPlanBom(plan=plan, product_id=product_id, bom=header, fingerprint=fingerprint)
                for product_id, (header, fingerprint) in selections.items()])
        return Response(self.get_serializer(plan).data)

    def get_queryset(self):
        qs = ProductionPlan.objects.filter(revision__product__in=scoped(Product)).select_related(
            "revision__product", "bom", "route")
        revision = self.request.query_params.get("revision")
        product = self.request.query_params.get("product")
        state = self.request.query_params.get("state")
        if revision:
            qs = qs.filter(revision_id=revision) if revision.isdecimal() else qs.none()
        if product:
            qs = qs.filter(revision__product_id=product) if product.isdecimal() else qs.none()
        if state:
            qs = qs.filter(state=state)
        return qs
