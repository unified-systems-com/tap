"""Run an emitter from the shell: the explicit-intent door (req-tap-cares-v0-emitter-12).

Gated by ``cares.run_emitters`` for the named operator (``--as``). Defaults to a dry run; it sends
only with ``--send``, and then only when the configuration is armed and not stale (otherwise the
run is still a dry run, with ``unarmed`` or ``arm_stale`` as the reason). Records
``manual_run_source = "shell"``.

    manage.py run_emitter <scope:key> [--configuration <entity id>] [--send] --as <username>
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.exceptions import EmitterNotFoundError
from tap_cares.run_record import RunConfigurationSelectionError
from tap_cares.services import run_emission
from tap_cares.services.emission import _emitter_for


class Command(BaseCommand):
    help = "Run an emitter (a dry run unless --send), as the named operator."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("emitter_registry", help="The Emitter's scope:key.")
        parser.add_argument("--configuration", default=None, help="The run configuration to use, by entity id.")
        parser.add_argument("--send", action="store_true", help="Send, if the configuration is armed and not stale.")
        parser.add_argument(
            "--self-test",
            action="store_true",
            help="Run only the emitter's self-test against this configuration's credential; send nothing.",
        )
        parser.add_argument(
            "--as", dest="operator", required=True, help="Username of the operator (must hold cares.run_emitters)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            emitter = _emitter_for(options["emitter_registry"])
            if options["self_test"] and options["send"]:
                raise CommandError("--self-test sends nothing; it cannot be combined with --send")
            with acting_as(operator):
                job = run_emission(
                    emitter,
                    dry_run=not options["send"],
                    run_configuration=options["configuration"],
                    manual_run=True,
                    manual_run_source="shell",
                    self_test_only=options["self_test"],
                )
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (EmitterNotFoundError, RunConfigurationSelectionError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        if job.run_mode == "self_test_only":
            status = (job.self_test or {}).get("status", "not run")
            self.stdout.write(f"emission {job.entity_id}: self-test {status}; {job.status}")
            return
        reason = f" ({job.dry_run_reason})" if job.dry_run else ""
        self.stdout.write(
            f"emission {job.entity_id}: {job.status}, outcome {job.outcome}, "
            f"{'dry run' if job.dry_run else 'sent'}{reason}; {len(job.sends or [])} attempt(s)"
        )
