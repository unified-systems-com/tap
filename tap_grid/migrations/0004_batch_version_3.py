"""Record batch at model version 3, in a migration of its own.

A migration that rewrites rows does nothing else (req-boot-upgrade-parity-9): 0003 adds the
``write_identity`` column, and this one applies the version that column belongs to.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record batch at version 3 (req-grid-entity-model-version rule 18). The step changes no row."""
    from tap_grid.version_migration import apply_version

    apply_version(apps, schema_editor, "batch", to_version=3)


class Migration(migrations.Migration):

    dependencies = [
        ("tap_grid", "0003_batch_write_identity"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No batch row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason="batch moves to model version 3 with the write_identity column (req-grift-yield rule 1, tap#1173)",
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are: reversing would leave
        # the catalog saying batch is at version 3 with 0003 free to drop the column
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
