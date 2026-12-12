"""Stockroom contract for the native audit log, using test-only records."""

import os
from datetime import timedelta
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from audit.models import AuditLogEntry
from audit.tasks import delete_old_audit_entries
from common.settings import get_global_setting, set_global_setting
from InvenTree.unit_test import stock_events
from part.models import Part
from stock.models import StockItem, StockLocation
from users.stockroom_members import ROLES


@override_settings(STOCKROOM_PROFILE=True)
class BottleAuditTest(TestCase):
    def setUp(self):
        set_global_setting('AUDIT_LOG_DELETE_OLD_ENTRIES', True)
        self.addCleanup(set_global_setting, 'AUDIT_LOG_DELETE_OLD_ENTRIES', False)
        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD='Test-only-8TZp!w3r'):
            call_command('initstockroom', '--native-admin')
        self.manager = User.objects.get(username='stockroom-manager')
        self.member = User.objects.create_user('original-borrower')
        self.member.groups.add(Group.objects.get(name=ROLES['borrower']))
        self.api = APIClient()
        self.api.force_authenticate(self.member)
        self.shelf = StockLocation.objects.create(name='Original shelf')
        self.part = Part.objects.create(name='Original reagent', trackable=True)
        self.item = StockItem.objects.create(
            part=self.part, location=self.shelf, serial='721', quantity=1
        )
        self.url = f'/api/stock/{self.item.pk}/'

    def test_loan_history(self):
        target = StockLocation.objects.create(name='Second shelf')
        original_pk = self.shelf.pk
        self.assertEqual(self.api.post(self.url + 'checkout/').status_code, 204)
        event = stock_events(self.item).last()
        self.api.force_authenticate(self.manager)
        redirect = self.url + 'loan-return-location/'
        self.assertEqual(self.api.post(redirect, {'location': target.pk}).status_code, 204)
        correction = stock_events(self.item).last()
        self.assertNotEqual(event.pk, correction.pk)
        self.api.force_authenticate(self.member)
        self.assertEqual(self.api.post(self.url + 'checkin/').status_code, 204)
        checkin = stock_events(self.item).last()
        self.assertEqual(checkin.changes_dict['location'], [None, target.pk])
        self.assertEqual(checkin.additional_data['deltas']['shelf_after']['pk'], target.pk)

        self.member.username = 'former-borrower'
        self.member.is_active = False
        self.member.save()
        self.part.name = 'Renamed reagent'
        self.part.save()
        target.name = 'Renamed shelf'
        target.save()
        self.shelf.delete()

        self.api.force_authenticate(self.manager)
        detail = reverse('api-audit-log-detail', kwargs={'pk': event.pk})
        data = self.api.get(detail).data
        self.assertEqual(data['actor'], self.member.pk)
        self.assertEqual(data['actor_username'], 'original-borrower')
        self.assertEqual(str(data['object_pk']), str(self.item.pk))
        self.assertIn('Original reagent', data['object_repr'])
        self.assertIn('#721', data['object_repr'])
        self.assertTrue(data['timestamp'])
        self.assertEqual(data['changes']['location'], [original_pk, None])
        self.assertIn('Original shelf', data['deltas']['shelf_before']['str'])
        correction.refresh_from_db()
        self.assertEqual(correction.changes_dict['loan_return_location'], [original_pk, target.pk])
        refs = correction.additional_data['deltas']
        self.assertIn('Original shelf', refs['return_shelf_before']['str'])
        self.assertIn('Second shelf', refs['return_shelf_after']['str'])

    def test_retention_and_read_only_access(self):
        self.assertTrue(get_global_setting('AUDIT_LOG_ENABLED'))
        self.assertFalse(get_global_setting('AUDIT_LOG_DELETE_OLD_ENTRIES'))
        self.assertEqual(self.api.post(self.url + 'checkout/').status_code, 204)
        event = stock_events(self.item).last()
        self.assertEqual(self.api.post(self.url + 'checkin/').status_code, 204)
        # Age an intermediate event: summary-only retention must not pass this test.
        AuditLogEntry.objects.filter(pk=event.pk).update(timestamp=timezone.now() - timedelta(days=800))
        delete_old_audit_entries()
        event.refresh_from_db()
        detail = reverse('api-audit-log-detail', kwargs={'pk': event.pk})
        root = User.objects.create_user('audit-root', is_staff=True, is_superuser=True)
        for actor in (self.member, self.manager, root):
            self.api.force_authenticate(actor)
            self.assertEqual(self.api.get(detail).status_code, 200)
            self.assertEqual(self.api.patch(detail, {'notes': 'rewrite'}).status_code, 405)
            self.assertEqual(self.api.delete(detail).status_code, 405)
        model_admin = admin.site._registry[AuditLogEntry]
        request = RequestFactory().get('/admin/')
        request.user = root
        request.resolver_match = None
        self.assertFalse(model_admin.has_change_permission(request, event))
        self.assertFalse(model_admin.has_delete_permission(request, event))

    def test_rollback_after_audit_write(self):
        events = stock_events(self.item)
        before = events.count()
        save = StockItem.save

        def fail_after_save(item, *args, **kwargs):
            save(item, *args, **kwargs)
            self.assertEqual(events.count(), before + 1)
            raise ValidationError('Abort after the native event is written')

        with patch.object(StockItem, 'save', fail_after_save):
            response = self.api.post(self.url + 'checkout/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('Abort after', str(response.data))
        self.item.refresh_from_db()
        self.assertEqual(self.item.location_id, self.shelf.pk)
        self.assertIsNone(self.item.loaned_to_id)
        self.assertEqual(events.count(), before)
