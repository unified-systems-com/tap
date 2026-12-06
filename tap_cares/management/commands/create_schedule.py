"""Create a schedule for one run configuration, as the named operator (req-tap-cares-scheduler-command).

Calls ``tap_cares.services.create_schedule`` and adds no rule of its own: the service decides who
may schedule what (``cares.manage_schedules``, or ``cares.schedule_emitters`` for an emitter's
configuration), validates the cron expression, and writes the schedule and its
``SCHEDULED_TARGET`` edge in one batch. The operator (``--as``) is bound before the configuration
is looked up, and the lookup is the service's, behind its gate: an operator who may not schedule
is refused without learning whether the configuration exists. As with ``run_action`` and
``arm_emitter``, the shell is a trusted surface: ``--as`` is a claim, the capability check is real.

    manage.py create_schedule <run configuration entity id> --name <name> --cron "<expression>" --as <username>
        [--description <text>] [--disabled] [--max-active-runs <n>]

``--description``, ``--disabled`` and ``--max-active-runs`` are passed to the service only when
given; left out, the service's own defaults apply (no description, enabled, one active run).
"""

from __future__ import annotations

import uuid
from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.services import create_schedule
from tap_cares.services.scheduler import SchedulerError


class Command(BaseCommand):
    help = "Create a schedule for one run configuration, as the named operator."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("run_configuration", help="The RunConfiguration's entity id.")
        parser.add_argument("--name", required=True, help="The schedule's name.")
        parser.add_argument("--cron", required=True, help="A five-field cron expression, in UTC.")
        parser.add_argument("--description", default=None, help="What the schedule is for.")
        parser.add_argument("--disabled", action="store_true", help="Create it disabled; enable_schedule turns it on.")
        parser.add_argument(
            "--max-active-runs", type=int, default=None, help="Runs of this schedule in flight at once."
        )
        parser.add_argument(
            "--as",
            dest="operator",
            required=True,
            help="Username of the operator (must hold cares.manage_schedules; cares.schedule_emitters for an emitter).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            configuration_id = uuid.UUID(str(options["run_configuration"]))
        except ValueError as exc:
            raise CommandError(f"{options['run_configuration']!r} is not an entity id") from exc
        # Only what the operator gave: the service's own defaults stand for the rest.
        given: dict[str, Any] = {}
        if options["description"] is not None:
            given["description"] = options["description"]
        if options["disabled"]:
            given["enabled"] = False
        if options["max_active_runs"] is not None:
            given["max_active_runs"] = options["max_active_runs"]
        try:
            with acting_as(operator):
                schedule = create_schedule(
                    name=options["name"], cron_expression=options["cron"], run_configuration=configuration_id, **given
                )
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (SchedulerError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        state = "enabled" if schedule.enabled else "disabled"
        self.stdout.write(f"schedule {schedule.entity_id}: {state} ({schedule.cron_expression})")
