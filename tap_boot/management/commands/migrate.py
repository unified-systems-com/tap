"""`manage.py migrate` — Django's migrate, with the shallow reload on its forward plan (tap#1275).

Exactly Django's command (every option, every signal, the same output) run inside
``tap_boot.shallow_reload.installed()``, which re-renders only the model each migration operation
touched instead of every model that shares a foreign key target with it. ``TAP_MIGRATE_SHALLOW_RELOAD=0``
makes it Django's command unchanged. See ``tap_boot.shallow_reload`` and ``req-boot-shallow-reload`` in
``specs/spec-tap-boot-v0.md``.

Before anything migrates, it runs the schema preflight the entrypoint runs (``check_schema_floor``,
``req-boot-schema-floor``): a migrate run by hand on a database from before a floor would otherwise
record the floor's marker migration, and every later boot would pass it. A refusal exits
``REFUSED_EXIT_CODE`` with the preflight's message, and nothing is migrated.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.core.management.commands.migrate import Command as DjangoMigrateCommand

from tap_boot import shallow_reload
from tap_boot.schema_floor import REFUSED_EXIT_CODE, SchemaFloorRefused, check_schema_floor


# BaseCommand is already DjangoMigrateCommand's base; naming it again changes nothing in the MRO and lets a
# static analyser that does not follow the alias (Sonar S8443) see that this is a management command.
class Command(DjangoMigrateCommand, BaseCommand):
    def handle(self, *args: Any, **options: Any) -> None:
        try:
            check_schema_floor(options["database"])
        except SchemaFloorRefused as exc:
            raise CommandError(str(exc), returncode=REFUSED_EXIT_CODE) from exc
        with shallow_reload.installed():
            if not shallow_reload.enabled() and options["verbosity"] >= 2:
                self.stdout.write(f"Shallow reload off ({shallow_reload.ENV}); Django's reload throughout.")
            super().handle(*args, **options)
