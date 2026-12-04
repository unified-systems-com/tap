"""Stage 3 of the staged queue start: fired, and confirmed (req-tap-aws-runtime-8, tap#1488).

The entrypoint starts the full supervisor when the stage-3 flag appears. The flag lives on the
container's own tmpfs (`/run/tap-queue`), which a restart empties and the entrypoint clears
before it starts stage 2, so the flag's modification time marks THIS launch's stage 3.

`stage3_missing` therefore counts only processes on this host that registered at or after the
flag was written and are still heartbeating. Rows an earlier launch left behind, whether by the
previous container after an update or by this same container before an abrupt restart, predate
the flag and never confirm the current launch.

Shared by `manage.py queue_stage confirm` and `manage.py boot --collections only`, which must
not fire a collection until stage 3 is confirmed.
"""

from __future__ import annotations

import socket
from datetime import UTC, datetime
from pathlib import Path

from tap import serving

#: What stage 3 must have running: a worker on each of these queues, plus these process kinds.
STAGE3_QUEUES = ("scheduler", "default")
STAGE3_KINDS = ("dispatcher", "scheduler")


def stage3_fired_at(flag: str | None = None) -> datetime | None:
    """When this launch's stage 3 was fired (the flag's modification time), or None if not fired."""
    try:
        return datetime.fromtimestamp(Path(flag or serving.QUEUE_STAGE3_FLAG).stat().st_mtime, tz=UTC)
    except FileNotFoundError:
        return None


def current_launch_id(path: str | None = None) -> str | None:
    """This container launch's id (the entrypoint writes it at start), or None outside a staged container."""
    try:
        value = Path(path or serving.QUEUE_LAUNCH_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def stage3_missing(hostname: str | None = None) -> list[str]:
    """What stage 3 still lacks on ``hostname`` (default: this host) for THIS launch, by name;
    empty when stage 3 is up. "Not fired" when the flag does not exist."""
    import steady_queue
    from django.utils import timezone
    from steady_queue.models.process import Process

    fired = stage3_fired_at()
    if fired is None:
        return ["stage 3 not fired"]
    alive = Process.objects.filter(
        hostname=hostname or socket.gethostname(),
        created_at__gte=fired,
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
