"""`collection_job` at version 6, applied to this grid's rows.

Version 6 widens the `refusal_reason` vocabulary: a run refused because the instance's import
workers had no room for it says `import_workers_refused`, where before the only refusal was an
overlap's (req-tap-cares-collector-parallel rule 20; maintainer ruling, make-it-fast Q181a,
2026-12-05). The column is unchanged, so there is no schema half, and no stored value changes: a
record written before the value existed carries one of the two that remain valid, so the step is
the identity.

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

    apply_version(apps, schema_editor, "collection_job", to_version=6)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0009_run_configuration_version_3"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "collection_job moves to model version 6 as refusal_reason gains import_workers_refused "
                "(req-tap-cares-collector-parallel rule 20, tap#1588)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
