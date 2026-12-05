"""Tests for the reaper's derive steps through the one sweep (req-tap-cares-collector-job-reaper, tap#471).

A `CollectionJob` is a run (req-tap-cares-run-collection-job): the run mop-up closes a dead one
`abandoned`, `closed_by = mop_up`, through the derive steps in `tap_cares.services.reaper`, and the
reaper keeps no status write of its own (-collection-job-3).

Constructs steady_queue's own tables directly (`Job`, `ClaimedExecution`,
`Process`, `FailedExecution`) rather than running a real worker: this is the
same shape a live orphaning takes, and it is the only way to exercise the
"claim exists but its process stopped heartbeating" branch without an actual
dead process to wait out.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from django.utils import timezone

from tap_cares.models import CollectionJob, Collector
from tap_cares.runs import ClosedBy, RunStatus
from tap_cares.tests.fakes import report_summary
from tap_grid.write_guard import unguarded_write


def _reap_stale_collection_jobs() -> list[str]:
    """The one sweep, for collection jobs (req-tap-cares-run-collection-job-3)."""
    from tap_cares.run_lifecycle import mop_up

    return mop_up(CollectionJob)


def _own(job: CollectionJob) -> CollectionJob:
    """Make a fixture job its own owner, as `run_collection` creates it (-collection-job-1)."""
    CollectionJob.objects.filter(pk=job.pk).update(owner_job_id=job.entity_id)  # type: ignore[misc]
    job.refresh_from_db()
    return job


def _make_collector(suffix: str = "") -> Collector:
    return Collector.objects.create(  # type: ignore[no-any-return]
        name=f"Test Collector {suffix}".strip(),
        description="",
        collector_registry=f"tap_cares.tests.fakes:dummy-{suffix or 'x'}",
    )


def _make_running_job(*, task_result_id: str, started_at: datetime | None = None) -> CollectionJob:
    """A job its task has started: `running`, with `task_started_at` set."""
    at = started_at or timezone.now()
    return _own(
        CollectionJob.objects.create(
            name="Test Job",
            description="fixture",
            status=RunStatus.RUNNING,
            task_result_id=task_result_id,
            started_at=at,
            task_started_at=at,
        )
    )


def _make_steady_queue_job(pk: int | None = None, finished_at: datetime | None = None) -> Any:
    from steady_queue.models import Job

    job = Job(
        queue_name="default",
        class_name="tap_cares.tasks.run_collector",
        arguments={"args": [], "kwargs": {}},
        finished_at=finished_at,
    )
    if pk is not None:
        job.pk = pk
    job.save()
    return job


def _make_process(*, last_heartbeat_at: datetime, pid: int = 12345, name: str = "worker-test") -> Any:
    from steady_queue.models import Process

    return Process.objects.create(
        kind="worker",
        last_heartbeat_at=last_heartbeat_at,
        pid=pid,
        name=name,
    )


def _claim(job: Any, process: Any = None) -> Any:
    from steady_queue.models import ClaimedExecution

    return ClaimedExecution.objects.create(job=job, process=process)


def _fail(job: Any, error: str = "boom") -> Any:
    from steady_queue.models import FailedExecution

    return FailedExecution.objects.create(job=job, error=error)


@pytest.mark.django_db
class TestReapStaleCollectionJobs:
    def test_only_running_jobs_are_considered(self):
        """A complete or failed row is never touched, whatever its task_result_id says."""
        _own(
            CollectionJob.objects.create(
                name="done", description="", status=RunStatus.COMPLETE, conclusion="complete", task_result_id="999999"
            )
        )
        assert _reap_stale_collection_jobs() == []

    def test_live_claim_with_recent_heartbeat_is_left_alone(self):
        """The core non-reap case: a real worker is genuinely still working on it."""
        job = _make_running_job(task_result_id="1")
        steady_job = _make_steady_queue_job(pk=1)
        process = _make_process(last_heartbeat_at=timezone.now())
        _claim(steady_job, process)

        assert _reap_stale_collection_jobs() == []
        job.refresh_from_db()
        assert job.status == RunStatus.RUNNING

    def test_stale_heartbeat_is_reaped_with_pid_and_time_named(self):
        """The tap#471 shape: a container restart kills the process, the claim outlives it."""
        job = _make_running_job(task_result_id="2")
        steady_job = _make_steady_queue_job(pk=2)
        stale_at = timezone.now() - timedelta(minutes=10)
        process = _make_process(last_heartbeat_at=stale_at, pid=301)
        _claim(steady_job, process)

        reaped = _reap_stale_collection_jobs()

        assert reaped == [str(job.entity_id)]
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED
        assert job.closed_by == ClosedBy.MOP_UP
        assert job.failure_kind == "abandoned"
        assert job.failure.startswith("Abandoned: its task is dead:")
        assert "301" in job.failure
        assert job.finished_at is not None

    def test_steady_queue_failed_execution_is_reaped_with_its_error(self):
        """steady_queue's own maintenance already caught this one; nobody read it."""
        job = _make_running_job(task_result_id="3")
        steady_job = _make_steady_queue_job(pk=3)
        _fail(steady_job, error="ProcessPrunedError: 2026-01-01T00:00:00+00:00")

        reaped = _reap_stale_collection_jobs()

        assert reaped == [str(job.entity_id)]
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED
        assert "ProcessPrunedError" in job.failure

    def test_steady_queue_has_no_record_at_all_is_reaped(self):
        """The steady_queue Job row itself was pruned (or the id never matched one)."""
        job = _make_running_job(task_result_id="999999")

        reaped = _reap_stale_collection_jobs()

        assert reaped == [str(job.entity_id)]
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED
        assert "999999" in job.failure

    def test_steady_queue_says_finished_but_row_never_patched_is_reaped(self):
        """Finished per steady_queue, but the job was never closed."""
        job = _make_running_job(task_result_id="4")
        _make_steady_queue_job(pk=4, finished_at=timezone.now())

        reaped = _reap_stale_collection_jobs()

        assert reaped == [str(job.entity_id)]
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED
        assert "never closed" in job.failure

    def test_unresolvable_task_result_id_within_timeout_is_left_alone(self):
        """A non-numeric id (e.g. an immediate/dummy backend's 32-char string) is not itself
        a failure — the flat-age backstop, not an exception, governs it."""
        job = _make_running_job(task_result_id="not-a-steady-queue-id", started_at=timezone.now())

        assert _reap_stale_collection_jobs() == []
        job.refresh_from_db()
        assert job.status == RunStatus.RUNNING

    def test_unresolvable_task_result_id_past_timeout_is_reaped(self):
        """The same case, old enough that nothing will ever resolve it — the age backstop fires."""
        job = _make_running_job(
            task_result_id="not-a-steady-queue-id",
            started_at=timezone.now() - timedelta(minutes=45),
        )

        reaped = _reap_stale_collection_jobs()

        assert reaped == [str(job.entity_id)]
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED
        assert "reap timeout" in job.failure

    def test_empty_task_result_id_past_timeout_is_reaped(self):
        """No task was ever enqueued for this row at all (req-tap-cares-collector-job-model-6)."""
        job = _make_running_job(task_result_id="", started_at=timezone.now() - timedelta(minutes=45))

        reaped = _reap_stale_collection_jobs()

        assert reaped == [str(job.entity_id)]

    def test_multiple_stale_rows_are_all_reaped_in_one_call(self):
        """The exact shape from 2026-09-26: a restart mid-collection orphaned more than one run."""
        job_a = _make_running_job(task_result_id="5")
        _make_process_and_claim_stale(job_a, steady_pk=5, pid=10)
        job_b = _make_running_job(task_result_id="6")
        _make_process_and_claim_stale(job_b, steady_pk=6, pid=11)

        reaped = _reap_stale_collection_jobs()

        assert set(reaped) == {str(job_a.entity_id), str(job_b.entity_id)}

    def test_a_row_resolved_between_scan_and_write_is_not_overwritten(self):
        """The TOCTOU the conditional close exists to close (Grok, PR# 845 - tap): the real
        task body can close the run at any point between the sweep's scan and its write. A row
        no longer `running` under the lock must be left exactly as its own writer left it, not
        stomped with a false abandon."""
        from unittest.mock import patch as mock_patch

        from tap_cares.services import reaper as reaper_module

        job = _make_running_job(task_result_id="7")
        steady_job = _make_steady_queue_job(pk=7)
        stale_process = _make_process(last_heartbeat_at=timezone.now() - timedelta(minutes=10), pid=20)
        _claim(steady_job, stale_process)

        # Simulate the real task body winning the race: by the time this function's
        # write path re-reads the row, it has already reached a terminal state.
        real_dead_reason = reaper_module._dead_reason

        def _resolve_then_decide(j, **kwargs):
            reason = real_dead_reason(j, **kwargs)
            CollectionJob.objects.filter(entity_id=j.entity_id).update(
                status=RunStatus.COMPLETE,
                conclusion="complete",
                report={"summary": "Collected 3 repo(s): real success"},
            )
            return reason

        with mock_patch("tap_cares.services.reaper._dead_reason", side_effect=_resolve_then_decide):
            reaped = _reap_stale_collection_jobs()

        assert reaped == []
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE
        assert report_summary(job) == "Collected 3 repo(s): real success"

    @pytest.mark.django_db(transaction=True)
    def test_the_write_lock_is_actually_held_through_the_abandon(self):
        """A concurrent write on the same row, issued only once the abandon holds its row lock,
        must block until the abandon commits (Grok, PR# 845 - tap, round 4). `transaction=True`
        on this test alone is what makes cross-connection blocking observable. The abandon is the
        conditional close from `running`, so the writer then lands on a closed row; what this
        proves is that the lock covers the write, which is what keeps the two closes from
        interleaving."""
        import threading
        import time as time_module
        from unittest.mock import patch as mock_patch

        from django.db import close_old_connections, connection

        from tap_cares import run_lifecycle

        job = _make_running_job(task_result_id="11")

        real_capability_of = run_lifecycle._capability_of
        lock_acquired = threading.Event()
        hold_seconds = 0.4

        def _slow_capability_of(run):
            lock_acquired.set()
            time_module.sleep(hold_seconds)
            return real_capability_of(run)

        outcome: dict[str, float] = {}

        def _concurrent_real_write() -> None:
            close_old_connections()
            assert lock_acquired.wait(timeout=5), "the abandon never signalled it took the lock"
            started = time_module.monotonic()
            # A fixture standing in for another worker's write. Context variables do not cross
            # into a new thread, so the harness's write hatch is opened here explicitly.
            with unguarded_write():
                CollectionJob.objects.filter(entity_id=job.entity_id).update(description="arrived mid-abandon")
            outcome["elapsed"] = time_module.monotonic() - started
            connection.close()

        writer_thread = threading.Thread(target=_concurrent_real_write)
        writer_thread.start()

        with mock_patch("tap_cares.run_lifecycle._capability_of", side_effect=_slow_capability_of):
            assert run_lifecycle.abandon(CollectionJob, job.entity_id, "abandoned", "test reason")

        writer_thread.join(timeout=5)
        assert not writer_thread.is_alive(), "the concurrent writer never returned"
        assert outcome.get("elapsed", 0) >= hold_seconds * 0.8, (
            "the concurrent UPDATE returned before the abandon released its lock — "
            "select_for_update() is not actually blocking a real writer"
        )
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED
        assert job.description == "arrived mid-abandon"

    def test_one_bad_row_does_not_stop_the_rest_of_the_sweep(self):
        """A row that raises while being evaluated is logged and skipped, not left to
        cancel the whole tick — the reaper sits ahead of every schedule's own evaluation,
        so an unhandled exception here would cancel every fire behind it too."""
        from unittest.mock import patch as mock_patch

        from tap_cares.services import reaper as reaper_module

        good_job = _make_running_job(task_result_id="8")
        _make_process_and_claim_stale(good_job, steady_pk=8, pid=30)
        bad_job = _make_running_job(task_result_id="9")
        _make_process_and_claim_stale(bad_job, steady_pk=9, pid=31)

        real_dead_reason = reaper_module._dead_reason

        def _raise_for_bad_job(j, **kwargs):
            if str(j.entity_id) == str(bad_job.entity_id):
                raise RuntimeError("simulated unexpected shape")
            return real_dead_reason(j, **kwargs)

        with mock_patch("tap_cares.services.reaper._dead_reason", side_effect=_raise_for_bad_job):
            reaped = _reap_stale_collection_jobs()

        assert reaped == [str(good_job.entity_id)]
        bad_job.refresh_from_db()
        assert bad_job.status == RunStatus.RUNNING


def _make_process_and_claim_stale(job: CollectionJob, *, steady_pk: int, pid: int) -> None:
    steady_job = _make_steady_queue_job(pk=steady_pk)
    process = _make_process(last_heartbeat_at=timezone.now() - timedelta(minutes=10), pid=pid)
    _claim(steady_job, process)


def _make_ready_job(*, task_result_id: str) -> CollectionJob:
    """An admitted run its task has not started: `running`, `task_started_at` empty."""
    return _own(
        CollectionJob.objects.create(
            name="Reserved",
            description="an admitted run whose task has not started it",
            status=RunStatus.RUNNING,
            started_at=timezone.now(),
            task_result_id=task_result_id,
        )
    )


@pytest.mark.django_db
class TestStrandedReservations:
    """req-tap-cares-runconfig-concurrency-12: a reservation whose task is gone frees the slot."""

    def test_no_task_row_is_reaped(self):
        job = _make_ready_job(task_result_id="7001")
        assert _reap_stale_collection_jobs() == [str(job.entity_id)]
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED and "no task to run it" in job.failure

    def test_claimed_by_a_dead_process_before_running_is_reaped(self):
        job = _make_ready_job(task_result_id="7002")
        dead = _make_process(last_heartbeat_at=timezone.now() - timedelta(hours=1), pid=77)
        _claim(_make_steady_queue_job(pk=7002), dead)
        assert _reap_stale_collection_jobs() == [str(job.entity_id)]
        job.refresh_from_db()
        assert "before the task started the job" in job.failure and "pid 77" in job.failure

    def test_queued_and_unclaimed_is_left_alone_however_old(self):
        job = _make_ready_job(task_result_id="7003")
        _make_steady_queue_job(pk=7003)
        CollectionJob.objects.filter(pk=job.pk).update(enqueued_at=timezone.now() - timedelta(days=3))  # type: ignore[misc]
        assert _reap_stale_collection_jobs() == []
        job.refresh_from_db()
        assert job.status == RunStatus.RUNNING

    def test_claimed_by_a_live_process_is_left_alone(self):
        job = _make_ready_job(task_result_id="7004")
        _claim(_make_steady_queue_job(pk=7004), _make_process(last_heartbeat_at=timezone.now(), pid=78, name="w2"))
        assert _reap_stale_collection_jobs() == []
        job.refresh_from_db()
        assert job.status == RunStatus.RUNNING

    def test_no_steady_queue_id_is_left_alone(self):
        job = _make_ready_job(task_result_id="")
        assert _reap_stale_collection_jobs() == []
        job.refresh_from_db()
        assert job.status == RunStatus.RUNNING


@pytest.mark.django_db
class TestOneSweep:
    """req-tap-cares-run-collection-job-3: the mop-up closes a dead job; the reaper writes nothing."""

    @pytest.mark.spec("req-tap-cares-run-collection-job-3")
    def test_dead_job_closed_abandoned_by_the_mop_up(self):
        job = _make_running_job(task_result_id="8101")
        _make_process_and_claim_stale(job, steady_pk=8101, pid=81)

        assert _reap_stale_collection_jobs() == [str(job.entity_id)]
        job.refresh_from_db()
        assert (job.status, job.closed_by, job.failure_kind) == (RunStatus.ABANDONED, ClosedBy.MOP_UP, "abandoned")

    @pytest.mark.spec("req-tap-cares-run-collection-job-3")
    def test_the_reaper_keeps_no_status_write(self):
        from tap_cares.services import reaper

        for name in ("_reap_stale_collection_jobs", "_reap_if_still_running", "_reap_by_id"):
            assert not hasattr(reaper, name), name

    @pytest.mark.spec("req-tap-cares-run-collection-job-3")
    def test_a_closed_run_stays_closed_when_its_task_closes_late(self):
        """The task body's close is conditional from `running`: after the abandon it writes nothing."""
        from tap_auth.actors import COLLECTOR, acting_as, get_builtin_actor
        from tap_cares.runs import attach_run

        job = _make_running_job(task_result_id="8102")
        _make_process_and_claim_stale(job, steady_pk=8102, pid=82)
        assert _reap_stale_collection_jobs() == [str(job.entity_id)]
        # The task body closes through the run's handle (req-tap-cares-run-helper).
        late = attach_run(CollectionJob, job.entity_id)
        with acting_as(get_builtin_actor(COLLECTOR), batch_name="late close", batch_description="test"):
            assert late.close(RunStatus.COMPLETE.value, conclusion="complete", report={"summary": "late"}) is False
        job.refresh_from_db()
        assert job.status == RunStatus.ABANDONED and report_summary(job) != "late"
