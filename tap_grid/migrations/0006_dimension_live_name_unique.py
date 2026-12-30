"""One live Dimension node per name, kept by the database (req-grid-dimension-reference-10).

Owner ruling 2026-12-29: duplicate dimension names are prevented by a uniqueness constraint. The
model already refuses a taken name when a node is written; this closes the gap two writers at once
leave. TAP 0.10 starts only on a fresh grid, so there are no rows to reconcile first.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tap_grid", "0005_grid_data_floor"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="dimension",
            constraint=models.UniqueConstraint(
                condition=models.Q(("spine_deleted_at__isnull", True)),
                fields=("name",),
                name="tap_dimension_live_name_unique",
            ),
        ),
    ]
