"""Exercise category bindings and visibility precedence using native parameters."""

from os import environ
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, override_settings

from rest_framework.test import APIClient

from common.models import ParameterTemplate
from part.models import Part, PartCategory, PartCategoryParameterTemplate
from users.models import UserProfile
from users.stockroom_members import ROLES


@override_settings(STOCKROOM_PROFILE=True)
class DisplayTests(TestCase):
    def setUp(self):
        with patch.dict(environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD=uuid4().hex):
            call_command('initstockroom', '--native-admin')
        self.api = APIClient(HTTP_HOST='localhost')
        self.login('maintainer')
        self.root = PartCategory.objects.create(name='Methanol', metadata={'stockroom_code': 'me'})
        self.grade = PartCategory.objects.create(name='AR', parent=self.root)
        self.spec = Part.objects.create(name='500ml', category=self.grade, trackable=True)
        self.template = ParameterTemplate.objects.create(name='CAS')
        self.parent_url = f'/api/part/category/{self.root.pk}/display/'
        self.child_url = f'/api/part/category/{self.grade.pk}/display/'
        self.part_url = f'/api/part/{self.spec.pk}/display/'

    def login(self, role):
        user = User.objects.create_user(f'display-{role}')
        UserProfile.objects.get_or_create(user=user)
        user.groups.add(Group.objects.get(name=ROLES[role]))
        self.api.force_authenticate(user)

    def save(self, url, value, mode, local=True):
        body = {'fields': [dict(id=self.template.pk, value=value, local=local, mode=mode)]}
        result = self.api.put(url, body, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        return result.data['fields'][0]

    def read(self):
        r = self.api.get(self.part_url)
        self.assertEqual(r.status_code, 200, r.data)
        return r.data['fields'][0]

    def test_follows_parent_until_overridden(self):
        self.save(self.parent_url, 'A', 'show')
        self.root.refresh_from_db()
        self.assertEqual(self.root.metadata['stockroom_code'], 'me')
        self.assertTrue(self.read()['visible'])
        self.assertIsNone(self.read()['parameter'])
        self.save(self.child_url, 'A', 'hide', local=False)
        self.assertFalse(PartCategoryParameterTemplate.objects.filter(category=self.grade).exists())
        self.save(self.parent_url, 'B', 'show')
        field = self.read()
        self.assertEqual((field['value'], field['source'], field['modeSource']), ('B', 'Methanol', 'AR'))
        self.assertFalse(field['visible'])
        local = self.save(self.child_url, 'C', 'inherit')
        self.assertEqual((local['parentValue'], local['modeSource']), ('B', 'Methanol'))
        self.assertTrue(self.read()['visible'])
        self.spec.copy_category_parameters(self.grade)
        self.save(self.child_url, 'D', 'hide')
        field = self.read()
        self.assertEqual(field['value'], 'C')
        self.assertIsNotNone(field['parameter'])
        self.assertFalse(field['visible'])

    def test_legacy_flag_and_permissions(self):
        r = self.api.post('/api/parameter/', {
            'model_type': 'part', 'model_id': self.spec.pk, 'template': self.template.pk,
            'data': 'actual',
        }, format='json')
        self.assertEqual(r.status_code, 201, r.data)
        meta = self.api.put(f"/api/metadata/parameter/{r.data['pk']}/", {
            'metadata': {'scan_display': True},
        }, format='json')
        self.assertEqual(meta.status_code, 200, meta.data)
        self.assertTrue(self.read()['visible'])
        self.save(self.parent_url, 'default', 'hide')
        self.assertFalse(self.read()['visible'])
        self.save(self.parent_url, 'default', 'inherit')
        self.login('borrower')
        self.assertTrue(self.read()['visible'])
        self.assertEqual(self.api.put(self.parent_url, {'fields': []}, format='json').status_code, 403)

    def test_maintainer_creates_only_part_fields(self):
        self.assertTrue(self.api.get(self.parent_url).data['can_create'])
        result = self.api.post(self.parent_url, {
            'name': 'Purity', 'model_type': 'stockitem', 'enabled': False,
        }, format='json')
        self.assertEqual(result.status_code, 201, result.data)
        self.template = ParameterTemplate.objects.get(pk=result.data['pk'])
        self.assertEqual(self.template.model_type.model_class(), Part)
        self.assertTrue(self.template.enabled)
        self.save(self.parent_url, '99%', 'show')
        self.assertTrue(self.read()['visible'])
        self.login('borrower')
        self.assertFalse(self.api.get(self.parent_url).data['can_create'])
        self.assertEqual(self.api.post(self.parent_url, {'name':'Other'}, format='json').status_code, 403)

    def test_atomic_save(self):
        self.save(self.parent_url, 'A', 'show')
        fields = [dict(id=pk, value='B', local=True, mode='hide') for pk in (self.template.pk, 999999)]
        self.assertEqual(self.api.put(self.parent_url, {'fields': fields}, format='json').status_code, 400)
        self.assertEqual(self.read()['value'], 'A')
        self.assertTrue(self.read()['visible'])

    def test_unbind_does_not_delete_values(self):
        self.save(self.parent_url, 'A', 'hide')
        self.save(self.child_url, 'B', 'show')
        self.spec.copy_category_parameters(self.grade)
        result = self.api.put(self.child_url, {'fields': []}, format='json')
        self.assertEqual(result.status_code, 200, result.data)
        field = result.data['fields'][0]
        self.assertEqual((field['value'], field['source'], field['local']), ('A', 'Methanol', False))
        self.assertFalse(self.read()['visible'])
        self.assertEqual(self.read()['value'], 'B')
        self.assertEqual(self.api.put(self.parent_url, {'fields': []}, format='json').status_code, 200)
        self.assertIsNone(self.read()['source'])
        self.assertEqual(self.read()['value'], 'B')
        self.assertTrue(ParameterTemplate.objects.filter(pk=self.template.pk).exists())
