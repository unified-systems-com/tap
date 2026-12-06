"""What ``enable_schedule`` and ``disable_schedule`` share (req-tap-cares-scheduler-command).

Not a command itself (Django skips a module whose name starts with an underscore). Each of the
two commands sets one flag through ``tap_cares.services.set_schedule_enabled`` as the named
operator and adds no rule of its own: the service decides who may toggle
(``cares.toggle_schedules``, or ``cares.schedule_emitters`` for a schedule of an emitter's
configuration). The operator is bound before the schedule is looked up, and the lookup is the
service's, behind its gate.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.services import set_schedule_enabled
from tap_cares.services.scheduler import SchedulerError


class ScheduleToggleCommand(BaseCommand):
    """Set a schedule's ``enabled`` flag to `ENABLED`, as the named operator."""

    ENABLED: ClassVar[bool]

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("schedule", help="The Schedule's entity id.")
        parser.add_argument(
            "--as",
            dest="operator",
            required=True,
            help="Username of the operator (must hold cares.toggle_schedules; cares.schedule_emitters for an emitter).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            schedule_id = uuid.UUID(str(options["schedule"]))
        except ValueError as exc:
            raise CommandError(f"{options['schedule']!r} is not an entity id") from exc
        try:
            with acting_as(operator):
                schedule = set_schedule_enabled(schedule_id, self.ENABLED)
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except (SchedulerError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        state = "enabled" if schedule.enabled else "disabled"
        self.stdout.write(f"schedule {schedule.entity_id}: {state} ({schedule.cron_expression})")
