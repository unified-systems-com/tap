"""A reusable kit for scheduler scenarios: a queue you drive by hand, workers that run, crash or stall.

The test suite normally runs tasks inline (ImmediateBackend), which hides the shapes that go wrong
in the field: a task that waits in the queue while its schedule fires again, a worker that dies
holding a claim, two workers racing the same slot, a deadline that passes while a thread is still
sending. `ledger_queue()` swaps in `LedgerBackend`, which enqueues the way Steady Queue does in
production (a `steady_queue.Job` row in the same database and transaction, its pk as the task id)
and runs nothing. A scenario then drives `Worker`s explicitly:

    with ledger_queue() as queue:
        tick()                                    # the scheduler fires; a Job row waits
        worker = Worker("w1")
        worker.run_next(queue)                    # claim and perform it, recording finish or failure
        worker.claim_next(queue); worker.crash()  # a worker that died holding a claim
        worker.run_in_thread(queue)               # a run that parks at a script gate, concurrently

The reaper and the mop-up read the same steady_queue rows a real worker leaves, so what they
conclude here is what they would conclude on a real stack. Scenarios that only need a full run end
to end use `emitter_kit` with the default inline backend.

Built for re-use: the scheduler scenario suite (`test_scheduler_scenarios.py`) is written against
this kit, and a later iteration's scenarios (progressive collection, the web Run button, the
regscale emitter) can add to it without touching the kit.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from django.tasks.backends.base import BaseTaskBackend
from django.tasks.base import TaskResult, TaskResultStatus
from django.utils import timezone

SLOT = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)


def slot(minutes: int = 0) -> datetime:
    """A fixed future minute slot, `minutes` after the base slot."""
    return SLOT + timedelta(minutes=minutes)


class LedgerBackend(BaseTaskBackend):
    """Enqueue as Steady Queue does (a Job row, in the caller's transaction); run nothing."""

    supports_defer = True
    supports_priority = True

    def enqueue(self, task: Any, args: Any, kwargs: Any) -> TaskResult[Any, Any]:
        from steady_queue.models import Job

        self.validate_task(task)
        job = Job(
            queue_name="default",
            class_name=task.module_path,
            arguments={"args": list(args), "kwargs": dict(kwargs)},
            scheduled_at=timezone.now(),
        )
        job.save()
        return TaskResult(
            task=task,
            id=str(job.pk),
            status=TaskResultStatus.READY,
            enqueued_at=timezone.now(),
            started_at=None,
            last_attempted_at=None,
            finished_at=None,
            args=list(args),
            kwargs=dict(kwargs),
            backend=self.alias,
            errors=[],
            worker_ids=[],
        )


@dataclass
class Queue:
    """The ledger's view of the queue: steady_queue Job rows by state."""

    def _jobs(self) -> Any:
        from steady_queue.models import Job

        return Job.objects.all().order_by("pk")

    def pending(self, class_name: str | None = None) -> list[Any]:
        """Unfinished, unclaimed, unfailed Job rows: what a worker would pick up next."""
        from steady_queue.models import ClaimedExecution, FailedExecution

        claimed = set(ClaimedExecution.objects.values_list("job_id", flat=True))
        failed = set(FailedExecution.objects.values_list("job_id", flat=True))
        return [
            j
            for j in self._jobs().filter(finished_at__isnull=True)
            if j.pk not in claimed and j.pk not in failed and (class_name is None or j.class_name == class_name)
        ]

    def emitter_tasks(self) -> list[Any]:
        return self.pending("tap_cares.emission.run_emitter")

    def collector_tasks(self) -> list[Any]:
        return self.pending("tap_cares.tasks.run_collector")

    def cleanup_tasks(self) -> list[Any]:
        return self.pending("tap_cares.run_lifecycle.run_abort_cleanup")

    def lose(self, job: Any) -> None:
        """The task row vanishes (pruned, or a broken enqueue): nothing will ever run it."""
        job.delete()


@contextmanager
def ledger_queue() -> Iterator[Queue]:
    """Swap the task backend for `LedgerBackend` for the block, in every thread."""
    from asgiref.local import Local
    from django.tasks import task_backends

    saved_settings = task_backends.__dict__.get("settings")
    saved_connections = task_backends._connections  # type: ignore[attr-defined]
    task_backends.__dict__["settings"] = {
        "default": {"BACKEND": f"{__name__}.LedgerBackend", "QUEUES": [], "OPTIONS": {}}
    }
    task_backends._connections = Local(task_backends.thread_critical)  # type: ignore[attr-defined]
    WORKERS.clear()
    try:
        yield Queue()
    finally:
        task_backends._connections = saved_connections  # type: ignore[attr-defined]
        if saved_settings is None:
            task_backends.__dict__.pop("settings", None)
        else:
            task_backends.__dict__["settings"] = saved_settings


# Every Worker made inside the current `ledger_queue()`: the invariant checker reads their errors.
WORKERS: list[Worker] = []


@dataclass
class Worker:
    """One steady_queue worker process: it claims, performs, and can crash or stall."""

    name: str
    process: Any = None
    errors: list[BaseException] = field(default_factory=list)
    threads: list[threading.Thread] = field(default_factory=list)
    gone: bool = False  # shut down: whatever its threads do later, steady_queue records none of it

    def __post_init__(self) -> None:
        from steady_queue.models import Process

        WORKERS.append(self)
        self.process = Process.objects.create(
            kind="Worker", last_heartbeat_at=timezone.now(), pid=os.getpid(), name=f"{self.name}-{uuid.uuid4().hex[:6]}"
        )

    def heartbeat(self) -> None:
        from steady_queue.models import Process

        Process.objects.filter(pk=self.process.pk).update(last_heartbeat_at=timezone.now())

    def crash(self) -> None:
        """The process dies: its heartbeat goes stale past steady_queue's alive threshold; claims stay."""
        import steady_queue as config
        from steady_queue.models import Process

        stale = timezone.now() - config.process_alive_threshold - timedelta(minutes=1)
        Process.objects.filter(pk=self.process.pk).update(last_heartbeat_at=stale)

    def prune(self) -> None:
        """steady_queue's maintenance prunes this dead process: its claims become FailedExecutions.

        `Prunable.prune` -> `fail_all_claimed_executions_with(ProcessPrunedError)`, then the
        process row is deregistered. Call after `crash()`: maintenance prunes only stale processes.
        """
        from steady_queue.models import ClaimedExecution, FailedExecution

        for claim in ClaimedExecution.objects.filter(process_id=self.process.pk):
            FailedExecution.objects.get_or_create(
                job_id=claim.job_id,
                defaults={"error": f"ProcessPrunedError: last heartbeat {self.process.last_heartbeat_at}"},
            )
            claim.delete()
        self.process.delete()

    def claim(self, job: Any) -> Any:
        from steady_queue.models import ClaimedExecution, ReadyExecution

        ReadyExecution.objects.filter(job_id=job.pk).delete()
        return ClaimedExecution.objects.create(job=job, process=self.process)

    def claim_next(self, queue: Queue, kind: str = "emitter") -> Any:
        job = _first(queue, kind)
        self.claim(job)
        return job

    def perform(self, job: Any, *, record: bool = True) -> None:
        """Run the claimed job's task body, then record finished or failed as steady_queue does.

        A failure is logged the way steady_queue's `ClaimedExecution.perform` logs it (a traceback on
        the `steady_queue` logger), so a scenario's log capture sees what a real worker would print.
        `record=False` is a process that died after the body returned and before steady_queue
        recorded anything: the claim stays, the job is never marked finished.
        """
        import logging

        from django.utils.module_loading import import_string
        from steady_queue.models import ClaimedExecution, FailedExecution, Job

        task = import_string(job.class_name)
        try:
            task.func(*job.arguments["args"], **job.arguments["kwargs"])
        except BaseException as exc:  # noqa: BLE001 - recorded like the queue does
            if isinstance(exc, Exception):
                logging.getLogger("steady_queue").exception("claimed execution failed", exc_info=exc)
            self.errors.append(exc)
            if not record or self.gone:
                return
            ClaimedExecution.objects.filter(job_id=job.pk).delete()
            # One FailedExecution per job, as steady_queue's one-to-one row allows: a job performed
            # twice (a released claim) records the first failure only.
            FailedExecution.objects.get_or_create(job=job, defaults={"error": f"{type(exc).__name__}: {exc}"})
            return
        if not record or self.gone:
            return
        ClaimedExecution.objects.filter(job_id=job.pk).delete()
        Job.objects.filter(pk=job.pk).update(finished_at=timezone.now())

    def shutdown(self) -> None:
        """A graceful stop with a task still in flight: steady_queue's deregister releases the claims.

        `Process.deregister` -> `Process.delete` -> `release_all_claimed_executions` puts every job
        this process held back on the ready queue, where another worker may claim it again. The kit
        cannot stop a thread this worker is running; the scenario decides when that thread ends, and
        nothing it does afterwards is recorded on the queue (the real process has exited).
        """
        from steady_queue.models import ClaimedExecution

        self.gone = True
        ClaimedExecution.objects.filter(process_id=self.process.pk).delete()

    def run(self, job: Any) -> None:
        self.claim(job)
        self.perform(job)

    def run_next(self, queue: Queue, kind: str = "emitter") -> Any:
        job = _first(queue, kind)
        self.run(job)
        return job

    def run_in_thread(self, queue: Queue, kind: str = "emitter", *, record: bool = True) -> threading.Thread:
        """Claim the next job here, then perform it on a thread (its own DB connection)."""
        job = self.claim_next(queue, kind)

        def body() -> None:
            from django.db import connection

            try:
                self.perform(job, record=record)
            finally:
                connection.close()

        thread = threading.Thread(target=body, name=f"worker-{self.name}", daemon=True)
        thread.start()
        self.threads.append(thread)
        return thread

    def join(self, timeout: float = 30) -> None:
        for thread in self.threads:
            thread.join(timeout)
            assert not thread.is_alive(), f"worker {self.name} thread did not finish"


def _first(queue: Queue, kind: str) -> Any:
    jobs = {
        "emitter": queue.emitter_tasks,
        "collector": queue.collector_tasks,
        "cleanup": queue.cleanup_tasks,
    }[kind]()
    assert jobs, f"no pending {kind} task in the queue"
    return jobs[0]


# ---------------------------------------------------------------------------
# Scheduler helpers
# ---------------------------------------------------------------------------


def tick(minutes: int = 0) -> list[Any]:
    """One scheduler tick at the base slot plus `minutes`, as the scheduler program actor."""
    from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
    from tap_cares.services import evaluate_tick

    with acting_as(get_builtin_actor(SCHEDULER)):
        return list(evaluate_tick(now=slot(minutes)))


def schedule(config: Any, *, cron: str = "* * * * *", max_active_runs: int = 1, name: str | None = None) -> Any:
    """A schedule targeting `config`, enabled before the base slot so the base slot is due."""
    from tap_cares.models import Schedule
    from tap_cares.services import create_schedule

    created = create_schedule(
        name=name or f"scenario {uuid.uuid4().hex[:6]}",
        cron_expression=cron,
        run_configuration=config,
        max_active_runs=max_active_runs,
    )
    from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor

    with acting_as(get_builtin_actor(SCHEDULER)):  # the kit's own setup, whoever created the schedule
        Schedule.objects.filter(pk=created.pk).update(enabled_at=SLOT - timedelta(minutes=1))  # type: ignore[misc]
        created.refresh_from_db()
    return created


def resume(sched: Any, *, minutes: int) -> Any:
    """Re-enable `sched` through the service, then put its `enabled_at` on the kit's clock.

    Enabling stamps `enabled_at` with the real now; the kit's slots are fixed in 2099, so without
    this the next tick would count every minute between as missed.
    """
    from tap_auth.actors import SCHEDULER, acting_as, get_builtin_actor
    from tap_cares.models import Schedule
    from tap_cares.services import set_schedule_enabled

    sched.refresh_from_db()
    set_schedule_enabled(sched, True)
    with acting_as(get_builtin_actor(SCHEDULER)):
        Schedule.objects.filter(pk=sched.pk).update(enabled_at=slot(minutes) - timedelta(minutes=1))  # type: ignore[misc]
        sched.refresh_from_db()
    return sched


def fires_of(sched: Any) -> list[Any]:
    from tap_cares.models import ScheduleFire
    from tap_grid.models import Edge

    ids = Edge.objects.filter(from_entity_id=sched.entity_id, edge_type="HAS_FIRED").values_list(  # type: ignore[misc]
        "to_entity_id", flat=True
    )
    return list(ScheduleFire.objects.filter(entity_id__in=list(ids)).order_by("scheduled_for"))


def emissions_of(config: Any) -> list[Any]:
    from tap_cares.models import EmissionJob

    return list(EmissionJob.objects.filter(run_configuration_id=config.entity_id).order_by("enqueued_at"))


def collections_of(config: Any) -> list[Any]:
    from tap_cares.models import CollectionJob

    return list(CollectionJob.objects.filter(run_configuration_id=config.entity_id).order_by("enqueued_at"))


def expire_deadline(job: Any) -> None:
    """Time passes: the run's persisted deadline is now behind us.

    Never earlier than the last send the run has recorded: in real time the deadline passes after
    what the run did while it was still inside it, and moving it back past a send would make that
    send look late.
    """
    from tap_cares.models import EmissionJob

    row = EmissionJob.objects.get(entity_id=job.entity_id)
    deadline = timezone.now() - timedelta(seconds=1)
    for send in row.sends or []:
        deadline = max(deadline, datetime.fromisoformat(send["recorded_at"]))
    EmissionJob.objects.filter(entity_id=job.entity_id).update(deadline_at=deadline)  # type: ignore[misc]


def wait_parked(name: str, timeout: float = 30) -> None:
    from tap_cares.tests.emitter_kit import parked

    assert parked(name).wait(timeout), f"no run reached gate {name!r}"


def rearm_gate(name: str) -> None:
    """Forget that a run parked at `name`, so the next run to reach it can be awaited too."""
    from tap_cares.tests.emitter_kit import parked

    parked(name).clear()


def parked_or_finished(name: str, worker: Worker, timeout: float = 30) -> bool:
    """Wait until `worker`'s threads have parked at gate `name` (True) or all finished (False).

    For a second execution whose script is the first's: the scenario learns whether it got as far
    as the gate before letting the first one go on.
    """
    import time

    from tap_cares.tests.emitter_kit import parked

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if parked(name).wait(0.05):
            return True
        if not any(t.is_alive() for t in worker.threads):
            return parked(name).is_set()
    raise AssertionError(f"worker {worker.name} neither parked at {name!r} nor finished")


def release(name: str) -> None:
    from tap_cares.tests.emitter_kit import gate

    gate(name).set()


def fresh(row: Any) -> Any:
    row.refresh_from_db()
    return row


def race(*bodies: Any, timeout: float = 30) -> list[BaseException]:
    """Run `bodies` at once on threads released together by a barrier; return what they raised.

    Each thread closes its own DB connection. `timeout` is the kit's usual wait, for the barrier and
    the join alike.
    """
    barrier = threading.Barrier(len(bodies))
    errors: list[BaseException] = []

    def wrap(body: Any) -> Any:
        def run() -> None:
            from django.db import connection

            try:
                barrier.wait(timeout)
                body()
            except BaseException as exc:  # noqa: BLE001 - handed back to the scenario
                errors.append(exc)
            finally:
                connection.close()

        return run

    threads = [threading.Thread(target=wrap(b), name=f"race-{i}", daemon=True) for i, b in enumerate(bodies)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
        assert not t.is_alive(), f"{t.name} did not finish"
    return errors


# ---------------------------------------------------------------------------
# Log capture and the shared invariants
# ---------------------------------------------------------------------------

_CAPTURED_LOGGERS = ("", "tap_cares", "tap_grid", "tap_auth", "steady_queue", "django.tasks")


@contextmanager
def capture_logs() -> Iterator[list[Any]]:
    """Capture every log record emitted in the block, from any thread, at every level.

    The handler sits on the root logger and on the named loggers (a logger that does not propagate
    is still seen); their levels are opened to DEBUG for the block and restored after, so a
    credential in a DEBUG line is caught too.
    """
    import logging

    records: list[logging.LogRecord] = []
    seen: set[int] = set()
    lock = threading.Lock()

    class _Tap(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            with lock:
                if id(record) not in seen:
                    seen.add(id(record))
                    records.append(record)

    handler = _Tap(level=logging.DEBUG)
    saved: list[tuple[logging.Logger, int]] = []
    for name in _CAPTURED_LOGGERS:
        log = logging.getLogger(name)
        saved.append((log, log.level))
        log.setLevel(logging.DEBUG)
        log.addHandler(handler)
    try:
        yield records
    finally:
        for log, level in saved:
            log.removeHandler(handler)
            log.setLevel(level)


class Invariants:
    """The fault model's shared invariants, checked against everything a scenario left behind.

    Every scenario in the fault matrix calls `check()` at least once, at the end, and may call it
    at intermediate points: the checker remembers each terminal run status it has seen, so a later
    call also proves those statuses were sticky. Each failed invariant is reported by its name.

    - I1 one fire per slot: no schedule has two fires for one `scheduled_for`.
    - I2 fires are decided: every fire is TRIGGERED (with exactly one TRIGGERED_* edge), SKIPPED or
      FAILED (with none); none is left PENDING.
    - I3 no effect without a permit: every request on the WIRE belongs to a non-dry-run job with at
      least as many proceeding send records for that operation, recorded before the request.
    - I4 sends only while live: every send record was written before the job's deadline and close.
    - I5 terminal is sticky and well-formed: a terminal job has `finished_at`; `abandoned` iff
      `closed_by = mop_up`; once seen terminal, a job's status never changes.
    - I6 the outcome is the evidence's: `outcome == derive_outcome(sends, delivery_conclusion)`.
    - I7 a refused start ran nothing: a job with a `refusal_reason` has no task, no start, no sends.
    - I8 clean-up at most once, only after an outside end with an effect: `on_abort` ran at most once
      per job, only for a job with `cleanup_started_at`, and a non-empty `cleanup_status` only on an
      `abandoned` / `mop_up`, non-dry-run job that recorded a proceeding send.
    - I9 occupancy: admitted runs of one configuration (and, for an emitter that forbids overlap
      across configurations, of the emitter) never overlap beyond what it declares; a
      deadline-abandoned run holds its slot until its task ended.
    - I10 the series' account holds: the complete runs of one (configuration, secret_ref) series
      that confirmed an account all confirmed the same one.
    - I11 no credential anywhere: no loaded credential value appears in a job, fire, batch or
      steady_queue row, a captured log line (tracebacks included), or a worker's recorded error.
    """

    def __init__(self, logs: list[Any] | None = None) -> None:
        self.logs = logs
        self.terminal: dict[str, str] = {}

    # -- collection -------------------------------------------------------

    def check(self) -> None:
        problems: list[str] = []
        for rule in (
            self._one_fire_per_slot,
            self._fires_decided,
            self._effects_have_permits,
            self._sends_only_while_live,
            self._terminal_sticky,
            self._outcome_is_evidence,
            self._refused_ran_nothing,
            self._cleanup_once,
            self._occupancy,
            self._series_account,
            self._no_credential,
        ):
            problems.extend(rule())
        assert not problems, "invariants violated:\n  " + "\n  ".join(problems)

    @staticmethod
    def _jobs() -> list[Any]:
        from tap_cares.models import EmissionJob

        return list(EmissionJob.objects.select_related("entity").order_by("enqueued_at"))

    # -- the rules --------------------------------------------------------

    def _one_fire_per_slot(self) -> list[str]:
        from collections import Counter

        from tap_cares.models import Schedule

        out = []
        scheds: list[Any] = list(Schedule.all_objects.all())
        for sched in scheds:
            counts = Counter(f.scheduled_for for f in fires_of(sched))
            out += [f"I1 schedule {sched.name!r} fired {n} times for slot {at}" for at, n in counts.items() if n > 1]
        return out

    def _fires_decided(self) -> list[str]:
        from tap_cares.models import ScheduleFire
        from tap_grid.models import Edge

        out = []
        fires: list[Any] = list(ScheduleFire.objects.all())
        for fire in fires:
            edges = Edge.objects.filter(
                from_entity_id=fire.entity_id, edge_type__in=("TRIGGERED_EMISSION", "TRIGGERED_JOB")
            ).count()
            if fire.status == "TRIGGERED" and edges != 1:
                out.append(f"I2 TRIGGERED fire {fire.entity_id} has {edges} TRIGGERED_* edges")
            elif fire.status in ("SKIPPED", "FAILED") and edges:
                out.append(f"I2 {fire.status} fire {fire.entity_id} has a TRIGGERED_* edge")
            elif fire.status not in ("TRIGGERED", "SKIPPED", "FAILED"):
                out.append(f"I2 fire {fire.entity_id} is left {fire.status}")
        return out

    def _effects_have_permits(self) -> list[str]:
        from collections import Counter

        from tap_cares.tests.emitter_kit import WIRE

        jobs = {str(j.entity_id): j for j in self._jobs()}
        out = []
        for (job_id, operation), n in Counter((w["job"], w["operation"]) for w in WIRE).items():
            job = jobs.get(job_id)
            if job is None:
                out.append(f"I3 a request for {operation!r} names no job ({job_id})")
                continue
            if job.dry_run:
                out.append(f"I3 dry-run job {job_id} ({job.dry_run_reason}) made {n} {operation!r} request(s)")
            permits = sum(1 for s in job.sends or [] if s.get("proceeded") and s.get("operation") == operation)
            if n > permits:
                out.append(f"I3 job {job_id} made {n} {operation!r} request(s) on {permits} proceeding permit(s)")
        return out

    def _sends_only_while_live(self) -> list[str]:
        out = []
        for job in self._jobs():
            for i, send in enumerate(job.sends or []):
                at = datetime.fromisoformat(send["recorded_at"])
                if job.deadline_at is not None and at > job.deadline_at:
                    out.append(f"I4 job {job.entity_id} send {i} recorded after its deadline")
                if job.finished_at is not None and at > job.finished_at:
                    out.append(f"I4 job {job.entity_id} send {i} recorded after its close ({job.status})")
        return out

    def _terminal_sticky(self) -> list[str]:
        out = []
        for job in self._jobs():
            jid = str(job.entity_id)
            if job.status == "running":
                if jid in self.terminal:
                    out.append(f"I5 job {jid} was {self.terminal[jid]} and is running again")
                continue
            if job.finished_at is None:
                out.append(f"I5 terminal job {jid} ({job.status}) has no finished_at")
            if (job.status == "abandoned") != (job.closed_by == "mop_up"):
                out.append(f"I5 job {jid} is {job.status} closed_by {job.closed_by!r}")
            before = self.terminal.setdefault(jid, job.status)
            if before != job.status:
                out.append(f"I5 job {jid} was {before} and is now {job.status}")
        return out

    def _outcome_is_evidence(self) -> list[str]:
        from tap_cares.emission import derive_outcome

        return [
            f"I6 job {j.entity_id} outcome {j.outcome!r} is not its evidence's "
            f"{derive_outcome(j.sends or [], j.delivery_conclusion or {})!r}"
            for j in self._jobs()
            if j.outcome != derive_outcome(j.sends or [], j.delivery_conclusion or {})
        ]

    def _refused_ran_nothing(self) -> list[str]:
        return [
            f"I7 refused job {j.entity_id} has a task, a start or a send"
            for j in self._jobs()
            if j.refusal_reason and (j.task_result_id or j.task_started_at or j.sends)
        ]

    def _cleanup_once(self) -> list[str]:
        from collections import Counter

        from tap_cares.tests.emitter_kit import CLEANUPS

        jobs = {str(j.entity_id): j for j in self._jobs()}
        calls = Counter(c["job"] for c in CLEANUPS)
        out = [f"I8 on_abort ran {n} times for job {jid}" for jid, n in calls.items() if n > 1]
        for jid, job in jobs.items():
            if calls.get(jid) and job.cleanup_started_at is None:
                out.append(f"I8 on_abort ran for job {jid} without a claimed cleanup_started_at")
            if job.cleanup_status and not (
                job.status == "abandoned" and job.closed_by == "mop_up" and not job.dry_run and job.recorded_effects()
            ):
                out.append(
                    f"I8 job {jid} ({job.status}/{job.closed_by}, dry_run={job.dry_run}) has cleanup_status "
                    f"{job.cleanup_status!r} without an outside end after a recorded effect"
                )
            if job.cleanup_status == "succeeded" and calls.get(jid) != 1:
                out.append(f"I8 job {jid} clean-up succeeded with {calls.get(jid, 0)} hook calls")
            if job.cleanup_status == "refused" and calls.get(jid):
                out.append(f"I8 job {jid} clean-up was refused yet its hook ran")
        return out

    def _occupancy(self) -> list[str]:
        """I9, two ways. Over time: at each admitted run's admission instant, the runs then live
        (admitted, not yet closed) are within the declared limits. Now: the runs that hold a slot
        (`live_emission_jobs`, so a deadline-abandoned run whose task still executes) are too. A
        closed run's slot is judged only by the snapshot, because when its thread really ended is
        not on any record."""
        from tap_cares.run_lifecycle import _capability_of
        from tap_cares.run_record import live_emission_jobs

        far = datetime.max.replace(tzinfo=UTC)
        spans: list[tuple[Any, datetime, datetime, Any]] = []
        for job in self._jobs():
            if job.refusal_reason:
                continue
            cls = _capability_of(job)[2]
            if cls is not None:
                spans.append((job, job.entity.created_at, job.finished_at or far, cls))
        out = []
        for job, start, _, cls in spans:
            live = [o for o, s, e, c in spans if s <= start < e and c is cls]
            out += _over_limit(job, cls, live, f"at its admission ({start.isoformat()})")
        held_ids = set(live_emission_jobs().values_list("entity_id", flat=True))
        held = [(job, cls) for job, _, _, cls in spans if job.entity_id in held_ids]
        for job, cls in held:
            out += _over_limit(job, cls, [o for o, c in held if c is cls], "now")
        return sorted(set(out))

    def _series_account(self) -> list[str]:
        series: dict[tuple[Any, str], set[str]] = {}
        for job in self._jobs():
            if job.status == "complete" and job.account_identity:
                series.setdefault((job.run_configuration_id, job.secret_ref), set()).add(job.account_identity)
        return [f"I10 series {key} confirmed accounts {sorted(ids)}" for key, ids in series.items() if len(ids) > 1]

    def _no_credential(self) -> list[str]:
        import json
        import logging
        import traceback

        from steady_queue.models import FailedExecution, Job

        from tap_cares.models import CollectionJob, EmissionJob, ScheduleFire
        from tap_cares.tests.emitter_kit import LOADED_TOKENS
        from tap_grid.models import Batch

        secrets = {t for t in LOADED_TOKENS if t}
        if not secrets:
            return []
        haystacks: list[tuple[str, str]] = []
        for model in (EmissionJob, CollectionJob, ScheduleFire, Batch, FailedExecution, Job):
            for row in cast(Any, model).objects.all().values():
                haystacks.append((f"{model.__name__} row", json.dumps(row, default=str)))
        history = getattr(EmissionJob, "history", None)
        if history is not None:
            for row in history.all().values():
                haystacks.append(("EmissionJob history row", json.dumps(row, default=str)))
        formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")
        for record in self.logs or []:
            haystacks.append((f"log line from {record.name}", formatter.format(record)))
        for worker in WORKERS:
            for exc in worker.errors:
                haystacks.append((f"worker {worker.name} error", "".join(traceback.format_exception(exc))))
        return [
            f"I11 a credential appears in a {where}" for where, text in haystacks if any(s in text for s in secrets)
        ]


def job_cap(job: Any, cls: Any) -> int | None:
    """How many runs of `job`'s configuration may be live at once: 1, its cap, or no limit."""
    from tap_cares.models import RunConfiguration

    if not cls.OVERLAP_WITHIN_CONFIGURATION:
        return 1
    config = RunConfiguration.all_objects.filter(entity_id=job.run_configuration_id).first()
    return getattr(config, "max_concurrent_runs", None)


def _over_limit(job: Any, cls: Any, live: list[Any], when: str) -> list[str]:
    """What `live` (runs of `cls`, `job` among them) breaks of `cls`'s declared overlap limits."""
    out = []
    within = [o for o in live if o.run_configuration_id == job.run_configuration_id]
    cap = job_cap(job, cls)
    if cap is not None and len(within) > cap:
        out.append(f"I9 {len(within)} runs of configuration {job.run_configuration_id} live {when} (limit {cap})")
    if not cls.OVERLAP_ACROSS_CONFIGURATIONS and len({o.run_configuration_id for o in live}) > 1:
        out.append(
            f"I9 runs of {len({o.run_configuration_id for o in live})} configurations of {cls.__name__} live {when}"
        )
    return out


def assert_invariants(logs: list[Any] | None = None) -> None:
    """One-shot form of `Invariants(logs).check()` for a scenario that checks only at its end."""
    Invariants(logs).check()
