"""Only empty stockroom folders can be removed by their editors."""

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from InvenTree.permissions import ModelPermission


def has_stock_history(part_ids):
    """Check both the native audit parent and old/new part references."""
    from audit.models import AuditLogEntry

    keys = [str(pk) for pk in part_ids]
    values = keys + [int(pk) for pk in keys]
    return AuditLogEntry.objects.filter(
        Q(parent_content_type__model='part', parent_object_pk__in=keys)
        | Q(changes__part__0__in=values)
        | Q(changes__part__1__in=values),
        content_type__model='stockitem',
    ).exists()


def check_empty(folder):
    from audit.models import AuditLogEntry
    from part.models import Part, PartCategory
    from stock.models import StockItem

    if type(folder).objects.filter(parent=folder).exists():
        raise ValidationError('还有下级分类或库位，请先处理下级。')
    if isinstance(folder, PartCategory):
        if Part.objects.filter(category=folder).exists():
            raise ValidationError('分类下仍有模板或规格（含停用档案），请先处理。')
        # Creating and then deleting an unused entry is not stock activity.
        # Keep the audit rows; category transfers and missing history still block.
        refs = AuditLogEntry.objects.filter(
            Q(changes__category__0__in=[folder.pk, str(folder.pk)])
            | Q(changes__category__1__in=[folder.pk, str(folder.pk)]),
            content_type__model='part',
        )
        if not refs.exists():
            return
        actions = AuditLogEntry.Action
        created = set(refs.filter(action=actions.CREATE).values_list('object_pk', flat=True))
        deleted = set(refs.filter(action=actions.DELETE).values_list('object_pk', flat=True))
        if (
            created != deleted
            or refs.exclude(action__in=[actions.CREATE, actions.DELETE]).exists()
            or has_stock_history(deleted)
        ):
            raise ValidationError('分类已有归属变更或业务历史，不能删除或调整上级。')
        return
    if StockItem.objects.filter(Q(location=folder) | Q(loan_return_location=folder)).exists():
        raise ValidationError('仍有在库或应归此处的试剂，不能删除。')
    if Part.objects.filter(default_location=folder).exists() or PartCategory.objects.filter(default_location=folder).exists():
        raise ValidationError('该位置仍是默认库位，不能删除。')
    refs = Q()
    for field in ('location', 'loan_return_location'):
        for index in (0, 1):
            refs |= Q(**{f'changes__{field}__{index}__in': [folder.pk, str(folder.pk)]})
    for key in ('location', 'shelf_before', 'shelf_after', 'return_shelf_before', 'return_shelf_after'):
        refs |= Q(**{f'additional_data__deltas__{key}__pk': folder.pk})
    if AuditLogEntry.objects.filter(refs, content_type__model='stockitem').exists():
        raise ValidationError('已有业务历史引用，不能删除。')


class StockroomEmptyDeleteMixin:
    def empty_delete_enabled(self):
        return settings.STOCKROOM_PROFILE

    def get_permissions(self):
        permissions = super().get_permissions()
        if self.request.method == 'DELETE' and self.empty_delete_enabled():
            # Map both native checks on this request only, never grant stock deletion.
            self.rolemap = {'DELETE': 'change'}
            for permission in permissions:
                if isinstance(permission, ModelPermission):
                    permission.perms_map = {**permission.perms_map, 'DELETE': permission.perms_map['PUT']}
        return permissions

    def delete(self, request, *args, **kwargs):
        if not self.empty_delete_enabled():
            return super().delete(request, *args, **kwargs)
        with transaction.atomic():
            instance = self.get_object()
            folder = type(instance).objects.select_for_update().get(pk=instance.pk)
            self.prepare_empty_delete(folder)
            # Never forward the native recursive deletion flags in stockroom mode.
            super().perform_destroy(folder)
        return Response(status=204)


class StockroomFolderMixin(StockroomEmptyDeleteMixin):
    prepare_empty_delete = staticmethod(check_empty)

    def perform_update(self, serializer):
        from stock.models import StockItem, StockLocation

        location = serializer.instance
        if (settings.STOCKROOM_PROFILE and isinstance(location, StockLocation)
                and serializer.validated_data.get('structural')):
            if StockItem.objects.filter(loan_return_location=location).exists():
                raise ValidationError('还有试剂应归此处，请先调整应归库位。')
        super().perform_update(serializer)


class StockroomTemplateMixin(StockroomEmptyDeleteMixin):
    def empty_delete_enabled(self):
        query = self.request.query_params
        return super().empty_delete_enabled() and (
            query.get('empty_template') == '1' or query.get('empty_spec') == '1'
        )

    def prepare_empty_delete(self, part):
        from common.models import Attachment
        from part.models import Part
        from stock.models import StockItem

        if self.request.query_params.get('empty_spec') == '1':
            if part.is_template or not part.trackable or part.revision_of_id:
                raise ValidationError('只能删除未使用的可追踪包装规格。')
        elif not part.is_template or part.variant_of_id or part.revision_of_id:
            raise ValidationError('只能删除空试剂模板。')
        if Part.objects.filter(Q(variant_of=part) | Q(revision_of=part)).exists():
            raise ValidationError('已有包装规格或修订版本，不能删除。')
        if StockItem.objects.filter(part=part).exists() or has_stock_history([part.pk]):
            raise ValidationError('存在瓶档或库存历史，不能删除。')
        if Attachment.objects.filter(model_type='part', model_id=part.pk).exists():
            raise ValidationError('已有附件，不能删除。')
        if part.check_locked() or part.image or part.barcode_hash:
            raise ValidationError('档案已锁定或关联图片、条码，不能删除。')
        # Do not let an editor cascade-delete related native business records.
        for relation in Part._meta.related_objects:
            if relation.get_accessor_name() in {'pricing_data', 'stock_items', 'variants', 'revisions'}:
                continue
            if relation.related_model.objects.filter(**{relation.field.name: part}).exists():
                raise ValidationError('已有来源、订单或其他关联记录，不能删除。')
        # Native Part.delete requires an inactive part. Both writes roll back together.
        if part.active:
            part.active = False
            part.save(update_fields=['active'])
