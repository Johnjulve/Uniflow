from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="stockmovement",
            name="unit_sale_price",
            field=models.DecimalField(
                blank=True,
                decimal_places=4,
                help_text="Unit sales price captured for a sale movement; null when unknown or not applicable.",
                max_digits=14,
                null=True,
            ),
        ),
    ]
