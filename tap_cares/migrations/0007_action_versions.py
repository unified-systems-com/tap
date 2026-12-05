"""The versions the action raises on three existing types, applied to this grid's rows.

The data half of `0006_action` (req-grid-entity-model-version rule 18). Each type's edge rules
widened to admit the action, and no stored value changes, so every step is the identity:

- `schedule_fire` 3 -> 4: a fire may also trigger an action run (`TRIGGERED_ACTION`);
- `run_configuration` 1 -> 2: a configuration may also configure an action;
- `CONFIGURES` 1 -> 2: the edge's target may also be an action.

A migration of its own because one that rewrites rows does nothing else
(req-boot-upgrade-parity-9). A grid that has never held or catalogued a type is left alone: its
first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("schedule_fire", 4), ("run_configuration", 2), ("CONFIGURES", 2))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0006_action"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: each step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "schedule_fire moves to model version 4, and run_configuration and CONFIGURES to 2, as their "
                "edge rules widen to admit the action (req-tap-cares-action-job, req-tap-cares-runconfig-action, "
                "tap#1607)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
