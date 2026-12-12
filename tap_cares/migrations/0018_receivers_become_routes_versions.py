"""Receivers became tap_api routes (ruling l1, unified-systems-com/tap#1766): the stored rows carried.

The data half (req-grid-entity-model-version rule 18), in a migration of its own because one that
rewrites rows does nothing else (req-boot-upgrade-parity-9). Through core's adapter (``apply_version``):
``run_configuration`` 4 -> 5 drops the receiver limits, the desired state and the activation binding;
``receiver`` 2 -> 3 and ``reception_job`` 1 -> 2 refuse every stored row, which names no route and no
credential kind. Nothing is backfilled: a grid holding one is reloaded (there are no field deployments,
owner note 2026-11-13), and boot's reconcile then writes one node per switched route. A grid that holds no
row of a type is left alone.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("run_configuration", 5), ("receiver", 3), ("reception_job", 2))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter, carrying its stored rows."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0017_receivers_become_routes"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "run_configuration moves to model version 5, receiver to 3 and reception_job to 2, as receivers "
                "become tap_api routes (ruling l1, tap#1766)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
