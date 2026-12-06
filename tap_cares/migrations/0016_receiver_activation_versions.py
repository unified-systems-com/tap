"""The versions receiver activation raises, applied to this grid's rows.

The data half of `0015_receiver_activation` (req-grid-entity-model-version rule 18). No stored value
changes, so every step is the identity:

- `run_configuration` 3 -> 4: a configuration may also configure a receiver, and carries
  `receiver_limits`, `desired_state` and the activation binding; a stored configuration sets none of
  them, so it stays inactive with no limits, as a receiver installs (req-tap-cares-receiver-activation);
- `receiver` 1 -> 2: the observed health, `pending_reload` and `last_self_test`; a stored receiver has
  observed nothing yet;
- `CONFIGURES` 2 -> 3: the edge's target may also be a receiver.

A migration of its own because one that rewrites rows does nothing else
(req-boot-upgrade-parity-9). A grid that has never held or catalogued a type is left alone: its
first registration records the version its class declares.
"""

from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

# Type slug -> the version this migration carries its stored rows to.
_VERSIONS = (("run_configuration", 4), ("receiver", 2), ("CONFIGURES", 3))


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each type at its new version through core's adapter. No step changes a row."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version in _VERSIONS:
        apply_version(apps, schema_editor, type_slug, to_version=to_version)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0015_receiver_activation"),
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The version steps rewrite one catalog value per type, and say so for the upgrade harness
    # (req-boot-upgrade-parity-3). No typed row changes: each step is the identity.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "run_configuration moves to model version 4, receiver to 2 and CONFIGURES to 3, as a receiver "
                "gains its run configuration, its activation binding and its observed health "
                "(req-tap-cares-receiver-activation, tap#1662)"
            ),
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
