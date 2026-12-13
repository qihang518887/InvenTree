"""Verify library grants with provisioned users rather than superuser fixtures."""

import os
from base64 import b64encode
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient

from InvenTree.unit_test import stock_events
from part.models import Part
from stock.bottle_permissions import BORROW
from stock.models import StockItem, StockLocation
from users.stockroom_members import ROLES
from users.tasks import update_group_roles


@skipUnlessDBFeature('has_select_for_update')
@override_settings(STOCKROOM_PROFILE=True)
class BottleReceiptRaceTest(TransactionTestCase):
    def test_same_suggestion_across_both_endpoints(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        from django.db import connections

        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD='Test-only-8TZp!w3r'):
            call_command('initstockroom', '--native-admin')
        member = User.objects.create_user('receiving-member')
        member.groups.add(Group.objects.get(name=ROLES['borrower']))
        lead = User.objects.get(username='stockroom-manager')
        part = Part.objects.create(name='Race', IPN='RACE_500', trackable=True)
        shelf = StockLocation.objects.create(name='Shelf')
        barrier = Barrier(2, timeout=15)

        def submit(user, path):
            try:
                api = APIClient()
                api.force_authenticate(user)
                serial = api.get(f'/api/part/{part.pk}/serial-numbers/').data['next']
                barrier.wait()
                response = api.post(path, {
                    'part': part.pk, 'serial_numbers': serial, 'quantity': 1,
                    'location': shelf.pk, 'batch': user.username,
                }, format='json')
                return serial, response.status_code, user
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(submit, member, '/api/stock/receive-bottles/')
            second = pool.submit(submit, lead, '/api/stock/')
            results = [first.result(), second.result()]
        self.assertEqual(results[0][0], results[1][0])
        self.assertCountEqual([r[1] for r in results], [201, 400])
        winner = next(user for _, status, user in results if status == 201)
        item = StockItem.objects.get(part=part)
        self.assertEqual(item.serial, results[0][0])
        self.assertEqual(item.batch, winner.username)
        self.assertEqual(stock_events(item).get().actor_id, winner.pk)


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

    def test_inactive_borrower_handover(self):
        lead = User.objects.get(username='stockroom-manager')
        senior = User.objects.create_user('senior', is_staff=True)
        senior.groups.set(lead.groups.all())
        part = Part.objects.create(name='Handover', trackable=True)
        shelf = StockLocation.objects.create(name='Return shelf')
        items = []
        for i in range(3):
            item = StockItem.objects.create(part=part, quantity=1, serial=str(i + 1), location=shelf)
            items.append(item)
            url = f'/api/stock/{item.pk}/'
            self.assertEqual(self.api.post(url + 'checkout/').status_code, 204)
            for action in ('open', 'exhaust')[:i]:
                self.assertEqual(self.api.post(url + 'bottle/', {'action': action}).status_code, 204)

        self.member.groups.clear()
        self.api.force_authenticate(User.objects.get(pk=self.member.pk))
        self.assertEqual(self.api.post(url + 'checkin/').status_code, 403)
        self.api.force_authenticate(lead)
        data = {'inactive_borrower': self.member.pk, 'expected_location': shelf.pk}
        self.assertEqual(self.api.post(url + 'checkin/', data, format='json').status_code, 403)
        self.member.is_active = False
        self.member.save()
        self.assertFalse(self.api.get(f'/api/user/{self.member.pk}/').data['is_active'])
        for i, item in enumerate(items):
            checkin = f'/api/stock/{item.pk}/checkin/'
            before = stock_events(item).count()
            self.api.force_authenticate(senior)
            self.assertEqual(self.api.post(checkin, data, format='json').status_code, 403)
            self.api.force_authenticate(lead)
            for invalid in ({}, {**data, 'inactive_borrower': senior.pk}, {**data, 'expected_location': -1}):
                self.assertEqual(self.api.post(checkin, invalid, format='json').status_code, 403)
            self.assertEqual(stock_events(item).count(), before)
            self.assertEqual(self.api.post(checkin, data, format='json').status_code, 204)
            item.refresh_from_db()
            self.assertIsNone(item.loaned_to_id)
            self.assertIsNone(item.loan_return_location_id)
            self.assertEqual(item.location_id, shelf.pk)
            self.assertEqual(bool(item.opened_at), i > 0)
            self.assertEqual(bool(item.empty_returned_at), i == 2)
            self.assertFalse(item.bottle_archived_at)
            event = stock_events(item).last()
            self.assertEqual(event.actor_id, lead.pk)
            self.assertIn(self.member.username, event.notes)
            self.assertIn('停用', event.notes)
            self.assertEqual(self.api.post(checkin, data, format='json').status_code, 400)
            self.assertEqual(stock_events(item).count(), before + 1)

    def test_receipt_retry_and_overlapping_batch(self):
        """An uncertain result must be reconciled with the exact original serial."""
        part = Part.objects.create(name='Retry', IPN='LAB_500', trackable=True)
        shelf = StockLocation.objects.create(name='Shelf')
        serial = 'LAB_500_0002'
        payload = {'part': part.pk, 'serial_numbers': serial, 'quantity': 1,
                   'location': shelf.pk, 'batch': 'original'}
        receive = '/api/stock/receive-bottles/'
        self.assertEqual(self.api.post(receive, payload, format='json').status_code, 201)
        item = StockItem.objects.get(part=part)
        events = stock_events(item).count()
        self.assertGreater(events, 0)
        for batch in ('original', 'different'):
            retry = self.api.post(receive, {**payload, 'batch': batch}, format='json')
            self.assertEqual(retry.status_code, 400)
        page = self.api.get('/api/stock/', {'serial': serial, 'part': part.pk, 'limit': 2}).data
        rows = page['results'] if isinstance(page, dict) else page
        self.assertEqual([(r['part'], r['serial'], r['batch']) for r in rows],
                         [(part.pk, serial, 'original')])
        self.api.force_authenticate(User.objects.get(username='stockroom-manager'))
        batch = {**payload, 'quantity': 3, 'serial_numbers': 'LAB_500_0001'}
        self.assertEqual(self.api.post('/api/stock/', batch, format='json').status_code, 400)
        self.assertEqual(StockItem.objects.get(part=part), item)
        self.assertEqual(stock_events(item).count(), events)
        batch['serial_numbers'] = 'LAB_500_0003'
        response = self.api.post('/api/stock/', batch, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.api.post('/api/stock/', batch, format='json').status_code, 400)
        self.assertEqual(StockItem.objects.filter(part=part).count(), 4)

    def test_member_batch_receipt(self):
        part = Part.objects.create(name='Member batch', IPN='lab_ar_500', trackable=True)
        shelf = StockLocation.objects.create(name='Shelf')
        receive = '/api/stock/receive-bottles/'
        payload = {'part': part.pk, 'location': shelf.pk, 'quantity': 6,
                   'serial_numbers': 'lab_ar_500_0001', 'batch': 'A'}

        def submit(**changes):
            return self.api.post(receive, {**payload, **changes}, format='json')

        self.assertEqual(self.api.post('/api/stock/', payload, format='json').status_code, 403)
        self.assertEqual(submit(status=10).status_code, 400)
        for invalid in (0, -1, 1.5, True, '1e2', 101):
            self.assertEqual(submit(quantity=invalid).status_code, 400)
        no_serial = {k: v for k, v in payload.items() if k != 'serial_numbers'}
        self.assertEqual(self.api.post(receive, no_serial, format='json').status_code, 400)
        for invalid in ('', ' ', None, 'other_0001', 'lab_ar_500_0001+', '1-6', '1,2,3,4,5,6', ['1']):
            self.assertEqual(submit(serial_numbers=invalid).status_code, 400)
        self.assertFalse(StockItem.objects.filter(part=part).exists())

        for start in (1, 7):
            first = self.api.get(f'/api/part/{part.pk}/serial-numbers/').data['next']
            self.assertEqual(first, f'lab_ar_500_{start:04d}')
            response = submit(serial_numbers=first)
            self.assertEqual(response.status_code, 201, response.data)
            self.assertCountEqual(
                [(row['part'], row['serial']) for row in response.data],
                [(part.pk, f'lab_ar_500_{i:04d}') for i in range(start, start + 6)],
            )
            self.assertEqual(submit(serial_numbers=first).status_code, 400)
        self.assertEqual(part.get_next_serial_number(), 'lab_ar_500_0013')
        items = StockItem.objects.filter(part=part).order_by('serial')
        self.assertEqual(list(items.values_list('serial', 'quantity', 'location_id', 'batch')),
                         [(f'lab_ar_500_{i:04d}', 1, shelf.pk, 'A') for i in range(1, 13)])
        for item in items:
            self.assertTrue(stock_events(item).filter(actor_username=self.member.username).exists())
        self.assertEqual(submit(quantity=1, serial_numbers='lab_ar_500_0015').status_code, 201)
        self.assertEqual(submit(serial_numbers='lab_ar_500_0013').status_code, 400)
        self.assertEqual(StockItem.objects.filter(part=part).count(), 13)
        self.assertEqual(submit(quantity=100, serial_numbers='lab_ar_500_0016').status_code, 201)
        self.assertEqual(StockItem.objects.filter(part=part, quantity=1).count(), 113)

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
        self.assertNotEqual(self.api.get(f'/api/part/{part.pk}/serial-numbers/').data['next'], serial)
        self.assertEqual(post('/api/stock/', payload).status_code, 400)
        self.assertEqual(StockItem.objects.get(part=part).pk, item.pk)
        reader = User.objects.create_user('reader')
        reader.groups.add(Group.objects.get(name=ROLES['reader']))
        self.api.force_authenticate(reader)
        self.assertEqual(post(receive, payload).status_code, 403)
        self.assertEqual(post(url + 'checkout/', {}).status_code, 403)
