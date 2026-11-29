"""`manage.py reset_baselines` — reset every in-repository TAP app's chain to one ``0001_baseline``.

``req-boot-reset-baselines`` in ``specs/spec-tap-boot-v0.md``; the module is
``tap_boot.reset_baselines``. Run it through ``scripts/reset-baselines``, which loads only the
in-repository plugins. ``--check`` audits the chains and changes nothing.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_boot import reset_baselines


class Command(BaseCommand):
    help = "Delete every in-repository TAP app's migration chain and generate one 0001_baseline from the models."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--check", action="store_true", help="Audit the chains and refuse what would be lost; change nothing."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        chain_targets = reset_baselines.targets()
        if not chain_targets:
            raise CommandError("no in-repository TAP app with a migrations package is installed")
        self.stdout.write("Apps: " + ", ".join(f"{t.label} ({len(t.chain())} migration(s))" for t in chain_targets))
        try:
            dropped = reset_baselines.check(chain_targets)
        except reset_baselines.ResetRefused as exc:
            raise CommandError(str(exc)) from exc
        for effect in dropped:
            self.stdout.write(f"  dropped, audited: {effect.describe()} — {reset_baselines.AUDITED[effect.key]}")
        if options["check"]:
            self.stdout.write("Check only: nothing deleted or generated.")
            return
        generated = reset_baselines.reset(chain_targets)
        for label, names in sorted(generated.items()):
            self.stdout.write(f"  {label}: {', '.join(names)}")
        problems = reset_baselines.verify(chain_targets)
        if problems:
            raise CommandError("the generated baselines are not right:\n  " + "\n  ".join(problems))
        self.stdout.write("Reset: every app has one 0001_baseline, and makemigrations --check is clean.")
