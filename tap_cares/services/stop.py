"""Force-stop a run by killing the queue worker process that holds it (req-tap-cares-cancel-stop).

The blunt tier beside cancel and terminate (owner rulings 2026-12-06, Q64a-c, Issue# 1833 - tap). It
does not wait for a checkpoint, and it does not need a worker process of the run's own: it ends the
steady-queue worker process holding the run's task, and with it every other run that process holds.
Those are named first and refused unless the operator says ``force``.

Nothing here closes a run by a path of its own. Before the signal, each run the kill will end is
closed ``abandoned`` through the mop-up's conditional close (``run_lifecycle.abandon``), with a failure
text naming who stopped it and why. When the process has gone, steady-queue's supervisor fails the
claimed executions it held (it does not release them, so no task runs twice) and starts a
replacement. The abort clean-up outbox follows the mop-up's rule.
"""

from __future__ import annotations

import os
import signal
import socket
from dataclasses import dataclass, field
from typing import Any

from tap_auth.enforcement import requires_capability
from tap_cares.runs import FAILURE_STOPPED
from tap_grid.caller_context import CallerContext

STOP_CAPABILITY = "cares.stop_runs"


class StopRefused(Exception):
    """The run cannot be stopped this way; the message says why and what to do instead."""


@dataclass(frozen=True)
class Stopped:
    """What a stop did: the process it signalled and every run it closed."""

    pid: int
    hostname: str
    run_id: str
    also_stopped: tuple[str, ...] = field(default_factory=tuple)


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


def _alive(pid: int) -> None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError as exc:
        raise StopRefused(
            f"worker process {pid} is already gone; the mop-up closes its runs when steady-queue records the claim "
            "failed"
        ) from exc
    except PermissionError as exc:
        raise StopRefused(f"this process may not signal worker process {pid}; nothing was signalled") from exc


@requires_capability(STOP_CAPABILITY, operation="tap_cares.run.stop")
def stop_run(run_id: str, *, reason: str, force: bool = False, caller_context: CallerContext | None = None) -> Stopped:
    """Close the run and every run sharing its worker process, then kill that process.

    Refused, with nothing written or signalled, when the run is not running, its task has no claim
    (not started yet, or already finished), the claiming process runs on another host or is gone,
    or other runs share the process and ``force`` is false. ``reason`` is required.

    TAP-IMPLEMENTS: req-tap-cares-cancel-stop@87e598699cec/50aa61f2557f (derivation) —
        the lookup, the four refusals, the close before the signal, and the signal.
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
        ClaimedExecution.objects.filter(job_id=task_id).select_related("process").first()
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
    if process.hostname and process.hostname != here:
        raise StopRefused(
            f"run {run.entity_id} is held by worker process {process.pid} on {process.hostname}, not this host "
            f"({here}); run the stop where that worker runs"
        )
    _alive(process.pid)

    sharing = [
        str(job_id)
        for job_id in ClaimedExecution.objects.filter(process_id=process.pk)
        .exclude(job_id=task_id)
        .values_list("job_id", flat=True)
    ]
    others = [other for other in _runs_by_task(sharing) if other.entity_id != run.entity_id]
    if others and not force:
        named = ", ".join(f"{type(o).__name__} {o.entity_id}" for o in others)
        raise StopRefused(
            f"worker process {process.pid} also holds {named}; stopping {run.entity_id} ends them too. Nothing was "
            "signalled; repeat with force to stop them all"
        )

    why = f"stopped by {requester}: {reason.strip()} (stop_run ended worker process {process.pid} on {here})"
    abandon(type(run), run.entity_id, FAILURE_STOPPED, why)
    for other in others:
        abandon(
            type(other),
            other.entity_id,
            FAILURE_STOPPED,
            f"stopped with run {run.entity_id} by {requester}: it shared worker process {process.pid}; "
            f"{reason.strip()}",
        )
    os.kill(process.pid, signal.SIGKILL)
    return Stopped(
        pid=process.pid,
        hostname=here,
        run_id=str(run.entity_id),
        also_stopped=tuple(str(o.entity_id) for o in others),
    )
