"""Tests for the tap_cares scheduler service.

Covers req-tap-cares-scheduler-* (spec-tap-cares-scheduler.md). The scheduler
is the trigger system; collector execution is covered separately by
test_task_execution.py.

These tests use Django's ImmediateBackend (configured in tap/settings.py), so
when the scheduler invokes `run_collection(...)` the CollectionJob has its
terminal state by the time `evaluate_tick(...)` returns.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

import pytest

from tap_cares.models import (
    CollectionJob,
    Collector,
    RunConfiguration,
    Schedule,
    ScheduleFire,
    ScheduleFireStatus,
)
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.runs import RunStatus
from tap_cares.services.scheduler import (
    SchedulerError,
    _missed_count,
    create_schedule,
    evaluate_tick,
    set_schedule_enabled,
)
from tap_cares.tests.fakes import BoomCollector, HappyCollector, seed_test_configurations
from tap_grid.models import Batch, Edge


def _only_configuration(collector: Collector) -> RunConfiguration:
    """The one configuration a test collector's seed gave it; a schedule targets it."""
    from tap_cares.run_record import configurations_of

    [config] = configurations_of(collector)
    return config


@pytest.fixture
def collector(isolate_collector_registry) -> Collector:
    register_collector(
        key="happy",
        cls=HappyCollector,
        scope="tap_cares.tests.fakes",
        name="Test Happy Collector",
        description="Test fixture for scheduler tests.",
    )
    reconcile_collector_nodes()  # materialize the on-grid node (register is read-only)
    seed_test_configurations()
    return Collector.objects.get(collector_registry="tap_cares.tests.fakes:happy")


@pytest.fixture
def boom_collector(isolate_collector_registry) -> Collector:
    register_collector(
        key="boom",
        cls=BoomCollector,
        scope="tap_cares.tests.fakes",
        name="Test Boom Collector",
        description="Test fixture: always-raising collector.",
    )
    reconcile_collector_nodes()  # materialize the on-grid node (register is read-only)
    seed_test_configurations()
    return Collector.objects.get(collector_registry="tap_cares.tests.fakes:boom")


def _pin_enabled_at_before(schedule: Schedule, slot: datetime) -> Schedule:
    """Force schedule.enabled_at to one minute before `slot`.

    Tests use future slots to make scheduler behavior deterministic regardless
    of wall-clock time. Since `create_schedule` sets `enabled_at` to the actual
    wall-clock now(), the missed-count walk from there to a far-future slot
    would explode. Pinning enabled_at near the slot keeps the walk bounded and
    the test focused on what it actually exercises.
    """
    Schedule.objects.filter(pk=schedule.pk).update(enabled_at=slot - timedelta(minutes=1))
    schedule.refresh_from_db()
    return schedule


# ---------------------------------------------------------------------------
# Cron / missed-count helpers
# ---------------------------------------------------------------------------


def test_missed_count_null_lower_bound_returns_zero():
    """req-tap-cares-scheduler-missed-count: brand-new schedule has no missed slots."""
    result = _missed_count("* * * * *", None, datetime(2026, 5, 14, 12, 5, tzinfo=UTC))
    assert result == 0


def test_missed_count_every_minute_walk():
    """req-tap-cares-scheduler-missed-count: 12:00 -> 12:05 every-minute = 4 missed."""
    result = _missed_count(
        "* * * * *",
        datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
        datetime(2026, 5, 14, 12, 5, tzinfo=UTC),
    )
    assert result == 4


def test_missed_count_lower_bound_past_current_returns_zero():
    """If lower_bound >= current_slot (re-enabled in the future, etc.), no missed."""
    result = _missed_count(
        "* * * * *",
        datetime(2026, 5, 14, 13, 0, tzinfo=UTC),
        datetime(2026, 5, 14, 12, 5, tzinfo=UTC),
    )
    assert result == 0


def test_missed_count_hourly():
    """Hourly cron, 12:00 -> 16:00 = 3 missed (13, 14, 15)."""
    result = _missed_count(
        "0 * * * *",
        datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
        datetime(2026, 5, 14, 16, 0, tzinfo=UTC),
    )
    assert result == 3


# ---------------------------------------------------------------------------
# Schedule create + cron validation
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestCreateSchedule:
    def test_create_schedule_sets_enabled_at_when_enabled(self, collector):
        """req-tap-cares-scheduler-model-8: enabled=True sets enabled_at."""
        schedule = create_schedule(
            name="daily",
            cron_expression="0 6 * * *",
            run_configuration=_only_configuration(collector),
        )
        assert schedule.enabled is True
        assert schedule.enabled_at is not None

    def test_create_schedule_creates_scheduled_target_edge(self, collector):
        """req-tap-cares-scheduler-edges-1, req-tap-cares-runconfig-selection-1: the edge targets the configuration."""
        config = _only_configuration(collector)
        schedule = create_schedule(name="daily", cron_expression="0 6 * * *", run_configuration=config)
        edges = Edge.objects.filter(from_entity_id=schedule.entity_id, edge_type="SCHEDULED_TARGET")
        assert list(edges.values_list("to_entity_id", flat=True)) == [config.entity_id]  # type: ignore[misc]

    def test_a_schedule_cannot_target_a_collector(self, collector):
        """req-tap-cares-runconfig-selection-1: a SCHEDULED_TARGET straight to a Collector is refused."""
        from tap_grid.services import create_edge

        schedule = create_schedule(
            name="daily", cron_expression="0 6 * * *", run_configuration=_only_configuration(collector)
        )
        with pytest.raises(Exception, match="SCHEDULED_TARGET|target|collector"):
            create_edge(from_entity=schedule.entity, to_entity=collector.entity, edge_type="SCHEDULED_TARGET")

    def test_create_schedule_disabled_leaves_enabled_at_null(self, collector):
        schedule = create_schedule(
            name="parked",
            cron_expression="0 6 * * *",
            run_configuration=_only_configuration(collector),
            enabled=False,
        )
        assert schedule.enabled is False
        assert schedule.enabled_at is None

    def test_create_schedule_rejects_invalid_cron(self, collector):
        """req-tap-cares-scheduler-model-7: invalid cron rejected at write.

        Uses a five-field expression with an out-of-range value so the
        croniter substance check fires (the explicit field-count guard
        would short-circuit before croniter on a non-five-field input).
        """
        with pytest.raises(SchedulerError, match="Invalid cron expression"):
            create_schedule(
                name="bad",
                cron_expression="60 * * * *",  # minute=60 is out of range
                run_configuration=_only_configuration(collector),
            )

    def test_create_schedule_rejects_six_field_cron(self, collector):
        """req-tap-cares-scheduler-cron-1: only five-field cron is accepted.

        croniter.is_valid accepts six-field (seconds) and seven-field (year)
        variants depending on version; the explicit length check in
        Schedule.validate keeps v0 pinned to the spec'd field count.
        """
        with pytest.raises(SchedulerError, match="five-field cron"):
            create_schedule(
                name="six-field",
                cron_expression="0 0 0 * * *",  # six fields (with seconds)
                run_configuration=_only_configuration(collector),
            )

    def test_create_schedule_rejects_seven_field_cron(self, collector):
        """Same as the six-field guard, for the year-extension variant."""
        with pytest.raises(SchedulerError, match="five-field cron"):
            create_schedule(
                name="seven-field",
                cron_expression="0 0 0 * * * 2026",  # seven fields (with year)
                run_configuration=_only_configuration(collector),
            )

    def test_create_schedule_payload_omits_cursor_fields(self, collector):
        """req-tap-cares-scheduler-model: enabled_at and last_schedule_fired
        are scheduler-owned and must not be in FIELD_CRUD_SCHEMA.

        Public create_node with these fields in the payload should be
        rejected by the CRUD schema, not silently accepted.
        """
        from tap_grid.caller_context import CallerContext
        from tap_grid.services import create_node

        result = create_node(
            "schedule",
            {
                "name": "cursor-injected",
                "cron_expression": "0 0 * * *",
                "enabled_at": "2026-05-14T00:00:00Z",
                "last_schedule_fired": "2026-05-14T00:00:00Z",
            },
            caller_context=CallerContext(),
        )
        assert result.success is False
        assert any(
            "enabled_at" in (e.message or "") or "enabled_at" == (e.field or "") for e in result.errors
        ), f"expected enabled_at rejection, got {result.errors}"


@pytest.mark.django_db
class TestScheduleSaveStampsEnabledAt:
    """req-tap-cares-scheduler-model-8 safety net.

    Covers Schedule.save() auto-stamping `enabled_at` when a schedule is
    written via a path that doesn't manage the field explicitly (GRIFT
    import, direct ORM, etc.).
    """

    def test_grift_style_create_stamps_enabled_at(self, collector):
        """GRIFT seeds enabled=True without enabled_at; save fills it in."""
        schedule = create_schedule(
            name="grift-style",
            cron_expression="0 0 * * *",
            run_configuration=_only_configuration(collector),
        )
        # Simulate the GRIFT path: force enabled_at back to None and re-save
        # so the model-level safety net is the only thing stamping it.
        Schedule.objects.filter(pk=schedule.pk).update(enabled_at=None)
        schedule.refresh_from_db()
        assert schedule.enabled_at is None
        schedule.save()
        schedule.refresh_from_db()
        assert schedule.enabled_at is not None

    def test_disabled_save_does_not_stamp(self, collector):
        """Disabled schedule with enabled_at=None stays None across saves."""
        schedule = create_schedule(
            name="disabled grift-style",
            cron_expression="0 0 * * *",
            run_configuration=_only_configuration(collector),
            enabled=False,
        )
        assert schedule.enabled_at is None
        schedule.save()
        schedule.refresh_from_db()
        assert schedule.enabled_at is None

    def test_existing_enabled_at_preserved(self, collector):
        """If enabled_at is already set, save does not overwrite it."""
        schedule = create_schedule(
            name="preserve",
            cron_expression="0 0 * * *",
            run_configuration=_only_configuration(collector),
        )
        original = schedule.enabled_at
        assert original is not None
        schedule.save()
        schedule.refresh_from_db()
        assert schedule.enabled_at == original


@pytest.mark.django_db
class TestSetScheduleEnabled:
    def test_disable_then_enable_updates_enabled_at(self, collector):
        """req-tap-cares-scheduler-model-8: false->true transition refreshes enabled_at."""
        schedule = create_schedule(
            name="toggle",
            cron_expression="0 6 * * *",
            run_configuration=_only_configuration(collector),
        )
        first_enabled_at = schedule.enabled_at

        # Disable; enabled_at stays as-is.
        schedule = set_schedule_enabled(schedule, False)
        assert schedule.enabled is False
        assert schedule.enabled_at == first_enabled_at

        # Re-enable; enabled_at updates to the new transition time.
        schedule = set_schedule_enabled(schedule, True)
        assert schedule.enabled is True
        assert schedule.enabled_at > first_enabled_at


# ---------------------------------------------------------------------------
# evaluate_tick — triggered path
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestEvaluateTickTriggered:
    def test_matching_slot_creates_triggered_fire(self, collector):
        """req-tap-cares-scheduler-edges + req-tap-cares-scheduler-fire-model.

        Matching slot: TRIGGERED fire + TRIGGERED_JOB edge + a SUCCESSFUL job.
        """
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(
            name="every minute",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
        )
        _pin_enabled_at_before(schedule, slot)
        fires = evaluate_tick(now=slot)
        assert len(fires) == 1
        fire = fires[0]
        fire.refresh_from_db()
        assert fire.status == ScheduleFireStatus.TRIGGERED.value
        assert "Triggered run" in fire.summary
        # TRIGGERED_JOB edge created.
        triggered_edges = Edge.objects.filter(
            from_entity_id=fire.entity_id,
            edge_type="TRIGGERED_JOB",
        )
        assert triggered_edges.count() == 1
        # Job ran and is SUCCESSFUL under ImmediateBackend.
        job = CollectionJob.objects.get(entity_id=triggered_edges.first().to_entity_id)
        assert job.status == RunStatus.COMPLETE

    def test_a_fire_at_the_overlap_limit_is_skipped_naming_the_blocking_run(self, collector):
        """req-tap-cares-runconfig-concurrency-7: refused, recorded, never queued.

        HappyCollector forbids overlap within its configuration, so a fire while a run of it is
        live opens no run: the fire is SKIPPED naming the blocking job, and a closed refused job
        records the attempt.
        """
        from tap_cares.run_record import configurations_of
        from tap_grid.services import _create_node_internal

        [cfg] = configurations_of(collector)
        live = _create_node_internal(
            "collection_job", {"name": "in flight", "status": "running", "run_configuration_id": str(cfg.entity_id)}
        )
        assert live.success, live.errors
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)
        [fire] = evaluate_tick(now=slot)
        fire.refresh_from_db()
        assert fire.status == ScheduleFireStatus.SKIPPED
        assert str(live.entity_id) in fire.summary and "overlap_refused" in fire.summary
        assert CollectionJob.objects.filter(refusal_reason="overlap_refused").count() == 1

    def test_a_removed_configuration_fails_every_due_slot_naming_it(self, collector):
        """req-tap-cares-runconfig-mode-switch-3: never retargeted, never silent."""
        from tap_grid.seed_scope import plugin_seed_scope
        from tap_grid.service_types import WriteOperation
        from tap_grid.services import write_batch

        config = _only_configuration(collector)
        schedule = create_schedule(name="orphaned", cron_expression="* * * * *", run_configuration=config)
        _pin_enabled_at_before(schedule, datetime(2099, 1, 1, 12, 0, tzinfo=UTC))
        with plugin_seed_scope(collector.collector_registry.split(":", 1)[0]):  # its plugin's seed removes it
            removed = write_batch([WriteOperation(verb="delete_node", target=config.entity_id)])
        assert removed.success, removed
        for minute in (0, 1):
            [fire] = evaluate_tick(now=datetime(2099, 1, 1, 12, minute, tzinfo=UTC))
            fire.refresh_from_db()
            assert fire.status == ScheduleFireStatus.FAILED
            assert str(config.entity_id) in fire.summary and "never retargeted" in fire.summary
        assert not CollectionJob.objects.filter(run_configuration_id=config.entity_id).exists()

    def test_non_matching_slot_creates_no_fire(self, collector):
        """req-tap-cares-scheduler-fire-model-8: non-matching ticks produce no rows.

        No need to pin enabled_at here: a non-matching slot never gets past
        the cron-match check, so the missed-count walk never runs.
        """
        create_schedule(
            name="6am daily",
            cron_expression="0 6 * * *",
            run_configuration=_only_configuration(collector),
        )
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)  # 12:00, cron wants 06:00
        fires = evaluate_tick(now=slot)
        assert fires == []
        assert ScheduleFire.objects.count() == 0

    def test_dedupe_same_slot_no_second_fire(self, collector):
        """req-tap-cares-scheduler-dedupe: same slot twice = one fire."""
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(
            name="every minute",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
        )
        _pin_enabled_at_before(schedule, slot)
        first = evaluate_tick(now=slot)
        second = evaluate_tick(now=slot)
        assert len(first) == 1
        assert second == []
        assert ScheduleFire.objects.count() == 1

    def test_disabled_schedule_ignored(self, collector):
        """Disabled schedules are skipped before claim."""
        create_schedule(
            name="disabled",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
            enabled=False,
        )
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        fires = evaluate_tick(now=slot)
        assert fires == []


# ---------------------------------------------------------------------------
# evaluate_tick — skipped path (max_active_runs)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestEvaluateTickSkipped:
    def test_max_active_runs_skips_fire(self, collector):
        """req-tap-cares-scheduler-concurrency-3: at-limit creates SKIPPED fire.

        ImmediateBackend completes jobs synchronously, so a normal first tick
        leaves no active run. We force the "at limit" condition by mocking the
        active-run count.
        """
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(
            name="cap=1",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
            max_active_runs=1,
        )
        _pin_enabled_at_before(schedule, slot)
        with patch("tap_cares.services.scheduler._active_run_count", return_value=1):
            fires = evaluate_tick(now=slot)
        assert len(fires) == 1
        fire = fires[0]
        fire.refresh_from_db()
        assert fire.status == ScheduleFireStatus.SKIPPED.value
        assert "max_active_runs" in fire.summary
        # No TRIGGERED_JOB edge for skipped fires.
        assert Edge.objects.filter(from_entity_id=fire.entity_id, edge_type="TRIGGERED_JOB").count() == 0


# ---------------------------------------------------------------------------
# evaluate_tick — failed path (run_collection raises)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestEvaluateTickFailed:
    def test_run_collection_raises_creates_failed_fire(self, collector):
        """req-tap-cares-scheduler-fire-model-9: run_collection raise -> FAILED fire."""
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(
            name="will fail",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
        )
        _pin_enabled_at_before(schedule, slot)
        with patch(
            "tap_cares.services.run_collection",
            side_effect=RuntimeError("simulated dispatch failure"),
        ):
            fires = evaluate_tick(now=slot)
        assert len(fires) == 1
        fire = fires[0]
        fire.refresh_from_db()
        assert fire.status == ScheduleFireStatus.FAILED.value
        assert "Scheduler error" in fire.summary
        assert "simulated dispatch failure" in fire.summary
        # No TRIGGERED_JOB edge for failed fires.
        assert Edge.objects.filter(from_entity_id=fire.entity_id, edge_type="TRIGGERED_JOB").count() == 0


# ---------------------------------------------------------------------------
# evaluate_tick — missed_count flowing through to the fire row
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestEvaluateTickMissedCount:
    def test_first_fire_missed_count_zero(self, collector):
        """Brand-new schedule's first fire has missed_count=0."""
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(
            name="fresh",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
        )
        _pin_enabled_at_before(schedule, slot)
        fires = evaluate_tick(now=slot)
        assert len(fires) == 1
        fires[0].refresh_from_db()
        assert fires[0].missed_count == 0

    def test_gap_between_ticks_records_missed_count(self, collector):
        """req-tap-cares-scheduler-missed-count: gap shows up as missed_count."""
        schedule = create_schedule(
            name="every minute",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
        )
        # Pin enabled_at just before the first slot so it doesn't gate the lower bound.
        slot_a = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        slot_b = datetime(2099, 1, 1, 12, 5, tzinfo=UTC)
        Schedule.objects.filter(pk=schedule.pk).update(enabled_at=slot_a - timedelta(minutes=1))
        evaluate_tick(now=slot_a)
        fires = evaluate_tick(now=slot_b)
        assert len(fires) == 1
        fires[0].refresh_from_db()
        # 4 missed slots: 12:01, 12:02, 12:03, 12:04.
        assert fires[0].missed_count == 4


# ---------------------------------------------------------------------------
# Misconfiguration: SCHEDULED_TARGET edge missing
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSchedulerErrors:
    def test_schedule_with_no_target_edge_fails_dispatch(self, collector):
        """A schedule without a SCHEDULED_TARGET edge produces a FAILED fire.

        Manually remove the edge after create_schedule so we exercise the
        runtime path that catches the misconfiguration.
        """
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(
            name="orphan",
            cron_expression="* * * * *",
            run_configuration=_only_configuration(collector),
        )
        _pin_enabled_at_before(schedule, slot)
        Edge.objects.filter(from_entity_id=schedule.entity_id, edge_type="SCHEDULED_TARGET").delete()
        fires = evaluate_tick(now=slot)
        assert len(fires) == 1
        fires[0].refresh_from_db()
        assert fires[0].status == ScheduleFireStatus.FAILED.value
        assert "SCHEDULED_TARGET" in fires[0].summary


# ---------------------------------------------------------------------------
# One fire, one batch
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestFireBatchScope:
    """req-tap-cares-scheduler-trigger-provenance-5/-6/-7/-8: a fire is ONE unit of work.

    Before this, each of the fire's writes (the ScheduleFire node, the HAS_FIRED
    edge, the terminal status patch) arrived with no batch and the service layer
    minted one per write — three batches per fire, none of them ever closed. On
    a ten-minute schedule that is ~157,000 permanently-open rows a year.
    """

    def _batches_for(self, fire: ScheduleFire) -> list[Batch]:
        """Every batch that recorded an event touching this fire or its edges."""
        from tap_grid.models import BatchEvent

        entity_ids = [fire.entity_id]
        entity_ids += list(Edge.objects.filter(to_entity_id=fire.entity_id).values_list("entity_id", flat=True))
        entity_ids += list(Edge.objects.filter(from_entity_id=fire.entity_id).values_list("entity_id", flat=True))
        batch_pks = set(BatchEvent.objects.filter(entity_id__in=entity_ids).values_list("batch_id", flat=True))
        # django-stubs types BaseModelQuerySet's iterator as BaseModel, not the concrete model.
        return list(Batch.objects.filter(pk__in=batch_pks))  # type: ignore[arg-type]

    def test_triggered_fire_rides_exactly_one_batch(self, collector):
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        fires = evaluate_tick(now=slot)
        assert len(fires) == 1

        batches = self._batches_for(fires[0])
        assert len(batches) == 1, [b.name for b in batches]

    def test_fire_batch_is_closed_when_the_fire_finishes(self, collector):
        """An open batch means "in flight"; a finished fire is not."""
        from tap_grid.models import BatchStatus

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        fires = evaluate_tick(now=slot)
        batch = self._batches_for(fires[0])[0]

        assert batch.status == BatchStatus.CLOSED
        assert batch.closed_at is not None

    def test_fire_batch_is_named_and_attributed(self, collector):
        """The scheduler is a named producer, so it names itself."""
        from tap_cares.services.scheduler import FIRE_BATCH_SOURCE

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        fires = evaluate_tick(now=slot)
        batch = self._batches_for(fires[0])[0]

        assert batch.source == FIRE_BATCH_SOURCE
        assert "every minute" in batch.name
        assert batch.entity.name == batch.name

    def test_skipped_fire_also_gets_one_closed_batch(self, collector):
        """The SKIPPED path (no dispatch) must seal its batch too."""
        from tap_grid.models import BatchStatus

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="cap=1", cron_expression="* * * * *", run_configuration=_only_configuration(collector), max_active_runs=1)
        _pin_enabled_at_before(schedule, slot)

        with patch("tap_cares.services.scheduler._active_run_count", return_value=1):
            fires = evaluate_tick(now=slot)

        assert len(fires) == 1
        fires[0].refresh_from_db()
        assert fires[0].status == ScheduleFireStatus.SKIPPED.value
        batches = self._batches_for(fires[0])
        assert len(batches) == 1
        assert batches[0].status == BatchStatus.CLOSED

    def test_failed_dispatch_fails_the_fire_batch(self, collector):
        """A fire whose dispatch raised seals its batch as FAILED, carrying the error.

        Not merely "not open": a regression that dropped the error and closed the
        batch cleanly would lose the failure provenance, which is the whole point
        of failing rather than closing. `run_collection` is patched to raise
        because a collector that merely produces a failed job does not fail the
        DISPATCH — that path ends TRIGGERED and closes, correctly.
        """
        from tap_grid.models import BatchStatus

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="will fail", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        with patch(
            "tap_cares.services.run_collection",
            side_effect=RuntimeError("simulated dispatch failure"),
        ):
            fires = evaluate_tick(now=slot)

        assert len(fires) == 1
        batch = self._batches_for(fires[0])[0]

        assert batch.status == BatchStatus.FAILED
        assert batch.closed_at is not None
        assert "run_collection failed" in batch.error_message
        assert "simulated dispatch failure" in batch.error_message

    def test_a_collector_whose_job_fails_still_closes_its_fire_batch(self, boom_collector):
        """A failed JOB is not a failed dispatch: the fire triggered, so its batch closes."""
        from tap_grid.models import BatchStatus

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="boom", cron_expression="* * * * *", run_configuration=_only_configuration(boom_collector))
        _pin_enabled_at_before(schedule, slot)

        fires = evaluate_tick(now=slot)
        assert len(fires) == 1
        batch = self._batches_for(fires[0])[0]

        assert batch.status == BatchStatus.CLOSED
        assert batch.closed_at is not None

    def test_lost_claim_leaves_no_batch_behind(self, collector):
        """The claim loser must not mint an empty batch — the same defect in a new costume."""
        from tap_grid.models import Batch

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        evaluate_tick(now=slot)
        before = Batch.objects.count()
        assert evaluate_tick(now=slot) == []  # duplicate slot: claim lost
        assert Batch.objects.count() == before


@pytest.mark.django_db
class TestFireBatchNameLength:
    """A long schedule name must not make the schedule unfireable.

    The fire-batch name is a composite (`"Schedule fire: " + name + " @ " +
    isoformat`), and `Batch.name` / `Entity.name` are both CharField(255) while
    `Schedule.name` is itself 255. An unclamped composite therefore overflows for
    any schedule name past ~212 characters — and because the batch is created
    inside the claim transaction, the overflow rolls the claim back too, so the
    schedule fails identically on every tick and never fires at all.
    """

    def test_a_maximum_length_schedule_name_still_fires(self, collector):
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        long_name = "L" * 255
        schedule = create_schedule(name=long_name, cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        fires = evaluate_tick(now=slot)

        assert len(fires) == 1, "a 255-character schedule name must not prevent the fire"

    def test_the_fire_batch_name_fits_both_ends_of_the_spine(self, collector):
        """Batch.name and the Entity projection must agree AND fit the column."""
        from tap_grid.models import Batch, BatchEvent

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="N" * 255, cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        fires = evaluate_tick(now=slot)
        batch_pks = set(BatchEvent.objects.filter(entity_id=fires[0].entity_id).values_list("batch_id", flat=True))
        batch = Batch.objects.get(pk=batch_pks.pop())

        assert len(batch.name) <= 255
        assert batch.entity.name == batch.name


@pytest.mark.django_db
class TestFireStrandedPending:
    """A sealed batch must never claim work is finished while its fire says PENDING.

    Reachable when Stage 2 raises AND the terminal `_finalize_fire_failed` patch
    ALSO raises: the inner handler logs and returns, the fire stays PENDING, and
    the `finally` seals the batch anyway. Not sealing is not the answer — an
    unsealed batch is the defect this work removed — so the batch is sealed and
    the contradiction is written into the error, where it can be found.
    """

    def test_a_stranded_pending_fire_is_named_in_the_sealed_batch(self, collector):
        from tap_grid.models import Batch, BatchEvent, BatchStatus

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="stranded", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        with (
            patch(
                "tap_cares.services.scheduler._active_run_count",
                side_effect=RuntimeError("stage 2 exploded"),
            ),
            patch(
                "tap_cares.services.scheduler._patch_node_internal",
                side_effect=RuntimeError("terminal patch exploded"),
            ),
        ):
            fires = evaluate_tick(now=slot)

        assert len(fires) == 1
        fire = fires[0]
        fire.refresh_from_db()
        assert fire.status == ScheduleFireStatus.PENDING.value, "premise: the fire really is stranded"

        batch_pks = set(BatchEvent.objects.filter(entity_id=fire.entity_id).values_list("batch_id", flat=True))
        batch = Batch.objects.get(pk=batch_pks.pop())

        # Sealed — an open batch would be the original defect.
        assert batch.status == BatchStatus.FAILED
        # ...and the batch SAYS the fire never finished, rather than implying it did.
        assert "PENDING" in batch.error_message
        assert str(fire.entity_id) in batch.error_message

    def test_an_unverifiable_fire_status_seals_with_an_error_not_cleanly(self, collector):
        """Three states, not two: terminal / stranded PENDING / NOT OBSERVABLE.

        If the fire's status cannot be re-read, the seal must not render that as
        "the fire finished fine". Absence of evidence is not evidence of absence —
        a batch that closes cleanly because a read failed is the same false
        declaration this work exists to remove, one level down.
        """
        from tap_grid.models import Batch, BatchEvent, BatchStatus

        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="unverifiable", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)

        # Only the verification read fails; sealing itself still works.
        with patch.object(
            ScheduleFire,
            "refresh_from_db",
            side_effect=RuntimeError("status read exploded"),
        ):
            fires = evaluate_tick(now=slot)

        assert len(fires) == 1
        batch_pks = set(BatchEvent.objects.filter(entity_id=fires[0].entity_id).values_list("batch_id", flat=True))
        batch = Batch.objects.get(pk=batch_pks.pop())

        assert batch.status == BatchStatus.FAILED, "an unverifiable fire must not seal as a clean close"
        assert "could not be verified" in batch.error_message


@pytest.mark.django_db(transaction=True)
class TestTheLifecycleEdgesAreInternalOnly:
    """req-grid-edge-internal (Issue# 948 - tap): HAS_COLLECTION_JOB, HAS_FIRED and TRIGGERED_JOB
    are written by run_collection and the scheduler through the trusted-internal path, and the
    generic edge verbs refuse them."""

    def _fired(self, collector: Collector) -> tuple[Schedule, ScheduleFire, CollectionJob]:
        slot = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
        schedule = create_schedule(name="every minute", cron_expression="* * * * *", run_configuration=_only_configuration(collector))
        _pin_enabled_at_before(schedule, slot)
        (fire,) = evaluate_tick(now=slot)
        job_id = Edge.objects.get(from_entity_id=fire.entity_id, edge_type="TRIGGERED_JOB").to_entity_id
        return schedule, fire, CollectionJob.objects.get(entity_id=job_id)

    def _lifecycle_edges(self, collector, schedule, fire, job) -> list[Edge]:
        return [
            Edge.objects.get(
                from_entity_id=collector.entity_id, to_entity_id=job.entity_id, edge_type="HAS_COLLECTION_JOB"
            ),
            Edge.objects.get(from_entity_id=schedule.entity_id, to_entity_id=fire.entity_id, edge_type="HAS_FIRED"),
            Edge.objects.get(from_entity_id=fire.entity_id, to_entity_id=job.entity_id, edge_type="TRIGGERED_JOB"),
        ]

    @pytest.mark.spec("req-grid-edge-internal-5")
    def test_a_fire_still_writes_all_three(self, collector):
        schedule, fire, job = self._fired(collector)
        assert len(self._lifecycle_edges(collector, schedule, fire, job)) == 3

    @pytest.mark.spec("req-grid-edge-internal-3")
    def test_the_generic_verbs_refuse_them(self, collector):
        from tap_grid.exceptions import InvalidEdgeError
        from tap_grid.services import create_edge, delete_edge_by_entity

        schedule, fire, job = self._fired(collector)
        for edge in self._lifecycle_edges(collector, schedule, fire, job):
            with pytest.raises(InvalidEdgeError, match="internal-only"):
                create_edge(edge.from_entity, edge.to_entity, edge.edge_type)
            result = delete_edge_by_entity(edge.entity_id, reason="operator")
            assert [e.code for e in result.errors] == ["unsupported_operation"], edge.edge_type
            edge.entity.refresh_from_db()
            assert edge.entity.deleted_at is None

    @pytest.mark.spec("req-grid-edge-internal-7")
    def test_deleting_the_schedule_ends_its_fire_edge(self, collector):
        from tap_grid.services import delete_node

        schedule, fire, job = self._fired(collector)
        has_fired = self._lifecycle_edges(collector, schedule, fire, job)[1]

        result = delete_node(schedule.entity_id, reason="operator")

        assert result.success, result.errors
        has_fired.entity.refresh_from_db()
        assert has_fired.entity.deleted_at is not None


def _schedule_operator(*capability_names: str) -> Any:
    from tap_cares.tests.test_run_configuration_model import _operator

    return _operator("grid.read", "grid.write", *capability_names)


@pytest.mark.django_db
class TestScheduleWritesAreGated:
    """req-tap-cares-runconfig-capabilities-3, on the generic write path."""

    def _write_as(self, user: Any, ops: list[Any]) -> Any:
        from tap_grid.caller_context import CallerContext
        from tap_grid.services import write_batch

        return write_batch(ops, caller_context=CallerContext(user=user), batch_name="s", batch_description="s")

    def _schedule(self, collector: Collector) -> Schedule:
        return create_schedule(name="gated", cron_expression="0 6 * * *", run_configuration=_only_configuration(collector))

    def test_changing_the_cron_needs_manage(self, collector):
        from tap_grid.service_types import WriteOperation

        schedule = self._schedule(collector)
        op = WriteOperation(verb="patch_node", target=schedule.entity_id, payload={"cron_expression": "0 7 * * *"})
        refused = self._write_as(_schedule_operator("cares.toggle_schedules"), [op])
        assert not refused.success and "cares.manage_schedules" in str(refused.results[0].errors)
        allowed = self._write_as(_schedule_operator("cares.manage_schedules"), [op])
        assert allowed.success

    def test_toggling_needs_toggle_not_manage(self, collector):
        from tap_grid.service_types import WriteOperation

        schedule = self._schedule(collector)
        op = WriteOperation(verb="patch_node", target=schedule.entity_id, payload={"enabled": False})
        refused = self._write_as(_schedule_operator("cares.manage_schedules"), [op])
        assert not refused.success and "cares.toggle_schedules" in str(refused.results[0].errors)
        assert self._write_as(_schedule_operator("cares.toggle_schedules"), [op]).success

    def test_a_rename_needs_neither(self, collector):
        from tap_grid.service_types import WriteOperation

        schedule = self._schedule(collector)
        op = WriteOperation(verb="patch_node", target=schedule.entity_id, payload={"name": "renamed"})
        assert self._write_as(_schedule_operator(), [op]).success
