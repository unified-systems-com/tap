"""`manage.py check_schema_floor` — refuse a database whose migration history predates the floor.

The boot's schema preflight (``tap_boot.schema_floor``, ``req-boot-schema-floor`` in
``specs/spec-tap-boot-v0.md``). The entrypoint runs it before it chooses a road, ahead of
``createcachetable`` and ``migrate_from_models``/``migrate``; a refusal names the apps, the floor
and the reload command, and the boot aborts. A refusal exits ``REFUSED_EXIT_CODE`` (3); any other failure keeps its own
status, so the entrypoint reports it as a preflight that never reached a verdict
(``req-boot-schema-floor-7``). Reads ``django_migrations``; writes nothing.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DEFAULT_DB_ALIAS

from tap_boot.schema_floor import REFUSED_EXIT_CODE, SchemaFloorRefused, check_schema_floor


class Command(BaseCommand):
    help = "Refuse a database whose TAP-owned migration history predates TAP's compatibility floor."

    # No system checks: this runs before createcachetable, when the tap_health E001 cache-table
    # check would fail on a new database for a reason that is not this command's.
    requires_system_checks: list[str] = []

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--database", default=DEFAULT_DB_ALIAS, help="Database alias (default: default).")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            check_schema_floor(options["database"])
        except SchemaFloorRefused as exc:
            # A refusal exits REFUSED_EXIT_CODE, so the entrypoint can tell a floor verdict from a
            # preflight that never ran (req-boot-schema-floor-7).
            raise CommandError(str(exc), returncode=REFUSED_EXIT_CODE) from exc
        self.stdout.write("Schema floor: no TAP-owned migration history from before the floor.")
