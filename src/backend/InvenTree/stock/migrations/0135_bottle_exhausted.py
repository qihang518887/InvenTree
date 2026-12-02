"""Record manual bottle exhaustion independently of stock quantity."""

from django.db import migrations, models


class Migration(migrations.Migration):
    """Leave existing quantities and historical lifecycle timestamps unchanged."""

    dependencies = [('stock', '0134_bottle_lifecycle')]

    operations = [
        migrations.AddField(
            model_name='stockitem',
            name='exhausted_at',
            field=models.DateTimeField(editable=False, null=True),
        ),
    ]
