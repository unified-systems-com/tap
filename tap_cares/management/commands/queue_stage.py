"""Fire and confirm stage 3 of the staged queue start (req-tap-aws-runtime-8, tap#1488).

    manage.py queue_stage fire      # start stage 3: the scheduler, default worker and dispatcher
    manage.py queue_stage confirm   # exit 0 only if stage 3 is registered and heartbeating

`fire` writes the stage-3 flag the entrypoint watches; the entrypoint then starts the full
supervisor. `confirm` is a single check, not a wait: the host polls it within its own health
gate and treats a stage 3 that never confirms as a failed gate. "Alive" is steady_queue's own
`process_alive_threshold`, so this command adds no timing of its own. Only processes on this
host count: run it inside the container (`docker compose exec web ...`), so the previous
container's rows, still inside that threshold after an update, can never confirm a new one.
"""

from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Any

import steady_queue
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from tap import serving

#: What stage 3 must have running: a worker on each of these queues, plus these process kinds.
STAGE3_QUEUES = ("scheduler", "default")
STAGE3_KINDS = ("dispatcher", "scheduler")


def stage3_missing(hostname: str | None = None) -> list[str]:
    """The stage-3 processes not registered and alive on ``hostname`` (default: this host), by
    name; empty when stage 3 is up here."""
    from steady_queue.models.process import Process

    alive = Process.objects.filter(
        hostname=hostname or socket.gethostname(),
        last_heartbeat_at__gte=timezone.now() - steady_queue.process_alive_threshold,
    )
    kinds = {str(p.kind).lower() for p in alive}
    queues: set[str] = set()
    for process in alive:
        if str(process.kind).lower() == "worker":
            queues.update(q.strip() for q in str((process.metadata or {}).get("queues", "")).split(",") if q.strip())
    missing = [f"{q} worker" for q in STAGE3_QUEUES if q not in queues]
    missing += [kind for kind in STAGE3_KINDS if kind not in kinds]
    return missing


class Command(BaseCommand):
    help = "Fire or confirm stage 3 of the staged queue start (req-tap-aws-runtime-8)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("action", choices=("fire", "confirm"))

    def handle(self, *args: Any, **options: Any) -> None:
        if options["action"] == "fire":
            flag = Path(serving.QUEUE_STAGE3_FLAG)
            if not flag.parent.is_dir():
                raise CommandError(f"{flag.parent} does not exist; this container was not started with staged queues")
            fd = os.open(flag, os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
            self.stdout.write(f"stage 3 fired ({flag})")
            return
        missing = stage3_missing()
        if missing:
            raise CommandError(f"stage 3 not confirmed; not registered and alive: {', '.join(missing)}")
        self.stdout.write("stage 3 confirmed: scheduler and default workers, dispatcher and scheduler alive")
