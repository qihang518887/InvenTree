"""Keep stockroom-only routes separate from native part routes."""

from django.conf import settings
from django.urls import path

from .stockroom_display import CategoryDisplay, PartDisplay
from .stockroom_tree import CategorySummary

urlpatterns = [
    path('stockroom-summary/', CategorySummary.as_view(), name='stockroom-summary'),
    path('category/<int:pk>/display/', CategoryDisplay.as_view(), name='stockroom-category-display'),
    path('<int:pk>/display/', PartDisplay.as_view(), name='stockroom-part-display'),
] if settings.STOCKROOM_PROFILE else []
