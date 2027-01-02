"""`run_configuration` at version 8 (req-tap-cares-runconfig-stamp-dimensions).

The data half of ``0037_stamp_dimensions_on_the_run_configuration`` (req-grid-entity-model-version
rule 18), in a migration of its own because one that rewrites rows does nothing else
(req-boot-upgrade-parity-9). Through core's adapter (``apply_version``): ``run_configuration`` 7 -> 8
is the identity, so no stored configuration gains a stamp here
(req-tap-cares-runconfig-stamp-dimensions-10). A grid that has never catalogued the type is left
alone: its first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record the type at its new version through core's adapter."""
    from tap_grid.version_migration import apply_version

    apply_version(apps, schema_editor, "run_configuration", to_version=8)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0037_stamp_dimensions_on_the_run_configuration"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3).
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "run_configuration moves to model version 8 with the stamp_dimensions field "
                "(req-tap-cares-runconfig-stamp-dimensions)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
