"""`run_configuration` at version 6 and `collector` at version 3 (req-tap-cares-runconfig-reconcile).

The data half of ``0031_reconcile_on_the_run_configuration`` (req-grid-entity-model-version rule 18), in
a migration of its own because one that rewrites rows does nothing else (req-boot-upgrade-parity-9).
Through core's adapter (``apply_version``): ``run_configuration`` 5 -> 6 is the identity, so no stored
configuration gains a switch or a budget here (req-tap-cares-runconfig-reconcile-5); ``collector`` 2 -> 3
drops ``reconcile_budget``, which nothing reads once the configuration owns the budget
(req-tap-cares-runconfig-reconcile-4). A grid that has never catalogued a type is left alone: its first
registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("run_configuration", 6), ("collector", 3))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0031_reconcile_on_the_run_configuration"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3).
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "run_configuration moves to model version 6 and collector to 3, as the reconcile budget moves "
                "to the run configuration (req-tap-cares-runconfig-reconcile)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
