from django.contrib.auth.models import Group, Permission, User
from django.test import TestCase
from rest_framework.test import APIClient
from common.models import DictItem, DictType

class DictionaryActionPermissionTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user('dict_actor', password='test-pass')
        self.client.force_authenticate(self.user)
        self.kind = DictType.objects.create(code='perm_kind', name='测试字典')
        self.other = DictType.objects.create(code='perm_other', name='其他字典')
        self.item = DictItem.objects.create(dict_type=self.kind, code='item', label='原值')
        self.item_url = f'/api/v1/common/dict-items/{self.item.pk}/'
        self.kind_url = f'/api/v1/common/dict-types/{self.kind.pk}/'

    def grant(self, *codes):
        self.user.user_permissions.add(*Permission.objects.filter(content_type__app_label='common', codename__in=codes))
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_authenticate(self.user)

    def test_unprivileged_writes_denied_and_unchanged(self):
        requests = [(self.client.post, '/api/v1/common/dict-types/', {'code':'bad','name':'bad'}),
            (self.client.patch, self.kind_url, {'name':'bad'}),
            (self.client.delete, self.kind_url, None),
            (self.client.post, '/api/v1/common/dict-items/', {'dict_type':self.kind.pk,'code':'bad','label':'bad'}),
            (self.client.patch, self.item_url, {'label':'bad'}),
            (self.client.delete, self.item_url, None)]
        for method, url, body in requests:
            with self.subTest(url=url, method=method.__name__):
                r = method(url, body, format='json') if body is not None else method(url)
                self.assertEqual(r.status_code, 403)
        self.kind.refresh_from_db(); self.item.refresh_from_db()
        self.assertEqual(self.kind.name, '测试字典'); self.assertEqual(self.item.label, '原值')
        self.assertFalse(DictItem.objects.filter(code='bad').exists())

    def test_public_reads_remain_available(self):
        for url in ('/api/v1/common/dict-types/', '/api/v1/common/dict-items/', '/api/v1/common/dict/perm_kind/'):
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_action_permissions_are_separate(self):
        self.grant('add_dictitem')
        self.assertEqual(self.client.post('/api/v1/common/dict-items/', {'dict_type':self.kind.pk,'code':'added','label':'新增'}, format='json').status_code, 201)
        self.assertEqual(self.client.patch(self.item_url, {'label':'不可修改'}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(self.item_url).status_code, 403)
        self.grant('change_dictitem')
        self.assertEqual(self.client.patch(self.item_url, {'dict_type':self.other.pk, 'label':'已移动'}, format='json').status_code, 200)
        self.assertEqual(self.client.delete(self.item_url).status_code, 403)
        self.grant('delete_dictitem')
        self.assertEqual(self.client.delete(self.item_url).status_code, 204)

    def test_type_actions_are_separate(self):
        self.grant('add_dicttype')
        r = self.client.post('/api/v1/common/dict-types/', {'code':'type_add','name':'新字典'}, format='json')
        self.assertEqual(r.status_code, 201)
        self.assertEqual(self.client.patch(self.kind_url, {'name':'不可修改'}, format='json').status_code, 403)
        self.grant('change_dicttype')
        self.assertEqual(self.client.patch(self.kind_url, {'name':'已修改'}, format='json').status_code, 200)
        self.assertEqual(self.client.delete(self.kind_url).status_code, 403)
        self.grant('delete_dicttype')
        self.assertEqual(self.client.delete(f"/api/v1/common/dict-types/{r.json()['id']}/").status_code, 204)

    def test_readonly_cannot_write_even_with_permission(self):
        self.user.groups.add(Group.objects.create(name='只读访客'))
        self.grant('change_dictitem')
        self.assertEqual(self.client.patch(self.item_url, {'label':'bad'}, format='json').status_code, 403)
        self.item.refresh_from_db(); self.assertEqual(self.item.label, '原值')

    def test_protected_source_type_cannot_move(self):
        kind, _ = DictType.objects.get_or_create(code='uom', defaults={'name':'单位'})
        item = DictItem.objects.create(dict_type=kind, code='test_anchor', label='测试单位')
        self.grant('change_dictitem')
        r = self.client.patch(f'/api/v1/common/dict-items/{item.pk}/', {'dict_type':self.other.pk}, format='json')
        self.assertEqual(r.status_code, 400)
        item.refresh_from_db(); self.assertEqual(item.dict_type_id, kind.pk)
