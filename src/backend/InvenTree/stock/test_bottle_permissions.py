"""Verify library grants with provisioned users rather than superuser fixtures."""

import os
from base64 import b64encode
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from InvenTree.unit_test import stock_events
from part.models import Part
from stock.bottle_permissions import BORROW
from stock.models import StockItem, StockLocation
from users.stockroom_members import ROLES
from users.tasks import update_group_roles


@override_settings(STOCKROOM_PROFILE=True)
class BottlePermissionsTest(TestCase):
    def setUp(self):
        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD='Test-only-8TZp!w3r'):
            call_command('initstockroom', '--native-admin')
        self.api = APIClient()
        self.group = Group.objects.get(name=ROLES['borrower'])
        self.member = User.objects.create_user('stock-member')
        self.member.groups.add(self.group)
        self.api.force_authenticate(self.member)

    def test_upgrade(self):
        group = self.group
        group.permissions.remove(group.permissions.get(codename=BORROW))
        rule = group.rule_sets.get(name='stock')
        rule.can_change = True
        rule.save()
        update_group_roles(group)
        self.assertTrue(group.permissions.filter(codename='change_stockitem').exists())
        for _ in range(2):
            call_command('initstockroom', '--upgrade-borrowers')
        update_group_roles(group)
        rule.refresh_from_db()
        self.assertFalse(rule.can_change)
        self.assertFalse(group.permissions.filter(codename='change_stockitem').exists())
        self.assertTrue(self.member.has_perm('stock.borrow_stockitem'))

    def test_member_receipt_loan_and_maintenance(self):
        def post(url, data):
            return self.api.post(url, data, format='json')

        password = 'Test-only-M3mb3r!'
        self.member.set_password(password)
        self.member.save()
        self.api = APIClient()
        credentials = b64encode(f'{self.member.username}:{password}'.encode()).decode()
        response = self.api.get('/api/user/me/token/?name=weapp-member',
                                HTTP_AUTHORIZATION=f'Basic {credentials}')
        self.assertEqual(response.status_code, 200)
        self.api.credentials(HTTP_AUTHORIZATION='Token ' + response.data['token'])
        part = Part.objects.create(name='Test package', IPN='TEST_500', trackable=True)
        shelf = StockLocation.objects.create(name='Shelf A')
        other = StockLocation.objects.create(name='Shelf B')
        flags = self.api.get('/api/user/me/?roles=true').data
        self.assertTrue(flags['can_use_bottles'])
        self.assertNotIn('change', flags['permissions']['stockitem'])
        serial = self.api.get(f'/api/part/{part.pk}/serial-numbers/').data['next']
        receive = '/api/stock/receive-bottles/'
        payload = {'part': part.pk, 'serial_numbers': serial, 'quantity': 1,
                   'location': shelf.pk, 'batch': 'A'}
        self.assertEqual(post('/api/stock/', payload).status_code, 403)
        self.assertEqual(post(receive, {**payload, 'status': 10}).status_code, 400)
        response = post(receive, payload)
        self.assertEqual(response.status_code, 201, response.data)
        item = StockItem.objects.get(part=part)
        url = f'/api/stock/{item.pk}/'
        transfer = {'location': other.pk, 'items': [{'pk': item.pk, 'quantity': 1}]}
        self.assertEqual(post('/api/stock/transfer/', transfer).status_code, 403)
        for field, value in [('serial', 'other'), ('quantity', 2), ('status', 50)]:
            self.assertEqual(self.api.patch(url, {field: value}, format='json').status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.location, shelf)
        self.assertEqual(item.serial, serial)
        self.assertEqual(post(url + 'checkout/', {}).status_code, 204)
        count = stock_events(item).count()
        redirect = url + 'loan-return-location/'
        self.assertEqual(post(redirect, {'location': other.pk}).status_code, 403)
        self.assertEqual(stock_events(item).count(), count)
        maintainer = User.objects.create_user('maintainer')
        maintainer.groups.add(Group.objects.get(name=ROLES['maintainer']))
        self.api.force_authenticate(maintainer)
        self.assertEqual(post(redirect, {'location': other.pk}).status_code, 204)
        self.api.force_authenticate(self.member)
        self.assertEqual(post(url + 'checkin/', {}).status_code, 204)
        item.refresh_from_db()
        self.assertEqual(item.location, other)
        self.api.force_authenticate(maintainer)
        transfer['location'] = shelf.pk
        self.assertIn(post('/api/stock/transfer/', transfer).status_code, (200, 201, 204))
        self.api.force_authenticate(self.member)
        self.assertEqual(post(url + 'checkout/', {}).status_code, 204)
        for action in ('open', 'exhaust'):
            self.assertEqual(post(url + 'bottle/', {'action': action}).status_code, 204)
        self.assertEqual(post(url + 'checkin/', {}).status_code, 204)
        count = stock_events(item).count()
        self.assertEqual(post(url + 'bottle/', {'action': 'archive'}).status_code, 403)
        self.assertEqual(stock_events(item).count(), count)
        self.api.force_authenticate(maintainer)
        self.assertEqual(post(url + 'bottle/', {'action': 'archive'}).status_code, 204)
        reader = User.objects.create_user('reader')
        reader.groups.add(Group.objects.get(name=ROLES['reader']))
        self.api.force_authenticate(reader)
        self.assertEqual(post(receive, payload).status_code, 403)
        self.assertEqual(post(url + 'checkout/', {}).status_code, 403)
