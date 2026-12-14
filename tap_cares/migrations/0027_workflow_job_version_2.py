"""WorkflowJob's version 2: the run convention joins the record (PR 5a).

The data half of raising `workflow_job` to model version 2 (req-grid-entity-model-version rule 18). The
schema half is 0026. Recording the new version through core's adapter is the only step, and no stored row
changes: the type is new on this branch and has no rows, so the step is the identity. Its own migration,
because one that rewrites rows does nothing else (req-boot-upgrade-parity-9). A grid that has never
catalogued the type is left alone: its first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

_VERSIONS = (("workflow_job", 2),)


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0026_workflow_job_run_fields"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason="workflow_job moves to model version 2 as the run convention joins its record (PR 5a)",
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
