"""Exercise native part edits and the restricted empty-catalog deletion flow."""

import os
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, override_settings

from rest_framework.test import APIClient

from audit.models import AuditLogEntry
from part.models import Part, PartCategory
from stock.models import StockItem
from users.models import UserProfile
from users.stockroom_members import ROLES


@override_settings(STOCKROOM_PROFILE=True)
class StockroomFolderTests(TestCase):
    def setUp(self):
        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD=uuid4().hex):
            call_command('initstockroom', '--native-admin')
        self.api = APIClient(HTTP_HOST='localhost')
        self.login('maintainer')
        self.category = PartCategory.objects.create(name='Catalog', metadata={'stockroom_code': 'test'})
        self.template = Part.objects.create(
            name='Template', category=self.category, IPN='test_tpl', is_template=True
        )
        self.spec = Part.objects.create(
            name='Spec', category=self.category, variant_of=self.template, revision='B',
            IPN='test_tpl_ar_500', trackable=True,
        )
        self.category_url = f'/api/part/category/{self.category.pk}/'
        self.template_url = f'/api/part/{self.template.pk}/?empty_template=1'
        self.spec_url = f'/api/part/{self.spec.pk}/?empty_spec=1'

    def login(self, role):
        user = User.objects.create_user(f'folder-{role}')
        UserProfile.objects.get_or_create(user=user)
        user.groups.add(Group.objects.get(name=ROLES[role]))
        self.api.force_authenticate(user)

    def test_correct_unused_catalog(self):
        for part in (self.template, self.spec):
            original = part.IPN, part.revision, part.category_id, part.variant_of_id, part.trackable
            data = dict(name=f'Edited {part.name}', description='New', IPN=part.IPN, revision=part.revision)
            self.assertEqual(self.api.put(f'/api/part/{part.pk}/', data, format='json').status_code, 200)
            part.refresh_from_db()
            self.assertEqual((part.name, part.description), (data['name'], 'New'))
            self.assertEqual((part.IPN, part.revision, part.category_id, part.variant_of_id, part.trackable), original)
        self.assertEqual(self.api.delete(self.template_url).status_code, 400)
        self.assertEqual(self.api.delete(self.category_url).status_code, 400)
        self.assertEqual(self.api.delete(f'/api/part/{self.spec.pk}/').status_code, 403)
        self.assertEqual(self.api.delete(self.spec_url).status_code, 204)
        self.assertEqual(self.api.delete(self.template_url).status_code, 204)
        self.assertEqual(self.api.delete(self.category_url).status_code, 204)
        self.assertTrue(AuditLogEntry.objects.filter(
            content_type__model='part', object_pk=str(self.spec.pk), action=AuditLogEntry.Action.DELETE
        ).exists())

    def test_shelf_storage_switch(self):
        from stock.models import StockLocation

        shelf = StockLocation.objects.create(name='Shelf', structural=True)
        url = f'/api/stock/location/{shelf.pk}/'
        data = {'name': shelf.name, 'parent': None, 'description': '', 'structural': False}
        self.assertEqual(self.api.put(url, data, format='json').status_code, 200)
        shelf.refresh_from_db()
        self.assertFalse(shelf.structural)
        data['structural'] = True
        bottle = StockItem.objects.create(part=self.spec, serial='test_0001', quantity=1, location=shelf)
        self.assertEqual(self.api.put(url, data, format='json').status_code, 400)
        StockItem.objects.filter(pk=bottle.pk).update(location=None, loan_return_location=shelf)
        self.assertEqual(self.api.put(url, data, format='json').status_code, 400)
        StockItem.objects.filter(pk=bottle.pk).update(loan_return_location=None)
        self.assertEqual(self.api.put(url, data, format='json').status_code, 200)

    def test_parameters_do_not_block_empty_spec(self):
        from common.models import Parameter, ParameterTemplate

        field = ParameterTemplate.objects.create(name='QA field')
        result = self.api.post('/api/parameter/', {
            'model_type': 'part', 'model_id': self.spec.pk, 'template': field.pk, 'data': 'QA',
        }, format='json')
        self.assertEqual(result.status_code, 201)
        self.assertEqual(self.api.delete(self.spec_url).status_code, 204)
        self.assertFalse(Parameter.objects.filter(pk=result.data['pk']).exists())
        self.assertTrue(ParameterTemplate.objects.filter(pk=field.pk).exists())

    def test_stock_history_survives_removal(self):
        item = StockItem.objects.create(part=self.spec, quantity=1, serial='test_tpl_ar_500_0001')
        self.assertEqual(self.api.delete(self.spec_url).status_code, 400)
        item.delete(ignore_serial_check=True)
        self.assertEqual(self.api.delete(self.spec_url).status_code, 400)
        self.spec.refresh_from_db()
        self.assertTrue(self.spec.active)
        # Simulate a historical record removed outside the stockroom endpoints.
        self.spec.active = False
        self.spec.save()
        self.spec.delete()
        self.assertEqual(self.api.delete(self.template_url).status_code, 204)
        self.assertEqual(self.api.delete(self.category_url).status_code, 400)

    def test_borrower_cannot_remove_empty_spec(self):
        self.login('borrower')
        self.assertEqual(self.api.delete(self.spec_url).status_code, 403)
        self.assertTrue(Part.objects.filter(pk=self.spec.pk, active=True).exists())
