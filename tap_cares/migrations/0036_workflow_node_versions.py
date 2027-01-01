"""The versions the workflow node and the workflow start raise, applied to this grid's rows.

The data half of ``0035_workflow_node_and_run_configuration`` (req-grid-entity-model-version rule 18). No
stored value changes, so every step is the identity:

- ``run_configuration`` 6 -> 7: a configuration may also configure a workflow (req-tap-cares-workflow-node, Q500);
- ``CONFIGURES`` 3 -> 4: the edge's target may also be a workflow;
- ``workflow_job`` 3 -> 4: the run's configuration record, its idempotency key, its refusal and its request
  provenance. Nothing created a workflow job before this version, so there is no stored row to carry;
- ``schedule_fire`` 4 -> 5: a fire may also trigger a workflow run (``TRIGGERED_WORKFLOW``).

A migration of its own because one that rewrites rows does nothing else (req-boot-upgrade-parity-9). A grid
that has never held or catalogued a type is left alone: its first registration records the version its class
declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("run_configuration", 7), ("CONFIGURES", 4), ("workflow_job", 4), ("schedule_fire", 5))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0035_workflow_node_and_run_configuration"),
        ("tap_grid", "0008_history_subject_index"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: each step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "run_configuration moves to model version 7, CONFIGURES to 4, workflow_job to 4 and schedule_fire to 5, "
                "as a workflow gains its grid node, its run configuration and its schedule "
                "(req-tap-cares-workflow-node, tap#1894)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
