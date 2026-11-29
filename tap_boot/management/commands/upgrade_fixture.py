"""`manage.py upgrade_fixture write|verify` — the populated upgrade fixture (req-boot-upgrade-parity).

``write`` populates a freshly built database through the service and GRIFT surface;
``verify`` reads it back with this release's models and fails, listing every difference, when it
no longer holds what the fixture wrote. ``tap.schema_parity``'s upgraded road runs ``write`` on the
source database and ``verify`` on the upgraded one; see ``tap_boot.upgrade_fixture``.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_boot import upgrade_fixture


class Command(BaseCommand):
    help = "Write the populated upgrade fixture into this database, or verify that it still holds it."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("action", choices=("write", "verify"))
        parser.add_argument(
            "--fixture-version",
            type=int,
            default=None,
            help=f"Fixture version (write: default {upgrade_fixture.FIXTURE_VERSION}; verify: the one the database records).",
        )
        parser.add_argument(
            "--exempt",
            action="append",
            default=[],
            metavar="TABLE.COLUMN",
            help="verify: a column an applied migration declares it transforms (repeatable).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        version = options["fixture_version"]
        if options["action"] == "write":
            try:
                upgrade_fixture.write(version or upgrade_fixture.FIXTURE_VERSION)
            except upgrade_fixture.FixtureError as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(f"wrote upgrade fixture v{version or upgrade_fixture.FIXTURE_VERSION}")
            return
        exempt: dict[str, set[str]] = {}
        for item in options["exempt"]:
            table, _, column = item.rpartition(".")
            if not table or not column:
                raise CommandError(f"--exempt takes TABLE.COLUMN, got {item!r}")
            exempt.setdefault(table, set()).add(column)
        problems = upgrade_fixture.verify(version, exempt)
        if problems:
            raise CommandError("the upgrade fixture lost its meaning:\n" + upgrade_fixture.describe(problems))
        self.stdout.write(f"upgrade fixture v{version or upgrade_fixture.recorded_version()} holds")
