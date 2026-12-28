"""Mark every batch that exists now as opened before the cutover, and no batch opened after it.

The cutover is the release that builds `req-grid-flip-nested` rule 12 (owner rulings Q373b and Q376b,
2026-12-28). A batch opened before it recorded its identity under rules that no longer hold, so its
identity is unknown and no later write joins it or re-executes it (`req-grift-yield` rule 1).

The column is added with true as its default, which the database fills into every existing row, and
the default then becomes false, so every batch opened from here on is marked as opened after the
cutover. No code reads or rewrites a row.
"""

from typing import Any

from django.db import migrations, models

from tap.migration_transforms import Transform

HELP = (
    "True on a batch opened before the release that records ownership per key: its identity is "
    "unknown, so no later write joins it or re-executes it."
)


def _field(default: bool) -> Any:
    return models.BooleanField(default=default, editable=False, help_text=HELP)


class Migration(migrations.Migration):
    dependencies = [
        ("tap_grid", "0004_batch_version_3"),
    ]

    # The new column is filled for every existing row, and says so for the upgrade harness
    # (req-boot-upgrade-parity-3).
    tap_transforms = (
        Transform(
            table="tap_batch",
            columns=("opened_before_cutover",),
            reason="every batch that exists at the cutover is marked as opened before it (req-grift-yield rule 1, Q373b)",
        ),
    )

    operations = [
        # Every batch, and every history row of one, that exists when this runs was opened before
        # the cutover.
        migrations.AddField(model_name="batch", name="opened_before_cutover", field=_field(True)),
        migrations.AddField(model_name="historicalbatch", name="opened_before_cutover", field=_field(True)),
        # Every batch opened from here on was opened after it.
        migrations.AlterField(model_name="batch", name="opened_before_cutover", field=_field(False)),
        migrations.AlterField(model_name="historicalbatch", name="opened_before_cutover", field=_field(False)),
    ]
