"""Stockroom numbering: category segments, permanent IPNs and native bottle serials."""

import re

from django.db import transaction
from django.db.models import Value
from django.db.models.functions import Replace

from rest_framework import serializers

from common.settings import get_global_setting

WORKSPACE = 'STOCK_BOTTLE_WORKSPACE'
CODE = 'stockroom_code'
# Both IPN and serial have a 100-character limit. Reserve room for _0001.
MAX_PREFIX = 95


def _lock_namespace():
    """Like native global serial allocation, lock the enabled setting, not a sibling.

    Two first children (or two root categories) have no existing sibling to lock.
    """
    from common.models import InvenTreeSetting

    InvenTreeSetting.objects.select_for_update().get(key=WORKSPACE)


def _join(prefix, code, field):
    result = f'{prefix}_{code}' if prefix else code
    if len(result) > MAX_PREFIX:
        raise serializers.ValidationError({field: '拼接后的编号不能超过 95 个字符'})
    return result


def category_prefix(category) -> str:
    """Do not silently skip a missing segment in a legacy path."""
    if not category:
        return ''
    codes = [node.metadata.get(CODE) for node in category.get_ancestors(include_self=True)]
    return '_'.join(codes) if codes and all(codes) else ''


def _parent_prefix(parent, field):
    prefix = category_prefix(parent)
    if parent and not prefix:
        raise serializers.ValidationError({field: '请先从上到下补齐所属分类的缩写'})
    return prefix


class CategoryNumbering:
    """Expose one namespaced metadata key without granting writes to other keys."""

    def get_fields(self):
        fields = super().get_fields()
        if get_global_setting(WORKSPACE):
            fields[CODE] = serializers.CharField(
                source=f'metadata.{CODE}', required=False, max_length=MAX_PREFIX,
                label='本级分类缩写', help_text='仅填本级英文字母或数字，保存后不可修改',
            )
            if not isinstance(self.parent, serializers.ListSerializer):
                fields['stockroom_prefix'] = serializers.SerializerMethodField()
        return fields

    def get_stockroom_prefix(self, obj) -> str:
        return category_prefix(obj)

    def validate(self, data):
        data = super().validate(data)
        if CODE not in self.fields:
            return data
        instance = self.instance
        previous = instance.metadata.get(CODE) if instance else None
        code = data.pop('metadata', {}).get(CODE)
        if instance and code is None and 'parent' not in data:
            return data
        if instance and data.get('parent', instance.parent) != instance.parent and previous:
            code = previous
        if instance and code is None:
            return data
        if not code or not re.fullmatch('[A-Za-z0-9]+', code):
            raise serializers.ValidationError({CODE: '请填写本级缩写，仅限英文字母和数字'})
        code = code.lower()
        if previous and previous != code:
            raise serializers.ValidationError({CODE: '已保存的分类缩写不可修改'})
        parent = data.get('parent', instance.parent if instance else None)
        _join(_parent_prefix(parent, CODE), code, CODE)
        data['metadata'] = {**(instance.metadata if instance else {}), CODE: code}
        return data

    def save(self, **kwargs):
        if 'metadata' not in self.validated_data or CODE not in self.fields:
            return super().save(**kwargs)
        with transaction.atomic():
            _lock_namespace()
            categories = self.Meta.model.objects
            code = self.validated_data['metadata'][CODE]
            parent = self.validated_data.get('parent')
            if self.instance:
                current = categories.select_for_update().get(pk=self.instance.pk)
                if current.metadata.get(CODE) not in (None, '', code):
                    raise serializers.ValidationError({CODE: '该分类已编号，请刷新'})
                parent = self.validated_data.get('parent', current.parent)
                if current.parent_id != getattr(parent, 'pk', None):
                    from common.stockroom_folders import check_empty

                    check_empty(current)
                categories = categories.exclude(pk=current.pk)
            if categories.filter(parent=parent, metadata__stockroom_code=code).exists():
                raise serializers.ValidationError({CODE: '同级分类缩写已被占用'})
            return super().save(**kwargs)


def prepare_ipn(data, instance):
    """Compose before native model validation, never renumber an existing record."""
    if not get_global_setting(WORKSPACE):
        return data
    if instance and ('IPN' not in data or data['IPN'] == instance.IPN):
        return data
    if instance and instance.IPN:
        raise serializers.ValidationError({'IPN': '已保存的试剂编号不可修改'})
    code = (data.get('IPN') or '').replace('-', '_')
    if not re.fullmatch('[A-Za-z0-9]+(?:_[A-Za-z0-9]+)*', code):
        raise serializers.ValidationError({'IPN': '请填写本级编号，使用英文字母和数字，各段用下划线分隔'})
    template = data.get('variant_of', instance.variant_of if instance else None)
    category = data.get('category', instance.category if instance else None)
    if template:
        if code.count('_') != 1:
            raise serializers.ValidationError({'IPN': '只填等级和包装两段缩写，例如 ar_500'})
        if not template.IPN:
            raise serializers.ValidationError({'IPN': '请先补齐模板编号'})
        if category and template.category_id != category.pk:
            raise serializers.ValidationError({'category': '规格应与模板属于同一分类'})
        data['category'] = template.category
        prefix = template.IPN.replace('-', '_')
    else:
        prefix = _parent_prefix(category, 'IPN')
    data['IPN'] = _join(prefix, code.lower(), 'IPN')
    return data


class PartNumbering:
    """Run before native validation; serialize code allocation, not stock receipts."""

    def validate(self, data):
        return prepare_ipn(super().validate(data), self.instance)

    def save(self, **kwargs):
        ipn = self.validated_data.get('IPN')
        if not ipn or not get_global_setting(WORKSPACE):
            return super().save(**kwargs)
        with transaction.atomic():
            _lock_namespace()
            parts = self.Meta.model.objects
            if self.instance:
                current = parts.get(pk=self.instance.pk)
                if current.IPN and current.IPN != ipn:
                    raise serializers.ValidationError({'IPN': '已保存的试剂编号不可修改'})
                parts = parts.exclude(pk=current.pk)
            # Historical hyphenated IPNs generate the same underscore labels.
            parts = parts.annotate(prefix=Replace('IPN', Value('-'), Value('_')))
            if parts.filter(prefix__iexact=ipn).exists():
                raise serializers.ValidationError({'IPN': '完整编号已被占用，请更换缩写'})
            return super().save(**kwargs)


def next_bottle_serial(part):
    """Count archived and legacy labels without rewriting them."""
    from stock.models import StockItem

    prefix = part.IPN.replace('-', '_')
    pattern = re.compile(rf'(?:{re.escape(part.IPN)}|{re.escape(prefix)})[-_]([0-9]+)\+?')
    serials = StockItem.objects.filter(part=part, serial__isnull=False).values_list('serial', flat=True)
    highest = max((int(m[1]) for sn in serials.iterator() if (m := pattern.fullmatch(sn))), default=0)
    return f'{prefix}_{highest + 1:04d}'


def bottle_serial_input(part, serials, quantity):
    """Expand a bottle starting number with native batch syntax only for a batch."""
    if quantity > 1 and part.IPN and get_global_setting(WORKSPACE):
        prefix = re.escape(part.IPN.replace('-', '_'))
        if re.fullmatch(rf'{prefix}_[0-9]+', str(serials)):
            return f'{serials}+'
    return serials
