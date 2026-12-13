"""Stockroom directory totals, grouped by direct children without fetching bottles."""

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404

from rest_framework import serializers
from rest_framework.generics import GenericAPIView
from rest_framework.response import Response

from part.models import Part, PartCategory
from stock.models import StockItem


class Counts(serializers.Serializer):
    total = serializers.IntegerField()
    opened = serializers.IntegerField()
    unopened = serializers.IntegerField()


class NodeCounts(Counts):
    pk = serializers.IntegerField()


class TreeCounts(Counts):
    categories = NodeCounts(many=True)
    parts = NodeCounts(many=True)


def counts():
    return {'total': 0, 'opened': 0, 'unopened': 0}


class CategorySummary(GenericAPIView):
    """Count unexhausted serialized bottles in the requested category subtree."""

    queryset = PartCategory.objects.all()
    serializer_class = TreeCounts
    role_required = 'stock.view'

    def get(self, request):
        from stock.api import bottle_inventory_scope

        pk = serializers.IntegerField(min_value=0).run_validation(request.query_params.get('parent', 0))
        parent = get_object_or_404(self.get_queryset(), pk=pk) if pk else None
        descendants = parent.get_descendants() if parent else self.get_queryset()
        # Native tree order visits each parent before its descendants. Share one
        # counter per visible child, even if its stock lives many levels deeper.
        branches = {}
        children = []
        for node, ancestor in descendants.values_list('pk', 'parent_id'):
            if ancestor == (pk or None):
                branches[node] = {'pk': node, **counts()}
                children.append(branches[node])
            else:
                branches[node] = branches[ancestor]

        parts = Part.objects.filter(category=parent, trackable=True, is_template=False)
        direct = {key: {'pk': key, **counts()} for key in parts.values_list('pk', flat=True)}
        bottles = StockItem.objects.filter(
            bottle_inventory_scope(), exhausted_at__isnull=True,
            part__trackable=True, part__is_template=False,
        )
        if parent:
            bottles = bottles.filter(part__category__in=parent.get_descendants(include_self=True))
        totals = counts()
        for row in bottles.order_by().values('part_id', 'part__category_id').annotate(
            total=Count('pk'), opened=Count('pk', filter=Q(opened_at__isnull=False))
        ):
            bucket = direct.get(row['part_id']) or branches.get(row['part__category_id'])
            if bucket is None:
                continue
            row['unopened'] = row['total'] - row['opened']
            for key in totals:
                bucket[key] += row[key]
                totals[key] += row[key]
        return Response({**totals, 'categories': children, 'parts': list(direct.values())})
