"""Scoped member administration, separate from InvenTree's identity administration."""

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _

from rest_framework import exceptions, serializers
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.authentication import SessionAuthentication

from users.models import UserProfile
from users.ruleset import RULESET_CHANGE_INHERIT, get_ruleset_models


ROLES = {'reader': '库房查询员', 'borrower': '库房领用员', 'maintainer': '库房维护员'}
MANAGE = 'manage_stockroom_members'
MEMBER = 'managed_stockroom_member'


def source_permissions(role):
    actions = ('view', 'add', 'change') if role == 'maintainer' else ('view',)
    return Permission.objects.filter(content_type__app_label='company', content_type__model='company', codename__in=[f'{action}_company' for action in actions])


class StockroomManagerPermission(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return settings.STOCKROOM_PROFILE and user.is_authenticated and not (user.is_staff or user.is_superuser) and user.has_perm(f'auth.{MANAGE}')


class MemberInput(serializers.Serializer):
    username = serializers.CharField(max_length=150, validators=User._meta.get_field('username').validators)
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    role = serializers.ChoiceField(choices=list(ROLES))
    password = serializers.CharField(write_only=True, trim_whitespace=False)


class StockroomMembers(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [StockroomManagerPermission]

    @staticmethod
    def members():
        return User.objects.filter(is_staff=False, is_superuser=False, user_permissions__content_type__app_label='auth', user_permissions__codename=MEMBER, groups__name__in=ROLES.values()).distinct()

    @staticmethod
    def role(user):
        groups = list(user.groups.all())
        if len(groups) != 1:
            return None
        group = groups[0]
        role = next((key for key, name in ROLES.items() if group.name == name), None)
        if not role or user.user_permissions.exclude(codename=MEMBER, content_type__app_label='auth').exclude(pk__in=source_permissions(role)).exists():
            return None
        # Never administer a member whose native role has been elevated separately.
        from stock.bottle_permissions import BORROW

        allowed = {('stock', BORROW)} if role == 'borrower' else set()
        models = get_ruleset_models()
        for scope in ('part_category', 'part', 'stock_location', 'stock'):
            for model in models[scope]:
                app, name = model.split('_', 1)
                actions = ('view', 'add', 'change') if role == 'maintainer' else ('view',)
                allowed.update((app, f'{action}_{name}') for action in actions)
        for app, child in RULESET_CHANGE_INHERIT:
            allowed.update((app, f'{action}_{child}') for action in ('view', 'add', 'change') if (app, f'{action}_{app}') in allowed)
        if not set(group.permissions.values_list('content_type__app_label', 'codename')).issubset(allowed):
            return None
        return role

    def get(self, request, pk=None):
        if pk is not None:
            raise exceptions.MethodNotAllowed('GET')
        return Response([{'id': user.pk, 'username': user.username, 'first_name': user.first_name, 'last_name': user.last_name, 'role': role} for user in self.members().order_by('username') if (role := self.role(user))])

    @transaction.atomic
    def post(self, request, pk=None):
        if pk is not None:
            raise exceptions.MethodNotAllowed('POST')
        return self.save(request, None)

    @transaction.atomic
    def patch(self, request, pk=None):
        if pk is None:
            raise exceptions.MethodNotAllowed('PATCH')
        user = get_object_or_404(self.members(), pk=pk)
        user = User.objects.select_for_update().get(pk=user.pk)
        if not self.role(user) or user.is_staff or user.is_superuser:
            raise exceptions.PermissionDenied()
        return self.save(request, user)

    def save(self, request, user):
        creating = user is None
        serializer = MemberInput(data=request.data, partial=not creating)
        if set(request.data) - serializer.fields.keys():
            raise exceptions.ValidationError(_('Unsupported member field'))
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        if creating:
            user = User()
        if 'username' in values and User.objects.filter(username__iexact=values['username']).exclude(pk=user.pk).exists():
            raise exceptions.ValidationError({'username': User._meta.get_field('username').error_messages['unique']})
        for field in ('username', 'first_name', 'last_name'):
            if field in values:
                setattr(user, field, values[field])
        if password := values.get('password'):
            try:
                validate_password(password, user)
            except ValidationError as exc:
                raise exceptions.ValidationError({'password': exc.messages}) from exc
            user.set_password(password)
        user.save()
        if creating:
            UserProfile.objects.get_or_create(user=user)
            user.user_permissions.add(Permission.objects.get(content_type__app_label='auth', content_type__model='user', codename=MEMBER))
        if role := values.get('role'):
            user.user_permissions.remove(*source_permissions('maintainer'))
            user.user_permissions.add(*source_permissions(role))
            user.groups.set([Group.objects.get(name=ROLES[role])])
        if not self.role(user):
            raise exceptions.PermissionDenied()
        return Response({'id': user.pk}, status=201 if creating else 200)
