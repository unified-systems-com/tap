"""Three versions whose rows were carried before the adapter existed are recorded on this grid.

`collection_job` went to version 4 and then 5, and `emission_job` to 2, in the release that gave
runs their convention and their report (v0.6.4). The rows were converted by this app's own
statements:

- `0003_collection_job_run_states`: the old states fold into the run states and the start times
  move (`collection_job` 3 -> 4);
- `0005_run_report_conclusions`: a closed run's conclusion follows from its status
  (`collection_job` 4 -> 5, `emission_job` 1 -> 2).

Neither recorded the version it had applied (req-grid-entity-model-version rule 18). So a grid
created before that release, and upgraded, holds rows that are version 5 and 2 records under a
catalog that still says 3 and 1. Nothing failed until a later migration tried to carry the type
further and found the catalog two versions behind: `collection_job` to 6 aborted boot on such a
grid (Issue# 1717 - tap, found by a real run of PR# 1715 - tap, 2026-12-05).

This migration records the three versions. The steps' functions are not run again: the rows'
values are already what the steps produce, and a version-3 step would refuse a version-5 row.
What the earlier migrations left undone is done, entry by entry (rule 34). Such a grid has kept
running, so it holds jobs from before the upgrade beside jobs written since, and the catalog's
version says nothing about which a row is. A FLIP entry names the batch that asserted the field.
What dates the assertion is the record of that batch writing the row (its batch events), never
the time the batch was opened: a run opens one batch and writes through it until it ends. An
entry is carried by its step's declaration (rule 31) only when every write its batch made to the
row is before 0003 or 0005 was applied here. Every other entry is left exactly as it is, and one
whose assertion cannot be dated (no record of its batch writing the row, or writes on both sides)
is left too and counted. The counts are logged for each type, so an operator sees how much was
moved and how much was left. A grid created at v0.6.4 or later registered the types at the
versions their classes declare, and is left alone, as is a grid that has never held or catalogued
them.

A migration of its own because one that rewrites rows does nothing else
(req-boot-upgrade-parity-9).
"""

import logging
from typing import Any

from django.db import migrations

from tap.migration_transforms import Transform

logger = logging.getLogger(__name__)

# Type slug, the version recorded, and the migration that carried the rows' values to it.
_CARRIED = (
    ("collection_job", 4, "tap_cares.0003_collection_job_run_states"),
    ("collection_job", 5, "tap_cares.0005_run_report_conclusions"),
    ("emission_job", 2, "tap_cares.0005_run_report_conclusions"),
)


def forwards(apps: Any, schema_editor: Any) -> None:
    """Record each version through core's adapter, which carries the FLIP maps and no value."""
    from tap_grid.version_migration import apply_version

    for type_slug, to_version, carried_by in _CARRIED:
        report = apply_version(apps, schema_editor, type_slug, to_version=to_version, carried_by=carried_by)
        # What the repair did and what it left, said here because nothing else reads the report:
        # an entry it could not date is left as it is, and the operator is told how many.
        logger.log(
            logging.WARNING if report.flip_unplaced else logging.INFO,
            "[bd6e] %s recorded at model version %s (values carried by %s): applied %s, %s row(s) read, "
            "%s changed, %s FLIP entr(ies) dated before the conversion, %s changed, %s left undated. %s",
            type_slug,
            to_version,
            carried_by,
            report.applied,
            report.rows,
            report.changed,
            report.flip_dated_before,
            report.flip_moved,
            report.flip_unplaced,
            report.note,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0009_run_configuration_version_3"),
    ]

    # For the upgrade harness (req-boot-upgrade-parity-3): the catalog value of each type, and on
    # a grid that held rows from before v0.6.4, the FLIP map of each row that still has an entry
    # asserted before the upgrade which the two steps move or drop. No other value of a row
    # changes, and a row written since the upgrade is not written at all.
    tap_transforms = (
        Transform(
            table="tap_entity_type",
            columns=("model_version",),
            reason=(
                "collection_job is recorded at model version 5 and emission_job at 2: their rows were carried "
                "by 0003 and 0005, which did not record it (req-grid-entity-model-version rule 18, tap#1717)"
            ),
        ),
        *(
            Transform(
                table=table,
                columns=("flip_map",),
                reason=(
                    "the FLIP entries of fields the run convention and the run report renamed, derived or "
                    "dropped are carried by the steps' declarations (req-grid-entity-model-version rule 31, "
                    "tap#1717)"
                ),
            )
            for table in ("tap_cares_collection_job", "tap_cares_emission_job")
        ),
    )

    operations = [
        # Irreversible, as the other steps that raise an applied version are
        # (req-grid-entity-model-version rule 3).
        migrations.RunPython(forwards),
    ]
