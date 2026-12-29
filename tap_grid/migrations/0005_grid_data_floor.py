"""The first migration of the 0.10 line: it marks a database as holding 0.10 grid data, and changes nothing.

TAP 0.10 starts only on a fresh grid (``req-boot-schema-floor``, ``tap.compat_floor.GRID_DATA_FLOOR``;
owner ruling 2026-12-29). The schema preflight refuses, before anything migrates, a database that
records ``tap_grid`` migrations but not this one: its grid data was written by an older release. A
fresh database records it on its first migrate, whether built from the models or migrated, and every
later boot finds it.
"""

from typing import Any, ClassVar

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("tap_grid", "0004_batch_version_3"),
    ]

    # Nothing: the migration is the marker.
    operations: ClassVar[list[Any]] = []
