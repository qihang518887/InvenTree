"""Join the bottle workflow and upstream project code migration branches."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ('stock', '0133_stockitem_project_code'),
        ('stock', '0135_bottle_exhausted'),
    ]

    operations = []
