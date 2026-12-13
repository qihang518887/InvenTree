"""Narrow stockroom grants independent of native stock modification rights."""

from django.conf import settings
from rest_framework.exceptions import PermissionDenied, ValidationError

from common.settings import get_global_setting
from InvenTree.permissions import IsAuthenticatedNotOAuth2, RolePermission
from users.permissions import check_user_role

BORROW = 'borrow_stockitem'


def can_use_bottles(user):
    """Use the group grant, not a mutable group name or staff flag."""
    return bool(
        settings.STOCKROOM_PROFILE
        and user.is_authenticated
        and user.has_perm(f'stock.{BORROW}')
        and check_user_role(user, 'stock', 'view')
    )


class BottleMember(IsAuthenticatedNotOAuth2):
    """Accept the additional grant only for authenticated stockroom clients."""

    def has_permission(self, request, view):
        return super().has_permission(request, view) and can_use_bottles(request.user)


class BottleActionPermission(RolePermission):
    """Keep native stock.change for maintenance; allow only explicit self-actions."""

    def has_permission(self, request, view):
        if super().has_permission(request, view):
            return True
        return (
            request.method == 'POST'
            and view.member_action_allowed(request)
            and BottleMember().has_permission(request, view)
        )


def enforce_bottle_ownership(item, user):
    """Preserve opt-in ownership checks for the custom workflow only."""
    if user.is_superuser or not get_global_setting('STOCK_OWNERSHIP_CONTROL'):
        return

    owner = item.get_item_owner()
    if owner is not None and not owner.is_user_allowed(user, include_group=True):
        raise PermissionDenied()


def confirm_inactive_return(item, user, confirmation):
    """Only a lead can receive a disabled account's bottle, never a stale loan."""
    from django.contrib.auth import get_user_model

    from users.stockroom_permissions import is_stockroom_lead

    if not (
        settings.STOCKROOM_PROFILE and user.is_staff and is_stockroom_lead(user)
        and check_user_role(user, 'stock', 'change')
        and confirmation.get('inactive_borrower') == item.loaned_to_id
        and item.loan_return_location_id
        and confirmation.get('expected_location') == item.loan_return_location_id
    ):
        raise PermissionDenied()
    borrower = get_user_model().objects.select_for_update().get(pk=item.loaned_to_id)
    if borrower.is_active:
        raise PermissionDenied()
    return borrower


def validate_receipt(request):
    """Only complete new serialized bottles, not arbitrary native stock records."""
    from part.models import Part
    from part.stockroom_numbering import bottle_serial_input
    from stock.models import StockLocation

    data = request.data
    fields = {'part', 'location', 'quantity', 'serial_numbers', 'batch', 'expiry_date'}
    if not isinstance(data, dict) or data.keys() - fields:
        raise ValidationError('仅支持新瓶入库字段。')
    if not all(check_user_role(request.user, scope, 'view') for scope in ('part', 'stock_location')):
        raise PermissionDenied()
    serials = data.get('serial_numbers')
    if not isinstance(serials, str) or not serials.strip():
        raise ValidationError({'serial_numbers': '请提供瓶号。'})
    quantity = data.get('quantity')
    if quantity == '1':  # Legacy single-bottle clients
        quantity = 1
    if type(quantity) is not int or not 1 <= quantity <= 100:
        raise ValidationError({'quantity': '每次入库数量必须为 1 至 100 的整数。'})
    for key in ('part', 'location'):
        value = str(data.get(key, ''))
        if not value.isascii() or not value.isdecimal() or len(value) > 18 or not int(value):
            raise ValidationError({key: '请提供有效的正整数。'})
    part = Part.objects.filter(pk=data['part'], active=True, trackable=True, is_template=False).only('IPN').first()
    if not part:
        raise ValidationError({'part': '请选择已有且启用的可追踪规格。'})
    # Only accept a start number that StockList can expand into a serialized batch.
    if quantity > 1 and bottle_serial_input(part, serials, quantity) == serials:
        raise ValidationError({'serial_numbers': '批量入库请提交本规格的起始瓶号。'})
    if not StockLocation.objects.filter(pk=data['location'], structural=False).exists():
        raise ValidationError({'location': '请选择可存放试剂的柜层。'})
