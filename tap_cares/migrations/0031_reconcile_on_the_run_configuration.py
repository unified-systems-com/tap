"""Reconcile authority and budget move to the run configuration (req-tap-cares-runconfig-reconcile).

The first of three: `RunConfiguration` gains `reconcile_authority` and `reconcile_budget`. Schema
only: no migration sets either field on any row (req-tap-cares-runconfig-reconcile-5). Both columns are nullable with no default, because the
fields exist only on a collector's configuration; "required" is judged where the component kind is
known, at batch close.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0030_workflow_entity_reverse_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="historicalrunconfiguration",
            name="reconcile_authority",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="historicalrunconfiguration",
            name="reconcile_budget",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="runconfiguration",
            name="reconcile_authority",
            field=models.BooleanField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="runconfiguration",
            name="reconcile_budget",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
