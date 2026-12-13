"""API contract for direct stockroom packs and recursive category counts."""

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from rest_framework.test import APIClient

from common.settings import set_global_setting
from stock.models import StockItem, StockLocation


@override_settings(STOCKROOM_PROFILE=True)
class StockroomTreeTest(TestCase):
    def setUp(self):
        set_global_setting('STOCK_BOTTLE_WORKSPACE', True)
        self.user = User.objects.create_superuser(username='tree-staff')
        self.api = APIClient(HTTP_HOST='localhost')
        self.api.force_authenticate(self.user)

    def create(self, path, **kwargs):
        response = self.api.post('/api/' + path + '/', kwargs, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def summary(self, parent):
        response = self.api.get('/api/part/stockroom-summary/', {'parent': parent})
        self.assertEqual(response.status_code, 200, response.content[:200])
        return response.data

    def test_warehouse(self):
        root = self.create('part/category', name='甲醇', stockroom_code='ch4o')['pk']
        ar = self.create('part/category', name='分析纯', stockroom_code='ar', parent=root)['pk']
        hp = self.create('part/category', name='色谱纯', stockroom_code='hplc', parent=root)['pk']
        shelf = StockLocation.objects.create(name='A1')
        ids = []
        for category, grade, size, quantity in (
            (ar, 'ar', '100', 49), (ar, 'ar', '500', 50),
            (hp, 'hplc', '500', 81), (hp, 'hplc', '1000', 20),
        ):
            pack = self.create('part', name=f'{grade} {size}', category=category, IPN=size, trackable=True)
            ids.append(pack['pk'])
            self.assertEqual(pack['IPN'], f'ch4o_{grade}_{size}')
            self.create('stock', part=pack['pk'], location=shelf.pk, quantity=quantity,
                        serial_numbers=pack['IPN'] + '_0001')
        first = StockItem.objects.get(serial='ch4o_ar_100_0001')
        first.opened_at = timezone.now()
        first.loaned_to = self.user
        first.loan_return_location = shelf
        first.location = None
        first.save()
        self.assertEqual(self.summary(0)['categories'], [
            {'pk': root, 'total': 200, 'opened': 1, 'unopened': 199}
        ])
        tree = self.summary(root)
        self.assertEqual(tree['total'], 200)
        self.assertEqual(tree['parts'], [])
        self.assertEqual({c['pk']: c['total'] for c in tree['categories']}, {ar: 99, hp: 101})
        self.assertEqual({p['pk']: p['total'] for p in self.summary(ar)['parts']}, {ids[0]: 49, ids[1]: 50})
        pack_url = f'/api/stock/part/{ids[0]}/bottle-summary/'
        self.assertEqual(self.api.get(pack_url).data['total'], 99)
        first.exhausted_at = timezone.now()
        first.save()
        self.assertEqual(self.summary(0)['total'], 199)
        self.assertEqual(self.summary(ar)['total'], 98)
        self.assertEqual(self.api.get(pack_url).data['total'], 98)

    def test_mixed_old_and_new(self):
        group = self.create('part/category', name='Mixture', stockroom_code='mix')['pk']
        template = self.create('part', name='Old', is_template=True, category=group, IPN='old')
        old = self.create('part', name='Old 500', variant_of=template['pk'], trackable=True, IPN='ar_500')
        new = self.create('part', name='New 100', category=group, trackable=True, IPN='100')
        empty = self.create('part/category', name='Empty', stockroom_code='empty', parent=group)
        shelf = StockLocation.objects.create(name='B1')
        for pack, qty in ((old, 2), (new, 3)):
            self.create('stock', part=pack['pk'], location=shelf.pk, quantity=qty,
                        serial_numbers=pack['IPN'] + '_0001')
            result = self.api.get(f"/api/stock/part/{pack['pk']}/bottle-summary/").data
            self.assertEqual(result['total'], qty)
        tree = self.summary(group)
        self.assertEqual(tree['total'], 5)
        self.assertEqual({p['pk'] for p in tree['parts']}, {old['pk'], new['pk']})
        self.assertEqual(tree['categories'], [
            {'pk': empty['pk'], 'total': 0, 'opened': 0, 'unopened': 0}
        ])
        self.assertEqual(self.api.get(f"/api/stock/part/{template['pk']}/bottle-summary/").data['total'], 2)

    def test_no_stock_access(self):
        self.api.force_authenticate(User.objects.create_user('no-stock'))
        self.assertEqual(self.api.get('/api/part/stockroom-summary/').status_code, 403)
