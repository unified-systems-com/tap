"""`action_job` at version 2, applied to this grid's rows.

The data half of `0012_action_job_effects` (req-grid-entity-model-version rule 18). Version 2 adds
`effects`, the list of the effects a run announced (req-tap-cares-action-context-8). No stored value
changes: a job written before the field existed lists no effect, which is the column's default, so
the step is the identity. Its `effects_recorded` count stays what it was; core does not invent
entries for effects announced before there was a list.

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

    apply_version(apps, schema_editor, "action_job", to_version=2)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0012_action_job_effects"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "action_job moves to model version 2 as it gains effects, the list of the effects a run "
                "announced (req-tap-cares-action-context-8, tap#1629)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
