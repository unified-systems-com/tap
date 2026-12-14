"""The run types' versions for the parent link: collection 9, emission 5, action 4, workflow 3 (PR 5b).

The data half of the parent-link fields in 0028 (req-grid-entity-model-version rule 18). Recording each
type at its new version through core's adapter is the only step, and no stored row changes: a record
below the new version has no parent, so the new fields are their defaults. Its own migration, because one
that rewrites rows does nothing else (req-boot-upgrade-parity-9). A grid that has never catalogued a type
is left alone: its first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

_VERSIONS = (
    ("collection_job", 9),
    ("emission_job", 5),
    ("action_job", 4),
    ("workflow_job", 3),
)


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0028_workflow_parent_link"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: each step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason="collection_job, emission_job, action_job and workflow_job move to their parent-link versions (PR 5b)",
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
