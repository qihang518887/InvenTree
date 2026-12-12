"""Stockroom expiry is a review reminder, not a checkout restriction."""

from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from common.models import Parameter, ParameterTemplate
from common.settings import set_global_setting
from InvenTree.helpers import current_date
from InvenTree.unit_test import stock_events
from part.models import Part
from stock.models import StockItem
from stock.test_api import StockAPITestCase


class BottleExpiryTest(StockAPITestCase):
    """Exercise the existing loan, first-open, audit and summary endpoints."""

    is_staff = False

    def setUp(self):
        super().setUp()
        set_global_setting('STOCK_ENABLE_EXPIRY', True)
        self.part = Part.objects.create(name='Expiry example', trackable=True)
        self.today = current_date()
        self.original = self.today + timedelta(days=60)
        self.item = StockItem.objects.create(
            part=self.part, location_id=5, serial='expiry_0001', quantity=1,
            expiry_date=self.original, metadata={'other': 'keep'},
        )

    def period(self, value):
        return Parameter.objects.create(
            model_type=ContentType.objects.get_for_model(Part), model_id=self.part.pk,
            template=ParameterTemplate.objects.create(name='开封后有效期'), data=value,
        )

    def action(self, name, expected=204):
        url = reverse(f'api-stock-item-{name}', kwargs={'pk': self.item.pk})
        self.post(url, {'action': 'open'} if name == 'bottle' else {}, expected_code=expected)
        self.item.refresh_from_db()

    def detail(self):
        return self.get(reverse('api-stock-detail', kwargs={'pk': self.item.pk})).data

    def test_first_open_only(self):
        rule = self.period('30')
        self.action('checkout')
        events = stock_events(self.item).count()
        self.action('bottle')
        self.assertEqual(stock_events(self.item).count(), events + 1)
        self.assertIn('expiry_date', stock_events(self.item).order_by('-pk').first().changes)
        self.assertEqual(self.detail()['pre_open_expiry_date'], self.original.isoformat())
        self.assertEqual(self.item.metadata['other'], 'keep')
        self.assertFalse(self.detail()['bottle_expiry_due'])
        rule.data = '10'
        rule.save()
        self.action('checkin')
        self.action('checkout')
        self.action('bottle', 400)
        self.assertEqual(self.item.expiry_date, self.today + timedelta(days=30))

    def test_overdue_still_counted_and_loanable(self):
        self.period('30')
        yesterday = self.today - timedelta(days=1)
        self.item.expiry_date = yesterday
        self.item.save()
        summary = reverse('api-part-bottle-summary', kwargs={'pk': self.part.pk})
        self.assertTrue(self.detail()['bottle_expiry_due'])
        self.assertEqual(self.get(summary).data['total'], 1)
        self.action('checkout')
        self.action('bottle')
        self.assertEqual(self.item.expiry_date, yesterday)
        self.assertTrue(self.detail()['bottle_expiry_due'])
        self.assertEqual(self.get(summary).data['total'], 1)
        self.action('checkin')
        self.assertEqual(self.item.location_id, 5)

    def test_without_original_date(self):
        self.period('7天')
        self.item.expiry_date = None
        self.item.save()
        self.action('checkout')
        self.action('bottle')
        self.assertIsNone(self.detail()['pre_open_expiry_date'])
        self.assertEqual(self.item.expiry_date, self.today + timedelta(days=7))

    def test_today_is_a_reminder_not_a_block(self):
        self.item.expiry_date = self.today
        self.item.save()
        self.assertTrue(self.detail()['bottle_expiry_due'])
        self.action('checkout')
        self.assertTrue(self.detail()['bottle_expiry_due'])

    def test_expiry_disabled(self):
        self.period('10')
        set_global_setting('STOCK_ENABLE_EXPIRY', False)
        self.action('checkout')
        self.action('bottle')
        self.assertEqual(self.item.expiry_date, self.original)
        self.assertNotIn('stockroom_opening', self.item.metadata)

    def test_without_rule(self):
        self.action('checkout')
        self.action('bottle')
        self.assertEqual(self.item.expiry_date, self.original)
        self.assertEqual(self.item.metadata, {'other': 'keep'})

    def test_bad_rule_does_not_partially_open(self):
        self.period('1个月')
        self.action('checkout')
        events = stock_events(self.item).count()
        self.action('bottle', 400)
        self.assertIsNone(self.item.opened_at)
        self.assertEqual(self.item.expiry_date, self.original)
        self.assertEqual(stock_events(self.item).count(), events)
