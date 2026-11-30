"""Add timestamps for the bottle lifecycle."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Record opening, empty return, and archive dates independently."""

    dependencies = [
        ('stock', '0133_stock_item_loan'),
    ]

    operations = [
        migrations.AddField(
            model_name='stockitem',
            name='bottle_archived_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='stockitem',
            name='empty_returned_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
        migrations.AddField(
            model_name='stockitem',
            name='opened_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
    ]
