"""`manage.py backup` — the full backup, for operators used to management commands.

A thin wrapper (`req-tap-backup-command-2`): it hands its arguments to ``tap.backup.main`` unchanged
and exits with its status, adding no behaviour. ``tap.backup`` is settings-free and also runs as
``python -m tap.backup``; ``tap_boot`` owns this wrapper because restore loads an installation (owner ruling Q415).
Spec: ``specs/spec-tap-backup.md``.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from tap import backup


class Command(BaseCommand):
    help = "TAP full backup: create, verify or restore an archive (python -m tap.backup --help)."

    requires_system_checks: list[str] = []

    def run_from_argv(self, argv: list[str]) -> None:
        """Delegate ``manage.py backup <args>`` to ``tap.backup`` with the same arguments."""
        raise SystemExit(backup.main(argv[2:]))
