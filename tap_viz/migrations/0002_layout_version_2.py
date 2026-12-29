"""Layout's version 2: ``definition.js_file`` takes one form (req-viz-layout-dual-mode-5).

The data half of raising `layout` to model version 2 (req-grid-entity-model-version rule 18). There is
no schema half: no column changes. Recording the new version through core's adapter is the only step,
and it rewrites no value. A stored layout whose module path is not in the accepted form is refused by
name, and the migration changes nothing. A migration of its own because one that rewrites rows does
nothing else (req-boot-upgrade-parity-9). A grid that has never catalogued the type is left alone: its
first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

_VERSIONS = (("layout", 2),)


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_viz", "0001_baseline"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version step rewrites one catalog value, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: the step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason="layout moves to model version 2 as definition.js_file takes one form, a relative static path",
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
