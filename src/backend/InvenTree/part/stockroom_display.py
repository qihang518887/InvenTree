"""Resolve stockroom scan visibility separately from native parameter values."""

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError as ModelError
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404

from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from common.models import ParameterTemplate
from part.models import Part, PartCategory
from part.models import PartCategoryParameterTemplate as Binding
from users.permissions import check_user_permission

DISPLAY = 'stockroom_scan_display'


class DisplayField(serializers.Serializer):
    id = serializers.IntegerField(min_value=1)
    value = serializers.CharField(allow_blank=True, max_length=500)
    local = serializers.BooleanField()
    mode = serializers.ChoiceField(choices=('inherit', 'show', 'hide'))
    name = serializers.CharField(read_only=True)
    units = serializers.CharField(read_only=True)
    source = serializers.CharField(read_only=True, allow_null=True)
    parentValue = serializers.CharField(read_only=True, allow_null=True)
    modeSource = serializers.CharField(read_only=True, allow_null=True)
    visible = serializers.BooleanField(read_only=True)
    parameter = serializers.IntegerField(read_only=True, allow_null=True)


class StockroomDisplaySerializer(serializers.Serializer):
    fields = DisplayField(many=True)

    def validate_fields(self, fields):
        if len({f['id'] for f in fields}) != len(fields):
            raise ValidationError('同一参数不能重复提交。')
        return fields


def display_fields(category, part=None):
    """Nearest binding wins; visibility may be overridden without a local binding."""
    fields = {}
    modes = {}
    if category:
        path = list(category.get_ancestors(include_self=True).order_by('level'))
        for node in path:
            preferences = (node.metadata or {}).get(DISPLAY)
            if isinstance(preferences, dict):
                for key, flag in preferences.items():
                    if isinstance(flag, bool):
                        modes[key] = (flag, node)
        bindings = Binding.objects.filter(category__in=path).select_related(
            'template', 'category'
        ).order_by('category__level', 'template_id')
        for binding in bindings:
            key = binding.template_id
            local = binding.category_id == category.pk
            fields[key] = {
                'id': key, 'name': binding.template.name, 'units': binding.template.units,
                'value': binding.default_value, 'source': binding.category.name,
                'local': local, 'parentValue': fields.get(key, {}).get('value') if local else binding.default_value,
                'parameter': None,
            }

    if part:
        for parameter in part.parameters_list.select_related('template'):
            key = parameter.template_id
            field = fields.setdefault(key, {
                'id': key, 'name': parameter.template.name, 'units': parameter.template.units,
                'source': None, 'local': False, 'parentValue': None,
            })
            field.update(
                parameter=parameter.pk, value=parameter.data,
                visible=(parameter.metadata or {}).get('scan_display') is True,
            )

    for key, field in fields.items():
        flag, node = field.get('visible', False), None
        if field['source'] is not None:
            flag, node = modes.get(str(key), (flag, node))
        field['mode'] = ('show' if flag else 'hide') if node and node.pk == category.pk else 'inherit'
        field['modeSource'] = node.name if node else None
        field['visible'] = flag
    return {'fields': list(fields.values())}


class CategoryDisplay(GenericAPIView):
    """Update this category's native defaults and sparse display overrides atomically."""

    queryset = PartCategory.objects.all()
    serializer_class = StockroomDisplaySerializer

    def get_permission_model(self):
        return PartCategory

    def can_create(self, user):
        return all(check_user_permission(user, model, action) for model, action in (
            (PartCategory, 'add'), (PartCategory, 'change'), (Binding, 'add'),
        ))

    def get(self, request, pk):
        data = display_fields(self.get_object())
        data['can_create'] = self.can_create(request.user)
        return Response(data)

    def post(self, request, pk):
        """Create only a plain Part field; no global template administration."""
        from common.serializers import ParameterTemplateSerializer

        self.get_object()
        if not self.can_create(request.user):
            raise PermissionDenied('无权新建试剂参数。')
        serializer = ParameterTemplateSerializer(data={
            'name': request.data.get('name', ''), 'units': request.data.get('units', ''),
            'model_type': 'part',
        }, context=self.get_serializer_context())
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=201)

    @transaction.atomic
    def put(self, request, pk):
        category = get_object_or_404(self.get_queryset().select_for_update(), pk=pk)
        self.check_object_permissions(request, category)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        fields = serializer.validated_data['fields']
        local = {f['id']: f['value'] for f in fields if f['local']}
        overrides = {str(f['id']): f['mode'] == 'show' for f in fields if f['mode'] != 'inherit'}
        existing = {b.template_id: b for b in Binding.objects.select_for_update().filter(category=category)}
        inherited = Binding.objects.filter(category__in=category.get_ancestors()).values_list('template_id', flat=True)
        available = local.keys() | set(inherited)
        if any(int(key) not in available for key in overrides):
            raise ValidationError('未绑定的参数不能设置扫码展示，请刷新。')
        removed = existing.keys() - local.keys()
        if removed:
            # This edits the category's defaults only, never the template or part data.
            if not check_user_permission(request.user, Binding, 'change'):
                raise PermissionDenied('无权解除分类参数绑定。')
            Binding.objects.filter(category=category, template_id__in=removed).delete()

        templates = ParameterTemplate.objects.filter(
            Q(model_type=None) | Q(model_type=ContentType.objects.get_for_model(Part)),
            enabled=True, unique=ParameterTemplate.UniqueOptions.NONE,
        ).in_bulk(local)
        for key, value in local.items():
            binding = existing.get(key)
            if binding and binding.default_value == value:
                continue
            if not check_user_permission(request.user, Binding, 'change' if binding else 'add'):
                raise PermissionDenied('无权编辑分类参数绑定。')
            if key not in templates:
                raise ValidationError('请选择已启用、适用于试剂且无唯一性要求的参数。')
            if not binding:
                binding = Binding(category=category, template=templates[key])
            binding.default_value = value
            try:
                binding.full_clean()
            except ModelError as exc:
                raise ValidationError(exc.messages) from exc
            binding.save()

        metadata = dict(category.metadata or {})
        if overrides:
            metadata[DISPLAY] = overrides
        else:
            metadata.pop(DISPLAY, None)
        if metadata != category.metadata:
            category.metadata = metadata
            category.save(update_fields=['metadata'])
        return Response(display_fields(category))


class PartDisplay(GenericAPIView):
    """Return actual values first, including unbound legacy parameters."""

    queryset = Part.objects.select_related('category')
    serializer_class = StockroomDisplaySerializer

    def get_permission_model(self):
        return Part

    def get(self, request, pk):
        part = self.get_object()
        return Response(display_fields(part.category, part))
