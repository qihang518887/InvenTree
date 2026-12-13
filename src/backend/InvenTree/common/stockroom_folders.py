"""Only empty stockroom folders can be removed by their editors."""

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from InvenTree.permissions import ModelPermission


def check_empty(folder):
    from audit.models import AuditLogEntry
    from part.models import Part, PartCategory
    from stock.models import StockItem

    if type(folder).objects.filter(parent=folder).exists():
        raise ValidationError('还有下级分类或库位，请先处理下级。')
    if isinstance(folder, PartCategory):
        if Part.objects.filter(category=folder).exists():
            raise ValidationError('分类下仍有试剂模板或规格，不能删除。')
        model, fields = 'part', ['category']
    else:
        if StockItem.objects.filter(Q(location=folder) | Q(loan_return_location=folder)).exists():
            raise ValidationError('仍有在库或应归此处的试剂，不能删除。')
        if Part.objects.filter(default_location=folder).exists() or PartCategory.objects.filter(default_location=folder).exists():
            raise ValidationError('该位置仍是默认库位，不能删除。')
        model, fields = 'stockitem', ['location', 'loan_return_location']

    refs = Q()
    for field in fields:
        for index in (0, 1):
            refs |= Q(**{f'changes__{field}__{index}__in': [folder.pk, str(folder.pk)]})
    if model == 'stockitem':
        for key in ('location', 'shelf_before', 'shelf_after', 'return_shelf_before', 'return_shelf_after'):
            refs |= Q(**{f'additional_data__deltas__{key}__pk': folder.pk})
    if AuditLogEntry.objects.filter(refs, content_type__model=model).exists():
        raise ValidationError('已有业务历史引用，不能删除。')


class StockroomFolderMixin:
    def get_permissions(self):
        permissions = super().get_permissions()
        if settings.STOCKROOM_PROFILE and self.request.method == 'DELETE':
            # Map both native checks on this request only, never grant stock deletion.
            self.rolemap = {'DELETE': 'change'}
            for permission in permissions:
                if isinstance(permission, ModelPermission):
                    permission.perms_map = {**permission.perms_map, 'DELETE': permission.perms_map['PUT']}
        return permissions

    def delete(self, request, *args, **kwargs):
        if not settings.STOCKROOM_PROFILE:
            return super().delete(request, *args, **kwargs)
        with transaction.atomic():
            instance = self.get_object()
            folder = type(instance).objects.select_for_update().get(pk=instance.pk)
            check_empty(folder)
            # Never forward the native recursive deletion flags in stockroom mode.
            super().perform_destroy(folder)
        return Response(status=204)
