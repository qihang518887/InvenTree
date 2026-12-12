"""Initialize a reagent workspace without provisioning a system administrator."""

import getpass
import os
import sys

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.password_validation import validate_password
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from common.settings import set_global_setting
from stock.bottle_permissions import BORROW
from stock.models import StockItem
from users.models import RuleSet, UserProfile
from users.stockroom_members import MANAGE, MEMBER, ROLES
from users.tasks import update_group_roles


class Command(BaseCommand):
    """Run once after migrating the acceptance or production database."""

    help = 'Initialize the reagent workspace (requires INVENTREE_STOCKROOM=True)'

    def grant_bottles(self, group):
        permission, _ = Permission.objects.get_or_create(
            content_type=ContentType.objects.get_for_model(StockItem), codename=BORROW,
            defaults={'name': 'Receive new bottles and manage own loans'},
        )
        group.permissions.add(permission)

    def add_arguments(self, parser):
        parser.add_argument('--upgrade-borrowers', action='store_true',
                            help='Replace legacy borrower stock.change with scoped bottle access')
        parser.add_argument('--username', default='stockroom-manager')
        parser.add_argument(
            '--native-admin', action='store_true',
            help='Create a staff lead with native user and group management on first setup',
        )

    @transaction.atomic
    def handle(self, *args, username, **options):
        if not settings.STOCKROOM_PROFILE:
            raise CommandError('Set INVENTREE_STOCKROOM=True before initializing')
        name = '试剂库房业务管理员'
        initialized = Permission.objects.filter(content_type__app_label='auth', content_type__model='user', codename=MANAGE).exists()
        if options['upgrade_borrowers']:
            group = Group.objects.select_for_update().filter(name=ROLES['borrower']).first()
            if not initialized or not group:
                raise CommandError('No initialized borrower group found.')
            if group.permissions.filter(content_type__app_label='stock', codename=BORROW).exists():
                self.stdout.write('Bottle permissions already configured.')
                return
            rule = RuleSet.objects.select_for_update().filter(
                group=group, name='stock', can_view=True, can_change=True,
                can_add=False, can_delete=False,
            ).first()
            if not rule:
                raise CommandError('Unexpected borrower stock permissions; review before upgrading.')
            rule.can_change = False
            rule.save()
            update_group_roles(group)
            self.grant_bottles(group)
            self.stdout.write('Borrowers upgraded. Review additional grants and group memberships.')
            return
        if initialized:
            self.stdout.write('Stockroom already initialized; no changes made.')
            return
        if Group.objects.filter(name__in=[name, *ROLES.values()]).exists():
            raise CommandError('A stockroom group name is already in use; existing groups cannot be adopted.')
        users = get_user_model().objects
        if users.filter(username__iexact=username).exists():
            raise CommandError('Choose a new username; existing accounts cannot be promoted.')
        password = os.environ.get('INVENTREE_STOCKROOM_INITIAL_PASSWORD')
        if not password:
            if not sys.stdin.isatty():
                raise CommandError('Non-interactive initialization requires INVENTREE_STOCKROOM_INITIAL_PASSWORD')
            password = getpass.getpass('New stockroom manager password: ')
            if not password or password != getpass.getpass('Confirm password: '):
                raise CommandError('Passwords must match and must not be empty.')
        validate_password(password, users.model(username=username))
        native_admin = options['native_admin']
        user = users.create_user(username=username, password=password, is_staff=native_admin)
        UserProfile.objects.get_or_create(user=user)
        group = Group.objects.create(name=name)
        roles = ['part_category', 'part', 'stock_location', 'stock']
        if native_admin:
            roles.append('admin')
        for role in roles:
            RuleSet.objects.update_or_create(group=group, name=role, defaults={'can_view': True, 'can_add': True, 'can_change': True})
        update_group_roles(group)
        user.groups.add(group)
        content_type = ContentType.objects.get_for_model(user)
        for codename in (MANAGE, MEMBER):
            permission = Permission.objects.create(content_type=content_type, codename=codename, name=codename)
            if codename == MANAGE:
                user.user_permissions.add(permission)
        for key, role_name in ROLES.items():
            member_group = Group.objects.create(name=role_name)
            for role in ('part_category', 'part', 'stock_location', 'stock'):
                writable = key == 'maintainer'
                RuleSet.objects.update_or_create(group=member_group, name=role, defaults={'can_view': True, 'can_add': writable, 'can_change': writable})
            update_group_roles(member_group)
            if key == 'borrower':
                self.grant_bottles(member_group)
        # Company identity and label printing do not require purchasing or system administration.
        for app, model, actions in [('company', 'company', ('view', 'add', 'change')), ('report', 'labeltemplate', ('view',))]:
            user.user_permissions.add(*Permission.objects.filter(content_type__app_label=app, codename__in=[f'{action}_{model}' for action in actions]))
        for key in ('LOGIN_MAIL_REQUIRED', 'LOGIN_SIGNUP_MAIL_TWICE', 'AUDIT_LOG_DELETE_OLD_ENTRIES'):
            set_global_setting(key, False)
        for key in ('BARCODE_ENABLE', 'STOCK_BOTTLE_WORKSPACE', 'STOCK_ENABLE_EXPIRY', 'AUDIT_LOG_ENABLED'):
            set_global_setting(key, True)
        self.stdout.write('Stockroom initialized.')
