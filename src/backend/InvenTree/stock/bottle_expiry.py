"""Stockroom first-open rules. Native expiry dates remain advisory for loans."""

import re
from datetime import timedelta

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from InvenTree.helpers import current_date
from stock.system_settings import stock_expiry_enabled

OPEN_PERIOD = '开封后有效期'
OPENING_SNAPSHOT = 'stockroom_opening'
ORIGINAL_EXPIRY_SOURCE = f'metadata.{OPENING_SNAPSHOT}.original_expiry'


def apply_opening_expiry(item):
    """Apply the copied part parameter inside the locked first-open event."""
    if not stock_expiry_enabled():
        return

    rule = item.part.parameters_list.filter(template__name=OPEN_PERIOD).values_list(
        'data', 'template__units'
    ).first()
    if not rule or not (rule[0] or '').strip():
        return

    value, units = rule
    match = re.fullmatch(r'([0-9]{1,7})\s*(?:天|days?|d)?', value.strip(), re.I)
    if not match or not int(match[1]) or (units or '').strip().lower() not in ('', '天', 'd', 'day', 'days'):
        raise ValidationError({'expiry_date': '请将规格参数「开封后有效期」设为正整数天数，或留空。'})

    opened = item.opened_at
    if timezone.is_aware(opened):
        opened = timezone.localtime(opened, timezone.get_default_timezone())
    try:
        limit = opened.date() + timedelta(days=int(match[1]))
    except OverflowError as exc:
        raise ValidationError({'expiry_date': '开封后有效期超出可记录的日期范围。'}) from exc

    # The prior date may be supplier-provided or calculated from part.default_expiry.
    original = item.expiry_date
    item.metadata = {
        **(item.metadata or {}),
        OPENING_SNAPSHOT: {
            'original_expiry': original.isoformat() if original else None,
            'days': int(match[1]),
        },
    }
    item.expiry_date = min(original, limit) if original else limit


def bottle_expiry_due(item) -> bool:
    """Unlike native is_expired(), keep reminding the holder while on loan."""
    return bool(
        item.expiry_date and item.serial and not item.exhausted_at
        and not item.empty_returned_at and not item.bottle_archived_at
        and item.expiry_date <= current_date() and stock_expiry_enabled()
    )
