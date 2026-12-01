"""Scheduler scenarios: full runs of the shapes likely in the field, concurrency and failure included.

Each scenario drives the real scheduler tick, the real admission, the real task bodies and the real
mop-up against steady_queue rows a worker would leave (`scenario_kit`), with scripted emitters that
make no request (`emitter_kit`). They are written to be kept: a later iteration adds scenarios here
and re-runs these unchanged as its regression floor.

Groups:

- `TestScheduledDelivery`: the happy paths and the gates (armed, unarmed, stale between fire and
  pickup, schedule permissions).
- `TestOverlap`: a schedule firing while its last run is still queued or executing, two scheduler
  processes racing one slot, concurrent manual starts, the across-configuration rule.
- `TestWorkerFailure`: a worker that dies before it starts, one that dies after it sent, a task row
  lost, a deadline passed with the thread still alive, and the run that comes after each.
- `TestAbortCleanup`: the clean-up outbox: once per run, never after a dry run, refused on a code or
  binding change, a lost dispatch recovered, a doubled dispatch harmless, a rotated credential used.
- `TestCollectorScenarios`: the same failure shapes for a scheduled collector.

Spec: spec-tap-cares-scheduler.md, spec-tap-cares-v0.md (Emitters), spec-tap-cares-run.md,
spec-tap-cares-run-configuration.md (concurrency, emitter arming).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tap_cares.tests import emitter_kit as kit
from tap_cares.tests.emitter_kit import CLEANUPS, WIRE, EmitterWorld, emitter_world
from tap_cares.tests.scenario_kit import (
    Queue,
    Worker,
    emissions_of,
    expire_deadline,
    fires_of,
    fresh,
    ledger_queue,
    release,
    schedule,
    tick,
    wait_parked,
)

DELIVER: list[dict[str, Any]] = [{"send": "upload", "answer": "delivered", "status": 200}]


def _parked_script(gate: str) -> list[dict[str, Any]]:
    """Send, record the answer, then park at `gate` until the test releases it."""
    return [{"send": "upload", "answer": "delivered"}, {"wait": gate}]


def _sent_then_parked(gate: str) -> list[dict[str, Any]]:
    """Send with no answer yet, then park: the request may be on the other side."""
    return [{"send": "upload", "answer": None}, {"wait": gate}]


@pytest.fixture
def world() -> Iterator[EmitterWorld]:
    with emitter_world() as w:
        yield w


@pytest.fixture
def queue() -> Iterator[Queue]:
    with ledger_queue() as q:
        yield q


def _armed(world: EmitterWorld, script: list[dict[str, Any]] | None = None, short: str = "scripted", **kw: Any) -> Any:
    config = world.configure(short, DELIVER if script is None else script, **kw)
    world.arm(config)
    return config


def _fire_status(sched: Any) -> list[str]:
    return [f.status for f in fires_of(sched)]


# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestScheduledDelivery:
    def test_armed_schedule_delivers(self, world, queue):
        config = _armed(world)
        sched = schedule(config)
        tick()
        (job,) = emissions_of(config)
        assert job.status == "running" and job.task_started_at is None  # queued, not yet picked up
        Worker("w1").run_next(queue)
        job = fresh(job)
        assert (job.status, job.outcome, job.dry_run) == ("complete", "delivered", False)
        assert _fire_status(sched) == ["TRIGGERED"]
        from tap_grid.models import Edge

        assert Edge.objects.filter(edge_type="TRIGGERED_EMISSION", to_entity_id=job.entity_id).count() == 1
        assert len(WIRE) == 1

    def test_unarmed_schedule_dry_runs_every_fire(self, world, queue):
        config = world.configure("scripted", DELIVER)
        schedule(config)
        for minute in range(3):
            tick(minute)
            Worker(f"w{minute}").run_next(queue)
        jobs = emissions_of(config)
        assert [(j.dry_run_reason, j.status) for j in jobs] == [("unarmed", "complete")] * 3
        assert WIRE == []

    def test_edit_between_fire_and_pickup_makes_the_run_stale(self, world, queue):
        # Codex check 3, the edit race: the fire admitted the run on the armed revision; an edit
        # lands before a worker picks it up. The run pins the revision it reads at start, sees it
        # differs from what was armed, and sends nothing.
        config = _armed(world)
        schedule(config)
        tick()
        world.edit(config, settings={"script": [{"send": "different", "answer": "delivered"}]})
        Worker("w1").run_next(queue)
        (job,) = emissions_of(config)
        assert (job.dry_run, job.dry_run_reason) == (True, "arm_stale")
        from tap_cares.models import RunConfiguration

        latest = RunConfiguration.history.model.objects.filter(entity_id=config.entity_id).order_by("-history_id")[0]
        assert job.run_configuration_history_id == latest.history_id
        assert [s["operation"] for s in job.sends] == ["different"] and WIRE == []

    def test_disarm_between_fire_and_pickup(self, world, queue):
        config = _armed(world)
        schedule(config)
        tick()
        world.arm(config, on=False)
        Worker("w1").run_next(queue)
        assert emissions_of(config)[0].dry_run_reason == "unarmed"
        assert WIRE == []

    def test_scheduling_an_emitter_needs_schedule_emitters(self, world):
        from tap_auth.actors import acting_as
        from tap_auth.errors import CapabilityDenied
        from tap_cares.tests.test_run_configuration_model import _operator

        config = _armed(world)
        with acting_as(_operator("cares.manage_schedules", "cares.toggle_schedules")), pytest.raises(CapabilityDenied):
            schedule(config)
        with acting_as(_operator("cares.schedule_emitters")):
            sched = schedule(config)
        from tap_cares.services import set_schedule_enabled

        with acting_as(_operator("cares.toggle_schedules")), pytest.raises(CapabilityDenied):
            set_schedule_enabled(sched, False)

    def test_retargeting_a_collector_schedule_onto_an_emitter_needs_schedule_emitters(self, world):
        from tap_auth.actors import acting_as
        from tap_cares.schedule_consistency import SCHEDULE_EMITTERS
        from tap_cares.tests.test_run_configuration_model import _operator
        from tap_grid.models import Edge
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        sched = schedule(world.configure("scripted", DELIVER))
        other = world.configure("scripted", DELIVER)
        old = Edge.objects.get(from_entity_id=sched.entity_id, edge_type="SCHEDULED_TARGET")
        with acting_as(_operator("cares.manage_schedules", "grid.write", "grid.read", "grid.delete")):
            result = write_batch(
                [
                    WriteOperation(verb="delete_edge", target=old.entity_id),
                    WriteOperation(
                        verb="create_edge",
                        from_target=sched.entity_id,
                        to_target=other.entity_id,
                        edge_type="SCHEDULED_TARGET",
                    ),
                ],
                batch_name="retarget",
                batch_description="retarget a schedule onto another configuration",
            )
        assert not result.success
        assert SCHEDULE_EMITTERS in str([e.message for e in result.errors]) + str(
            [e.message for r in result.results for e in r.errors]
        )


# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestOverlap:
    def test_fire_while_the_last_run_is_still_queued_is_skipped(self, world, queue):
        config = _armed(world)
        sched = schedule(config)
        tick(0)
        tick(1)  # the first run has not been picked up: it still holds the slot
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]
        assert len(emissions_of(config)) == 1
        Worker("w1").run_next(queue)
        tick(2)
        assert _fire_status(sched)[-1] == "TRIGGERED"

    def test_fire_while_the_last_run_is_executing_is_skipped_then_admitted(self, world, queue):
        config = _armed(world, _parked_script("hold"))
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("hold")
        tick(1)
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]
        release("hold")
        worker.join()
        tick(2)
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED", "TRIGGERED"]

    def test_schedule_active_runs_counts_what_the_scheduler_counts(self, world, queue):
        """Issue# 1437 - tap: the public read is the scheduler's own overlap count, for an emitter schedule too."""
        from tap_cares.services import schedule_active_runs

        config = _armed(world, _parked_script("count"))
        sched = schedule(config)
        assert schedule_active_runs(sched) == 0
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("count")
        assert schedule_active_runs(sched) == 1  # its emission is running: it holds the slot
        release("count")
        worker.join()
        assert schedule_active_runs(sched) == 0

    def test_max_active_runs_above_one_is_still_bounded_by_the_emitters_overlap(self, world, queue):
        # The schedule allows two, but ScriptedEmitter forbids overlap within a configuration:
        # admission refuses the second start and the fire is skipped naming the blocking run.
        config = _armed(world)
        sched = schedule(config, max_active_runs=2)
        tick(0)
        tick(1)
        fires = fires_of(sched)
        assert [f.status for f in fires] == ["TRIGGERED", "SKIPPED"]
        first = emissions_of(config)[0]
        assert str(first.entity_id) in fires[1].summary
        refused = emissions_of(config)[1]
        assert (refused.status, refused.refusal_reason, refused.blocked_by_job_id) == (
            "failed",
            "overlap_refused",
            first.entity_id,
        )
        assert queue.emitter_tasks() and len(queue.emitter_tasks()) == 1  # the refused start was never queued

    def test_parallel_emitter_cap_is_honoured(self, world, queue):
        config = _armed(world, short="parallel", max_concurrent_runs=2)
        sched = schedule(config, max_active_runs=5)
        for minute in range(3):
            tick(minute)
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED", "SKIPPED"]

    def test_two_scheduler_processes_racing_one_slot_fire_once(self, world, queue):
        import threading

        from django.db import connection

        config = _armed(world)
        sched = schedule(config)
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def racer() -> None:
            try:
                barrier.wait(10)
                tick(0)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=racer) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert not errors, errors
        assert _fire_status(sched) == ["TRIGGERED"]
        assert len(emissions_of(config)) == 1

    def test_concurrent_manual_starts_with_one_key_open_one_run(self, world, queue):
        import threading

        from django.db import connection

        from tap_auth.actors import acting_as
        from tap_cares.tests.test_run_configuration_model import _operator

        config = _armed(world)
        operator = _operator("cares.run_emitters")
        barrier = threading.Barrier(3)
        seen: list[Any] = []
        errors: list[BaseException] = []

        from tap_cares.services import run_emission

        emitter = world.emitters["scripted"]

        def press() -> None:
            try:
                barrier.wait(10)
                with acting_as(operator):
                    seen.append(
                        run_emission(
                            emitter,
                            dry_run=False,
                            run_configuration=config,
                            manual_run=True,
                            manual_run_source="web",
                            idempotency_key="click-1",
                        )
                    )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=press) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert not errors, errors
        assert len({j.entity_id for j in seen}) == 1
        assert len(emissions_of(config)) == 1

    def test_serial_emitter_refuses_overlap_across_configurations(self, world, queue):
        a = _armed(world, short="serial")
        b = _armed(world, short="serial")
        first = world.run(a)
        second = world.run(b)
        assert first.status == "running"
        assert (second.status, second.refusal_reason, second.blocked_by_job_id) == (
            "failed",
            "overlap_refused",
            first.entity_id,
        )

    def test_scripted_emitter_allows_overlap_across_configurations(self, world, queue):
        a, b = _armed(world), _armed(world)
        assert world.run(a).status == world.run(b).status == "running"


# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestWorkerFailure:
    def test_worker_dies_before_starting_the_run(self, world, queue):
        config = _armed(world)
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.claim_next(queue)
        worker.crash()
        tick(1)  # the mop-up closes the dead run before the overlap count; the new fire is admitted
        first, second = emissions_of(config)
        assert (first.status, first.closed_by, first.failure_kind) == ("abandoned", "mop_up", "abandoned")
        assert first.cleanup_status == ""  # nothing was sent, so nothing to clean up
        assert second.status == "running"
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]

    def test_worker_dies_after_it_sent(self, world, queue):
        config = _armed(world, _sent_then_parked("never"))
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("never")
        worker.crash()
        tick(1)
        first = emissions_of(config)[0]
        assert (first.status, first.closed_by) == ("abandoned", "mop_up")
        assert first.outcome == "unknown"  # the request may be on the other side
        assert first.cleanup_status == "enqueued"
        # The thread was never told to stop (steady_queue's limitation); when it resumes, it
        # cannot record another send and its close changes nothing.
        release("never")
        worker.join()
        assert fresh(first).status == "abandoned"

    def test_queued_run_whose_task_row_is_lost(self, world, queue):
        config = _armed(world)
        schedule(config)
        tick(0)
        queue.lose(queue.emitter_tasks()[0])
        tick(1)
        first, second = emissions_of(config)
        assert first.status == "abandoned" and "no steady_queue job row" in first.failure
        assert second.status == "running"

    def test_queued_run_waiting_its_turn_is_not_abandoned_by_age(self, world, queue):
        from datetime import timedelta

        from django.utils import timezone

        from tap_cares.models import EmissionJob

        config = _armed(world)
        sched = schedule(config)
        tick(0)
        (job,) = emissions_of(config)
        EmissionJob.objects.filter(pk=job.pk).update(started_at=timezone.now() - timedelta(days=1))  # type: ignore[misc]
        tick(1)
        assert fresh(job).status == "running"
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]

    def test_deadline_passes_while_the_thread_is_alive(self, world, queue):
        config = _armed(world, [{"send": "first", "answer": None}, {"wait": "slow"}, {"send": "second"}])
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("slow")
        job = emissions_of(config)[0]
        expire_deadline(job)
        tick(1)
        job = fresh(job)
        assert (job.status, job.failure_kind, job.closed_by) == ("abandoned", "deadline_exceeded", "mop_up")
        # The slot is held while its thread still runs (req-tap-cares-run-mopup-4).
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]
        release("slow")
        worker.join()
        job = fresh(job)
        assert job.status == "abandoned"
        assert [s["operation"] for s in job.sends] == ["first"]  # record_send refused the second
        assert [w["operation"] for w in WIRE] == ["first"]
        tick(2)
        assert _fire_status(sched)[-1] == "TRIGGERED"  # the thread finished: the slot is free

    def test_late_evidence_after_abandon(self, world, queue):
        from tap_cares.emission import EmissionContext, SendPermit

        config = _armed(world, _sent_then_parked("late"))
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("late")
        job = emissions_of(config)[0]
        expire_deadline(job)
        tick(1)
        ctx = EmissionContext(str(job.entity_id), dry_run=False, deadline_at=job.deadline_at)
        ctx.record_outcome(SendPermit(str(job.entity_id), 0, True), "delivered", response_status=200)
        job = fresh(job)
        assert (job.status, job.outcome) == ("abandoned", "delivered")
        release("late")
        worker.join()

    def test_failed_run_then_the_next_fire_succeeds(self, world, queue):
        config = _armed(world, [{"raise": "RuntimeError", "message": "destination 500"}])
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_next(queue)
        assert worker.errors and "destination 500" in str(worker.errors[0])
        first = emissions_of(config)[0]
        assert (first.status, first.failure_kind, first.closed_by) == ("failed", "error", "run")
        world.edit(config, settings={"script": DELIVER})
        world.arm(config)
        tick(1)
        worker.run_next(queue)
        assert emissions_of(config)[1].status == "complete"
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]

    @pytest.mark.parametrize(
        ("script", "conclusion", "outcome"),
        [
            ([{"send": "u", "answer": "refused", "status": 401}], "failed", "refused"),
            ([{"send": "u", "answer": "partial", "accepted": 9, "rejected": 1}], "partial", "partial"),
            ([{"send": "u", "answer": "unknown"}, {"send": "u", "answer": "delivered"}], "failed", "unknown"),
            (
                [{"send": "u", "answer": "unknown"}, {"send": "u", "answer": "delivered"}, {"conclude": "delivered"}],
                "complete",
                "delivered",
            ),
        ],
    )
    def test_scheduled_run_outcomes(self, world, queue, script, conclusion, outcome):
        """A normal return closes `complete`; the delivery is the conclusion (req-tap-cares-run-conclusion-8)."""
        config = _armed(world, script)
        schedule(config)
        tick(0)
        Worker("w1").run_next(queue)
        job = emissions_of(config)[0]
        assert (job.status, job.conclusion, job.outcome) == ("complete", conclusion, outcome)


# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestAbortCleanup:
    def _abandoned_after_send(self, world: EmitterWorld, queue: Queue, gate: str) -> tuple[Any, Worker]:
        config = _armed(world, _sent_then_parked(gate))
        world.run(config)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked(gate)
        worker.crash()
        from tap_cares.models import EmissionJob
        from tap_cares.run_lifecycle import mop_up

        mop_up(EmissionJob)
        return emissions_of(config)[0], worker

    def _finish(self, worker: Worker, gate: str) -> None:
        release(gate)
        worker.join()

    def test_cleanup_runs_once_with_the_current_credential(self, world, queue):
        job, worker = self._abandoned_after_send(world, queue, "c1")
        assert job.cleanup_status == "enqueued"
        kit.load_envelopes(main="tok-rotated-after-abandon")  # rotation: same ref, new credential
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "succeeded" and job.cleanup_started_at is not None
        assert [c["token"] for c in CLEANUPS] == ["tok-rotated-after-abandon"]
        from tap_cares.models import EmissionJob
        from tap_cares.run_lifecycle import mop_up

        mop_up(EmissionJob)
        assert queue.cleanup_tasks() == []  # never dispatched again
        self._finish(worker, "c1")

    def test_doubled_dispatch_calls_the_hook_once(self, world, queue):
        from tap_cares.run_lifecycle import run_abort_cleanup

        job, worker = self._abandoned_after_send(world, queue, "c2")
        run_abort_cleanup.enqueue("tap_cares.emissionjob", str(job.entity_id))  # a lost `enqueued` write's twin
        cleaner = Worker("cleaner")
        cleaner.run_next(queue, "cleanup")
        cleaner.run_next(queue, "cleanup")
        assert len(CLEANUPS) == 1
        self._finish(worker, "c2")

    def test_lost_dispatch_is_recovered(self, world, queue):
        from tap_cares.models import EmissionJob
        from tap_cares.run_lifecycle import mop_up

        job, worker = self._abandoned_after_send(world, queue, "c3")
        queue.lose(queue.cleanup_tasks()[0])
        mop_up(EmissionJob)  # the enqueued row's task is gone, nothing started: pending, then dispatched again
        assert fresh(job).cleanup_status == "enqueued"
        Worker("cleaner").run_next(queue, "cleanup")
        assert fresh(job).cleanup_status == "succeeded" and len(CLEANUPS) == 1
        self._finish(worker, "c3")

    def test_cleanup_task_died_mid_hook_is_failed_not_retried(self, world, queue):
        from tap_cares.models import EmissionJob
        from tap_cares.run_lifecycle import mop_up

        job, worker = self._abandoned_after_send(world, queue, "c4")
        cleaner = Worker("cleaner")
        task_row = cleaner.claim_next(queue, "cleanup")
        EmissionJob.objects.filter(pk=job.pk).update(cleanup_started_at=job.finished_at)  # type: ignore[misc]
        cleaner.crash()
        mop_up(EmissionJob)
        job = fresh(job)
        assert job.cleanup_status == "failed" and "died after it started" in job.cleanup_failure
        assert CLEANUPS == [] and queue.cleanup_tasks() == []
        del task_row
        self._finish(worker, "c4")

    def test_code_changed_refuses_the_cleanup(self, world, queue, monkeypatch):
        job, worker = self._abandoned_after_send(world, queue, "c5")
        monkeypatch.setattr("tap_cares.run_record.source_hash", lambda cls: "0" * 64)
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "refused" and job.cleanup_failure.startswith("code_changed")
        assert CLEANUPS == []
        monkeypatch.undo()
        self._finish(worker, "c5")

    def test_binding_changed_refuses_the_cleanup(self, world, queue):
        job, worker = self._abandoned_after_send(world, queue, "c6")
        from tap_cares.models import RunConfiguration

        config = RunConfiguration.objects.get(entity_id=job.run_configuration_id)
        world.edit(config, secret_ref=f"{kit.SCOPE}:other")
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "refused" and job.cleanup_failure.startswith("binding_changed")
        assert CLEANUPS == []
        self._finish(worker, "c6")

    def test_no_cleanup_after_a_dry_run(self, world, queue):
        from tap_cares.models import EmissionJob
        from tap_cares.run_lifecycle import mop_up

        config = world.configure("scripted", _sent_then_parked("c7"))  # unarmed: a dry run
        world.run(config)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("c7")
        worker.crash()
        mop_up(EmissionJob)
        job = emissions_of(config)[0]
        assert job.status == "abandoned" and job.cleanup_status == ""
        assert queue.cleanup_tasks() == []
        self._finish(worker, "c7")

    def test_no_cleanup_for_a_run_its_own_code_closed(self, world, queue):
        config = _armed(world, [{"send": "u", "answer": None}, {"raise": "RuntimeError"}])
        world.run(config)
        Worker("w1").run_next(queue)
        job = emissions_of(config)[0]
        assert (job.status, job.closed_by, job.cleanup_status) == ("failed", "run", "")


# ---------------------------------------------------------------------------


@pytest.fixture
def collector_world(isolate_collector_registry) -> Iterator[dict[str, Any]]:
    from tap_cares.models import Collector
    from tap_cares.registry import reconcile_collector_nodes, register_collector
    from tap_cares.run_record import configurations_of
    from tap_cares.tests.fakes import BoomCollector, HappyCollector, seed_test_configurations

    register_collector("happy", HappyCollector, scope="scenario_c", name="happy", description="scenario")
    register_collector("boom", BoomCollector, scope="scenario_c", name="boom", description="scenario")
    reconcile_collector_nodes()
    seed_test_configurations()
    rows = {
        c.collector_registry.split(":")[1]: c  # type: ignore[attr-defined]
        for c in Collector.objects.filter(collector_registry__startswith="scenario_c")
    }
    yield {k: configurations_of(v)[0] for k, v in rows.items()}


@pytest.mark.django_db(transaction=True)
class TestCollectorScenarios:
    def test_scheduled_collector_runs_on_a_worker(self, collector_world, queue):
        from tap_cares.tests.scenario_kit import collections_of

        config = collector_world["happy"]
        sched = schedule(config)
        tick(0)
        (job,) = collections_of(config)
        assert (job.status, job.task_started_at) == ("running", None)  # queued
        Worker("w1").run_next(queue, "collector")
        assert fresh(job).status == "complete"
        assert _fire_status(sched) == ["TRIGGERED"]

    def test_collector_worker_crash_is_reaped_and_the_next_fire_runs(self, collector_world, queue):
        from tap_cares.tests.scenario_kit import collections_of

        config = collector_world["happy"]
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.claim_next(queue, "collector")
        worker.crash()
        tick(1)
        first, second = collections_of(config)
        assert (first.status, first.closed_by) == ("abandoned", "mop_up")
        assert first.failure.startswith("Abandoned: its task is dead:")
        assert (second.status, second.task_started_at) == ("running", None)
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]

    def test_collector_fire_while_queued_is_skipped(self, collector_world, queue):
        config = collector_world["happy"]
        sched = schedule(config)
        tick(0)
        tick(1)
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]

    def test_failing_collector_does_not_wedge_its_schedule(self, collector_world, queue):
        from tap_cares.tests.scenario_kit import collections_of

        config = collector_world["boom"]
        sched = schedule(config)
        for minute in range(3):
            tick(minute)
            Worker(f"w{minute}").run_next(queue, "collector")
        assert [j.status for j in collections_of(config)] == ["failed"] * 3
        assert _fire_status(sched) == ["TRIGGERED"] * 3
