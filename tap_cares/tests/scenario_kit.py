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
from typing import Any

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
    try:
        yield Queue()
    finally:
        task_backends._connections = saved_connections  # type: ignore[attr-defined]
        if saved_settings is None:
            task_backends.__dict__.pop("settings", None)
        else:
            task_backends.__dict__["settings"] = saved_settings


@dataclass
class Worker:
    """One steady_queue worker process: it claims, performs, and can crash or stall."""

    name: str
    process: Any = None
    errors: list[BaseException] = field(default_factory=list)
    threads: list[threading.Thread] = field(default_factory=list)

    def __post_init__(self) -> None:
        from steady_queue.models import Process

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

    def claim(self, job: Any) -> Any:
        from steady_queue.models import ClaimedExecution, ReadyExecution

        ReadyExecution.objects.filter(job_id=job.pk).delete()
        return ClaimedExecution.objects.create(job=job, process=self.process)

    def claim_next(self, queue: Queue, kind: str = "emitter") -> Any:
        job = _first(queue, kind)
        self.claim(job)
        return job

    def perform(self, job: Any) -> None:
        """Run the claimed job's task body, then record finished or failed as steady_queue does."""
        from django.utils.module_loading import import_string
        from steady_queue.models import ClaimedExecution, FailedExecution, Job

        task = import_string(job.class_name)
        try:
            task.func(*job.arguments["args"], **job.arguments["kwargs"])
        except BaseException as exc:  # noqa: BLE001 - recorded like the queue does
            ClaimedExecution.objects.filter(job_id=job.pk).delete()
            FailedExecution.objects.create(job=job, error=f"{type(exc).__name__}: {exc}")
            self.errors.append(exc)
            return
        ClaimedExecution.objects.filter(job_id=job.pk).delete()
        Job.objects.filter(pk=job.pk).update(finished_at=timezone.now())

    def run(self, job: Any) -> None:
        self.claim(job)
        self.perform(job)

    def run_next(self, queue: Queue, kind: str = "emitter") -> Any:
        job = _first(queue, kind)
        self.run(job)
        return job

    def run_in_thread(self, queue: Queue, kind: str = "emitter") -> threading.Thread:
        """Claim the next job here, then perform it on a thread (its own DB connection)."""
        job = self.claim_next(queue, kind)

        def body() -> None:
            from django.db import connection

            try:
                self.perform(job)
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
    """Time passes: the run's persisted deadline is now behind us."""
    from tap_cares.models import EmissionJob

    EmissionJob.objects.filter(entity_id=job.entity_id).update(  # type: ignore[misc]
        deadline_at=timezone.now() - timedelta(seconds=1)
    )


def wait_parked(name: str, timeout: float = 30) -> None:
    from tap_cares.tests.emitter_kit import parked

    assert parked(name).wait(timeout), f"no run reached gate {name!r}"


def release(name: str) -> None:
    from tap_cares.tests.emitter_kit import gate

    gate(name).set()


def fresh(row: Any) -> Any:
    row.refresh_from_db()
    return row
