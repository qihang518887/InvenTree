"""Stockroom provisioning and account boundary regression tests."""

import os
from unittest.mock import patch

from django.contrib.auth import authenticate, get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from rest_framework.test import APIClient

from common.settings import get_global_setting, set_global_setting
from InvenTree.auth_overrides import password_reset_enabled, registration_enabled


@override_settings(STOCKROOM_PROFILE=True)
class StockroomAccountsTest(TestCase):
    def setUp(self):
        self.order_settings = {
            'BUILDORDER_ENABLED': True,
            'PURCHASEORDER_ENABLED': False,
            'SALESORDER_ENABLED': True,
            'RETURNORDER_ENABLED': False,
            'TRANSFERORDER_ENABLED': True,
        }
        for key, value in self.order_settings.items():
            set_global_setting(key, value)
        self.password = 'Local-test-3-Au8x7z!'
        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD=self.password):
            call_command('initstockroom')
        self.users = get_user_model().objects
        self.manager = self.users.get(username='stockroom-manager')
        self.api = APIClient()

    def test_business_admin_and_repeat(self):
        manager = self.manager
        self.assertFalse(manager.is_staff or manager.is_superuser)
        for perm in ('part.add_part', 'stock.change_stockitem', 'company.add_company', 'report.view_labeltemplate'):
            self.assertTrue(manager.has_perm(perm), perm)
        for perm in ('auth.change_user', 'auth.change_group', 'order.add_purchaseorder', 'stock.delete_stockitem'):
            self.assertFalse(manager.has_perm(perm), perm)
        login = self.client.post(reverse('browser:account:login'), {'username': manager.username, 'password': self.password}, content_type='application/json')
        self.assertEqual(login.status_code, 200, login.content)
        identity = self.client.get('/api/user/me/', {'roles': 'true'})
        self.assertEqual(identity.status_code, 200)
        data = identity.json()
        self.assertEqual(data['username'], manager.username)
        self.assertIn('change', data['permissions']['stockitem'])
        self.assertNotIn('stockroom_members', data['permissions'])
        self.assertNotIn('change', data['permissions'].get('user', []))
        self.api.force_authenticate(manager)
        for key, value in self.order_settings.items():
            with self.subTest(setting=key):
                self.assertEqual(get_global_setting(key, cache=False), value)
                response = self.api.patch(
                    reverse('api-global-setting-detail', kwargs={'key': key}),
                    {'value': not value}, format='json',
                )
                self.assertEqual(response.status_code, 403)
                self.assertEqual(get_global_setting(key, cache=False), value)
        self.assertEqual(self.api.post(reverse('api-user-list'), {'username': 'unapproved'}).status_code, 403)
        self.assertTrue(get_global_setting('AUDIT_LOG_ENABLED', cache=False))
        for key, value in self.order_settings.items():
            set_global_setting(key, not value)
        call_command('initstockroom')
        for key, value in self.order_settings.items():
            self.assertEqual(get_global_setting(key, cache=False), not value, key)
        self.assertEqual(self.users.filter(username=manager.username).count(), 1)
        self.assertTrue(manager.check_password(self.password))

    def test_two_users_no_email(self):
        admin = self.users.create_superuser('test-operator', password=self.password)
        self.api.force_authenticate(self.manager)
        for username in ('test-stock-A', 'test-stock-B'):
            response = self.api.post(reverse('stockroom-members'), {'username': username, 'role': 'borrower', 'password': self.password}, format='json')
            self.assertEqual(response.status_code, 201, response.data)
            self.assertTrue(authenticate(username=username, password=self.password))
            self.assertEqual(self.users.get(username=username).email, '')
        user = self.users.get(username='test-stock-A')
        new_password = 'Changed-6A4-Stock!'
        endpoint = reverse('stockroom-member-detail', kwargs={'pk': user.pk})
        self.assertEqual(self.api.patch(endpoint, {'is_staff': True}, format='json').status_code, 400)
        for other in (admin, self.manager, self.users.create_user('legacy')):
            self.assertEqual(self.api.patch(reverse('stockroom-member-detail', kwargs={'pk': other.pk}), {'role': 'reader'}, format='json').status_code, 404)
        response = self.api.patch(endpoint, {'role': 'reader', 'password': new_password}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(authenticate(username=user.username, password=new_password))
        self.api.force_authenticate(self.users.get(pk=user.pk))
        self.assertEqual(self.api.get(reverse('stockroom-members')).status_code, 403)
        self.assertFalse(self.users.get(pk=user.pk).has_perm('stock.change_stockitem'))
        self.assertTrue(self.users.get(pk=user.pk).has_perm('company.view_company'))
        set_global_setting('LOGIN_ENABLE_PWD_FORGOT', False)
        self.assertFalse(password_reset_enabled())
        set_global_setting('LOGIN_ENABLE_PWD_FORGOT', True)
        self.assertTrue(password_reset_enabled())
        set_global_setting('LOGIN_ENABLE_REG', False)
        self.assertFalse(registration_enabled())
        set_global_setting('LOGIN_ENABLE_REG', True)
        self.assertTrue(registration_enabled())

    @override_settings(ACCOUNT_SIGNUP_FIELDS=['username*', 'email', 'password1*', 'password2*'])
    def test_signup_opt_in(self):
        url = reverse('browser:account:signup')
        data = {'username': 'independent-member', 'password': self.password}
        set_global_setting('LOGIN_ENABLE_REG', False)
        self.assertNotEqual(self.client.post(url, data, content_type='application/json').status_code, 200)
        self.assertFalse(self.users.filter(username=data['username']).exists())
        set_global_setting('LOGIN_ENABLE_REG', True)
        response = self.client.post(url, data, content_type='application/json')
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(self.users.get(username=data['username']).check_password(self.password))
        self.assertFalse(self.users.get(username=data['username']).groups.exists())
