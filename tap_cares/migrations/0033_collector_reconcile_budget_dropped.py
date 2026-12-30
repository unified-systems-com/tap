"""`Collector.reconcile_budget` is dropped (req-tap-cares-runconfig-reconcile-4).

The last of three, after ``0032_reconcile_on_the_run_configuration_versions`` carried the stored rows. A
run's budget is its configuration's, so nothing reads the collector's.
"""

from django.db import migrations

from tap.migration_transforms import Drop


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0032_reconcile_on_the_run_configuration_versions"),
    ]

    # Declared on the live table and on its history table, so the upgrade harness checks the drop
    # rather than failing it (req-boot-upgrade-parity-8).
    tap_transforms = tuple(
        Drop(
            table=table,
            columns=("reconcile_budget",),
            reason="a run's reconcile budget is its configuration's (req-tap-cares-runconfig-reconcile-4)",
        )
        for table in ("tap_cares_collector", "tap_cares_historicalcollector")
    )

    operations = [
        migrations.RemoveField(
            model_name="collector",
            name="reconcile_budget",
        ),
        migrations.RemoveField(
            model_name="historicalcollector",
            name="reconcile_budget",
        ),
    ]
