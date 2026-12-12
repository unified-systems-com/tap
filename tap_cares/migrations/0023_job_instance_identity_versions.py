"""The versions `0022_job_instance_identity` raises, applied to this grid's rows.

The data half of `0022_job_instance_identity` (req-grid-entity-model-version rule 18). No stored value
changes, so every step is the identity: a stored job confirmed no instance, so its `instance_kind`,
`instance_name` and `instance_id` are null (owner ruling IR5, req-tap-cares-secrets-instance).

- `collection_job` 7 -> 8, `emission_job` 3 -> 4.

A migration of its own because one that rewrites rows does nothing else (req-boot-upgrade-parity-9). A
grid that has never held or catalogued a type is left alone: its first registration records the version
its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("collection_job", 8), ("emission_job", 4))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0022_job_instance_identity"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: each step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "collection_job moves to model version 8 and emission_job to 4, as each run's job records the "
                "vendor instance it confirmed (owner ruling IR5)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
