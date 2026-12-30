"""A collector's surface statements reach the run's lifecycle batch (req-grid-reconcile-evidence).

End to end through `run_collection`: the collector accumulates `record_surface(...)` calls
next to its GRIFT submissions; the task body records the statement on the lifecycle batch
before the terminal patch; `applied` is derived from the produced batch's committed status.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.utils import timezone

from tap_cares.collectors import CollectorBase
from tap_cares.models import Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.runs import RunStatus
from tap_cares.services import LIFECYCLE_BATCH_SOURCE, run_collection
from tap_cares.tests.fakes import NotConfigurable, diagnostics, seed_test_configurations
from tap_grid.completeness import completeness_of
from tap_grid.models import Batch


def _doc() -> dict[str, Any]:
    from tap_grid.tests.test_grift import _batch_container, _batch_entity_id, _character_node, _minimal_doc

    return _minimal_doc([_batch_container(_batch_entity_id(), nodes=[_character_node(str(uuid.uuid4()))])])


class SurfaceCollector(NotConfigurable, CollectorBase):
    """Submits one GRIFT batch and says what it can about the surface it came from."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        started = timezone.now().isoformat()
        ctx.submit_grift(_doc())
        ctx.record_surface(
            relation="repository.workflows",
            subject="repo:fixture",
            interval={"first": started, "last": timezone.now().isoformat()},
            scope_authorized=True,
            enumeration_complete=True,
            source_consistent="unknown",
            admitted=True,
            applied_batches=[batch_id for batch_id, _ in ctx.produced_batches],
            reasons={"source_consistent": "fixture source makes no snapshot promise"},
        )
        ctx.report.set_summary("one surface, one batch")


class SurfaceThenBoomCollector(SurfaceCollector):
    """Records its surface, then fails: the statement must still be recorded."""

    def run(self, ctx: Any) -> None:
        super().run(ctx)
        raise RuntimeError("boom after the surface was recorded")


class NoSurfacesCollector(NotConfigurable, CollectorBase):
    """Reads nothing and says so: a statement with zero surfaces, not no statement."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.declare_no_surfaces()


class SilentCollector(NotConfigurable, CollectorBase):
    """Never mentions completeness: no statement at all."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        return None


class ForeignBatchCollector(NotConfigurable, CollectorBase):
    """Cites a committed batch this run did not produce: refused, not applied."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        from tap_grid.batch import close_batch, create_batch
        from tap_grid.write_guard import unguarded_write

        # Fixture setup: another producer's committed batch, made directly. A real collector
        # never writes a batch; this one runs inside the run task's gate, so the harness's
        # write hatch is reopened for this line only.
        with unguarded_write():
            foreign = close_batch(create_batch(source="somebody.else"))
        ctx.record_surface(
            relation="repository.workflows",
            subject="repo:fixture",
            interval={"first": timezone.now().isoformat(), "last": timezone.now().isoformat()},
            scope_authorized=True,
            enumeration_complete=True,
            source_consistent="unknown",
            admitted=True,
            applied_batches=[str(foreign.entity_id)],
            reasons={"source_consistent": "fixture"},
        )


class BadSurfaceCollector(NotConfigurable, CollectorBase):
    """Authors a derived field: the recorder refuses, the run still succeeds, nothing recorded."""

    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.record_surface(relation="x", subject="y", applied=True)


def _register(key: str, cls: type[CollectorBase]) -> Collector:
    register_collector(
        key=key, cls=cls, scope="tap_cares.tests.completeness", name=f"{key} fixture", description="fixture"
    )
    reconcile_collector_nodes()
    seed_test_configurations()
    collector = Collector.objects.get(collector_registry=f"tap_cares.tests.completeness:{key}")
    assert isinstance(collector, Collector)
    return collector


def _lifecycle_batch(job: Any) -> Batch:
    from tap_grid.models import Edge

    edge = Edge.objects.filter(edge_type="HAS_COLLECTION_JOB", to_entity_id=job.entity_id).first()
    assert edge is not None
    batch = Batch.objects.filter(source=LIFECYCLE_BATCH_SOURCE, entity_id=edge.entity.last_changed_batch_id).first()
    assert isinstance(batch, Batch), "the job's HAS_COLLECTION_JOB edge rides its lifecycle batch"
    return batch


@pytest.mark.django_db(transaction=True)
class TestSurfaceStatementsReachTheRun:
    @pytest.mark.spec("req-grid-reconcile-evidence-1")
    @pytest.mark.spec("req-grid-reconcile-evidence-6")
    def test_a_successful_run_records_its_surfaces_with_applied_derived(self, isolate_collector_registry: Any) -> None:
        job = run_collection(_register("surface", SurfaceCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value
        statement = completeness_of(_lifecycle_batch(job))
        assert statement is not None
        [s] = statement["surfaces"]
        assert s["relation"] == "repository.workflows"
        assert s["applied"] is True, "the produced GRIFT batch committed"
        assert s["reconcilable"] is True

    @pytest.mark.spec("req-grid-reconcile-evidence-6")
    def test_a_failed_run_still_records_what_it_read(self, isolate_collector_registry: Any) -> None:
        job = run_collection(_register("boom", SurfaceThenBoomCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.FAILED.value
        statement = completeness_of(_lifecycle_batch(job))
        assert statement is not None
        assert statement["surfaces"][0]["applied"] is True, "the GRIFT batch committed before the collector failed"

    def test_zero_surfaces_and_no_statement_are_distinct(self, isolate_collector_registry: Any) -> None:
        """Codex on PR# 577 - tap: a run that touched no surface can say so."""
        said_so = run_collection(_register("nosurfaces", NoSurfacesCollector))
        silent = run_collection(_register("silent", SilentCollector))
        said_so.refresh_from_db()
        silent.refresh_from_db()
        assert completeness_of(_lifecycle_batch(said_so)) == {"recorded_at": completeness_of(_lifecycle_batch(said_so))["recorded_at"], "surfaces": []}  # type: ignore[index]
        assert completeness_of(_lifecycle_batch(silent)) is None

    @pytest.mark.spec("req-grid-reconcile-evidence-6")
    def test_a_foreign_batch_is_refused_not_applied(self, isolate_collector_registry: Any, caplog: Any) -> None:
        """Codex on PR# 577 - tap: applied_batches is bound to the batches this run produced."""
        job = run_collection(_register("foreign", ForeignBatchCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value
        assert completeness_of(_lifecycle_batch(job)) is None
        assert any("[23f6]" in rec.message and "batch_not_produced" in rec.message for rec in caplog.records)

    @pytest.mark.spec("req-grid-reconcile-verb-2")
    def test_the_run_ends_with_a_verdict_record_that_says_authority_is_off(
        self, isolate_collector_registry: Any
    ) -> None:
        """The run's final phase is the reconcile verb (Issue# 652 - tap). With the Collector node's
        reconcile_authority at its default, the verb probes nothing and the record says so."""
        from tap_grid.candidates import candidates_of
        from tap_grid.falsifiers import verdicts_of

        collector = _register("surface-authority-off", SurfaceCollector)
        assert collector.reconcile_authority is False
        job = run_collection(collector)
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value
        lifecycle = _lifecycle_batch(job)
        from tap_grid.reconcile import run_config_of

        # The seeded configuration's switch is on and its budget 100 (`seed_test_configurations`); the
        # collector's own switch is off, and the stamp names it.
        assert run_config_of(lifecycle) == {
            "authority": False,
            "authority_off": "collector",
            "budget": 100,
            "collector": str(collector.entity_id),
        }
        assert candidates_of(lifecycle) is not None
        record = verdicts_of(lifecycle)
        assert record is not None and record["authority"] == "off"
        assert record["applied"]["applied"] == 0 and all(e["outcome"] == "not_judged" for e in record["entries"])

    def test_a_failed_reconcile_phase_is_visible_on_the_job(
        self, isolate_collector_registry: Any, monkeypatch: pytest.MonkeyPatch, caplog: Any
    ) -> None:
        """The collection succeeded; the reconcile phase did not. The job stays complete (the
        evidence is good) but its report says the phase failed, and no verdict record exists
        (Codex on PR# 653 - tap)."""
        from tap_grid.falsifiers import verdicts_of

        def _boom(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError("verb exploded")

        monkeypatch.setattr("tap_grid.services.reconcile", _boom)
        with caplog.at_level("ERROR"):
            job = run_collection(_register("surface-reconcile-fails", SurfaceCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value
        (entry,) = [e for e in diagnostics(job, "error") if e["message_code"] == "RECONCILE_NOT_APPLIED"]
        assert entry["message_data"]["error"] == "RuntimeError", "the class, never the text"
        assert "verb exploded" not in str(job.report)
        assert verdicts_of(_lifecycle_batch(job)) is None
        assert any("[5bd1]" in rec.message for rec in caplog.records)

    def test_a_refused_statement_does_not_fail_the_run(self, isolate_collector_registry: Any, caplog: Any) -> None:
        job = run_collection(_register("bad", BadSurfaceCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value
        assert completeness_of(_lifecycle_batch(job)) is None
        assert any("[23f6]" in rec.message for rec in caplog.records), "the refusal is logged against the run"


@pytest.mark.django_db(transaction=True)
@pytest.mark.enforce_write_guard
class TestWithTheWriteGuardOn:
    """The suite normally suspends the write guard, which hid that no real run ever recorded its
    statement: the recorder wrote the lifecycle batch outside the service layer, the guard refused
    it, and the task body swallowed the refusal (unified-systems-com/tap#906). Here the guard is
    live for the run itself; only the fixture collector's registration runs with it suspended.
    """

    @staticmethod
    def _register(key: str, cls: type[CollectorBase]) -> Collector:
        from tap_grid.write_guard import unguarded_write

        with unguarded_write():  # test setup, the sanctioned below-service zone
            return _register(key, cls)

    @pytest.mark.spec("req-grid-reconcile-evidence-1")
    @pytest.mark.spec("req-grid-reconcile-candidates-1")
    def test_a_real_run_records_its_statement_and_its_candidates(self, isolate_collector_registry: Any) -> None:
        from tap_grid.candidates import candidates_of

        job = run_collection(self._register("guarded", SurfaceCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value
        lifecycle = _lifecycle_batch(job)
        assert completeness_of(lifecycle) is not None
        assert candidates_of(lifecycle) is not None
        assert job.report["pointers"]["completeness"] == "recorded"
        assert job.report["pointers"]["candidates"] == "recorded"

    def test_a_refused_statement_is_recorded_on_the_job(self, isolate_collector_registry: Any) -> None:
        job = run_collection(self._register("guarded-bad", BadSurfaceCollector))
        job.refresh_from_db()
        assert job.status == RunStatus.COMPLETE.value, "a refused statement never fails the run"
        assert completeness_of(_lifecycle_batch(job)) is None
        # The report points at the refusal and copies none of the statement (req-tap-cares-run-report-pointers-2).
        assert job.report["pointers"]["completeness"] == "not_recorded"
        assert job.report["pointers"]["completeness_error"] == "derived_not_authored"
