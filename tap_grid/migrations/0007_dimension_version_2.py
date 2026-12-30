"""Record dimension at model version 2, in a migration of its own.

A migration that rewrites rows does nothing else (req-boot-upgrade-parity-9): 0006 adds the
live-name constraint, and this one applies the version that constraint belongs to.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record dimension at version 2 (req-grid-entity-model-version rule 18). The step changes no row."""
    from tap_grid.version_migration import apply_version

    apply_version(apps, schema_editor, "dimension", to_version=2)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_grid", "0006_dimension_live_name_unique"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No dimension row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason="dimension moves to model version 2 with the live-name constraint (req-grid-dimension-reference-10, tap#1234)",
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are: reversing would leave
        # the catalog saying dimension is at version 2 with 0006 free to drop the constraint
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
