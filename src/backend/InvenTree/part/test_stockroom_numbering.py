"""Build a stockroom from empty business data through the same APIs as both clients."""

import os
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import TestCase, override_settings

from rest_framework.test import APIClient

from common.settings import set_global_setting
from part.models import Part, PartCategory
from stock.models import StockItem


@override_settings(STOCKROOM_PROFILE=True)
class NumberingTest(TestCase):
    def setUp(self):
        with patch.dict(os.environ, INVENTREE_STOCKROOM_INITIAL_PASSWORD='Test-only-8TZp!w3r'):
            call_command('initstockroom', '--native-admin')
        self.api = APIClient()
        self.api.force_authenticate(User.objects.get(username='stockroom-manager'))

    def post(self, url, status=201, **data):
        result = self.api.post('/api/' + url + '/', data, format='json')
        self.assertEqual(result.status_code, status, result.data)
        return result.data

    def test_create_and_receive(self):
        root = self.post('part/category', name='有机溶剂', stockroom_code='YJ')
        group = self.post('part/category', name='醇类', parent=root['pk'], stockroom_code='cl')
        detail = self.api.get(f"/api/part/category/{group['pk']}/").data
        self.assertEqual(detail['stockroom_prefix'], 'yj_cl')
        template = self.post('part', name='甲醇', IPN='CH4O', is_template=True, category=group['pk'])
        self.assertEqual(template['IPN'], 'yj_cl_ch4o')
        spec = dict(name='甲醇', trackable=True, variant_of=template['pk'], category=group['pk'])
        single_segment = self.post('part', IPN='500', **spec)
        self.assertEqual(single_segment['IPN'], 'yj_cl_ch4o_500')
        large = self.post('part', IPN='AR_500', **spec)
        small = self.post('part', IPN='ar_100', **spec)
        self.assertEqual(large['IPN'], 'yj_cl_ch4o_ar_500')
        self.post('part', 400, IPN='ar_500', **spec)
        shelf = self.post('stock/location', name='一号柜')

        def next_serial(part):
            return self.api.get(f"/api/part/{part['pk']}/serial-numbers/").data['next']

        for start in (1, 7):
            serial = next_serial(large)
            self.assertEqual(serial, f'yj_cl_ch4o_ar_500_{start:04d}')
            self.post('stock', part=large['pk'], serial_numbers=serial, quantity=6, location=shelf['pk'])
        self.assertCountEqual(StockItem.objects.values_list('serial', flat=True),
                              [f'yj_cl_ch4o_ar_500_{i:04d}' for i in range(1, 13)])
        self.assertEqual(next_serial(large), 'yj_cl_ch4o_ar_500_0013')
        self.assertEqual(next_serial(small), 'yj_cl_ch4o_ar_100_0001')
        other = self.post('part', name='乙醇', IPN='etoh', is_template=True, category=group['pk'])
        second = self.post('part', name='乙醇', IPN='ar_500', trackable=True, variant_of=other['pk'])
        self.assertEqual(next_serial(second), 'yj_cl_etoh_ar_500_0001')
        response = self.api.patch(f"/api/part/{large['pk']}/", {'IPN': 'new'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(next_serial(large), 'yj_cl_ch4o_ar_500_0013')

    def test_required_codes_and_legacy(self):
        url = 'part/category'
        self.post(url, 400, name='缺码')
        for invalid in ('  ', 'a_b', '甲'):
            self.post(url, 400, name='非法', stockroom_code=invalid)
        root = self.post(url, name='一级', stockroom_code='aa')
        self.post(url, 400, name='重复', stockroom_code='AA')
        self.post(url, 400, name='未填', parent=root['pk'])
        self.post('part', 400, name='未填', category=root['pk'])
        self.post('part', 400, name='过长', IPN='x' * 93, category=root['pk'])
        legacy = PartCategory.objects.create(name='旧分类', metadata={'other': 1})
        self.post(url, 400, name='缺上级', parent=legacy.pk, stockroom_code='bb')
        path = f'/api/part/category/{legacy.pk}/'
        self.assertEqual(self.api.patch(path, {'stockroom_code': 'cc'}, format='json').status_code, 200)
        self.assertEqual(self.api.patch(path, {'stockroom_code': 'dd'}, format='json').status_code, 400)
        legacy.refresh_from_db()
        self.assertEqual(legacy.metadata, {'other': 1, 'stockroom_code': 'cc'})
        Part.objects.create(name='旧试剂', IPN='cc-bb')
        self.post('part', 400, name='冲突', IPN='bb', category=legacy.pk)
        set_global_setting('STOCK_BOTTLE_WORKSPACE', False)
        self.addCleanup(set_global_setting, 'STOCK_BOTTLE_WORKSPACE', True)
        self.post(url, name='Native category')
        self.assertEqual(self.post('part', name='Native', IPN='AB-CD')['IPN'], 'AB-CD')
