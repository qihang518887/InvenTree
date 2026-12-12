"""Bottle operations on the item locked by the stock API's ActionLockMixin."""

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import PermissionDenied, ValidationError

from stock.bottle_expiry import apply_opening_expiry
from stock.bottle_permissions import confirm_inactive_return, enforce_bottle_ownership
from stock.status_codes import StockHistoryCode


# Roll back stock and audit together before DRF turns exceptions into responses.
@transaction.atomic
def record_loan(item, user, *, returning, confirmation):
    """Move a whole bottle between a shelf and its borrower, including empty returns."""
    code = StockHistoryCode.STOCK_MOVE

    if returning:
        if not item.loaned_to_id:
            raise ValidationError(_('Stock item is not checked out'))
        borrower = None
        if item.loaned_to_id != user.pk or 'inactive_borrower' in confirmation:
            borrower = confirm_inactive_return(item, user, confirmation)

        item.location_id = item.loan_return_location_id
        item.loaned_to = None
        item.loan_return_location = None
        notes = _('Stock item returned by borrower')
        if item.exhausted_at:
            item.empty_returned_at = timezone.now()
            code = StockHistoryCode.EMPTY_BOTTLE_RETURNED
            notes = _('Empty bottle handed back by borrower')
        if borrower:
            kind = '空瓶' if item.exhausted_at else '试剂'
            notes = f'原领用人 {borrower.username} (#{borrower.pk}) 的账号已停用，老师代收{kind}并归还'
    else:
        if not item.serialized:
            raise ValidationError(_('Only serialized bottles can be checked out'))
        enforce_bottle_ownership(item, user)
        if item.loaned_to_id or not item.location_id or not item.in_stock:
            raise ValidationError(_('Stock item is not available to check out'))
        if item.allocation_count():
            raise ValidationError(_('Allocated stock cannot be checked out'))

        item.loan_return_location_id = item.location_id
        item.loaned_to = user
        item.location = None
        notes = _('Stock item checked out')

    # Native changes keep FK ids only; same-named deltas are discarded.
    with item.tracking_event(
        code,
        user,
        deltas=(
            {'shelf_after': item.location}
            if returning else {'shelf_before': item.loan_return_location}
        ),
        notes=str(notes),
    ):
        item.save(add_note=False)


@transaction.atomic
def redirect_loan(item, user, location):
    """Change the destination without moving the bottle."""
    if not item.serialized:
        raise ValidationError(_('Bottle actions require a serialized bottle'))
    if not item.loaned_to_id:
        raise ValidationError(_('Stock item is not checked out'))

    if item.loan_return_location_id != location.pk:
        with item.tracking_event(
            StockHistoryCode.STOCK_UPDATE,
            user,
            deltas={
                'return_shelf_before': item.loan_return_location,
                'return_shelf_after': location,
            },
            notes=str(_('Loan return location changed')),
        ):
            item.loan_return_location = location
            item.save(update_fields=['loan_return_location'])


@transaction.atomic
def record_bottle_action(item, user, action):
    """Keep each lifecycle transition and its audit event in one transaction."""
    if action == 'archive':
        enforce_bottle_ownership(item, user)
        if not item.serialized:
            raise ValidationError(_('Bottle actions require a serialized bottle'))
        if not item.empty_returned_at or item.bottle_archived_at:
            raise ValidationError(
                _('Only a returned, unarchived empty bottle can be archived')
            )

        with item.tracking_event(
            StockHistoryCode.BOTTLE_ARCHIVED, user, deltas={'shelf_before': item.location}
        ):
            item.bottle_archived_at = timezone.now()
            item.location = None
            item.save()
    else:
        if item.loaned_to_id != user.pk:
            raise PermissionDenied(_('Only the borrower can change bottle state'))
        if not item.serialized:
            raise ValidationError(_('Bottle actions require a serialized bottle'))

        if action == 'open':
            if item.opened_at:
                raise ValidationError(_('This bottle is already open'))

            with item.tracking_event(StockHistoryCode.BOTTLE_OPENED, user):
                item.opened_at = timezone.now()
                apply_opening_expiry(item)
                item.save()
        elif action == 'exhaust':
            if not item.opened_at:
                raise ValidationError(
                    _('Open the bottle before marking it exhausted')
                )
            if item.exhausted_at:
                raise ValidationError(_('This bottle is already exhausted'))

            with item.tracking_event(StockHistoryCode.BOTTLE_EXHAUSTED, user):
                item.exhausted_at = timezone.now()
                item.save()
