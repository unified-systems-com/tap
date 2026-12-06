"""Run an action from the shell (req-tap-cares-action-surfaces).

Gated by ``cares.run_actions`` for the named operator (``--as``), who is recorded as the run's
requester. Starts the run through ``run_action``, the sole entry point, and prints the job's id.
Records ``manual_run_source = "shell"``.

    manage.py run_action <scope:key> [--configuration <entity id>] [--self-test-only] --as <username>
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.exceptions import ActionNotFoundError
from tap_cares.run_record import RunConfigurationSelectionError
from tap_cares.services import run_action
from tap_cares.services.action import _action_for


class Command(BaseCommand):
    help = "Run an action, as the named operator."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("action_registry", help="The Action's scope:key.")
        parser.add_argument("--configuration", default=None, help="The run configuration to use, by entity id.")
        parser.add_argument(
            "--self-test-only",
            action="store_true",
            help="Run only the action's self-test against this configuration; the action's work is not done.",
        )
        parser.add_argument(
            "--as", dest="operator", required=True, help="Username of the operator (must hold cares.run_actions)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            action = _action_for(options["action_registry"])
            with acting_as(operator):
                job = run_action(
                    action,
                    run_configuration=options["configuration"],
                    manual_run=True,
                    manual_run_source="shell",
                    self_test_only=options["self_test_only"],
                )
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (ActionNotFoundError, RunConfigurationSelectionError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        if job.refusal_reason:
            self.stdout.write(
                f"action {job.entity_id}: {job.status}, not started ({job.refusal_reason}); "
                f"blocked by {job.blocked_by_job_id}"
            )
            return
        if job.run_mode == "self_test_only":
            status = (job.self_test or {}).get("status", "not run")
            self.stdout.write(f"action {job.entity_id}: self-test {status}; {job.status}")
            return
        conclusion = f", conclusion {job.conclusion}" if job.conclusion else ""
        reason = f" ({job.conclusion_reason})" if job.conclusion_reason else ""
        self.stdout.write(f"action {job.entity_id}: {job.status}{conclusion}{reason}")
