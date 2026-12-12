"""Stockroom account boundaries applied alongside native user and role checks."""

from django.conf import settings
from django.contrib.auth.models import Group
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from rest_framework.exceptions import PermissionDenied

from InvenTree.permissions import StaffRolePermissionOrReadOnly
from users.stockroom_members import MANAGE


def is_stockroom_lead(user):
    """Only a direct grant from provisioning identifies the lab lead, not a group."""
    return user.user_permissions.filter(
        content_type__app_label='auth', content_type__model='user', codename=MANAGE
    ).exists()


def stockroom_admin_groups():
    """Check actual grants too, not just a group's name or its role flags."""
    return Group.objects.filter(
        Q(rule_sets__name='admin', rule_sets__can_view=True)
        | Q(permissions__content_type__app_label='auth')
        | Q(
            permissions__content_type__app_label='users',
            permissions__content_type__model__in=['ruleset', 'apitoken'],
        )
        | Q(permissions__codename=MANAGE)
    )


def stockroom_restricted(user):
    """Keep native behavior for superusers and outside the stockroom profile."""
    return settings.STOCKROOM_PROFILE and not user.is_superuser


def delegated_staff(user):
    """Only a lead may administer staff or assign administrative groups."""
    return stockroom_restricted(user) and not is_stockroom_lead(user)


def check_group_assignment(actor, groups):
    """Apply the same group boundary to creation and updates."""
    if delegated_staff(actor) and stockroom_admin_groups().filter(
        pk__in=[g.pk for g in groups]
    ).exists():
        raise PermissionDenied(_('Only the stockroom lead may assign administrator groups.'))


def check_user_update(actor, target, changes):
    """Protect privileged accounts and staff appointments."""
    if not stockroom_restricted(actor):
        return
    if target.is_superuser or is_stockroom_lead(target):
        raise PermissionDenied()
    if delegated_staff(actor) and (
        target.is_staff
        or changes.get('is_staff')
        or stockroom_admin_groups().filter(user=target).exists()
    ):
        raise PermissionDenied()


def check_password_reset(target, changes):
    """Check the locked reset target before allowing the native password write."""
    if (
        target.is_staff
        or target.is_superuser
        or is_stockroom_lead(target)
        or stockroom_admin_groups().filter(user=target).exists()
        or changes.get('override_warning')
    ):
        raise PermissionDenied()


class StockroomGroupDefinitionPermission(StaffRolePermissionOrReadOnly):
    """Delegates may assign ordinary groups, not rewrite their grants."""

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return request.method in ('GET', 'HEAD', 'OPTIONS') or not delegated_staff(request.user)
