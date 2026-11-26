from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import DictItem, DictType


class DictionaryAnchorTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.client.force_authenticate(get_user_model().objects.create_superuser('dict_anchor_admin', password='unused'))
        self.uom, _ = DictType.objects.get_or_create(code='uom', defaults={'name': '单位'})
        self.category, _ = DictType.objects.get_or_create(code='product_category', defaults={'name': '分类'})
        self.other, _ = DictType.objects.get_or_create(code='anchor_test_other', defaults={'name': '其他'})

    def test_protected_anchors_reject_changed_code_or_type_and_preserve_data(self):
        for kind in (self.uom, self.category):
            item = DictItem.objects.create(dict_type=kind, code='anchor_test', label='原名称')
            url = f'/api/v1/common/dict-items/{item.pk}/'
            for body in ({'code': 'changed', 'label': '新名称'}, {'dict_type': self.other.pk, 'label': '新名称'}):
                with self.subTest(kind=kind.code, body=body):
                    self.assertEqual(self.client.patch(url, body, format='json').status_code, 400)
                    item.refresh_from_db()
                    self.assertEqual((item.code, item.dict_type_id, item.label), ('anchor_test', kind.pk, '原名称'))

    def test_unchanged_anchor_and_display_update_allowed(self):
        item = DictItem.objects.create(dict_type=self.uom, code='anchor_same', label='原名称')
        response = self.client.patch(f'/api/v1/common/dict-items/{item.pk}/', {'code': item.code, 'dict_type': self.uom.pk, 'label': '新名称'}, format='json')
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.label, '新名称')

    def test_other_dictionary_existing_behavior_retained(self):
        item = DictItem.objects.create(dict_type=self.other, code='anchor_old', label='原名称')
        response = self.client.patch(f'/api/v1/common/dict-items/{item.pk}/', {'code':'anchor_new'}, format='json')
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.code, 'anchor_new')
