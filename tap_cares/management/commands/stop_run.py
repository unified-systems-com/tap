"""Force-stop a run by killing the queue worker that holds it, as the named operator (req-tap-cares-cancel-stop).

Calls ``tap_cares.services.stop.stop_run`` and adds no rule of its own. The service checks
``cares.stop_runs``, refuses a run that is not running, has no claimed task, is held on another host
or shares its worker with other runs (unless ``--force``), closes every run the kill ends with a
failure naming the operator and the reason, then kills the worker process. Run it inside the
container that runs the queue (``scripts/dc exec web …``): it signals by process id.

    manage.py stop_run <collection, emission or action job entity id> --reason "<why>" --as <username> [--force]

As with ``run_action`` and ``create_schedule``, the shell is a trusted surface: ``--as`` is a claim,
the capability check is real.
"""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap_auth.actors import acting_as
from tap_auth.errors import AuthzError
from tap_cares.services.stop import StopRefused, stop_run


class Command(BaseCommand):
    help = "Force-stop a run by killing the queue worker process that holds it, as the named operator."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("run_id", help="The collection, emission or action job's entity id.")
        parser.add_argument("--reason", required=True, help="Why the run is being stopped; recorded on the run.")
        parser.add_argument(
            "--force",
            action="store_true",
            help="Also stop the other runs the same worker process holds (they are named when refused).",
        )
        parser.add_argument(
            "--as", dest="operator", required=True, help="Username of the operator (must hold cares.stop_runs)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        user_model = get_user_model()
        try:
            operator = user_model.objects.get(username=options["operator"])
        except user_model.DoesNotExist as exc:
            raise CommandError(f"no user {options['operator']!r}") from exc
        try:
            with acting_as(operator):
                stopped = stop_run(str(options["run_id"]), reason=options["reason"], force=options["force"])
        except AuthzError as exc:
            raise CommandError(f"refused: {exc}") from exc
        except StopRefused as exc:
            raise CommandError(str(exc)) from exc
        target = (
            f"stopped {stopped.run_id}:"
            if stopped.run_closed
            else f"{stopped.run_id} was closed by another path (its own close or the mop-up) before the stop recorded it;"
        )
        also = f"; also stopped {', '.join(stopped.also_stopped)}" if stopped.also_stopped else ""
        tasks = f"; also ended {', '.join(stopped.other_tasks)}" if stopped.other_tasks else ""
        self.stdout.write(f"{target} killed worker process {stopped.pid} on {stopped.hostname}{also}{tasks}")
