"""The derive steps that say a run's task is dead (req-tap-cares-collector-job-reaper).

`unified-systems-com/tap#471`: when a steady_queue worker dies mid-task (a
container restart, a connection-exhaustion prune), the task body's own close
never runs, so the job it opened sits at `running` forever. The scheduler's
single-flight guard (`req-tap-cares-scheduler-concurrency-2`) then reads that
row as "still active" and refuses every subsequent fire, correctly given what
the row says — the row is what is wrong, not the guard. Occurred three times
(2026-09-11, 2026-09-15, 2026-09-26) before the reaper existed.

Since `req-tap-cares-run-collection-job-3` this module writes nothing. A
`CollectionJob` is a run, and the run mop-up (`tap_cares.run_lifecycle`) is the
one sweep: it calls the derive steps here and closes a dead job `abandoned`
with `closed_by = mop_up`, through the conditional close from `running` under
a row lock. That lock is what closes the race the reaper's own re-check once
closed (Grok, PR# 845 - tap, round 3): the task body's close takes the same
lock, so whichever lands first wins and the other changes nothing.

Derive, don't trust (the house order, tap#471's remedy):
    steady_queue's own `FailedExecution` / `Job.finished_at` already hold the
    truth about the underlying task; nobody read them before this. A row with
    no resolvable task record at all, or one whose task record itself is
    stale past `_STALE_RUNNING_TIMEOUT` with no live claim, is the fallback —
    covers a `task_result_id` steady_queue never recognized, or a backend
    that does not use steady_queue's job table shape at all.

TAP-IMPLEMENTS: req-tap-cares-collector-job-reaper@b0990985b550/1b67624e8079 (derivation) —
    every derive step in `_dead_reason` and the flat-age backstop in
    `_timeout_reason`; the close itself is the mop-up's `abandon`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

# A running job past this age with no live steady_queue claim is reaped even
# when its task record can't be resolved at all — the backstop for a
# task_result_id steady_queue never recognized (a different task backend, or
# a row from before this reconciliation existed).
_STALE_RUNNING_TIMEOUT = timedelta(minutes=30)


def _dead_reason(job: Any, *, ready: bool = False) -> str | None:
    """The stated reason this running job's task is actually dead, or None to leave it alone.

    `job` is a `CollectionJob` or an `EmissionJob` (anything with `task_result_id`, `started_at`
    and `entity`). `ready=True` judges a job its task has not started yet (`task_started_at`
    empty), an admitted reservation
    (req-tap-cares-runconfig-concurrency-12): it is closed when its task row is missing, failed or
    finished, or claimed by a process that has stopped heartbeating, by steady_queue's own
    `process_alive_threshold`. It is never closed by age: a task still queued and unclaimed, or
    claimed by a live process, is left alone, and no new timeout is read (owner ruling 2026-11-27).
    """
    import steady_queue as steady_queue_config
    from django.utils import timezone
    from steady_queue.models import ClaimedExecution, FailedExecution, Job

    task_id = _steady_queue_job_id(job.task_result_id)
    if task_id is None:
        # No steady_queue task id: another backend, or a task_result_id the enqueue side could not
        # record. Nothing here can say the task is gone, so a job its task has not started is left alone.
        return None if ready else _timeout_reason(job)

    steady_job = Job.objects.filter(pk=task_id).first()
    if steady_job is None:
        # Not a startup-visibility race (Grok, PR# 845 - tap, rounds 3-4): the
        # enqueue side (`tap_cares/services/__init__.py::_enqueue_and_record_task_id`)
        # creates this `Job` row synchronously and only patches `task_result_id`
        # onto the job *after* `enqueue()` returns; `task_started_at` is only set
        # later still, when a worker claims and starts the task. A started job can
        # therefore never observe a missing `Job` row for a task that is
        # actually still alive — a missing row here means the task genuinely
        # finished (and its row was pruned, if `preserve_finished_jobs` is off) or
        # the enqueue itself never happened.
        if ready:
            return f"its task {job.task_result_id} has no steady_queue job row; the reservation has no task to run it"
        return f"steady_queue has no job record for task {job.task_result_id} (pruned, or never enqueued through it)"

    failure = FailedExecution.objects.filter(job_id=steady_job.pk).first()
    if failure is not None:
        # Not a race against a live claim either: `ClaimedExecution.job` is a
        # `OneToOneField`, and both `ClaimedExecution.finished()` and
        # `.failed_with()` delete the claim in the same atomic transaction that
        # finalizes the Job or creates this FailedExecution row — a live claim and
        # a FailedExecution for the same job cannot coexist at any observable
        # instant, so checking this before the claim/heartbeat branch is safe.
        return f"steady_queue recorded this task failed: {failure.error}"

    if steady_job.finished_at is not None:
        # steady_queue's own bookkeeping says the task finished, but nothing ever
        # closed the job — a body that raised past
        # its own `except`, or died between `ClaimedExecution.finished()` and the
        # next tick. Distinct from the ProcessPrunedError case above.
        return "steady_queue recorded this task as finished, but the job was never closed"

    claim = ClaimedExecution.objects.filter(job_id=steady_job.pk).select_related("process").first()
    if claim is None:
        # Not yet claimed at all (still queued behind other work) — fall through
        # to the timeout backstop rather than treat "unclaimed" as "dead". A not-started
        # reservation waiting in the queue is never reaped.
        return None if ready else _timeout_reason(job)

    if claim.process is None:
        return "steady_queue's claim on this task has no process (deregistered) but was never reconciled"

    # Same definition steady_queue's own Maintenance uses to decide a process is
    # prunable (steady_queue.models.prunable.PrunableQuerySet.prunable) — derived
    # from its one constant rather than a second copy of the threshold, and
    # checked here on every tick rather than waiting for that maintenance timer's
    # own cadence (process_alive_threshold itself, staggered from whenever the
    # current supervisor started) to get around to it.
    stale_before = timezone.now() - steady_queue_config.process_alive_threshold
    if claim.process.last_heartbeat_at < stale_before:
        before = " before the task started the job" if ready else ""
        return (
            f"steady_queue's claiming process (pid {claim.process.pid}) died{before}; last heartbeat "
            f"{claim.process.last_heartbeat_at.isoformat()}, past the "
            f"{steady_queue_config.process_alive_threshold} alive threshold"
        )
    return None  # genuinely claimed by a live, heartbeating process


def _steady_queue_job_id(task_result_id: str) -> int | None:
    """`CollectionJob.task_result_id` as a steady_queue `Job` primary key, or None.

    `task_result_id` is a bare string by contract (req-tap-cares-collector-job-model)
    because Django Tasks lets a backend choose its own id shape; steady_queue's is a
    stringified integer PK, but the field exists to accommodate others too (the
    immediate/dummy backends use 32-char random strings). A non-numeric id means
    steady_queue's tables have nothing to say about this row — the timeout backstop
    handles it, not an exception here.
    """
    if not task_result_id:
        return None
    try:
        return int(task_result_id)
    except ValueError:
        return None


def _timeout_reason(job: Any) -> str | None:
    # Measured from the task's start where the job records one, as the reaper measured a
    # CollectionJob before it was a run; RunMixin's `started_at` is the kickoff.
    started = getattr(job, "task_started_at", None) or job.started_at or job.entity.created_at
    if started is None:
        return None
    age = datetime.now(UTC) - started
    if age > _STALE_RUNNING_TIMEOUT:
        return f"running for {age} (over the {_STALE_RUNNING_TIMEOUT} reap timeout) with no live steady_queue claim"
    return None
