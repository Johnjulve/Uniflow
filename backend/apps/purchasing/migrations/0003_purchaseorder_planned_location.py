import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inventory", "0001_initial"),
        ("purchasing", "0002_alter_purchaseorder_order_date"),
    ]

    operations = [
        migrations.AddField(
            model_name="purchaseorder",
            name="planned_location",
            field=models.ForeignKey(
                blank=True,
                help_text="Planned destination; actual receipt locations may differ.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="planned_purchase_orders",
                to="inventory.location",
            ),
        ),
    ]
