"""`run_configuration` at version 3, applied to this grid's rows.

The data half of `0008_run_configuration_import_workers` (req-grid-entity-model-version rule 18).
Version 3 adds `import_workers` (req-tap-cares-collector-parallel rule 11). No stored value changes:
a configuration written before the field existed declares no workers, which is what an unset field
means, so the step is the identity.

A migration of its own because one that rewrites rows does nothing else
(req-boot-upgrade-parity-9). A grid that has never held or catalogued the type is left alone: its
first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record the type at its new version through core's adapter. The step changes no row."""
    from tap_grid.version_migration import apply_version

    apply_version(apps, schema_editor, "run_configuration", to_version=3)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0008_run_configuration_import_workers"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "run_configuration moves to model version 3 as it gains import_workers "
                "(req-tap-cares-collector-parallel rule 11, tap#1588)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
