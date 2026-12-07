"""The versions `0020_job_request_provenance` raises, applied to this grid's rows.

The data half of `0020_job_request_provenance` (req-grid-entity-model-version rule 18). No stored value
changes, so every step is the identity: a stored job was started before credential provenance existed,
so its `request_provenance` is `{}`, the value for a run no credentialed request started (owner ruling
2026-12-06, Q13c).

- `collection_job` 6 -> 7, `emission_job` 2 -> 3, `action_job` 2 -> 3: `request_provenance`.

A migration of its own because one that rewrites rows does nothing else (req-boot-upgrade-parity-9). A
grid that has never held or catalogued a type is left alone: its first registration records the version
its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("collection_job", 7), ("emission_job", 3), ("action_job", 3))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0020_job_request_provenance"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: each step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "collection_job moves to model version 7, emission_job and action_job to 3, as each run's job "
                "records the credential provenance of the request that started it (owner ruling 2026-12-06, Q13c)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
