"""Force-stop a run by killing the queue worker process that holds it (req-tap-cares-cancel-stop).

The blunt tier beside cancel and terminate (owner rulings 2026-12-06, Q64a-c, Issue# 1833 - tap). It
does not wait for a checkpoint, and it does not need a worker process of the run's own: it ends the
steady-queue worker process holding the run's task, and with it every other run that process holds.
Those are named first and refused unless the operator says ``force``.

Nothing here closes a run by a path of its own. The process is signalled through a handle bound to
it (a pidfd, checked to be the recorded supervisor's child), and only once the signal is accepted is
each run it held closed ``abandoned`` through the mop-up's conditional close
(``run_lifecycle.abandon``), with a failure text naming who stopped it and why. A signal that fails
writes nothing. If the command dies between the signal and the close, the mop-up closes the runs
from steady-queue's failed claims, without the operator's name; the log line written before the
signal keeps it. steady-queue's supervisor fails the claimed executions the process held (it does
not release them, so no task runs twice) and starts a replacement. The abort clean-up outbox follows
the mop-up's rule.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
from dataclasses import dataclass, field
from typing import Any

from tap_auth.enforcement import requires_capability
from tap_cares.runs import FAILURE_STOPPED
from tap_grid.caller_context import CallerContext

STOP_CAPABILITY = "cares.stop_runs"

logger = logging.getLogger(__name__)


class StopRefused(Exception):
    """The run cannot be stopped this way; the message says why and what to do instead."""


@dataclass(frozen=True)
class Stopped:
    """What a stop did: the process it signalled and every run it closed."""

    pid: int
    hostname: str
    run_id: str
    run_closed: bool = True
    also_stopped: tuple[str, ...] = field(default_factory=tuple)
    other_tasks: tuple[str, ...] = field(default_factory=tuple)


def _owner_job_types() -> tuple[type[Any], ...]:
    from tap_cares.models import ActionJob, CollectionJob, EmissionJob

    return (CollectionJob, EmissionJob, ActionJob)


def _find_run(run_id: str) -> Any:
    for model in _owner_job_types():
        run = model.objects.filter(entity_id=run_id).first()
        if run is not None:
            return run
    raise StopRefused(
        f"{run_id} is not a collection, emission or action job; stop the job that owns a plugin run, which ends "
        "the plugin run with it"
    )


def _runs_by_task(task_ids: list[str]) -> list[Any]:
    found: list[Any] = []
    for model in _owner_job_types():
        found.extend(model.objects.filter(task_result_id__in=task_ids, status="running"))
    return found


def _requester_name(caller_context: CallerContext | None) -> str:
    from tap_auth.enforcement import _resolve_caller_context

    ctx = _resolve_caller_context({"caller_context": caller_context})
    user = ctx.user if ctx is not None else None
    name = getattr(user, "username", "") or ""
    if not name:
        raise StopRefused("a stop needs a named requester; nothing was signalled")
    return str(name)


def _parent_pid(pid: int) -> int:
    """The parent of `pid` as the kernel reports it (`/proc/<pid>/stat`), or 0 when it cannot be read."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            fields = stat.read().rsplit(")", 1)[1].split()
    except OSError, IndexError:
        return 0
    return int(fields[1]) if len(fields) > 1 and fields[1].isdigit() else 0


def _command_line(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as cmdline:
            return cmdline.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def _open_worker(process: Any) -> int:
    """A handle bound to the steady-queue worker `process` names, or a refusal; the caller closes it.

    The handle (a pidfd) is opened first and the identity checked after: the kernel binds the handle
    to the process that held the number when it was opened, so a later signal through it reaches that
    process or fails, and can never reach one that took the number afterwards. The checks are that
    the process runs `steady_queue` and is the child of the supervisor steady-queue recorded for this
    worker. The caller then re-reads the worker's claim on the run's task (`stop_run`), which is what
    proves the opened process is the recorded worker: steady-queue's supervisor fails a dead worker's
    claims before it starts a replacement, so a number reused by the replacement has no such claim.
    """
    pid = int(process.pid or 0)
    if pid <= 1 or pid == os.getpid():
        raise StopRefused(f"worker process id {pid} is not one this command signals; nothing was signalled")
    supervisor = getattr(process, "supervisor", None)
    if supervisor is None:
        raise StopRefused(f"worker process {pid} has no recorded supervisor; nothing was signalled")
    try:
        handle = os.pidfd_open(pid)
    except ProcessLookupError as exc:
        raise StopRefused(
            f"worker process {pid} is already gone; the mop-up closes its runs when steady-queue records the claim "
            "failed"
        ) from exc
    except PermissionError as exc:
        raise StopRefused(f"this process may not signal worker process {pid}; nothing was signalled") from exc
    if _parent_pid(pid) != int(supervisor.pid):
        os.close(handle)
        raise StopRefused(
            f"process {pid} is not a child of steady-queue supervisor {supervisor.pid}: the number may have been "
            "reused; nothing was signalled"
        )
    if "steady_queue" not in _command_line(pid):
        os.close(handle)
        raise StopRefused(f"process {pid} is not a steady-queue worker; nothing was signalled")
    return handle


@dataclass(frozen=True)
class _Sharing:
    """What else the worker holds: running CARES jobs, and any other queue task by id and class."""

    runs: tuple[Any, ...]
    tasks: tuple[str, ...]

    def named(self) -> str:
        return ", ".join([f"{type(o).__name__} {o.entity_id}" for o in self.runs] + list(self.tasks))

    def __bool__(self) -> bool:
        return bool(self.runs or self.tasks)


def _sharing(process: Any, task_id: int | None, run: Any) -> _Sharing:
    """Every other claim the worker process holds, read now: CARES runs by job, the rest by task."""
    from steady_queue.models import ClaimedExecution

    claims = list(ClaimedExecution.objects.filter(process_id=process.pk).exclude(job_id=task_id).select_related("job"))
    runs = [other for other in _runs_by_task([str(c.job_id) for c in claims]) if other.entity_id != run.entity_id]
    covered = {str(o.task_result_id) for o in runs}
    tasks = [
        f"queue task {c.job_id} ({getattr(c.job, 'class_name', '') or 'unknown task'})"
        for c in claims
        if str(c.job_id) not in covered
    ]
    return _Sharing(runs=tuple(runs), tasks=tuple(tasks))


@requires_capability(STOP_CAPABILITY, operation="tap_cares.run.stop")
def stop_run(run_id: str, *, reason: str, force: bool = False, caller_context: CallerContext | None = None) -> Stopped:
    """Kill the worker process holding the run, then close the run and every run it held.

    Refused, with nothing written or signalled, when the run is not running, its task has no claim
    (not started yet, or already finished), the claiming process records another host or none, is
    gone, is not the recorded supervisor's steady-queue child, the run's task is no longer claimed by
    it at the last check, or it holds any other claim and ``force`` is false. ``reason`` is required.
    The process is signalled through a handle bound to it, and runs are closed only once the signal
    was accepted; the result names only the runs this call closed.

    TAP-IMPLEMENTS: req-tap-cares-cancel-stop@32a8232eb550/dcc1ae921fd0 (derivation) —
        the lookup, the refusals, the bound signal, then the close.
    """
    from steady_queue.models import ClaimedExecution

    from tap_cares.run_lifecycle import abandon
    from tap_cares.services.reaper import _steady_queue_job_id

    if not reason or not reason.strip():
        raise StopRefused("a stop needs a reason; nothing was signalled")
    requester = _requester_name(caller_context)
    run = _find_run(str(run_id))
    if run.status != "running":
        raise StopRefused(f"run {run.entity_id} is {run.status}, not running; there is nothing to stop")
    task_id = _steady_queue_job_id(run.task_result_id)
    claim = (
        ClaimedExecution.objects.filter(job_id=task_id).select_related("process__supervisor").first()
        if task_id is not None
        else None
    )
    if claim is None or claim.process is None:
        raise StopRefused(
            f"run {run.entity_id} has no claimed queue task: it has not started, or its task already ended; no "
            "worker holds it"
        )
    process = claim.process
    here = socket.gethostname()
    if process.hostname != here:
        raise StopRefused(
            f"run {run.entity_id} is held by worker process {process.pid} on {process.hostname or 'no recorded host'}, "
            f"not this host ({here}); run the stop where that worker runs"
        )
    first = _sharing(process, task_id, run)
    if first and not force:
        raise StopRefused(
            f"worker process {process.pid} also holds {first.named()}; stopping {run.entity_id} ends them too. "
            "Nothing was signalled; repeat with force to stop them all"
        )

    handle = _open_worker(process)
    try:
        # Read again at the last moment. The run must still be running and its task still claimed by
        # this worker: that also proves the opened process is the recorded one (`_open_worker`). A
        # claim taken since the first read is named, and without force it stops the stop.
        still_held = ClaimedExecution.objects.filter(job_id=task_id, process_id=process.pk).exists()
        run.refresh_from_db()
        if not still_held or run.status != "running":
            raise StopRefused(
                f"run {run.entity_id} is no longer held by worker process {process.pid} (it is {run.status}); "
                "nothing was signalled"
            )
        current = _sharing(process, task_id, run)
        known = {o.entity_id for o in first.runs} | set(first.tasks)
        arrived = [o for o in current.runs if o.entity_id not in known] + [t for t in current.tasks if t not in known]
        if arrived and not force:
            raise StopRefused(
                f"worker process {process.pid} took more work while the stop was checked "
                f"({', '.join(a if isinstance(a, str) else f'{type(a).__name__} {a.entity_id}' for a in arrived)}); "
                "nothing was signalled; repeat with force to stop them all"
            )
        logger.warning(
            "[5f3b] stop_run: %s is signalling worker process %s on %s for run %s (with %s): %s",
            requester,
            process.pid,
            here,
            run.entity_id,
            current.named() or "nothing else",
            reason.strip(),
        )
        try:
            signal.pidfd_send_signal(handle, signal.SIGKILL)
        except ProcessLookupError as exc:
            logger.warning(
                "[5f3c] stop_run: worker process %s exited before the signal; nothing was written", process.pid
            )
            raise StopRefused(
                f"worker process {process.pid} exited before the signal; nothing was written, and the mop-up closes "
                "its runs"
            ) from exc
    finally:
        os.close(handle)

    why = f"stopped by {requester}: {reason.strip()} (stop_run ended worker process {process.pid} on {here})"
    closed_target = abandon(type(run), run.entity_id, FAILURE_STOPPED, why)
    closed_others = [
        str(other.entity_id)
        for other in current.runs
        if abandon(
            type(other),
            other.entity_id,
            FAILURE_STOPPED,
            f"stopped with run {run.entity_id} by {requester}: it shared worker process {process.pid}; "
            f"{reason.strip()}",
        )
    ]
    return Stopped(
        pid=process.pid,
        hostname=here,
        run_id=str(run.entity_id),
        run_closed=closed_target,
        also_stopped=tuple(closed_others),
        other_tasks=current.tasks,
    )
