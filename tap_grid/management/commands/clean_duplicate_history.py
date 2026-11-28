"""Refuse simple_history's `clean_duplicate_history`: TAP never prunes history (req-grid-history-version-7).

A run configuration's revision is pinned by its history row, and version N is the Nth history row
(tap_grid/specs/spec-grid-history.md), so removing any row breaks every pin and every ordinal
after it. `tap_grid` comes before `simple_history` in INSTALLED_APPS, so this command shadows
simple_history's own.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Refused: TAP never prunes history rows (req-grid-history-version-7)."

    def run_from_argv(self, argv: list[str]) -> None:
        # Refuse before parsing, so simple_history's own flags (--auto, --days, ...) get this
        # message rather than an unknown-option error.
        self.stderr.write(f"CommandError: {_REFUSAL}")
        raise SystemExit(1)

    def create_parser(self, prog_name: str, subcommand: str, **kwargs: Any) -> Any:
        parser = super().create_parser(prog_name, subcommand, **kwargs)
        parser.add_argument("args", nargs="*")
        return parser

    def handle(self, *args: Any, **options: Any) -> None:
        raise CommandError(_REFUSAL)


_REFUSAL = (
    "clean_duplicate_history is refused: TAP never deletes or prunes history rows, because a revision is pinned "
    "by its history row and version N is the Nth row (req-grid-history-version-7)"
)
