"""`manage.py migration_transforms` — every migration's declared data transforms, as JSON (req-boot-upgrade-parity-3).

Prints ``{"<app>.<migration>": [{"table", "columns", "reason"}, ...]}`` for every migration on disk
that declares ``tap_transforms`` (``tap.migration_transforms``), so the settings-free upgrade
harness learns which columns the migrations it applied may rewrite. A malformed declaration fails
the command, naming the migration.
"""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db.migrations.loader import MigrationLoader

from tap.migration_transforms import TransformDeclarationError, declared


class Command(BaseCommand):
    help = "Print every migration's declared data transforms (tap_transforms) as JSON."

    def handle(self, *args: Any, **options: Any) -> None:
        loader = MigrationLoader(None, ignore_no_migrations=True)
        found: dict[str, list[dict[str, Any]]] = {}
        for (app_label, name), migration in sorted(loader.disk_migrations.items()):
            try:
                transforms = declared(migration)
            except TransformDeclarationError as exc:
                raise CommandError(str(exc)) from exc
            if transforms:
                found[f"{app_label}.{name}"] = [transform.as_json() for transform in transforms]
        self.stdout.write(json.dumps(found, sort_keys=True))
