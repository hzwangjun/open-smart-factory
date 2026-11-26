from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.conf import settings
from django.urls import resolve
from rest_framework.test import APIRequestFactory, force_authenticate

from common.tests import as_workshops
from mdm.models import Bom, BomHeader, ProcessRoute, ProcessStep, Product, ProductRevision, ProductionPlan
from mdm.product_versions import (ProductRevisionSerializer, ProductionPlanSerializer,
                                  ProductRevisionViewSet, ProductionPlanViewSet)


class ProductRevisionModelTests(TestCase):
    def setUp(self):
        self.product = Product.objects.create(code="REV-P", name="演示物料", product_type="semi")
        self.other = Product.objects.create(code="REV-Q", name="演示物料二", product_type="semi")
        self.revision = ProductRevision.objects.create(product=self.product, version="V1")
        self.bom = BomHeader.objects.create(product=self.product, code="REV-BOM", version="V1")
        self.route = ProcessRoute.objects.create(product=self.product, code="REV-ROUTE", name="演示路线")

    def test_revision_is_unique_per_material(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProductRevision.objects.create(product=self.product, version="V1")
        ProductRevision.objects.create(product=self.other, version="V1")

    def test_plan_accepts_matching_material(self):
        plan = ProductionPlan(revision=self.revision, code="REV-PLAN", name="演示方案",
                              bom=self.bom, route=self.route)
        plan.full_clean()

    def test_plan_rejects_bom_and_route_from_another_material(self):
        bom = BomHeader.objects.create(product=self.other, code="REV-BOM-Q", version="V1")
        route = ProcessRoute.objects.create(product=self.other, code="REV-ROUTE-Q", name="演示路线二")
        plan = ProductionPlan(revision=self.revision, code="REV-PLAN", name="演示方案",
                              bom=bom, route=route)
        with self.assertRaises(ValidationError) as caught:
            plan.full_clean()
        self.assertEqual(set(caught.exception.message_dict), {"bom", "route"})
        with self.assertRaises(ValidationError):
            plan.save()
        self.assertFalse(ProductionPlan.objects.filter(code="REV-PLAN").exists())

    # ---------- 工厂（Plant，2026-11-24 术语统一；原叫"生产基地"）----------
    def test_plan_accepts_site_as_plant(self):
        from mdm.models import OrgUnit
        site = OrgUnit.objects.create(code="S-PLANT", name="演示工厂", kind="site")
        plan = ProductionPlan(revision=self.revision, code="PLANT-PLAN", name="演示方案",
                              bom=self.bom, route=self.route, plant=site)
        plan.full_clean()
        plan.save()
        self.assertEqual(plan.plant.kind, "site")

    def test_plan_rejects_non_site_plant(self):
        """部门/车间不能当工厂 —— 选错层级会让"这套 BOM 在哪投产"挂到错误的组织节点。"""
        from mdm.models import OrgUnit
        site = OrgUnit.objects.create(code="S-P2", name="演示工厂2", kind="site")
        dept = OrgUnit.objects.create(code="D-P2", name="演示部门", kind="dept", parent=site)
        plan = ProductionPlan(revision=self.revision, code="BAD-PLANT", name="演示方案",
                              bom=self.bom, route=self.route, plant=dept)
        with self.assertRaises(ValidationError) as caught:
            plan.full_clean()
        self.assertIn("plant", caught.exception.message_dict)

    def test_confirmed_plan_cannot_change_plant(self):
        """已确认方案换工厂 = 改投产口径，必须拦（与换 BOM/路线同级）。"""
        from mdm.models import OrgUnit
        a = OrgUnit.objects.create(code="S-A", name="厂A", kind="site")
        b = OrgUnit.objects.create(code="S-B", name="厂B", kind="site")
        plan = ProductionPlan.objects.create(
            revision=self.revision, code="LOCK-PLANT", name="演示方案",
            bom=self.bom, route=self.route, plant=a, state="confirmed")
        plan.plant = b
        with self.assertRaises(ValidationError):
            plan.save()


class ProductRevisionApiTests(ProductRevisionModelTests):
    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create_superuser("revision-admin", "", "test")
        self.factory = APIRequestFactory()

    def prepare_bom(self):
        root = Bom.objects.create(product=self.product, header=self.bom, quantity=1, unit=self.product.unit)
        Bom.objects.create(product=self.product, header=self.bom, parent=root,
                           material_code="DEMO-RAW", material_name="演示原料", quantity=1, unit="kg")

    def call(self, view, method, data=None, user=None, pk=None):
        method_name = method.lower()
        request = getattr(self.factory, method_name)("/", data or {}, format="json")
        force_authenticate(request, user=user or self.admin)
        actions = {"get": "retrieve" if pk else "list", "post": "create",
                   "patch": "partial_update", "delete": "destroy"}
        return view.as_view({method_name: actions[method_name]})(request, **({"pk": pk} if pk else {}))

    def test_create_and_read_plan_contract(self):
        payload = {"revision": self.revision.pk, "code": "API-PLAN", "name": "演示方案",
                   "bom": self.bom.pk, "route": self.route.pk}
        response = self.call(ProductionPlanViewSet, "POST", payload)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["product_code"], self.product.code)
        self.assertEqual(response.data["bom_version"], self.bom.version)
        response = self.call(ProductionPlanViewSet, "GET", {"revision": self.revision.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["count"], 1)

    def test_different_material_is_rejected(self):
        route = ProcessRoute.objects.create(product=self.other, code="OTHER-ROUTE", name="演示路线")
        response = self.call(ProductionPlanViewSet, "POST", {
            "revision": self.revision.pk, "code": "BAD-PLAN", "name": "演示方案",
            "bom": self.bom.pk, "route": route.pk})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(ProductionPlan.objects.filter(code="BAD-PLAN").exists())

    def test_scope_blocks_read_and_reference(self):
        self.product.workshop = "fabric"; self.product.save()
        self.other.workshop = "bag"; self.other.save()
        with as_workshops({"bag"}):
            response = self.call(ProductRevisionViewSet, "GET")
            self.assertEqual(response.data["count"], 0)
            response = self.call(ProductRevisionViewSet, "POST", {
                "product": self.product.pk, "version": "V2"})
            self.assertEqual(response.status_code, 400)

    def test_user_without_material_permission_cannot_read_or_write(self):
        user = get_user_model().objects.create_user("revision-no-perm", password="test")
        self.assertEqual(self.call(ProductRevisionViewSet, "GET", user=user).status_code, 403)
        self.assertEqual(self.call(ProductRevisionViewSet, "POST", {
            "product": self.product.pk, "version": "V2"}, user=user).status_code, 403)

    def test_revision_identity_is_read_only_after_creation(self):
        response = self.call(ProductRevisionViewSet, "PATCH", {
            "product": self.other.pk, "version": "V2", "specification": "演示要求"}, pk=self.revision.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.revision.refresh_from_db()
        self.assertEqual((self.revision.product_id, self.revision.version), (self.product.pk, "V1"))
        self.assertEqual(self.revision.specification, "演示要求")

    def test_contract_fields_and_routes_match_implementation(self):
        contract = (settings.BASE_DIR / "docs" / "manufacturing_terminology.md").read_text(encoding="utf-8")
        for path, serializer in (("/api/v1/mdm/product-revisions/", ProductRevisionSerializer),
                                 ("/api/v1/mdm/production-plans/", ProductionPlanSerializer)):
            self.assertTrue(path in contract, f"术语契约缺少接口 {path}")
            self.assertIsNotNone(resolve(path).func)
            for field in serializer().fields:
                self.assertTrue(f"`{field}`" in contract, f"术语契约缺少字段 {field}")

    def test_plan_confirmation_and_reference_protection(self):
        from mdm.views import _require_editable_route
        from rest_framework.exceptions import ValidationError as ApiValidationError

        plan = ProductionPlan.objects.create(revision=self.revision, code="CHECK-PLAN", name="演示方案",
                                             bom=self.bom, route=self.route)
        view = ProductionPlanViewSet.as_view({"post": "confirm"})
        def confirm(user):
            request = self.factory.post("/", {}, format="json")
            force_authenticate(request, user=user)
            return view(request, pk=plan.pk)

        self.assertEqual(confirm(self.admin).status_code, 400, "未审核 BOM 不能确认")
        self.prepare_bom(); self.bom.audit("demo")
        self.assertEqual(confirm(self.admin).status_code, 400, "无工序路线不能确认")
        ProcessStep.objects.create(route=self.route, seq=1, name="演示工序")
        response = confirm(self.admin)
        self.assertEqual(response.status_code, 200, response.data)
        plan.refresh_from_db()
        self.assertEqual(plan.state, "confirmed")
        self.assertTrue(plan.revision_fingerprint and plan.bom_fingerprint and plan.route_fingerprint and plan.confirmed_at)
        self.assertEqual(self.call(ProductionPlanViewSet, "PATCH", {"name": "变更"}, pk=plan.pk).status_code, 400)
        self.assertEqual(self.call(ProductionPlanViewSet, "DELETE", pk=plan.pk).status_code, 400)
        self.assertEqual(self.call(ProductRevisionViewSet, "PATCH", {"specification": "变更"}, pk=self.revision.pk).status_code, 400)
        with self.assertRaises(ValueError):
            self.bom.revoke_audit("demo")
        with self.assertRaises(ApiValidationError):
            _require_editable_route(self.route)

    def test_confirmed_plan_detects_reference_drift_before_use(self):
        from mdm.production_plan import require_usable_plan
        self.prepare_bom(); self.bom.audit("demo")
        step = ProcessStep.objects.create(route=self.route, seq=1, name="演示工序")
        plan = ProductionPlan.objects.create(revision=self.revision, code="DRIFT-PLAN", name="演示方案",
                                             bom=self.bom, route=self.route)
        request = self.factory.post("/", {}, format="json")
        force_authenticate(request, user=self.admin)
        self.assertEqual(ProductionPlanViewSet.as_view({"post": "confirm"})(request, pk=plan.pk).status_code, 200)
        self.assertEqual(require_usable_plan(plan.pk, self.product.pk).pk, plan.pk)
        with self.assertRaises(ValueError):
            require_usable_plan(plan.pk, self.other.pk)
        for model, pk, field, changed, original in (
            (ProductRevision, self.revision.pk, "specification", "新要求", ""),
            (BomHeader, self.bom.pk, "name", "已更改", ""),
            (ProcessStep, step.pk, "name", "已更改", "演示工序"),
        ):
            model.objects.filter(pk=pk).update(**{field: changed})
            with self.assertRaises(ValueError, msg=f"{field} 变更必须拒绝旧确认"):
                require_usable_plan(plan.pk, self.product.pk)
            model.objects.filter(pk=pk).update(**{field: original})
        ProductionPlan.objects.filter(pk=plan.pk).update(revision_fingerprint="")
        with self.assertRaises(ValueError, msg="历史确认缺少指纹时不能猜测"):
            require_usable_plan(plan.pk, self.product.pk)

    def test_confirm_requires_change_permission(self):
        from django.contrib.auth.models import Permission
        user = get_user_model().objects.create_user("revision-add-only", password="test")
        user.user_permissions.add(Permission.objects.get(content_type__app_label="mdm", codename="add_product"))
        plan = ProductionPlan.objects.create(revision=self.revision, code="PERM-PLAN", name="演示方案",
                                             bom=self.bom, route=self.route)
        request = self.factory.post("/", {}, format="json")
        force_authenticate(request, user=user)
        response = ProductionPlanViewSet.as_view({"post": "confirm"})(request, pk=plan.pk)
        self.assertEqual(response.status_code, 403)

    def test_confirm_freezes_intermediate_bom_when_default_changes(self):
        from mdm.production_plan import require_usable_plan
        root = Bom.objects.create(product=self.product, header=self.bom, quantity=1, unit=self.product.unit)
        Bom.objects.create(product=self.product, header=self.bom, parent=root,
                           material=self.other, quantity=1, unit=self.other.unit)
        self.bom.audit("demo")
        old = BomHeader.objects.create(product=self.other, code="CHILD-OLD", version="V1")
        child_root = Bom.objects.create(product=self.other, header=old, quantity=1, unit=self.other.unit)
        Bom.objects.create(product=self.other, header=old, parent=child_root,
                           material_code="DEMO-RAW", material_name="演示原料", quantity=2, unit="kg")
        old.audit("demo"); old.set_default()
        newer = BomHeader.objects.create(product=self.other, code="CHILD-NEW", version="V2")
        newer.audit("demo")
        ProcessStep.objects.create(route=self.route, seq=1, name="演示工序")
        plan = ProductionPlan.objects.create(revision=self.revision, code="TREE-PLAN", name="演示方案",
                                             bom=self.bom, route=self.route)
        request = self.factory.post("/", {}, format="json"); force_authenticate(request, user=self.admin)
        response = ProductionPlanViewSet.as_view({"post": "confirm"})(request, pk=plan.pk)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(plan.bom_selections.get(product=self.other).bom_id, old.pk)
        newer.set_default()
        self.assertEqual(require_usable_plan(plan.pk, self.product.pk).pk, plan.pk)
        with self.assertRaises(ValueError):
            old.revoke_audit("demo")
        Bom.objects.filter(pk=child_root.pk).update(quantity=3)
        with self.assertRaises(ValueError):
            require_usable_plan(plan.pk, self.product.pk)

    def test_confirm_rejects_missing_intermediate_bom(self):
        root = Bom.objects.create(product=self.product, header=self.bom, quantity=1, unit=self.product.unit)
        Bom.objects.create(product=self.product, header=self.bom, parent=root,
                           material=self.other, quantity=1, unit=self.other.unit)
        self.bom.audit("demo")
        ProcessStep.objects.create(route=self.route, seq=1, name="演示工序")
        plan = ProductionPlan.objects.create(revision=self.revision, code="MISSING-PLAN", name="演示方案",
                                             bom=self.bom, route=self.route)
        request = self.factory.post("/", {}, format="json"); force_authenticate(request, user=self.admin)
        response = ProductionPlanViewSet.as_view({"post": "confirm"})(request, pk=plan.pk)
        self.assertEqual(response.status_code, 400)
        plan.refresh_from_db()
        self.assertEqual(plan.state, "draft")
        self.assertFalse(plan.bom_selections.exists())

    def test_confirm_rejects_empty_bom_without_partial_freeze(self):
        self.bom.audit("demo")
        ProcessStep.objects.create(route=self.route, seq=1, name="演示工序")
        plan = ProductionPlan.objects.create(revision=self.revision, code="EMPTY-PLAN", name="演示方案",
                                             bom=self.bom, route=self.route)
        request = self.factory.post("/", {}, format="json")
        force_authenticate(request, user=self.admin)
        response = ProductionPlanViewSet.as_view({"post": "confirm"})(request, pk=plan.pk)
        self.assertEqual(response.status_code, 400)
        plan.refresh_from_db()
        self.assertEqual(plan.state, "draft")
        self.assertFalse(plan.bom_selections.exists())
