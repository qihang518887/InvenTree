"""Stockroom staff boundaries through the native user and group APIs."""

import os
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from rest_framework.test import APIClient

from stock.bottle_permissions import can_use_bottles
from users.stockroom_members import ROLES


@override_settings(STOCKROOM_PROFILE=True)
class StockroomDelegationTest(TestCase):
    """Exercise the mobile client's full PUT payload, not only partial updates."""

    def test_delegated_accounts(self):
        password = 'Test-only-8TZp!w3r'
        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD=password):
            call_command('initstockroom', '--native-admin')
        api = APIClient()
        lead = User.objects.get(username='stockroom-manager')
        admin = lead.groups.get()
        ordinary = Group.objects.get(name=ROLES['borrower'])
        maintainer = Group.objects.get(name=ROLES['maintainer'])
        me = reverse('api-user-me') + '?roles=true'
        users = reverse('api-user-list')
        api.force_authenticate(lead)
        self.assertIs(api.get(me).data['stockroom_lead'], True)
        groups = api.get('/api/user/group/?role_detail=true&limit=100').data
        available = groups['results'] if isinstance(groups, dict) else groups
        self.assertIn(admin.pk, [g['pk'] for g in available if any(
            r['name'] == 'admin' and r['can_view'] for r in g['roles']
        )])
        senior = User.objects.create_user('delegated')
        senior_url = reverse('api-user-detail', args=[senior.pk])
        promotion = {'username': senior.username, 'first_name': '', 'last_name': '',
                     'is_staff': True, 'group_ids': [admin.pk]}
        self.assertEqual(api.put(senior_url, promotion, format='json').status_code, 200)
        senior.refresh_from_db()
        api.force_authenticate(senior)
        flags = api.get(me).data
        self.assertIs(flags['stockroom_lead'], False)
        self.assertIs(flags['can_use_bottles'], bool(can_use_bottles(senior)))

        profile = {'username': 'new-member', 'first_name': '', 'last_name': ''}
        create = {**profile, 'password': password, 'group_ids': [admin.pk]}
        self.assertEqual(api.post(users, create, format='json').status_code, 403)
        create['group_ids'] = [ordinary.pk]
        response = api.post(users, create, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        member = User.objects.get(pk=response.data['pk'])
        url = reverse('api-user-detail', args=[member.pk])
        update = {**profile, 'group_ids': [maintainer.pk]}
        for active in (False, True):
            update['is_active'] = active
            response = api.put(url, update, format='json')
            self.assertEqual(response.status_code, 200, response.data)
            member.refresh_from_db()
            self.assertEqual(member.is_active, active)
            self.assertEqual(member.groups.get(), maintainer)

        update['group_ids'].append(admin.pk)
        self.assertEqual(api.put(url, update, format='json').status_code, 403)
        self.assertEqual(member.groups.get(), maintainer)
        rule = maintainer.rule_sets.get(name='admin')
        role_url = reverse('api-ruleset-detail', args=[rule.pk])
        self.assertEqual(api.patch(role_url, {'can_change': True}).status_code, 403)
        rule.refresh_from_db()
        self.assertFalse(rule.can_change)
        self.assertEqual(api.patch(senior_url, {'is_staff': False}).status_code, 403)
        api.force_authenticate(lead)
        demotion = {**promotion, 'is_staff': False, 'group_ids': [ordinary.pk]}
        self.assertEqual(api.put(senior_url, demotion, format='json').status_code, 200)
        senior.refresh_from_db()
        self.assertFalse(senior.is_staff)
        self.assertEqual(senior.groups.get(), ordinary)
        api.force_authenticate(User.objects.get(pk=senior.pk))
        self.assertEqual(api.post(users, create, format='json').status_code, 403)
        self.assertTrue(api.get(me).data['can_use_bottles'])
