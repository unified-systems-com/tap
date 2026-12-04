"""Fire and confirm stage 3 of the staged queue start (req-tap-aws-runtime-8, tap#1488).

    manage.py queue_stage fire      # start stage 3: the scheduler, default worker and dispatcher
    manage.py queue_stage confirm   # exit 0 only if stage 3 is registered and heartbeating

`fire` writes the stage-3 flag the entrypoint watches; the entrypoint then starts the full
supervisor. `confirm` is a single check, not a wait: the host polls it within its own health
gate and treats a stage 3 that never confirms as a failed gate. "Alive" is steady_queue's own
`process_alive_threshold`, so this command adds no timing of its own. Only processes on this
launch count: processes on this host registered since the flag was written
(`tap_cares.queue_stages`). Run it inside the container (`docker compose exec web ...`); rows an
earlier launch left behind, still inside that threshold, can never confirm this one.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from tap import serving
from tap_cares.queue_stages import stage3_missing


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
