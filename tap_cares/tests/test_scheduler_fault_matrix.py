"""The scheduler fault matrix: a fault model for scheduled and manual runs, and its coverage.

`test_scheduler_scenarios.py` found two real bugs from shapes likely in the field. This module
turns those shapes into a model, so coverage is chosen rather than accumulated: name the
dimensions a run varies along, state what must hold under each fault, cover every fault alone,
then the pairs that touch the same state, then the few triples the field is most likely to deal.

Both modules run on the same kits (`scenario_kit`, `emitter_kit`) and the same real code: the
scheduler tick, admission, the task bodies, the mop-up and the clean-up outbox, against the
steady_queue rows a worker would leave. Scenarios stay declarative; any new primitive goes in a kit.

Fault model
===========

A run in the field varies along six dimensions. One value of each is the normal path (marked *).

T  Trigger           T1* a scheduled fire; T2 a manual run (with or without an idempotency key);
                     T3 a scheduled fire of a seeded, not-configurable configuration.
C  Component         C1* an emitter; C2 a collector.
W  Worker events     W0* the task runs normally; W1 it waits unclaimed in the queue (any age);
   (on the run task, W2 the worker dies after the claim, before the body starts;
   or on the clean-up W3 it dies mid-send (the request made, no answer);
   task)             W4 the task row is lost before any worker claims it;
                     W5 it stalls past the deadline with its thread alive, then resumes;
                     W6 it stalls past the alive threshold, is declared dead, then resumes;
                     W7 a graceful shutdown releases its claim back to the queue before the body
                        starts; W8 the same release mid-send, so a second worker claims a job whose
                        first execution has already sent; W9 it dies after the body closed the
                        run, before steady_queue recorded the task finished.
A  Destination       A1* delivered; A2 partial; A3 refused; A4 unknown, later refined or not;
   answer            A5 no answer at all; A6 the emitter's code raises; A7 it is cancelled
                     (a BaseException); A8 its error echoes the credential.
K  Concurrency       K1 two scheduler ticks race one slot; K2 a fire while the last run is queued;
                     K3 a fire while it is executing; K4 two workers on one job (= W8);
                     K5 a manual run against a scheduled one (queued, executing, or racing the
                     tick); K6 concurrent manual starts with one key; K7 runs of two
                     configurations of one emitter (the across rule); K8 a schedule cap
                     (`max_active_runs`) or a configuration cap (`max_concurrent_runs`).
X  Configuration     X0* armed and unchanged; X1 unarmed; X2 an edit after the fire, before
   and credential    pickup (settings, secret_ref, name, max_concurrent_runs); X3 disarmed after
   changes           the fire; X4 an edit while the run executes; X5 the credential rotated at the
   mid-flight        same secret_ref; X6 the schedule disabled with a run queued; X7 the
                     destination reports another account for the same series; X8 the code changed
                     before a clean-up.

Invariants
==========

`scenario_kit.Invariants` checks these against everything a scenario leaves; every test here
calls it, and each test also asserts the fault's own expected ending.

I1 at most one fire per (schedule, slot).          I2 every fire is decided, with its one edge.
I3 no request without a proceeding permit, and     I4 every send record was written while the run
   never in a dry run.                                was running and before its deadline.
I5 a terminal status is sticky; `abandoned` iff    I6 a job's outcome is what its attempts and
   closed by the mop-up.                              conclusion say.
I7 a refused start runs nothing.                   I8 `on_abort` at most once per job, only after an
                                                      outside end that followed a recorded effect.
I9 admitted runs never overlap beyond what the     I10 the complete runs of one series confirm one
   component declares; a deadline-abandoned run        account.
   holds its slot until its task ends.             I11 no credential in any record, log line,
                                                       traceback or recorded worker error.

Per fault, the invariant that is its point (the rest must hold regardless):
W2/W3/W4/W6 -> I5 and the next fire runs (no wedged slot); W3 -> I8 (clean-up pending);
W5 -> I4, I9; W7/W8 -> I3 (a send is made once); W9 -> I5; A2-A5 -> I6; A6-A8 -> I5, I11;
K1 -> I1; K2/K3/K5/K7/K8 -> I9 and the refusal or skip names the blocker; K6 -> one run;
X1-X4 -> I3 (dry run, `arm_stale`); X5 -> the run or clean-up uses the new credential; X6 -> no
new fire, the queued run still runs; X7 -> I10; X8 -> I8 (refused, never run).

Coverage table
==============

Single faults, one dimension off the normal path (S: test_scheduler_scenarios.py, F: this file):

| Fault | Test |
| --- | --- |
| T1 W0 A1 X0 (the normal path) | S TestScheduledDelivery.test_armed_schedule_delivers |
| T2 manual run | F TestSingleFaults.test_manual_run_delivers |
| T3 seeded configuration | F TestSingleFaults.test_seeded_configuration_delivers_on_schedule |
| C2 collector | S TestCollectorScenarios.test_scheduled_collector_runs_on_a_worker |
| W1 queued, any age | S TestWorkerFailure.test_queued_run_waiting_its_turn_is_not_abandoned_by_age |
| W2 died before start | S TestWorkerFailure.test_worker_dies_before_starting_the_run |
| W2 on a collector | S TestCollectorScenarios.test_collector_worker_crash_is_reaped_and_the_next_fire_runs |
| W3 died mid-send | S TestWorkerFailure.test_worker_dies_after_it_sent |
| W4 task row lost | S TestWorkerFailure.test_queued_run_whose_task_row_is_lost |
| W4 on a collector | F TestSingleFaults.test_collector_task_row_lost |
| W5 deadline, thread alive | S TestWorkerFailure.test_deadline_passes_while_the_thread_is_alive, test_late_evidence_after_abandon |
| W6 declared dead, resumes | F TestSingleFaults.test_worker_declared_dead_then_resumes_sends_nothing |
| W6 seen alive again in time | F TestSingleFaults.test_worker_stall_healed_before_any_tick_completes |
| W6 on a collector | F TestSingleFaults.test_collector_reaped_then_its_worker_resumes |
| W7 claim released before start | F TestSingleFaults.test_claim_released_before_start_runs_once |
| W8 claim released mid-send | F TestSingleFaults.test_claim_released_mid_send_is_not_sent_again (was a bug: fixed) |
| W9 died after its close | F TestSingleFaults.test_died_after_the_close_before_the_queue_recorded_it |
| W2 on the clean-up task | F TestSingleFaults.test_cleanup_worker_died_before_the_hook_is_recovered |
| W3 on the clean-up task | S TestAbortCleanup.test_cleanup_task_died_mid_hook_is_failed_not_retried |
| W4 on the clean-up task | S TestAbortCleanup.test_lost_dispatch_is_recovered |
| K4 on the clean-up task | S TestAbortCleanup.test_doubled_dispatch_calls_the_hook_once |
| A2-A4 | S TestWorkerFailure.test_scheduled_run_outcomes (4 cases) |
| A5 no answer, A7 cancelled, A8 credential in error, account confirmed | F TestSingleFaults.test_scheduled_run_endings (5 cases) |
| A7 + A8 a non-Exception echoing the credential, on the emitter, collector and clean-up tasks | F TestSingleFaults.test_scheduled_run_endings (A7-A8 case), test_interrupt_echoing_the_credential_still_reaches_the_worker (2 cases), test_collector_interrupt_echoing_the_credential_still_reaches_the_worker, test_cleanup_interrupt_echoing_the_credential_still_reaches_the_worker |
| A6 the emitter raises | S TestWorkerFailure.test_failed_run_then_the_next_fire_succeeds |
| A6 on a collector | S TestCollectorScenarios.test_failing_collector_does_not_wedge_its_schedule |
| K1 two ticks, one slot | S TestOverlap.test_two_scheduler_processes_racing_one_slot_fire_once |
| K1 on a collector | F TestSingleFaults.test_collector_two_ticks_race_one_slot |
| K2 fire while queued | S TestOverlap.test_fire_while_the_last_run_is_still_queued_is_skipped |
| K2 on a collector | S TestCollectorScenarios.test_collector_fire_while_queued_is_skipped |
| K3 fire while executing | S TestOverlap.test_fire_while_the_last_run_is_executing_is_skipped_then_admitted |
| K5 manual run, scheduled run queued | F TestSingleFaults.test_manual_run_while_a_scheduled_run_is_queued_is_refused |
| K5 fire, manual run live | F TestSingleFaults.test_fire_while_a_manual_run_is_live_is_skipped |
| K5 manual run racing the tick | F TestSingleFaults.test_manual_run_racing_the_tick_opens_one_run |
| K6 concurrent manual starts | S TestOverlap.test_concurrent_manual_starts_with_one_key_open_one_run |
| K7 across configurations | S TestOverlap.test_serial_emitter_refuses_overlap_across_configurations, test_scripted_emitter_allows_overlap_across_configurations |
| K8 caps | S TestOverlap.test_max_active_runs_above_one_is_still_bounded_by_the_emitters_overlap, test_parallel_emitter_cap_is_honoured |
| X1 unarmed | S TestScheduledDelivery.test_unarmed_schedule_dry_runs_every_fire |
| X2 settings edited before pickup | S TestScheduledDelivery.test_edit_between_fire_and_pickup_makes_the_run_stale |
| X2 other fields edited before pickup | F TestSingleFaults.test_any_edit_before_pickup_makes_the_run_stale (3 cases) |
| X3 disarmed before pickup | S TestScheduledDelivery.test_disarm_between_fire_and_pickup |
| X4 edited while executing | F TestSingleFaults.test_edit_while_executing_keeps_the_pinned_revision |
| X5 rotated before pickup | F TestSingleFaults.test_rotation_before_pickup_uses_the_new_credential |
| X5 rotated before clean-up | S TestAbortCleanup.test_cleanup_runs_once_with_the_current_credential |
| X6 schedule disabled | F TestSingleFaults.test_schedule_disabled_with_a_run_queued |
| X6 disabled, then re-enabled | F TestSingleFaults.test_emitter_schedule_disabled_then_re_enabled_fires_again (was a bug: fixed) |
| X7 another account | F TestSingleFaults.test_another_account_in_the_series_is_misconfigured (2 cases) |
| X8 code changed | S TestAbortCleanup.test_code_changed_refuses_the_cleanup |
| X3 disarmed before clean-up | F TestSingleFaults.test_disarm_after_the_abandon_refuses_the_cleanup |
| X2 secret_ref edited before clean-up | S TestAbortCleanup.test_binding_changed_refuses_the_cleanup |
| X1 unarmed run abandoned (no clean-up) | S TestAbortCleanup.test_no_cleanup_after_a_dry_run |
| A6 own close (no clean-up) | S TestAbortCleanup.test_no_cleanup_for_a_run_its_own_code_closed |

Authorization, outside the runtime model: S TestScheduledDelivery.test_scheduling_an_emitter_needs_
schedule_emitters and test_retargeting_a_collector_schedule_onto_an_emitter_needs_schedule_emitters.

Double faults (TestDoubleFaults), each pair chosen because both faults touch one piece of state;
each test's docstring names it. Doubles the S module already holds: W3 + X5 (S test_cleanup_runs_
once_with_the_current_credential), W4 + K2 (S test_queued_run_whose_task_row_is_lost), W5 + K3 (S
test_deadline_passes_while_the_thread_is_alive), A6 + X2 (S test_failed_run_then_the_next_fire_
succeeds).

| Pair | Shared state | Test |
| --- | --- | --- |
| K1 + K3 | the schedule's claim and its overlap count | test_two_ticks_race_a_slot_while_the_last_run_executes |
| K1 + W3 | the mop-up's row lock and the clean-up outbox | test_two_ticks_race_to_mop_up_one_dead_run |
| K1 + K5 | the configuration row lock taken by admission | F single test_manual_run_racing_the_tick_opens_one_run is this pair's K-half; see triple TR3 |
| W5 + K5 | `live_emission_jobs`, read by admission and the overlap count | test_manual_run_while_a_deadline_abandoned_run_still_sends |
| W5 + cleanup | the job row: the resumed thread's late evidence and the hook | test_cleanup_runs_while_the_deadline_abandoned_thread_resumes |
| W3 + X2/X3/X5 | the pinned revision and secret_ref the clean-up checks | test_change_mid_send_then_crash_decides_the_cleanup (3 cases) |
| W2/W3/W4 + W4 | the reaper's evidence for one task | test_dead_task_evidence_closes_the_run_once (3 cases) |
| W2 + X6 | the mop-up, which runs per tick, not per schedule | test_disabled_schedule_still_has_its_dead_run_closed |
| W2 + K8 | the configuration cap's live count | test_dead_run_frees_its_cap_slot_at_the_next_tick |
| W2 + K6/T2 | the idempotency key's job row | test_retried_manual_press_after_a_dead_worker_returns_the_first_run |
| X7 + X2 | the series key (configuration, secret_ref) | test_new_secret_ref_starts_a_new_account_series |
| W8 + W5 | the job's deadline and its second execution | test_released_claim_rerun_after_the_deadline_sends_nothing |

Triple faults (TestTripleFaults), the combinations judged most plausible in the field:

| Triple | Why | Test |
| --- | --- | --- |
| W3 + W5 + X5 | a worker hangs mid-send and is killed after the deadline; the operator rotates the credential before the clean-up runs | test_crash_mid_send_past_the_deadline_then_rotation_before_cleanup |
| K1 + K3 + W4 | two scheduler replicas tick while the last run's task row was pruned | test_two_ticks_while_the_last_run_lost_its_task_row |
| W5 + K5 + K3 | an operator presses Run and the schedule fires while a deadline-abandoned thread still sends | test_manual_run_and_fire_both_wait_for_a_deadline_held_slot |
| X4 + W3 + X2 | the operator edits a live run, it dies, they re-arm: the clean-up is refused and the next fire sends the new settings | test_edit_mid_send_crash_then_rearm |
| K1 + W3 + W4 | two ticks race over a dead run, and the clean-up's dispatch is lost | test_two_ticks_dead_run_and_a_lost_cleanup_dispatch |

Deliberately out of the model: authorization (its own S tests), progressive collection, the web
Run button, more than two scheduler processes, and timeouts the kit would have to invent.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tap_cares.collectors import CollectorBase
from tap_cares.tests import emitter_kit as kit
from tap_cares.tests.emitter_kit import CLEANUPS, LOADED_TOKENS, WIRE, EmitterWorld, emitter_world
from tap_cares.tests.fakes import NotConfigurable
from tap_cares.tests.scenario_kit import (
    Invariants,
    Queue,
    Worker,
    capture_logs,
    collections_of,
    emissions_of,
    expire_deadline,
    fires_of,
    fresh,
    ledger_queue,
    parked_or_finished,
    race,
    rearm_gate,
    release,
    resume,
    schedule,
    tick,
    wait_parked,
)

DELIVER: list[dict[str, Any]] = [{"send": "upload", "answer": "delivered", "status": 200}]

# A credential value registered the way an envelope's leaves are, then echoed by a collector's interrupt.
_LEAK_CANARY = "canary-7d41c09e2b6f-must-not-escape"
_CANARY_KIND = "fault_matrix_canary"


class _InterruptedCollector(NotConfigurable, CollectorBase):
    """A collector stopped mid-run by a non-Exception whose message echoes its credential."""

    def run(self, ctx: Any) -> None:
        raise KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}")


def _sent_then_parked(gate: str) -> list[dict[str, Any]]:
    """Send with no answer yet, then park: the request may be on the other side."""
    return [{"send": "upload", "answer": None}, {"wait": gate}]


def _delivered_then_parked(gate: str) -> list[dict[str, Any]]:
    return [{"send": "upload", "answer": "delivered"}, {"wait": gate}]


def _parked_then_sent(gate: str) -> list[dict[str, Any]]:
    """Park before the first send: a run that stalls before it does anything."""
    return [{"wait": gate}, {"send": "upload", "answer": "delivered"}]


@pytest.fixture
def world() -> Iterator[EmitterWorld]:
    with emitter_world() as w:
        yield w


@pytest.fixture
def queue() -> Iterator[Queue]:
    with ledger_queue() as q:
        yield q


@pytest.fixture
def inv(queue: Queue) -> Iterator[Invariants]:
    with capture_logs() as logs:
        yield Invariants(logs)


def _armed(world: EmitterWorld, script: list[dict[str, Any]] | None = None, short: str = "scripted", **kw: Any) -> Any:
    config = world.configure(short, DELIVER if script is None else script, **kw)
    world.arm(config)
    return config


def _fire_status(sched: Any) -> list[str]:
    return [f.status for f in fires_of(sched)]


def _mop_up() -> None:
    from tap_cares.models import EmissionJob
    from tap_cares.run_lifecycle import mop_up

    mop_up(EmissionJob)


def _press(world: EmitterWorld, config: Any, key: str = "") -> Any:
    """An operator's manual run of `config`, as the web Run button makes it."""
    from tap_auth.actors import acting_as
    from tap_cares.services import run_emission
    from tap_cares.tests.test_run_configuration_model import _operator

    emitter = next(e for short, e in world.emitters.items() if config.name.startswith(f"{short} "))
    operator = world.__dict__.get("operator") or world.__dict__.setdefault("operator", _operator("cares.run_emitters"))
    with acting_as(operator):
        return run_emission(
            emitter,
            dry_run=False,
            run_configuration=config,
            manual_run=True,
            manual_run_source="web",
            idempotency_key=key,
        )


def _crash_mid_send(world: EmitterWorld, queue: Queue, gate: str, config: Any | None = None) -> tuple[Any, Worker]:
    """A scheduled run that sent (no answer yet) and whose worker then died: W3."""
    config = config if config is not None else _armed(world, _sent_then_parked(gate))
    schedule(config)
    tick(0)
    worker = Worker("w1")
    worker.run_in_thread(queue)
    wait_parked(gate)
    worker.crash()
    return emissions_of(config)[0], worker


def schedules_of(config: Any) -> list[Any]:
    from tap_cares.models import Schedule
    from tap_grid.models import Edge

    ids = Edge.objects.filter(to_entity_id=config.entity_id, edge_type="SCHEDULED_TARGET").values_list(  # type: ignore[misc]
        "from_entity_id", flat=True
    )
    return list(Schedule.objects.filter(entity_id__in=list(ids)))


def _finish(worker: Worker, gate: str) -> None:
    release(gate)
    worker.join()


# ---------------------------------------------------------------------------
# Single faults
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestSingleFaults:
    """One dimension off the normal path; everything else as in the armed, scheduled delivery."""

    # -- T: trigger --------------------------------------------------------

    def test_manual_run_delivers(self, world, queue, inv):
        """T2: a manual run takes the same path as a fire, and records that it was manual."""
        config = _armed(world)
        job = _press(world, config, key="click-1")
        Worker("w1").run_next(queue)
        job = fresh(job)
        assert (job.status, job.outcome, job.manual_run, job.manual_run_source) == (
            "complete",
            "delivered",
            True,
            "web",
        )
        assert len(WIRE) == 1
        inv.check()

    def test_seeded_configuration_delivers_on_schedule(self, world, queue, inv):
        """T3: a not-configurable emitter's seeded configuration, armed by an operator, delivers its
        fixed script on a schedule; its run receives `settings = {}` and the seed's secret ref."""
        config = world.seeded("fixed")
        world.arm(config)
        sched = schedule(config)
        tick()
        Worker("w1").run_next(queue)
        (job,) = emissions_of(config)
        assert (job.status, job.outcome, job.dry_run) == ("complete", "delivered", False)
        assert job.secret_ref == f"{kit.SCOPE}:main" and [w["token"] for w in WIRE] == [kit.TOKEN]
        assert _fire_status(sched) == ["TRIGGERED"]
        inv.check()

    # -- C: a collector ----------------------------------------------------

    def test_collector_two_ticks_race_one_slot(self, collector_world, queue, inv):
        """K1 on a collector: the claim is the same compare-and-set whatever the component."""
        config = collector_world["happy"]
        sched = schedule(config)
        assert race(lambda: tick(0), lambda: tick(0)) == []
        assert _fire_status(sched) == ["TRIGGERED"]
        assert len(collections_of(config)) == 1
        inv.check()

    def test_collector_task_row_lost(self, collector_world, queue, inv):
        """W4 on a collector: a reservation (queued, task not started) whose task row is gone is
        abandoned by the mop-up, and the same tick's fire is admitted (req-tap-cares-runconfig-concurrency-12)."""
        config = collector_world["happy"]
        sched = schedule(config)
        tick(0)
        queue.lose(queue.collector_tasks()[0])
        tick(1)
        first, second = collections_of(config)
        assert (first.status, first.closed_by) == ("abandoned", "mop_up")
        assert first.failure.startswith("Abandoned: its task is dead:")
        assert (second.status, second.task_started_at) == ("running", None)
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        inv.check()

    def test_collector_interrupt_echoing_the_credential_still_reaches_the_worker(self, collector_world, queue, inv):
        """A7 + A8 on a collector: the run task shares the emitter's queue boundary, so the worker sees
        the interrupt as itself while the queue's failure row, the worker's error and the run row hold
        only the masked text (I11)."""
        from steady_queue.models import FailedExecution

        from tap.secret_masker import register_secret_data

        register_secret_data(_CANARY_KIND, {"token": _LEAK_CANARY})
        LOADED_TOKENS.add(_LEAK_CANARY)
        try:
            config = collector_world["interrupted"]
            schedule(config)
            tick(0)
            worker = Worker("w1")
            worker.run_next(queue, "collector")
            (error,) = worker.errors
            assert type(error) is KeyboardInterrupt
            assert error.__cause__ is None and error.__context__ is None
            assert "stopped while holding" in str(error) and _LEAK_CANARY not in str(error)
            (failed,) = FailedExecution.objects.all()
            assert failed.error.startswith("KeyboardInterrupt: stopped while holding")
            assert _LEAK_CANARY not in failed.error
            (job,) = collections_of(config)
            assert (job.status, job.failure_kind) == ("failed", "cancelled")
            assert _LEAK_CANARY not in job.failure and _LEAK_CANARY not in str(job.report)
            inv.check()
        finally:
            LOADED_TOKENS.discard(_LEAK_CANARY)

    def test_collector_reaped_then_its_worker_resumes(self, collector_world, queue, inv):
        """W6 on a collector: a worker whose heartbeat went stale is abandoned by the mop-up; if it
        then resumes and runs the body, nothing it writes reopens the run. A CollectionJob is a run
        (req-tap-cares-run-collection-job): terminal is sticky (req-tap-cares-run-lifecycle-2), and
        the task body's close is the conditional close from `running`. This replaces the reaper's
        old rule that the body's late write landed over the reap (req-tap-cares-collector-job-reaper-6)."""
        config = collector_world["happy"]
        schedule(config)
        tick(0)
        worker = Worker("w1")
        job = worker.claim_next(queue, "collector")
        worker.crash()
        tick(1)
        first = collections_of(config)[0]
        assert fresh(first).status == "abandoned"
        worker.heartbeat()
        worker.perform(job)
        assert (fresh(first).status, fresh(first).closed_by) == ("abandoned", "mop_up")
        inv.check()

    # -- W: worker events --------------------------------------------------

    def test_worker_declared_dead_then_resumes_sends_nothing(self, world, queue, inv):
        """W6: the worker stalls past steady_queue's alive threshold before its first send; the next
        tick abandons the run and admits the next fire. When the stalled thread resumes, its
        `record_send` is refused under the job's row lock, so no request is made (I3, I5)."""
        config = _armed(world, _parked_then_sent("stall"))
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("stall")
        worker.crash()
        tick(1)
        first, second = emissions_of(config)
        assert (first.status, first.closed_by, first.cleanup_status) == ("abandoned", "mop_up", "")
        assert second.status == "running" and _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        worker.heartbeat()
        _finish(worker, "stall")
        assert fresh(first).status == "abandoned" and fresh(first).sends == []
        assert WIRE == []
        inv.check()

    def test_worker_stall_healed_before_any_tick_completes(self, world, queue, inv):
        """W6, healed: a heartbeat that went stale and recovered before any mop-up looked is never
        seen; the run completes normally (req-tap-cares-run-mopup-3)."""
        config = _armed(world, _parked_then_sent("blip"))
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("blip")
        worker.crash()
        worker.heartbeat()
        tick(1)
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]
        _finish(worker, "blip")
        assert fresh(emissions_of(config)[0]).status == "complete"
        inv.check()

    def test_claim_released_before_start_runs_once(self, world, queue, inv):
        """W7: a graceful shutdown releases a claim whose body never started; the job returns to the
        queue and the next worker runs it, once."""
        config = _armed(world)
        schedule(config)
        tick(0)
        first = Worker("w1")
        first.claim_next(queue)
        first.shutdown()
        assert len(queue.emitter_tasks()) == 1
        tick(1)  # the released job is queued, not dead: its slot is held, nothing is abandoned
        Worker("w2").run_next(queue)
        (job,) = emissions_of(config)
        assert (job.status, job.outcome) == ("complete", "delivered") and len(WIRE) == 1
        inv.check()

    def test_claim_released_mid_send_is_not_sent_again(self, world, queue, inv):
        """W8 / K4: steady_queue releases a stopping worker's claims back to the queue
        (`Process.deregister` -> `release_all_claimed_executions`). If the run had already sent, a
        second worker claims the same task. The job's task body is its sole writer and core
        re-enqueues nothing (spec-tap-cares-v0.md, The run; "the next fire is a new run"), so the
        second execution must not make the request again (I3: one request per permit, here one
        request in all)."""
        config = _armed(world, _sent_then_parked("released"))
        schedule(config)
        tick(0)
        first = Worker("w1")
        first.run_in_thread(queue)
        wait_parked("released")
        first.shutdown()
        rearm_gate("released")
        second = Worker("w2")
        second.run_in_thread(queue)  # the second execution of the same task
        reran = parked_or_finished("released", second)  # decided before the first one goes on
        _finish(first, "released")
        second.join()
        (job,) = emissions_of(config)
        assert len(WIRE) == 1, f"the request was made {len(WIRE)} times for one run"
        assert [s["operation"] for s in fresh(job).sends] == ["upload"]
        assert not reran, "the second execution ran the emitter again"
        inv.check()

    def test_died_after_the_close_before_the_queue_recorded_it(self, world, queue, inv):
        """W9: the body closed the run `complete`, then the process died before steady_queue marked
        the task finished. The mop-up never reopens or re-closes it (I5), and nothing is cleaned up."""
        config = _armed(world)
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        job_row = worker.claim_next(queue)
        worker.perform(job_row, record=False)
        worker.crash()
        tick(1)
        first, second = emissions_of(config)
        assert (first.status, first.closed_by, first.cleanup_status) == ("complete", "run", "")
        assert second.status == "running" and _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        inv.check()

    def test_cleanup_worker_died_before_the_hook_is_recovered(self, world, queue, inv):
        """W2 on the clean-up task: its worker claimed it and died before `cleanup_started_at` was
        written. Nothing plugin-side ran, so the next sweep returns it to pending and dispatches it
        again (req-tap-cares-run-abort-cleanup-7); the hook then runs once (I8)."""
        job, worker = _crash_mid_send(world, queue, "cw")
        tick(1)
        assert fresh(job).cleanup_status == "enqueued"
        cleaner = Worker("cleaner")
        cleaner.claim_next(queue, "cleanup")
        cleaner.crash()
        _mop_up()
        assert fresh(job).cleanup_status == "enqueued"  # back to pending and straight out again
        Worker("cleaner2").run_next(queue, "cleanup")
        assert fresh(job).cleanup_status == "succeeded" and len(CLEANUPS) == 1
        _finish(worker, "cw")
        inv.check()

    def test_cleanup_interrupt_echoing_the_credential_still_reaches_the_worker(self, world, queue, inv):
        """A7 + A8 on the clean-up task: a hook stopped by a non-Exception that echoes the credential
        reaches its worker as itself, and the queue's failure row and the worker's error hold only
        the masked text (I11)."""
        from steady_queue.models import FailedExecution

        config = _armed(world, [*_sent_then_parked("ci"), {"abort_interrupt": True}])
        job, worker = _crash_mid_send(world, queue, "ci", config)
        tick(1)
        assert fresh(job).cleanup_status == "enqueued"
        cleaner = Worker("cleaner")
        cleanup_row = cleaner.run_next(queue, "cleanup")
        (error,) = cleaner.errors
        assert type(error) is KeyboardInterrupt
        assert "clean-up stopped while holding" in str(error) and kit.TOKEN not in str(error)
        failed = FailedExecution.objects.get(job=cleanup_row)
        assert failed.error.startswith("KeyboardInterrupt: clean-up stopped while holding")
        assert kit.TOKEN not in failed.error
        assert len(CLEANUPS) == 1
        _finish(worker, "ci")
        inv.check()

    # -- A: what the destination says ----------------------------------------

    @pytest.mark.parametrize(
        ("script", "status", "failure_kind", "outcome"),
        [
            pytest.param([{"send": "u", "answer": None}], "complete", "", "unknown", id="A5-no-answer"),
            pytest.param(
                [{"send": "u", "answer": None}, {"raise": "KeyboardInterrupt"}],
                "failed",
                "cancelled",
                "unknown",
                id="A7-cancelled",
            ),
            pytest.param([{"secret_in_error": True}], "failed", "error", "not_sent", id="A8-credential-in-error"),
            pytest.param(
                [{"secret_in_interrupt": "KeyboardInterrupt"}],
                "failed",
                "cancelled",
                "not_sent",
                id="A7-A8-credential-in-interrupt",
            ),
            pytest.param(
                [{"account": "acct-1"}, {"send": "u", "answer": "delivered"}],
                "complete",
                "",
                "delivered",
                id="account-confirmed",
            ),
        ],
    )
    def test_scheduled_run_endings(self, world, queue, inv, script, status, failure_kind, outcome):
        """A5, A7, A8: the run's own ending is recorded as its evidence says (I6), and an error that
        echoes the credential reaches no record, queue row, log line or traceback (I11, the
        regression for the credential the first scenario suite found in a log line)."""
        config = _armed(world, script)
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_next(queue)
        job = emissions_of(config)[0]
        assert (job.status, job.failure_kind, job.outcome, job.closed_by) == (status, failure_kind, outcome, "run")
        assert kit.TOKEN not in job.failure and kit.TOKEN not in str(job.report)  # I11, on the run row itself
        assert job.cleanup_status == ""
        tick(1)
        assert _fire_status(sched)[-1] == "TRIGGERED"  # the ending never wedges the schedule
        inv.check()

    @pytest.mark.parametrize("exc_class", [KeyboardInterrupt, SystemExit])
    def test_interrupt_echoing_the_credential_still_reaches_the_worker(self, world, queue, inv, exc_class):
        """A7 + A8: a non-Exception whose message echoes the credential reaches the worker as its own
        class, so an interrupt or a shutdown still stops it, and the queue's failure row, the worker's
        error, the run row and its report hold only the masked text (I11)."""
        from steady_queue.models import FailedExecution

        config = _armed(world, [{"secret_in_interrupt": exc_class.__name__}])
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_next(queue)
        (error,) = worker.errors
        assert type(error) is exc_class
        assert error.__cause__ is None and error.__context__ is None
        assert "stopped while holding" in str(error) and kit.TOKEN not in str(error)
        (failed,) = FailedExecution.objects.all()
        assert failed.error.startswith(f"{exc_class.__name__}: stopped while holding")
        assert kit.TOKEN not in failed.error
        job = emissions_of(config)[0]
        assert (job.status, job.failure_kind) == ("failed", "cancelled")
        assert kit.TOKEN not in job.failure and kit.TOKEN not in str(job.report)
        inv.check()

    def test_interrupt_masked_by_the_runs_redact_values_after_its_block_exits(self, world, queue, inv):
        """The boundary reads the run's redact values after the run's own block has exited and sealed
        the report. With the process masker emptied, the envelope's token is known only to those
        values, and it is still masked in the queue's failure row and the worker's error."""
        from steady_queue.models import FailedExecution

        import tap.secret_masker as masker

        config = _armed(world, [{"secret_in_interrupt": "KeyboardInterrupt"}])
        schedule(config)
        tick(0)
        masker._reset_for_testing()  # the harness restores the masker's registrations after the test
        worker = Worker("w1")
        worker.run_next(queue)
        assert masker.mask(kit.TOKEN) == kit.TOKEN  # the masker never learnt it during the run
        (error,) = worker.errors
        assert type(error) is KeyboardInterrupt
        assert "stopped while holding" in str(error) and kit.TOKEN not in str(error)
        (failed,) = FailedExecution.objects.all()
        assert kit.TOKEN not in failed.error
        job = emissions_of(config)[0]
        assert (job.status, job.failure_kind) == ("failed", "cancelled")
        assert kit.TOKEN not in job.failure and kit.TOKEN not in str(job.report)
        inv.check()

    # -- K: concurrency ----------------------------------------------------

    def test_manual_run_while_a_scheduled_run_is_queued_is_refused(self, world, queue, inv):
        """K5 (queued): the scheduled run holds the configuration's one slot from admission, so a
        manual press is refused, recorded, and names the run that holds it (I7, I9)."""
        config = _armed(world)
        schedule(config)
        tick(0)
        scheduled = emissions_of(config)[0]
        pressed = _press(world, config)
        assert (pressed.status, pressed.refusal_reason, pressed.blocked_by_job_id) == (
            "failed",
            "overlap_refused",
            scheduled.entity_id,
        )
        assert len(queue.emitter_tasks()) == 1
        Worker("w1").run_next(queue)
        inv.check()

    def test_fire_while_a_manual_run_is_live_is_skipped(self, world, queue, inv):
        """K5 (executing): the schedule's own count sees none of its runs live, but admission sees
        the manual one; the fire is skipped naming it, and the refused start is recorded."""
        config = _armed(world, _delivered_then_parked("manual"))
        sched = schedule(config)
        pressed = _press(world, config)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("manual")
        tick(0)
        fires = fires_of(sched)
        assert [f.status for f in fires] == ["SKIPPED"] and str(pressed.entity_id) in fires[0].summary
        _finish(worker, "manual")
        tick(1)
        assert _fire_status(sched) == ["SKIPPED", "TRIGGERED"]
        inv.check()

    def test_manual_run_racing_the_tick_opens_one_run(self, world, queue, inv):
        """K5 (racing): a press and a fire at the same instant serialize on the configuration's row
        lock in admission; exactly one run is admitted and the other is refused or skipped (I9)."""
        config = _armed(world)
        sched = schedule(config)
        assert race(lambda: tick(0), lambda: _press(world, config)) == []
        admitted = [j for j in emissions_of(config) if not j.refusal_reason]
        assert len(admitted) == 1
        assert len(queue.emitter_tasks()) == 1
        assert len(fires_of(sched)) == 1
        inv.check()

    # -- X: configuration and credential changes -----------------------------

    @pytest.mark.parametrize(
        ("short", "change"),
        [
            pytest.param("scripted", {"secret_ref": f"{kit.SCOPE}:other"}, id="secret_ref"),
            pytest.param("scripted", {"description": "reworded"}, id="description"),
            pytest.param("parallel", {"max_concurrent_runs": 3}, id="max_concurrent_runs"),
        ],
    )
    def test_any_edit_before_pickup_makes_the_run_stale(self, world, queue, inv, short, change):
        """X2: any change after arming re-arms, a description included (req-tap-cares-runconfig-
        emitter-arming-2): the queued run picks up the new revision and runs dry, `arm_stale` (I3)."""
        config = _armed(world, short=short)
        schedule(config)
        tick(0)
        world.edit(config, **change)
        Worker("w1").run_next(queue)
        (job,) = emissions_of(config)
        assert (job.status, job.dry_run, job.dry_run_reason) == ("complete", True, "arm_stale")
        assert WIRE == []
        inv.check()

    def test_edit_while_executing_keeps_the_pinned_revision(self, world, queue, inv):
        """X4: an edit that commits while the run executes lands as the next revision: this run keeps
        sending with what it pinned, and the next fire runs dry until re-armed."""
        config = _armed(world, [{"send": "first"}, {"wait": "edit"}, {"send": "second"}])
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("edit")
        world.edit(config, settings={"script": [{"send": "edited"}]})
        _finish(worker, "edit")
        first = emissions_of(config)[0]
        assert (first.status, first.outcome) == ("complete", "delivered")
        assert [w["operation"] for w in WIRE] == ["first", "second"]
        tick(1)
        Worker("w2").run_next(queue)
        second = emissions_of(config)[1]
        assert (second.dry_run_reason, [s["operation"] for s in second.sends]) == ("arm_stale", ["edited"])
        inv.check()

    def test_rotation_before_pickup_uses_the_new_credential(self, world, queue, inv):
        """X5: the envelope at the same secret_ref is replaced between fire and pickup. No revision
        changed, so the run is still armed and sends with the new credential."""
        config = _armed(world)
        schedule(config)
        tick(0)
        kit.load_envelopes(main="tok-rotated-before-pickup")
        Worker("w1").run_next(queue)
        (job,) = emissions_of(config)
        assert (job.status, job.dry_run) == ("complete", False)
        assert [w["token"] for w in WIRE] == ["tok-rotated-before-pickup"]
        inv.check()

    def test_schedule_disabled_with_a_run_queued(self, world, queue, inv):
        """X6: disabling a schedule stops its fires and cancels nothing; the queued run still runs."""
        from tap_cares.services import set_schedule_enabled

        config = _armed(world)
        sched = schedule(config)
        tick(0)
        set_schedule_enabled(fresh(sched), False)
        tick(1)
        Worker("w1").run_next(queue)
        assert _fire_status(sched) == ["TRIGGERED"]
        assert emissions_of(config)[0].status == "complete" and len(WIRE) == 1
        inv.check()

    def test_emitter_schedule_disabled_then_re_enabled_fires_again(self, world, queue, inv):
        """X6, undone: an operator pauses an emitter's schedule and resumes it. Resuming stamps
        `enabled_at` (req-tap-cares-scheduler-missed-count-4) and the next due slot fires."""
        from tap_cares.services import set_schedule_enabled

        config = _armed(world)
        sched = schedule(config)
        set_schedule_enabled(fresh(sched), False)
        tick(0)
        resume(sched, minutes=1)  # through set_schedule_enabled, the path the bug broke
        tick(1)
        assert _fire_status(sched) == ["TRIGGERED"]
        Worker("w1").run_next(queue)
        inv.check()

    @pytest.mark.parametrize("swallow", [False, True], ids=["raises", "emitter-swallows"])
    def test_another_account_in_the_series_is_misconfigured(self, world, queue, inv, swallow):
        """X7: the series' previous complete run confirmed acct-1; this run's credential reaches
        acct-2 at the same secret_ref. The run closes `failed` / `misconfigured` before any send,
        even when the emitter catches the error (req-tap-cares-runconfig-credential-5, -6; I10)."""
        config = _armed(world, [{"account": "acct-1"}, {"send": "u"}])
        schedule(config)
        tick(0)
        Worker("w1").run_next(queue)
        world.edit(config, settings={"script": [{"account": "acct-2", "swallow": swallow}, {"send": "u"}]})
        world.arm(config)
        tick(1)
        Worker("w2").run_next(queue)
        first, second = emissions_of(config)
        assert (first.status, first.account_identity) == ("complete", "acct-1")
        assert (second.status, second.failure_kind, second.account_identity) == ("failed", "misconfigured", "acct-2")
        assert len(WIRE) == 1
        inv.check()

    def test_disarm_after_the_abandon_refuses_the_cleanup(self, world, queue, inv):
        """X3 before a clean-up: disarming writes a new revision, and a clean-up never acts under a
        binding other than the one its run recorded (req-tap-cares-v0-emitter-23), so the operator's
        disarm refuses it. Pinned: the hook does not run, and nothing re-dispatches it."""
        job, worker = _crash_mid_send(world, queue, "da")
        tick(1)
        from tap_cares.models import RunConfiguration

        world.arm(RunConfiguration.objects.get(entity_id=job.run_configuration_id), on=False)
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == "refused" and job.cleanup_failure.startswith("binding_changed")
        assert CLEANUPS == []
        _finish(worker, "da")
        inv.check()


@pytest.fixture
def collector_world(isolate_collector_registry) -> Iterator[dict[str, Any]]:
    from tap_cares.models import Collector
    from tap_cares.registry import reconcile_collector_nodes, register_collector
    from tap_cares.run_record import configurations_of
    from tap_cares.tests.fakes import BoomCollector, HappyCollector, seed_test_configurations

    register_collector("happy", HappyCollector, scope="matrix_c", name="happy", description="fault matrix")
    register_collector("boom", BoomCollector, scope="matrix_c", name="boom", description="fault matrix")
    register_collector(
        "interrupted", _InterruptedCollector, scope="matrix_c", name="interrupted", description="fault matrix"
    )
    reconcile_collector_nodes()
    seed_test_configurations()
    rows = {
        c.collector_registry.split(":")[1]: c  # type: ignore[attr-defined]
        for c in Collector.objects.filter(collector_registry__startswith="matrix_c")
    }
    yield {k: configurations_of(v)[0] for k, v in rows.items()}


# ---------------------------------------------------------------------------
# Double faults: pairs that touch the same state
# ---------------------------------------------------------------------------


def _edit_settings(world: EmitterWorld, config: Any) -> None:
    world.edit(config, settings={"script": DELIVER})


def _disarm(world: EmitterWorld, config: Any) -> None:
    world.arm(config, on=False)


def _rotate(world: EmitterWorld, config: Any) -> None:
    kit.load_envelopes(main="tok-rotated-mid-send")


@pytest.mark.django_db(transaction=True)
class TestDoubleFaults:
    def test_two_ticks_race_a_slot_while_the_last_run_executes(self, world, queue, inv):
        """K1 + K3. Shared state: the schedule row's claim and the overlap count read after it. The
        winner of the claim must count the executing run and skip; the loser must not fire at all.
        A claim that re-checked only `id IN (...)` (the first suite's bug) fired twice here."""
        config = _armed(world, _delivered_then_parked("busy"))
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("busy")
        assert race(lambda: tick(1), lambda: tick(1)) == []
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED"]
        assert len(emissions_of(config)) == 1
        _finish(worker, "busy")
        tick(2)
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED", "TRIGGERED"]
        inv.check()

    def test_two_ticks_race_to_mop_up_one_dead_run(self, world, queue, inv):
        """K1 + W3. Shared state: the dead run's row lock in `abandon` and its clean-up outbox row.
        Both ticks run the mop-up before either claims the slot, so both try to abandon the same run
        and dispatch its clean-up: it is abandoned once, one clean-up task is enqueued, one fire is
        made, and the hook runs once (I1, I5, I8)."""
        job, worker = _crash_mid_send(world, queue, "dead")
        assert race(lambda: tick(1), lambda: tick(1)) == []
        job = fresh(job)
        assert (job.status, job.closed_by, job.cleanup_status) == ("abandoned", "mop_up", "enqueued")
        assert len(queue.cleanup_tasks()) == 1
        sched = schedules_of(_config_of(job))[0]
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        Worker("cleaner").run_next(queue, "cleanup")
        assert len(CLEANUPS) == 1
        _finish(worker, "dead")
        inv.check()

    def test_manual_run_while_a_deadline_abandoned_run_still_sends(self, world, queue, inv):
        """W5 + K5. Shared state: `live_emission_jobs`, which admission and the scheduler's overlap
        count both read. A run abandoned for its deadline while its thread still sends holds the slot
        for a manual press as well as for a fire (req-tap-cares-run-mopup-4; I9)."""
        config = _armed(world, [{"send": "first", "answer": None}, {"wait": "slow"}, {"send": "second"}])
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("slow")
        first = emissions_of(config)[0]
        expire_deadline(first)
        tick(1)
        assert fresh(first).failure_kind == "deadline_exceeded" and _fire_status(sched) == ["TRIGGERED", "SKIPPED"]
        pressed = _press(world, config)
        assert (pressed.refusal_reason, pressed.blocked_by_job_id) == ("overlap_refused", first.entity_id)
        _finish(worker, "slow")
        assert _press(world, config).status == "running" and not fresh(_last(config)).refusal_reason
        Worker("w2").run_next(queue)
        inv.check()

    def test_cleanup_runs_while_the_deadline_abandoned_thread_resumes(self, world, queue, inv):
        """W5 + the clean-up. Shared state: the job row, written by the resumed thread's late
        evidence and by the clean-up task. The hook runs once while the thread is alive (it must be
        safe for that, spec-tap-cares-run.md); the late answer then refines the outcome, the status
        stays `abandoned`, and the thread's next send is refused (I4, I5, I8)."""
        config = _armed(
            world,
            [
                {"send": "upload", "answer": None},
                {"wait": "late"},
                {"answer_previous": "delivered", "status": 200},
                {"send": "after"},
            ],
        )
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("late")
        job = emissions_of(config)[0]
        expire_deadline(job)
        tick(1)
        assert fresh(job).cleanup_status == "enqueued"
        Worker("cleaner").run_next(queue, "cleanup")
        assert fresh(job).cleanup_status == "succeeded" and len(CLEANUPS) == 1
        _finish(worker, "late")
        job = fresh(job)
        assert (job.status, job.outcome, job.cleanup_status) == ("abandoned", "delivered", "succeeded")
        assert [s["operation"] for s in job.sends] == ["upload"] and [w["operation"] for w in WIRE] == ["upload"]
        assert any("deadline" in str(e) or "abandoned" in str(e) for e in worker.errors)
        inv.check()

    @pytest.mark.parametrize(
        ("change", "cleanup_status", "hook_token"),
        [
            pytest.param(_edit_settings, "refused", None, id="X4-edited"),
            pytest.param(_disarm, "refused", None, id="X3-disarmed"),
            pytest.param(_rotate, "succeeded", "tok-rotated-mid-send", id="X5-rotated"),
        ],
    )
    def test_change_mid_send_then_crash_decides_the_cleanup(
        self, world, queue, inv, change, cleanup_status, hook_token
    ):
        """W3 + X3/X4/X5. Shared state: the revision and secret_ref the run pinned, which the clean-up
        compares with the present (req-tap-cares-v0-emitter-23). A change made while the run was
        still live decides the clean-up exactly as one made after the abandon: a new revision
        refuses it (`binding_changed`), a rotation at the same secret_ref is used (I8)."""
        config = _armed(world, _sent_then_parked("chg"))
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("chg")
        change(world, config)
        worker.crash()
        tick(1)
        job = emissions_of(config)[0]
        assert fresh(job).cleanup_status == "enqueued"
        Worker("cleaner").run_next(queue, "cleanup")
        job = fresh(job)
        assert job.cleanup_status == cleanup_status
        if hook_token is None:
            assert job.cleanup_failure.startswith("binding_changed") and CLEANUPS == []
        else:
            assert [c["token"] for c in CLEANUPS] == [hook_token]
        _finish(worker, "chg")
        inv.check()

    @pytest.mark.parametrize(
        ("script", "evidence", "failure", "cleanup_status"),
        [
            pytest.param(
                DELIVER,
                ["claim", "crash", "lose"],
                "has no steady_queue job row",
                "",
                id="W2+W4-claimed-died-row-pruned",
            ),
            pytest.param(
                _sent_then_parked("ev"),
                ["thread", "crash", "lose"],
                "steady_queue has no job record",
                "enqueued",
                id="W3+W4-sent-died-row-pruned",
            ),
            pytest.param(
                _sent_then_parked("ev"),
                ["thread", "crash", "prune"],
                "recorded this task failed",
                "enqueued",
                id="W3+prune-sent-died-maintenance-pruned",
            ),
        ],
    )
    def test_dead_task_evidence_closes_the_run_once(self, world, queue, inv, script, evidence, failure, cleanup_status):
        """W2/W3 + W4 (or steady_queue's own prune). Shared state: the reaper's evidence for one
        task. A dead worker's task row may also be pruned (or failed by maintenance) before the next
        tick; whichever evidence the mop-up reads, the run is abandoned once, naming it, a clean-up
        is pending only if a send was recorded, and the next fire is admitted (I5, I8)."""
        config = _armed(world, script)
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        task_row = queue.emitter_tasks()[0]
        for step in evidence:
            if step == "claim":
                worker.claim(task_row)
            elif step == "thread":
                worker.run_in_thread(queue)
                wait_parked("ev")
            elif step == "crash":
                worker.crash()
            elif step == "lose":
                queue.lose(task_row)
            elif step == "prune":
                worker.prune()
        tick(1)
        first, second = emissions_of(config)
        assert (first.status, first.closed_by, first.cleanup_status) == ("abandoned", "mop_up", cleanup_status)
        assert failure in first.failure
        assert second.status == "running" and _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        release("ev")
        worker.join()
        inv.check()

    def test_disabled_schedule_still_has_its_dead_run_closed(self, world, queue, inv):
        """W2 + X6. Shared state: the mop-up, which runs at every tick for every run, not per
        enabled schedule. A run left by a dead worker under a schedule that was then disabled is
        still closed, so the configuration's slot is free (a manual press is admitted) rather than
        wedged until someone re-enables the schedule."""
        from tap_cares.services import set_schedule_enabled

        config = _armed(world)
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.claim_next(queue)
        worker.crash()
        set_schedule_enabled(fresh(sched), False)
        tick(1)
        assert emissions_of(config)[0].status == "abandoned" and _fire_status(sched) == ["TRIGGERED"]
        pressed = _press(world, config)
        assert (pressed.status, pressed.refusal_reason) == ("running", "")
        Worker("w2").run_next(queue)
        inv.check()

    def test_dead_run_frees_its_cap_slot_at_the_next_tick(self, world, queue, inv):
        """W2 + K8. Shared state: the live count against `max_concurrent_runs`. With the cap full,
        a dead run is closed by the tick's mop-up before admission counts, so that tick's fire is
        admitted instead of skipped (I9 at cap 2)."""
        config = _armed(world, short="parallel", max_concurrent_runs=2)
        sched = schedule(config, max_active_runs=5)
        tick(0)
        tick(1)
        worker = Worker("w1")
        worker.claim_next(queue)
        worker.crash()
        tick(2)
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED", "TRIGGERED"]
        assert [j.status for j in emissions_of(config)] == ["abandoned", "running", "running"]
        tick(3)
        assert _fire_status(sched)[-1] == "SKIPPED"
        inv.check()

    def test_retried_manual_press_after_a_dead_worker_returns_the_first_run(self, world, queue, inv):
        """W2 + K6 (T2). Shared state: the job row an idempotency key names. An operator who presses
        again with the same key after the worker died gets the first, now abandoned, run back: a
        repeated request returns the run the first opened, and a retry is a new key (a new run,
        req-tap-cares-run-mopup-7)."""
        config = _armed(world)
        first = _press(world, config, key="click-1")
        worker = Worker("w1")
        worker.claim_next(queue)
        worker.crash()
        _mop_up()
        again = _press(world, config, key="click-1")
        assert again.entity_id == first.entity_id and fresh(again).status == "abandoned"
        retry = _press(world, config, key="click-2")
        assert retry.entity_id != first.entity_id and retry.status == "running"
        Worker("w2").run_next(queue)
        assert fresh(retry).status == "complete" and len(WIRE) == 1
        inv.check()

    def test_new_secret_ref_starts_a_new_account_series(self, world, queue, inv):
        """X7 + X2 (secret_ref). Shared state: the series key, (configuration, secret_ref). Pointing
        the configuration at another envelope is another account by design: the next run confirms
        a different account and completes, where the same change at the same secret_ref is
        misconfigured (TestSingleFaults X7; I10)."""
        config = _armed(world, [{"account": "acct-1"}, {"send": "u"}])
        schedule(config)
        tick(0)
        Worker("w1").run_next(queue)
        world.edit(config, secret_ref=f"{kit.SCOPE}:other", settings={"script": [{"account": "acct-2"}, {"send": "u"}]})
        world.arm(config)
        tick(1)
        Worker("w2").run_next(queue)
        first, second = emissions_of(config)
        assert (first.status, first.account_identity, second.status, second.account_identity) == (
            "complete",
            "acct-1",
            "complete",
            "acct-2",
        )
        assert [w["token"] for w in WIRE] == [kit.TOKEN, kit.OTHER_TOKEN]
        inv.check()

    @pytest.mark.parametrize(
        "tick_between",
        [
            pytest.param(True, id="mop-up-first"),
            pytest.param(False, id="no-tick-between"),
        ],
    )
    def test_released_claim_rerun_after_the_deadline_sends_nothing(self, world, queue, inv, tick_between):
        """W8 + W5. Shared state: the job's `deadline_at` and the second execution's start. A worker
        restart releases a run that has already passed its deadline. If a tick's mop-up gets there
        first the run is abandoned and the second execution exits; if the second execution gets
        there first it must still send nothing: the run's deadline was persisted at its first start
        and is not the second's to extend (I3, I4)."""
        config = _armed(world, _sent_then_parked("rel"))
        schedule(config)
        tick(0)
        first = Worker("w1")
        first.run_in_thread(queue)
        wait_parked("rel")
        job = emissions_of(config)[0]
        expire_deadline(job)
        first.shutdown()
        if tick_between:
            tick(1)
            assert fresh(job).failure_kind == "deadline_exceeded"
        rearm_gate("rel")
        second = Worker("w2")
        second.run_in_thread(queue)
        reran = parked_or_finished("rel", second)
        _finish(first, "rel")
        second.join()
        assert len(WIRE) == 1, f"the request was made {len(WIRE)} times for one run"
        assert not reran
        inv.check()


def _last(config: Any) -> Any:
    return emissions_of(config)[-1]


def _config_of(job: Any) -> Any:
    from tap_cares.models import RunConfiguration

    return RunConfiguration.objects.get(entity_id=job.run_configuration_id)


# ---------------------------------------------------------------------------
# Triple faults: the most plausible field combinations
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestTripleFaults:
    def test_crash_mid_send_past_the_deadline_then_rotation_before_cleanup(self, world, queue, inv):
        """W3 + W5 + X5. A destination hangs mid-request; the run passes its deadline; the operator
        restarts the hung worker (its heartbeat goes stale) and, suspecting the credential, rotates
        it at the same secret_ref. The deadline is the reason recorded (it is checked first); the
        slot is free because the task is no longer executing; the clean-up runs once, with the new
        credential (I5, I8, I9, I11)."""
        config = _armed(world, _sent_then_parked("hang"))
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("hang")
        job = emissions_of(config)[0]
        expire_deadline(job)
        worker.crash()
        kit.load_envelopes(main="tok-rotated-after-hang")
        tick(1)
        job = fresh(job)
        assert (job.status, job.failure_kind, job.cleanup_status) == ("abandoned", "deadline_exceeded", "enqueued")
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        Worker("cleaner").run_next(queue, "cleanup")
        assert [c["token"] for c in CLEANUPS] == ["tok-rotated-after-hang"]
        _finish(worker, "hang")  # the next run's script parks at the same gate: open it first
        Worker("w2").run_next(queue)
        assert [w["token"] for w in WIRE] == [kit.TOKEN, "tok-rotated-after-hang"]
        inv.check()

    def test_two_ticks_while_the_last_run_lost_its_task_row(self, world, queue, inv):
        """K1 + K2 + W4. Two scheduler replicas tick while the last fire's run is still queued and
        its task row has been pruned. Both mop-ups see the reservation has no task; one abandons it;
        exactly one fire is made for the slot and it is admitted, with one task queued (I1, I5, I9)."""
        config = _armed(world)
        sched = schedule(config)
        tick(0)
        queue.lose(queue.emitter_tasks()[0])
        assert race(lambda: tick(1), lambda: tick(1)) == []
        first, second = emissions_of(config)
        assert first.status == "abandoned" and second.status == "running"
        assert _fire_status(sched) == ["TRIGGERED", "TRIGGERED"]
        assert len(queue.emitter_tasks()) == 1
        Worker("w1").run_next(queue)
        inv.check()

    def test_manual_run_and_fire_both_wait_for_a_deadline_held_slot(self, world, queue, inv):
        """W5 + K5 + K3. A run is abandoned for its deadline while its thread still sends; an
        operator presses Run at the moment the schedule fires. Both read the deadline-held slot under
        the configuration's lock: the press is refused and the fire skipped, each naming the held
        run; once the thread ends, the next fire is admitted (I9)."""
        config = _armed(world, [{"send": "first", "answer": None}, {"wait": "held"}])
        sched = schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("held")
        held = emissions_of(config)[0]
        expire_deadline(held)
        tick(1)
        assert race(lambda: tick(2), lambda: _press(world, config)) == []
        others = emissions_of(config)[1:]
        assert others and all(j.blocked_by_job_id == held.entity_id for j in others)
        assert _fire_status(sched) == ["TRIGGERED", "SKIPPED", "SKIPPED"]
        _finish(worker, "held")
        tick(3)
        assert _fire_status(sched)[-1] == "TRIGGERED"
        inv.check()

    def test_edit_mid_send_crash_then_rearm(self, world, queue, inv):
        """X4 + W3 + X2. The operator edits a live run's configuration, the run's worker dies, and
        the operator re-arms the edited configuration. The clean-up is refused (the binding changed
        under it), and the next fire sends the new settings, armed, in the same series (I8, I10)."""
        config = _armed(world, [{"account": "acct-1"}, *_sent_then_parked("ed")])
        schedule(config)
        tick(0)
        worker = Worker("w1")
        worker.run_in_thread(queue)
        wait_parked("ed")
        world.edit(config, settings={"script": [{"account": "acct-1"}, {"send": "new-upload"}]})
        worker.crash()
        world.arm(config)
        tick(1)
        Worker("cleaner").run_next(queue, "cleanup")
        Worker("w2").run_next(queue)
        first, second = emissions_of(config)
        assert (first.status, first.cleanup_status) == ("abandoned", "refused") and CLEANUPS == []
        assert (second.status, second.dry_run, second.outcome) == ("complete", False, "delivered")
        assert [w["operation"] for w in WIRE] == ["upload", "new-upload"]
        _finish(worker, "ed")
        inv.check()

    def test_two_ticks_dead_run_and_a_lost_cleanup_dispatch(self, world, queue, inv):
        """K1 + W3 + W4 (on the clean-up). Two ticks race over a dead run that had sent; the one
        clean-up task they dispatch is then lost. The next tick recovers it, and the hook still runs
        exactly once (I8)."""
        job, worker = _crash_mid_send(world, queue, "lost")
        assert race(lambda: tick(1), lambda: tick(1)) == []
        (cleanup_task,) = queue.cleanup_tasks()
        queue.lose(cleanup_task)
        tick(2)
        assert fresh(job).cleanup_status == "enqueued" and len(queue.cleanup_tasks()) == 1
        Worker("cleaner").run_next(queue, "cleanup")
        assert fresh(job).cleanup_status == "succeeded" and len(CLEANUPS) == 1
        _finish(worker, "lost")
        inv.check()
